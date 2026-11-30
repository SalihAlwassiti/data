from functools import partial
import os
from queue import Empty, SimpleQueue
import threading
from time import perf_counter
from tkinter import filedialog, messagebox

import customtkinter as ctk

if __package__:
    from .column_types import BEST_DATA_TYPES, column_options_kind, infer_column_type, parse_column_conversion
    from .data_sources import ARCHIVE_EXTENSIONS, DATA_EXTENSIONS
    from .parquet_conversion import convert_to_parquet_streaming, get_output_parquet_path
    from .tabular_reader import inspect_source, suggest_float_types
else:
    from column_types import BEST_DATA_TYPES, column_options_kind, infer_column_type, parse_column_conversion
    from data_sources import ARCHIVE_EXTENSIONS, DATA_EXTENSIONS
    from parquet_conversion import convert_to_parquet_streaming, get_output_parquet_path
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

selected_source = None
sampled_df = None
row_widget_refs = []  # Ordered list of row dicts (single source of truth for order & controls)
cancel_event = threading.Event()
is_converting = False
is_loading = False
filter_job = None
row_state_job = None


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


def _set_row_edit_state(row, state):
    _set_entry_state(row["rename_entry"], state)
    if row["type_combo"].cget("state") != state:
        row["type_combo"].configure(state=state)
    if row["option_entry"] is not None:
        _set_entry_state(row["option_entry"], state)


def _set_row_keep_visuals(row, keep_state):
    row["col_label"].configure(text_color=TEXT_PRIMARY if keep_state else TEXT_MUTED)
    row["sample_label"].configure(text_color=TEXT_SECONDARY if keep_state else TEXT_DISABLED_DIM)
    _set_row_edit_state(row, "normal" if keep_state else "disabled")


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
            for col in cols:
                series = sample[col] if sample is not None else None
                details.append((col, format_sample_preview(series), infer_column_type(series)))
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
            run_ui_batches(_show_source(source_path, *data))

    threading.Thread(target=read_source, daemon=True).start()
    root.after(20, finish_inspection)


def _show_source(source_path, column_details, sample, resolved_delim, is_folder):
    global selected_source, sampled_df, row_state_job

    row_state_job = None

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
    yield from build_column_rows(column_details)
    _finish_loading(update_rows=False)
    status = f"Loaded {len(column_details)} columns"
    if resolved_delim is not None:
        delim_display = "\\t" if resolved_delim == "\t" else resolved_delim
        status += f" (delimiter: '{delim_display}')"
    status_label.configure(text=f"{status}.", text_color=TEXT_SECONDARY)


def _set_source_controls(state):
    _set_button_state(upload_btn, state)
    _set_button_state(folder_btn, state)
    delimiter_combo.configure(state=state)
    pyarrow_engine_toggle.configure(state=state)


def _finish_loading(*, update_rows=True):
    global is_loading
    is_loading = False
    _set_source_controls("normal")
    set_controls_state("normal" if selected_source else "disabled", update_rows=update_rows)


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


def set_controls_state(state, *, update_rows=True):
    """Enable or disable both toolbar controls and every per-row widget."""
    global row_state_job
    if state == "normal":
        convert_btn.configure(state="normal", fg_color=ACCENT_BLUE)
    else:
        convert_btn.configure(state="disabled", fg_color=ACCENT_BLUE_DISABLED)

    _set_button_state(select_all_btn, state)
    _set_button_state(deselect_all_btn, state)
    _set_button_state(suggest_btn, state)
    suggestion_scan_menu.configure(state=state)
    _set_entry_state(search_entry, state)
    _set_button_state(clear_search_btn, state)
    coerce_invalid_toggle.configure(state=state)

    row_state_job = job = object()
    if not update_rows:
        return

    def update_row_controls():
        for row in row_widget_refs:
            if row["keep_chk"].cget("state") == state:
                continue
            row["keep_chk"].configure(state=state)
            _set_entry_state(row["order_entry"], state)
            if state == "normal":
                _set_row_keep_visuals(row, row["keep_var"].get())
            else:
                _set_row_edit_state(row, "disabled")
            yield

    run_ui_batches(update_row_controls(), lambda: row_state_job is job)


