from functools import partial
import math
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import tkinter.font as tkfont

if __package__:
    from . import cleaning_rules, cleaning_workers, preview_table
    from .cleaning_workers import PREVIEW_ROW_LIMIT
    from .display_formatting import format_duration, format_preview_cell
    from .duckdb_queries import build_source_relation_sql, is_numeric_category
else:
    import cleaning_rules
    import cleaning_workers
    import preview_table
    from cleaning_workers import PREVIEW_ROW_LIMIT
    from display_formatting import format_duration, format_preview_cell
    from duckdb_queries import build_source_relation_sql, is_numeric_category


try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    HAS_DND = True
except ImportError:
    HAS_DND = False


HSCROLL_UNIT_MULTIPLIER = 16

DEFAULT_NULL_VALUES_TEXT = "Null, NaN, None, N/A"

OUTPUT_FORMATS = [
    "Parquet",
    "CSV",
]

EXPORT_LIMIT_MODES = [
    "All Rows",
    "First X Rows",
    "Random Sample (%)",
]

DEDUP_MODES = [
    "Composite Key",
    "Per Column (Sequential)",
]

RULE_OPTIONS = [
    ("ws_var", "Whitespace", "WS"),
    ("lower_var", "Lowercase", "Lower"),
    ("upper_var", "Uppercase", "Upper"),
    ("null_var", "Nulls -> NULL", "Null"),
    ("empty_var", "Empty -> NULL", "Empty"),
    ("drop_null_var", "Drop if NULL", "DropNULL"),
    ("dedup_var", "Dedup Col", "Dedup"),
]


SCROLL_BIND_TAG = "RulesCanvasScroll"

selected_source = None
source_relation_sql = ""
total_source_rows = 0
raw_total_nulls = 0
row_widget_refs = []
header_rules_mb = None
header_rule_vars = {}
header_keep_var = None
header_keep_chk = None
steps_window_visible = False
is_busy = False


def load_source(source_path):
    global is_busy

    if is_busy:
        return
    if not os.path.exists(source_path):
        messagebox.showerror("Not Found", f"File does not exist:\n{source_path}")
        return
    if os.path.isdir(source_path):
        messagebox.showerror("Invalid File", "Folder input is not supported. Please select a single .parquet or .csv file.")
        return
    if not source_path.lower().endswith((".parquet", ".csv", ".tsv", ".csv.gz")):
        messagebox.showerror("Unsupported File", "Please select a single .parquet or .csv file.")
        return

    rel_sql = build_source_relation_sql(source_path)

    is_busy = True
    set_controls_state("disabled")
    upload_btn.config(state="disabled")
    cancel_btn.config(state="normal")
    status_label.config(text="Inspecting source schema, stats, and row count...", fg="#1f6aa5")

    threading.Thread(
        target=cleaning_workers.load_source_worker,
        args=(
            source_path,
            rel_sql,
            partial(root.after, 0, _on_load_done),
            partial(root.after, 0, _on_worker_error),
        ),
        daemon=True,
    ).start()


def _on_load_done(
    source_path,
    rel_sql,
    col_specs,
    total_rows,
    total_nulls,
    numeric_stats_map,
    col_preview_stats,
    sample_table,
    elapsed,
):
    global selected_source, source_relation_sql, total_source_rows, raw_total_nulls, is_busy

    is_busy = False
    selected_source = source_path
    source_relation_sql = rel_sql
    total_source_rows = total_rows
    raw_total_nulls = total_nulls

    display_name = os.path.basename(os.path.normpath(source_path))
    file_label.config(text=f"{display_name}  ({total_source_rows:,} total rows, {len(col_specs)} cols)", fg="#111111")

    display_info_map = {}
    for col_name in sample_table.column_names:
        if col_name in numeric_stats_map:
            display_info_map[col_name] = numeric_stats_map[col_name]
        else:
            non_nulls = [v for v in sample_table[col_name].to_pylist() if v is not None]
            display_info_map[col_name] = format_preview_cell(non_nulls[0]) if non_nulls else "NULL"

    dedup_mode_var.set("Composite Key")
    row_dedup_var.set(False)
    case_insensitive_var.set(False)
    show_unique_var.set(False)
    export_limit_mode_var.set("All Rows")
    export_limit_val_var.set("")

    build_column_rows(col_specs, display_info_map)
    sync_date_dedup_options(reset_to_default=True)
    render_preview(sample_table, col_preview_stats)
    refresh_steps_window()

    preview_info_label.config(
        text=(
            f"Showing first {PREVIEW_ROW_LIMIT} rows   |   "
            f"Full Dataset — Before: {total_source_rows:,} rows  |  "
            f"After: — (click 'Preview Changes')  |  "
            f"NULL cells: {raw_total_nulls:,}"
        ),
        fg="#111111",
    )

    set_controls_state("normal")
    upload_btn.config(state="normal")
    cancel_btn.config(state="disabled")
    status_label.config(
        text=f"Loaded in {format_duration(elapsed)}.",
        fg="#555555",
    )


def on_drop(event):
    if is_busy:
        return
    paths = root.tk.splitlist(event.data)
    if paths:
        load_source(paths[0].strip())


