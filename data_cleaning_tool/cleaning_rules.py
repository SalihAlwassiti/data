import csv
from decimal import Decimal, InvalidOperation
import io
import math

if __package__:
    from .duckdb_queries import make_unique_alias, quote_ident, quote_literal
else:
    from duckdb_queries import make_unique_alias, quote_ident, quote_literal


def parse_null_tokens(raw_text):
    """Parse comma-separated custom null tokens."""
    text = raw_text.strip()
    if not text:
        return []
    reader = csv.reader(io.StringIO(text), skipinitialspace=True)
    row = next(reader, [])
    tokens = []
    seen = set()
    for item in row:
        if item != "" and item not in seen:
            seen.add(item)
            tokens.append(item)
    return tokens


def parse_find_replace_pairs(col_name, find_raw, replace_raw):
    """Parse comma-separated Find and Replace With inputs into ordered (find, replace) pairs."""
    if find_raw == "":
        return []

    find_reader = csv.reader(io.StringIO(find_raw), skipinitialspace=True)
    find_items = next(find_reader, [])
    if not find_items:
        return []

    if any(item == "" for item in find_items):
        raise ValueError(
            f"Column '{col_name}': Find values cannot be empty (check for trailing or double commas)."
        )

    if replace_raw == "":
        if len(find_items) == 1:
            replace_items = [""]
        else:
            raise ValueError(
                f"Column '{col_name}': Find has {len(find_items)} values, so Replace With must also have "
                f"{len(find_items)} comma-separated values."
            )
    else:
        repl_reader = csv.reader(io.StringIO(replace_raw), skipinitialspace=True)
        replace_items = next(repl_reader, [])

    if len(find_items) != len(replace_items):
        raise ValueError(
            f"Column '{col_name}': Find has {len(find_items)} value(s) ({', '.join(find_items)}) "
            f"but Replace With has {len(replace_items)} value(s). Counts must match in order."
        )

    return list(zip(find_items, replace_items))


def extract_numeric_null_literals(null_tokens, category, duck_type):
    """Build SQL literal expressions for numeric tokens matching integer or float columns."""
    sql_items = []
    seen = set()
    for tok in null_tokens:
        cleaned = tok.strip()
        if not cleaned:
            continue
        if category == "integer":
            try:
                dec = Decimal(cleaned)
            except InvalidOperation:
                continue
            if not dec.is_finite() or dec != dec.to_integral_value():
                continue
            int_str = str(int(dec))
            if int_str not in seen:
                seen.add(int_str)
                sql_items.append(f"TRY_CAST({quote_literal(int_str)} AS {duck_type})")
        elif category == "float":
            try:
                fval = float(cleaned)
            except ValueError:
                continue
            if not math.isfinite(fval):
                continue
            if cleaned not in seen:
                seen.add(cleaned)
                sql_items.append(f"TRY_CAST({quote_literal(cleaned)} AS {duck_type})")
    return sql_items


