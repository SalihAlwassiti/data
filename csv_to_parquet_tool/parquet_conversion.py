from collections import Counter
from contextlib import closing, suppress
import gc
import os
from pathlib import PureWindowsPath
import tempfile
import time

import pyarrow as pa
import pyarrow.parquet as pq

if __package__:
    from .column_types import (
        build_converted_table, count_format_changes, needs_timestamp_timezone, parse_column_conversion,
        resolve_timestamp_timezone,
    )
    from .csv_streams import BATCH_ROW_LIMIT
    from .data_sources import iter_sources
    from .tabular_reader import inspect_source, iter_data_chunks
else:
    from column_types import (
        build_converted_table, count_format_changes, needs_timestamp_timezone, parse_column_conversion,
        resolve_timestamp_timezone,
    )
    from csv_streams import BATCH_ROW_LIMIT
    from data_sources import iter_sources
    from tabular_reader import inspect_source, iter_data_chunks


def format_bytes(num_bytes):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num_bytes < 1024.0 or unit == "TB":
            return f"{num_bytes:.1f} {unit}" if unit != "B" else f"{int(num_bytes)} B"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


def format_size_summary(original_bytes, output_bytes):
    if original_bytes <= 0:
        return format_bytes(output_bytes)
    ratio = 100 * output_bytes / original_bytes
    return f"{format_bytes(original_bytes)} -> {format_bytes(output_bytes)}, {ratio:.1f}% of original size"


def format_duration(seconds):
    if seconds < 60:
        return f"{seconds:.2f}s"
    mins, secs = divmod(seconds, 60)
    return f"{int(mins)}m {secs:.1f}s"


def get_source_stem(source_path):
    name = os.path.basename(os.path.normpath(source_path))
    if os.path.isdir(source_path):
        return name
    if name.lower().endswith(".tar.gz"):
        return name[:-len(".tar.gz")]
    return os.path.splitext(name)[0]


def get_output_parquet_path(source_path, output_name=""):
    source_path = os.fspath(source_path)
    if os.path.isdir(source_path):
        source_path = os.path.normpath(source_path)

    name = output_name.strip()
    if name:
        if name.lower().endswith(".parquet"):
            name = name[:-len(".parquet")].rstrip()
        invalid = '<>:"/\\|?*'
        if not name or name.endswith(".") or any(char in invalid or ord(char) < 32 for char in name):
            raise ValueError("Enter a valid output file name without a folder path.")
        if os.name == "nt" and PureWindowsPath(f"{name}.parquet").is_reserved():
            raise ValueError("Choose an output file name that Windows does not reserve.")
    else:
        name = get_source_stem(source_path)
        if source_path.lower().endswith(".parquet") and not os.path.isdir(source_path):
            name += "_converted"

    destination = os.path.join(os.path.dirname(source_path), f"{name}.parquet")
    if os.path.normcase(os.path.realpath(destination)) == os.path.normcase(os.path.realpath(source_path)):
        raise ValueError("Choose an output file name different from the source file.")
    return destination