def upload_file():
    if is_busy:
        return
    path = filedialog.askopenfilename(
        title="Select a Parquet or CSV file",
        filetypes=[
            ("Parquet & CSV Files", "*.parquet *.csv *.tsv *.csv.gz"),
            ("Parquet Files", "*.parquet"),
            ("CSV Files", "*.csv *.tsv *.csv.gz"),
            ("All Files", "*.*"),
        ],
    )
    if path:
        load_source(path)


def on_export_limit_mode_changed(event=None):
    if is_busy or not selected_source:
        export_limit_val_entry.config(state="disabled")
        refresh_steps_window()
        return
    mode = export_limit_mode_var.get()
    if mode == "All Rows":
        export_limit_val_entry.config(state="disabled")
    elif mode == "First X Rows":
        export_limit_val_entry.config(state="normal")
        if not export_limit_val_var.get().strip():
            export_limit_val_var.set("1000")
    else:
        export_limit_val_entry.config(state="normal")
        if not export_limit_val_var.get().strip():
            export_limit_val_var.set("10")
    refresh_steps_window()


def parse_export_limit():
    """Validate and return (mode, numeric_value) for export limiting."""
    mode = export_limit_mode_var.get().strip() or "All Rows"
    if mode == "All Rows":
        return "all", None

    raw = export_limit_val_var.get().strip()
    if not raw:
        raise ValueError(f"Please enter a value for '{mode}'.")

    if mode == "First X Rows":
        try:
            count = int(raw)
        except ValueError:
            raise ValueError("'First X Rows' must be a positive whole number (e.g. 1000).")
        if count <= 0:
            raise ValueError("'First X Rows' must be greater than 0.")
        return "first_x", count

    if mode == "Random Sample (%)":
        try:
            pct = float(raw)
        except ValueError:
            raise ValueError("'Random Sample (%)' must be a number between 0 and 100 (e.g. 10 or 2.5).")
        if not math.isfinite(pct) or pct <= 0.0 or pct > 100.0:
            raise ValueError("'Random Sample (%)' must be greater than 0 and at most 100.")
        return "random_pct", pct

    return "all", None


def set_controls_state(state):
    has_source = bool(selected_source)
    effective = state if has_source else "disabled"
    preview_btn.config(state=effective)
    export_btn.config(state=effective)
    null_values_entry.config(state=effective)
    case_insensitive_chk.config(state=effective)
    show_unique_chk.config(state=effective)
    row_dedup_chk.config(state=effective)
    first_by_cb.config(state="readonly" if effective == "normal" else "disabled")
    dedup_mode_cb.config(state="readonly" if effective == "normal" else "disabled")
    out_format_cb.config(state="readonly" if effective == "normal" else "disabled")
    export_limit_mode_cb.config(state="readonly" if effective == "normal" else "disabled")

    if effective == "normal" and export_limit_mode_var.get() != "All Rows":
        export_limit_val_entry.config(state="normal")
    else:
        export_limit_val_entry.config(state="disabled")

    if header_keep_chk is not None:
        header_keep_chk.config(state=effective)
    if header_rules_mb is not None:
        header_rules_mb.config(state=effective)

    for row in row_widget_refs:
        row["keep_chk"].config(state=effective)
        row_effective = effective if row["keep_var"].get() else "disabled"
        row["rules_mb"].config(state=row_effective)
        row["find_entry"].config(state=row_effective)
        row["replace_entry"].config(state=row_effective)


def _update_row_rules_button(row):
    active_labels = [label for var_key, label, _ in RULE_OPTIONS if row[var_key].get()]
    active_short = [short for var_key, _, short in RULE_OPTIONS if row[var_key].get()]

    count = len(active_labels)
    if count == 0:
        row["rules_mb"].config(text="None ▾", fg="#666666")
    elif count == 1:
        row["rules_mb"].config(text=f"{active_labels[0]} ▾", fg="#111111")
    elif count <= 4:
        row["rules_mb"].config(text=f"{', '.join(active_short)} ▾", fg="#111111")
    else:
        row["rules_mb"].config(text=f"{count} Rules ▾", fg="#111111")


def _apply_row_keep_visual_state(row):
    is_kept = row["keep_var"].get()
    if is_kept:
        row["col_label"].config(fg="#111111")
        row["type_label"].config(fg="#555555")
        row["info_label"].config(fg="#333333" if is_numeric_category(row["category"]) else "#555555")
        if not is_busy and selected_source:
            row["rules_mb"].config(state="normal")
            row["find_entry"].config(state="normal")
            row["replace_entry"].config(state="normal")
        _update_row_rules_button(row)
    else:
        row["col_label"].config(fg="#999999")
        row["type_label"].config(fg="#aaaaaa")
        row["info_label"].config(fg="#aaaaaa")
        row["rules_mb"].config(state="disabled", fg="#999999")
        row["find_entry"].config(state="disabled")
        row["replace_entry"].config(state="disabled")


