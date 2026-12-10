from contextlib import closing
from itertools import islice

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

if __package__:
    from .csv_preview import SAMPLE_ROW_LIMIT, deduplicate_headers
    from .csv_streams import BATCH_ROW_LIMIT, iter_csv_chunks, preview_csv
    from .data_sources import iter_sources, seekable_input
else:
    from csv_preview import SAMPLE_ROW_LIMIT, deduplicate_headers
    from csv_streams import BATCH_ROW_LIMIT, iter_csv_chunks, preview_csv
    from data_sources import iter_sources, seekable_input


_FLOAT_LITERAL = r"[+-]?(?:(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|[0-9]+[eE][+-]?[0-9]+|inf(?:inity)?)"
_ZERO_LITERAL = r"[+-]?(?:0+(?:\.0*)?|\.0+)(?:[eE][+-]?[0-9]+)?"
_FLOAT16 = np.finfo(np.float16)


def inspect_source(source_path, delimiter_choice="Auto", sample_rows=SAMPLE_ROW_LIMIT):
    """Read the header and up to sample_rows records from the first input with columns."""
    with closing(iter_sources(source_path, measure_progress=False)) as sources:
        for source in sources:
            if source.extension == ".csv":
                sample, delimiter = preview_csv(source.stream, delimiter_choice, sample_rows)
            else:
                with closing(_iter_workbook_or_parquet(source, batch_size=sample_rows, preview=True)) as chunks:
                    sample = next(chunks, None)
                delimiter = None
            if sample is not None and len(sample.columns):
                return list(sample.columns), sample, delimiter
    return [], None, None


def iter_data_chunks(
    source, included_cols, use_pyarrow_engine, delimiter_choice, cancel_event, *, row_limit=None, validate_columns=None,
):
    if source.extension == ".csv":
        yield from iter_csv_chunks(
            source.stream, included_cols, use_pyarrow_engine, delimiter_choice, cancel_event,
            row_limit=row_limit, validate_columns=validate_columns,
        )
    else:
        batch_size = BATCH_ROW_LIMIT if source.extension == ".parquet" else SAMPLE_ROW_LIMIT
        if row_limit is not None:
            batch_size = min(batch_size, row_limit)
        yield from _iter_workbook_or_parquet(
            source, included_cols, batch_size, cancel_event, row_limit=row_limit, validate_columns=validate_columns,
        )


def suggest_float_types(
    source_path, numeric_suggestions, use_pyarrow_engine, delimiter_choice, cancel_event, *, row_limit=None,
):
    """Use float32 if the column fits the float16 range, with float64 as the wider tier."""
    updates = {
        name: "float32[pyarrow]" for name, dtype in numeric_suggestions.items()
        if dtype.startswith("float")
    }
    outside_half_range = set()
    remaining = row_limit
    with closing(iter_sources(source_path, cancel_event, measure_progress=False)) as sources:
        for source in sources:
            pending = [name for name in numeric_suggestions if updates.get(name) != "float64[pyarrow]"]
            with closing(iter_data_chunks(
                source, pending, use_pyarrow_engine, delimiter_choice, cancel_event,
                row_limit=remaining,
            )) as chunks:
                for chunk in chunks:
                    for name in pending:
                        if cancel_event.is_set():
                            return updates
                        if updates.get(name) == "float64[pyarrow]":
                            continue
                        has_float, fits_half = _float16_profile(chunk[name])
                        if not fits_half:
                            outside_half_range.add(name)
                        if has_float or name in updates:
                            updates[name] = "float64[pyarrow]" if name in outside_half_range else "float32[pyarrow]"
                    if remaining is not None:
                        remaining -= len(chunk)
                        if remaining <= 0:
                            return updates
                    if len(updates) == len(numeric_suggestions) == len(outside_half_range):
                        return updates
    return updates


def _float16_profile(series):
    """Check magnitude across numeric cells, including integers in mixed columns."""
    is_float = pd.api.types.is_float_dtype(series.dtype)
    if is_float or pd.api.types.is_integer_dtype(series.dtype):
        has_float = is_float and bool(series.notna().any())
        values = series.to_numpy(dtype=np.float64, na_value=np.nan)
    else:
        text = series.astype("string[pyarrow]").str.strip()
        float_literals = text.str.fullmatch(_FLOAT_LITERAL, case=False).fillna(False).to_numpy(dtype=bool)
        has_float = bool(float_literals.any())
        values = pd.to_numeric(text, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan)
        if (float_literals & np.isnan(values)).any():
            return has_float, False
        # Float parsing can underflow before the half-precision range check.
        zero_floats = float_literals & (values == 0)
        if zero_floats.any() and not text[zero_floats].str.fullmatch(_ZERO_LITERAL).all():
            return has_float, False

    magnitude = np.abs(values[np.isfinite(values)])
    outside_half_range = (magnitude > float(_FLOAT16.max)) | (
        (magnitude > 0) & (magnitude < float(_FLOAT16.smallest_subnormal))
    )
    return has_float, not bool(outside_half_range.any())


