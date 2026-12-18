from calendar import monthrange
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from fractions import Fraction
import gzip
import json
import math
from pathlib import Path
import re
import tempfile
import threading

import duckdb

from data_cleaning_tool.duckdb_queries import (
    classify_data_type, csv_numeric_loss, csv_relation_sql, escape_duckdb_glob, infer_csv_schema,
    is_numeric_category, make_unique_alias, quote_ident, quote_literal,
)
from csv_to_parquet_tool.csv_preview import detect_delimiter
from .filter_order import FilterOrder, combine, filter_numbers, map_filter_order, render_filter_order


EXTENSIONS = (".parquet", ".csv", ".tsv", ".csv.gz", ".tsv.gz")
DELIMITERS = {"Auto": None, "Comma": ",", "Tab": "\t", "Semicolon": ";", "Pipe": "|"}
HEADERS = {"First row": True, "No header": False, "Auto": None}
COMPARISONS = {
    "Equals": "=", "Does not equal": "<>", "Greater than": ">", "At least": ">=",
    "Less than": "<", "At most": "<=",
}
NULL_OPERATORS = ("Is NULL", "Is not NULL")
UNARY_OPERATORS = (*NULL_OPERATORS, "Is empty", "Is not empty")
TEXT_OPERATORS = ("Contains", "Starts with", "Is empty", "Is not empty")
MEMBERSHIP_OPERATORS = ("Is any of", "Is none of")
BIGNUM_MAX_DIGITS = 20_201_779
DATE_PARTS = ("Year", "Month", "Day")
CLOCK_PARTS = ("Hour", "Minute", "Second")
PART_FORMATS = {
    "Year": ("YYYY", 1, 9999), "Month": ("MM", 1, 12), "Day": ("DD", 1, 31),
    "Hour": ("HH", 0, 23), "Minute": ("mm", 0, 59), "Second": ("ss", 0, 59),
}
METHODS = ("Count rows", "Count values", "Sum", "Average", "Minimum", "Maximum")
DEFAULT_GROUP_LIMIT = 10
PREVIEW_LIMIT = 200
SCATTER_LIMIT = 1_000
PROFILE_FIELDS = (
    "Column", "Type", "NULLs", "NULL %", "Blanks", "Blank %",
    "Unique (Approx.)", "Unique % (Approx.)", "Zero count", "Zero %",
    "Min", "Max", "Mean", "Median (Approx.)", "Mode & Mode %", "Sample values",
)
PROFILE_PERCENT_COUNTS = {
    "NULL %": "NULLs", "Blank %": "Blanks", "Unique % (Approx.)": "Unique (Approx.)", "Zero %": "Zero count",
}


class Operation:
    """One cancellable DuckDB operation with an isolated spill directory."""

    def __init__(self):
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.connection = None

    def check(self):
        if self.cancelled.is_set():
            raise InterruptedError("Operation cancelled.")

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            if self.connection is not None:
                self.connection.interrupt()

    @contextmanager
    def connect(self):
        self.check()
        with tempfile.TemporaryDirectory(prefix="data-analysis-spill-") as spill:
            con = duckdb.connect(config={"temp_directory": spill, "threads": "4", "preserve_insertion_order": "true"})
            try:
                with self.lock:
                    self.connection = con
                self.check()
                con.execute("SET TimeZone = 'UTC'")
                yield con
                self.check()
            finally:
                with self.lock:
                    self.connection = None
                con.close()


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str

    @property
    def category(self):
        return classify_data_type(self.data_type)

    @property
    def numeric(self):
        return is_numeric_category(self.category) or self.data_type.upper() == "BIGNUM"

    @property
    def scalar(self):
        return self.numeric or self.category in ("text", "temporal", "boolean")

    @property
    def temporal_parts(self):
        data_type = self.data_type.upper()
        if data_type.startswith("TIMESTAMP"):
            return DATE_PARTS + CLOCK_PARTS
        if data_type == "DATE":
            return DATE_PARTS
        if data_type.startswith("TIME"):
            return CLOCK_PARTS
        return ()


