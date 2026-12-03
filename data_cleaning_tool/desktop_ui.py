from bisect import bisect_left, bisect_right
from dataclasses import dataclass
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
    from .duckdb_queries import build_source_relation_sql, classify_data_type, is_numeric_category
else:
    import cleaning_rules
    import cleaning_workers
    import preview_table
    from cleaning_workers import PREVIEW_ROW_LIMIT
    from display_formatting import format_duration, format_preview_cell
    from duckdb_queries import build_source_relation_sql, classify_data_type, is_numeric_category


try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    HAS_DND = True
except ImportError:
    HAS_DND = False


PREVIEW_WHEEL_PIXELS = 180
RULE_INPUT_WIDTH = 168
RULE_INPUT_HEIGHT = 24
TYPE_COLUMN_WIDTH = 124
STATS_COLUMN_WIDTH = 224
RULE_COLUMN_WIDTHS = (50, 124, TYPE_COLUMN_WIDTH, STATS_COLUMN_WIDTH, *(RULE_INPUT_WIDTH,) * 6)
RULE_TEXT_KEYS = ("find_var", "replace_var", "filter_var", "date_format_var", "constant_var")

DEFAULT_NULL_VALUES_TEXT = "'Null', 'NaN', 'None', 'N/A'"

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

selected_source = None
source_relation_sql = ""
total_source_rows = 0
raw_total_nulls = 0
column_rows = []
header_rules_mb = None
header_rule_vars = {}
header_keep_var = None
header_keep_chk = None
steps_window_visible = False
is_busy = False
steps_job = None
displayed_steps = None
rules_popover = None


def run_ui_batches(work):
    """Yield to Tk between slices of widget work."""
    def advance():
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


def _configure_changed(widget, **options):
    changes = {key: value for key, value in options.items() if widget.cget(key) != value}
    if changes:
        widget.configure(**changes)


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


