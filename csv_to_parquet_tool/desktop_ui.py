from dataclasses import dataclass, field
from functools import partial
import os
from queue import Empty, SimpleQueue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk

if __package__:
    from .column_types import (
        BEST_DATA_TYPES, ColumnSuggestion, column_options_kind, infer_column_type, parse_column_conversion,
        suggest_csv_column_type,
    )
    from .data_sources import ARCHIVE_EXTENSIONS, DATA_EXTENSIONS
    from .parquet_conversion import convert_to_parquet_streaming, get_output_parquet_path, get_source_stem
    from .tabular_reader import inspect_source, suggest_float_types
else:
    from column_types import (
        BEST_DATA_TYPES, ColumnSuggestion, column_options_kind, infer_column_type, parse_column_conversion,
        suggest_csv_column_type,
    )
    from data_sources import ARCHIVE_EXTENSIONS, DATA_EXTENSIONS
    from parquet_conversion import convert_to_parquet_streaming, get_output_parquet_path, get_source_stem
    from tabular_reader import inspect_source, suggest_float_types


try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    HAS_DND = True
except ImportError:
    HAS_DND = False


DELIMITER_OPTIONS = [
    "Auto",
    ", (Comma)",
    "; (Semicolon)",
    "\\t (Tab)",
    "| (Pipe)",
]
SUGGESTION_SCAN_LIMITS = {
    "1,000": 1_000,
    "100,000": 100_000,
    "10,000,000": 10_000_000,
    "Full scan": None,
}

# Dark Mode Palette (aligned with data_cleaning_tool)
BG_WINDOW = "#242424"
BG_CARD = "#2b2b2b"
BG_SURFACE = "#1b1d1f"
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
TEXT_MUTED = "#6b7280"
TEXT_DISABLED_DIM = "#525866"

ACCENT_BLUE = "#1f6aa5"
ACCENT_BLUE_HOVER = "#144870"
ACCENT_BLUE_DISABLED = "#263849"

CANCEL_ACTIVE_BG = "#991b1b"
CANCEL_ACTIVE_HOVER = "#b91c1c"

STATUS_INFO = "#60a5fa"
STATUS_OK = "#34d399"
STATUS_ERR = "#f87171"

MENU_BG = "#2b2d30"

COLUMN_LAYOUT = (
    ("Order", 54),
    ("Keep", 42),
    ("Column", 155),
    ("Sample Values", 210),
    ("Data Type", 182),
    ("New Name (blank = keep)", 160),
)
OPTION_PLACEHOLDERS = {
    "date": "%d/%m/%Y",
    "timestamp": "%d/%m/%Y | UTC+03:00",
    "decimal": "(precision, scale)",
}
OPTION_WIDTH = 166
ROW_HEIGHT = 30
HEADER_HEIGHT = 32
COLUMN_STARTS = [0]
for column, (_, width) in enumerate(COLUMN_LAYOUT):
    COLUMN_STARTS.append(COLUMN_STARTS[-1] + width + (8 if column < 2 else 12))

selected_source = None
sampled_df = None
column_rows = []
cancel_event = threading.Event()
is_converting = False
is_loading = False
filter_job = None


@dataclass(eq=False, slots=True)
class ColumnSettings:
    col: str
    sample_text: str
    suggestion: ColumnSuggestion
    position: int
    data_type: str
    keep: bool = True
    rename: str = ""
    options: dict[str, str] = field(default_factory=dict)


def _set_control_state(widget, state):
    if widget.cget("state") != state:
        widget.configure(state=state)


def _set_button_state(btn, state, *, active_fg=BG_BUTTON, active_hover=BG_BUTTON_HOVER, active_border=BORDER_INPUT):
    if btn.cget("state") == state:
        return
    if state == "normal":
        btn.configure(
            state="normal",
            fg_color=active_fg,
            hover_color=active_hover,
            border_color=active_border,
        )
    else:
        btn.configure(
            state="disabled",
            fg_color=BG_DISABLED,
            hover_color=BG_DISABLED,
            border_color=BORDER_DISABLED,
        )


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


def format_sample_preview(series, max_items=3, max_total_len=34):
    """Build a compact preview of up to 3 distinct non-null sample values."""
    if series is None:
        return ""
    non_null = series.dropna()
    if non_null.empty:
        return "(all null)"

    seen = []
    for val in non_null:
        s = str(val).replace("\r", " ").replace("\n", " ")
        display_s = "''" if s == "" else s
        if display_s not in seen:
            seen.append(display_s)
        if len(seen) >= max_items:
            break

    preview = ", ".join(seen)
    if len(preview) > max_total_len:
        preview = preview[: max_total_len - 1] + "…"
    return preview


def load_source(source_path):
    global is_loading
    if is_converting or is_loading:
        return
    source_path = os.fspath(source_path)
    delimiter_choice = delimiter_var.get()
    previous_status = (status_label.cget("text"), status_label.cget("text_color"))
    is_loading = True
    _set_source_controls("disabled")
    set_controls_state("disabled")
    status_label.configure(text="Inspecting source...", text_color=STATUS_INFO)
    result = SimpleQueue()

    def read_source():
        try:
            if not os.path.exists(source_path):
                result.put((None, ("Not Found", f"Path does not exist:\n{source_path}")))
                return
            cols, sample, resolved_delim = inspect_source(source_path, delimiter_choice)
            if not cols:
                result.put((None, ("No Data Found", "No supported data files with columns were found in the selected source.")))
                return
            details = []
            suggest_type = suggest_csv_column_type if resolved_delim is not None else infer_column_type
            for col in cols:
                series = sample[col] if sample is not None else None
                details.append((col, format_sample_preview(series), suggest_type(series)))
            result.put(((details, sample, resolved_delim, os.path.isdir(source_path)), None))
        except Exception as exc:
            result.put((None, ("Read Error", f"Could not read source:\n{exc}")))

    def finish_inspection():
        try:
            data, error = result.get_nowait()
        except Empty:
            root.after(20, finish_inspection)
            return
        if error is not None:
            _finish_loading()
            status_label.configure(text=previous_status[0], text_color=previous_status[1])
            messagebox.showerror(*error)
        else:
            _show_source(source_path, *data)

    threading.Thread(target=read_source, daemon=True).start()
    root.after(20, finish_inspection)


