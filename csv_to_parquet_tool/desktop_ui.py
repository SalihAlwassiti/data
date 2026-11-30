from functools import partial
import os
from queue import Empty, SimpleQueue
import threading
from time import perf_counter
from tkinter import filedialog, messagebox

import customtkinter as ctk

if __package__:
    from .column_types import BEST_DATA_TYPES, infer_optimal_pyarrow_type
    from .csv_preview import inspect_first_csv
    from .parquet_conversion import convert_to_parquet_streaming, get_output_parquet_path
else:
    from column_types import BEST_DATA_TYPES, infer_optimal_pyarrow_type
    from csv_preview import inspect_first_csv
    from parquet_conversion import convert_to_parquet_streaming, get_output_parquet_path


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


def _set_row_keep_visuals(row, keep_state, allow_edit=True):
    if keep_state:
        row["col_label"].configure(text_color=TEXT_PRIMARY)
        row["sample_label"].configure(text_color=TEXT_SECONDARY)
        if allow_edit:
            _set_entry_state(row["rename_entry"], "normal")
            row["type_combo"].configure(state="normal")
        else:
            _set_entry_state(row["rename_entry"], "disabled")
            row["type_combo"].configure(state="disabled")
    else:
        row["col_label"].configure(text_color=TEXT_MUTED)
        row["sample_label"].configure(text_color=TEXT_DISABLED_DIM)
        _set_entry_state(row["rename_entry"], "disabled")
        row["type_combo"].configure(state="disabled")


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
    delimiter_choice = delimiter_var.get()
    previous_status = (status_label.cget("text"), status_label.cget("text_color"))
    is_loading = True
    _set_source_controls("disabled")
    set_controls_state("disabled")
    status_label.configure(text="Inspecting CSV source...", text_color=STATUS_INFO)
    result = SimpleQueue()

    def inspect_source():
        try:
            if not os.path.exists(source_path):
                result.put((None, ("Not Found", f"Path does not exist:\n{source_path}")))
                return
            cols, sample, resolved_delim = inspect_first_csv(source_path, delimiter_choice)
            if not cols:
                result.put((None, ("No CSVs Found", "No valid CSV files were found in the selected file or folder.")))
                return
            details = []
            for col in cols:
                series = sample[col] if sample is not None else None
                details.append((col, format_sample_preview(series), infer_optimal_pyarrow_type(series)))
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

    threading.Thread(target=inspect_source, daemon=True).start()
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
    delim_display = "\\t" if resolved_delim == "\t" else resolved_delim
    status_label.configure(
        text=f"Loaded {len(column_details)} columns (delimiter: '{delim_display}').",
        text_color=TEXT_SECONDARY,
    )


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
    if selected_source and not is_converting:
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
        title="Select a CSV, TAR.GZ, or ZIP file",
        filetypes=[
            ("Supported Data Files", "*.csv *.tar.gz *.tgz *.zip"),
            ("CSV Files", "*.csv"),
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
    _set_entry_state(search_entry, state)
    _set_button_state(clear_search_btn, state)

    row_state_job = job = object()
    if not update_rows:
        return

    def update_row_controls():
        for row in row_widget_refs:
            if row["keep_chk"].cget("state") == state:
                continue
            row["keep_chk"].configure(state=state)
            if state == "normal":
                _set_row_keep_visuals(row, row["keep_var"].get())
            else:
                _set_button_state(row["up_btn"], "disabled")
                _set_button_state(row["down_btn"], "disabled")
                _set_entry_state(row["rename_entry"], "disabled")
                row["type_combo"].configure(state="disabled")
            yield
        if state == "normal":
            render_visible_rows(reset_scroll=False)

    run_ui_batches(update_row_controls(), lambda: row_state_job is job)


def set_all_keep(keep_state):
    if is_converting or is_loading:
        return
    for row in row_widget_refs:
        if row["keep_var"].get() != keep_state:
            row["keep_var"].set(keep_state)
            _set_row_keep_visuals(row, keep_state)


def suggest_types():
    """Explicit user action: infer compact narrow widths (uint8, int16, category) from the sample."""
    if sampled_df is None or is_converting or is_loading:
        return
    for row in row_widget_refs:
        col = row["col"]
        if col in sampled_df.columns:
            suggested = infer_optimal_pyarrow_type(sampled_df[col], allow_narrow=True)
            row["last_valid_type"] = suggested
            if row["type_combo"].get() != suggested:
                row["type_combo"].set(suggested)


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


def move_row(target_row, direction):
    """Move a column up (-1) or down (+1) in the output schema order."""
    if is_converting or is_loading:
        return
    query = search_var.get().strip().lower()
    visible_rows = [r for r in row_widget_refs if _row_matches_query(r, query)]
    if target_row not in visible_rows:
        return

    vis_idx = visible_rows.index(target_row)
    swap_vis_idx = vis_idx + direction
    if not (0 <= swap_vis_idx < len(visible_rows)):
        return

    idx_a = row_widget_refs.index(visible_rows[vis_idx])
    idx_b = row_widget_refs.index(visible_rows[swap_vis_idx])
    row_widget_refs[idx_a], row_widget_refs[idx_b] = row_widget_refs[idx_b], row_widget_refs[idx_a]

    render_visible_rows(reset_scroll=False)


def _place_column_row(row, grid_row):
    if row["grid_row"] == grid_row:
        return
    row["grid_row"] = grid_row
    if grid_row is None:
        for key in ("order_frame", "keep_chk", "col_label", "sample_label", "rename_entry", "type_combo"):
            row[key].grid_remove()
        return
    row["order_frame"].grid(row=grid_row, column=0, padx=(4, 4), pady=2)
    row["keep_chk"].grid(row=grid_row, column=1, padx=(4, 4), pady=3)
    row["col_label"].grid(row=grid_row, column=2, padx=6, pady=3, sticky="w")
    row["sample_label"].grid(row=grid_row, column=3, padx=6, pady=3, sticky="ew")
    row["rename_entry"].grid(row=grid_row, column=4, padx=6, pady=3, sticky="w")
    row["type_combo"].grid(row=grid_row, column=5, padx=6, pady=3, sticky="w")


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
        _set_button_state(row["up_btn"], "disabled" if is_converting or idx == 0 else "normal")
        _set_button_state(row["down_btn"], "disabled" if is_converting or idx == total_visible - 1 else "normal")

    total_count = len(row_widget_refs)
    if query:
        search_count_label.configure(text=f"Showing {total_visible} of {total_count} columns")
    else:
        search_count_label.configure(text=f"{total_count} columns")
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


def build_column_rows(column_details):
    row_widget_refs.clear()
    for widget in rows_frame.winfo_children():
        widget.destroy()
        yield

    rows_frame.grid_columnconfigure(3, weight=1)

    ctk.CTkLabel(
        rows_frame, text="Order", font=("Segoe UI", 12, "bold"), text_color=TEXT_PRIMARY, width=54, height=24, anchor="center"
    ).grid(row=0, column=0, padx=(4, 4), pady=(2, 6))
    ctk.CTkLabel(
        rows_frame, text="Keep", font=("Segoe UI", 12, "bold"), text_color=TEXT_PRIMARY, width=42, height=24, anchor="center"
    ).grid(row=0, column=1, padx=(4, 4), pady=(2, 6))
    ctk.CTkLabel(
        rows_frame, text="Column", font=("Segoe UI", 12, "bold"), text_color=TEXT_PRIMARY, width=155, height=24, anchor="w"
    ).grid(row=0, column=2, padx=6, pady=(2, 6), sticky="w")
    ctk.CTkLabel(
        rows_frame, text="Sample Values", font=("Segoe UI", 12, "bold"), text_color=TEXT_PRIMARY, width=215, height=24, anchor="w"
    ).grid(row=0, column=3, padx=6, pady=(2, 6), sticky="ew")
    ctk.CTkLabel(
        rows_frame,
        text="New Name (blank = keep)",
        font=("Segoe UI", 12, "bold"),
        text_color=TEXT_PRIMARY,
        width=165,
        height=24,
        anchor="w",
    ).grid(row=0, column=4, padx=6, pady=(2, 6), sticky="w")
    ctk.CTkLabel(
        rows_frame, text="Data Type", font=("Segoe UI", 12, "bold"), text_color=TEXT_PRIMARY, width=190, height=24, anchor="w"
    ).grid(row=0, column=5, padx=6, pady=(2, 6), sticky="w")

    for index, (col, sample_text, initial_type) in enumerate(column_details, start=1):
        keep_var = ctk.BooleanVar(value=True)

        row_item = {
            "col": col,
            "keep_var": keep_var,
            "sample_text": sample_text,
            "last_valid_type": initial_type,
            "grid_row": None,
        }

        order_frame = ctk.CTkFrame(rows_frame, fg_color="transparent")
        up_btn = ctk.CTkButton(
            order_frame,
            text="▲",
            font=("Segoe UI", 10),
            width=24,
            height=22,
            corner_radius=4,
            border_width=1,
            fg_color=BG_BUTTON,
            hover_color=BG_BUTTON_HOVER,
            border_color=BORDER_INPUT,
            text_color=TEXT_PRIMARY,
            text_color_disabled=TEXT_DISABLED_DIM,
            command=lambda r=row_item: move_row(r, -1),
        )
        up_btn.pack(side="left", padx=(0, 2))

        down_btn = ctk.CTkButton(
            order_frame,
            text="▼",
            font=("Segoe UI", 10),
            width=24,
            height=22,
            corner_radius=4,
            border_width=1,
            fg_color=BG_BUTTON,
            hover_color=BG_BUTTON_HOVER,
            border_color=BORDER_INPUT,
            text_color=TEXT_PRIMARY,
            text_color_disabled=TEXT_DISABLED_DIM,
            command=lambda r=row_item: move_row(r, 1),
        )
        down_btn.pack(side="left")

        short_col = (col[:20] + "…") if len(col) > 21 else col
        col_label = ctk.CTkLabel(
            rows_frame,
            text=short_col,
            font=("Segoe UI", 12),
            width=155,
            height=24,
            anchor="w",
            text_color=TEXT_PRIMARY,
        )

        sample_label = ctk.CTkLabel(
            rows_frame,
            text=sample_text,
            font=("Consolas", 11),
            width=215,
            height=24,
            anchor="w",
            text_color=TEXT_SECONDARY,
        )

        rename_entry = ctk.CTkEntry(
            rows_frame,
            font=("Consolas", 11),
            width=165,
            height=24,
            corner_radius=5,
            border_width=1,
            fg_color=BG_INPUT,
            border_color=BORDER_INPUT,
            text_color=TEXT_PRIMARY,
        )

        type_combo = DataTypeMenu(
            rows_frame,
            values=[""],
            font=("Consolas", 11),
            dropdown_font=("Consolas", 11),
            width=190,
            height=24,
            corner_radius=5,
            fg_color=BG_INPUT,
            button_color=BG_BUTTON,
            button_hover_color=BG_BUTTON_HOVER,
            dropdown_fg_color=MENU_BG,
            dropdown_hover_color=ACCENT_BLUE,
            dropdown_text_color=TEXT_PRIMARY,
            text_color=TEXT_PRIMARY,
            text_color_disabled=TEXT_DISABLED_DIM,
            dynamic_resizing=False,
        )
        type_combo.set(initial_type)

        def on_combo_select(chosen, r=row_item, cb=type_combo):
            chosen_clean = str(chosen).strip()
            if not chosen_clean or chosen_clean.startswith("---"):
                cb.set(r["last_valid_type"])
            else:
                r["last_valid_type"] = chosen_clean

        type_combo.configure(command=on_combo_select)

        def on_toggle(r=row_item):
            if is_converting:
                return
            _set_row_keep_visuals(r, r["keep_var"].get(), allow_edit=True)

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
            command=on_toggle,
        )

        row_item.update(
            {
                "order_frame": order_frame,
                "up_btn": up_btn,
                "down_btn": down_btn,
                "keep_chk": keep_chk,
                "col_label": col_label,
                "sample_label": sample_label,
                "rename_entry": rename_entry,
                "type_combo": type_combo,
            }
        )
        row_widget_refs.append(row_item)
        _place_column_row(row_item, index)
        yield

    render_visible_rows(reset_scroll=True)


