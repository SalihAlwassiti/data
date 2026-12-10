from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

if __package__:
    from .duckdb_queries import (
        classify_data_type, empty_collection_sql, is_numeric_category, make_unique_alias, quote_ident, quote_literal,
    )
else:
    from duckdb_queries import (
        classify_data_type, empty_collection_sql, is_numeric_category, make_unique_alias, quote_ident, quote_literal,
    )


FIRST_OCCURRENCE = "First occurrence"
KEEP_ORIGINAL = "Keep Original"
CAST_TYPES = {
    KEEP_ORIGINAL: None,
    "Integer": "BIGINT",
    "Float": "DOUBLE",
    "Decimal": "DECIMAL(38, 10)",
    "Boolean": "BOOLEAN",
    "Date": "DATE",
    "Timestamp": "TIMESTAMP",
    "Text": "VARCHAR",
}
FILL_OPTIONS = ("None", "Constant", "Average", "Median", "Min", "Max", "Backward", "Forward")
FORMATTED_CASTS = ("Date", "Timestamp")
REPLACE_CATEGORIES = {"text", "integer", "float", "decimal", "temporal", "boolean"}
QUOTED_TOKEN = r"'((?:''|\\'|[^'])*)'"
QUOTED_VALUE = re.compile(QUOTED_TOKEN)
SPACE = re.compile(r"\s*")


def parse_quoted_values(text, label):
    """Read single-quoted values, preserving their literal spaces and commas."""
    items = []
    pos = SPACE.match(text).end()
    if pos == len(text):
        return items
    while True:
        match = QUOTED_VALUE.match(text, pos)
        if not match:
            raise ValueError(f"{label}: use single quotes around each value, for example 'banana', 'test'.")
        items.append(re.sub(r"''|\\'", "'", match[1]))
        pos = SPACE.match(text, match.end()).end()
        if pos == len(text):
            return items
        if text[pos] != ",":
            raise ValueError(f"{label}: separate single-quoted values with commas.")
        pos = SPACE.match(text, pos + 1).end()


def parse_null_tokens(raw_text):
    return list(dict.fromkeys(parse_quoted_values(raw_text, "Null Values")))


def parse_find_replace_pairs(col_name, find_raw, replace_raw):
    find = parse_quoted_values(find_raw, f"Column '{col_name}', Find")
    replace = parse_quoted_values(replace_raw, f"Column '{col_name}', Replace With")
    if len(find) == 1 and not replace:
        replace = [""]
    if len(find) != len(replace):
        raise ValueError(
            f"Column '{col_name}': Find has {len(find)} value(s) and Replace With has "
            f"{len(replace)}. Enter matching numbers of values."
        )
    return list(zip(find, replace))


def row_value(row, key, default=False):
    variable = row.get(key)
    return variable.get() if variable is not None else default


def output_type(row):
    return CAST_TYPES[row_value(row, "cast_var", KEEP_ORIGINAL)] or row["duck_type"]


def fill_choices(row):
    category = classify_data_type(output_type(row))
    if category == "text" or is_numeric_category(category):
        return list(FILL_OPTIONS)
    return [choice for choice in FILL_OPTIONS if choice not in ("Average", "Median")]


def rule_applies(row, key):
    category = row["category"]
    if key == "ws_var":
        return category == "text"
    as_text = category == "text" or (
        category in REPLACE_CATEGORIES and bool(row_value(row, "find_var", "").strip())
    )
    if key in ("lower_var", "upper_var"):
        return as_text
    if key == "empty_var":
        return as_text or category == "list_or_map"
    if key == "null_var":
        return as_text or category in REPLACE_CATEGORIES
    return True


def date_dedup_options(rows):
    options = {FIRST_OCCURRENCE: (None, "ASC")}
    for row in rows:
        if row_value(row, "keep_var") and classify_data_type(output_type(row)) == "temporal":
            name = row["col"]
            options[f"{name} (first)"] = (name, "ASC")
            options[f"{name} (last)"] = (name, "DESC")
    return options


FILTER_TOKEN = re.compile(
    rf"{QUOTED_TOKEN}|([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r"|([a-zA-Z_][a-zA-Z_0-9]*)|(>=|<=|!=|<>|[=<>(),])"
)