def _file_stamp(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino


@dataclass(frozen=True)
class Source:
    path: Path
    relation: str
    columns: tuple[Column, ...]
    row_count: int
    stamp: tuple
    fallback_columns: tuple[str, ...] = ()

    def column(self, name):
        for column in self.columns:
            if column.name == name:
                return column
        raise ValueError(f"Select a column from {self.path.name}.")

    def verify(self):
        if _file_stamp(self.path) != self.stamp:
            raise ValueError("The input file changed. Reopen it before running analysis or exporting a report.")


@dataclass(frozen=True)
class Filter:
    column: str
    operator: str
    value: str = ""
    parts: tuple[str, ...] = ()
    values: tuple[str, ...] = ()

    def description(self):
        field = f"{self.column} ({temporal_format(self.parts)})" if self.parts else self.column
        base = f"{field} {self.operator.lower()}"
        if self.operator in MEMBERSHIP_OPERATORS:
            return f"{base} ({', '.join(repr(value) for value in self.values)})"
        return base if self.operator in UNARY_OPERATORS else f"{base} {self.value!r}"


def temporal_format(parts):
    date = "-".join(PART_FORMATS[part][0] for part in DATE_PARTS if part in parts)
    clock = ":".join(PART_FORMATS[part][0] for part in CLOCK_PARTS if part in parts)
    return " ".join(segment for segment in (date, clock) if segment)


def filter_operators(column):
    """List the available operators, with the default first."""
    if column.category == "text":
        return ("Contains", "Starts with", "Equals", "Does not equal", *MEMBERSHIP_OPERATORS, *UNARY_OPERATORS)
    if column.category == "boolean":
        return ("Equals", "Does not equal", *NULL_OPERATORS)
    if column.numeric:
        return ("Equals", "Does not equal", "Greater than", "Less than", "At most", "At least", *MEMBERSHIP_OPERATORS, *NULL_OPERATORS)
    if column.scalar:
        return (*COMPARISONS, *NULL_OPERATORS)
    return NULL_OPERATORS


def quick_filters(column, value):
    """Build editable filters from an exact preview cell value."""
    if value is None:
        return (Filter(column.name, "Is NULL"), Filter(column.name, "Is not NULL"))
    if not column.scalar:
        return (Filter(column.name, "Is not NULL"), Filter(column.name, "Is NULL"))
    if column.category == "text" and value == "":
        return (Filter(column.name, "Is empty"), Filter(column.name, "Is not empty"))
    return (Filter(column.name, "Equals", str(value)), Filter(column.name, "Does not equal", str(value)))


@dataclass(frozen=True)
class Scope:
    source: Source
    filters: tuple[Filter, ...] = ()
    order: FilterOrder | None = None

    def numbered_filters(self):
        referenced = set(filter_numbers(self.order)) if self.order is not None else None
        return {
            number: rule
            for number, rule in enumerate(self.filters, start=1)
            if (referenced is None or number in referenced)
            and (rule.operator not in MEMBERSHIP_OPERATORS or rule.values)
        }

    @property
    def active_filters(self):
        return tuple(self.numbered_filters().values())

    def effective_order(self, numbers):
        if self.order is None:
            return combine("AND", numbers)
        return map_filter_order(self.order, {number: number for number in numbers})

    def filter_description(self):
        filters = self.numbered_filters()
        if self.order is None:
            return " and ".join(rule.description() for rule in filters.values()) or "All rows"
        return render_filter_order(
            self.effective_order(filters), lambda number: filters[number].description(),
        ) or "All rows"


@dataclass(frozen=True)
class Table:
    headers: tuple[str, ...]
    rows: tuple[tuple, ...]
    decimal_places: int | None = None

    @property
    def display_rows(self):
        if self.decimal_places is None:
            return self.rows
        return tuple(
            tuple(
                f"{value:.{self.decimal_places}f}" if isinstance(value, (float, Decimal)) else value
                for value in row
            )
            for row in self.rows
        )


@dataclass(frozen=True)
class PreviewTable(Table):
    temporal_text: tuple[tuple[int, tuple[str | None, ...]], ...] = ()

    def filter_value(self, row, column):
        # DuckDB's text form preserves nanoseconds and infinite dates that Python's temporal types lose.
        for index, values in self.temporal_text:
            if index == column:
                return values[row]
        return self.rows[row][column]


@dataclass(frozen=True)
class Chart:
    kind: str
    x_label: str
    y_label: str
    points: tuple[tuple, ...]


@dataclass(frozen=True)
class Analysis:
    title: str
    scope: Scope
    row_count: int
    table: Table
    notes: tuple[str, ...] = ()
    chart: Chart | None = None


def _csv_scan(con, path_sql, delimiter, header):
    settings = ["skip=0", "comment=''", "quote='\"'", "escape='\"'"]
    if delimiter is not None:
        settings.append(f"delim={quote_literal(delimiter)}")
    if header is not None:
        settings.append(f"header={'true' if header else 'false'}")
    sniff, sampled_types = infer_csv_schema(con, path_sql, settings)
    columns = tuple(Column(col["name"], col["type"]) for col in sniff["Columns"])
    if not columns:
        raise ValueError("The CSV file has no columns.")

    schema = dict.fromkeys((col.name for col in columns), "VARCHAR")
    relation = csv_relation_sql(path_sql, sniff, schema, allow_quoted_nulls=False)
    return relation, columns, sniff, sampled_types


def _csv_cast(column, sniff):
    name = quote_ident(column.name)
    value = f"NULLIF({name}, '')"
    if column.data_type.upper() == "DATE":
        date_format = sniff.get("DateFormat")
    elif column.data_type.upper().startswith("TIMESTAMP"):
        date_format = sniff.get("TimestampFormat")
    else:
        date_format = None
    if date_format:
        value = f"try_strptime({value}, {quote_literal(date_format)})"
    return f"TRY_CAST({value} AS {column.data_type})"


def _open_csv(con, path_sql, delimiter, header):
    raw, inferred, sniff, sampled_types = _csv_scan(con, path_sql, delimiter, header)
    tests = ["COUNT(*)"]
    casts = {}
    for column in inferred:
        if column.scalar and column.category != "text":
            name = quote_ident(column.name)
            cast = _csv_cast(column, sniff)
            casts[column.name] = cast
            invalid = f"({cast} IS NULL AND {name} IS NOT NULL AND {name} <> '')"
            if column.numeric:
                invalid += f" OR {csv_numeric_loss(name, column.category)}"
            tests.append(f"COUNT_IF({invalid})")

    row_count, *failures = con.execute(f"SELECT {', '.join(tests)} FROM {raw}").fetchall()[0]
    rejected = {name for name, count in zip(casts, failures, strict=True) if count}
    effective = []
    projection = []
    for column in inferred:
        name = quote_ident(column.name)
        if column.name in casts and column.name not in rejected:
            effective.append(column)
            projection.append(f"{casts[column.name]} AS {name}")
        else:
            effective.append(Column(column.name, "VARCHAR"))
            projection.append(name)
            if sampled_types.get(column.name, "VARCHAR") != "VARCHAR":
                rejected.add(column.name)
    fallback_columns = tuple(col.name for col in effective if col.name in rejected)
    return f"(SELECT {', '.join(projection)} FROM {raw})", tuple(effective), row_count, fallback_columns


def open_source(con, source_path, delimiter_choice="Auto", header_choice="First row"):
    path = Path(source_path).resolve(strict=True)
    if not path.is_file() or not path.name.lower().endswith(EXTENSIONS):
        raise ValueError("Select a Parquet, CSV, TSV, or gzip-compressed CSV/TSV file.")
    stamp = _file_stamp(path)
    path_sql = quote_literal(escape_duckdb_glob(path.as_posix()))
    if path.suffix.lower() == ".parquet":
        relation = f"read_parquet({path_sql})"
        desc = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
        columns = tuple(Column(row[0], row[1]) for row in desc)
        row_count = con.execute(f"SELECT COUNT(*) FROM {relation}").fetchall()[0][0]
        rejected = ()
    else:
        delimiter = DELIMITERS[delimiter_choice]
        if delimiter is None and path.name.lower().endswith((".tsv", ".tsv.gz")):
            delimiter = "\t"
        elif delimiter is None:
            opener = gzip.open if path.suffix.lower() == ".gz" else open
            with opener(path, "rb") as stream:
                delimiter = detect_delimiter(stream.read(65_536).decode("utf-8-sig", errors="surrogateescape"))
        relation, columns, row_count, rejected = _open_csv(con, path_sql, delimiter, HEADERS[header_choice])
    source = Source(path, relation, columns, row_count, stamp, rejected)
    source.verify()
    return source


def _filter_decimal(column, text):
    try:
        value = Decimal(text)
        if not value.is_finite():
            raise InvalidOperation
    except InvalidOperation as exc:
        raise ValueError(f"{text!r} is not valid for {column.name} ({column.data_type}).") from exc
    return value


def _integer_comparison(con, column, comparison, text):
    name = quote_ident(column.name)
    value = _filter_decimal(column, text)
    bound = value.to_integral_value(rounding=ROUND_FLOOR)
    if value != bound:
        if comparison in ("=", "<>"):
            return ("FALSE" if comparison == "=" else f"{name} IS NOT NULL"), []
        # On an integer domain, values below a fractional bound are at most its floor.
        comparison = "<=" if comparison in ("<", "<=") else ">"

    # Native integer types have at most 39 digits, even when the input uses scientific notation.
    if bound.copy_abs() < 10**39:
        parameter = str(int(bound))
        if con.execute(f"SELECT TRY_CAST(? AS {column.data_type}) IS NOT NULL", [parameter]).fetchall()[0][0]:
            return f"{name} {comparison} CAST(? AS {column.data_type})", [parameter]

    # A bound outside the column's range sorts above or below every non-NULL value.
    matches = comparison in (("<>", ">", ">=") if bound < 0 else ("<>", "<", "<="))
    return (f"{name} IS NOT NULL" if matches else "FALSE"), []


def _temporal_comparison(column, rule, name):
    parts = tuple(part for part in column.temporal_parts if part in rule.parts)
    if len(parts) != len(rule.parts):
        raise ValueError(f"Select available date or time parts for {column.name}.")
    value_format = temporal_format(parts)
    pattern = re.sub(r"[A-Za-z]+", lambda match: f"([0-9]{{{len(match[0])}}})", value_format)
    match = re.fullmatch(pattern, rule.value.strip())
    error = f"Enter a valid {value_format} value for {column.name}."
    if not match:
        raise ValueError(error)
    values = dict(zip(parts, map(int, match.groups())))
    for part, value in values.items():
        _, minimum, maximum = PART_FORMATS[part]
        if not minimum <= value <= maximum:
            raise ValueError(error)
    if "Month" in values and "Day" in values:
        if values["Day"] > monthrange(values.get("Year", 2000), values["Month"])[1]:
            raise ValueError(error)

    extracts = [f"date_part('{part.lower()}', {name})" for part in parts]
    present = " AND ".join(f"{extract} IS NOT NULL" for extract in extracts)
    operator = COMPARISONS[rule.operator]
    if len(parts) == 1:
        return f"{extracts[0]} {operator} ?", list(values.values())
    placeholders = ", ".join("?" for _ in parts)
    predicate = f"row({', '.join(extracts)}) {operator} row({placeholders})"
    return f"({present} AND {predicate})", list(values.values())


def _membership(con, column, name, rule):
    positive = rule.operator == "Is any of"
    values = list(rule.values)
    value_rows = "unnest(?::VARCHAR[]) AS choices(value)"
    cast = f"TRY_CAST(value AS {column.data_type})"
    if column.category == "integer" or column.data_type.upper() == "BIGNUM":
        bounds = [_filter_decimal(column, text) for text in values]
        if column.category == "integer":
            bounds = [bound for bound in bounds if bound.copy_abs() < 10**39]
        else:
            bounds = [bound for bound in bounds if bound.is_zero() or bound.adjusted() < BIGNUM_MAX_DIGITS]
        values = [format(bound.to_integral_value(), "f") for bound in bounds if bound == bound.to_integral_value()]
        if not values:
            return ("FALSE" if positive else f"{name} IS NOT NULL"), []
        # Nonrepresentable integers cannot equal a value in the column.
        query = f"SELECT {cast} FROM {value_rows} WHERE {cast} IS NOT NULL"
    elif column.category == "decimal":
        parsed = con.execute(f"SELECT value, CAST({cast} AS VARCHAR) FROM {value_rows}", [values]).fetchall()
        # Compare at the column's precision without matching rounded values.
        values = []
        for text, exact in parsed:
            bound = _filter_decimal(column, text)
            if exact is not None and Decimal(exact) == bound:
                values.append(text)
        if not values:
            return ("FALSE" if positive else f"{name} IS NOT NULL"), []
        query = f"SELECT {cast} FROM {value_rows}"
    elif column.numeric:
        invalid = con.execute(f"SELECT value FROM {value_rows} WHERE {cast} IS NULL LIMIT 1", [values]).fetchone()
        if invalid:
            raise ValueError(f"{invalid[0]!r} is not valid for {column.name} ({column.data_type}).")
        query = f"SELECT {cast} FROM {value_rows}"
    elif column.category == "text":
        query = f"SELECT value FROM {value_rows}"
    else:
        raise ValueError(f"{rule.operator} requires a number or text column.")
    operator = "IN" if positive else "NOT IN"
    return f"({name} IS NOT NULL AND {name} {operator} ({query}))", [values]


def _filter_predicate(con, source, rule):
    column = source.column(rule.column)
    name = quote_ident(column.name)
    op = rule.operator
    if op in NULL_OPERATORS:
        return f"{name} {op.upper()}", []
    if op in MEMBERSHIP_OPERATORS:
        return _membership(con, column, name, rule)
    if rule.parts and op in COMPARISONS:
        return _temporal_comparison(column, rule, name)
    if op in TEXT_OPERATORS:
        if column.category != "text":
            raise ValueError(f"{op} requires a text column. {column.name} is {column.data_type}.")
        if op == "Is empty":
            return f"{name} = ''", []
        if op == "Is not empty":
            return f"{name} <> ''", []
        function = "contains" if op == "Contains" else "starts_with"
        return f"{function}({name}, ?)", [rule.value]
    if op not in COMPARISONS:
        raise ValueError("Select a filter operator from the list.")
    if not column.scalar:
        raise ValueError(f"{column.name} supports only NULL filters.")
    comparison = COMPARISONS[op]
    if column.category == "integer":
        return _integer_comparison(con, column, comparison, rule.value)
    if column.category != "text":
        parsed = con.execute(f"SELECT TRY_CAST(? AS {column.data_type})", [rule.value]).fetchall()[0][0]
        if parsed is None:
            raise ValueError(f"{rule.value!r} is not valid for {column.name} ({column.data_type}).")
    return f"{name} {comparison} CAST(? AS {column.data_type})", [rule.value]


def _scoped_from(con, scope):
    scope.source.verify()
    predicates = {}
    params = []
    for number, rule in scope.numbered_filters().items():
        predicates[number] = _filter_predicate(con, scope.source, rule)

    def render(number):
        predicate, values = predicates[number]
        params.extend(values)
        return predicate

    expression = render_filter_order(scope.effective_order(predicates), render)
    where = f" WHERE {expression}" if expression else ""
    return f"FROM {scope.source.relation} AS analysis_source{where}", params


def _row_count(con, scope, clause, params):
    if not scope.active_filters:
        return scope.source.row_count
    return con.execute(f"SELECT COUNT(*) {clause}", params).fetchall()[0][0]


def preview(con, scope, sort_order=()):
    clause, params = _scoped_from(con, scope)
    ordering = []
    seen = set()
    for name, direction in sort_order:
        scope.source.column(name)
        if name in seen or direction not in ("ASC", "DESC"):
            raise ValueError("Choose distinct sort columns and valid sort directions.")
        seen.add(name)
        ordering.append(f"analysis_source.{quote_ident(name)} {direction} NULLS LAST")
    sort_sql = f" ORDER BY {', '.join(ordering)}" if ordering else ""

    columns = scope.source.columns
    temporal = [(index, column.name) for index, column in enumerate(columns) if column.category == "temporal"]
    select = ["analysis_source.*"]
    select.extend(f"CAST(analysis_source.{quote_ident(name)} AS VARCHAR)" for _, name in temporal)
    values = con.execute(f"SELECT {', '.join(select)} {clause}{sort_sql} LIMIT {PREVIEW_LIMIT}", params).fetchall()
    rows = tuple(row[:len(columns)] for row in values)
    temporal_text = tuple(
        (index, tuple(row[len(columns) + offset] for row in values))
        for offset, (index, _) in enumerate(temporal)
    )
    count = _row_count(con, scope, clause, params)
    scope.source.verify()
    return count, PreviewTable(tuple(col.name for col in columns), rows, temporal_text=temporal_text)


def _finite(column, *, as_double=False):
    name = quote_ident(column.name)
    value = f"TRY_CAST({name} AS DOUBLE)"
    return f"CASE WHEN isfinite({value}) THEN {value if as_double else name} END"


def _profile_aggregates(column, string_lengths):
    name = quote_ident(column.name)
    aggregates = {
        "NULLs": f"COUNT(*) - COUNT({name})",
        "Unique (Approx.)": f"LEAST(approx_count_distinct({name}), COUNT({name}))",
        "Mode & Mode %": (
            f"list_max(list_transform(map_entries(histogram({name})), "
            "lambda entry: struct_pack(frequency := entry.value, value := entry.key)))"
        ),
        "Sample values": f"arg_min({name}, random(), 3)",
    }
    if column.category == "text":
        aggregates["Blanks"] = f"COALESCE(COUNT_IF(regexp_matches({name}, '^\\s*$')), 0)"
        if string_lengths:
            length = f"length({name})"
            aggregates.update({
                "Min": f"MIN({length})", "Max": f"MAX({length})", "Mean": f"AVG({length})",
                "Median (Approx.)": f"approx_quantile(CAST({length} AS DOUBLE), 0.5)",
            })
    elif column.numeric:
        finite = _finite(column)
        numeric = _finite(column, as_double=True)
        aggregates.update({
            "Zero count": f"COALESCE(COUNT_IF({name} = 0), 0)",
            "Min": f"MIN({finite})", "Max": f"MAX({finite})", "Mean": f"AVG({numeric})",
            "Median (Approx.)": f"approx_quantile({numeric}, 0.5)",
        })
    elif column.category == "temporal":
        aggregates.update({"Min": f"MIN({name})", "Max": f"MAX({name})"})
    return aggregates


def _profile_percent(value, count):
    if value == "-":
        return value
    percent = 100 * value / count if count else 0
    return f"{percent:.4f}".rstrip("0").rstrip(".") + "%"


def _profile_sample(value, column):
    if isinstance(value, str) and not column.numeric:
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (float, Decimal)):
        return f"{value:.4f}"
    return str(value)