def _create_option_menu(master, variable, values, width, command=None, *, height=26, state="disabled"):
    return ctk.CTkOptionMenu(
        master,
        variable=variable,
        values=values,
        width=width,
        height=height,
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
        state=state,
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

    cleaning_workers.begin_operation()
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
    global selected_source, source_relation_sql, total_source_rows, raw_total_nulls, is_busy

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
            values = (scalar.as_py() for scalar in sample_table[col_name])
            first_value = next((value for value in values if value is not None), None)
            display_info_map[col_name] = (format_preview_cell(first_value), None)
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
    set_controls_state("normal")
    _set_upload_and_cancel_busy(False)
    loaded = f"Loaded in {format_duration(elapsed)}."
    text_fallbacks = [spec["col"] for spec in col_specs if "csv_inferred_type" in spec]
    if text_fallbacks:
        names = ", ".join(text_fallbacks[:3])
        if len(text_fallbacks) > 3:
            names += f" and {len(text_fallbacks) - 3} more"
        loaded += f" Read {names} as text after a type mismatch."
    status_label.configure(
        text=loaded,
        text_color=STATUS_INFO if text_fallbacks else TEXT_SECONDARY,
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


def set_controls_state(state):
    enabled = state == "normal" and bool(selected_source)
    effective = "normal" if enabled else "disabled"
    if not enabled:
        close_rules_popover()

    _configure_changed(
        preview_btn, state=effective, fg_color=BG_BUTTON if enabled else BG_DISABLED,
        border_color=BORDER_INPUT if enabled else BORDER_DISABLED,
    )
    _configure_changed(export_btn, state=effective, fg_color=ACCENT_BLUE if enabled else ACCENT_BLUE_DISABLED)
    _set_entry_state(null_values_entry, effective)
    _set_entry_state(column_search_entry, effective)
    for control in (reset_rules_btn, case_insensitive_chk, show_unique_chk, row_dedup_chk,
                    out_format_cb, export_limit_mode_cb):
        _configure_changed(control, state=effective)
    sync_date_dedup_options()

    export_limit_enabled = enabled and export_limit_mode_var.get() != "All Rows"
    _set_entry_state(export_limit_val_entry, "normal" if export_limit_enabled else "disabled")
    if header_keep_chk is not None:
        _configure_changed(header_keep_chk, state=effective)
    if header_rules_mb is not None:
        _configure_changed(
            header_rules_mb, state=effective,
            fg_color=BG_BUTTON if enabled else BG_DISABLED,
            border_color=BORDER_INPUT if enabled else BORDER_DISABLED,
        )
    rules_table.set_enabled(enabled)


def sync_date_dedup_options(reset_to_default=False):
    active = any(row["keep_var"].get() and row["dedup_var"].get() for row in column_rows)
    if active and selected_source:
        if not column_dedup_controls.winfo_manager():
            column_dedup_controls.pack(fill="x", padx=12, pady=(0, 8))
    elif column_dedup_controls.winfo_manager():
        column_dedup_controls.pack_forget()
    state = "normal" if active and selected_source and not is_busy else "disabled"
    options = list(cleaning_rules.date_dedup_options(column_rows))
    _configure_changed(first_by_cb, state=state, values=options)
    _configure_changed(dedup_mode_cb, state=state)
    if reset_to_default or first_by_var.get() not in options:
        _set_value(first_by_var, cleaning_rules.FIRST_OCCURRENCE)


def _set_value(variable, value):
    if variable.get() != value:
        variable.set(value)


def _sync_all_headers():
    if header_keep_var is not None:
        _set_value(header_keep_var, all(row["keep_var"].get() for row in column_rows))
    kept = [row for row in column_rows if row["keep_var"].get()]
    for key, variable in header_rule_vars.items():
        eligible = [row for row in kept if cleaning_rules.rule_applies(row, key)]
        _set_value(variable, bool(eligible) and all(row[key].get() for row in eligible))


def _rules_changed():
    _sync_all_headers()
    sync_date_dedup_options()
    refresh_steps_window()


def set_row_rule(row, key, enabled):
    row[key].set(enabled)
    if enabled and key in ("lower_var", "upper_var"):
        other = "upper_var" if key == "lower_var" else "lower_var"
        row[other].set(False)


def on_row_rule_changed(row, key, enabled):
    set_row_rule(row, key, enabled)
    rules_table.refresh_row(row)
    _rules_changed()


def clear_row_rules(row):
    for key, _, _ in RULE_OPTIONS:
        row[key].set(False)
    rules_table.refresh_row(row)
    _rules_changed()


def on_header_keep_toggle():
    if is_busy:
        return
    enabled = header_keep_var.get()
    for row in column_rows:
        row["keep_var"].set(enabled)
    rules_table.refresh_visible()
    _rules_changed()


def on_header_rule_toggle(key):
    enabled = header_rule_vars[key].get()
    for row in column_rows:
        if row["keep_var"].get() and cleaning_rules.rule_applies(row, key):
            set_row_rule(row, key, enabled)
    rules_table.refresh_visible()
    _rules_changed()


def clear_all_column_rules():
    for row in column_rows:
        for key, _, _ in RULE_OPTIONS:
            row[key].set(False)
    rules_table.refresh_visible()
    _rules_changed()


def reset_cleaning_settings():
    if is_busy or not selected_source:
        return
    close_rules_popover()
    for row in column_rows:
        row["keep_var"].set(True)
        for key, _, _ in RULE_OPTIONS:
            row[key].set(False)
        for key in RULE_TEXT_KEYS:
            row[key].set("")
        row["cast_var"].set(cleaning_rules.KEEP_ORIGINAL)
        row["fill_var"].set("None")

    null_values_var.set(DEFAULT_NULL_VALUES_TEXT)
    for variable in (case_insensitive_var, show_unique_var, row_dedup_var):
        variable.set(False)
    first_by_var.set(cleaning_rules.FIRST_OCCURRENCE)
    dedup_mode_var.set("Composite Key")
    out_format_var.set("Parquet")
    export_limit_mode_var.set("All Rows")
    export_limit_val_var.set("")
    column_search_var.set("")
    rules_table.refresh_visible()
    on_export_limit_mode_changed()
    _rules_changed()
    status_label.configure(text="Cleaning settings reset. Run Preview Changes to update the preview.", text_color=STATUS_INFO)


def filter_column_rows(*_args):
    term = column_search_var.get().strip().casefold()
    rules_table.set_rows([row for row in column_rows if term in row["col"].casefold()] if term else column_rows)


def add_hover_tip(widget, text):
    tooltip = None

    def hide(_event=None):
        nonlocal tooltip
        if tooltip is not None:
            tooltip.destroy()
            tooltip = None

    def show(_event):
        nonlocal tooltip
        message = text() if callable(text) else text
        if tooltip is None and message:
            tooltip = tk.Toplevel(widget)
            tooltip.wm_overrideredirect(True)
            tooltip.wm_geometry(f"+{widget.winfo_rootx() + 8}+{widget.winfo_rooty() + widget.winfo_height()}")
            tk.Label(
                tooltip, text=message, justify="left", bg=BG_HEADER, fg=TEXT_PRIMARY,
                font=("Consolas", 10), padx=8, pady=5, relief="solid", borderwidth=1,
            ).pack()

    widget.bind("<Enter>", show, add="+")
    widget.bind("<Leave>", hide, add="+")
    widget.bind("<Unmap>", hide, add="+")


def row_entry(parent, variable, width, *, height=24, state="normal"):
    enabled = state == "normal"
    return ctk.CTkEntry(
        parent, textvariable=variable, font=("Consolas", 11), width=width, height=height, corner_radius=5,
        border_width=1, fg_color=BG_INPUT if enabled else BG_DISABLED,
        border_color=BORDER_INPUT if enabled else BORDER_DISABLED,
        text_color=TEXT_PRIMARY if enabled else TEXT_MUTED, state=state,
    )


@dataclass(slots=True)
class ColumnValue:
    """Per-column state owned by the model, independent of the widgets showing it."""

    value: str | bool

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def fill_choices(row):
    numeric = is_numeric_category(classify_data_type(cleaning_rules.output_type(row)))
    return [option for option in cleaning_rules.FILL_OPTIONS if numeric or option not in ("Average", "Median")]


class ColumnRuleView:
    """A reusable set of controls for one visible column."""

    def __init__(self, table, row):
        self.table = table
        self.row = row
        self.syncing = False
        self.frame = tk.Frame(table.canvas, bg=BG_CARD)
        self.window = table.canvas.create_window(0, 0, window=self.frame, anchor="nw", state="hidden")
        self.variables = {
            key: tk.StringVar(self.frame, value=row[key].get())
            for key in (*RULE_TEXT_KEYS, "cast_var", "fill_var")
        }
        self.variables["keep_var"] = tk.BooleanVar(self.frame, value=row["keep_var"].get())
        keep_state = "normal" if table.enabled else "disabled"
        state = "normal" if table.enabled and row["keep_var"].get() else "disabled"
        self.keep = ctk.CTkCheckBox(
            self.frame, text="", variable=self.variables["keep_var"], width=24, height=24, checkbox_width=16,
            checkbox_height=16, state=keep_state, command=self._keep_changed,
        )
        self.labels = [tk.Label(
            self.frame, bg=BG_CARD, anchor="w", justify="left", padx=0, pady=0, borderwidth=0, highlightthickness=0,
        ) for _ in range(3)]
        for index, label in enumerate(self.labels):
            add_hover_tip(label, partial(self._tooltip_text, index))

        self.rule_button = ctk.CTkButton(
            self.frame, width=RULE_INPUT_WIDTH, height=RULE_INPUT_HEIGHT, corner_radius=6, border_width=1,
            anchor="w", font=("Segoe UI", 11), text_color_disabled=TEXT_DISABLED_DIM, state=state,
            command=self._open_rules,
        )
        find_state = state if row["category"] in cleaning_rules.REPLACE_CATEGORIES else "disabled"
        self.find = self._make_entry(self.frame, "find_var", find_state)
        self.replace = self._make_entry(self.frame, "replace_var", find_state)
        self.filter = self._make_entry(self.frame, "filter_var", state)

        self.cast_frame = ctk.CTkFrame(self.frame, fg_color="transparent")
        self.fill_frame = ctk.CTkFrame(self.frame, fg_color="transparent")
        self.cast_menu = _create_option_menu(
            self.cast_frame, self.variables["cast_var"], list(cleaning_rules.CAST_TYPES), RULE_INPUT_WIDTH,
            partial(self._option_changed, "cast_var"), height=RULE_INPUT_HEIGHT, state=state,
        )
        self.fill_menu = _create_option_menu(
            self.fill_frame, self.variables["fill_var"], fill_choices(row), RULE_INPUT_WIDTH,
            partial(self._option_changed, "fill_var"), height=RULE_INPUT_HEIGHT, state=state,
        )
        self.cast_menu.pack(anchor="w")
        self.fill_menu.pack(side="left")
        self.date_format_entry = None
        self.constant_entry = None
        cells = (self.keep, *self.labels, self.rule_button, self.find, self.replace, self.filter,
                 self.cast_frame, self.fill_frame)
        for col, cell in enumerate(cells):
            if col not in (1, 2, 3):
                cell.place(x=table.column_x[col], rely=0.5, anchor="w")
        self.place_labels()
        self.refresh()

    def place_labels(self):
        for col, label in enumerate(self.labels, start=1):
            font = self.table.column_font if col == 1 else self.table.stats_font
            label.configure(font=font)
            label.place(
                x=self.table.px(self.table.column_x[col]), rely=0.5, anchor="w",
                width=self.table.px(RULE_COLUMN_WIDTHS[col]),
            )

    def _tooltip_text(self, index):
        if self.row is None:
            return None
        row = self.row
        if index == 0:
            return row["col"] if len(row["col"]) > 17 else None
        if index == 1:
            if inferred_type := row.get("csv_inferred_type"):
                return f"Loaded as text after a CSV value failed to parse as {inferred_type}."
            return row["display_type"] if len(row["display_type"]) > 15 else None
        info, stats = row["display_info"]
        return stats or (info if len(info) > 24 else None)

    def attach(self, row):
        self.row = row
        self.refresh()

    def detach(self):
        if rules_popover is not None and rules_popover.anchor_widget is self.rule_button:
            close_rules_popover()
        focus_path = str(root.focus_get())
        if focus_path.startswith(f"{self.frame}."):
            self.table.canvas.focus_set()
        self.table.canvas.itemconfigure(self.window, state="hidden")
        self.row = None

    def _make_entry(self, parent, key, state):
        self.variables[key].trace_add("write", partial(self._text_changed, key))
        return row_entry(parent, self.variables[key], RULE_INPUT_WIDTH, height=RULE_INPUT_HEIGHT, state=state)

    def _keep_changed(self):
        if self.row is not None:
            self.row["keep_var"].set(self.variables["keep_var"].get())
            self.table.refresh_row(self.row)
            _rules_changed()

    def _open_rules(self):
        if self.row is not None:
            open_rules_popover(self.rule_button, self.row)

    def _text_changed(self, key, *_args):
        if self.syncing or self.row is None:
            return
        self.row[key].set(self.variables[key].get())
        if key == "find_var":
            for rule, _, _ in RULE_OPTIONS:
                if self.row[rule].get() and not cleaning_rules.rule_applies(self.row, rule):
                    self.row[rule].set(False)
            self._refresh_rule_button()
            _sync_all_headers()
        refresh_steps_window()

    def _option_changed(self, key, choice):
        row = self.row
        if row is None:
            return
        row[key].set(choice)
        if row["fill_var"].get() not in fill_choices(row):
            row["fill_var"].set("None")
        self.table.refresh_row(row)
        self.table.relayout()
        _rules_changed()
        if key == "fill_var" and choice == "Constant":
            canvas = self.table.canvas
            if self.table.region[2] > canvas.canvasx(canvas.winfo_width()):
                canvas.xview_moveto(1)

    def _refresh_rule_button(self):
        active = [(label, short) for key, label, short in RULE_OPTIONS if self.row[key].get()]
        count = len(active)
        if count == 0:
            label = "None"
        elif count == 1:
            label = active[0][0]
        elif count <= 3:
            label = ", ".join(short for _, short in active)
        else:
            label = f"{count} Rules"
        enabled = self.table.enabled and self.row["keep_var"].get()
        if not enabled:
            fg, hover, border, text = BG_DISABLED, BG_DISABLED, BORDER_DISABLED, TEXT_DISABLED_DIM
        elif count:
            fg, hover, border, text = ACTIVE_RULE_BG, ACTIVE_RULE_HOVER, ACTIVE_RULE_BORDER, TEXT_PRIMARY
        else:
            fg, hover, border, text = BG_INPUT, BG_INPUT_HOVER, BORDER_INPUT, TEXT_SECONDARY
        _configure_changed(
            self.rule_button, state="normal" if enabled else "disabled", text=f"{label} ▾",
            fg_color=fg, hover_color=hover, border_color=border, text_color=text,
        )

    def refresh(self):
        row = self.row
        self.syncing = True
        try:
            for key, variable in self.variables.items():
                _set_value(variable, row[key].get())
        finally:
            self.syncing = False

        kept = row["keep_var"].get()
        state = "normal" if kept and self.table.enabled else "disabled"
        name, dtype = row["col"], row["display_type"]
        if row.get("csv_inferred_type"):
            dtype += " *"
        info, stats = row["display_info"]
        info_color = TEXT_NUMERIC if is_numeric_category(row["category"]) else TEXT_SECONDARY
        _configure_changed(self.labels[0], text=name if len(name) <= 17 else name[:16] + "…",
                           fg=TEXT_PRIMARY if kept else TEXT_MUTED)
        _configure_changed(self.labels[1], text=dtype if len(dtype) <= 15 else dtype[:14] + "…",
                           fg=TEXT_SECONDARY if kept else TEXT_DISABLED_DIM)
        _configure_changed(self.labels[2], text=info if stats or len(info) <= 24 else info[:23] + "…",
                           fg=info_color if kept else TEXT_DISABLED_DIM)
        _configure_changed(self.keep, state="normal" if self.table.enabled else "disabled")
        find_state = state if row["category"] in cleaning_rules.REPLACE_CATEGORIES else "disabled"
        _set_entry_state(self.find, find_state)
        _set_entry_state(self.replace, find_state)
        _set_entry_state(self.filter, state)
        _configure_changed(self.cast_menu, state=state)
        _configure_changed(self.fill_menu, state=state, values=fill_choices(row))
        self._refresh_rule_button()

        if row["cast_var"].get() in cleaning_rules.FORMATTED_CASTS:
            if self.date_format_entry is None:
                self.date_format_entry = self._make_entry(self.cast_frame, "date_format_var", state)
                add_hover_tip(self.date_format_entry, "Optional format, for example %d/%m/%Y.")
            _set_entry_state(self.date_format_entry, state)
            if not self.date_format_entry.winfo_manager():
                self.date_format_entry.pack(anchor="w", pady=(2, 0))
        elif self.date_format_entry is not None and self.date_format_entry.winfo_manager():
            self.date_format_entry.pack_forget()

        if row["fill_var"].get() == "Constant":
            if self.constant_entry is None:
                self.constant_entry = self._make_entry(self.fill_frame, "constant_var", state)
                add_hover_tip(self.constant_entry, "Value to use for NULL cells.")
            _set_entry_state(self.constant_entry, state)
            if not self.constant_entry.winfo_manager():
                self.constant_entry.pack(side="left", padx=(6, 0))
        elif self.constant_entry is not None and self.constant_entry.winfo_manager():
            self.constant_entry.pack_forget()


class RulesTable:
    """Lay out the full scroll range and mount controls only around the viewport."""

    def __init__(self, canvas, scale_pixels):
        self.canvas = canvas
        self.scale_pixels = scale_pixels
        self.header = tk.Frame(canvas, bg=BG_CARD)
        self.header_window = canvas.create_window(0, 0, window=self.header, anchor="nw")
        self.enabled = False
        self.rows = []
        self.views = {}
        self.spare_views = []
        self.edges = [0]
        self.region = None
        self.scale = None
        self.draw_job = None
        self.refreshing = False
        self.draw_requested = False
        self.column_x = [6]
        for width in RULE_COLUMN_WIDTHS:
            self.column_x.append(self.column_x[-1] + width + 6)
        canvas.bind("<Configure>", self._resize)

    def px(self, value):
        return round(self.scale_pixels(value))

    def _resize(self, _event):
        if self.scale != self.scale_pixels(1):
            self.relayout()
        self.schedule_draw()

    def set_enabled(self, enabled):
        if self.enabled != enabled:
            self.enabled = enabled
            self.refresh_visible()
        if enabled:
            self.schedule_draw()

    def set_rows(self, rows):
        self.rows = list(rows)
        self.relayout()
        self.canvas.yview_moveto(0)
        self.schedule_draw()

    def relayout(self):
        scale = self.scale_pixels(1)
        if scale != self.scale:
            self.scale = scale
            self.column_font = ("Segoe UI", -max(1, self.px(11)))
            self.stats_font = ("Consolas", -max(1, self.px(12)))
            font = tkfont.Font(root=self.canvas, font=self.stats_font)
            self.stats_line_height = font.metrics("linespace")
            for view in (*self.views.values(), *self.spare_views):
                view.place_labels()

        header_height = self.px(32) if header_keep_chk is not None else 0
        width = self.column_x[-1] - 3
        if any(row["fill_var"].get() == "Constant" for row in self.rows):
            width += RULE_INPUT_WIDTH + 6
        width = self.px(width)
        edges = [header_height]
        line_pad = self.px(4)
        for row in self.rows:
            info = row["display_info"][0]
            content_height = max(self.px(RULE_INPUT_HEIGHT), self.stats_line_height * (info.count("\n") + 1))
            if row["cast_var"].get() in cleaning_rules.FORMATTED_CASTS:
                content_height = max(content_height, self.px(2 * RULE_INPUT_HEIGHT + 2))
            edges.append(edges[-1] + content_height + line_pad)
        region = (0, 0, width, edges[-1])
        if region != self.region or edges != self.edges:
            self.region = region
            self.edges = edges
            self.canvas.itemconfigure(self.header_window, width=width, height=header_height)
            self.canvas.configure(scrollregion=region)
            self.schedule_draw()

    def schedule_draw(self):
        if self.refreshing:
            self.draw_requested = True
        elif self.draw_job is None:
            self.draw_job = self.canvas.after_idle(self.draw_visible)

    def draw_visible(self):
        try:
            if self.refreshing:
                self.draw_requested = True
                return
            top = self.canvas.canvasy(0)
            bottom = top + self.canvas.winfo_height()
            first = max(0, bisect_right(self.edges, top) - 2)
            end = min(len(self.rows), bisect_left(self.edges, bottom) + 1)
            needed = {id(self.rows[index]): index for index in range(first, end)}
            for key in self.views.keys() - needed.keys():
                view = self.views.pop(key)
                view.detach()
                self.spare_views.append(view)

            # During a source load, wait for the normal control state before
            # constructing a fresh set of controls.
            for key, index in needed.items():
                if key in self.views:
                    continue
                row = self.rows[index]
                if self.spare_views:
                    view = self.spare_views.pop()
                    view.attach(row)
                elif self.enabled:
                    view = ColumnRuleView(self, row)
                else:
                    continue
                self.views[key] = view

            # Map the whole batch together so the option menu constructors
            # cannot run geometry passes on partially built rows.
            for key, view in self.views.items():
                index = needed[key]
                y = self.edges[index]
                height = self.edges[index + 1] - y
                if self.canvas.coords(view.window) != [0.0, float(y)]:
                    self.canvas.coords(view.window, 0, y)
                if int(self.canvas.itemcget(view.window, "height")) != height:
                    self.canvas.itemconfigure(view.window, height=height)
                width = self.region[2]
                if int(self.canvas.itemcget(view.window, "width")) != width:
                    self.canvas.itemconfigure(view.window, width=width)
                if self.canvas.itemcget(view.window, "state") != "normal":
                    self.canvas.itemconfigure(view.window, state="normal")
        finally:
            self.draw_job = None

    def refresh_row(self, row):
        view = self.views.get(id(row))
        if view is not None:
            self._refresh_views((view,))

    def refresh_visible(self):
        self._refresh_views(self.views.values())

    def _refresh_views(self, views):
        self.refreshing = True
        try:
            for view in views:
                view.refresh()
        finally:
            self.refreshing = False
            if self.draw_requested:
                self.draw_requested = False
                self.schedule_draw()


def _build_rules_header():
    global header_rules_mb, header_keep_var, header_keep_chk

    header = rules_table.header
    header_keep_var = ctk.BooleanVar(value=True)
    header_keep_chk = ctk.CTkCheckBox(
        header, text="", variable=header_keep_var, width=50, height=24, checkbox_width=16,
        checkbox_height=16, font=("Segoe UI", 10, "bold"), text_color=TEXT_PRIMARY, command=on_header_keep_toggle,
    )
    header_keep_chk.place(x=rules_table.column_x[0], rely=0.5, anchor="w")

    headers = {
        1: ("Column", None),
        2: ("Type", None),
        3: ("Sample / Numeric Stats", None),
        5: ("Find", "Use single quotes for each value, for example 'apple', 'banana'."),
        6: ("Replace With", "Use the same number of single-quoted values as in Find. Use '' for empty text."),
        7: ("Filtering", "Examples: > 10, = 'Test', BETWEEN 1 AND 5, IN (1, 2), IS NOT NULL"),
        8: ("Cast Type", "Optional date and timestamp format, for example %d/%m/%Y."),
        9: ("Fill values", None),
    }
    for col, (label, help_text) in headers.items():
        widget = ctk.CTkLabel(
            header, text=label, font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY,
            width=RULE_COLUMN_WIDTHS[col], height=24, anchor="w",
        )
        widget.place(x=rules_table.column_x[col], rely=0.5, anchor="w")
        if help_text:
            add_hover_tip(widget, help_text)

    header_rules_mb = ctk.CTkButton(
        header, text="Rules (All) ▾", width=RULE_INPUT_WIDTH, height=RULE_INPUT_HEIGHT,
        corner_radius=6, border_width=1, fg_color=BG_BUTTON, hover_color=BG_BUTTON_HOVER, border_color=BORDER_INPUT,
        text_color=TEXT_PRIMARY, text_color_disabled=TEXT_MUTED, anchor="w", font=("Segoe UI", 11, "bold"),
        command=lambda: open_rules_popover(header_rules_mb),
    )
    header_rule_vars.update((key, ctk.BooleanVar(value=False)) for key, _, _ in RULE_OPTIONS)
    header_rules_mb.place(x=rules_table.column_x[4], rely=0.5, anchor="w")


def build_column_rows(col_specs, display_info_map):
    column_rows.clear()
    for spec in col_specs:
        column_rows.append({
            **spec,
            "display_info": display_info_map.get(spec["col"], ("", None)),
            "keep_var": ColumnValue(True),
            **{key: ColumnValue(False) for key, _, _ in RULE_OPTIONS},
            **{key: ColumnValue("") for key in RULE_TEXT_KEYS},
            "cast_var": ColumnValue(cleaning_rules.KEEP_ORIGINAL),
            "fill_var": ColumnValue("None"),
        })
    if header_keep_chk is None:
        _build_rules_header()
    _sync_all_headers()
    if column_search_var.get().strip():
        filter_column_rows()
    else:
        rules_table.set_rows(column_rows)
    yield

def close_rules_popover():
    global rules_popover
    if rules_popover is not None:
        rules_popover.destroy()
        rules_popover = None


def open_rules_popover(button, row=None):
    global rules_popover
    if is_busy or button.cget("state") == "disabled":
        return
    close_rules_popover()
    popover = tk.Toplevel(root)
    rules_popover = popover
    popover.anchor_widget = button
    popover.overrideredirect(True)
    popover.configure(bg=MENU_BG, padx=8, pady=6, highlightthickness=1, highlightbackground=BORDER_INPUT)
    variables = (
        {key: tk.BooleanVar(popover, value=row[key].get()) for key, _, _ in RULE_OPTIONS}
        if row is not None else header_rule_vars
    )

    def sync_choices():
        for key, variable in variables.items():
            _set_value(variable, row[key].get())

    def choose_rule(key):
        if row is None:
            on_header_rule_toggle(key)
        else:
            on_row_rule_changed(row, key, variables[key].get())
            sync_choices()

    def clear_rules():
        if row is None:
            clear_all_column_rules()
        else:
            clear_row_rules(row)
            sync_choices()

    for key, label, _ in RULE_OPTIONS:
        if row is not None:
            enabled = cleaning_rules.rule_applies(row, key)
        else:
            enabled = any(r["keep_var"].get() and cleaning_rules.rule_applies(r, key) for r in column_rows)
        tk.Checkbutton(
            popover, text=label, variable=variables[key], command=partial(choose_rule, key), anchor="w",
            state="normal" if enabled else "disabled", disabledforeground=TEXT_MUTED, selectcolor=BG_INPUT,
            bg=MENU_BG, fg=MENU_FG, activebackground=MENU_BG, activeforeground=MENU_FG, font=("Segoe UI", 10),
        ).pack(fill="x")
    buttons = tk.Frame(popover, bg=MENU_BG)
    buttons.pack(fill="x", pady=(4, 0))
    for label, command in (("Clear", clear_rules), ("Done", close_rules_popover)):
        tk.Button(buttons, text=label, command=command, bg=BG_BUTTON, fg=MENU_FG, relief="flat").pack(
            side="left", padx=2, fill="x", expand=True,
        )
    popover.update_idletasks()
    left = button.winfo_rootx()
    top = button.winfo_rooty() + button.winfo_height()
    if top + popover.winfo_reqheight() > root.winfo_screenheight():
        top = button.winfo_rooty() - popover.winfo_reqheight()
    popover.geometry(f"+{left}+{top}")

    def dismiss_outside(event):
        if not (left <= event.x_root < left + popover.winfo_width()
                and top <= event.y_root < top + popover.winfo_height()):
            close_rules_popover()

    popover.bind("<ButtonPress-1>", dismiss_outside)
    popover.bind("<Escape>", lambda _: close_rules_popover())
    popover.grab_set()
    popover.focus_set()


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
        column_rows,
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
        plan = build_cleaning_plan()
    except Exception as e:
        messagebox.showwarning("Invalid Cleaning Configuration", str(e))
        return

    refresh_steps_window()
    include_unique = show_unique_var.get()

    is_busy = True
    set_controls_state("disabled")
    _set_upload_and_cancel_busy(True)
    status_label.configure(text="Calculating full dataset stats and generating 500-row preview...", text_color=STATUS_INFO)

    cleaning_workers.begin_operation()
    threading.Thread(
        target=cleaning_workers.preview_worker,
        args=(
            plan,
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
        plan = build_cleaning_plan()
        kept_cols = [r["col"] for r in column_rows if r["keep_var"].get()]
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

    cleaning_workers.begin_operation()
    threading.Thread(
        target=cleaning_workers.export_worker,
        args=(
            plan,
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


def build_cleaning_plan():
    return cleaning_rules.build_cleaning_plan(
        source_relation_sql,
        column_rows,
        dedup_whole_rows=row_dedup_var.get(),
        first_by=first_by_var.get(),
        dedup_mode=dedup_mode_var.get(),
        null_values=null_values_var.get(),
        case_insensitive=case_insensitive_var.get(),
    )


def render_preview(arrow_table, col_preview_stats):
    return preview_table.render_preview_grid(
        preview_grid,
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
window_width = min(1680, max(1260, int(root.winfo_screenwidth() / root._get_window_scaling()) - 48))
root.geometry(f"{window_width}x780")
root.minsize(1260, 600)
root.configure(fg_color=BG_WINDOW)
root.protocol("WM_DELETE_WINDOW", on_window_close)

# Dark TTK styling for the split pane
ttk_style = ttk.Style(root)
ttk_style.theme_use("clam")

preview_cell_font = tkfont.Font(family="Segoe UI", size=9)
preview_cell_height = max(24, preview_cell_font.metrics("linespace") + 8)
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

row_dedup_var = ctk.BooleanVar(value=False)
row_dedup_chk = ctk.CTkCheckBox(
    row1,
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
row_dedup_chk.pack(side="left", padx=(16, 0))

column_dedup_controls = ctk.CTkFrame(rules_bar, fg_color="transparent")
ctk.CTkLabel(
    column_dedup_controls, text="Dedup Col", font=("Segoe UI", 11, "bold"), text_color=TEXT_SECTION
).pack(side="left", padx=(0, 12))
ctk.CTkLabel(
    column_dedup_controls, text="Deduplicate keeping", font=("Segoe UI", 11), text_color=TEXT_PRIMARY
).pack(side="left", padx=(0, 6))
first_by_var = ctk.StringVar(value=cleaning_rules.FIRST_OCCURRENCE)
first_by_cb = _create_option_menu(
    column_dedup_controls,
    variable=first_by_var,
    values=[cleaning_rules.FIRST_OCCURRENCE],
    width=230,
)
first_by_cb.pack(side="left", padx=(0, 16))

ctk.CTkLabel(
    column_dedup_controls, text="Column dedup mode", font=("Segoe UI", 11), text_color=TEXT_PRIMARY
).pack(side="left", padx=(0, 6))
dedup_mode_var = ctk.StringVar(value="Composite Key")
dedup_mode_cb = _create_option_menu(
    column_dedup_controls,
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

column_toolbar = ctk.CTkFrame(table_container, fg_color="transparent")
column_toolbar.pack(fill="x", padx=10, pady=(7, 0))
ctk.CTkLabel(column_toolbar, text="Find column", font=("Segoe UI", 11), text_color=TEXT_PRIMARY).pack(
    side="left", padx=(0, 6),
)
column_search_var = ctk.StringVar(value="")
column_search_entry = row_entry(column_toolbar, column_search_var, 220)
column_search_entry.pack(side="left")
column_search_var.trace_add("write", filter_column_rows)
_set_entry_state(column_search_entry, "disabled")
reset_rules_btn = ctk.CTkButton(
    column_toolbar, text="Reset cleaning settings", command=reset_cleaning_settings, width=155, height=26,
    fg_color=BG_BUTTON, hover_color=BG_BUTTON_HOVER, text_color_disabled=TEXT_MUTED, state="disabled",
)
reset_rules_btn.pack(side="right")

rules_viewport = ctk.CTkFrame(table_container, fg_color="transparent")
rules_viewport.pack(fill="both", expand=True, padx=4, pady=4)
rules_viewport.grid_rowconfigure(0, weight=1)
rules_viewport.grid_columnconfigure(0, weight=1)

rules_canvas = tk.Canvas(
    rules_viewport, bg=BG_CARD, highlightthickness=0, bd=0, xscrollincrement=1, yscrollincrement=1,
)
rules_canvas.grid(row=0, column=0, padx=(6, 0), pady=6, sticky="nsew")
rules_table = RulesTable(rules_canvas, rules_viewport._apply_widget_scaling)
rules_y = ctk.CTkScrollbar(
    rules_viewport, orientation="vertical", command=rules_canvas.yview, fg_color=BG_CARD,
    button_color="#4a4e54", button_hover_color="#5e646c",
)
rules_y.grid(row=0, column=1, pady=6, sticky="ns")
rules_x = ctk.CTkScrollbar(
    rules_viewport, orientation="horizontal", command=rules_canvas.xview, fg_color=BG_CARD,
    button_color="#4a4e54", button_hover_color="#5e646c",
)
rules_x.grid(row=1, column=0, sticky="ew", padx=6)
rules_x.grid_remove()


def _on_rules_xview_set(first, last):
    rules_x.set(first, last)
    if float(first) == 0.0 and float(last) == 1.0:
        rules_x.grid_remove()
    elif not rules_x.winfo_manager():
        rules_x.grid()


def _on_rules_yview_set(first, last):
    rules_y.set(first, last)
    rules_table.schedule_draw()


rules_canvas.configure(xscrollcommand=_on_rules_xview_set, yscrollcommand=_on_rules_yview_set)


def _on_rules_wheel(event):
    if event.widget is not rules_canvas and not str(event.widget).startswith(f"{rules_canvas}."):
        return
    if event.num in (4, 5):
        step = -20 if event.num == 4 else 20
    elif root.tk.call("tk", "windowingsystem") == "win32":
        step = -int(event.delta / 6)
    else:
        step = -event.delta
    scroll = rules_canvas.xview_scroll if event.state & 1 else rules_canvas.yview_scroll
    scroll(step, "units")
    return "break"


for _wheel_event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
    root.bind_all(_wheel_event, _on_rules_wheel, add="+")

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

preview_grid = preview_table.PreviewGrid(
    preview_frame, preview_cell_font, preview_cell_height, highlightthickness=0, bd=0, bg=BG_SURFACE,
)
preview_y = ctk.CTkScrollbar(
    preview_frame,
    orientation="vertical",
    command=preview_grid.yview,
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


def _on_preview_xview_set(first, last):
    preview_x.set(first, last)
    preview_header_canvas.xview_moveto(first)
    preview_grid.schedule_draw()


def _on_preview_yview_set(first, last):
    preview_y.set(first, last)
    preview_grid.schedule_draw()


def _on_preview_shift_mousewheel(event):
    if event.num == 4:
        delta = -PREVIEW_WHEEL_PIXELS
    elif event.num == 5:
        delta = PREVIEW_WHEEL_PIXELS
    else:
        scale = 120 if root.tk.call("tk", "windowingsystem") == "win32" else 1
        delta = round(-event.delta / scale * PREVIEW_WHEEL_PIXELS)
    preview_grid.xview_scroll(delta, "units")
    return "break"


preview_x.configure(command=preview_grid.xview)
preview_grid.configure(yscrollcommand=_on_preview_yview_set, xscrollcommand=_on_preview_xview_set)

for _preview_w in (preview_grid, preview_header_canvas):
    _preview_w.bind("<Shift-MouseWheel>", _on_preview_shift_mousewheel)
    _preview_w.bind("<Shift-Button-4>", _on_preview_shift_mousewheel)
    _preview_w.bind("<Shift-Button-5>", _on_preview_shift_mousewheel)

preview_grid.grid(row=2, column=0, sticky="nsew", padx=(8, 0))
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


def _maximize_on_first_map(event):
    if event.widget is root:
        root.unbind("<Map>", startup_map_binding)
        if root.tk.call("tk", "windowingsystem") == "x11":
            root.attributes("-zoomed", True)
        else:
            root.state("zoomed")


startup_map_binding = root.bind("<Map>", _maximize_on_first_map, add="+")
