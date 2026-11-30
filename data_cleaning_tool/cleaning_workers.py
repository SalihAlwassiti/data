import os
import tempfile
import threading
import time

import duckdb

if __package__:
    from .display_formatting import format_numeric_stat
    from .duckdb_queries import (
        build_null_sum_expr,
        classify_data_type,
        compute_preview_summary,
        fetch_arrow_compat,
        get_pyarrow_parquet_schema_map,
        is_numeric_category,
        quote_ident,
        quote_literal,
    )
else:
    from display_formatting import format_numeric_stat
    from duckdb_queries import (
        build_null_sum_expr,
        classify_data_type,
        compute_preview_summary,
        fetch_arrow_compat,
        get_pyarrow_parquet_schema_map,
        is_numeric_category,
        quote_ident,
        quote_literal,
    )


PREVIEW_ROW_LIMIT = 500

con_lock = threading.Lock()
active_duckdb_con = None


def load_source_worker(source_path, rel_sql, report_finished, report_error):
    global active_duckdb_con
    con = None
    start = time.perf_counter()
    try:
        con = duckdb.connect(database=":memory:")
        with con_lock:
            active_duckdb_con = con

        desc_rows = con.execute(f"DESCRIBE SELECT * FROM {rel_sql}").fetchall()
        if not desc_rows:
            raise ValueError("No columns were found in the selected file.")

        is_parquet_input = source_path.lower().endswith(".parquet")
        pa_dtype_map = get_pyarrow_parquet_schema_map(source_path) if is_parquet_input else {}
        if is_parquet_input and not pa_dtype_map:
            empty_arrow = fetch_arrow_compat(con, f"SELECT * FROM {rel_sql} LIMIT 0")
            pa_dtype_map = {field.name: str(field.type) for field in empty_arrow.schema}

        col_specs = []
        for d in desc_rows:
            col_name = d[0]
            duck_type = d[1]
            display_type = pa_dtype_map.get(col_name, duck_type) if is_parquet_input else duck_type
            category = classify_data_type(duck_type)
            col_specs.append(
                {
                    "col": col_name,
                    "duck_type": duck_type,
                    "display_type": display_type,
                    "category": category,
                }
            )

        numeric_cols = []
        numeric_aggregates = []
        for spec in col_specs:
            col_name = spec["col"]
            cat = spec["category"]
            if is_numeric_category(cat):
                numeric_cols.append(col_name)
                q_col = quote_ident(col_name)
                safe_expr = f"CASE WHEN isnan({q_col}) THEN NULL ELSE {q_col} END" if cat == "float" else q_col
                numeric_aggregates.extend(
                    [
                        f"AVG({safe_expr})",
                        f"MEDIAN({safe_expr})",
                        f"MIN({safe_expr})",
                        f"MAX({safe_expr})",
                    ]
                )

        col_cat_pairs = [(spec["col"], spec["category"]) for spec in col_specs]
        total_rows, total_nulls, col_preview_stats, numeric_results = compute_preview_summary(
            con, rel_sql, col_cat_pairs, extra_aggregates=numeric_aggregates
        )

        numeric_stats_map = {}
        for offset, col_name in enumerate(numeric_cols):
            avg_v, med_v, min_v, max_v = numeric_results[4 * offset : 4 * offset + 4]
            numeric_stats_map[col_name] = (
                f"Avg: {format_numeric_stat(avg_v)} | "
                f"Med: {format_numeric_stat(med_v)} | "
                f"Min: {format_numeric_stat(min_v)} | "
                f"Max: {format_numeric_stat(max_v)}"
            )

        sample_table = fetch_arrow_compat(con, f"SELECT * FROM {rel_sql} LIMIT {PREVIEW_ROW_LIMIT}")
        elapsed = time.perf_counter() - start
        report_finished(
            source_path,
            rel_sql,
            col_specs,
            total_rows,
            total_nulls,
            numeric_stats_map,
            col_preview_stats,
            sample_table,
            elapsed,
        )
    except Exception as e:
        report_error(str(e))
    finally:
        with con_lock:
            if active_duckdb_con is con:
                active_duckdb_con = None
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def preview_worker(full_sql, include_unique, report_finished, report_error):
    global active_duckdb_con
    con = None
    start = time.perf_counter()
    try:
        con = duckdb.connect(database=":memory:")
        with con_lock:
            active_duckdb_con = con

        # Execute on the same connection so the TEMP TABLE stays visible across statements
        con.execute(f"CREATE TEMP TABLE __duckclean_preview_tmp AS (\n{full_sql}\n)")
        clean_table = fetch_arrow_compat(con, f"SELECT * FROM __duckclean_preview_tmp LIMIT {PREVIEW_ROW_LIMIT}")

        post_desc = con.execute("DESCRIBE __duckclean_preview_tmp").fetchall()
        post_col_cat_pairs = [(d[0], classify_data_type(d[1])) for d in post_desc]
        after_rows, null_total, col_preview_stats, _ = compute_preview_summary(
            con,
            "__duckclean_preview_tmp",
            post_col_cat_pairs,
            include_unique=include_unique,
        )

        elapsed = time.perf_counter() - start
        report_finished(clean_table, col_preview_stats, after_rows, null_total, elapsed)
    except Exception as e:
        report_error(str(e))
    finally:
        with con_lock:
            if active_duckdb_con is con:
                active_duckdb_con = None
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def export_worker(
    full_sql, kept_cols, out_path, is_parquet, limit_mode, limit_val, report_finished, report_error
):
    global active_duckdb_con
    con = None
    tmp_path = None
    start = time.perf_counter()

    try:
        out_dir = os.path.dirname(os.path.abspath(out_path))
        os.makedirs(out_dir, exist_ok=True)
        suffix = ".parquet" if is_parquet else ".csv"
        tmp_fd = tempfile.NamedTemporaryFile(dir=out_dir, prefix=".tmp_duckclean_", suffix=suffix, delete=False)
        tmp_path = tmp_fd.name
        tmp_fd.close()

        norm_tmp = tmp_path.replace("\\", "/")

        con = duckdb.connect(database=":memory:")
        with con_lock:
            active_duckdb_con = con

        if limit_mode == "first_x":
            export_query = f"SELECT * FROM (\n{full_sql}\n) AS __duckclean_sub\nLIMIT {int(limit_val)}"
        elif limit_mode == "random_pct" and limit_val < 100.0:
            prob = float(limit_val) / 100.0
            export_query = f"SELECT * FROM (\n{full_sql}\n) AS __duckclean_sub\nWHERE random() < {prob:.12g}"
        else:
            export_query = full_sql

        # Execute on the same connection so the TEMP TABLE stays visible across statements
        con.execute(f"CREATE TEMP TABLE __duckclean_export_tmp AS (\n{export_query}\n)")
        null_sum_expr = build_null_sum_expr(kept_cols)
        written_rows, written_nulls = con.execute(
            f"SELECT COUNT(*), COALESCE(SUM({null_sum_expr}), 0) FROM __duckclean_export_tmp"
        ).fetchall()[0]

        if is_parquet:
            copy_sql = f"COPY __duckclean_export_tmp TO {quote_literal(norm_tmp)} (FORMAT PARQUET, COMPRESSION ZSTD)"
        else:
            copy_sql = f"COPY __duckclean_export_tmp TO {quote_literal(norm_tmp)} (FORMAT CSV, HEADER TRUE)"

        con.execute(copy_sql)

        # Close DuckDB before replacing the destination file so all file handles are released
        with con_lock:
            if active_duckdb_con is con:
                active_duckdb_con = None
        con.close()
        con = None

        os.replace(tmp_path, out_path)
        tmp_path = None

        elapsed = time.perf_counter() - start
        report_finished(out_path, written_rows, written_nulls, elapsed)
    except Exception as e:
        report_error(str(e))
    finally:
        with con_lock:
            if con is not None and active_duckdb_con is con:
                active_duckdb_con = None
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def interrupt_active_operation():
    with con_lock:
        if active_duckdb_con is not None:
            try:
                active_duckdb_con.interrupt()
            except Exception:
                pass