def update_progress_ui(files_done, rows_done, pct):
    progress_bar.set(max(0.0, min(1.0, pct / 100.0)))
    status_label.configure(
        text=f"Streaming: {files_done:,} CSV(s) ({rows_done:,} rows) — {pct:.1f}%",
        text_color=STATUS_INFO,
    )


def start_conversion():
    global is_converting
    if not selected_source or is_converting or is_loading:
        return

    included_cols = []
    rename_map = {}  # orig_col -> new_name
    conversions = {}  # orig_col -> raw_type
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
        conversions[col] = raw_type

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
        try:
            with open(parquet_path, "ab"):
                pass
        except OSError as lock_err:
            messagebox.showerror(
                "File Locked",
                f"Cannot write to '{os.path.basename(parquet_path)}' because it is locked or in use:\n{lock_err}",
            )
            return

    use_pyarrow_engine = use_pyarrow_engine_var.get()
    delimiter_choice = delimiter_var.get()
    engine_text = "PyArrow engine" if use_pyarrow_engine else "pandas C engine"

    is_converting = True
    cancel_event.clear()
    _set_button_state(upload_btn, "disabled")
    _set_button_state(folder_btn, "disabled")
    delimiter_combo.configure(state="disabled")
    pyarrow_engine_toggle.configure(state="disabled")
    set_controls_state("disabled")
    cancel_btn.configure(
        state="normal",
        fg_color=CANCEL_ACTIVE_BG,
        hover_color=CANCEL_ACTIVE_HOVER,
        border_color="#dc2626",
        text_color="#ffffff",
    )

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
        daemon=True,
    ).start()


