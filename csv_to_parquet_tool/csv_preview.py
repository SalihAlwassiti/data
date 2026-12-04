import csv
import io

SAMPLE_ROW_LIMIT = 10_000
READ_SIZE = 64 * 1024


def parse_delimiter_choice(raw_choice):
    if raw_choice == "\t":
        return "\t"
    choice = raw_choice.strip()
    if not choice or choice.lower() == "auto":
        return None
    if choice.startswith("\\t"):
        return "\t"
    return choice[0]


def detect_delimiter(sample_text):
    """Sniff the CSV delimiter, falling back to a comma."""
    sample_lines = [line for line in sample_text.splitlines()[:50] if line.strip()]
    try:
        return csv.Sniffer().sniff("\n".join(sample_lines), delimiters=",;\t|").delimiter
    except csv.Error:
        # Ragged data rows must not cause Auto to reinterpret a delimited
        # header as one text field.
        def header_width(delimiter):
            reader = csv.reader(io.StringIO(sample_text, newline=""), delimiter=delimiter, strict=True)
            try:
                return len(next((row for row in reader if row), []))
            except csv.Error:
                return 0

        return max(",;\t|", key=header_width)


def deduplicate_headers(header):
    seen = set()
    columns = []
    for index, name in enumerate(header):
        base = str(name) if name is not None and name != "" else f"Unnamed: {index}"
        column = base
        suffix = 1
        while column in seen:
            column = f"{base}_{suffix}"
            suffix += 1
        seen.add(column)
        columns.append(column)
    return columns


class _PrefixedStream(io.RawIOBase):
    """Replay bytes read past the header before consuming the underlying stream."""

    def __init__(self, prefix, stream):
        self.prefix = memoryview(prefix)
        self.stream = stream

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.prefix:
            count = min(len(self.prefix), len(buffer))
            buffer[:count] = self.prefix[:count]
            self.prefix = self.prefix[count:]
            return count
        data = self.stream.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


def prepare_csv(stream, delimiter_choice):
    """Return column names and a buffered stream positioned after the logical CSV header."""
    prefix = stream.read(READ_SIZE)
    at_end = len(prefix) < READ_SIZE
    has_bom = prefix.startswith(b"\xef\xbb\xbf")
    delimiter = parse_delimiter_choice(delimiter_choice)
    while prefix:
        text = prefix.decode("utf-8-sig", errors="surrogateescape")
        resolved = delimiter or detect_delimiter(text)
        reader_stream = io.StringIO(text, newline="")
        reader = csv.reader(reader_stream, delimiter=resolved, strict=True)
        start = 0
        try:
            for header in reader:
                end = reader_stream.tell()
                if not text[start:end].strip():
                    start = end
                    continue
                if end < len(text) or at_end or text.endswith("\n"):
                    header_length = len(text[:end].encode("utf-8", errors="surrogateescape")) + 3 * has_bom
                    body = io.BufferedReader(_PrefixedStream(prefix[header_length:], stream))
                    return deduplicate_headers(header), resolved, body
                break
        except csv.Error as exc:
            if at_end or str(exc) != "unexpected end of data":
                raise
        if at_end:
            break
        read_size = len(prefix)
        extra = stream.read(read_size)
        prefix += extra
        at_end = len(extra) < read_size

    return [], delimiter or ",", None