def _show_source(source_path, column_details, sample, resolved_delim, is_folder):
    global selected_source, sampled_df

    if source_path != selected_source:
        _set_entry_state(output_name_entry, "normal")
        output_name_entry.delete(0, "end")
        output_name_entry.configure(placeholder_text=get_source_stem(source_path))
    selected_source = source_path
    sampled_df = sample
    display_name = os.path.basename(os.path.normpath(source_path))
    if is_folder:
        display_name = f"[Folder] {display_name}"

    file_label.configure(text=display_name, text_color=TEXT_PRIMARY)
    progress_bar.stop()
    progress_bar.configure(mode="determinate")
    progress_bar.set(0)

    search_var.set("")
    build_column_rows(column_details, csv_source=resolved_delim is not None)
    _finish_loading()
    status = f"Loaded {len(column_details)} columns"
    if resolved_delim is not None:
        delim_display = "\\t" if resolved_delim == "\t" else resolved_delim
        status += f" (delimiter: '{delim_display}')"
    status_label.configure(text=f"{status}.", text_color=TEXT_SECONDARY)


def _set_source_controls(state):
    _set_button_state(upload_btn, state)
    _set_button_state(folder_btn, state)
    _set_control_state(delimiter_combo, state)
    _set_control_state(pyarrow_engine_toggle, state)


def _finish_loading():
    global is_loading
    is_loading = False
    _set_source_controls("normal")
    set_controls_state("normal" if selected_source else "disabled")


def on_delimiter_change(event=None):
    if selected_source and not is_converting and (
        os.path.isdir(selected_source) or selected_source.lower().endswith((".csv", *ARCHIVE_EXTENSIONS))
    ):
        load_source(selected_source)


def on_drop(event):
    if is_converting or upload_btn.cget("state") == "disabled":
        return
    paths = root.tk.splitlist(event.data)
    if paths:
        dropped_path = paths[0].strip()
        load_source(dropped_path)


def upload_file():
    if is_converting:
        return
    file_path = filedialog.askopenfilename(
        title="Select a data file or archive",
        filetypes=[
            ("Supported Data Files", " ".join(f"*{extension}" for extension in (*DATA_EXTENSIONS, *ARCHIVE_EXTENSIONS))),
            ("CSV Files", "*.csv"),
            ("Parquet Files", "*.parquet"),
            ("Excel Workbooks", "*.xlsx"),
            ("TAR.GZ Archives", "*.tar.gz *.tgz"),
            ("ZIP Archives", "*.zip"),
            ("All Files", "*.*"),
        ],
    )
    if file_path:
        load_source(file_path)


def upload_folder():
    if is_converting:
        return
    folder_path = filedialog.askdirectory(title="Select a folder containing CSV files")
    if folder_path:
        load_source(folder_path)


def set_controls_state(state):
    if convert_btn.cget("state") != state:
        convert_btn.configure(state=state, fg_color=ACCENT_BLUE if state == "normal" else ACCENT_BLUE_DISABLED)

    _set_entry_state(output_name_entry, state)
    _set_button_state(select_all_btn, state)
    _set_button_state(deselect_all_btn, state)
    _set_button_state(suggest_btn, state)
    _set_control_state(suggestion_scan_menu, state)
    _set_entry_state(search_entry, state)
    _set_button_state(clear_search_btn, state)
    rows_frame.set_state(state)


def set_all_keep(keep_state):
    if is_converting or is_loading:
        return
    for row in column_rows:
        row.keep = keep_state
    rows_frame.refresh_visible()


def suggest_types():
    """Check numeric candidates against the input before applying the suggestions."""
    global is_loading
    if not selected_source or is_converting or is_loading:
        return

    suggestions = {
        row.col: row.suggestion.narrow_type or row.suggestion.data_type
        for row in column_rows
    }
    numeric = {name: dtype for name, dtype in suggestions.items() if dtype.startswith(("int", "uint", "float"))}

    def apply(updates):
        rows_frame.save_options()
        for row in column_rows:
            row.data_type = updates.get(row.col, suggestions[row.col])
        rows_frame.refresh_visible()
        rows_frame.update_scrollregion()

    if not numeric:
        apply({})
        return

    source_path = selected_source
    use_pyarrow = use_pyarrow_engine_var.get()
    delimiter = delimiter_var.get()
    scan_choice = suggestion_scan_var.get()
    row_limit = SUGGESTION_SCAN_LIMITS[scan_choice]
    previous_status = (status_label.cget("text"), status_label.cget("text_color"))
    result = SimpleQueue()
    is_loading = True
    cancel_event.clear()
    _set_source_controls("disabled")
    set_controls_state("disabled")
    _set_cancel_state(True)
    status = f"Checking up to {scan_choice} rows for type suggestions..." if row_limit else "Running full type scan..."
    status_label.configure(text=status, text_color=STATUS_INFO)

    def scan():
        try:
            updates = suggest_float_types(
                source_path, numeric, use_pyarrow, delimiter, cancel_event, row_limit=row_limit,
            )
            result.put((updates, None))
        except Exception as exc:
            result.put((None, str(exc)))

    def finish_scan():
        try:
            updates, error = result.get_nowait()
        except Empty:
            root.after(20, finish_scan)
            return

        _finish_loading()
        _set_cancel_state(False)
        if cancel_event.is_set():
            status_label.configure(text="Type suggestions cancelled.", text_color=TEXT_SECONDARY)
        elif error is not None:
            status_label.configure(text=previous_status[0], text_color=previous_status[1])
            messagebox.showerror("Could Not Suggest Types", error)
        else:
            apply(updates)
            status_label.configure(text="Suggested types applied.", text_color=STATUS_OK)

    threading.Thread(target=scan, daemon=True).start()
    root.after(20, finish_scan)


