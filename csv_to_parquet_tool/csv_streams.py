import csv
import io
from itertools import islice
import re
import sys

import pandas as pd
import pyarrow as pa

if __package__:
    from .csv_preview import SAMPLE_ROW_LIMIT, prepare_csv
else:
    from csv_preview import SAMPLE_ROW_LIMIT, prepare_csv


BATCH_ROW_LIMIT = 250_000
CSV_BATCH_SIZE = 16 * 1024 * 1024
csv.field_size_limit(min(sys.maxsize, (1 << 31) - 1))


class CsvRecordLines:
    """Keep the physical lines of one record so quoted blanks can be identified."""

    def __init__(self, stream):
        self.stream = iter(stream)
        self.lines = []

    def __iter__(self):
        return self

    def __next__(self):
        line = next(self.stream)
        self.lines.append(line)
        return line


def _iter_csv_frames(body, columns, selected, delimiter, use_pyarrow_engine, cancelled, row_limit):
    if row_limit == 0:
        return
    positions = [columns.index(name) for name in selected]
    with io.TextIOWrapper(body, encoding="utf-8", newline="") as stream:
        lines = CsvRecordLines(stream)
        reader = csv.reader(lines, delimiter=delimiter, strict=True)
        separator = re.escape(delimiter)
        # csv.reader on Python 3.12 gives quoted and bare blanks the same value.
        # Recover quote information only on records where it can affect a blank.
        field_pattern = re.compile(rf'("(?:[^"]|"")*"|[^{separator}\r\n]*)(?:{separator}|\r\n|\r|\n|$)')
        batch = {name: [] for name in selected}
        batch_size = batch_rows = read_rows = 0
        while not cancelled():
            lines.lines.clear()
            record_start = reader.line_num + 1
            try:
                fields = next(reader) or [""]
            except StopIteration:
                break
            except csv.Error as exc:
                raise ValueError(f"Malformed CSV at data line {record_start}. {exc}") from exc

            if len(fields) != len(columns):
                raise ValueError(
                    f"Malformed CSV at data line {record_start}. "
                    f"Expected {len(columns)} fields, found {len(fields)}."
                )

            if "" in fields:
                raw = "".join(lines.lines)
                if '""' in raw:
                    tokens = islice(field_pattern.finditer(raw), len(fields))
                    fields = [
                        value if value or token[1] == '""' else None
                        for value, token in zip(fields, tokens, strict=True)
                    ]
                else:
                    fields = [value if value else None for value in fields]

            for name, position in zip(selected, positions, strict=True):
                batch[name].append(fields[position])
            batch_size += sum(map(len, lines.lines))
            batch_rows += 1
            read_rows += 1
            if batch_size >= CSV_BATCH_SIZE or batch_rows >= BATCH_ROW_LIMIT or read_rows == row_limit:
                yield _csv_frame(batch, use_pyarrow_engine)
                batch = {name: [] for name in selected}
                batch_size = batch_rows = 0
            if read_rows == row_limit:
                return
        if batch_rows and not cancelled():
            yield _csv_frame(batch, use_pyarrow_engine)


def _csv_frame(data, use_pyarrow_engine):
    if use_pyarrow_engine:
        table = pa.table({name: pa.array(values, type=pa.string()) for name, values in data.items()})
        return table.to_pandas(types_mapper=pd.ArrowDtype)
    return pd.DataFrame(data, dtype=pd.ArrowDtype(pa.string()))


def preview_csv(stream, delimiter_choice, sample_rows=SAMPLE_ROW_LIMIT):
    columns, delimiter, body = prepare_csv(stream, delimiter_choice)
    if body is None:
        return None, delimiter
    with body:
        chunks = list(_iter_csv_frames(body, columns, columns, delimiter, False, lambda: False, sample_rows))
    sample = pd.concat(chunks, ignore_index=True) if chunks else _csv_frame({col: [] for col in columns}, False)
    return sample, delimiter


def iter_csv_chunks(
    stream, included_cols, use_pyarrow_engine, delimiter_choice, cancel_event, *,
    row_limit=None, validate_columns=None,
):
    """Validate complete CSV records before projecting or converting any fields."""
    columns, delimiter, body = prepare_csv(stream, delimiter_choice)
    if body is None:
        if validate_columns is not None:
            validate_columns(columns)
        return

    with body:
        if validate_columns is not None:
            validate_columns(columns)
        present = [col for col in included_cols if col in columns]
        if not present and row_limit is not None:
            present = columns[:1]  # Count these rows toward the existing bounded scan.
        if not present:
            return
        for chunk in _iter_csv_frames(body, columns, present, delimiter, use_pyarrow_engine, cancel_event.is_set, row_limit):
            yield chunk.reindex(columns=included_cols)
