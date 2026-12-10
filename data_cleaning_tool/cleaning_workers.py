from contextlib import contextmanager
import os
import re
import tempfile
import threading
import time

import duckdb

if __package__:
    from .display_formatting import format_numeric_stat
    from .duckdb_queries import (
        build_null_sum_expr, classify_data_type, compute_preview_summary, csv_numeric_loss, csv_relation_sql,
        escape_duckdb_glob, fetch_arrow_compat, get_pyarrow_parquet_schema_map, infer_csv_schema, is_numeric_category,
        quote_ident, quote_literal,
    )
else:
    from display_formatting import format_numeric_stat
    from duckdb_queries import (
        build_null_sum_expr, classify_data_type, compute_preview_summary, csv_numeric_loss, csv_relation_sql,
        escape_duckdb_glob, fetch_arrow_compat, get_pyarrow_parquet_schema_map, infer_csv_schema, is_numeric_category,
        quote_ident, quote_literal,
    )


PREVIEW_ROW_LIMIT = 500
CSV_CONVERSION_COLUMN = re.compile(r'^Error when converting column "(.+?)"\.', re.MULTILINE)
con_lock = threading.Lock()
active_duckdb_con = None
cancel_requested = threading.Event()


def begin_operation():
    cancel_requested.clear()


def check_cancelled():
    if cancel_requested.is_set():
        raise InterruptedError("Operation interrupted.")


@contextmanager
def worker_connection():
    global active_duckdb_con
    with tempfile.TemporaryDirectory(prefix="duckclean-spill-") as spill_dir:
        # Insertion order on a single-file scan provides the source order for row_number() OVER ().
        con = duckdb.connect(database=":memory:", config={
            "temp_directory": spill_dir,
            "preserve_insertion_order": "true",
        })
        try:
            with con_lock:
                active_duckdb_con = con
            check_cancelled()
            yield con
            check_cancelled()
        finally:
            with con_lock:
                active_duckdb_con = None
            con.close()


def interrupt_active_operation():
    with con_lock:
        cancel_requested.set()
        if active_duckdb_con is not None:
            active_duckdb_con.interrupt()


def read_source_stats(con, relation, types):
    numeric_columns = []
    numeric_aggregates = []
    for name, duck_type in types.items():
        category = classify_data_type(duck_type)
        if is_numeric_category(category):
            column = quote_ident(name)
            value = f"CASE WHEN isnan({column}) THEN NULL ELSE {column} END" if category == "float" else column
            numeric_columns.append((name, value))
            numeric_aggregates.extend(f"{fn}({value})" for fn in ("avg", "min", "max"))

    total_rows, total_nulls, col_stats, numeric_results = compute_preview_summary(
        con, relation, types.items(), extra_aggregates=numeric_aggregates,
    )
    numeric_stats = {}
    # Exact median keeps values in memory. Compute one at a time so wide datasets
    # do not accumulate median state for every numeric column in parallel.
    for offset, (name, value) in enumerate(numeric_columns):
        check_cancelled()
        median = con.execute(f"SELECT median({value}) FROM {relation}").fetchall()[0][0]
        avg, low, high = numeric_results[3 * offset : 3 * offset + 3]
        labelled = [("Avg", avg), ("Med", median), ("Min", low), ("Max", high)]
        short = [f"{label}: {format_numeric_stat(number)}" for label, number in labelled]
        full = [f"{label}: {number if number is not None else 'NULL'}" for label, number in labelled]
        numeric_stats[name] = (" | ".join(short[:2]) + "\n" + " | ".join(short[2:]), "\n".join(full))

    check_cancelled()
    sample = fetch_arrow_compat(con, f"SELECT * FROM {relation} LIMIT {PREVIEW_ROW_LIMIT}")
    return total_rows, total_nulls, numeric_stats, col_stats, sample


def read_csv_source(con, source_path):
    path_sql = quote_literal(escape_duckdb_glob(source_path.replace("\\", "/")))
    sniff, sampled_types = infer_csv_schema(con, path_sql)
    types = {column["name"]: column["type"] for column in sniff["Columns"]}
    checks = {
        name: csv_numeric_loss(quote_ident(name), category)
        for name, kind in types.items() if is_numeric_category(category := classify_data_type(kind))
    }
    if checks:
        check_cancelled()
        raw = csv_relation_sql(path_sql, sniff, dict.fromkeys(types, "VARCHAR"))
        aggregates = ", ".join(f"COUNT_IF({check})" for check in checks.values())
        failures = con.execute(f"SELECT {aggregates} FROM {raw}").fetchall()[0]
        for name, count in zip(checks, failures, strict=True):
            if count:
                types[name] = "VARCHAR"
    fallback_types = {
        name: sampled_types[name] for name, kind in types.items()
        if kind == "VARCHAR" and sampled_types.get(name, "VARCHAR") != "VARCHAR"
    }
    while True:
        check_cancelled()
        relation = csv_relation_sql(path_sql, sniff, types, keep_text_blanks=True)
        try:
            stats = read_source_stats(con, relation, types)
        except duckdb.ConversionException as exc:
            message = str(exc)
            if not message.startswith("Conversion Error: CSV Error on Line:"):
                raise
            match = CSV_CONVERSION_COLUMN.search(message)
            if match is None or match[1] not in types or types[match[1]] == "VARCHAR":
                raise
            name = match[1]
            fallback_types[name] = types[name]
            types[name] = "VARCHAR"
        else:
            return relation, types, fallback_types, stats


