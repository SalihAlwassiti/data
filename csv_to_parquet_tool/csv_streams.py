import pandas as pd
import pyarrow as pa
import pyarrow.csv as pacsv

if __package__:
    from .csv_preview import prepare_csv
else:
    from csv_preview import prepare_csv


BATCH_ROW_LIMIT = 250_000
CSV_NULL_VALUES = [*pacsv.ConvertOptions().null_values, "<NA>", "None"]


def iter_csv_chunks(
    stream, included_cols, conversions, use_pyarrow_engine, delimiter_choice, cancel_event, *, row_limit=None,
):
    """Read the selected CSV columns in batches, keeping values as text for explicit conversions."""
    columns, delimiter, body = prepare_csv(stream, delimiter_choice)
    if body is None:
        return

    with body:
        present = [col for col in included_cols if col in columns]
        if not present and row_limit is not None:
            present = columns[:1]  # Count these rows toward the scan even if the candidates are absent.
        if not present or cancel_event.is_set():
            return

        # Arrow's CSV reader parses byte blocks. Use pandas' row limit for bounded scans.
        if use_pyarrow_engine and row_limit is None:
            try:
                reader = pacsv.open_csv(
                    body,
                    read_options=pacsv.ReadOptions(
                        block_size=16 * 1024 * 1024, column_names=columns,
                    ),
                    parse_options=pacsv.ParseOptions(delimiter=delimiter, newlines_in_values=True),
                    convert_options=pacsv.ConvertOptions(
                        include_columns=present,
                        column_types={col: pa.string() for col in present if col in conversions},
                        strings_can_be_null=True,
                        null_values=CSV_NULL_VALUES,
                    ),
                )
            except pa.ArrowInvalid as exc:
                if "Empty CSV file" in str(exc):
                    return
                raise
            with reader:
                for batch in reader:
                    if cancel_event.is_set():
                        return
                    chunk = batch.to_pandas(types_mapper=pd.ArrowDtype)
                    for start in range(0, len(chunk), BATCH_ROW_LIMIT):
                        if cancel_event.is_set():
                            return
                        yield chunk.iloc[start:start + BATCH_ROW_LIMIT].reindex(columns=included_cols)
        else:
            with pd.read_csv(
                body, sep=delimiter, header=None, names=columns, usecols=present,
                dtype={col: str for col in present if col in conversions or row_limit is not None},
                dtype_backend="pyarrow", chunksize=BATCH_ROW_LIMIT, nrows=row_limit,
            ) as reader:
                for chunk in reader:
                    if cancel_event.is_set():
                        return
                    yield chunk.reindex(columns=included_cols)