def profile(con, scope, column_names=None, fields=PROFILE_FIELDS, string_lengths=False):
    fields = tuple(fields)
    columns = scope.source.columns if column_names is None else tuple(scope.source.column(name) for name in column_names)
    if not columns or not fields:
        raise ValueError("Select at least one profile row and one profile column.")
    if len(set(fields)) != len(fields) or any(field not in PROFILE_FIELDS for field in fields):
        raise ValueError("Choose valid, distinct profile columns.")
    if len(set(column.name for column in columns)) != len(columns):
        raise ValueError("Choose distinct source columns for the profile.")

    clause, params = _scoped_from(con, scope)
    requested = tuple(dict.fromkeys(
        PROFILE_PERCENT_COUNTS.get(field, field) for field in fields if field not in ("Column", "Type")
    ))
    expressions = ["COUNT(*)"]
    for column in columns:
        aggregates = _profile_aggregates(column, string_lengths)
        expressions.extend(aggregates.get(field, "'-'") for field in requested)

    count, *values = con.execute(f"SELECT {', '.join(expressions)} {clause}", params).fetchall()[0]
    rows = []
    stride = len(requested)
    for index, column in enumerate(columns):
        statistics = dict(zip(requested, values[index * stride:(index + 1) * stride]))
        statistics.update({"Column": column.name, "Type": column.data_type})
        for field in fields:
            if field in PROFILE_PERCENT_COUNTS:
                statistics[field] = _profile_percent(statistics[PROFILE_PERCENT_COUNTS[field]], count)
        mode = statistics.get("Mode & Mode %")
        if mode is not None:
            statistics["Mode & Mode %"] = (
                f"{_profile_percent(mode['frequency'], count)} {_profile_sample(mode['value'], column)}"
            )
        samples = statistics.get("Sample values")
        if samples is not None:
            statistics["Sample values"] = ", ".join(_profile_sample(value, column) for value in samples)
        rows.append(tuple(statistics[field] for field in fields))

    notes = []
    if any(field in PROFILE_PERCENT_COUNTS or field == "Mode & Mode %" for field in fields):
        notes.append("Percentages use all rows in the active scope.")
    if any(field in fields for field in ("Blanks", "Blank %")):
        notes.append("Blanks include empty or whitespace-only text.")
    if any(field in fields for field in ("Unique (Approx.)", "Unique % (Approx.)", "Mode & Mode %", "Sample values")):
        notes.append("Unique counts, modes, and samples exclude NULL.")
    if "Sample values" in fields:
        notes.append("Samples show up to three random non-NULL values.")
    if any(field in fields for field in ("Min", "Max", "Mean", "Median (Approx.)")):
        notes.append("Numeric min, max, mean, and median exclude NaN and infinity.")
        if string_lengths:
            notes.append("Text min, max, mean, and median describe character lengths.")
    scope.source.verify()
    return Analysis(
        "Column profile", scope, count,
        Table(fields, tuple(rows), decimal_places=4), tuple(notes),
    )