def set_all_keep(keep_state):
    if is_converting or is_loading:
        return
    for row in row_widget_refs:
        if row["keep_var"].get() != keep_state:
            row["keep_var"].set(keep_state)
            _set_row_keep_visuals(row, keep_state)


def suggest_types():
    """Check numeric candidates against the input before applying the suggestions."""
    global is_loading
    if not selected_source or is_converting or is_loading:
        return

    suggestions = {
        row["col"]: row["suggestion"].narrow_type or row["suggestion"].data_type
        for row in row_widget_refs
    }
    numeric = {name: dtype for name, dtype in suggestions.items() if dtype.startswith(("int", "uint", "float"))}

    def apply(updates):
        for row in row_widget_refs:
            name = row["col"]
            _set_column_type(row, updates.get(name, suggestions[name]))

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
    if not query:
        return True
    new_name = row["rename_entry"].get().strip().lower()
    sample_text = row["sample_text"].lower()
    return query in row["col"].lower() or (new_name and query in new_name) or (sample_text and query in sample_text)


def commit_row_order(row):
    """Insert the edited row at its requested 1-based position in the full schema."""
    if is_converting or is_loading:
        return
    previous = row["position"]
    try:
        requested = int(row["order_var"].get().strip())
    except ValueError:
        requested = previous
    if not 1 <= requested <= len(row_widget_refs):
        requested = previous

    if requested != previous:
        row_widget_refs.insert(requested - 1, row_widget_refs.pop(previous - 1))
        start, stop = sorted((requested, previous))
        for position in range(start, stop + 1):
            moved = row_widget_refs[position - 1]
            moved["position"] = position
            moved["order_var"].set(str(position))
        render_visible_rows(reset_scroll=False)
    elif row["order_var"].get() != str(previous):
        row["order_var"].set(str(previous))


def _return_order(row):
    commit_row_order(row)
    return "break"


def _place_column_row(row, grid_row):
    if row["grid_row"] == grid_row:
        return
    row["grid_row"] = grid_row
    if grid_row is None:
        row["frame"].grid_remove()
    else:
        row["frame"].grid(row=grid_row, column=0, sticky="ew")


def render_visible_rows(reset_scroll=True):
    """Move or hide only the rows whose positions changed."""
    global filter_job
    if filter_job is not None:
        root.after_cancel(filter_job)
        filter_job = None
    if not row_widget_refs:
        search_count_label.configure(text="")
        return

    query = search_var.get().strip().lower()
    visible_rows = []
    for row in row_widget_refs:
        if _row_matches_query(row, query):
            visible_rows.append(row)
        else:
            _place_column_row(row, None)

    total_visible = len(visible_rows)
    for idx, row in enumerate(visible_rows):
        _place_column_row(row, idx + 1)

    total_count = len(row_widget_refs)
    if query:
        search_count_label.configure(text=f"Showing {total_visible} of {total_count} columns")
    else:
        search_count_label.configure(text=f"{total_count} columns")
    rows_frame.refresh_width()
    if reset_scroll:
        rows_frame._parent_canvas.yview_moveto(0)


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


def _column_row_frame():
    frame = ctk.CTkFrame(rows_frame, fg_color="transparent")
    for column, (_, width) in enumerate(COLUMN_LAYOUT):
        pad = 8 if column < 2 else 12
        frame.grid_columnconfigure(column, minsize=round(frame._apply_widget_scaling(width + pad)))
    frame.grid_columnconfigure(len(COLUMN_LAYOUT) + 1, weight=1)
    return frame


def _grid_cell(widget, column, *, header=False):
    widget.grid(
        row=0, column=column, padx=4 if column < 2 else 6,
        pady=(2, 6) if header else 3, sticky="" if column < 2 else "w",
    )