def build_cleaning_sql(
    source_relation_sql,
    row_widget_refs,
    *,
    dedup_whole_rows,
    first_by,
    dedup_mode,
    null_values,
    case_insensitive,
    include_order_by=True,
):
    if not source_relation_sql:
        raise ValueError("Please open a Parquet or CSV file first.")

    # Every global and per-column operation operates strictly on selected ('Keep' checked) columns
    kept_rows = [r for r in row_widget_refs if r["keep_var"].get()]
    if not kept_rows:
        raise ValueError("Check at least one column under 'Keep' to include in the output.")

    all_col_names = [r["col"] for r in kept_rows]
    row_id_alias = quote_ident(make_unique_alias("__duckclean_row_id_9f8e7d", all_col_names))
    dup_comp_alias = quote_ident(make_unique_alias("__duckclean_dup_comp_9f8e7d", all_col_names))
    dup_full_alias = quote_ident(make_unique_alias("__duckclean_dup_full_9f8e7d", all_col_names))

    dedup_col_names = [r["col"] for r in kept_rows if r["dedup_var"].get()]
    drop_null_rows = [r for r in kept_rows if r["drop_null_var"].get()]
    first_by = first_by.strip() or "By Order"
    dedup_mode = dedup_mode.strip() or "Composite Key"

    kept_date_cols = [r["col"] for r in kept_rows if r["category"] == "temporal"]
    use_specific_date = first_by != "By Order" and first_by in kept_date_cols

    if use_specific_date:
        order_clause = f"{quote_ident(first_by)} ASC NULLS LAST, {row_id_alias} ASC"
    else:
        order_clause = f"{row_id_alias} ASC"

    # Exclude the specific chosen date column from duplicate comparison keys when deduplicating by it
    if dedup_col_names:
        if use_specific_date:
            effective_dedup_cols = [c for c in dedup_col_names if c != first_by]
            if not effective_dedup_cols:
                raise ValueError(
                    f"'{first_by}' is excluded from duplicate rules when deduplicating by '{first_by}'. "
                    "Select at least one other column for Dedup Col."
                )
        else:
            effective_dedup_cols = dedup_col_names
    else:
        effective_dedup_cols = []

    if dedup_whole_rows:
        if use_specific_date:
            non_date_kept_idents = [quote_ident(r["col"]) for r in kept_rows if r["col"] != first_by]
            if not non_date_kept_idents:
                raise ValueError(f"Cannot deduplicate rows ignoring '{first_by}' when no other columns are selected.")
            full_row_partition_list = ", ".join(non_date_kept_idents)
        else:
            full_row_partition_list = ", ".join(quote_ident(r["col"]) for r in kept_rows)
    else:
        full_row_partition_list = ""

    # Track effective category per selected column across sequential CTE stages
    eff_categories = {r["col"]: r["category"] for r in kept_rows}

    null_tokens = parse_null_tokens(null_values)

    kept_idents = [quote_ident(r["col"]) for r in kept_rows]
    kept_select_list = ", ".join(kept_idents)

    # CTE 1: Base stream containing ONLY selected columns
    cte_base = (
        f"base AS (\n"
        f"    SELECT {kept_select_list}, row_number() OVER () AS {row_id_alias}\n"
        f"    FROM {source_relation_sql}\n"
        f")"
    )

    # CTE 2: Whitespace canonicalization (only on selected text columns)
    ws_exprs = []
    for r in kept_rows:
        col = r["col"]
        q_col = quote_ident(col)
        if r["ws_var"].get() and eff_categories[col] == "text":
            norm_lf = f"replace(replace({q_col}, chr(13) || chr(10), chr(10)), chr(13), chr(10))"
            collapse_spaces = f"regexp_replace({norm_lf}, '[ \\t]+', ' ', 'g')"
            trimmed = f"regexp_replace({collapse_spaces}, '^\\s+|\\s+$', '', 'g')"
            ws_exprs.append(f"{trimmed} AS {q_col}")
        else:
            ws_exprs.append(q_col)
    cte_ws = f"step_ws AS (\n    SELECT {', '.join(ws_exprs)}, {row_id_alias}\n    FROM base\n)"

    # CTE 3: Per-column ordered multi-value Find & Replace (only on selected columns)
    replace_exprs = []
    for r in kept_rows:
        col = r["col"]
        q_col = quote_ident(col)
        find_val = r["find_var"].get()
        repl_val = r["replace_var"].get()
        pairs = parse_find_replace_pairs(col, find_val, repl_val)
        if pairs:
            cat = eff_categories[col]
            if cat == "text":
                expr = q_col
                for f_tok, r_tok in pairs:
                    expr = f"replace({expr}, {quote_literal(f_tok)}, {quote_literal(r_tok)})"
                replace_exprs.append(f"{expr} AS {q_col}")
            elif cat in ("integer", "float", "temporal", "boolean"):
                expr = f"CAST({q_col} AS VARCHAR)"
                for f_tok, r_tok in pairs:
                    expr = f"replace({expr}, {quote_literal(f_tok)}, {quote_literal(r_tok)})"
                replace_exprs.append(
                    f"CASE WHEN {q_col} IS NULL THEN NULL ELSE {expr} END AS {q_col}"
                )
                eff_categories[col] = "text"
            else:
                raise ValueError(
                    f"Text replacement is not supported on column '{col}' ({r['display_type']})."
                )
        else:
            replace_exprs.append(q_col)
    cte_replace = f"step_replace AS (\n    SELECT {', '.join(replace_exprs)}, {row_id_alias}\n    FROM step_ws\n)"

    # CTE 4: Lowercase / Uppercase conversion (only on selected text columns)
    case_exprs = []
    for r in kept_rows:
        col = r["col"]
        q_col = quote_ident(col)
        cat = eff_categories[col]
        if cat == "text" and r["lower_var"].get():
            case_exprs.append(f"lower({q_col}) AS {q_col}")
        elif cat == "text" and r["upper_var"].get():
            case_exprs.append(f"upper({q_col}) AS {q_col}")
        else:
            case_exprs.append(q_col)
    cte_case = f"step_case AS (\n    SELECT {', '.join(case_exprs)}, {row_id_alias}\n    FROM step_replace\n)"

    # CTE 5: Null-value string / numeric / NaN mapping -> NULL (only on selected columns)
    null_exprs = []
    if null_tokens:
        if case_insensitive:
            lowered_literals = ", ".join(quote_literal(s.lower()) for s in null_tokens)
        else:
            exact_literals = ", ".join(quote_literal(s) for s in null_tokens)

    lowered_token_set = {t.strip().lower() for t in null_tokens}

    for r in kept_rows:
        col = r["col"]
        q_col = quote_ident(col)
        cat = eff_categories[col]
        if r["null_var"].get():
            if cat == "float":
                conds = [f"isnan({q_col})"]
                if any(tok in lowered_token_set for tok in ("inf", "+inf", "infinity", "+infinity")):
                    conds.append(f"(isinf({q_col}) AND {q_col} > 0)")
                if any(tok in lowered_token_set for tok in ("-inf", "-infinity")):
                    conds.append(f"(isinf({q_col}) AND {q_col} < 0)")
                num_literals = extract_numeric_null_literals(null_tokens, "float", r["duck_type"])
                if num_literals:
                    conds.append(f"{q_col} IN ({', '.join(num_literals)})")
                null_exprs.append(f"CASE WHEN {' OR '.join(conds)} THEN NULL ELSE {q_col} END AS {q_col}")
            elif cat == "integer":
                num_literals = extract_numeric_null_literals(null_tokens, "integer", r["duck_type"])
                if num_literals:
                    null_exprs.append(
                        f"CASE WHEN {q_col} IN ({', '.join(num_literals)}) THEN NULL ELSE {q_col} END AS {q_col}"
                    )
                else:
                    null_exprs.append(q_col)
            elif cat == "text" and null_tokens:
                if case_insensitive:
                    null_exprs.append(
                        f"CASE WHEN {q_col} IS NULL OR lower({q_col}) IN ({lowered_literals}) THEN NULL ELSE {q_col} END AS {q_col}"
                    )
                else:
                    null_exprs.append(
                        f"CASE WHEN {q_col} IS NULL OR {q_col} IN ({exact_literals}) THEN NULL ELSE {q_col} END AS {q_col}"
                    )
            else:
                null_exprs.append(q_col)
        else:
            null_exprs.append(q_col)
    cte_null = f"step_null AS (\n    SELECT {', '.join(null_exprs)}, {row_id_alias}\n    FROM step_case\n)"

    # CTE 6: Empty list/map or blank string collapsing -> NULL (only on selected columns)
    empty_exprs = []
    for r in kept_rows:
        col = r["col"]
        q_col = quote_ident(col)
        cat = eff_categories[col]
        if r["empty_var"].get():
            if cat == "list_or_map":
                empty_exprs.append(f"CASE WHEN {q_col} IS NULL OR len({q_col}) = 0 THEN NULL ELSE {q_col} END AS {q_col}")
            elif cat == "text":
                empty_exprs.append(
                    f"CASE WHEN {q_col} IS NULL OR regexp_matches({q_col}, '^(\\s*|\\[\\s*\\]|\\{{\\s*\\}})$') THEN NULL ELSE {q_col} END AS {q_col}"
                )
            else:
                empty_exprs.append(q_col)
        else:
            empty_exprs.append(q_col)
    cte_empty = f"step_empty AS (\n    SELECT {', '.join(empty_exprs)}, {row_id_alias}\n    FROM step_null\n)"

    ctes = [cte_base, cte_ws, cte_replace, cte_case, cte_null, cte_empty]
    current_cte = "step_empty"

    # CTE 7: Drop rows if any selected column with 'Drop if NULL' contains NULL
    if drop_null_rows:
        not_null_conds = [f"{quote_ident(r['col'])} IS NOT NULL" for r in drop_null_rows]
        ctes.append(
            f"step_filtered AS (\n"
            f"    SELECT {kept_select_list}, {row_id_alias}\n"
            f"    FROM {current_cte}\n"
            f"    WHERE {' AND '.join(not_null_conds)}\n"
            f")"
        )
        current_cte = "step_filtered"

    # CTE 8a: Column deduplication (Composite Key OR Sequential Per-Column passes on selected columns)
    if effective_dedup_cols:
        if dedup_mode == "Per Column (Sequential)":
            for idx, col_name in enumerate(effective_dedup_cols):
                q_col = quote_ident(col_name)
                step_alias = quote_ident(make_unique_alias(f"__duckclean_dup_col_{idx}_9f8e7d", all_col_names))
                ranked_cte = f"step_dedup_col_{idx}"
                kept_cte = f"step_dedup_col_{idx}_kept"
                ctes.append(
                    f"{ranked_cte} AS (\n"
                    f"    SELECT {kept_select_list}, {row_id_alias},\n"
                    f"           row_number() OVER (PARTITION BY {q_col} ORDER BY {order_clause}) AS {step_alias}\n"
                    f"    FROM {current_cte}\n"
                    f")"
                )
                ctes.append(
                    f"{kept_cte} AS (\n"
                    f"    SELECT {kept_select_list}, {row_id_alias}\n"
                    f"    FROM {ranked_cte}\n"
                    f"    WHERE {step_alias} = 1\n"
                    f")"
                )
                current_cte = kept_cte
        else:
            dedup_key_list = ", ".join(quote_ident(c) for c in effective_dedup_cols)
            ctes.append(
                f"step_dedup_cols AS (\n"
                f"    SELECT {kept_select_list}, {row_id_alias},\n"
                f"           row_number() OVER (PARTITION BY {dedup_key_list} ORDER BY {order_clause}) AS {dup_comp_alias}\n"
                f"    FROM {current_cte}\n"
                f")"
            )
            ctes.append(
                f"step_dedup_cols_kept AS (\n"
                f"    SELECT {kept_select_list}, {row_id_alias}\n"
                f"    FROM step_dedup_cols\n"
                f"    WHERE {dup_comp_alias} = 1\n"
                f")"
            )
            current_cte = "step_dedup_cols_kept"

    # CTE 8b: Full-row deduplication across selected columns (excluding the chosen date column when ordering by it)
    if dedup_whole_rows:
        ctes.append(
            f"step_dedup_full AS (\n"
            f"    SELECT {kept_select_list}, {row_id_alias},\n"
            f"           row_number() OVER (PARTITION BY {full_row_partition_list} ORDER BY {order_clause}) AS {dup_full_alias}\n"
            f"    FROM {current_cte}\n"
            f")"
        )
        ctes.append(
            f"step_dedup_full_kept AS (\n"
            f"    SELECT {kept_select_list}, {row_id_alias}\n"
            f"    FROM step_dedup_full\n"
            f"    WHERE {dup_full_alias} = 1\n"
            f")"
        )
        current_cte = "step_dedup_full_kept"

    order_tail = f"\nORDER BY {row_id_alias} ASC" if include_order_by else ""
    final_select = f"SELECT {kept_select_list}\nFROM {current_cte}{order_tail}"
    return f"WITH\n{',\n'.join(ctes)}\n{final_select}"