@dataclass(frozen=True)
class Aggregation:
    column: str | None
    method: str


def aggregation_methods(column):
    if column is None:
        return ("Count rows",)
    if column.numeric:
        return METHODS[1:]
    if column.scalar:
        return ("Count values", "Minimum", "Maximum")
    return ("Count values",)


def group_limit(text):
    try:
        limit = int(text.strip()) if text.strip() else DEFAULT_GROUP_LIMIT
    except ValueError as exc:
        raise ValueError("Enter a positive whole number for Show.") from exc
    if not 1 <= limit <= 2**63 - 1:
        raise ValueError("Enter a positive whole number for Show.")
    return limit


def group_summary(con, scope, group_names, aggregations, limit=DEFAULT_GROUP_LIMIT, sort_order=()):
    group_names = tuple(group_names)
    aggregations = tuple(aggregations)
    groups = tuple(scope.source.column(name) for name in group_names)
    if not groups or not all(group.scalar for group in groups) or len(set(group_names)) != len(groups):
        raise ValueError("Choose one or more distinct text, numeric, Boolean, or temporal group columns.")
    if not aggregations:
        raise ValueError("Add at least one aggregation.")
    if not isinstance(limit, int) or not 1 <= limit <= 2**63 - 1:
        raise ValueError("Enter a positive whole number for Show.")

    headers = [group.name for group in groups]
    expressions = [quote_ident(group.name) for group in groups]
    numeric_statistics = False
    for aggregation in aggregations:
        column = scope.source.column(aggregation.column) if aggregation.column is not None else None
        method = aggregation.method
        if method not in aggregation_methods(column):
            raise ValueError(f"Choose a supported aggregation for {aggregation.column or 'all rows'}.")
        if method == "Count rows":
            expression, label = "COUNT(*)", method
        else:
            label = f"{method} of {column.name}"
            name = quote_ident(column.name)
            if method == "Count values":
                expression = f"COUNT({name})"
            else:
                function = {"Sum": "SUM", "Average": "AVG", "Minimum": "MIN", "Maximum": "MAX"}[method]
                value = _finite(column) if column.numeric else name
                numeric_statistics = numeric_statistics or column.numeric
                expression = f"{function}({value})"
        headers.append(make_unique_alias(label, headers))
        expressions.append(expression)

    group_positions = tuple(range(1, len(groups) + 1))
    seen = set()
    ordering = []
    for name, direction in sort_order:
        if name not in headers or name in seen or direction not in ("ASC", "DESC"):
            raise ValueError("Choose distinct result columns and valid sort directions.")
        seen.add(name)
        ordering.append(f"{headers.index(name) + 1} {direction} NULLS LAST")
    ordering.extend(f"{position} ASC NULLS LAST" for position in group_positions if headers[position - 1] not in seen)
    group_by = ", ".join(map(str, group_positions))
    clause, params = _scoped_from(con, scope)
    result = con.execute(
        f"SELECT {', '.join(expressions)}, COUNT(*) OVER (), SUM(COUNT(*)) OVER () "
        f"{clause} GROUP BY {group_by} ORDER BY {', '.join(ordering)} LIMIT ?", [*params, limit],
    ).fetchall()
    scope.source.verify()
    total_groups = result[0][-2] if result else 0
    scope_rows = result[0][-1] if result else 0
    rows = tuple(row[:-2] for row in result)
    notes = [f"Showing {len(rows):,} of {total_groups:,} groups."]
    if any(aggregation.method == "Count values" for aggregation in aggregations):
        notes.append("Count values excludes NULL.")
    if numeric_statistics:
        notes.append("Numeric aggregations other than counts exclude NaN and infinity.")
    return Analysis(
        f"Aggregations by {', '.join(group_names)}", scope, scope_rows, Table(tuple(headers), rows), tuple(notes),
    )