def _preview_entry(frame, width, **kwargs):
    entry = ctk.CTkEntry(
        frame, width=width, height=24, font=("Consolas", 11),
        corner_radius=5, border_width=1, fg_color=BG_INPUT, border_color=BORDER_INPUT,
        text_color=TEXT_PRIMARY, **kwargs,
    )
    entry.bind("<FocusIn>", lambda _event: rows_frame.reveal(entry))
    return entry


def _set_column_type(row, data_type):
    combo = row["type_combo"]
    if data_type not in BEST_DATA_TYPES or data_type.startswith("---"):
        combo.set(row["data_type"])
        return
    if combo.get() != data_type:
        combo.set(data_type)
    row["data_type"] = data_type

    kind = column_options_kind(data_type)
    previous_kind = row["option_kind"]
    if kind == previous_kind:
        return
    entry = row["option_entry"]
    if previous_kind is not None:
        row["options"][previous_kind] = entry.get()
    row["option_kind"] = kind
    if kind is None:
        entry.grid_remove()
    else:
        placeholder = OPTION_PLACEHOLDERS[kind]
        if entry is None:
            entry = _preview_entry(
                row["frame"], OPTION_WIDTH, placeholder_text=placeholder, placeholder_text_color=TEXT_SECONDARY,
            )
            row["option_entry"] = entry
        else:
            _set_entry_state(entry, "normal")
            entry.delete(0, "end")
            entry.configure(placeholder_text=placeholder)
        if row["options"].get(kind):
            entry.insert(0, row["options"][kind])
        _grid_cell(entry, len(COLUMN_LAYOUT))
        _set_entry_state(entry, "normal" if row["keep_var"].get() and not is_converting else "disabled")
    rows_frame.refresh_width()
    if kind is not None and not is_loading:
        rows_frame.reveal(entry)


