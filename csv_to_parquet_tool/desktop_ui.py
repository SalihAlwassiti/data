from functools import partial
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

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


selected_source = None
sampled_df = None
row_widget_refs = []  # Ordered list of row dicts (single source of truth for order & controls)
cancel_event = threading.Event()
is_converting = False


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
    global selected_source, sampled_df
    if is_converting:
        return
    if not os.path.exists(source_path):
        messagebox.showerror("Not Found", f"Path does not exist:\n{source_path}")
        return

    try:
        cols, sample, resolved_delim = inspect_first_csv(source_path, delimiter_var.get())
    except Exception as e:
        messagebox.showerror("Read Error", f"Could not read source:\n{e}")
        return

    if not cols:
        messagebox.showerror("No CSVs Found", "No valid CSV files were found in the selected file or folder.")
        return

    selected_source = source_path
    sampled_df = sample
    display_name = os.path.basename(os.path.normpath(source_path))
    if os.path.isdir(source_path):
        display_name = f"[Folder] {display_name}"

    delim_display = "\\t" if resolved_delim == "\t" else resolved_delim
    file_label.config(text=display_name, fg="#111111")
    status_label.config(
        text=f"Loaded {len(cols)} columns (delimiter: '{delim_display}').",
        fg="#555555",
    )
    progress_bar.stop()
    progress_bar.config(mode="determinate", value=0)

    search_var.set("")
    build_column_rows(cols)
    set_controls_state("normal")


def on_delimiter_change(event=None):
    if selected_source and not is_converting:
        load_source(selected_source)


def on_drop(event):
    if is_converting or str(upload_btn["state"]) == "disabled":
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


def set_controls_state(state):
    """Enable or disable both toolbar controls and every per-row widget."""
    convert_btn.config(state=state)
    select_all_btn.config(state=state)
    deselect_all_btn.config(state=state)
    suggest_btn.config(state=state)
    search_entry.config(state=state)
    clear_search_btn.config(state=state)

    if state == "disabled":
        for row in row_widget_refs:
            row["up_btn"].config(state="disabled")
            row["down_btn"].config(state="disabled")
            row["keep_chk"].config(state="disabled")
            row["rename_entry"].config(state="disabled")
            row["type_combo"].config(state="disabled")
    else:
        for row in row_widget_refs:
            row["keep_chk"].config(state="normal")
            if row["keep_var"].get():
                row["rename_entry"].config(state="normal")
                row["type_combo"].config(state="readonly")
            else:
                row["rename_entry"].config(state="disabled")
                row["type_combo"].config(state="disabled")
        render_visible_rows(reset_scroll=False)


def set_all_keep(keep_state):
    if is_converting:
        return
    for row in row_widget_refs:
        row["keep_var"].set(keep_state)
        if keep_state:
            row["col_label"].config(fg="#111111")
            row["sample_label"].config(fg="#555555")
            row["rename_entry"].config(state="normal")
            row["type_combo"].config(state="readonly")
        else:
            row["col_label"].config(fg="#999999")
            row["sample_label"].config(fg="#b0b0b0")
            row["rename_entry"].config(state="disabled")
            row["type_combo"].config(state="disabled")


def suggest_types():
    """Explicit user action: infer compact narrow widths (uint8, int16, category) from the sample."""
    if sampled_df is None or is_converting:
        return
    for row in row_widget_refs:
        col = row["col"]
        if col in sampled_df.columns:
            suggested = infer_optimal_pyarrow_type(sampled_df[col], allow_narrow=True)
            row["last_valid_type"] = suggested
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
    if is_converting:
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