def sync_date_dedup_options(reset_to_default=False):
    kept_date_cols = [
        r["col"] for r in row_widget_refs if r["keep_var"].get() and r["category"] == "temporal"
    ]
    options = ["By Order"] + kept_date_cols
    first_by_cb.config(values=options)
    current_val = first_by_var.get()
    if reset_to_default or current_val not in options:
        first_by_var.set("By Order")


def _sync_all_headers():
    if not row_widget_refs:
        return
    if header_keep_var is not None:
        header_keep_var.set(all(r["keep_var"].get() for r in row_widget_refs))
    kept_rows = [r for r in row_widget_refs if r["keep_var"].get()]
    for var_key, _, _ in RULE_OPTIONS:
        if var_key in header_rule_vars:
            header_rule_vars[var_key].set(bool(kept_rows) and all(r[var_key].get() for r in kept_rows))


def on_row_keep_changed(row):
    _apply_row_keep_visual_state(row)
    _sync_all_headers()
    sync_date_dedup_options(reset_to_default=False)
    refresh_steps_window()


def on_row_rule_changed(row, changed_key=None):
    # Keep Lowercase and Uppercase mutually exclusive per column
    if changed_key == "lower_var" and row["lower_var"].get():
        row["upper_var"].set(False)
    elif changed_key == "upper_var" and row["upper_var"].get():
        row["lower_var"].set(False)

    _update_row_rules_button(row)
    _sync_all_headers()
    refresh_steps_window()


def clear_row_rules(row):
    if is_busy:
        return
    for var_key, _, _ in RULE_OPTIONS:
        row[var_key].set(False)
    on_row_rule_changed(row)


def on_header_keep_toggle():
    if is_busy or header_keep_var is None:
        return
    new_val = header_keep_var.get()
    for row in row_widget_refs:
        row["keep_var"].set(new_val)
        _apply_row_keep_visual_state(row)
    _sync_all_headers()
    sync_date_dedup_options(reset_to_default=False)
    refresh_steps_window()


def on_header_rule_toggle(var_key):
    if is_busy or var_key not in header_rule_vars:
        return
    new_val = header_rule_vars[var_key].get()

    # Keep Lowercase and Uppercase mutually exclusive on bulk header toggle
    if var_key == "lower_var" and new_val and "upper_var" in header_rule_vars:
        header_rule_vars["upper_var"].set(False)
    elif var_key == "upper_var" and new_val and "lower_var" in header_rule_vars:
        header_rule_vars["lower_var"].set(False)

    for row in row_widget_refs:
        if not row["keep_var"].get():
            continue
        row[var_key].set(new_val)
        if var_key == "lower_var" and new_val:
            row["upper_var"].set(False)
        elif var_key == "upper_var" and new_val:
            row["lower_var"].set(False)
        _update_row_rules_button(row)
    _sync_all_headers()
    refresh_steps_window()


def clear_all_column_rules():
    if is_busy:
        return
    for var_key, _, _ in RULE_OPTIONS:
        if var_key in header_rule_vars:
            header_rule_vars[var_key].set(False)
    for row in row_widget_refs:
        for var_key, _, _ in RULE_OPTIONS:
            row[var_key].set(False)
        _update_row_rules_button(row)
    refresh_steps_window()


def attach_scroll_tag(widget):
    widget.bindtags((SCROLL_BIND_TAG,) + widget.bindtags())


