import gc
import os
import time

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

if __package__:
    from .column_types import apply_conversions, normalize_arrow_table
    from .csv_preview import inspect_first_csv, parse_delimiter_choice
    from .csv_streams import BATCH_ROW_LIMIT, iter_csv_chunks, iter_csv_sources
else:
    from column_types import apply_conversions, normalize_arrow_table
    from csv_preview import inspect_first_csv, parse_delimiter_choice
    from csv_streams import BATCH_ROW_LIMIT, iter_csv_chunks, iter_csv_sources


def format_bytes(num_bytes):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num_bytes < 1024.0 or unit == "TB":
            return f"{num_bytes:.1f} {unit}" if unit != "B" else f"{int(num_bytes)} B"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


def format_duration(seconds):
    if seconds < 60:
        return f"{seconds:.2f}s"
    mins, secs = divmod(seconds, 60)
    return f"{int(mins)}m {secs:.1f}s"


def get_output_parquet_path(source_path):
    if os.path.isdir(source_path):
        return os.path.normpath(source_path) + ".parquet"

    lower = source_path.lower()
    for ext in (".tar.gz", ".tgz", ".zip", ".csv"):
        if lower.endswith(ext):
            return source_path[: -len(ext)] + ".parquet"
    return os.path.splitext(source_path)[0] + ".parquet"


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
):
    start_time = time.perf_counter()
    included_set = set(included_cols)
    renamed_conversions = {rename_map.get(k, k): v for k, v in conversions.items()}

    resolved_delim = parse_delimiter_choice(delimiter_choice)
    if resolved_delim is None:
        _, _, resolved_delim = inspect_first_csv(source_path, "Auto")

    writer = None
    batch_dfs = []
    batch_rows = 0
    files_done = 0
    row_count = 0
    input_bytes = 0
    last_ui_update = 0.0
    current_source_name = ""

    def flush_batch():
        nonlocal writer, batch_dfs, batch_rows
        if not batch_dfs:
            return

        batch_df = pd.concat(batch_dfs, ignore_index=True) if len(batch_dfs) > 1 else batch_dfs[0]
        batch_dfs.clear()
        batch_rows = 0

        if conversions:
            apply_conversions(batch_df, conversions)

        if rename_map:
            batch_df.rename(columns=rename_map, inplace=True)

        table = pa.Table.from_pandas(batch_df, preserve_index=False)
        table = normalize_arrow_table(table, renamed_conversions)
        del batch_df

        if writer is None:
            writer = pq.ParquetWriter(parquet_path, table.schema, compression="zstd")
        else:
            try:
                table = table.cast(writer.schema)
            except Exception as cast_err:
                raise ValueError(
                    f"Schema mismatch near '{os.path.basename(current_source_name)}'. "
                    f"Ensure Data Types match across files.\nDetails: {cast_err}"
                ) from cast_err

        writer.write_table(table)
        del table

    try:
        for source_name, stream, total_in_bytes, get_pct in iter_csv_sources(source_path, cancel_event):
            if cancel_event.is_set():
                break

            input_bytes = total_in_bytes
            current_source_name = source_name
            for chunk in iter_csv_chunks(
                stream,
                included_cols,
                included_set,
                conversions,
                use_pyarrow_engine,
                resolved_delim,
                cancel_event,
            ):
                if cancel_event.is_set():
                    break

                if len(chunk) > 0:
                    batch_dfs.append(chunk)
                    batch_rows += len(chunk)
                    row_count += len(chunk)

                if batch_rows >= BATCH_ROW_LIMIT:
                    flush_batch()

                now = time.perf_counter()
                if now - last_ui_update >= 0.1:
                    report_progress(files_done, row_count, get_pct())
                    last_ui_update = now

            if not cancel_event.is_set():
                files_done += 1
                now = time.perf_counter()
                if now - last_ui_update >= 0.1:
                    report_progress(files_done, row_count, get_pct())
                    last_ui_update = now

        if not cancel_event.is_set():
            flush_batch()

        if writer is not None:
            writer.close()
            writer = None

        if cancel_event.is_set():
            if os.path.exists(parquet_path):
                try:
                    os.remove(parquet_path)
                except Exception:
                    pass
            report_finished("Conversion cancelled.", True)
            return

        if row_count == 0:
            report_finished("No CSV rows found in selected source.", True)
            return

        elapsed_str = format_duration(time.perf_counter() - start_time)
        output_bytes = os.path.getsize(parquet_path)

        if input_bytes > 0:
            ratio_pct = (1.0 - (output_bytes / input_bytes)) * 100.0
            ratio_label = f"{ratio_pct:.1f}% smaller" if ratio_pct >= 0 else f"{abs(ratio_pct):.1f}% larger"
            size_summary = f"{format_bytes(input_bytes)} -> {format_bytes(output_bytes)}, {ratio_label}"
        else:
            size_summary = format_bytes(output_bytes)

        msg = (
            f"Done in {elapsed_str}! {os.path.basename(parquet_path)} "
            f"({size_summary}) — {files_done:,} CSV(s), {row_count:,} rows"
        )
        report_finished(msg, False)

    except Exception as e:
        if writer is not None:
            try:
                writer.close()
            except Exception:
                pass
        if os.path.exists(parquet_path):
            try:
                os.remove(parquet_path)
            except Exception:
                pass
        err_msg = f"Error: {e}"
        report_finished(err_msg, True)
    finally:
        gc.collect()
        pa.default_memory_pool().release_unused()