def clear_search():
    if is_converting:
        return
    search_var.set("")
    search_entry.focus_set()


def _row_matches_query(row, query):
    return any(query in value.lower() for value in (row.col, row.rename.strip(), row.sample_text))


def commit_row_order(row, order_text):
    """Insert the edited row at its requested 1-based position in the full schema."""
    if is_converting or is_loading:
        return
    try:
        requested = int(order_text.strip())
    except ValueError:
        return
    previous = row.position
    if requested == previous or not 1 <= requested <= len(column_rows):
        return

    column_rows.insert(requested - 1, column_rows.pop(previous - 1))
    start, stop = sorted((requested, previous))
    for position in range(start, stop + 1):
        column_rows[position - 1].position = position
    render_visible_rows(reset_scroll=False)


def render_visible_rows(reset_scroll=True):
    global filter_job
    if filter_job is not None:
        root.after_cancel(filter_job)
        filter_job = None

    query = search_var.get().strip().lower()
    visible_rows = [row for row in column_rows if _row_matches_query(row, query)] if query else column_rows
    total = len(column_rows)
    if query and total:
        count_text = f"Showing {len(visible_rows)} of {total} columns"
    else:
        count_text = f"{total} columns" if total else ""
    if search_count_label.cget("text") != count_text:
        search_count_label.configure(text=count_text)
    rows_frame.set_rows(visible_rows, reset_scroll=reset_scroll)


def filter_column_rows(*args):
    global filter_job
    if is_loading:
        return
    if filter_job is not None:
        root.after_cancel(filter_job)
    filter_job = root.after(40, render_visible_rows)


class DataTypeMenu(ctk.CTkOptionMenu):
    """Populate the type list the first time a dropdown opens."""

    def _open_dropdown_menu(self):
        if self.cget("values") != BEST_DATA_TYPES:
            self.configure(values=BEST_DATA_TYPES)
            for index, value in enumerate(BEST_DATA_TYPES):
                if value.startswith("---"):
                    self._dropdown_menu.entryconfigure(index, state="disabled", foreground=TEXT_MUTED)
        super()._open_dropdown_menu()


def _cell_left(column, width):
    if column == len(COLUMN_LAYOUT):
        return COLUMN_STARTS[column] + 6
    if column < 2:
        return COLUMN_STARTS[column] + (COLUMN_LAYOUT[column][1] + 8 - width) // 2
    return COLUMN_STARTS[column] + 6


def _preview_entry(frame, width, state="normal", **kwargs):
    enabled = state == "normal"
    return ctk.CTkEntry(
        frame, width=width, height=24, font=("Consolas", 11),
        corner_radius=5, border_width=1, fg_color=BG_INPUT if enabled else BG_DISABLED,
        border_color=BORDER_INPUT if enabled else BORDER_DISABLED,
        text_color=TEXT_PRIMARY if enabled else TEXT_MUTED, state=state, **kwargs,
    )