def build_column_rows(col_specs, display_info_map):
    global header_rules_mb, header_keep_var, header_keep_chk

    for widget in rows_frame.winfo_children():
        widget.destroy()
    row_widget_refs.clear()
    header_rule_vars.clear()

    # Row 0: Table Headers
    header_keep_var = tk.BooleanVar(value=True)
    header_keep_chk = tk.Checkbutton(
        rows_frame,
        text="Keep",
        variable=header_keep_var,
        font=("Segoe UI", 8, "bold"),
        command=on_header_keep_toggle,
    )
    header_keep_chk.grid(row=0, column=0, padx=6, pady=(0, 6))
    attach_scroll_tag(header_keep_chk)

    text_headers = [
        (1, "Column", 20),
        (2, "Type", 18),
        (3, "Sample Value / Numeric Stats", 40),
        (5, "Find (comma-sep)", 23),
        (6, "Replace With (comma-sep)", 23),
    ]
    for col_idx, label_text, width in text_headers:
        lbl = tk.Label(rows_frame, text=label_text, font=("Segoe UI", 8, "bold"), width=width, anchor="w")
        lbl.grid(row=0, column=col_idx, padx=6, pady=(0, 6), sticky="w")
        attach_scroll_tag(lbl)

    # Header-level multi-select dropdown to bulk-toggle cleaning rules across all selected columns
    header_rules_mb = tk.Menubutton(
        rows_frame,
        text="Cleaning Rules (All) ▾",
        relief="raised",
        bd=1,
        indicatoron=False,
        anchor="w",
        padx=8,
        pady=3,
        width=28,
        font=("Segoe UI", 8, "bold"),
    )
    header_rules_menu = tk.Menu(header_rules_mb, tearoff=0, font=("Segoe UI", 8))
    for var_key, label_text, _ in RULE_OPTIONS:
        h_var = tk.BooleanVar(value=False)
        header_rule_vars[var_key] = h_var
        header_rules_menu.add_checkbutton(
            label=label_text,
            variable=h_var,
            command=lambda vk=var_key: on_header_rule_toggle(vk),
        )
    header_rules_menu.add_separator()
    header_rules_menu.add_command(label="Clear all rules", command=clear_all_column_rules)
    header_rules_mb.config(menu=header_rules_menu)
    header_rules_mb.grid(row=0, column=4, padx=6, pady=(0, 6), sticky="w")
    attach_scroll_tag(header_rules_mb)

    for idx, spec in enumerate(col_specs, start=1):
        col_name = spec["col"]
        duck_type = spec["duck_type"]
        display_type = spec["display_type"]
        category = spec["category"]
        info_val = display_info_map.get(col_name, "")

        keep_var = tk.BooleanVar(value=True)
        ws_var = tk.BooleanVar(value=False)
        lower_var = tk.BooleanVar(value=False)
        upper_var = tk.BooleanVar(value=False)
        null_var = tk.BooleanVar(value=False)
        empty_var = tk.BooleanVar(value=False)
        drop_null_var = tk.BooleanVar(value=False)
        dedup_var = tk.BooleanVar(value=False)
        find_var = tk.StringVar(value="")
        replace_var = tk.StringVar(value="")

        find_var.trace_add("write", lambda *_args: refresh_steps_window())
        replace_var.trace_add("write", lambda *_args: refresh_steps_window())

        keep_chk = tk.Checkbutton(rows_frame, variable=keep_var)
        col_label = tk.Label(rows_frame, text=col_name, font=("Segoe UI", 9), width=20, anchor="w", fg="#111111")
        short_dtype = (display_type[:20] + "…") if len(display_type) > 21 else display_type
        type_label = tk.Label(rows_frame, text=short_dtype, font=("Consolas", 8), width=18, anchor="w", fg="#555555")

        if is_numeric_category(category):
            display_text = info_val
        else:
            display_text = (info_val[:38] + "…") if len(info_val) > 39 else info_val

        info_label = tk.Label(
            rows_frame,
            text=display_text,
            font=("Consolas", 8),
            width=40,
            anchor="w",
            fg="#333333" if is_numeric_category(category) else "#555555",
        )

        rules_mb = tk.Menubutton(
            rows_frame,
            text="None ▾",
            relief="groove",
            bd=1,
            indicatoron=False,
            anchor="w",
            padx=8,
            pady=3,
            width=28,
            font=("Segoe UI", 8),
            fg="#666666",
            bg="#ffffff",
        )
        rules_menu = tk.Menu(rules_mb, tearoff=0, font=("Segoe UI", 8))

        # 50% larger input boxes (23 chars vs previous 15 chars)
        find_entry = tk.Entry(rows_frame, textvariable=find_var, font=("Consolas", 8), width=23)
        replace_entry = tk.Entry(rows_frame, textvariable=replace_var, font=("Consolas", 8), width=23)

        row_item = {
            "col": col_name,
            "duck_type": duck_type,
            "display_type": display_type,
            "category": category,
            "keep_var": keep_var,
            "ws_var": ws_var,
            "lower_var": lower_var,
            "upper_var": upper_var,
            "null_var": null_var,
            "empty_var": empty_var,
            "drop_null_var": drop_null_var,
            "dedup_var": dedup_var,
            "find_var": find_var,
            "replace_var": replace_var,
            "keep_chk": keep_chk,
            "col_label": col_label,
            "type_label": type_label,
            "info_label": info_label,
            "rules_mb": rules_mb,
            "find_entry": find_entry,
            "replace_entry": replace_entry,
        }

        keep_chk.config(command=lambda r=row_item: on_row_keep_changed(r))

        for var_key, label_text, _ in RULE_OPTIONS:
            rules_menu.add_checkbutton(
                label=label_text,
                variable=row_item[var_key],
                command=lambda r=row_item, vk=var_key: on_row_rule_changed(r, vk),
            )
        rules_menu.add_separator()
        rules_menu.add_command(label="Clear all", command=lambda r=row_item: clear_row_rules(r))
        rules_mb.config(menu=rules_menu)

        for w in (keep_chk, col_label, type_label, info_label, rules_mb, find_entry, replace_entry):
            attach_scroll_tag(w)

        keep_chk.grid(row=idx, column=0, padx=6, pady=2)
        col_label.grid(row=idx, column=1, padx=6, pady=2, sticky="w")
        type_label.grid(row=idx, column=2, padx=6, pady=2, sticky="w")
        info_label.grid(row=idx, column=3, padx=6, pady=2, sticky="w")
        rules_mb.grid(row=idx, column=4, padx=6, pady=2, sticky="w")
        find_entry.grid(row=idx, column=5, padx=6, pady=2, sticky="w")
        replace_entry.grid(row=idx, column=6, padx=6, pady=2, sticky="w")

        row_widget_refs.append(row_item)

    rows_frame.update_idletasks()
    canvas.configure(scrollregion=canvas.bbox("all"))
    canvas.yview_moveto(0)