def build_cleaning_steps_list(
    selected_source,
    row_widget_refs,
    *,
    null_values,
    case_insensitive,
    first_by,
    dedup_mode,
    dedup_whole_rows,
    export_limit_mode,
    export_limit_value,
    output_format,
):
    """Return (active_transform_count, ordered_step_strings) matching build_cleaning_sql() order."""
    if not selected_source or not row_widget_refs:
        return 0, []

    kept_rows = [r for r in row_widget_refs if r["keep_var"].get()]
    if not kept_rows:
        return 0, ["Warning: No columns are selected under 'Keep'."]

    steps = []
    transform_count = 0

    # Step 1: Base stream & column projection
    if len(kept_rows) == len(row_widget_refs):
        steps.append(f"Select all {len(kept_rows)} columns")
    else:
        kept_names = ", ".join(r["col"] for r in kept_rows)
        steps.append(f"Keep {len(kept_rows)} of {len(row_widget_refs)} columns: {kept_names}")
        transform_count += 1

    sim_categories = {r["col"]: r["category"] for r in kept_rows}

    # Step 2 (CTE step_ws): Whitespace canonicalization
    ws_cols = [r["col"] for r in kept_rows if r["ws_var"].get() and sim_categories[r["col"]] == "text"]
    if ws_cols:
        steps.append(f"Trim & normalize whitespace in column(s): {', '.join(ws_cols)}")
        transform_count += 1

    # Step 3 (CTE step_replace): Multi-value ordered Find & Replace
    replace_items_desc = []
    for r in kept_rows:
        col = r["col"]
        find_val = r["find_var"].get()
        repl_val = r["replace_var"].get()
        if find_val != "":
            try:
                pairs = parse_find_replace_pairs(col, find_val, repl_val)
                pair_str = ", ".join(f"'{f}' -> '{rep}'" for f, rep in pairs)
                replace_items_desc.append(f"{col} ({pair_str})")
            except ValueError as err:
                replace_items_desc.append(f"{col} [Invalid pairs: {err}]")
            if sim_categories[col] in ("integer", "float", "temporal", "boolean"):
                sim_categories[col] = "text"

    if replace_items_desc:
        steps.append(f"Find and replace in column(s): {'; '.join(replace_items_desc)}")
        transform_count += 1

    # Step 4 (CTE step_case): Lowercase / Uppercase
    lower_cols = [r["col"] for r in kept_rows if sim_categories[r["col"]] == "text" and r["lower_var"].get()]
    if lower_cols:
        steps.append(f"Convert to lowercase in column(s): {', '.join(lower_cols)}")
        transform_count += 1

    upper_cols = [r["col"] for r in kept_rows if sim_categories[r["col"]] == "text" and r["upper_var"].get()]
    if upper_cols:
        steps.append(f"Convert to uppercase in column(s): {', '.join(upper_cols)}")
        transform_count += 1

    # Step 5 (CTE step_null): Null values -> NULL
    null_cols = [r["col"] for r in kept_rows if r["null_var"].get()]
    if null_cols:
        tokens_str = null_values.strip() or "(none)"
        case_str = "case-insensitive" if case_insensitive else "case-sensitive"
        steps.append(f"Convert null values [{tokens_str}] ({case_str}) to NULL in column(s): {', '.join(null_cols)}")
        transform_count += 1

    # Step 6 (CTE step_empty): Empty -> NULL
    empty_cols = [r["col"] for r in kept_rows if r["empty_var"].get()]
    if empty_cols:
        steps.append(f"Convert empty/blank values to NULL in column(s): {', '.join(empty_cols)}")
        transform_count += 1

    # Step 7 (CTE step_filtered): Drop rows if NULL
    drop_null_cols = [r["col"] for r in kept_rows if r["drop_null_var"].get()]
    if drop_null_cols:
        steps.append(f"Drop rows if NULL in column(s): {', '.join(drop_null_cols)}")
        transform_count += 1

    # Step 8 (CTE step_dedup_cols): Per-column / composite key deduplication
    first_by = first_by.strip() or "By Order"
    kept_date_cols = [r["col"] for r in kept_rows if r["category"] == "temporal"]
    use_specific_date = first_by != "By Order" and first_by in kept_date_cols
    order_desc = f"keeping first by '{first_by}' ascending" if use_specific_date else "keeping first by original row order"

    dedup_col_names = [r["col"] for r in kept_rows if r["dedup_var"].get()]
    if dedup_col_names:
        effective_dedup_cols = [c for c in dedup_col_names if c != first_by] if use_specific_date else dedup_col_names
        if effective_dedup_cols:
            if dedup_mode == "Per Column (Sequential)":
                for col_name in effective_dedup_cols:
                    steps.append(f"Deduplicate column '{col_name}' ({order_desc})")
                    transform_count += 1
            else:
                steps.append(f"Deduplicate by composite key ({', '.join(effective_dedup_cols)}) ({order_desc})")
                transform_count += 1
        else:
            steps.append(f"Warning: '{first_by}' is excluded from Dedup Col when ordering by '{first_by}'")

    # Step 9 (CTE step_dedup_full): Full-row deduplication
    if dedup_whole_rows:
        if use_specific_date:
            steps.append(f"Remove duplicate full rows across selected columns excluding '{first_by}' ({order_desc})")
        else:
            steps.append(f"Remove duplicate full rows across selected columns ({order_desc})")
        transform_count += 1

    # Step 10: Final sort & export stage
    steps.append("Restore original row order")

    limit_mode = export_limit_mode.strip() or "All Rows"
    limit_val = export_limit_value.strip()
    fmt = output_format
    if limit_mode == "First X Rows":
        steps.append(f"Export first {limit_val or 'X'} rows as {fmt}")
        transform_count += 1
    elif limit_mode == "Random Sample (%)":
        steps.append(f"Export ~{limit_val or 'X'}% random sample as {fmt}")
        transform_count += 1
    else:
        steps.append(f"Export all cleaned rows as {fmt}")

    return transform_count, steps
