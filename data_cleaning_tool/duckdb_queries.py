import re

import pyarrow.parquet as pq

if __package__:
    from .display_formatting import format_pct
else:
    from display_formatting import format_pct


def quote_ident(identifier):
    """Double-quote a SQL column identifier safely for DuckDB."""
    return '"' + str(identifier).replace('"', '""') + '"'


def quote_literal(value):
    """Single-quote a SQL string literal safely."""
    return "'" + str(value).replace("'", "''") + "'"


def escape_duckdb_glob(path_str):
    """Escape glob metacharacters (*, ?, [) so literal brackets/wildcards in paths open safely."""
    return (
        path_str.replace("[", "[[]")
        .replace("*", "[*]")
        .replace("?", "[?]")
    )


def make_unique_alias(base_name, existing_cols):
    """Return a SQL column alias guaranteed not to collide with dataset column names."""
    existing_lower = {c.lower() for c in existing_cols}
    candidate = base_name
    counter = 1
    while candidate.lower() in existing_lower:
        candidate = f"{base_name}_{counter}"
        counter += 1
    return candidate


def classify_data_type(type_str):
    """Classify PyArrow or DuckDB type strings without substring false positives."""
    t = str(type_str).upper().strip()

    # Unwrap PyArrow dictionary<values=..., indices=..., ordered=...> to its value type
    if t.startswith("DICTIONARY<"):
        m = re.search(r"VALUES\s*=\s*(.+?)(?:,\s*INDICES\s*=|>)", t)
        if m:
            return classify_data_type(m.group(1).strip())
        return "other"

    if t.startswith(("LIST", "ARRAY", "MAP", "LARGE_LIST", "FIXED_SIZE_LIST")) or re.search(r"\[\d*\]$", t):
        return "list_or_map"
    if "STRUCT" in t:
        return "struct"
    if "BOOL" in t:
        return "boolean"
    if not t.startswith("INTERVAL") and any(k in t for k in ("DATE", "TIMESTAMP", "TIME")):
        return "temporal"
    if re.search(r"\b(FLOAT|FLOAT16|FLOAT32|FLOAT64|HALFFLOAT|DOUBLE|REAL)\b", t):
        return "float"
    if re.match(r"^(DECIMAL|NUMERIC)\b", t):
        return "decimal"
    if re.search(
        r"\b(INT|INT8|INT16|INT32|INT64|UINT8|UINT16|UINT32|UINT64|"
        r"TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT|UTINYINT|USMALLINT|"
        r"UINTEGER|UBIGINT|UHUGEINT)\b",
        t,
    ):
        return "integer"
    if re.search(r"\b(VARCHAR|CHAR|TEXT|STRING|LARGE_STRING|UTF8|LARGE_UTF8)\b", t):
        return "text"
    return "other"


def is_numeric_category(category):
    return category in ("integer", "float", "decimal")


def empty_collection_sql(column, duck_type):
    if duck_type.upper().startswith("MAP"):
        return f"cardinality({column}) = 0"
    return f"len({column}) = 0"


def fetch_arrow_compat(con, sql):
    """Execute SQL and return a PyArrow Table across DuckDB versions."""
    rel = con.sql(sql)
    if hasattr(rel, "to_arrow_table"):
        return rel.to_arrow_table()
    if hasattr(rel, "fetch_arrow_table"):
        return rel.fetch_arrow_table()
    return rel.arrow().read_all()


def compute_preview_summary(con, relation_expr, column_types, *, include_unique=False, extra_aggregates=()):
    """Collect row totals, column stats, and additional aggregates in one scan."""
    select_parts = ["COUNT(*)", *extra_aggregates]
    for col_name, duck_type in column_types:
        cat = classify_data_type(duck_type)
        q_col = quote_ident(col_name)
        null_expr = f"SUM(CASE WHEN {q_col} IS NULL THEN 1 ELSE 0 END)"
        if cat == "text":
            blank_expr = f"SUM(CASE WHEN {q_col} IS NOT NULL AND regexp_matches({q_col}, '^\\s*$') THEN 1 ELSE 0 END)"
        elif cat == "list_or_map":
            blank_expr = f"SUM(CASE WHEN {empty_collection_sql(q_col, duck_type)} THEN 1 ELSE 0 END)"
        else:
            blank_expr = "0"

        if include_unique:
            select_parts.extend([null_expr, blank_expr, f"COUNT(DISTINCT {q_col})"])
        else:
            select_parts.extend([null_expr, blank_expr])

    row = con.execute(f"SELECT {', '.join(select_parts)} FROM {relation_expr}").fetchall()[0]
    total = row[0] or 0
    total_nulls = 0
    stats_map = {}
    offset = 1 + len(extra_aggregates)
    stride = 3 if include_unique else 2
    for col_name, _ in column_types:
        null_cnt = row[offset] or 0
        total_nulls += null_cnt
        blank_cnt = row[offset + 1] or 0
        uniq_cnt = (row[offset + 2] or 0) if include_unique else None
        offset += stride

        null_pct_val = ((null_cnt / total) * 100.0) if (total > 0 and null_cnt > 0) else 0.0
        blank_pct_val = ((blank_cnt / total) * 100.0) if (total > 0 and blank_cnt > 0) else 0.0

        stats_map[col_name] = {
            "null_pct": format_pct(null_cnt, total),
            "null_pct_val": null_pct_val,
            "blank_pct": format_pct(blank_cnt, total),
            "blank_pct_val": blank_pct_val,
            "unique_count": uniq_cnt,
        }
    return total, total_nulls, stats_map, row[1 : 1 + len(extra_aggregates)]