@dataclass
class Filter:
    column: str
    duck_type: str
    sql: str
    casts: tuple

    def validate(self, con):
        try:
            if self.casts:
                con.execute(f"SELECT {', '.join(self.casts)}").fetchall()
            column = quote_ident(self.column)
            con.execute(
                f"EXPLAIN SELECT 1 FROM (SELECT NULL::{self.duck_type} AS {column}) WHERE {self.sql}"
            ).fetchall()
        except Exception as exc:
            raise ValueError(f"Column '{self.column}', Filtering: {exc}") from exc


class FilterParser:
    """Parse predicates on the current column using SQL operators and literal values."""

    def __init__(self, raw, name, duck_type):
        self.column = quote_ident(name)
        self.duck_type = duck_type
        self.category = classify_data_type(duck_type)
        self.casts = []
        self.tokens = []
        pos = 0
        while pos < len(raw):
            match = FILTER_TOKEN.match(raw, pos)
            if not match:
                raise ValueError(f"Unexpected input near {raw[pos:pos + 24]!r}.")
            quoted, number, word, punctuation = match.groups()
            if quoted is not None:
                self.tokens.append(("string", quote_literal(quoted.replace("''", "'").replace("\\'", "'"))))
            elif number is not None:
                self.tokens.append(("number", number))
            else:
                self.tokens.append(("operator", word.upper() if word else punctuation))
            pos = SPACE.match(raw, match.end()).end()
        self.tokens.reverse()

    def peek(self):
        if self.tokens and self.tokens[-1][0] == "operator":
            return self.tokens[-1][1]
        return None

    def take(self, *values):
        if self.peek() in values:
            return self.tokens.pop()[1]
        return None

    def expect(self, value):
        if not self.take(value):
            raise ValueError(f"Expected {value}.")

    def literal(self, *, pattern=False):
        if not self.tokens:
            raise ValueError("Expected a literal value.")
        kind, value = self.tokens.pop()
        if pattern and kind != "string":
            raise ValueError("LIKE expects a single-quoted pattern.")
        if kind == "operator" and value not in {"TRUE", "FALSE", "NULL"}:
            raise ValueError(f"Expected a literal value near {value!r}. Put text in single quotes.")
        if kind == "string" and not pattern and self.category in REPLACE_CATEGORIES - {"text"}:
            value = f"CAST({value} AS {self.duck_type})"
            self.casts.append(value)
        return value

    def predicate(self):
        if self.take("("):
            expr = self.expression()
            self.expect(")")
            return f"({expr})"
        if self.take("NOT"):
            return f"NOT ({self.predicate()})"
        col = self.column
        if comparison := self.take(">", ">=", "<", "<=", "=", "!=", "<>"):
            return f"{col} {comparison} {self.literal()}"
        if self.take("IS"):
            negated = "NOT " if self.take("NOT") else ""
            self.expect("NULL")
            return f"{col} IS {negated}NULL"
        negated = "NOT " if self.take("NOT") else ""
        if self.take("BETWEEN"):
            low = self.literal()
            self.expect("AND")
            return f"{col} {negated}BETWEEN {low} AND {self.literal()}"
        if self.take("IN"):
            self.expect("(")
            items = [self.literal()]
            while self.take(","):
                items.append(self.literal())
            self.expect(")")
            return f"{col} {negated}IN ({', '.join(items)})"
        if self.take("LIKE"):
            return f"{col} {negated}LIKE {self.literal(pattern=True)}"
        raise ValueError("Enter a condition such as > 10, = 'Test', BETWEEN 1 AND 5, or IS NULL.")

    def expression(self):
        expr = [self.predicate()]
        while conjunction := self.take("AND", "OR"):
            expr.extend((conjunction, self.predicate()))
        return " ".join(expr)


def parse_filter(raw, name, duck_type):
    try:
        parser = FilterParser(raw, name, duck_type)
        sql = parser.expression()
        if parser.tokens:
            raise ValueError("Unexpected input after the condition. Use AND or OR to join conditions.")
        return Filter(name, duck_type, sql, tuple(dict.fromkeys(parser.casts)))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Column '{name}', Filtering: {exc}") from exc