def correlation(con, scope, x_name, y_name):
    x, y = scope.source.column(x_name), scope.source.column(y_name)
    if not x.numeric or not y.numeric or x == y:
        raise ValueError("Select two different numeric columns.")
    clause, params = _scoped_from(con, scope)
    pairs = f"SELECT {_finite(x, as_double=True)} AS x, {_finite(y, as_double=True)} AS y {clause}"
    count, paired, coefficient = con.execute(
        f"SELECT COUNT(*), COUNT_IF(x IS NOT NULL AND y IS NOT NULL), corr(x, y) FROM ({pairs})", params,
    ).fetchall()[0]
    if coefficient is not None and not math.isfinite(coefficient):
        coefficient = None
    rows = con.execute(
        f"SELECT x, y FROM ({pairs}) WHERE x IS NOT NULL AND y IS NOT NULL LIMIT {SCATTER_LIMIT}", params,
    ).fetchall()
    scope.source.verify()
    notes = [
        "Pearson r uses all finite pairs in the filtered data.",
        f"The scatter plot uses the first {len(rows):,} finite pairs in source order.",
    ]
    if coefficient is None:
        notes.append("Correlation requires at least two usable pairs and variation in both columns.")
    return Analysis(
        f"Correlation of {x.name} and {y.name}", scope, count,
        Table(("X", "Y", "Finite pairs", "Pearson r"), ((x.name, y.name, paired or 0, coefficient),)),
        tuple(notes), Chart("scatter", x.name, y.name, tuple(rows)) if rows else None,
    )