def _iter_workbook_or_parquet(
    source, included_cols=None, batch_size=BATCH_ROW_LIMIT, cancel_event=None, *,
    row_limit=None, validate_columns=None, preview=False,
):
    cancelled = cancel_event.is_set if cancel_event is not None else lambda: False
    with seekable_input(source, cancel_event) as stream:
        if cancelled():
            return
        if source.extension == ".parquet":
            yield from _iter_parquet(stream, included_cols, batch_size, cancelled, row_limit, validate_columns)
        else:
            yield from _iter_xlsx(stream, included_cols, batch_size, cancelled, row_limit, validate_columns, preview)


def _iter_parquet(stream, included_cols, batch_size, cancelled, row_limit, validate_columns):
    parquet = pq.ParquetFile(stream)
    try:
        schema = parquet.schema_arrow
        names = schema.names
        columns = deduplicate_headers(names)
        if validate_columns is not None:
            validate_columns(columns)
        projected = None
        if included_cols is not None and len(set(names)) == len(names):
            wanted = set(included_cols)
            projected = [name for name, col in zip(names, columns) if col in wanted]
            if not projected:
                if row_limit is None:
                    return
                projected = names[:1]
        elif included_cols is not None and row_limit is None and not set(columns).intersection(included_cols):
            return

        normalized = dict(zip(names, columns)) if projected is not None else None
        for batch in parquet.iter_batches(batch_size=batch_size, columns=projected):
            if cancelled():
                return
            if row_limit is not None:
                batch = batch.slice(0, row_limit)
                row_limit -= batch.num_rows
            chunk = batch.to_pandas(types_mapper=pd.ArrowDtype, ignore_metadata=True)
            chunk.columns = [normalized[name] for name in chunk.columns] if normalized is not None else columns
            yield chunk if included_cols is None else chunk.reindex(columns=included_cols)
            if row_limit == 0:
                return

        if included_cols is None and not parquet.metadata.num_rows:
            empty = schema.empty_table().to_pandas(types_mapper=pd.ArrowDtype, ignore_metadata=True)
            empty.columns = columns
            yield empty
    finally:
        parquet.close()


def _iter_xlsx(stream, included_cols, batch_size, cancelled, row_limit, validate_columns, preview):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("Reading XLSX files requires openpyxl. Install it with: python -m pip install openpyxl") from exc

    with (
        closing(load_workbook(stream, read_only=True, data_only=True)) as workbook,
        closing(load_workbook(stream, read_only=True, data_only=False)) as formulas,
    ):
        if not workbook.worksheets:
            if validate_columns is not None:
                validate_columns([])
            return
        sheet = workbook.worksheets[0]
        formula_sheet = formulas.worksheets[0]

        def cell_value(values, cells, index, *, show_formula=False):
            if index is None or index >= len(values):
                return None
            value = values[index]
            cell = cells[index]
            if value is None and cell.data_type == "f":
                if show_formula:
                    return cell.value if isinstance(cell.value, str) else "(Uncached formula)"
                raise ValueError(
                    f"Formula in worksheet {sheet.title!r}, cell {cell.coordinate}, has no cached result. "
                    "Recalculate and save the workbook, then retry."
                )
            return value

        with (
            closing(sheet.iter_rows(min_row=1, values_only=True)) as values,
            closing(formula_sheet.iter_rows(min_row=1)) as formula_rows,
        ):
            rows = zip(values, formula_rows, strict=True)
            for row, cells in rows:
                if cancelled():
                    return
                header = [cell_value(row, cells, index) for index in range(len(row))]
                if any(value is not None for value in header):
                    break
            else:
                if validate_columns is not None:
                    validate_columns([])
                return

            columns = deduplicate_headers(header)
            if validate_columns is not None:
                validate_columns(columns)
            selected = columns if included_cols is None else included_cols
            positions = {column: index for index, column in enumerate(columns)}
            indexes = [positions.get(column) for column in selected]
            if row_limit is None and all(index is None for index in indexes):
                return

            records = islice(
                ([cell_value(row, cells, index, show_formula=preview) for index in indexes] for row, cells in rows),
                row_limit,
            )
            found_rows = False
            while not cancelled():
                batch = list(islice(records, batch_size))
                if not batch:
                    if not found_rows and included_cols is None:
                        yield pd.DataFrame(columns=selected)
                    break
                found_rows = True
                yield pd.DataFrame(batch, columns=selected, dtype=object)