def get_pyarrow_parquet_schema_map(source_path):
    """Read PyArrow field dtypes directly from Parquet metadata."""
    if not source_path.lower().endswith(".parquet"):
        return {}
    try:
        pa_schema = pq.read_schema(source_path)
        return {field.name: str(field.type) for field in pa_schema}
    except Exception:
        return {}


def build_source_relation_sql(source_path):
    """Build a glob-safe scan using SQL NULL for empty fields during CSV inference."""
    norm = source_path.replace("\\", "/")
    escaped_file = escape_duckdb_glob(norm)
    if norm.lower().endswith(".parquet"):
        return f"read_parquet({quote_literal(escaped_file)})"
    return f"read_csv_auto({quote_literal(escaped_file)})"


def _sniff_csv(con, path_sql, settings):
    args = ", ".join((path_sql, *settings))
    cursor = con.execute(f"SELECT * FROM sniff_csv({args})")
    return dict(zip((column[0] for column in cursor.description), cursor.fetchall()[0], strict=True))


def infer_csv_schema(con, path_sql, settings=()):
    """Scan all rows for types and retain the sampled types for fallback notices."""
    sampled = _sniff_csv(con, path_sql, settings)
    settings = [*settings, "sample_size=-1"]
    if not any(option.startswith("header=") for option in settings):
        settings.append(f"header={str(sampled['HasHeader']).lower()}")
    sniff = _sniff_csv(con, path_sql, settings)
    sampled_types = {column["name"]: column["type"] for column in sampled["Columns"]}
    return sniff, sampled_types


def csv_relation_sql(path_sql, sniff, columns, *, keep_text_blanks=False, allow_quoted_nulls=True):
    """Reuse the detected schema and dialect on subsequent scans."""
    options = ["auto_detect=false", "strict_mode=true", f"skip={sniff['SkipRows']}"]
    for option, key in (("delim", "Delimiter"), ("quote", "Quote"), ("escape", "Escape"), ("comment", "Comment")):
        value = sniff[key]
        options.append(f"{option}={quote_literal('' if value in (None, '(empty)') else value)}")
    options.append(f"header={str(sniff['HasHeader']).lower()}")
    options.append(f"allow_quoted_nulls={str(allow_quoted_nulls).lower()}")
    schema = ", ".join(f"{quote_literal(name)}: {quote_literal(kind)}" for name, kind in columns.items())
    options.append(f"columns={{{schema}}}")
    for option, key in (("dateformat", "DateFormat"), ("timestampformat", "TimestampFormat")):
        if sniff[key]:
            options.append(f"{option}={quote_literal(sniff[key])}")
    if keep_text_blanks:
        text_names = [quote_literal(name) for name, kind in columns.items() if kind == "VARCHAR"]
        if text_names:
            options.append(f"force_not_null=[{', '.join(text_names)}]")
    return f"read_csv({path_sql}, {', '.join(options)})"


def csv_numeric_loss(column, category):
    token = f"trim({column})"
    leading_zeros = f"regexp_matches({token}, '^[+-]?0[0-9]+$')"
    if category != "float":
        return leading_zeros
    # Widening a mixed column to DOUBLE can round integers that had fit in BIGINT.
    return (
        f"{leading_zeros} OR CASE WHEN regexp_matches({token}, '^[+-]?[0-9]{{16,}}$') THEN "
        f"TRY_CAST({token} AS BIGNUM) IS DISTINCT FROM TRY_CAST(TRY_CAST({token} AS DOUBLE) AS BIGNUM) END"
    )


def build_null_sum_expr(kept_cols):
    return " + ".join(f"(CASE WHEN {quote_ident(c)} IS NULL THEN 1 ELSE 0 END)" for c in kept_cols)
