from functools import partial
import math
import os
import threading
from time import perf_counter
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import tkinter.font as tkfont

import customtkinter as ctk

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

# Dark Mode Palette
BG_WINDOW = "#242424"
BG_CARD = "#2b2b2b"
BG_SURFACE = "#1b1d1f"
BG_HEADER = "#232528"
BG_INPUT = "#343638"
BG_INPUT_HOVER = "#43464a"
BG_BUTTON = "#363a40"
BG_BUTTON_HOVER = "#454a52"
BG_DISABLED = "#26282a"
BORDER_SUBTLE = "#3e4247"
BORDER_INPUT = "#565b5e"
BORDER_DISABLED = "#35383d"

TEXT_PRIMARY = "#dce4ee"
TEXT_SECONDARY = "#9ca3af"
TEXT_NUMERIC = "#cbd5e1"
TEXT_SECTION = "#9db2ce"
TEXT_MUTED = "#6b7280"
TEXT_DISABLED_DIM = "#525866"

ACCENT_BLUE = "#1f6aa5"
ACCENT_BLUE_HOVER = "#144870"
ACCENT_BLUE_DISABLED = "#263849"
ACTIVE_RULE_BG = "#1f3a52"
ACTIVE_RULE_HOVER = "#284b6b"
ACTIVE_RULE_BORDER = "#3b8ed0"

CANCEL_ACTIVE_BG = "#991b1b"
CANCEL_ACTIVE_HOVER = "#b91c1c"

STATUS_INFO = "#60a5fa"
STATUS_OK = "#34d399"
STATUS_ERR = "#f87171"

MENU_BG = "#2b2d30"
MENU_FG = "#dce4ee"
MENU_ACTIVE_BG = "#1f6aa5"
MENU_SELECT = "#3b8ed0"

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
row_state_job = None
steps_job = None
displayed_steps = None


def run_ui_batches(work, is_current=lambda: True):
    """Yield to Tk between slices of widget work."""
    def advance():
        if not is_current():
            return
        deadline = perf_counter() + 0.012
        for _ in work:
            if perf_counter() >= deadline:
                root.after(1, advance)
                return

    root.after(1, advance)


def _display_worker_result(callback, *args):
    run_ui_batches(callback(*args))


def _set_entry_state(entry, state):
    if entry.cget("state") == state:
        return
    if state == "normal":
        entry.configure(
            state="normal",
            fg_color=BG_INPUT,
            border_color=BORDER_INPUT,
            text_color=TEXT_PRIMARY,
        )
    else:
        entry.configure(
            state="disabled",
            fg_color=BG_DISABLED,
            border_color=BORDER_DISABLED,
            text_color=TEXT_MUTED,
        )


def _set_upload_and_cancel_busy(busy):
    if busy:
        upload_btn.configure(
            state="disabled",
            fg_color=BG_DISABLED,
            border_color=BORDER_DISABLED,
        )
        cancel_btn.configure(
            state="normal",
            fg_color=CANCEL_ACTIVE_BG,
            hover_color=CANCEL_ACTIVE_HOVER,
            border_color="#dc2626",
            text_color="#ffffff",
        )
    else:
        upload_btn.configure(
            state="normal",
            fg_color=BG_BUTTON,
            border_color=BORDER_INPUT,
        )
        cancel_btn.configure(
            state="disabled",
            fg_color=BG_DISABLED,
            hover_color=BG_DISABLED,
            border_color=BORDER_DISABLED,
            text_color=TEXT_MUTED,
        )


def _create_dark_menu(master):
    return tk.Menu(
        master,
        tearoff=0,
        bg=MENU_BG,
        fg=MENU_FG,
        activebackground=MENU_ACTIVE_BG,
        activeforeground="#ffffff",
        selectcolor=MENU_SELECT,
        borderwidth=1,
        relief="flat",
        font=("Segoe UI", 9),
    )


def _open_button_menu(button, menu):
    if button.cget("state") == "disabled":
        return
    try:
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
    finally:
        menu.grab_release()