@dataclass
class CleaningPlan:
    columns: list
    row_id: str
    ctes: list
    steps: list
    filters: list
    needs_sort: bool = False

    def add(self, name, body, descriptions=(), *, may_reorder=False):
        self.ctes.append((name, body))
        self.steps.extend(descriptions)
        self.needs_sort |= may_reorder

    @property
    def current(self):
        return self.ctes[-1][0]

    def sql(self, *, include_order_by=True):
        ctes = ",\n".join(f"{name} AS (\n{body}\n)" for name, body in self.ctes)
        # DuckDB preserves single-scan projection and filter order. Window
        # functions can reorder the data, so restore source order after them.
        order = f"\nORDER BY {self.row_id}" if include_order_by and self.needs_sort else ""
        return f"WITH\n{ctes}\nSELECT {', '.join(self.columns)} FROM {self.current}{order}"

    def validate(self, con):
        for predicate in self.filters:
            predicate.validate(con)


def add_projection(plan, stage, changes, descriptions, *, may_reorder=False):
    if changes:
        columns = [f"{changes[col]} AS {col}" if col in changes else col for col in plan.columns]
        plan.add(
            stage, f"SELECT {', '.join(columns)}, {plan.row_id} FROM {plan.current}", descriptions,
            may_reorder=may_reorder,
        )


def integral_token(token):
    try:
        value = Decimal(token)
    except InvalidOperation:
        return False
    return value.is_finite() and value == value.to_integral_value()


def null_mapping(column, duck_type, tokens, case_insensitive):
    category = classify_data_type(duck_type)
    conditions = []
    if category == "text" and tokens:
        target = f"lower({column})" if case_insensitive else column
        literals = [quote_literal(token.lower() if case_insensitive else token) for token in tokens]
        conditions.append(f"{target} IN ({', '.join(literals)})")
    elif category in REPLACE_CATEGORIES - {"text"}:
        if category == "float":
            conditions.append(f"isnan({column})")
        if tokens:
            # Treat fractional tokens as distinct from integers instead of allowing
            # DuckDB to round them when casting to the column's type.
            if category == "integer":
                tokens = [token for token in tokens if integral_token(token)]
            if tokens:
                literals = [f"TRY_CAST({quote_literal(token)} AS {duck_type})" for token in tokens]
                conditions.append(f"{column} IN ({', '.join(literals)})")
    if conditions:
        return f"CASE WHEN {' OR '.join(conditions)} THEN NULL ELSE {column} END"
    return None


def integer_mean(column):
    # Dividing the sum into whole and fractional parts keeps the intermediate
    # arithmetic within HUGEINT and preserves all 64-bit integers in the result.
    total = f"sum({column}) OVER ()"
    count = f"nullif(count({column}) OVER (), 0)"
    whole = f"CAST(({total} // {count}) AS DECIMAL(38,18))"
    fraction = f"(({total} % {count}) * 1000000000000000000) // {count}"
    return f"{whole} + CAST(({fraction}) AS DECIMAL(38,0)) * 0.000000000000000001"


