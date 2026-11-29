import io
import os
import tarfile
import zipfile

import pandas as pd
import pyarrow as pa
import pyarrow.csv as pacsv

if __package__:
    from .csv_preview import _deduplicate_headers, _is_valid_csv_name, _read_raw_csv_header
else:
    from csv_preview import _deduplicate_headers, _is_valid_csv_name, _read_raw_csv_header


BATCH_ROW_LIMIT = 250_000


class NonSeekableStreamWrapper(io.RawIOBase):
    """Adapts tarfile._Stream so pandas/pyarrow see a valid non-seekable binary stream without buffering in RAM."""

    def __init__(self, stream):
        self._stream = stream

    def readable(self):
        return True

    def seekable(self):
        return False

    def read(self, size=-1):
        return self._stream.read(size)

    def readinto(self, b):
        data = self._stream.read(len(b))
        n = len(data)
        b[:n] = data
        return n


def iter_csv_sources(source_path, cancel_event):
    """Yield (source_name, stream_obj, total_input_bytes, progress_pct_fn) without loading whole files into RAM."""
    lower = source_path.lower()

    if os.path.isdir(source_path):
        csv_files = []
        for dirpath, dirnames, filenames in os.walk(source_path):
            dirnames.sort()
            for fname in sorted(filenames):
                full_path = os.path.join(dirpath, fname)
                if _is_valid_csv_name(full_path):
                    csv_files.append(full_path)

        raw_total = sum(os.path.getsize(p) for p in csv_files)
        total_bytes = max(raw_total, 1)
        completed_bytes = 0

        for fp in csv_files:
            if cancel_event.is_set():
                break
            file_size = os.path.getsize(fp)
            rel_name = os.path.relpath(fp, source_path)
            with open(fp, "rb") as f:
                yield (
                    rel_name,
                    f,
                    raw_total,
                    lambda f_ref=f, base=completed_bytes: min(
                        ((base + f_ref.tell()) / total_bytes) * 100.0, 99.9
                    ),
                )
            completed_bytes += file_size

    elif lower.endswith(".csv"):
        raw_total = os.path.getsize(source_path)
        total_bytes = max(raw_total, 1)
        with open(source_path, "rb") as f:
            yield (
                os.path.basename(source_path),
                f,
                raw_total,
                lambda f_ref=f: min((f_ref.tell() / total_bytes) * 100.0, 99.9),
            )

    elif lower.endswith(".zip"):
        raw_total = os.path.getsize(source_path)
        total_bytes = max(raw_total, 1)
        with open(source_path, "rb") as raw_file:
            with zipfile.ZipFile(raw_file, "r") as zf:
                for info in zf.infolist():
                    if cancel_event.is_set():
                        break
                    if not info.is_dir() and _is_valid_csv_name(info.filename):
                        with zf.open(info, "r") as f:
                            yield (
                                info.filename,
                                f,
                                raw_total,
                                lambda: min((raw_file.tell() / total_bytes) * 100.0, 99.9),
                            )

    else:
        raw_total = os.path.getsize(source_path)
        total_bytes = max(raw_total, 1)
        with open(source_path, "rb") as raw_file:
            with tarfile.open(fileobj=raw_file, mode="r|gz") as tar:
                for member in tar:
                    if cancel_event.is_set():
                        break
                    if member.isfile() and _is_valid_csv_name(member.name):
                        f = tar.extractfile(member)
                        if f is not None:
                            wrapped = io.BufferedReader(NonSeekableStreamWrapper(f), buffer_size=1024 * 1024)
                            try:
                                yield (
                                    member.name,
                                    wrapped,
                                    raw_total,
                                    lambda: min((raw_file.tell() / total_bytes) * 100.0, 99.9),
                                )
                            finally:
                                wrapped.close()
                    tar.members.clear()


def iter_csv_chunks(
    stream,
    included_cols,
    included_set,
    conversions,
    use_pyarrow_engine,
    delimiter,
    cancel_event,
):
    """Stream DataFrame chunks from a CSV file-like object using either PyArrow or pandas C engine."""
    raw_header = _read_raw_csv_header(stream, delimiter)
    if not raw_header:
        return
    dedup_cols = _deduplicate_headers(raw_header)
    has_duplicate_headers = len(dedup_cols) != len(set(raw_header))

    if use_pyarrow_engine:
        # skip_rows=1 + explicit column_names guarantees duplicate CSV headers map cleanly to id, id_1, id_2...
        read_opts = pacsv.ReadOptions(
            use_threads=True,
            block_size=16 * 1024 * 1024,
            skip_rows=1,
            column_names=dedup_cols,
        )
        parse_opts = pacsv.ParseOptions(delimiter=delimiter)
        col_types = {col: pa.string() for col in dedup_cols if col in conversions}
        present_included = [col for col in included_cols if col in dedup_cols]
        if not present_included:
            return

        conv_opts = pacsv.ConvertOptions(
            include_columns=present_included,
            column_types=col_types,
            strings_can_be_null=True,
        )

        try:
            reader = pacsv.open_csv(
                stream,
                read_options=read_opts,
                parse_options=parse_opts,
                convert_options=conv_opts,
            )
        except pa.ArrowInvalid as e:
            if "Empty CSV file" in str(e):
                return
            raise

        for batch in reader:
            if cancel_event.is_set():
                break

            chunk = batch.to_pandas()
            if list(chunk.columns) != included_cols:
                chunk = chunk.reindex(columns=included_cols)

            if len(chunk) > BATCH_ROW_LIMIT:
                for start in range(0, len(chunk), BATCH_ROW_LIMIT):
                    if cancel_event.is_set():
                        break
                    yield chunk.iloc[start : start + BATCH_ROW_LIMIT]
            else:
                yield chunk

    else:
        read_dtypes = {col: str for col in conversions}
        if has_duplicate_headers:
            # Pass deduplicated names explicitly so pandas reads duplicate header columns accurately
            read_kwargs = {
                "sep": delimiter,
                "header": 0,
                "names": dedup_cols,
                "usecols": lambda c: c in included_set,
                "dtype": read_dtypes,
                "chunksize": BATCH_ROW_LIMIT,
            }
        else:
            read_kwargs = {
                "sep": delimiter,
                "usecols": lambda c: c in included_set,
                "dtype": read_dtypes,
                "chunksize": BATCH_ROW_LIMIT,
            }

        try:
            for chunk in pd.read_csv(stream, **read_kwargs):
                if cancel_event.is_set():
                    break
                if list(chunk.columns) != included_cols:
                    chunk = chunk.reindex(columns=included_cols)
                yield chunk
        except pd.errors.EmptyDataError:
            return