class ColumnRowView:
    """Bind one reusable set of controls to a column in the viewport."""

    def __init__(self, table, row):
        self.table = table
        self.row = row
        self.frame = tk.Frame(table.canvas, bg=BG_CARD)
        self.position = row.position
        self.option_entry = None
        self.option_kind = None

        edit_state = table.state if row.keep else "disabled"
        self.order_var = tk.StringVar(self.frame, value=str(row.position))
        self.keep_var = tk.BooleanVar(self.frame, value=row.keep)
        self.rename_var = tk.StringVar(self.frame, value=row.rename)
        self.order_entry = _preview_entry(
            self.frame, COLUMN_LAYOUT[0][1], state=table.state, textvariable=self.order_var, justify="center",
        )
        self.order_entry.bind("<Return>", self._return_order)
        self.order_entry.bind("<FocusOut>", lambda _event: self.commit_order())
        self.keep = ctk.CTkCheckBox(
            self.frame, text="", variable=self.keep_var, width=24, height=24, checkbox_width=18,
            checkbox_height=18, corner_radius=4, border_width=2, state=table.state, command=self._toggle_keep,
        )

        self.col_label = tk.Label(self.frame, bg=BG_CARD, anchor="w", padx=0, pady=0, borderwidth=0)
        self.sample_label = tk.Label(self.frame, bg=BG_CARD, anchor="w", padx=0, pady=0, borderwidth=0)
        self.place_labels()

        self.type_combo = DataTypeMenu(
            self.frame, values=[row.data_type], width=COLUMN_LAYOUT[4][1], height=24,
            font=("Consolas", 11), dropdown_font=("Consolas", 11),
            corner_radius=5, fg_color=BG_INPUT, button_color=BG_BUTTON, button_hover_color=BG_BUTTON_HOVER,
            dropdown_fg_color=MENU_BG, dropdown_hover_color=ACCENT_BLUE, dropdown_text_color=TEXT_PRIMARY,
            text_color=TEXT_PRIMARY, text_color_disabled=TEXT_DISABLED_DIM, dynamic_resizing=False,
            state=edit_state, command=self._select_type,
        )
        self.rename_entry = _preview_entry(
            self.frame, COLUMN_LAYOUT[5][1], state=edit_state, textvariable=self.rename_var,
        )
        self.rename_var.trace_add("write", self._rename_changed)

        for col, widget in ((0, self.order_entry), (1, self.keep), (4, self.type_combo), (5, self.rename_entry)):
            width = 24 if col == 1 else COLUMN_LAYOUT[col][1]
            widget.place(x=_cell_left(col, width), rely=0.5, anchor="w")
        self._reveal_on_focus(self.order_entry, 0, COLUMN_LAYOUT[0][1])
        self._reveal_on_focus(self.rename_entry, 5, COLUMN_LAYOUT[5][1])

        self.attach(row)
        self.window = table.canvas.create_window(0, 0, window=self.frame, anchor="nw", state="hidden")

    def place_labels(self):
        for col, label, family, size in (
            (2, self.col_label, "Segoe UI", 12), (3, self.sample_label, "Consolas", 11),
        ):
            width = COLUMN_LAYOUT[col][1]
            label.configure(font=(family, -self.table.px(size)))
            label.place(x=self.table.px(_cell_left(col, width)), rely=0.5, anchor="w", width=self.table.px(width))

    def _reveal_on_focus(self, entry, column, width):
        entry.bind("<FocusIn>", lambda _event: self.table.reveal(column, width))

    def attach(self, row):
        self.row = row
        column = row.col if len(row.col) <= 21 else row.col[:20] + "\u2026"
        self.col_label.configure(text=column)
        self.sample_label.configure(text=row.sample_text)
        if self.rename_var.get() != row.rename:
            self.rename_var.set(row.rename)
        self._reset_order()
        self.refresh()

    def detach(self):
        self.save_options()
        self.row = None
        self.option_kind = None
        if self.option_entry is not None:
            self.option_entry.place_forget()
        if str(root.focus_get()).startswith(f"{self.frame}."):
            self.table.canvas.focus_set()
        self.table.canvas.itemconfigure(self.window, state="hidden")

    def _rename_changed(self, *_args):
        if self.row is not None:
            self.row.rename = self.rename_var.get()

    def _toggle_keep(self):
        if self.row is not None:
            self.row.keep = self.keep_var.get()
            self.refresh()

    def _reset_order(self):
        self.position = self.row.position
        position = str(self.position)
        if self.order_var.get() != position:
            self.order_var.set(position)

    def commit_order(self):
        if self.row is not None and not is_converting and not is_loading:
            if self.order_var.get() != str(self.position):
                commit_row_order(self.row, self.order_var.get())
            self._reset_order()

    def _return_order(self, _event):
        self.commit_order()
        return "break"

    def _select_type(self, data_type):
        if self.row is None:
            return
        if data_type not in BEST_DATA_TYPES or data_type.startswith("---"):
            self.type_combo.set(self.row.data_type)
            return
        previous_kind = self.option_kind
        self.row.data_type = data_type
        self.refresh()
        if self.option_kind != previous_kind:
            self.table.update_scrollregion()
            if self.option_kind is not None:
                self.table.reveal(len(COLUMN_LAYOUT), OPTION_WIDTH)

    def save_options(self):
        if self.row is not None and self.option_kind is not None:
            self.row.options[self.option_kind] = self.option_entry.get()

    def refresh(self):
        row = self.row
        state = self.table.state
        edit_state = state if row.keep else "disabled"
        if row.position != self.position:
            self._reset_order()
        if self.keep_var.get() != row.keep:
            self.keep_var.set(row.keep)
        _set_control_state(self.keep, state)
        _set_entry_state(self.order_entry, state)
        _set_entry_state(self.rename_entry, edit_state)
        for label, color in (
            (self.col_label, TEXT_PRIMARY if row.keep else TEXT_MUTED),
            (self.sample_label, TEXT_SECONDARY if row.keep else TEXT_DISABLED_DIM),
        ):
            if label.cget("fg") != color:
                label.configure(fg=color)
        if self.type_combo.get() != row.data_type:
            self.type_combo.set(row.data_type)
        _set_control_state(self.type_combo, edit_state)

        kind = column_options_kind(row.data_type)
        if kind != self.option_kind:
            self.save_options()
            self.option_kind = kind
            if kind is None:
                self.option_entry.place_forget()
            else:
                placeholder = OPTION_PLACEHOLDERS[kind]
                if self.option_entry is None:
                    self.option_entry = _preview_entry(
                        self.frame, OPTION_WIDTH, placeholder_text=placeholder, placeholder_text_color=TEXT_SECONDARY,
                    )
                    self._reveal_on_focus(self.option_entry, len(COLUMN_LAYOUT), OPTION_WIDTH)
                else:
                    _set_entry_state(self.option_entry, "normal")
                    self.option_entry.delete(0, "end")
                    if self.option_entry.cget("placeholder_text") != placeholder:
                        self.option_entry.configure(placeholder_text=placeholder)
                if value := row.options.get(kind):
                    self.option_entry.insert(0, value)
                self.option_entry.place(x=_cell_left(len(COLUMN_LAYOUT), OPTION_WIDTH), rely=0.5, anchor="w")
        if kind is not None:
            _set_entry_state(self.option_entry, edit_state)