def refresh_steps_window():
    count, steps = cleaning_rules.build_cleaning_steps_list(
        selected_source,
        row_widget_refs,
        null_values=null_values_var.get(),
        case_insensitive=case_insensitive_var.get(),
        first_by=first_by_var.get(),
        dedup_mode=dedup_mode_var.get(),
        dedup_whole_rows=row_dedup_var.get(),
        export_limit_mode=export_limit_mode_var.get(),
        export_limit_value=export_limit_val_var.get(),
        output_format=out_format_var.get(),
    )
    if count > 0:
        steps_toggle_btn.config(text=f"Cleaning Steps ({count})")
    else:
        steps_toggle_btn.config(text="Cleaning Steps")

    if not steps_window.winfo_exists():
        return

    steps_text.config(state="normal")
    steps_text.delete("1.0", "end")
    if not steps:
        steps_text.insert("end", "Open a Parquet or CSV file to view the ordered cleaning steps.")
    else:
        for idx, desc in enumerate(steps, start=1):
            steps_text.insert("end", f"{idx}. {desc}\n")
    steps_text.config(state="disabled")


def toggle_steps_window():
    global steps_window_visible
    if steps_window_visible and steps_window.winfo_exists():
        hide_steps_window()
    else:
        refresh_steps_window()
        steps_window.deiconify()
        steps_window.lift()
        steps_window_visible = True
        steps_toggle_btn.config(relief="sunken")


def hide_steps_window():
    global steps_window_visible
    if steps_window.winfo_exists():
        steps_window.withdraw()
    steps_window_visible = False
    steps_toggle_btn.config(relief="raised")


def run_preview():
    global is_busy
    if is_busy:
        return

    try:
        full_sql = build_cleaning_sql()
        kept_cols = [r["col"] for r in row_widget_refs if r["keep_var"].get()]
    except Exception as e:
        messagebox.showwarning("Invalid Cleaning Configuration", str(e))
        return

    refresh_steps_window()
    include_unique = show_unique_var.get()

    is_busy = True
    set_controls_state("disabled")
    upload_btn.config(state="disabled")
    cancel_btn.config(state="normal")
    status_label.config(text="Calculating full dataset stats and generating 500-row preview...", fg="#1f6aa5")

    threading.Thread(
        target=cleaning_workers.preview_worker,
        args=(
            full_sql,
            kept_cols,
            include_unique,
            partial(root.after, 0, _on_preview_done),
            partial(root.after, 0, _on_worker_error),
        ),
        daemon=True,
    ).start()


def _on_preview_done(clean_table, col_preview_stats, after_rows, null_total, elapsed):
    global is_busy
    is_busy = False
    set_controls_state("normal")
    upload_btn.config(state="normal")
    cancel_btn.config(state="disabled")

    render_preview(clean_table, col_preview_stats)

    removed_total = max(0, total_source_rows - after_rows)
    preview_info_label.config(
        text=(
            f"Showing first {PREVIEW_ROW_LIMIT} rows   |   "
            f"Full Dataset — Before: {total_source_rows:,} rows  |  "
            f"After: {after_rows:,} rows ({removed_total:,} removed)  |  "
            f"NULL cells: {null_total:,}"
        ),
        fg="#111111",
    )

    status_label.config(
        text=f"Completed in {format_duration(elapsed)}.",
        fg="#27ae60",
    )


def start_clean_and_export():
    global is_busy
    if is_busy or not selected_source:
        return

    try:
        full_sql = build_cleaning_sql()
        kept_cols = [r["col"] for r in row_widget_refs if r["keep_var"].get()]
        limit_mode, limit_val = parse_export_limit()
    except Exception as e:
        messagebox.showwarning("Invalid Cleaning Configuration", str(e))
        return

    refresh_steps_window()

    fmt = out_format_var.get()
    is_parquet = fmt == "Parquet"
    default_ext = ".parquet" if is_parquet else ".csv"
    filetypes = [("Parquet File", "*.parquet")] if is_parquet else [("CSV File", "*.csv")]

    base_name = os.path.splitext(os.path.basename(os.path.normpath(selected_source)))[0]
    if base_name.endswith(".tar") or base_name.endswith(".csv"):
        base_name = os.path.splitext(base_name)[0]

    out_path = filedialog.asksaveasfilename(
        title="Save Cleaned Dataset",
        initialfile=f"{base_name}_cleaned{default_ext}",
        defaultextension=default_ext,
        filetypes=filetypes,
    )
    if not out_path:
        return

    # Prevent overwriting the active input file
    src_real = os.path.realpath(selected_source)
    out_real = os.path.realpath(out_path)
    if out_real == src_real:
        messagebox.showerror(
            "Invalid Destination",
            "Cannot overwrite the active input file.",
        )
        return

    if os.path.isdir(out_path):
        messagebox.showerror("Invalid Destination", "Selected output path is an existing directory.")
        return

    is_busy = True
    set_controls_state("disabled")
    upload_btn.config(state="disabled")
    cancel_btn.config(state="normal")
    status_label.config(text=f"Streaming cleaned data to {os.path.basename(out_path)}...", fg="#1f6aa5")

    threading.Thread(
        target=cleaning_workers.export_worker,
        args=(
            full_sql,
            kept_cols,
            out_path,
            is_parquet,
            limit_mode,
            limit_val,
            partial(root.after, 0, _on_export_done),
            partial(root.after, 0, _on_worker_error),
        ),
        daemon=True,
    ).start()