def build_cleaning_plan(
    source_relation_sql, row_widget_refs, *, dedup_whole_rows, first_by, dedup_mode, null_values, case_insensitive
):
    if not source_relation_sql:
        raise ValueError("Please open a Parquet or CSV file first.")
    rows = [row for row in row_widget_refs if row_value(row, "keep_var")]
    if not rows:
        raise ValueError("Check at least one column under 'Keep' to include in the output.")

    names = [row["col"] for row in rows]
    row_id = quote_ident(make_unique_alias("_row_id", [row["col"] for row in row_widget_refs]))
    columns = [quote_ident(name) for name in names]
    selected = ", ".join(columns)
    steps = [f"Select all {len(rows)} columns"] if len(rows) == len(row_widget_refs) else [
        f"Keep {len(rows)} of {len(row_widget_refs)} columns: {', '.join(names)}"
    ]
    plan = CleaningPlan(columns, row_id, [], steps, [])
    plan.add("source_rows", f"SELECT {selected}, row_number() OVER () AS {row_id} FROM {source_relation_sql}")

    # Each stage records its SQL and display text together.
    types = dict(zip(columns, (row["duck_type"] for row in rows)))
    changes = {}
    for row, col in zip(rows, columns):
        if row_value(row, "ws_var") and rule_applies(row, "ws_var"):
            normalized = f"replace(replace({col}, chr(13) || chr(10), chr(10)), chr(13), chr(10))"
            spaced = f"regexp_replace({normalized}, '[ \t]+', ' ', 'g')"
            changes[col] = f"regexp_replace({spaced}, '^\\s+|\\s+$', '', 'g')"
    add_projection(plan, "whitespace", changes, [f"Normalize whitespace in {', '.join(changes)}"])

    changes = {}
    replacements = []
    for row, col in zip(rows, columns):
        pairs = parse_find_replace_pairs(row["col"], row_value(row, "find_var", ""), row_value(row, "replace_var", ""))
        if pairs:
            if row["category"] not in REPLACE_CATEGORIES:
                raise ValueError(f"Column '{row['col']}': Find and Replace requires text, numeric, Boolean, or date/time values.")
            expr = col if row["category"] == "text" else f"CAST({col} AS VARCHAR)"
            for find, replace in pairs:
                if find == "":
                    expr = f"CASE {expr} WHEN '' THEN {quote_literal(replace)} ELSE {expr} END"
                else:
                    expr = f"replace({expr}, {quote_literal(find)}, {quote_literal(replace)})"
            changes[col] = expr
            types[col] = "VARCHAR"
            pairs_desc = ", ".join(f"{quote_literal(find)} → {quote_literal(replace)}" for find, replace in pairs)
            replacements.append(f"{col} ({pairs_desc})")
    add_projection(plan, "replaced", changes, [f"Find and replace in {', '.join(replacements)}"])

    tokens = parse_null_tokens(null_values)
    changes = {}
    empty_cols = []
    null_cols = []
    for row, col in zip(rows, columns):
        tests = []
        category = classify_data_type(types[col])
        if row_value(row, "empty_var"):
            if category == "text":
                tests.append(f"regexp_matches({col}, '^(\\s*|\\[\\s*\\]|\\{{\\s*\\}})$')")
            elif category == "list_or_map":
                tests.append(empty_collection_sql(col, types[col]))
            if tests:
                empty_cols.append(col)
        expr = col if not tests else f"CASE WHEN {tests[0]} THEN NULL ELSE {col} END"
        if row_value(row, "null_var") and (mapped := null_mapping(expr, types[col], tokens, case_insensitive)):
            expr = mapped
            null_cols.append(col)
        if expr != col:
            changes[col] = expr
    descriptions = []
    if empty_cols:
        descriptions.append(f"Convert empty values to NULL in {', '.join(empty_cols)}")
    if null_cols:
        tokens_desc = ", ".join(map(quote_literal, tokens))
        sensitivity = "case-insensitive" if case_insensitive else "case-sensitive"
        descriptions.append(f"Map null values [{tokens_desc}] to NULL in {', '.join(null_cols)} ({sensitivity})")
    add_projection(plan, "null_mapped", changes, descriptions)

    changes = {}
    for row, col in zip(rows, columns):
        if types[col] == "VARCHAR":
            if row_value(row, "lower_var"):
                changes[col] = f"lower({col})"
            elif row_value(row, "upper_var"):
                changes[col] = f"upper({col})"
    add_projection(plan, "case_adjusted", changes, [f"Apply {', '.join(changes.values())}"])

    changes = {}
    casts = []
    for row, col in zip(rows, columns):
        target = output_type(row)
        choice = row_value(row, "cast_var", KEEP_ORIGINAL)
        fmt = row_value(row, "date_format_var", "")
        if choice != KEEP_ORIGINAL or types[col] != target:
            expr = col
            if fmt and choice in FORMATTED_CASTS:
                expr = f"try_strptime(CAST({col} AS VARCHAR), {quote_literal(fmt)})"
            changes[col] = f"TRY_CAST({expr} AS {target})"
            types[col] = target
            fmt_desc = f" with format {quote_literal(fmt)}" if expr != col else ""
            casts.append(f"{col} to {target}{fmt_desc}")
    add_projection(plan, "type_cast", changes, [f"Cast {', '.join(casts)}"])

    conditions = []
    for row, col in zip(rows, columns):
        if raw := row_value(row, "filter_var", "").strip():
            predicate = parse_filter(raw, row["col"], types[col])
            plan.filters.append(predicate)
            conditions.append(f"({predicate.sql})")
        if row_value(row, "drop_null_var"):
            conditions.append(f"{col} IS NOT NULL")
    if conditions:
        where = " AND ".join(conditions)
        plan.add("filtered", f"SELECT * FROM {plan.current} WHERE {where}", [f"Filter rows where {where}"])

    changes = {}
    fills = []
    uses_window = False
    for row, col in zip(rows, columns):
        choice = row_value(row, "fill_var", "None")
        if choice == "None":
            continue
        uses_window |= choice != "Constant"
        if choice == "Constant":
            value = row_value(row, "constant_var", "")
            fallback = f"TRY_CAST({quote_literal(value)} AS {types[col]})"
            fills.append(f"{col} with {quote_literal(value)}")
        elif choice in ("Forward", "Backward"):
            fn, frame = (
                ("last_value", "UNBOUNDED PRECEDING AND CURRENT ROW") if choice == "Forward"
                else ("first_value", "CURRENT ROW AND UNBOUNDED FOLLOWING")
            )
            fallback = f"{fn}({col} IGNORE NULLS) OVER (ORDER BY {row_id} ROWS BETWEEN {frame})"
            fills.append(f"{col} using {choice.lower()} fill")
        else:
            fn = {"Average": "avg", "Median": "median", "Min": "min", "Max": "max"}[choice]
            category = classify_data_type(types[col])
            if choice in ("Average", "Median") and category == "text":
                number = f"TRY_CAST({col} AS DOUBLE)"
                fallback = f"CAST({fn}({number}) FILTER (WHERE isfinite({number})) OVER () AS VARCHAR)"
            elif choice in ("Average", "Median") and not is_numeric_category(category):
                raise ValueError(f"Column '{row['col']}': {choice} fill requires numeric values.")
            elif choice == "Average" and category == "integer":
                if types[col] in ("HUGEINT", "UHUGEINT"):
                    fallback = f"TRY_CAST(avg({col}) OVER () AS {types[col]})"
                else:
                    fallback = integer_mean(col)
            else:
                fallback = f"{fn}({col}) OVER ()"
            fills.append(f"{col} using {choice.lower()}")
        changes[col] = f"coalesce({col}, {fallback})"
    add_projection(plan, "filled", changes, [f"Fill NULLs in {', '.join(fills)}"], may_reorder=uses_window)

    key_names = [row["col"] for row in rows if row_value(row, "dedup_var")]
    if key_names:
        date_name, direction = date_dedup_options(rows).get(first_by, (None, "ASC"))
        keys = [quote_ident(name) for name in key_names if name != date_name]
        if not keys:
            raise ValueError(f"Select another Dedup Col besides the ordering column '{date_name}'.")
        order = f"{quote_ident(date_name)} {direction} NULLS LAST, {row_id}" if date_name is not None else row_id
        keeping = first_by if date_name is not None else FIRST_OCCURRENCE
        groups = [[key] for key in keys] if dedup_mode == "Per Column (Sequential)" else [keys]
        for index, group in enumerate(groups):
            nulls = " OR ".join(f"{key} IS NULL" for key in group)
            partition = ", ".join([*group, f"CASE WHEN {nulls} THEN {row_id} END"])
            plan.add(
                f"dedup_key_{index}",
                f"SELECT * FROM {plan.current} QUALIFY row_number() OVER (PARTITION BY {partition} ORDER BY {order}) = 1",
                [f"Deduplicate {', '.join(group)}, keeping {keeping.lower() if date_name is None else keeping}"],
                may_reorder=True,
            )
    if dedup_whole_rows:
        plan.add(
            "dedup_rows",
            f"SELECT * FROM {plan.current} QUALIFY row_number() OVER (PARTITION BY {selected} ORDER BY {row_id}) = 1",
            ["Remove duplicate full rows, keeping the first occurrence"],
            may_reorder=True,
        )
    return plan


def build_cleaning_sql(source_relation_sql, row_widget_refs, *, include_order_by=True, **settings):
    return build_cleaning_plan(source_relation_sql, row_widget_refs, **settings).sql(include_order_by=include_order_by)


def build_cleaning_steps_list(
    selected_source, row_widget_refs, *, export_limit_mode, export_limit_value, output_format, **settings
):
    if not selected_source or not row_widget_refs:
        return 0, []
    try:
        plan = build_cleaning_plan("__source__", row_widget_refs, **settings)
    except ValueError as exc:
        return 0, [str(exc)]
    steps = list(plan.steps)
    if plan.needs_sort:
        steps.append("Restore original row order")
    count = len(plan.steps) - int(all(row_value(row, "keep_var") for row in row_widget_refs))
    limit = export_limit_value.strip() or "X"
    if export_limit_mode == "First X Rows":
        steps.append(f"Export first {limit} rows as {output_format}")
        count += 1
    elif export_limit_mode == "Random Sample (%)":
        steps.append(f"Export approximately {limit}% of rows at random as {output_format}")
        count += 1
    else:
        steps.append(f"Export all cleaned rows as {output_format}")
    return count, steps