def build_column_rows(column_details, *, csv_source=False):
    column_rows[:] = [
        ColumnSettings(
            col, sample, suggestion, position, "string[pyarrow]" if csv_source else suggestion.data_type,
            options={column_options_kind(suggestion.data_type): suggestion.options} if suggestion.options else {},
        )
        for position, (col, sample, suggestion) in enumerate(column_details, start=1)
    ]
    render_visible_rows()

def update_progress_ui(files_done, rows_done, pct):
    progress_bar.set(max(0.0, min(1.0, pct / 100.0)))
    status_label.configure(
        text=f"Streaming: {files_done:,} file(s) ({rows_done:,} rows) — {pct:.1f}%",
        text_color=STATUS_INFO,
    )


def start_conversion():
    global is_converting
    if not selected_source or is_converting or is_loading:
        return

    included_cols = []
    rename_map = {}  # orig_col -> new_name
    conversions = {}
    seen_final_names = set()

    rows_frame.save_options()
    for row in column_rows:
        if not row.keep:
            continue

        col = row.col
        raw_type = row.data_type.strip()
        if not raw_type or raw_type.startswith("---"):
            messagebox.showwarning(
                "Missing Data Type",
                f"Please select a valid Data Type for column '{col}'. Blank data types are not allowed.",
            )
            return

        new_name = row.rename.strip()
        final_name = new_name if new_name else col
        if final_name in seen_final_names:
            messagebox.showwarning(
                "Duplicate Column Name",
                f"Multiple kept columns resolve to '{final_name}'.\nPlease give each column a unique name.",
            )
            return
        seen_final_names.add(final_name)

        included_cols.append(col)
        if new_name and new_name != col:
            rename_map[col] = new_name
        try:
            conversions[col] = parse_column_conversion(raw_type, row.options.get(column_options_kind(raw_type), ""))
        except (ValueError, TypeError) as exc:
            messagebox.showwarning("Invalid Column Settings", f"{final_name}: {exc}")
            return

    if not included_cols:
        messagebox.showwarning("No Columns Selected", "Check at least one column to include in the Parquet file.")
        return

    try:
        parquet_path = get_output_parquet_path(selected_source, output_name_entry.get())
    except ValueError as exc:
        messagebox.showwarning("Invalid Output Name", str(exc))
        return
    if os.path.exists(parquet_path):
        overwrite = messagebox.askyesno(
            "Overwrite Existing File?",
            f"'{os.path.basename(parquet_path)}' already exists.\nDo you want to overwrite it?",
        )
        if not overwrite:
            return

    use_pyarrow_engine = use_pyarrow_engine_var.get()
    delimiter_choice = delimiter_var.get()
    engine_text = "PyArrow batches" if use_pyarrow_engine else "pandas batches"

    is_converting = True
    cancel_event.clear()
    _set_source_controls("disabled")
    set_controls_state("disabled")
    _set_cancel_state(True)

    progress_bar.stop()
    progress_bar.configure(mode="determinate")
    progress_bar.set(0)
    status_label.configure(text=f"Streaming source ({engine_text})...", text_color=STATUS_INFO)

    threading.Thread(
        target=convert_to_parquet_streaming,
        args=(
            selected_source,
            parquet_path,
            included_cols,
            rename_map,
            conversions,
            use_pyarrow_engine,
            delimiter_choice,
            cancel_event,
            partial(root.after, 0, update_progress_ui),
            partial(root.after, 0, finish_ui),
        ),
        kwargs={
            "sample": sampled_df,
            "expected_columns": [row.col for row in column_rows],
            "confirm_changes": confirm_output_changes,
        },
        daemon=True,
    ).start()


def _set_cancel_state(active):
    cancel_btn.configure(
        state="normal" if active else "disabled",
        fg_color=CANCEL_ACTIVE_BG if active else BG_DISABLED,
        hover_color=CANCEL_ACTIVE_HOVER if active else BG_DISABLED,
        border_color="#dc2626" if active else BORDER_DISABLED,
        text_color="#ffffff" if active else TEXT_MUTED,
    )


def request_cancel():
    cancel_event.set()
    _set_cancel_state(False)
    status_label.configure(text="Cancelling after current chunk...", text_color=STATUS_ERR)


def on_window_close():
    if is_converting:
        confirm = messagebox.askyesno(
            "Conversion In Progress",
            "A conversion is currently running. Closing now will cancel it and discard the temporary output.\n\nExit anyway?",
        )
        if not confirm:
            return
        cancel_event.set()
        root.after(150, _wait_and_destroy)
        return
    root.destroy()


def _wait_and_destroy():
    if is_converting:
        root.after(100, _wait_and_destroy)
    else:
        root.destroy()


def finish_ui(message, is_error=False):
    global is_converting
    is_converting = False
    if not root.winfo_exists():
        return

    _set_source_controls("normal")
    set_controls_state("normal")
    _set_cancel_state(False)

    progress_bar.stop()
    progress_bar.configure(mode="determinate")
    progress_bar.set(0.0 if is_error else 1.0)
    status_label.configure(text=message, text_color=STATUS_ERR if is_error else STATUS_OK)
    if is_error and message != "Conversion cancelled.":
        messagebox.showerror("Conversion Failed", message)


def confirm_output_changes(changes):
    reply = SimpleQueue()

    def ask():
        if cancel_event.is_set():
            reply.put(False)
            return
        status_label.configure(text="Review value changes before saving.", text_color=STATUS_INFO)
        affected = [f"{name} ({count:,} values)" for name, count in list(changes.items())[:10]]
        if len(changes) > len(affected):
            affected.append(f"and {len(changes) - len(affected):,} more columns")
        message = (
            "The selected types may change formatting or precision in these columns. "
            "For example, integer columns cannot store leading zeros.\n\n"
            + "\n".join(affected)
            + "\n\nTo preserve CSV text, cancel and choose string[pyarrow] for those columns. Save anyway?"
        )
        reply.put(messagebox.askyesno("Confirm Value Changes", message))

    root.after(0, ask)
    while not cancel_event.is_set():
        try:
            return reply.get(timeout=0.1)
        except Empty:
            pass
    return False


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