def _on_export_done(out_path, written_rows, written_nulls, elapsed):
    global is_busy
    is_busy = False
    set_controls_state("normal")
    upload_btn.config(state="normal")
    cancel_btn.config(state="disabled")

    removed_rows = max(0, total_source_rows - written_rows)
    size_mb = os.path.getsize(out_path) / (1024 * 1024)

    preview_info_label.config(
        text=(
            f"Showing first {PREVIEW_ROW_LIMIT} rows   |   "
            f"Full Dataset — Before: {total_source_rows:,} rows  |  "
            f"After: {written_rows:,} rows ({removed_rows:,} removed)  |  "
            f"NULL cells: {written_nulls:,}"
        ),
        fg="#111111",
    )

    status_label.config(
        text=f"Saved {os.path.basename(out_path)} ({size_mb:.2f} MB) in {format_duration(elapsed)}.",
        fg="#27ae60",
    )


def _on_worker_error(err_msg):
    global is_busy
    is_busy = False
    set_controls_state("normal")
    upload_btn.config(state="normal")
    cancel_btn.config(state="disabled")
    if "interrupt" in err_msg.lower():
        status_label.config(text="Operation cancelled.", fg="#c0392b")
    else:
        status_label.config(text=f"Error: {err_msg}", fg="#c0392b")
        messagebox.showerror("Cleaning Error", err_msg)


def request_cancel():
    cleaning_workers.interrupt_active_operation()
    cancel_btn.config(state="disabled")
    status_label.config(text="Cancelling DuckDB operation...", fg="#c0392b")


def on_window_close():
    if is_busy:
        if not messagebox.askyesno(
            "Operation Running",
            "A job is currently running. Cancel and close the window?",
        ):
            return
        request_cancel()
        root.after(150, _wait_and_close)
        return
    root.destroy()


def _wait_and_close():
    if is_busy:
        root.after(100, _wait_and_close)
    else:
        root.destroy()


def build_cleaning_sql():
    return cleaning_rules.build_cleaning_sql(
        source_relation_sql,
        row_widget_refs,
        dedup_whole_rows=row_dedup_var.get(),
        first_by=first_by_var.get(),
        dedup_mode=dedup_mode_var.get(),
        null_values=null_values_var.get(),
        case_insensitive=case_insensitive_var.get(),
    )


def render_preview(arrow_table, col_preview_stats):
    preview_table.render_treeview(
        preview_tree,
        arrow_table,
        col_preview_stats,
        header_canvas=preview_header_canvas,
        header_bold_font=preview_header_bold_font,
        stat_font=preview_stat_font,
        stat_bold_font=preview_stat_bold_font,
    )


# --- Desktop Window ---
root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
root.title("Data Cleaning Tool")
root.geometry("1460x780")
root.minsize(1240, 600)
root.protocol("WM_DELETE_WINDOW", on_window_close)

preview_header_bold_font = tkfont.Font(family="Segoe UI", size=8, weight="bold")
preview_stat_font = tkfont.Font(family="Segoe UI", size=8, weight="normal")
preview_stat_bold_font = tkfont.Font(family="Segoe UI", size=8, weight="bold")

if HAS_DND:
    root.drop_target_register(DND_FILES)
    root.dnd_bind("<<Drop>>", on_drop)

# Hidden Toggleable Window for Step-by-Step Cleaning Order
steps_window = tk.Toplevel(root)
steps_window.title("Cleaning Steps (Execution Order)")
steps_window.geometry("560x380")
steps_window.minsize(420, 260)
steps_window.protocol("WM_DELETE_WINDOW", hide_steps_window)
steps_window.withdraw()

tk.Label(
    steps_window,
    text="Active Cleaning Pipeline (Exact Execution Order):",
    font=("Segoe UI", 9, "bold"),
    anchor="w",
).pack(fill="x", padx=12, pady=(10, 6))

steps_text_frame = tk.Frame(steps_window)
steps_text_frame.pack(fill="both", expand=True, padx=12, pady=(0, 10))

steps_text = tk.Text(
    steps_text_frame,
    font=("Consolas", 9),
    wrap="word",
    bg="#fafafa",
    fg="#111111",
    padx=8,
    pady=8,
    state="disabled",
)
steps_scroll = ttk.Scrollbar(steps_text_frame, orient="vertical", command=steps_text.yview)
steps_text.configure(yscrollcommand=steps_scroll.set)
steps_text.pack(side="left", fill="both", expand=True)
steps_scroll.pack(side="right", fill="y")

# Top Bar: File Loader + Export Controls
top_frame = tk.Frame(root)
top_frame.pack(fill="x", padx=16, pady=(12, 8))

upload_btn = tk.Button(top_frame, text="Open File", font=("Segoe UI", 10, "bold"), width=11, command=upload_file)
upload_btn.pack(side="left")