def request_cancel():
    cancel_event.set()
    cancel_btn.configure(
        state="disabled",
        fg_color=BG_DISABLED,
        hover_color=BG_DISABLED,
        border_color=BORDER_DISABLED,
        text_color=TEXT_MUTED,
    )
    status_label.configure(text="Cancelling after current chunk...", text_color=STATUS_ERR)


def on_window_close():
    if is_converting:
        confirm = messagebox.askyesno(
            "Conversion In Progress",
            "A conversion is currently running. Closing now will cancel it and delete the incomplete Parquet file.\n\nExit anyway?",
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

    _set_button_state(upload_btn, "normal")
    _set_button_state(folder_btn, "normal")
    delimiter_combo.configure(state="normal")
    pyarrow_engine_toggle.configure(state="normal")
    set_controls_state("normal")
    cancel_btn.configure(
        state="disabled",
        fg_color=BG_DISABLED,
        hover_color=BG_DISABLED,
        border_color=BORDER_DISABLED,
        text_color=TEXT_MUTED,
    )

    progress_bar.stop()
    progress_bar.configure(mode="determinate")
    progress_bar.set(0.0 if is_error else 1.0)
    status_label.configure(text=message, text_color=STATUS_ERR if is_error else STATUS_OK)
    if is_error and message != "Conversion cancelled.":
        messagebox.showerror("Conversion Failed", message)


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
    "Drag & drop or select a .csv, .tar.gz, .zip, or folder"
    if HAS_DND
    else "Select a .csv, .tar.gz, .zip, or folder"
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