def render_visible_rows(reset_scroll=True):
    """Grid visible rows in their current order without destroying widget state."""
    if not row_widget_refs:
        search_count_label.config(text="")
        return

    query = search_var.get().strip().lower()
    visible_rows = []

    for row in row_widget_refs:
        if _row_matches_query(row, query):
            visible_rows.append(row)
        else:
            row["order_frame"].grid_remove()
            row["keep_chk"].grid_remove()
            row["col_label"].grid_remove()
            row["sample_label"].grid_remove()
            row["rename_entry"].grid_remove()
            row["type_combo"].grid_remove()

    total_visible = len(visible_rows)
    for idx, row in enumerate(visible_rows):
        grid_r = idx + 1
        row["order_frame"].grid(row=grid_r, column=0, padx=(2, 4), pady=2)
        row["keep_chk"].grid(row=grid_r, column=1, padx=(2, 4), pady=3)
        row["col_label"].grid(row=grid_r, column=2, padx=6, pady=3, sticky="w")
        row["sample_label"].grid(row=grid_r, column=3, padx=6, pady=3, sticky="w")
        row["rename_entry"].grid(row=grid_r, column=4, padx=6, pady=3, sticky="w")
        row["type_combo"].grid(row=grid_r, column=5, padx=6, pady=3, sticky="w")

        if is_converting:
            row["up_btn"].config(state="disabled")
            row["down_btn"].config(state="disabled")
        else:
            row["up_btn"].config(state="disabled" if idx == 0 else "normal")
            row["down_btn"].config(state="disabled" if idx == total_visible - 1 else "normal")

    total_count = len(row_widget_refs)
    if query:
        search_count_label.config(text=f"Showing {total_visible} of {total_count} columns")
    else:
        search_count_label.config(text=f"{total_count} columns")

    rows_frame.update_idletasks()
    canvas.configure(scrollregion=canvas.bbox("all"))
    if reset_scroll:
        canvas.yview_moveto(0)


def filter_column_rows(*args):
    render_visible_rows(reset_scroll=True)


def build_column_rows(columns):
    for widget in rows_frame.winfo_children():
        widget.destroy()
    row_widget_refs.clear()

    tk.Label(rows_frame, text="Order", font=("Segoe UI", 9, "bold"), width=6, anchor="center").grid(
        row=0, column=0, padx=(2, 4), pady=(0, 6)
    )
    tk.Label(rows_frame, text="Keep", font=("Segoe UI", 9, "bold"), width=5, anchor="center").grid(
        row=0, column=1, padx=(2, 4), pady=(0, 6)
    )
    tk.Label(rows_frame, text="Column", font=("Segoe UI", 9, "bold"), width=20, anchor="w").grid(
        row=0, column=2, padx=6, pady=(0, 6), sticky="w"
    )
    tk.Label(rows_frame, text="Sample Values", font=("Segoe UI", 9, "bold"), width=30, anchor="w").grid(
        row=0, column=3, padx=6, pady=(0, 6), sticky="w"
    )
    tk.Label(rows_frame, text="New Name (blank = keep)", font=("Segoe UI", 9, "bold"), width=21, anchor="w").grid(
        row=0, column=4, padx=6, pady=(0, 6), sticky="w"
    )
    tk.Label(rows_frame, text="Data Type", font=("Segoe UI", 9, "bold"), width=23, anchor="w").grid(
        row=0, column=5, padx=6, pady=(0, 6), sticky="w"
    )

    for col in columns:
        keep_var = tk.BooleanVar(value=True)
        sample_series = sampled_df[col] if (sampled_df is not None and col in sampled_df.columns) else None
        sample_text = format_sample_preview(sample_series)
        initial_type = infer_optimal_pyarrow_type(sample_series, allow_narrow=False)

        row_item = {
            "col": col,
            "keep_var": keep_var,
            "sample_text": sample_text,
            "last_valid_type": initial_type,
        }

        order_frame = tk.Frame(rows_frame)
        up_btn = tk.Button(
            order_frame,
            text="▲",
            font=("Segoe UI", 7),
            width=2,
            padx=0,
            pady=0,
            command=lambda r=row_item: move_row(r, -1),
        )
        up_btn.pack(side="left", padx=(0, 1))

        down_btn = tk.Button(
            order_frame,
            text="▼",
            font=("Segoe UI", 7),
            width=2,
            padx=0,
            pady=0,
            command=lambda r=row_item: move_row(r, 1),
        )
        down_btn.pack(side="left")

        col_label = tk.Label(rows_frame, text=col, font=("Segoe UI", 9), width=20, anchor="w", fg="#111111")

        sample_label = tk.Label(
            rows_frame,
            text=sample_text,
            font=("Consolas", 8),
            width=34,
            anchor="w",
            fg="#555555",
        )

        rename_entry = tk.Entry(rows_frame, font=("Consolas", 9), width=21)

        type_combo = ttk.Combobox(
            rows_frame,
            values=BEST_DATA_TYPES,
            font=("Consolas", 9),
            width=22,
            state="readonly",
        )
        type_combo.set(initial_type)

        def on_combo_select(event, r=row_item, cb=type_combo):
            chosen = cb.get().strip()
            if not chosen or chosen.startswith("---"):
                cb.set(r["last_valid_type"])
            else:
                r["last_valid_type"] = chosen

        type_combo.bind("<<ComboboxSelected>>", on_combo_select)

        def on_toggle(
            var=keep_var,
            lbl=col_label,
            s_lbl=sample_label,
            r_ent=rename_entry,
            t_cb=type_combo,
        ):
            if is_converting:
                return
            if var.get():
                lbl.config(fg="#111111")
                s_lbl.config(fg="#555555")
                r_ent.config(state="normal")
                t_cb.config(state="readonly")
            else:
                lbl.config(fg="#999999")
                s_lbl.config(fg="#b0b0b0")
                r_ent.config(state="disabled")
                t_cb.config(state="disabled")

        keep_chk = tk.Checkbutton(rows_frame, variable=keep_var, command=on_toggle)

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

    render_visible_rows(reset_scroll=True)