hint_text = (
    "Drag & drop or open a .parquet or .csv file"
    if HAS_DND
    else "Open a .parquet or .csv file"
)
file_label = tk.Label(top_frame, text=hint_text, font=("Segoe UI", 10), fg="#555555")
file_label.pack(side="left", padx=12)

export_btn = tk.Button(
    top_frame,
    text="Clean & Export...",
    font=("Segoe UI", 10, "bold"),
    bg="#1f6aa5",
    fg="white",
    width=16,
    state="disabled",
    command=start_clean_and_export,
)
export_btn.pack(side="right")

out_format_var = tk.StringVar(value="Parquet")
out_format_cb = ttk.Combobox(
    top_frame,
    textvariable=out_format_var,
    values=OUTPUT_FORMATS,
    state="disabled",
    font=("Segoe UI", 9),
    width=9,
)
out_format_cb.pack(side="right", padx=(4, 8))
tk.Label(top_frame, text="Output:", font=("Segoe UI", 9, "bold")).pack(side="right")

export_limit_val_var = tk.StringVar(value="")
export_limit_val_entry = tk.Entry(
    top_frame,
    textvariable=export_limit_val_var,
    font=("Consolas", 9),
    width=8,
    state="disabled",
)
export_limit_val_entry.pack(side="right", padx=(4, 10))

export_limit_mode_var = tk.StringVar(value="All Rows")
export_limit_mode_cb = ttk.Combobox(
    top_frame,
    textvariable=export_limit_mode_var,
    values=EXPORT_LIMIT_MODES,
    state="disabled",
    font=("Segoe UI", 9),
    width=17,
)
export_limit_mode_cb.bind("<<ComboboxSelected>>", on_export_limit_mode_changed)
export_limit_mode_cb.pack(side="right", padx=(4, 0))
tk.Label(top_frame, text="Export:", font=("Segoe UI", 9, "bold")).pack(side="right")

preview_btn = tk.Button(
    top_frame,
    text="Preview Changes",
    font=("Segoe UI", 9, "bold"),
    width=15,
    state="disabled",
    command=run_preview,
)
preview_btn.pack(side="right", padx=(0, 12))

steps_toggle_btn = tk.Button(
    top_frame,
    text="Cleaning Steps",
    font=("Segoe UI", 9),
    width=16,
    command=toggle_steps_window,
)
steps_toggle_btn.pack(side="right", padx=(0, 8))

cancel_btn = tk.Button(
    top_frame,
    text="Cancel",
    font=("Segoe UI", 9),
    width=8,
    state="disabled",
    command=request_cancel,
)
cancel_btn.pack(side="right", padx=(0, 6))

# Global Rules Bar (Null tokens + Preview Stats + Deduplication)
rules_bar = tk.LabelFrame(root, text="Global Rules", font=("Segoe UI", 9, "bold"), padx=10, pady=6)
rules_bar.pack(fill="x", padx=16, pady=(0, 6))

row1 = tk.Frame(rules_bar)
row1.pack(fill="x", pady=(0, 4))

tk.Label(row1, text="Null Values -> NULL:", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 6))
null_values_var = tk.StringVar(value=DEFAULT_NULL_VALUES_TEXT)
null_values_entry = tk.Entry(row1, textvariable=null_values_var, font=("Consolas", 9), width=42, state="disabled")
null_values_entry.pack(side="left", padx=(0, 8))

case_insensitive_var = tk.BooleanVar(value=False)
case_insensitive_chk = tk.Checkbutton(
    row1, text="Case-insensitive", variable=case_insensitive_var, font=("Segoe UI", 8), state="disabled"
)
case_insensitive_chk.pack(side="left", padx=(0, 18))

show_unique_var = tk.BooleanVar(value=False)
show_unique_chk = tk.Checkbutton(
    row1,
    text="Show unique values per column in preview",
    variable=show_unique_var,
    font=("Segoe UI", 8, "bold"),
    state="disabled",
)
show_unique_chk.pack(side="left")

row2 = tk.Frame(rules_bar)
row2.pack(fill="x")

row_dedup_var = tk.BooleanVar(value=False)
row_dedup_chk = tk.Checkbutton(
    row2,
    text="Remove duplicate rows",
    variable=row_dedup_var,
    font=("Segoe UI", 8, "bold"),
    state="disabled",
)
row_dedup_chk.pack(side="left", padx=(0, 16))

tk.Label(row2, text="Deduplicate keeping first by:", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 6))
first_by_var = tk.StringVar(value="By Order")
first_by_cb = ttk.Combobox(
    row2,
    textvariable=first_by_var,
    values=["By Order"],
    state="disabled",
    font=("Segoe UI", 8),
    width=24,
)
first_by_cb.pack(side="left", padx=(0, 16))

tk.Label(row2, text="Column dedup mode:", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 6))
dedup_mode_var = tk.StringVar(value="Composite Key")
dedup_mode_cb = ttk.Combobox(
    row2,
    textvariable=dedup_mode_var,
    values=DEDUP_MODES,
    state="disabled",
    font=("Segoe UI", 8),
    width=24,
)
dedup_mode_cb.pack(side="left")