root.title("CSV / Archive / Folder to Parquet")
root.geometry("1120x580")
root.minsize(980, 440)
root.resizable(True, True)
root.configure(fg_color=BG_WINDOW)
root.protocol("WM_DELETE_WINDOW", on_window_close)

if HAS_DND:
    root.drop_target_register(DND_FILES)
    root.dnd_bind("<<Drop>>", on_drop)

# Top bar: Upload File + Select Folder + PyArrow Engine Toggle
top_frame = ctk.CTkFrame(root, fg_color="transparent")
top_frame.pack(fill="x", padx=20, pady=(14, 8))

upload_btn = ctk.CTkButton(
    top_frame,
    text="Upload File",
    font=("Segoe UI", 12, "bold"),
    width=105,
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

folder_btn = ctk.CTkButton(
    top_frame,
    text="Select Folder",
    font=("Segoe UI", 12, "bold"),
    width=112,
    height=30,
    corner_radius=6,
    border_width=1,
    fg_color=BG_BUTTON,
    hover_color=BG_BUTTON_HOVER,
    border_color=BORDER_INPUT,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    command=upload_folder,
)
folder_btn.pack(side="left", padx=(6, 0))

use_pyarrow_engine_var = ctk.BooleanVar(value=False)
pyarrow_engine_toggle = ctk.CTkCheckBox(
    top_frame,
    text="Use PyArrow batches",
    variable=use_pyarrow_engine_var,
    font=("Segoe UI", 12, "bold"),
    height=24,
    checkbox_width=18,
    checkbox_height=18,
    corner_radius=4,
    border_width=2,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
)
pyarrow_engine_toggle.pack(side="right")

prompt_hint = (
    "Drag & drop or select a CSV, Parquet, XLSX, archive, or folder"
    if HAS_DND
    else "Select a CSV, Parquet, XLSX, archive, or folder"
)
file_label = ctk.CTkLabel(
    top_frame,
    text=prompt_hint,
    font=("Segoe UI", 12),
    text_color=TEXT_SECONDARY,
    anchor="w",
)
file_label.pack(side="left", padx=12, fill="x", expand=True)

# Bulk action & delimiter toolbar
toolbar_frame = ctk.CTkFrame(root, fg_color="transparent")
toolbar_frame.pack(fill="x", padx=20, pady=(0, 6))

select_all_btn = ctk.CTkButton(
    toolbar_frame,
    text="Select All",
    font=("Segoe UI", 11),
    width=90,
    height=26,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    hover_color=BG_BUTTON_HOVER,
    border_color=BORDER_DISABLED,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    state="disabled",
    command=lambda: set_all_keep(True),
)
select_all_btn.pack(side="left", padx=(0, 6))

deselect_all_btn = ctk.CTkButton(
    toolbar_frame,
    text="Deselect All",
    font=("Segoe UI", 11),
    width=96,
    height=26,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    hover_color=BG_BUTTON_HOVER,
    border_color=BORDER_DISABLED,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    state="disabled",
    command=lambda: set_all_keep(False),
)
deselect_all_btn.pack(side="left", padx=(0, 14))

suggest_btn = ctk.CTkButton(
    toolbar_frame,
    text="Auto-Suggest Narrow Types",
    font=("Segoe UI", 11, "bold"),
    width=180,
    height=26,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    hover_color=BG_BUTTON_HOVER,
    border_color=BORDER_DISABLED,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    state="disabled",
    command=suggest_types,
)
suggest_btn.pack(side="left")

ctk.CTkLabel(
    toolbar_frame, text="Scan rows", font=("Segoe UI", 11), text_color=TEXT_PRIMARY,
).pack(side="left", padx=(12, 6))

suggestion_scan_var = ctk.StringVar(value="1,000")
suggestion_scan_menu = ctk.CTkOptionMenu(
    toolbar_frame,
    variable=suggestion_scan_var,
    values=list(SUGGESTION_SCAN_LIMITS),
    font=("Segoe UI", 11),
    dropdown_font=("Segoe UI", 11),
    width=110,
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
    dynamic_resizing=False,
    state="disabled",
)
suggestion_scan_menu.pack(side="left")

delimiter_var = ctk.StringVar(value="Auto")
delimiter_combo = ctk.CTkOptionMenu(
    toolbar_frame,
    variable=delimiter_var,
    values=DELIMITER_OPTIONS,
    font=("Segoe UI", 11),
    dropdown_font=("Segoe UI", 11),
    width=125,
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
    dynamic_resizing=False,
    command=on_delimiter_change,
)
delimiter_combo.pack(side="right")

ctk.CTkLabel(
    toolbar_frame,
    text="Delimiter:",
    font=("Segoe UI", 11, "bold"),
    text_color=TEXT_PRIMARY,
).pack(side="right", padx=(12, 6))

# Column search bar
search_frame = ctk.CTkFrame(root, fg_color="transparent")
search_frame.pack(fill="x", padx=20, pady=(0, 6))

ctk.CTkLabel(
    search_frame,
    text="Filter columns:",
    font=("Segoe UI", 11, "bold"),
    text_color=TEXT_PRIMARY,
).pack(side="left", padx=(0, 6))

search_var = ctk.StringVar()
search_var.trace_add("write", filter_column_rows)
search_entry = ctk.CTkEntry(
    search_frame,
    textvariable=search_var,
    font=("Segoe UI", 12),
    width=230,
    height=26,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    border_color=BORDER_DISABLED,
    text_color=TEXT_MUTED,
    state="disabled",
)
search_entry.pack(side="left")
search_entry.bind("<Escape>", lambda e: clear_search())

clear_search_btn = ctk.CTkButton(
    search_frame,
    text="Clear",
    font=("Segoe UI", 11),
    width=62,
    height=26,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    hover_color=BG_BUTTON_HOVER,
    border_color=BORDER_DISABLED,
    text_color=TEXT_PRIMARY,
    text_color_disabled=TEXT_MUTED,
    state="disabled",
    command=clear_search,
)
clear_search_btn.pack(side="left", padx=(6, 0))

search_count_label = ctk.CTkLabel(
    search_frame,
    text="",
    font=("Segoe UI", 11),
    text_color=TEXT_SECONDARY,
)
search_count_label.pack(side="left", padx=10)

# Scrollable column table
table_container = ctk.CTkFrame(
    root,
    fg_color=BG_CARD,
    border_width=1,
    border_color=BORDER_SUBTLE,
    corner_radius=8,
)
table_container.pack(fill="both", expand=True, padx=20, pady=4)

class ColumnTable(ctk.CTkFrame):
    """Keep the full scroll range while creating controls only near the viewport."""

    def __init__(self, master):
        super().__init__(master, fg_color=BG_CARD, corner_radius=6)
        self.state = "disabled"
        self.rows = []
        self.views = {}
        self.spare_views = []
        self._navigation_order = ()
        self._draw_job = None
        self._refreshing = False
        self._scale = self._apply_widget_scaling(1)
        self._region = None
        self._header_size = None
        self._content_width = COLUMN_STARTS[-1]

        self.canvas = tk.Canvas(self, bg=BG_CARD, highlightthickness=0, bd=0, xscrollincrement=1, yscrollincrement=1)
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=6)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.vertical = ctk.CTkScrollbar(
            self, orientation="vertical", command=self.canvas.yview, fg_color=BG_CARD,
            button_color="#4a4e54", button_hover_color="#5e646c",
        )
        self.vertical.grid(row=0, column=1, sticky="ns", pady=6)
        self.horizontal = ctk.CTkScrollbar(
            self, orientation="horizontal", command=self.canvas.xview, fg_color=BG_CARD,
            button_color="#4a4e54", button_hover_color="#5e646c",
        )
        self.horizontal.grid(row=1, column=0, sticky="ew", padx=6)
        self.horizontal.grid_remove()
        self.canvas.configure(xscrollcommand=self._on_xscroll, yscrollcommand=self._on_yscroll)
        self.canvas.bind("<Configure>", self._on_resize)

        header = tk.Frame(self.canvas, bg=BG_CARD)
        self.header_window = self.canvas.create_window(0, 0, window=header, anchor="nw", state="hidden")
        for col, (text, width) in enumerate(COLUMN_LAYOUT):
            label = ctk.CTkLabel(
                header, text=text, width=width, height=24, font=("Segoe UI", 12, "bold"),
                text_color=TEXT_PRIMARY, anchor="center" if col < 2 else "w",
            )
            label.place(x=_cell_left(col, width), rely=0.5, anchor="w")

    def px(self, value):
        return round(self._apply_widget_scaling(value))

    def set_rows(self, rows, *, reset_scroll):
        self.rows = list(rows)
        self.update_scrollregion()
        if reset_scroll:
            self.canvas.yview_moveto(0)

    def set_state(self, state):
        if self.state != state:
            self.state = state
            self.refresh_visible()

    def save_options(self):
        for view in self.views.values():
            view.save_options()

    def refresh_visible(self):
        self._refreshing = True
        try:
            for view in self.views.values():
                view.refresh()
        finally:
            self._refreshing = False
            self.schedule_draw()

    def _on_xscroll(self, first, last):
        needs_scrollbar = float(first) > 0 or float(last) < 1
        if needs_scrollbar:
            self.horizontal.set(first, last)
            if not self.horizontal.winfo_manager():
                self.horizontal.grid()
        elif self.horizontal.winfo_manager():
            self.horizontal.grid_remove()

    def _on_yscroll(self, first, last):
        self.vertical.set(first, last)
        self.schedule_draw()

    def _on_resize(self, _event):
        scale = self._apply_widget_scaling(1)
        if scale != self._scale:
            self._scale = scale
            for view in (*self.views.values(), *self.spare_views):
                view.place_labels()
        self._layout()

    def update_scrollregion(self):
        self._content_width = COLUMN_STARTS[-1]
        if any(column_options_kind(row.data_type) is not None for row in self.rows):
            self._content_width += OPTION_WIDTH + 12
        self._layout()

    def _layout(self):
        header_height = self.px(HEADER_HEIGHT) if column_rows else 0
        width = max(self.px(self._content_width), self.canvas.winfo_width())
        height = max(header_height + len(self.rows) * self.px(ROW_HEIGHT), self.canvas.winfo_height())
        region = (0, 0, width, height)
        if region != self._region:
            self._region = region
            self.canvas.configure(scrollregion=region)
        if (width, header_height) != self._header_size:
            self._header_size = (width, header_height)
            self.canvas.itemconfigure(
                self.header_window, width=width, height=header_height, state="normal" if header_height else "hidden",
            )
        self.schedule_draw()

    def reveal(self, column, width):
        canvas = self.canvas
        left = self.px(_cell_left(column, width))
        right = left + self.px(width)
        current = canvas.canvasx(0)
        margin = self.px(6)
        if left < current:
            offset = left - margin
        elif right > current + canvas.winfo_width():
            offset = right + margin - canvas.winfo_width()
        else:
            return
        canvas.xview_moveto(offset / self._region[2])

    def schedule_draw(self):
        if self._draw_job is None and not self._refreshing:
            self._draw_job = self.canvas.after_idle(self._draw_visible)

    def _visible_rows(self):
        height = max(1, self.px(ROW_HEIGHT))
        top = self.canvas.canvasy(0) - self.px(HEADER_HEIGHT)
        first = max(0, int(top // height) - 1)
        last = min(len(self.rows), int((top + self.canvas.winfo_height()) // height) + 2)
        return {self.rows[index]: index for index in range(first, last)}

    def _draw_visible(self):
        try:
            if self._refreshing or self._region is None:
                return
            visible = self._visible_rows()
            # Commit an order edit before recycling an entry that is leaving the viewport.
            for row in self.views.keys() - visible.keys():
                self.views[row].commit_order()
            visible = self._visible_rows()

            for row in self.views.keys() - visible.keys():
                view = self.views.pop(row)
                view.detach()
                self.spare_views.append(view)

            for row in visible:
                if row not in self.views:
                    if self.spare_views:
                        view = self.spare_views.pop()
                        view.attach(row)
                    elif self.state == "normal":
                        view = ColumnRowView(self, row)
                    else:
                        continue
                    self.views[row] = view
                else:
                    view = self.views[row]
                    if view.position != row.position:
                        view._reset_order()

            # Map the batch after construction so CustomTkinter's idle redraws
            # do not repeatedly lay out partially constructed rows.
            width = self._region[2]
            height = self.px(ROW_HEIGHT)
            navigation = []
            for row, index in visible.items():
                view = self.views.get(row)
                if view is None:
                    continue
                y = self.px(HEADER_HEIGHT) + index * height
                if self.canvas.coords(view.window) != [0.0, float(y)]:
                    self.canvas.coords(view.window, 0, y)
                if (self.canvas.itemcget(view.window, "state") != "normal"
                    or self.canvas.itemcget(view.window, "width") != str(width)
                    or self.canvas.itemcget(view.window, "height") != str(height)):
                    self.canvas.itemconfigure(view.window, width=width, height=height, state="normal")
                navigation.append(view.frame)
            if tuple(navigation) != self._navigation_order:
                for frame in navigation:
                    frame.lift()
                self._navigation_order = tuple(navigation)
        finally:
            self._draw_job = None


rows_frame = ColumnTable(table_container)
rows_frame.pack(fill="both", expand=True, padx=4, pady=4)


def _on_column_table_wheel(event):
    canvas = rows_frame.canvas
    if event.widget is not canvas and not str(event.widget).startswith(f"{canvas}."):
        return
    if event.num in (4, 5):
        step = -20 if event.num == 4 else 20
    elif root.tk.call("tk", "windowingsystem") == "win32":
        step = -int(event.delta / 6)
    else:
        step = -event.delta
    scroll = canvas.xview_scroll if event.state & 1 else canvas.yview_scroll
    scroll(step, "units")
    return "break"


for _wheel_event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
    root.bind_all(_wheel_event, _on_column_table_wheel, add="+")

# Bottom action bar + progress bar
bottom_frame = ctk.CTkFrame(root, fg_color="transparent")
bottom_frame.pack(fill="x", padx=20, pady=(10, 16))

action_row = ctk.CTkFrame(bottom_frame, fg_color="transparent")
action_row.pack(fill="x")

convert_btn = ctk.CTkButton(
    action_row,
    text="Convert to Parquet",
    font=("Segoe UI", 12, "bold"),
    fg_color=ACCENT_BLUE_DISABLED,
    hover_color=ACCENT_BLUE_HOVER,
    text_color="#ffffff",
    text_color_disabled="#8a96a3",
    width=155,
    height=32,
    corner_radius=6,
    state="disabled",
    command=start_conversion,
)
convert_btn.pack(side="left")

output_name_entry = ctk.CTkEntry(
    action_row,
    placeholder_text="Output file name",
    placeholder_text_color=TEXT_SECONDARY,
    font=("Segoe UI", 12),
    width=230,
    height=32,
    corner_radius=6,
    border_width=1,
    fg_color=BG_DISABLED,
    border_color=BORDER_DISABLED,
    text_color=TEXT_MUTED,
    state="disabled",
)
output_name_entry.pack(side="left", padx=(8, 0))

cancel_btn = ctk.CTkButton(
    action_row,
    text="Cancel",
    font=("Segoe UI", 12),
    width=84,
    height=32,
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
cancel_btn.pack(side="right", padx=(8, 0))

status_label = ctk.CTkLabel(
    action_row,
    text="",
    font=("Segoe UI", 12),
    text_color=TEXT_SECONDARY,
    anchor="w",
)
status_label.pack(side="left", padx=12, fill="x", expand=True)

progress_bar = ctk.CTkProgressBar(
    bottom_frame,
    orientation="horizontal",
    mode="determinate",
    height=10,
    corner_radius=5,
    fg_color=BG_SURFACE,
    progress_color=ACCENT_BLUE,
)
progress_bar.set(0)
progress_bar.pack(fill="x", pady=(10, 0))


def _maximize_on_first_map(event):
    if event.widget is root:
        root.unbind("<Map>", startup_map_binding)
        if root.tk.call("tk", "windowingsystem") == "x11":
            root.attributes("-zoomed", True)
        else:
            root.state("zoomed")


startup_map_binding = root.bind("<Map>", _maximize_on_first_map, add="+")