def build_column_rows(column_details):
    row_widget_refs.clear()
    for widget in rows_frame.winfo_children():
        widget.destroy()
        yield

    rows_frame.grid_columnconfigure(0, weight=1)
    header = _column_row_frame()
    header.grid(row=0, column=0, sticky="ew")
    for column, (label, width) in enumerate(COLUMN_LAYOUT):
        widget = ctk.CTkLabel(
            header, text=label, width=width, height=24,
            font=("Segoe UI", 12, "bold"), text_color=TEXT_PRIMARY,
            anchor="center" if column < 2 else "w",
        )
        _grid_cell(widget, column, header=True)

    for position, (column, sample_text, suggestion) in enumerate(column_details, start=1):
        frame = _column_row_frame()
        keep_var = ctk.BooleanVar(value=True)
        order_var = ctk.StringVar(value=str(position))
        row = {
            "frame": frame,
            "col": column,
            "keep_var": keep_var,
            "sample_text": sample_text,
            "suggestion": suggestion,
            "data_type": suggestion.data_type,
            "position": position,
            "order_var": order_var,
            "grid_row": None,
            "option_kind": None,
            "option_entry": None,
            "options": {column_options_kind(suggestion.data_type): suggestion.options} if suggestion.options else {},
        }

        def toggle_keep(row=row):
            if not is_converting:
                _set_row_keep_visuals(row, row["keep_var"].get())

        order_entry = _preview_entry(frame, COLUMN_LAYOUT[0][1], textvariable=order_var, justify="center")
        order_entry.bind("<Return>", lambda _event, row=row: _return_order(row))
        order_entry.bind("<FocusOut>", lambda _event, row=row: commit_row_order(row))
        keep_chk = ctk.CTkCheckBox(
            frame, text="", variable=keep_var, width=24, height=24,
            checkbox_width=18, checkbox_height=18, corner_radius=4, border_width=2, command=toggle_keep,
        )
        short_column = (column[:20] + "\u2026") if len(column) > 21 else column
        col_label = ctk.CTkLabel(
            frame, text=short_column, width=COLUMN_LAYOUT[2][1], height=24,
            font=("Segoe UI", 12), anchor="w", text_color=TEXT_PRIMARY,
        )
        sample_label = ctk.CTkLabel(
            frame, text=sample_text, width=COLUMN_LAYOUT[3][1], height=24,
            font=("Consolas", 11), anchor="w", text_color=TEXT_SECONDARY,
        )
        type_combo = DataTypeMenu(
            frame, values=[""], width=COLUMN_LAYOUT[4][1], height=24,
            font=("Consolas", 11), dropdown_font=("Consolas", 11),
            corner_radius=5, fg_color=BG_INPUT, button_color=BG_BUTTON, button_hover_color=BG_BUTTON_HOVER,
            dropdown_fg_color=MENU_BG, dropdown_hover_color=ACCENT_BLUE, dropdown_text_color=TEXT_PRIMARY,
            text_color=TEXT_PRIMARY, text_color_disabled=TEXT_DISABLED_DIM, dynamic_resizing=False,
            command=lambda chosen, row=row: _set_column_type(row, chosen),
        )
        rename_entry = _preview_entry(frame, COLUMN_LAYOUT[5][1])

        row.update(
            order_entry=order_entry, keep_chk=keep_chk, col_label=col_label, sample_label=sample_label,
            type_combo=type_combo, rename_entry=rename_entry,
        )
        for grid_col, widget in enumerate((order_entry, keep_chk, col_label, sample_label, type_combo, rename_entry)):
            _grid_cell(widget, grid_col)
        _set_column_type(row, suggestion.data_type)

        row_widget_refs.append(row)
        _place_column_row(row, position)
        yield

    render_visible_rows(reset_scroll=True)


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

    for row in row_widget_refs:
        if not row["keep_var"].get():
            continue

        col = row["col"]
        raw_type = row["type_combo"].get().strip()
        if not raw_type or raw_type.startswith("---"):
            messagebox.showwarning(
                "Missing Data Type",
                f"Please select a valid Data Type for column '{col}'. Blank data types are not allowed.",
            )
            return

        new_name = row["rename_entry"].get().strip()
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
        option_entry = row["option_entry"] if row["option_kind"] is not None else None
        try:
            conversions[col] = parse_column_conversion(raw_type, option_entry.get() if option_entry else "")
        except (ValueError, TypeError) as exc:
            messagebox.showwarning("Invalid Column Settings", f"{final_name}: {exc}")
            return

    if not included_cols:
        messagebox.showwarning("No Columns Selected", "Check at least one column to include in the Parquet file.")
        return

    parquet_path = get_output_parquet_path(selected_source)
    if os.path.exists(parquet_path):
        overwrite = messagebox.askyesno(
            "Overwrite Existing File?",
            f"'{os.path.basename(parquet_path)}' already exists.\nDo you want to overwrite it?",
        )
        if not overwrite:
            return

    use_pyarrow_engine = use_pyarrow_engine_var.get()
    delimiter_choice = delimiter_var.get()
    engine_text = "PyArrow engine" if use_pyarrow_engine else "pandas C engine"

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
        kwargs={"coerce_invalid": coerce_invalid_var.get(), "sample": sampled_df},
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


def finish_ui(message, is_error=False, null_counts=None):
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
    elif not is_error and null_counts is not None:
        show_null_summary(null_counts)


def show_null_summary(null_counts):
    affected = [f"{name}: {count:,}" for name, count in null_counts.items() if count]
    if not affected:
        messagebox.showinfo("Invalid Values Converted to Null", "No new null values were added.")
        return

    summary = f"New null values added: {sum(null_counts.values()):,}\n\n" + "\n".join(affected)
    if len(affected) < 16:
        messagebox.showinfo("Invalid Values Converted to Null", summary)
        return

    window = ctk.CTkToplevel(root)
    window.title("Invalid Values Converted to Null")
    window.geometry("470x400")
    window.transient(root)
    report = ctk.CTkTextbox(window, wrap="word")
    report.pack(fill="both", expand=True, padx=12, pady=12)
    report.insert("1.0", summary)
    report.configure(state="disabled")
    ctk.CTkButton(window, text="Close", command=window.destroy).pack(pady=(0, 12))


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
    text="Use PyArrow engine",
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