def convert_to_parquet_streaming(
    source_path,
    parquet_path,
    included_cols,
    rename_map,
    conversions,
    use_pyarrow_engine,
    delimiter_choice,
    cancel_event,
    report_progress,
    report_finished,
    *,
    sample=None,
    expected_columns=None,
    confirm_changes=None,
):
    start_time = time.perf_counter()
    final_names = [rename_map.get(col, col) for col in included_cols]
    writer = None
    temp_path = None
    output_schema = None
    batch_tables = []
    batch_rows = 0
    files_done = 0
    row_count = 0
    input_bytes = 0
    last_ui_update = 0.0
    last_pct = 0.0
    changed_values = Counter()
    expected = set(expected_columns) if expected_columns is not None else None
    selected = set(included_cols)

    def validate_columns(columns):
        nonlocal expected
        actual = set(columns)
        if expected is None:
            expected = actual
        missing = (expected | selected) - actual
        extra = actual - expected
        if missing or extra:
            details = []
            for label, names in (("Missing columns", missing), ("Unexpected columns", extra)):
                if names:
                    shown = ", ".join(repr(name) for name in sorted(names)[:8])
                    count = f" and {len(names) - 8} more" if len(names) > 8 else ""
                    details.append(f"{label}: {shown}{count}.")
            raise ValueError(f"Column names do not match the input schema. {' '.join(details)}")

    def flush_batch():
        nonlocal writer, temp_path, batch_rows
        if not batch_tables:
            return

        if writer is None:
            directory = os.path.dirname(os.path.abspath(parquet_path))
            with tempfile.NamedTemporaryFile(dir=directory, prefix=".parquet-conversion-", suffix=".tmp", delete=False) as temp:
                temp_path = temp.name
            writer = pq.ParquetWriter(temp_path, output_schema, compression="zstd", version="2.6")

        table = pa.concat_tables(batch_tables) if len(batch_tables) > 1 else batch_tables[0]
        writer.write_table(table)
        batch_tables.clear()
        batch_rows = 0

    def update_progress(source):
        nonlocal last_ui_update, last_pct
        now = time.perf_counter()
        if now - last_ui_update >= 0.1:
            last_pct = max(last_pct, source.progress())
            report_progress(files_done, row_count, last_pct)
            last_ui_update = now

    message, is_error = "Conversion cancelled.", True
    try:
        if not cancel_event.is_set():
            if os.path.exists(parquet_path) and os.path.samefile(source_path, parquet_path):
                raise ValueError("The source file and the output file must be different.")
            specs = {
                col: parse_column_conversion(spec) if isinstance(spec, str) else spec
                for col, spec in conversions.items()
                if col in included_cols
            }
            if any(needs_timestamp_timezone(spec) for spec in specs.values()):
                if sample is None:
                    _, sample, _ = inspect_source(source_path, delimiter_choice)
                specs = {
                    col: resolve_timestamp_timezone(spec, sample[col] if sample is not None and col in sample else None)
                    for col, spec in specs.items()
                }

            with closing(iter_sources(source_path, cancel_event)) as sources:
                for source in sources:
                    if cancel_event.is_set():
                        break
                    input_bytes = source.total_input_bytes
                    try:
                        chunks = iter_data_chunks(
                            source, included_cols, use_pyarrow_engine, delimiter_choice, cancel_event,
                            validate_columns=validate_columns,
                        )
                        with closing(chunks):
                            for chunk in chunks:
                                if cancel_event.is_set():
                                    break
                                if len(chunk):
                                    table = build_converted_table(chunk, specs)
                                    table = table.rename_columns(final_names)
                                    if output_schema is None:
                                        output_schema = table.schema
                                    elif table.schema != output_schema:
                                        normalized = table.cast(output_schema)
                                        for before, after, name in zip(table.columns, normalized.columns, final_names):
                                            if before.null_count != after.null_count:
                                                raise ValueError(f"Column '{name}' cannot be written without changing its null values.")
                                        table = normalized
                                    for name, series in chunk.items():
                                        output_name = rename_map.get(name, name)
                                        if count := count_format_changes(series, table[output_name]):
                                            changed_values[output_name] += count
                                    batch_tables.append(table)
                                    batch_rows += table.num_rows
                                    row_count += table.num_rows
                                    if batch_rows >= BATCH_ROW_LIMIT:
                                        flush_batch()
                                update_progress(source)
                    except Exception as exc:
                        raise ValueError(f"{source.name}: {exc}") from exc
                    if not cancel_event.is_set():
                        files_done += 1
                        update_progress(source)

        if not cancel_event.is_set():
            if row_count == 0:
                message = "No data rows found in selected source."
            else:
                flush_batch()
                writer.close()
                writer = None
                if changed_values and not cancel_event.is_set():
                    if confirm_changes is None:
                        names = ", ".join(changed_values)
                        raise ValueError(f"Conversion requires confirmation of value changes in {names}.")
                    if not confirm_changes(dict(changed_values)):
                        cancel_event.set()
                if not cancel_event.is_set():
                    with open(temp_path, "r+b") as stream:
                        os.fsync(stream.fileno())
                    output_bytes = os.path.getsize(temp_path)
                if not cancel_event.is_set():
                    os.replace(temp_path, parquet_path)
                    temp_path = None
                    elapsed = format_duration(time.perf_counter() - start_time)
                    size_summary = format_size_summary(input_bytes, output_bytes)
                    message = (
                        f"Done in {elapsed}! {os.path.basename(parquet_path)} "
                        f"({size_summary}) — {files_done:,} file(s), {row_count:,} rows"
                    )
                    is_error = False
    except Exception as exc:
        message = f"Error: {exc}"
    finally:
        if writer is not None:
            with suppress(Exception):
                writer.close()
        if temp_path is not None:
            with suppress(OSError):
                os.unlink(temp_path)
        gc.collect()
        pa.default_memory_pool().release_unused()

    report_finished(message, is_error)