def update_progress_ui(files_done, rows_done, pct):
    progress_bar["value"] = pct
    status_label.config(
        text=f"Streaming: {files_done:,} CSV(s) ({rows_done:,} rows) — {pct:.1f}%",
        fg="#1f6aa5",
    )


def start_conversion():
    global is_converting
    if not selected_source or is_converting:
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
    upload_btn.config(state="disabled")
    folder_btn.config(state="disabled")
    delimiter_combo.config(state="disabled")
    pyarrow_engine_toggle.config(state="disabled")
    set_controls_state("disabled")
    cancel_btn.config(state="normal")

    progress_bar.stop()
    progress_bar.config(mode="determinate", value=0)
    status_label.config(text=f"Streaming source ({engine_text})...", fg="#1f6aa5")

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
    cancel_btn.config(state="disabled")
    status_label.config(text="Cancelling after current chunk...", fg="#c0392b")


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

    upload_btn.config(state="normal")
    folder_btn.config(state="normal")
    delimiter_combo.config(state="normal")
    pyarrow_engine_toggle.config(state="normal")
    set_controls_state("normal")
    cancel_btn.config(state="disabled")

    progress_bar.stop()
    progress_bar.config(mode="determinate", value=0 if is_error else 100)
    status_label.config(text=message, fg="#c0392b" if is_error else "#27ae60")
    if is_error and message != "Conversion cancelled.":
        messagebox.showerror("Conversion Failed", message)


# --- Desktop Window ---
root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
root.title("CSV / Archive / Folder to Parquet")
root.geometry("1120x580")
root.minsize(980, 440)
root.resizable(True, True)
root.protocol("WM_DELETE_WINDOW", on_window_close)

if HAS_DND:
    root.drop_target_register(DND_FILES)
    root.dnd_bind("<<Drop>>", on_drop)

# Top bar: Upload File + Select Folder + PyArrow Engine Toggle
top_frame = tk.Frame(root)
top_frame.pack(fill="x", padx=20, pady=(16, 8))

upload_btn = tk.Button(top_frame, text="Upload File", font=("Segoe UI", 10, "bold"), width=12, command=upload_file)
upload_btn.pack(side="left")

folder_btn = tk.Button(top_frame, text="Select Folder", font=("Segoe UI", 10, "bold"), width=13, command=upload_folder)
folder_btn.pack(side="left", padx=(6, 0))

use_pyarrow_engine_var = tk.BooleanVar(value=False)
pyarrow_engine_toggle = tk.Checkbutton(
    top_frame,
    text="Use PyArrow engine",
    variable=use_pyarrow_engine_var,
    font=("Segoe UI", 9, "bold"),
)
pyarrow_engine_toggle.pack(side="right")

prompt_hint = (
    "Drag & drop or select a .csv, .tar.gz, .zip, or folder"
    if HAS_DND
    else "Select a .csv, .tar.gz, .zip, or folder"
)
file_label = tk.Label(
    top_frame,
    text=prompt_hint,
    font=("Segoe UI", 10),
    fg="#555555",
)
file_label.pack(side="left", padx=12)

# Bulk action & delimiter toolbar
toolbar_frame = tk.Frame(root)
toolbar_frame.pack(fill="x", padx=20, pady=(0, 6))

select_all_btn = tk.Button(
    toolbar_frame, text="Select All", font=("Segoe UI", 8), state="disabled", command=lambda: set_all_keep(True)
)
select_all_btn.pack(side="left", padx=(0, 6))