def load_source_worker(source_path, rel_sql, report_finished, report_error):
    start = time.perf_counter()
    try:
        with worker_connection() as con:
            is_parquet_input = source_path.lower().endswith(".parquet")
            if is_parquet_input:
                desc_rows = con.execute(f"DESCRIBE SELECT * FROM {rel_sql}").fetchall()
                types = {desc[0]: desc[1] for desc in desc_rows}
                pa_dtype_map = get_pyarrow_parquet_schema_map(source_path)
                if not pa_dtype_map:
                    empty = fetch_arrow_compat(con, f"SELECT * FROM {rel_sql} LIMIT 0")
                    pa_dtype_map = {field.name: str(field.type) for field in empty.schema}
                fallback_types = {}
                stats = read_source_stats(con, rel_sql, types)
            else:
                pa_dtype_map = {}
                rel_sql, types, fallback_types, stats = read_csv_source(con, source_path)
            col_specs = []
            for name, duck_type in types.items():
                spec = {
                    "col": name,
                    "duck_type": duck_type,
                    "display_type": pa_dtype_map.get(name, duck_type),
                    "category": classify_data_type(duck_type),
                }
                if name in fallback_types:
                    spec["csv_inferred_type"] = fallback_types[name]
                col_specs.append(spec)

        report_finished(source_path, rel_sql, col_specs, *stats, time.perf_counter() - start)
    except Exception as exc:
        report_error(str(exc))


def cleaning_query(con, plan, *, ordered=True):
    check_cancelled()
    if isinstance(plan, str):
        return plan
    plan.validate(con)
    return plan.sql(include_order_by=ordered)


def preview_worker(plan, include_unique, report_finished, report_error):
    start = time.perf_counter()
    try:
        with worker_connection() as con:
            summary_query = cleaning_query(con, plan, ordered=False)
            desc = con.execute(f"DESCRIBE {summary_query}").fetchall()
            column_types = [(col[0], col[1]) for col in desc]
            check_cancelled()
            after_rows, null_total, col_preview_stats, _ = compute_preview_summary(
                con, f"({summary_query}) AS cleaned", column_types, include_unique=include_unique,
            )
            check_cancelled()
            sample_query = plan if isinstance(plan, str) else plan.sql()
            clean_table = fetch_arrow_compat(con, f"{sample_query}\nLIMIT {PREVIEW_ROW_LIMIT}")
        report_finished(clean_table, col_preview_stats, after_rows, null_total, time.perf_counter() - start)
    except Exception as exc:
        report_error(str(exc))


def export_counts(con, path, kept_cols, *, is_parquet, written_rows):
    if not written_rows:
        return 0, 0
    path = quote_literal(escape_duckdb_glob(path))
    if is_parquet:
        null_sum = build_null_sum_expr(kept_cols)
        return con.execute(f"SELECT COUNT(*), COALESCE(SUM({null_sum}), 0) FROM read_parquet({path})").fetchall()[0]

    # Use COPY's dialect and distinguish bare empty fields from quoted empty
    # strings. Positional column names avoid inferring a schema from the header.
    columns = [f"col_{i}" for i in range(len(kept_cols))]
    schema = ", ".join(f"'{name}': 'VARCHAR'" for name in columns)
    null_sum = build_null_sum_expr(columns)
    # Cleaned text can exceed the CSV reader's default line size.
    line_limit = 2_097_152
    while True:
        check_cancelled()
        try:
            source = (
                f"read_csv({path}, auto_detect=false, header=true, delim=',', quote='\"', escape='\"', "
                f"allow_quoted_nulls=false, columns={{{schema}}}, max_line_size={line_limit})"
            )
            counts = con.execute(f"SELECT COUNT(*), COALESCE(SUM({null_sum}), 0) FROM {source}").fetchall()[0]
            if counts[0] != written_rows:
                raise ValueError("The exported CSV row count could not be verified.")
            return counts
        except duckdb.InvalidInputException as exc:
            message = str(exc)
            if "Maximum line size" not in message:
                raise
            observed = re.search(r"actual size of\s+(\d+)", message)
            line_limit = max(line_limit * 2, int(observed[1]) + 1 if observed else 0)


def export_worker(plan, kept_cols, out_path, is_parquet, limit_mode, limit_val, report_finished, report_error):
    tmp_path = None
    start = time.perf_counter()
    try:
        with worker_connection() as con:
            full_sql = cleaning_query(con, plan)
            out_dir = os.path.dirname(os.path.abspath(out_path))
            os.makedirs(out_dir, exist_ok=True)
            suffix = ".parquet" if is_parquet else ".csv"
            with tempfile.NamedTemporaryFile(dir=out_dir, prefix=".tmp_duckclean_", suffix=suffix, delete=False) as tmp:
                tmp_path = tmp.name

            if limit_mode == "first_x":
                export_query = f"{full_sql}\nLIMIT {int(limit_val)}"
            elif limit_mode == "random_pct" and limit_val < 100.0:
                probability = float(limit_val) / 100.0
                export_query = f"SELECT * FROM ({full_sql}) AS cleaned WHERE random() < {probability:.12g}"
            else:
                export_query = full_sql

            normalized = tmp_path.replace("\\", "/")
            options = "FORMAT PARQUET, COMPRESSION ZSTD" if is_parquet else "FORMAT CSV, HEADER TRUE"
            check_cancelled()
            # Commit one execution of the query, including any random sample. Counts
            # come from its output rather than from an independent second sample.
            written_rows = con.execute(
                f"COPY ({export_query}) TO {quote_literal(normalized)} ({options})"
            ).fetchall()[0][0]
            check_cancelled()
            written_rows, written_nulls = export_counts(
                con, normalized, kept_cols, is_parquet=is_parquet, written_rows=written_rows,
            )

        with con_lock:
            check_cancelled()
            os.replace(tmp_path, out_path)
            tmp_path = None
        report_finished(out_path, written_rows, written_nulls, time.perf_counter() - start)
    except Exception as exc:
        report_error(str(exc))
    finally:
        if tmp_path is not None:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