coerce_invalid_var = ctk.BooleanVar(value=False)
coerce_invalid_toggle = ctk.CTkCheckBox(
    search_frame, text="Convert invalid values to null", variable=coerce_invalid_var,
    font=("Segoe UI", 11), height=24, checkbox_width=18, checkbox_height=18, corner_radius=4,
    border_width=2, text_color=TEXT_PRIMARY, text_color_disabled=TEXT_MUTED, state="disabled",
)
coerce_invalid_toggle.pack(side="right")

# Scrollable column table
table_container = ctk.CTkFrame(
    root,
    fg_color=BG_CARD,
    border_width=1,
    border_color=BORDER_SUBTLE,
    corner_radius=8,
)
table_container.pack(fill="both", expand=True, padx=20, pady=4)

class ColumnTable(ctk.CTkScrollableFrame):
    """Keep the optional rightmost fields reachable at narrow window sizes."""

    def __init__(self, master):
        super().__init__(
            master, fg_color=BG_CARD, corner_radius=6, scrollbar_fg_color=BG_CARD,
            scrollbar_button_color="#4a4e54", scrollbar_button_hover_color="#5e646c",
        )
        self._resize_job = None
        self._horizontal_visible = False
        self._horizontal = ctk.CTkScrollbar(
            self._parent_frame, orientation="horizontal", command=self._parent_canvas.xview,
            fg_color=BG_CARD, button_color="#4a4e54", button_hover_color="#5e646c",
        )
        self._parent_canvas.configure(xscrollcommand=self._update_horizontal_scrollbar)

    def _update_horizontal_scrollbar(self, first, last):
        visible = float(first) > 0 or float(last) < 1
        if visible:
            self._horizontal.set(first, last)
        if visible != self._horizontal_visible:
            self._horizontal_visible = visible
            if visible:
                self._horizontal.grid(row=2, column=0, sticky="ew", padx=6)
            else:
                self._horizontal.grid_remove()

    def _fit_frame_dimensions_to_canvas(self, event=None):
        canvas = self._parent_canvas
        width = max(canvas.winfo_width(), self.winfo_reqwidth())
        if canvas.itemcget(self._create_window_id, "width") != str(width):
            canvas.itemconfigure(self._create_window_id, width=width)

    def refresh_width(self):
        if self._resize_job is None:
            self._resize_job = self.after_idle(self._refresh_width)

    def _refresh_width(self):
        self._resize_job = None
        self._fit_frame_dimensions_to_canvas()

    def reveal(self, widget):
        def scroll_to_widget():
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return
            canvas = self._parent_canvas
            left = widget.winfo_rootx() - canvas.winfo_rootx()
            right = left + widget.winfo_width()
            if left < 0 or right > canvas.winfo_width():
                margin = 6
                offset = left - margin if left < 0 else right - canvas.winfo_width() + margin
                canvas.xview_moveto((canvas.canvasx(0) + offset) / self.winfo_width())

        self.after_idle(scroll_to_widget)


rows_frame = ColumnTable(table_container)
rows_frame.pack(fill="both", expand=True, padx=4, pady=4)


def _on_rules_linux_wheel(event):
    if rows_frame.check_if_master_is_canvas(event.widget):
        if rows_frame._parent_canvas.yview() != (0.0, 1.0):
            step = -20 if event.num == 4 else 20
            rows_frame._parent_canvas.yview("scroll", step, "units")
        return "break"


root.bind_all("<Button-4>", _on_rules_linux_wheel, add="+")
root.bind_all("<Button-5>", _on_rules_linux_wheel, add="+")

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
cancel_btn.pack(side="left", padx=(8, 0))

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