deselect_all_btn = tk.Button(
    toolbar_frame, text="Deselect All", font=("Segoe UI", 8), state="disabled", command=lambda: set_all_keep(False)
)
deselect_all_btn.pack(side="left", padx=(0, 14))

suggest_btn = tk.Button(
    toolbar_frame, text="Auto-Suggest Narrow Types", font=("Segoe UI", 8, "bold"), state="disabled", command=suggest_types
)
suggest_btn.pack(side="left")

delimiter_var = tk.StringVar(value="Auto")
delimiter_combo = ttk.Combobox(
    toolbar_frame,
    textvariable=delimiter_var,
    values=DELIMITER_OPTIONS,
    font=("Segoe UI", 8),
    width=13,
)
delimiter_combo.pack(side="right")
delimiter_combo.bind("<<ComboboxSelected>>", on_delimiter_change)

tk.Label(toolbar_frame, text="Delimiter:", font=("Segoe UI", 8, "bold")).pack(side="right", padx=(12, 4))

# Column search bar
search_frame = tk.Frame(root)
search_frame.pack(fill="x", padx=20, pady=(0, 6))

tk.Label(search_frame, text="Filter columns:", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 6))

search_var = tk.StringVar()
search_var.trace_add("write", filter_column_rows)
search_entry = tk.Entry(search_frame, textvariable=search_var, font=("Segoe UI", 9), width=30, state="disabled")
search_entry.pack(side="left")
search_entry.bind("<Escape>", lambda e: clear_search())

clear_search_btn = tk.Button(
    search_frame, text="Clear", font=("Segoe UI", 8), state="disabled", command=clear_search
)
clear_search_btn.pack(side="left", padx=(6, 0))

search_count_label = tk.Label(search_frame, text="", font=("Segoe UI", 8), fg="#666666")
search_count_label.pack(side="left", padx=10)

# Scrollable column table
table_container = tk.Frame(root, bd=1, relief="sunken")
table_container.pack(fill="both", expand=True, padx=20, pady=4)

canvas = tk.Canvas(table_container, highlightthickness=0)
scrollbar = ttk.Scrollbar(table_container, orient="vertical", command=canvas.yview)
rows_frame = tk.Frame(canvas)

rows_frame.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
canvas.create_window((0, 0), window=rows_frame, anchor="nw")
canvas.configure(yscrollcommand=scrollbar.set)

canvas.pack(side="left", fill="both", expand=True, padx=8, pady=8)
scrollbar.pack(side="right", fill="y")


def _on_mousewheel(event):
    if event.num == 4:
        canvas.yview_scroll(-1, "units")
    elif event.num == 5:
        canvas.yview_scroll(1, "units")
    else:
        step = -1 if event.delta > 0 else 1
        canvas.yview_scroll(step, "units")


def _bind_mousewheel(event):
    root.bind_all("<MouseWheel>", _on_mousewheel)
    root.bind_all("<Button-4>", _on_mousewheel)
    root.bind_all("<Button-5>", _on_mousewheel)


def _unbind_mousewheel(event):
    root.unbind_all("<MouseWheel>")
    root.unbind_all("<Button-4>")
    root.unbind_all("<Button-5>")


canvas.bind("<Enter>", _bind_mousewheel)
canvas.bind("<Leave>", _unbind_mousewheel)

# Bottom action bar + progress bar
bottom_frame = tk.Frame(root)
bottom_frame.pack(fill="x", padx=20, pady=(10, 16))

action_row = tk.Frame(bottom_frame)
action_row.pack(fill="x")

convert_btn = tk.Button(
    action_row,
    text="Convert to Parquet",
    font=("Segoe UI", 10, "bold"),
    width=18,
    state="disabled",
    command=start_conversion,
)
convert_btn.pack(side="left")

cancel_btn = tk.Button(
    action_row,
    text="Cancel",
    font=("Segoe UI", 9),
    width=10,
    state="disabled",
    command=request_cancel,
)
cancel_btn.pack(side="left", padx=(8, 0))

status_label = tk.Label(action_row, text="", font=("Segoe UI", 9))
status_label.pack(side="left", padx=12)

progress_bar = ttk.Progressbar(bottom_frame, orient="horizontal", mode="determinate", maximum=100)
progress_bar.pack(fill="x", pady=(10, 0))