# Live-update the hidden Cleaning Steps window whenever global settings change
for _tracked_var in (
    null_values_var,
    case_insensitive_var,
    row_dedup_var,
    first_by_var,
    dedup_mode_var,
    out_format_var,
    export_limit_val_var,
):
    _tracked_var.trace_add("write", lambda *_args: refresh_steps_window())

# Split Pane: Column Rules Table (top) + Single Preview Output (bottom)
main_paned = ttk.PanedWindow(root, orient="vertical")
main_paned.pack(fill="both", expand=True, padx=16, pady=4)

table_container = tk.Frame(main_paned, bd=1, relief="sunken")
main_paned.add(table_container, weight=3)

canvas = tk.Canvas(table_container, highlightthickness=0)
scrollbar = ttk.Scrollbar(table_container, orient="vertical", command=canvas.yview)
rows_frame = tk.Frame(canvas)

rows_frame.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
canvas.create_window((0, 0), window=rows_frame, anchor="nw")
canvas.configure(yscrollcommand=scrollbar.set)

canvas.pack(side="left", fill="both", expand=True, padx=8, pady=8)
scrollbar.pack(side="right", fill="y")


def _on_rules_mousewheel(event):
    if event.num == 4:
        canvas.yview_scroll(-1, "units")
    elif event.num == 5:
        canvas.yview_scroll(1, "units")
    else:
        step = -1 if event.delta > 0 else 1
        canvas.yview_scroll(step, "units")
    return "break"


attach_scroll_tag(canvas)
attach_scroll_tag(rows_frame)
root.bind_class(SCROLL_BIND_TAG, "<MouseWheel>", _on_rules_mousewheel)
root.bind_class(SCROLL_BIND_TAG, "<Button-4>", _on_rules_mousewheel)
root.bind_class(SCROLL_BIND_TAG, "<Button-5>", _on_rules_mousewheel)

# Bottom Single Preview Pane (with Fast Canvas-Rendered Column Header Bar)
preview_frame = tk.LabelFrame(
    main_paned,
    text="Data Preview",
    font=("Segoe UI", 9, "bold"),
    padx=6,
    pady=4,
)
main_paned.add(preview_frame, weight=2)

preview_info_label = tk.Label(
    preview_frame,
    text=f"Showing first {PREVIEW_ROW_LIMIT} rows   |   Full Dataset — Before: 0 rows  |  After: 0 rows  |  NULL cells: 0",
    font=("Segoe UI", 8, "bold"),
    fg="#555555",
    anchor="w",
)
preview_info_label.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))

preview_header_canvas = tk.Canvas(preview_frame, height=26, highlightthickness=0, bd=0, bg="#e8e8e8")
preview_header_canvas.grid(row=1, column=0, sticky="ew")

preview_tree = ttk.Treeview(preview_frame, show="")
preview_y = ttk.Scrollbar(preview_frame, orient="vertical", command=preview_tree.yview)
preview_x = ttk.Scrollbar(preview_frame, orient="horizontal")


def _on_preview_xscroll(*args):
    if len(args) >= 3 and args[0] == "scroll" and args[2] == "units":
        step = int(args[1]) * HSCROLL_UNIT_MULTIPLIER
        preview_tree.xview("scroll", step, "units")
    else:
        preview_tree.xview(*args)
    first, last = preview_tree.xview()
    preview_x.set(first, last)
    preview_header_canvas.xview_moveto(first)


def _on_tree_xview_set(first, last):
    preview_x.set(first, last)
    preview_header_canvas.xview_moveto(first)


def _on_preview_shift_mousewheel(event):
    if event.num == 4:
        delta_units = -HSCROLL_UNIT_MULTIPLIER
    elif event.num == 5:
        delta_units = HSCROLL_UNIT_MULTIPLIER
    else:
        direction = -1 if event.delta > 0 else 1
        delta_units = direction * HSCROLL_UNIT_MULTIPLIER
    preview_tree.xview_scroll(delta_units, "units")
    first, last = preview_tree.xview()
    preview_x.set(first, last)
    preview_header_canvas.xview_moveto(first)
    return "break"


preview_x.config(command=_on_preview_xscroll)
preview_tree.configure(yscrollcommand=preview_y.set, xscrollcommand=_on_tree_xview_set)

for _preview_w in (preview_tree, preview_header_canvas):
    _preview_w.bind("<Shift-MouseWheel>", _on_preview_shift_mousewheel)
    _preview_w.bind("<Shift-Button-4>", _on_preview_shift_mousewheel)
    _preview_w.bind("<Shift-Button-5>", _on_preview_shift_mousewheel)

preview_tree.grid(row=2, column=0, sticky="nsew")
preview_y.grid(row=2, column=1, sticky="ns")
preview_x.grid(row=3, column=0, sticky="ew")
preview_frame.grid_rowconfigure(2, weight=1)
preview_frame.grid_columnconfigure(0, weight=1)

# Bottom Status Bar
status_bar = tk.Frame(root)
status_bar.pack(fill="x", padx=16, pady=(4, 10))

status_label = tk.Label(status_bar, text="Open a Parquet or CSV file to configure cleaning rules.", font=("Segoe UI", 9), fg="#555555")
status_label.pack(side="left")