def _create_option_menu(master, variable, values, width, command=None):
    return ctk.CTkOptionMenu(
        master,
        variable=variable,
        values=values,
        width=width,
        height=26,
        corner_radius=6,
        fg_color=BG_INPUT,
        button_color=BG_BUTTON,
        button_hover_color=BG_BUTTON_HOVER,
        dropdown_fg_color=MENU_BG,
        dropdown_hover_color=ACCENT_BLUE,
        dropdown_text_color=TEXT_PRIMARY,
        text_color=TEXT_PRIMARY,
        text_color_disabled=TEXT_MUTED,
        font=("Segoe UI", 11),
        dropdown_font=("Segoe UI", 11),
        dynamic_resizing=False,
        state="disabled",
        command=command,
    )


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
    _set_upload_and_cancel_busy(True)
    status_label.configure(text="Inspecting source schema, stats, and row count...", text_color=STATUS_INFO)

    threading.Thread(
        target=cleaning_workers.load_source_worker,
        args=(
            source_path,
            rel_sql,
            partial(root.after, 0, _display_worker_result, _on_load_done),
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
    global selected_source, source_relation_sql, total_source_rows, raw_total_nulls, is_busy, row_state_job

    row_state_job = None
    selected_source = source_path
    source_relation_sql = rel_sql
    total_source_rows = total_rows
    raw_total_nulls = total_nulls

    display_name = os.path.basename(os.path.normpath(source_path))
    file_label.configure(
        text=f"{display_name}  ({total_source_rows:,} total rows, {len(col_specs)} cols)",
        text_color=TEXT_PRIMARY,
    )

    display_info_map = {}
    for col_name in sample_table.column_names:
        if col_name in numeric_stats_map:
            display_info_map[col_name] = numeric_stats_map[col_name]
        else:
            first_value = next((v for v in sample_table[col_name].to_pylist() if v is not None), None)
            display_info_map[col_name] = format_preview_cell(first_value)
            yield

    dedup_mode_var.set("Composite Key")
    row_dedup_var.set(False)
    case_insensitive_var.set(False)
    show_unique_var.set(False)
    export_limit_mode_var.set("All Rows")
    export_limit_val_var.set("")

    yield from build_column_rows(col_specs, display_info_map)
    sync_date_dedup_options(reset_to_default=True)
    yield from render_preview(sample_table, col_preview_stats)
    refresh_steps_window()

    preview_info_label.configure(
        text=(
            f"Showing first {PREVIEW_ROW_LIMIT} rows   |   "
            f"Full Dataset — Before: {total_source_rows:,} rows  |  "
            f"After: — (click 'Preview Changes')  |  "
            f"NULL cells: {raw_total_nulls:,}"
        ),
        text_color=TEXT_PRIMARY,
    )

    is_busy = False
    set_controls_state("normal", update_rows=False)
    _set_upload_and_cancel_busy(False)
    status_label.configure(
        text=f"Loaded in {format_duration(elapsed)}.",
        text_color=TEXT_SECONDARY,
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
        _set_entry_state(export_limit_val_entry, "disabled")
        refresh_steps_window()
        return
    mode = export_limit_mode_var.get()
    if mode == "All Rows":
        _set_entry_state(export_limit_val_entry, "disabled")
    elif mode == "First X Rows":
        _set_entry_state(export_limit_val_entry, "normal")
        if not export_limit_val_var.get().strip():
            export_limit_val_var.set("1000")
    else:
        _set_entry_state(export_limit_val_entry, "normal")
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


def set_controls_state(state, *, update_rows=True):
    global row_state_job
    has_source = bool(selected_source)
    effective = state if has_source else "disabled"

    if effective == "normal":
        preview_btn.configure(state="normal", fg_color=BG_BUTTON, border_color=BORDER_INPUT)
        export_btn.configure(state="normal", fg_color=ACCENT_BLUE)
    else:
        preview_btn.configure(state="disabled", fg_color=BG_DISABLED, border_color=BORDER_DISABLED)
        export_btn.configure(state="disabled", fg_color=ACCENT_BLUE_DISABLED)

    _set_entry_state(null_values_entry, effective)
    case_insensitive_chk.configure(state=effective)
    show_unique_chk.configure(state=effective)
    row_dedup_chk.configure(state=effective)
    first_by_cb.configure(state=effective)
    dedup_mode_cb.configure(state=effective)
    out_format_cb.configure(state=effective)
    export_limit_mode_cb.configure(state=effective)

    if effective == "normal" and export_limit_mode_var.get() != "All Rows":
        _set_entry_state(export_limit_val_entry, "normal")
    else:
        _set_entry_state(export_limit_val_entry, "disabled")

    if header_keep_chk is not None:
        header_keep_chk.configure(state=effective)
    if header_rules_mb is not None:
        header_rules_mb.configure(
            state=effective,
            fg_color=BG_BUTTON if effective == "normal" else BG_DISABLED,
            border_color=BORDER_INPUT if effective == "normal" else BORDER_DISABLED,
        )

    row_state_job = job = object()
    if not update_rows:
        return

    def update_row_controls():
        for row in row_widget_refs:
            row_effective = effective if row["keep_var"].get() else "disabled"
            if row["keep_chk"].cget("state") == effective and row["rules_mb"].cget("state") == row_effective:
                continue
            row["keep_chk"].configure(state=effective)
            _set_entry_state(row["find_entry"], row_effective)
            _set_entry_state(row["replace_entry"], row_effective)
            if row_effective == "normal":
                row["rules_mb"].configure(state="normal")
                _update_row_rules_button(row)
            else:
                row["rules_mb"].configure(
                    state="disabled",
                    fg_color=BG_DISABLED,
                    border_color=BORDER_DISABLED,
                    text_color=TEXT_DISABLED_DIM,
                )
            yield

    run_ui_batches(update_row_controls(), lambda: row_state_job is job)


def _update_row_rules_button(row):
    active_rules = [(label, short) for var_key, label, short in RULE_OPTIONS if row[var_key].get()]

    count = len(active_rules)
    if count == 0:
        label_text = "None ▾"
    elif count == 1:
        label_text = f"{active_rules[0][0]} ▾"
    elif count <= 4:
        label_text = f"{', '.join(short for _, short in active_rules)} ▾"
    else:
        label_text = f"{count} Rules ▾"

    if not row["keep_var"].get():
        row["rules_mb"].configure(
            text=label_text,
            fg_color=BG_DISABLED,
            border_color=BORDER_DISABLED,
            text_color=TEXT_DISABLED_DIM,
        )
    elif count == 0:
        row["rules_mb"].configure(
            text=label_text,
            fg_color=BG_INPUT,
            hover_color=BG_INPUT_HOVER,
            border_color=BORDER_INPUT,
            text_color=TEXT_SECONDARY,
        )
    else:
        row["rules_mb"].configure(
            text=label_text,
            fg_color=ACTIVE_RULE_BG,
            hover_color=ACTIVE_RULE_HOVER,
            border_color=ACTIVE_RULE_BORDER,
            text_color=TEXT_PRIMARY,
        )


def _apply_row_keep_visual_state(row):
    is_kept = row["keep_var"].get()
    if is_kept:
        row["col_label"].configure(text_color=TEXT_PRIMARY)
        row["type_label"].configure(text_color=TEXT_SECONDARY)
        row["info_label"].configure(
            text_color=TEXT_NUMERIC if is_numeric_category(row["category"]) else TEXT_SECONDARY
        )
        if not is_busy and selected_source:
            row["rules_mb"].configure(state="normal")
            _set_entry_state(row["find_entry"], "normal")
            _set_entry_state(row["replace_entry"], "normal")
        _update_row_rules_button(row)
    else:
        row["col_label"].configure(text_color=TEXT_MUTED)
        row["type_label"].configure(text_color=TEXT_DISABLED_DIM)
        row["info_label"].configure(text_color=TEXT_DISABLED_DIM)
        row["rules_mb"].configure(
            state="disabled",
            fg_color=BG_DISABLED,
            border_color=BORDER_DISABLED,
            text_color=TEXT_DISABLED_DIM,
        )
        _set_entry_state(row["find_entry"], "disabled")
        _set_entry_state(row["replace_entry"], "disabled")


def sync_date_dedup_options(reset_to_default=False):
    kept_date_cols = [
        r["col"] for r in row_widget_refs if r["keep_var"].get() and r["category"] == "temporal"
    ]
    options = ["By Order"] + kept_date_cols
    if first_by_cb.cget("values") != options:
        first_by_cb.configure(values=options)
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
        if row["keep_var"].get() != new_val:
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
        if not row["keep_var"].get() or row[var_key].get() == new_val:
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
        active_keys = [var_key for var_key, _, _ in RULE_OPTIONS if row[var_key].get()]
        if not active_keys:
            continue
        for var_key in active_keys:
            row[var_key].set(False)
        _update_row_rules_button(row)
    refresh_steps_window()


def build_column_rows(col_specs, display_info_map):
    global header_rules_mb, header_keep_var, header_keep_chk

    row_widget_refs.clear()
    for widget in rows_frame.winfo_children():
        widget.destroy()
        yield
    header_rule_vars.clear()

    rows_frame.grid_columnconfigure(3, weight=1)

    # Row 0: Table Headers
    header_keep_var = ctk.BooleanVar(value=True)
    header_keep_chk = ctk.CTkCheckBox(
        rows_frame,
        text="Keep",
        variable=header_keep_var,
        width=58,
        height=24,
        checkbox_width=18,
        checkbox_height=18,
        corner_radius=4,
        border_width=2,
        font=("Segoe UI", 11, "bold"),
        text_color=TEXT_PRIMARY,
        command=on_header_keep_toggle,
    )
    header_keep_chk.grid(row=0, column=0, padx=(6, 4), pady=(2, 6), sticky="w")

    text_headers = [
        (1, "Column", 145),
        (2, "Type", 130),
        (3, "Sample Value / Numeric Stats", 260),
        (5, "Find (comma-sep)", 150),
        (6, "Replace With (comma-sep)", 150),
    ]
    for col_idx, label_text, width in text_headers:
        lbl = ctk.CTkLabel(
            rows_frame,
            text=label_text,
            font=("Segoe UI", 11, "bold"),
            text_color=TEXT_PRIMARY,
            width=width,
            height=24,
            anchor="w",
        )
        sticky = "ew" if col_idx == 3 else "w"
        lbl.grid(row=0, column=col_idx, padx=4, pady=(2, 6), sticky=sticky)

    # Header-level multi-select dropdown to bulk-toggle cleaning rules across all selected columns
    header_rules_mb = ctk.CTkButton(
        rows_frame,
        text="Cleaning Rules (All) ▾",
        width=185,
        height=26,
        corner_radius=6,
        border_width=1,
        fg_color=BG_BUTTON,
        hover_color=BG_BUTTON_HOVER,
        border_color=BORDER_INPUT,
        text_color=TEXT_PRIMARY,
        text_color_disabled=TEXT_MUTED,
        anchor="w",
        font=("Segoe UI", 11, "bold"),
    )
    header_rules_menu = _create_dark_menu(header_rules_mb)
    for var_key, label_text, _ in RULE_OPTIONS:
        h_var = ctk.BooleanVar(value=False)
        header_rule_vars[var_key] = h_var
        header_rules_menu.add_checkbutton(
            label=label_text,
            variable=h_var,
            command=lambda vk=var_key: on_header_rule_toggle(vk),
        )
    header_rules_menu.add_separator()
    header_rules_menu.add_command(label="Clear all rules", command=clear_all_column_rules)
    header_rules_mb.configure(command=lambda b=header_rules_mb, m=header_rules_menu: _open_button_menu(b, m))
    header_rules_mb.grid(row=0, column=4, padx=4, pady=(2, 6), sticky="w")

    for idx, spec in enumerate(col_specs, start=1):
        col_name = spec["col"]
        duck_type = spec["duck_type"]
        display_type = spec["display_type"]
        category = spec["category"]
        info_val = display_info_map.get(col_name, "")

        keep_var = ctk.BooleanVar(value=True)
        ws_var = ctk.BooleanVar(value=False)
        lower_var = ctk.BooleanVar(value=False)
        upper_var = ctk.BooleanVar(value=False)
        null_var = ctk.BooleanVar(value=False)
        empty_var = ctk.BooleanVar(value=False)
        drop_null_var = ctk.BooleanVar(value=False)
        dedup_var = ctk.BooleanVar(value=False)
        find_var = ctk.StringVar(value="")
        replace_var = ctk.StringVar(value="")

        find_var.trace_add("write", lambda *_args: refresh_steps_window())
        replace_var.trace_add("write", lambda *_args: refresh_steps_window())

        keep_chk = ctk.CTkCheckBox(
            rows_frame,
            text="",
            variable=keep_var,
            width=24,
            height=24,
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=4,
            border_width=2,
        )
        short_col = (col_name[:19] + "…") if len(col_name) > 20 else col_name
        col_label = ctk.CTkLabel(
            rows_frame,
            text=short_col,
            font=("Segoe UI", 12),
            width=145,
            height=24,
            anchor="w",
            text_color=TEXT_PRIMARY,
        )
        short_dtype = (display_type[:18] + "…") if len(display_type) > 19 else display_type
        type_label = ctk.CTkLabel(
            rows_frame,
            text=short_dtype,
            font=("Consolas", 11),
            width=130,
            height=24,
            anchor="w",
            text_color=TEXT_SECONDARY,
        )

        if is_numeric_category(category):
            display_text = info_val
        else:
            display_text = (info_val[:38] + "…") if len(info_val) > 39 else info_val

        info_label = ctk.CTkLabel(
            rows_frame,
            text=display_text,
            font=("Consolas", 11),
            width=260,
            height=24,
            anchor="w",
            text_color=TEXT_NUMERIC if is_numeric_category(category) else TEXT_SECONDARY,
        )

        rules_mb = ctk.CTkButton(
            rows_frame,
            text="None ▾",
            width=185,
            height=24,
            corner_radius=6,
            border_width=1,
            fg_color=BG_INPUT,
            hover_color=BG_INPUT_HOVER,
            border_color=BORDER_INPUT,
            text_color=TEXT_SECONDARY,
            text_color_disabled=TEXT_DISABLED_DIM,
            anchor="w",
            font=("Segoe UI", 11),
        )
        find_entry = ctk.CTkEntry(
            rows_frame,
            textvariable=find_var,
            font=("Consolas", 11),
            width=150,
            height=24,
            corner_radius=5,
            border_width=1,
            fg_color=BG_INPUT,
            border_color=BORDER_INPUT,
            text_color=TEXT_PRIMARY,
        )
        replace_entry = ctk.CTkEntry(
            rows_frame,
            textvariable=replace_var,
            font=("Consolas", 11),
            width=150,
            height=24,
            corner_radius=5,
            border_width=1,
            fg_color=BG_INPUT,
            border_color=BORDER_INPUT,
            text_color=TEXT_PRIMARY,
        )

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

        keep_chk.configure(command=lambda r=row_item: on_row_keep_changed(r))

        rules_mb.configure(command=lambda r=row_item: _open_row_rules_menu(r))

        keep_chk.grid(row=idx, column=0, padx=(6, 4), pady=2, sticky="w")
        col_label.grid(row=idx, column=1, padx=4, pady=2, sticky="w")
        type_label.grid(row=idx, column=2, padx=4, pady=2, sticky="w")
        info_label.grid(row=idx, column=3, padx=4, pady=2, sticky="ew")
        rules_mb.grid(row=idx, column=4, padx=4, pady=2, sticky="w")
        find_entry.grid(row=idx, column=5, padx=4, pady=2, sticky="w")
        replace_entry.grid(row=idx, column=6, padx=4, pady=2, sticky="w")

        row_widget_refs.append(row_item)
        yield

    rows_frame._parent_canvas.yview_moveto(0)


def _open_row_rules_menu(row):
    if is_busy:
        return
    button = row["rules_mb"]
    menu = row.get("rules_menu")
    if menu is None:
        menu = _create_dark_menu(button)
        for var_key, label_text, _ in RULE_OPTIONS:
            menu.add_checkbutton(
                label=label_text, variable=row[var_key],
                command=lambda key=var_key: on_row_rule_changed(row, key),
            )
        menu.add_separator()
        menu.add_command(label="Clear all", command=lambda: clear_row_rules(row))
        row["rules_menu"] = menu
    _open_button_menu(button, menu)


def refresh_steps_window():
    global steps_job
    if steps_job is None:
        steps_job = root.after_idle(_update_steps_window)


def _update_steps_window(*, show_text=False):
    global steps_job, displayed_steps
    if steps_job is not None:
        root.after_cancel(steps_job)
        steps_job = None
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
    label = f"Cleaning Steps ({count})" if count else "Cleaning Steps"
    if label != steps_toggle_btn.cget("text"):
        steps_toggle_btn.configure(text=label)

    if not (show_text or steps_window_visible) or not steps_window.winfo_exists():
        return

    text = (
        "".join(f"{idx}. {desc}\n" for idx, desc in enumerate(steps, start=1))
        if steps else "Open a Parquet or CSV file to view the ordered cleaning steps."
    )
    if text != displayed_steps:
        steps_text.configure(state="normal")
        steps_text.delete("1.0", "end")
        steps_text.insert("end", text)
        steps_text.configure(state="disabled")
        displayed_steps = text


def toggle_steps_window():
    global steps_window_visible
    if steps_window_visible and steps_window.winfo_exists():
        hide_steps_window()
    else:
        _update_steps_window(show_text=True)
        steps_window.deiconify()
        steps_window.lift()
        steps_window.focus()
        steps_window_visible = True
        steps_toggle_btn.configure(
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            border_color=ACTIVE_RULE_BORDER,
            text_color="#ffffff",
        )


def hide_steps_window():
    global steps_window_visible
    if steps_window.winfo_exists():
        steps_window.withdraw()
    steps_window_visible = False
    steps_toggle_btn.configure(
        fg_color=BG_BUTTON,
        hover_color=BG_BUTTON_HOVER,
        border_color=BORDER_INPUT,
        text_color=TEXT_PRIMARY,
    )


def run_preview():
    global is_busy
    if is_busy:
        return

    try:
        full_sql = build_cleaning_sql()
    except Exception as e:
        messagebox.showwarning("Invalid Cleaning Configuration", str(e))
        return

    refresh_steps_window()
    include_unique = show_unique_var.get()

    is_busy = True
    set_controls_state("disabled")
    _set_upload_and_cancel_busy(True)
    status_label.configure(text="Calculating full dataset stats and generating 500-row preview...", text_color=STATUS_INFO)

    threading.Thread(
        target=cleaning_workers.preview_worker,
        args=(
            full_sql,
            include_unique,
            partial(root.after, 0, _display_worker_result, _on_preview_done),
            partial(root.after, 0, _on_worker_error),
        ),
        daemon=True,
    ).start()


def _on_preview_done(clean_table, col_preview_stats, after_rows, null_total, elapsed):
    global is_busy
    yield from render_preview(clean_table, col_preview_stats)
    is_busy = False
    set_controls_state("normal")
    _set_upload_and_cancel_busy(False)

    removed_total = max(0, total_source_rows - after_rows)
    preview_info_label.configure(
        text=(
            f"Showing first {PREVIEW_ROW_LIMIT} rows   |   "
            f"Full Dataset — Before: {total_source_rows:,} rows  |  "
            f"After: {after_rows:,} rows ({removed_total:,} removed)  |  "
            f"NULL cells: {null_total:,}"
        ),
        text_color=TEXT_PRIMARY,
    )

    status_label.configure(
        text=f"Completed in {format_duration(elapsed)}.",
        text_color=STATUS_OK,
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
    _set_upload_and_cancel_busy(True)
    status_label.configure(text=f"Streaming cleaned data to {os.path.basename(out_path)}...", text_color=STATUS_INFO)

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
    _set_upload_and_cancel_busy(False)

    removed_rows = max(0, total_source_rows - written_rows)
    size_mb = os.path.getsize(out_path) / (1024 * 1024)

    preview_info_label.configure(
        text=(
            f"Showing first {PREVIEW_ROW_LIMIT} rows   |   "
            f"Full Dataset — Before: {total_source_rows:,} rows  |  "
            f"After: {written_rows:,} rows ({removed_rows:,} removed)  |  "
            f"NULL cells: {written_nulls:,}"
        ),
        text_color=TEXT_PRIMARY,
    )

    status_label.configure(
        text=f"Saved {os.path.basename(out_path)} ({size_mb:.2f} MB) in {format_duration(elapsed)}.",
        text_color=STATUS_OK,
    )


def _on_worker_error(err_msg):
    global is_busy
    is_busy = False
    set_controls_state("normal")
    _set_upload_and_cancel_busy(False)
    if "interrupt" in err_msg.lower():
        status_label.configure(text="Operation cancelled.", text_color=STATUS_ERR)
    else:
        status_label.configure(text=f"Error: {err_msg}", text_color=STATUS_ERR)
        messagebox.showerror("Cleaning Error", err_msg)


def request_cancel():
    cleaning_workers.interrupt_active_operation()
    cancel_btn.configure(
        state="disabled",
        fg_color=BG_DISABLED,
        hover_color=BG_DISABLED,
        border_color=BORDER_DISABLED,
        text_color=TEXT_MUTED,
    )
    status_label.configure(text="Cancelling DuckDB operation...", text_color=STATUS_ERR)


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
    return preview_table.render_treeview(
        preview_tree,
        arrow_table,
        col_preview_stats,
        header_canvas=preview_header_canvas,
        header_bold_font=preview_header_bold_font,
        stat_font=preview_stat_font,
        stat_bold_font=preview_stat_bold_font,
    )


# --- CustomTkinter Dark Mode Setup & Desktop Window ---
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

if HAS_DND:
    class _CTkDnD(ctk.CTk, TkinterDnD.DnDWrapper):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.TkdndVersion = TkinterDnD.require(self)

    root = _CTkDnD()
else:
    root = ctk.CTk()

root.title("Data Cleaning Tool")
root.geometry("1460x780")
root.minsize(1240, 600)
root.configure(fg_color=BG_WINDOW)
root.protocol("WM_DELETE_WINDOW", on_window_close)

# Dark TTK Styling for Treeview and PanedWindow
ttk_style = ttk.Style(root)
ttk_style.theme_use("clam")

tree_font = tkfont.Font(family="Segoe UI", size=9)
tree_row_height = max(24, tree_font.metrics("linespace") + 8)
ttk_style.configure(
    "Dark.Treeview",
    background=BG_SURFACE,
    fieldbackground=BG_SURFACE,
    foreground=TEXT_PRIMARY,
    bordercolor=BG_SURFACE,
    lightcolor=BG_SURFACE,
    darkcolor=BG_SURFACE,
    borderwidth=0,
    relief="flat",
    rowheight=tree_row_height,
    font=tree_font,
)
ttk_style.map(
    "Dark.Treeview",
    background=[("selected", ACCENT_BLUE)],
    foreground=[("selected", "#ffffff")],
)
ttk_style.configure("Dark.TPanedwindow", background=BG_WINDOW)
ttk_style.configure(
    "Sash",
    background=BORDER_SUBTLE,
    bordercolor=BG_WINDOW,
    lightcolor=BORDER_SUBTLE,
    darkcolor=BORDER_SUBTLE,
    sashthickness=6,
    sashpad=1,
    sashrelief="flat",
    gripcount=0,
)

preview_header_bold_font = tkfont.Font(family="Segoe UI", size=8, weight="bold")
preview_stat_font = tkfont.Font(family="Segoe UI", size=8, weight="normal")
preview_stat_bold_font = tkfont.Font(family="Segoe UI", size=8, weight="bold")

if HAS_DND:
    root.drop_target_register(DND_FILES)
    root.dnd_bind("<<Drop>>", on_drop)

# Hidden Toggleable Window for Step-by-Step Cleaning Order
steps_window = ctk.CTkToplevel(root)
steps_window.title("Cleaning Steps (Execution Order)")
steps_window.geometry("560x380")
steps_window.minsize(420, 260)
steps_window.configure(fg_color=BG_WINDOW)
steps_window.protocol("WM_DELETE_WINDOW", hide_steps_window)
steps_window.withdraw()

ctk.CTkLabel(
    steps_window,
    text="Active Cleaning Pipeline (Exact Execution Order):",
    font=("Segoe UI", 12, "bold"),
    text_color=TEXT_PRIMARY,
    anchor="w",
).pack(fill="x", padx=12, pady=(10, 6))

steps_text = ctk.CTkTextbox(
    steps_window,
    font=("Consolas", 12),
    wrap="word",
    fg_color=BG_SURFACE,
    border_width=1,
    border_color=BORDER_SUBTLE,
    text_color=TEXT_PRIMARY,
    corner_radius=6,
    state="disabled",
)
steps_text.pack(fill="both", expand=True, padx=12, pady=(0, 12))

# Top Bar: File Loader + Export Controls
top_frame = ctk.CTkFrame(root, fg_color="transparent")
top_frame.pack(fill="x", padx=16, pady=(12, 8))

upload_btn = ctk.CTkButton(
    top_frame,
    text="Open File",
    font=("Segoe UI", 12, "bold"),
    width=92,
    height=30,
    corner_radius=6,
    border_width=1,
    fg_color=BG_BUTTON,
    hover_color=BG_BUTTON_HOVER,
    border_color=BORDER_INPUT,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    command=upload_file,
)
upload_btn.pack(side="left")

export_btn = ctk.CTkButton(
    top_frame,
    text="Clean & Export...",
    font=("Segoe UI", 12, "bold"),
    fg_color=ACCENT_BLUE_DISABLED,
    hover_color=ACCENT_BLUE_HOVER,
    text_color="#ffffff",
    text_color_disabled="#8a96a3",
    width=130,
    height=30,
    corner_radius=6,
    state="disabled",
    command=start_clean_and_export,
)
export_btn.pack(side="right")

out_format_var = ctk.StringVar(value="Parquet")
out_format_cb = _create_option_menu(
    top_frame,
    variable=out_format_var,
    values=OUTPUT_FORMATS,
    width=84,
)
out_format_cb.pack(side="right", padx=(4, 8))
ctk.CTkLabel(
    top_frame, text="Output:", font=("Segoe UI", 12, "bold"), text_color=TEXT_PRIMARY
).pack(side="right")

export_limit_val_var = ctk.StringVar(value="")
export_limit_val_entry = ctk.CTkEntry(
    top_frame,
    textvariable=export_limit_val_var,
    font=("Consolas", 12),
    width=64,
    height=26,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    border_color=BORDER_DISABLED,
    text_color=TEXT_MUTED,
    state="disabled",
)
export_limit_val_entry.pack(side="right", padx=(4, 8))

export_limit_mode_var = ctk.StringVar(value="All Rows")
export_limit_mode_cb = _create_option_menu(
    top_frame,
    variable=export_limit_mode_var,
    values=EXPORT_LIMIT_MODES,
    width=142,
    command=on_export_limit_mode_changed,
)
export_limit_mode_cb.pack(side="right", padx=(4, 0))
ctk.CTkLabel(
    top_frame, text="Export:", font=("Segoe UI", 12, "bold"), text_color=TEXT_PRIMARY
).pack(side="right")

preview_btn = ctk.CTkButton(
    top_frame,
    text="Preview Changes",
    font=("Segoe UI", 12, "bold"),
    width=124,
    height=30,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    hover_color=BG_BUTTON_HOVER,
    border_color=BORDER_DISABLED,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    state="disabled",
    command=run_preview,
)
preview_btn.pack(side="right", padx=(0, 8))

steps_toggle_btn = ctk.CTkButton(
    top_frame,
    text="Cleaning Steps",
    font=("Segoe UI", 12),
    width=130,
    height=30,
    corner_radius=6,
    border_width=1,
    fg_color=BG_BUTTON,
    hover_color=BG_BUTTON_HOVER,
    border_color=BORDER_INPUT,
    text_color=TEXT_PRIMARY,
    command=toggle_steps_window,
)
steps_toggle_btn.pack(side="right", padx=(0, 6))

cancel_btn = ctk.CTkButton(
    top_frame,
    text="Cancel",
    font=("Segoe UI", 12),
    width=66,
    height=30,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    hover_color=BG_DISABLED,
    border_color=BORDER_DISABLED,
    text_color=TEXT_MUTED,
    text_color_disabled=TEXT_MUTED,
    state="disabled",
    command=request_cancel,
)
cancel_btn.pack(side="right", padx=(0, 6))

hint_text = (
    "Drag & drop or open a .parquet or .csv file"
    if HAS_DND
    else "Open a .parquet or .csv file"
)
file_label = ctk.CTkLabel(
    top_frame,
    text=hint_text,
    font=("Segoe UI", 12),
    text_color=TEXT_SECONDARY,
    anchor="w",
)
file_label.pack(side="left", padx=10, fill="x", expand=True)

# Global Rules Bar (Null tokens + Preview Stats + Deduplication)
rules_bar = ctk.CTkFrame(
    root,
    fg_color=BG_CARD,
    border_width=1,
    border_color=BORDER_SUBTLE,
    corner_radius=8,
)
rules_bar.pack(fill="x", padx=16, pady=(0, 6))

ctk.CTkLabel(
    rules_bar,
    text="Global Rules",
    font=("Segoe UI", 12, "bold"),
    text_color=TEXT_SECTION,
    height=18,
    anchor="w",
).pack(fill="x", padx=12, pady=(6, 4))

row1 = ctk.CTkFrame(rules_bar, fg_color="transparent")
row1.pack(fill="x", padx=12, pady=(0, 5))

ctk.CTkLabel(
    row1, text="Null Values -> NULL:", font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY
).pack(side="left", padx=(0, 6))
null_values_var = ctk.StringVar(value=DEFAULT_NULL_VALUES_TEXT)
null_values_entry = ctk.CTkEntry(
    row1,
    textvariable=null_values_var,
    font=("Consolas", 12),
    width=300,
    height=26,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    border_color=BORDER_DISABLED,
    text_color=TEXT_MUTED,
    state="disabled",
)
null_values_entry.pack(side="left", padx=(0, 10))

case_insensitive_var = ctk.BooleanVar(value=False)
case_insensitive_chk = ctk.CTkCheckBox(
    row1,
    text="Case-insensitive",
    variable=case_insensitive_var,
    font=("Segoe UI", 11),
    height=24,
    checkbox_width=18,
    checkbox_height=18,
    corner_radius=4,
    border_width=2,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    state="disabled",
)
case_insensitive_chk.pack(side="left", padx=(0, 18))

show_unique_var = ctk.BooleanVar(value=False)
show_unique_chk = ctk.CTkCheckBox(
    row1,
    text="Show unique values per column in preview",
    variable=show_unique_var,
    font=("Segoe UI", 11, "bold"),
    height=24,
    checkbox_width=18,
    checkbox_height=18,
    corner_radius=4,
    border_width=2,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    state="disabled",
)
show_unique_chk.pack(side="left")

row2 = ctk.CTkFrame(rules_bar, fg_color="transparent")
row2.pack(fill="x", padx=12, pady=(0, 8))

row_dedup_var = ctk.BooleanVar(value=False)
row_dedup_chk = ctk.CTkCheckBox(
    row2,
    text="Remove duplicate rows",
    variable=row_dedup_var,
    font=("Segoe UI", 11, "bold"),
    height=24,
    checkbox_width=18,
    checkbox_height=18,
    corner_radius=4,
    border_width=2,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    state="disabled",
)
row_dedup_chk.pack(side="left", padx=(0, 16))

ctk.CTkLabel(
    row2, text="Deduplicate keeping first by:", font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY
).pack(side="left", padx=(0, 6))
first_by_var = ctk.StringVar(value="By Order")
first_by_cb = _create_option_menu(
    row2,
    variable=first_by_var,
    values=["By Order"],
    width=185,
)
first_by_cb.pack(side="left", padx=(0, 16))

ctk.CTkLabel(
    row2, text="Column dedup mode:", font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY
).pack(side="left", padx=(0, 6))
dedup_mode_var = ctk.StringVar(value="Composite Key")
dedup_mode_cb = _create_option_menu(
    row2,
    variable=dedup_mode_var,
    values=DEDUP_MODES,
    width=190,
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
main_paned = ttk.PanedWindow(root, orient="vertical", style="Dark.TPanedwindow")
main_paned.pack(fill="both", expand=True, padx=16, pady=4)

table_container = ctk.CTkFrame(
    main_paned,
    fg_color=BG_CARD,
    border_width=1,
    border_color=BORDER_SUBTLE,
    corner_radius=8,
)
main_paned.add(table_container, weight=3)

rows_frame = ctk.CTkScrollableFrame(
    table_container,
    fg_color=BG_CARD,
    corner_radius=6,
    scrollbar_fg_color=BG_CARD,
    scrollbar_button_color="#4a4e54",
    scrollbar_button_hover_color="#5e646c",
)
rows_frame.pack(fill="both", expand=True, padx=4, pady=4)


def _on_rules_linux_wheel(event):
    if rows_frame.check_if_master_is_canvas(event.widget):
        if rows_frame._parent_canvas.yview() != (0.0, 1.0):
            step = -20 if event.num == 4 else 20
            rows_frame._parent_canvas.yview("scroll", step, "units")
        return "break"


root.bind_all("<Button-4>", _on_rules_linux_wheel, add="+")
root.bind_all("<Button-5>", _on_rules_linux_wheel, add="+")

# Bottom Single Preview Pane (with Fast Canvas-Rendered Column Header Bar)
preview_frame = ctk.CTkFrame(
    main_paned,
    fg_color=BG_CARD,
    border_width=1,
    border_color=BORDER_SUBTLE,
    corner_radius=8,
)
main_paned.add(preview_frame, weight=2)

preview_header_row = ctk.CTkFrame(preview_frame, fg_color="transparent")
preview_header_row.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(6, 4))

ctk.CTkLabel(
    preview_header_row,
    text="Data Preview",
    font=("Segoe UI", 12, "bold"),
    text_color=TEXT_SECTION,
    height=18,
    anchor="w",
).pack(side="left", padx=(0, 14))

preview_info_label = ctk.CTkLabel(
    preview_header_row,
    text=f"Showing first {PREVIEW_ROW_LIMIT} rows   |   Full Dataset — Before: 0 rows  |  After: 0 rows  |  NULL cells: 0",
    font=("Segoe UI", 11, "bold"),
    text_color=TEXT_SECONDARY,
    height=18,
    anchor="w",
)
preview_info_label.pack(side="left", fill="x", expand=True)

preview_header_canvas = tk.Canvas(
    preview_frame, height=26, highlightthickness=0, bd=0, bg=BG_HEADER
)
preview_header_canvas.grid(row=1, column=0, sticky="ew", padx=(8, 0))

preview_tree = ttk.Treeview(preview_frame, show="", style="Dark.Treeview")
preview_y = ctk.CTkScrollbar(
    preview_frame,
    orientation="vertical",
    command=preview_tree.yview,
    fg_color=BG_CARD,
    button_color="#4a4e54",
    button_hover_color="#5e646c",
)
preview_x = ctk.CTkScrollbar(
    preview_frame,
    orientation="horizontal",
    fg_color=BG_CARD,
    button_color="#4a4e54",
    button_hover_color="#5e646c",
)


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


preview_x.configure(command=_on_preview_xscroll)
preview_tree.configure(yscrollcommand=preview_y.set, xscrollcommand=_on_tree_xview_set)

for _preview_w in (preview_tree, preview_header_canvas):
    _preview_w.bind("<Shift-MouseWheel>", _on_preview_shift_mousewheel)
    _preview_w.bind("<Shift-Button-4>", _on_preview_shift_mousewheel)
    _preview_w.bind("<Shift-Button-5>", _on_preview_shift_mousewheel)

preview_tree.grid(row=2, column=0, sticky="nsew", padx=(8, 0))
preview_y.grid(row=2, column=1, sticky="ns", padx=(2, 6))
preview_x.grid(row=3, column=0, sticky="ew", padx=(8, 0), pady=(2, 6))
preview_frame.grid_rowconfigure(2, weight=1)
preview_frame.grid_columnconfigure(0, weight=1)

# Bottom Status Bar
status_bar = ctk.CTkFrame(root, fg_color="transparent")
status_bar.pack(fill="x", padx=16, pady=(4, 10))

status_label = ctk.CTkLabel(
    status_bar,
    text="Open a Parquet or CSV file to configure cleaning rules.",
    font=("Segoe UI", 12),
    text_color=TEXT_SECONDARY,
    anchor="w",
)
status_label.pack(side="left")
