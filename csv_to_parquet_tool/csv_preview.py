import csv
import io
import os
import tarfile
import zipfile

import pandas as pd


def parse_delimiter_choice(raw_choice):
    choice = raw_choice.strip()
    if not choice or choice.lower() == "auto":
        return None
    if choice.startswith(","):
        return ","
    if choice.startswith(";"):
        return ";"
    if choice.startswith("\\t") or choice == "\t":
        return "\t"
    if choice.startswith("|"):
        return "|"
    return choice[0]


def detect_delimiter(sample_bytes):
    """Sniff the CSV delimiter across multiple lines of sample text, falling back to comma."""
    try:
        text = sample_bytes.decode("utf-8", errors="replace")
        sample_lines = [line for line in text.splitlines()[:50] if line.strip()]
        if not sample_lines:
            return ","
        dialect = csv.Sniffer().sniff("\n".join(sample_lines), delimiters=",;\t|")
        return dialect.delimiter
    except Exception:
        return ","


def _read_sample_lines(file_obj, sample_rows):
    lines = []
    for _ in range(sample_rows + 1):
        line = file_obj.readline()
        if not line:
            break
        lines.append(line)
    return b"".join(lines)


def _is_valid_csv_name(name):
    norm = name.replace("\\", "/")
    base = os.path.basename(norm)
    if not base.lower().endswith(".csv"):
        return False
    if base.startswith(".") or base.startswith("._"):
        return False
    if "__MACOSX" in norm.split("/"):
        return False
    return True


def _deduplicate_headers(header):
    """Keep the first occurrence of a column name as-is and append _1, _2, ... to subsequent duplicates."""
    seen = set()
    counts = {}
    resolved = []
    for col in header:
        if col not in seen:
            seen.add(col)
            counts[col] = 0
            resolved.append(col)
        else:
            idx = counts.get(col, 0) + 1
            candidate = f"{col}_{idx}"
            while candidate in seen:
                idx += 1
                candidate = f"{col}_{idx}"
            counts[col] = idx
            seen.add(candidate)
            resolved.append(candidate)
    return resolved


def _read_raw_csv_header(stream, delimiter):
    """Read the first CSV header row without advancing the stream past the header."""
    pos = stream.tell() if (hasattr(stream, "seekable") and stream.seekable()) else None
    buf = bytearray()
    while True:
        chunk = stream.read(4096)
        if not chunk:
            break
        buf.extend(chunk)
        text = buf.decode("utf-8-sig", errors="replace")
        try:
            reader = csv.reader(io.StringIO(text), delimiter=delimiter)
            header = next(reader, None)
            if header is not None and ("\n" in text or "\r" in text):
                if pos is not None:
                    stream.seek(pos)
                return header
        except csv.Error:
            # Incomplete quoted multiline header; keep reading
            continue

    if pos is not None:
        stream.seek(pos)
    if not buf:
        return []
    text = buf.decode("utf-8-sig", errors="replace")
    return next(csv.reader(io.StringIO(text), delimiter=delimiter), [])


def inspect_first_csv(source_path, delimiter_choice="Auto", sample_rows=250):
    """Extract columns, a small sample, and resolved delimiter from a CSV, folder, .zip, or .tar.gz."""
    sample_bytes = b""
    lower = source_path.lower()

    if os.path.isdir(source_path):
        for dirpath, dirnames, filenames in os.walk(source_path):
            dirnames.sort()
            for fname in sorted(filenames):
                full_path = os.path.join(dirpath, fname)
                if _is_valid_csv_name(full_path):
                    with open(full_path, "rb") as f:
                        sample_bytes = _read_sample_lines(f, sample_rows)
                    break
            if sample_bytes:
                break

    elif lower.endswith(".csv"):
        with open(source_path, "rb") as f:
            sample_bytes = _read_sample_lines(f, sample_rows)

    elif lower.endswith(".zip"):
        with zipfile.ZipFile(source_path, "r") as zf:
            for info in zf.infolist():
                if not info.is_dir() and _is_valid_csv_name(info.filename):
                    with zf.open(info, "r") as f:
                        sample_bytes = _read_sample_lines(f, sample_rows)
                    break

    else:
        with tarfile.open(source_path, "r|gz") as tar:
            for member in tar:
                if member.isfile() and _is_valid_csv_name(member.name):
                    f = tar.extractfile(member)
                    if f is not None:
                        sample_bytes = _read_sample_lines(f, sample_rows)
                        break

    if not sample_bytes:
        return [], None, ","

    resolved_delim = parse_delimiter_choice(delimiter_choice) or detect_delimiter(sample_bytes)
    raw_header = _read_raw_csv_header(io.BytesIO(sample_bytes), resolved_delim)
    dedup_cols = _deduplicate_headers(raw_header)

    try:
        df = pd.read_csv(
            io.BytesIO(sample_bytes),
            sep=resolved_delim,
            header=0,
            names=dedup_cols,
            nrows=sample_rows,
            dtype_backend="pyarrow",
        )
    except Exception:
        df = pd.read_csv(
            io.BytesIO(sample_bytes),
            sep=resolved_delim,
            header=0,
            names=dedup_cols,
            nrows=sample_rows,
        )
    return list(df.columns), df, resolved_delim