def distribution(con, scope, column_name, bins=20):
    column = scope.source.column(column_name)
    if not column.numeric or not isinstance(bins, int) or not 1 <= bins <= 100:
        raise ValueError("Select a numeric column and between 1 and 100 bins.")
    clause, params = _scoped_from(con, scope)
    source = f"SELECT {_finite(column, as_double=True)} AS v {clause}"
    count, valid, low, high = con.execute(f"SELECT COUNT(*), COUNT(v), MIN(v), MAX(v) FROM ({source})", params).fetchall()[0]
    rows = ()
    if valid:
        if low == high:
            rows = ((low, high, valid),)
        else:
            left, span = Fraction(low), Fraction(high) - Fraction(low)
            edges = [float(left + span * index / bins) for index in range(bins + 1)]
            # DuckDB's histogram closes intervals on the right. Negating values and
            # lower bounds gives the displayed intervals their inclusive left edges.
            counts = con.execute(
                f"SELECT histogram(-v, ?::DOUBLE[]) FROM ({source}) WHERE v IS NOT NULL",
                [[-edge for edge in edges[:-1]], *params],
            ).fetchall()[0][0]
            rows = tuple(
                (a, b, counts.get(-a, 0) if a < b or index == bins - 1 else 0)
                for index, (a, b) in enumerate(zip(edges, edges[1:]))
            )
    scope.source.verify()
    notes = (f"{count - valid:,} NULL or non-finite values excluded. The last interval includes its upper bound.",)
    return Analysis(
        f"Distribution of {column.name}", scope, count, Table(("Lower bound", "Upper bound", "Count"), rows),
        notes, Chart("histogram", column.name, "Count", rows) if rows else None,
    )
