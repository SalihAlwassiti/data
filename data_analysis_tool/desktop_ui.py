from bisect import bisect_right
import io
from pathlib import Path
from queue import Empty, SimpleQueue
import threading
from time import perf_counter
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

import customtkinter as ctk

from data_cleaning_tool.display_formatting import format_duration, format_preview_cell
from data_cleaning_tool.preview_table import PreviewGrid

from . import analysis
from .filter_order import FilterLogic, combine, map_filter_order, parse_filter_order, render_filter_order
from .reporting import display_value, make_section, render_chart, write_report


try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    HAS_DND = True
except ImportError:
    HAS_DND = False


# Dark Mode Palette (aligned with csv_to_parquet_tool and data_cleaning_tool)
BG_WINDOW = "#242424"
BG_CARD = "#2b2b2b"
BG_SURFACE = "#1b1d1f"
BG_HEADER = "#232528"
BG_HEADER_CELL = "#2b2d30"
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

SCROLLBAR_BTN = "#4a4e54"
SCROLLBAR_HOVER = "#5e646c"

PREVIEW_WHEEL_PIXELS = 180
DATASETS = [
    ("Data files", "*.parquet *.csv *.tsv *.csv.gz *.tsv.gz"),
    ("Parquet", "*.parquet"),
    ("Delimited text", "*.csv *.tsv *.csv.gz *.tsv.gz"),
]
TAB_NAMES = ("Data", "Profile", "Aggregations", "Distribution", "Correlation", "Report")
FILTER_PILL_BG = "#26262A"
FILTER_PILL_BORDER = "#38383E"
FILTER_PILL_HOVER = "#323238"
FILTER_COLUMN_TEXT = "#F4F4F5"
FILTER_OPERATOR_TEXT = "#A1A1AA"
FILTER_VALUE_TEXT = "#FFFFFF"
FILTER_FONT = ("Segoe UI", 12)


def _configure_changed(widget, **options):
    changes = {key: value for key, value in options.items() if widget.cget(key) != value}
    if changes:
        widget.configure(**changes)


def _cycle_sort_order(sort_order, name):
    order = dict(sort_order)
    current = order.get(name)
    if current == "DESC":
        del order[name]
    else:
        order[name] = "DESC" if current == "ASC" else "ASC"
    return tuple(order.items())


def _set_button_state(button, state, *, primary=False, active=False):
    enabled = state == "normal"
    if primary:
        _configure_changed(
            button,
            state="normal" if enabled else "disabled",
            fg_color=ACCENT_BLUE if enabled else ACCENT_BLUE_DISABLED,
            hover_color=ACCENT_BLUE_HOVER if enabled else ACCENT_BLUE_DISABLED,
            text_color="#ffffff" if enabled else "#8a96a3",
        )
        return
    if active and enabled:
        _configure_changed(
            button,
            state="normal",
            fg_color=ACTIVE_RULE_BG,
            hover_color=ACTIVE_RULE_HOVER,
            border_color=ACTIVE_RULE_BORDER,
            text_color=TEXT_PRIMARY,
        )
        return
    _configure_changed(
        button,
        state="normal" if enabled else "disabled",
        fg_color=BG_BUTTON if enabled else BG_DISABLED,
        hover_color=BG_BUTTON_HOVER if enabled else BG_DISABLED,
        border_color=BORDER_INPUT if enabled else BORDER_DISABLED,
        text_color=TEXT_PRIMARY if enabled else TEXT_MUTED,
    )


def _set_entry_state(entry, state):
    enabled = state == "normal"
    _configure_changed(
        entry,
        state="normal" if enabled else "disabled",
        fg_color=BG_INPUT if enabled else BG_DISABLED,
        border_color=BORDER_INPUT if enabled else BORDER_DISABLED,
        text_color=TEXT_PRIMARY if enabled else TEXT_MUTED,
    )


def _set_option_menu_state(menu, state):
    enabled = state == "normal"
    _configure_changed(
        menu,
        state="normal" if enabled else "disabled",
        fg_color=BG_INPUT if enabled else BG_DISABLED,
        button_color=BG_BUTTON if enabled else BG_DISABLED,
        button_hover_color=BG_BUTTON_HOVER if enabled else BG_DISABLED,
    )


def _set_cancel_state(button, active):
    _configure_changed(
        button,
        state="normal" if active else "disabled",
        fg_color=CANCEL_ACTIVE_BG if active else BG_DISABLED,
        hover_color=CANCEL_ACTIVE_HOVER if active else BG_DISABLED,
        border_color="#dc2626" if active else BORDER_DISABLED,
        text_color="#ffffff" if active else TEXT_MUTED,
    )


def _create_option_menu(master, variable, values, width, command=None, *, height=26, state="disabled"):
    enabled = state == "normal"
    return ctk.CTkOptionMenu(
        master,
        variable=variable,
        values=list(values),
        width=width,
        height=height,
        corner_radius=6,
        fg_color=BG_INPUT if enabled else BG_DISABLED,
        button_color=BG_BUTTON if enabled else BG_DISABLED,
        button_hover_color=BG_BUTTON_HOVER if enabled else BG_DISABLED,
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


def _create_button(
    master, text, command, *, width=104, height=28, bold=False, primary=False, state="normal"
):
    font = ("Segoe UI", 12 if height >= 30 else 11, "bold" if (bold or primary) else "normal")
    if primary:
        enabled = state == "normal"
        return ctk.CTkButton(
            master,
            text=text,
            font=font,
            width=width,
            height=height,
            corner_radius=6,
            border_width=0,
            fg_color=ACCENT_BLUE if enabled else ACCENT_BLUE_DISABLED,
            hover_color=ACCENT_BLUE_HOVER if enabled else ACCENT_BLUE_DISABLED,
            text_color="#ffffff",
            text_color_disabled="#8a96a3",
            state=state,
            command=command,
        )
    enabled = state == "normal"
    return ctk.CTkButton(
        master,
        text=text,
        font=font,
        width=width,
        height=height,
        corner_radius=6,
        border_width=1,
        fg_color=BG_BUTTON if enabled else BG_DISABLED,
        hover_color=BG_BUTTON_HOVER if enabled else BG_DISABLED,
        border_color=BORDER_INPUT if enabled else BORDER_DISABLED,
        text_color=TEXT_PRIMARY,
        text_color_disabled=TEXT_MUTED,
        state=state,
        command=command,
    )


def _create_card(master):
    return ctk.CTkFrame(
        master,
        fg_color=BG_CARD,
        border_width=1,
        border_color=BORDER_SUBTLE,
        corner_radius=8,
    )


def _create_scrollbar(master, orientation, command, *, track_color=BG_CARD):
    return ctk.CTkScrollbar(
        master,
        orientation=orientation,
        command=command,
        fg_color=track_color,
        button_color=SCROLLBAR_BTN,
        button_hover_color=SCROLLBAR_HOVER,
    )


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
        if tooltip is None and message and widget.winfo_exists():
            tooltip = tk.Toplevel(widget)
            tooltip.wm_overrideredirect(True)
            tooltip.wm_geometry(f"+{widget.winfo_rootx() + 8}+{widget.winfo_rooty() + widget.winfo_height() + 2}")
            tk.Label(
                tooltip,
                text=message,
                justify="left",
                bg=BG_HEADER,
                fg=TEXT_PRIMARY,
                font=("Consolas", 10),
                padx=8,
                pady=5,
                relief="solid",
                borderwidth=1,
            ).pack()

    widget.bind("<Enter>", show, add="+")
    widget.bind("<Leave>", hide, add="+")
    widget.bind("<ButtonPress-1>", hide, add="+")
    widget.bind("<Unmap>", hide, add="+")
    widget.bind("<Destroy>", hide, add="+")


def _style_window(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Dark.TPanedwindow", background=BG_WINDOW)
    style.configure(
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


def _short_type(data_type):
    upper = str(data_type).upper()
    if upper.startswith("DECIMAL"):
        return "DECIMAL"
    if upper.startswith("TIMESTAMP"):
        return "TIMESTMP" if "TZ" not in upper else "TIMETZ"
    if len(upper) > 10:
        return upper[:9] + "…"
    return upper


class CellInspector(ctk.CTkToplevel):
    """Dark-mode modal/floating viewer for inspecting a full cell value."""

    def __init__(self, master, column_name, row_index, value):
        super().__init__(master)
        self.title(f"Cell Value — {column_name}")
        self.geometry("540x300")
        self.minsize(360, 220)
        self.configure(fg_color=BG_WINDOW)
        self.transient(master)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(
            header,
            text=column_name,
            font=("Segoe UI", 12, "bold"),
            text_color=TEXT_SECTION,
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            header,
            text=f"Row {row_index + 1:,}",
            font=("Segoe UI", 11),
            text_color=TEXT_SECONDARY,
        ).pack(side="right")

        textbox = ctk.CTkTextbox(
            self,
            font=("Consolas", 12),
            wrap="word",
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=6,
            scrollbar_button_color=SCROLLBAR_BTN,
            scrollbar_button_hover_color=SCROLLBAR_HOVER,
        )
        textbox.pack(fill="both", expand=True, padx=14, pady=(0, 10))
        formatted = display_value(value)
        textbox.insert("1.0", formatted)
        textbox.configure(state="disabled")

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=14, pady=(0, 12))
        raw_copy = "" if value is None else str(value)

        def copy_value():
            self.clipboard_clear()
            self.clipboard_append(raw_copy)
            copy_btn.configure(text="Copied ✓")
            self.after(1200, lambda: copy_btn.winfo_exists() and copy_btn.configure(text="Copy Value"))

        copy_btn = _create_button(footer, "Copy Value", copy_value, width=104, height=28)
        copy_btn.pack(side="left")
        _create_button(footer, "Close", self.destroy, width=84, height=28, primary=True).pack(side="right")
        self.bind("<Escape>", lambda _event: self.destroy())
        self.after(20, self.focus_set)


class ResultGrid(ctk.CTkFrame):
    """Data grid matching data_cleaning_tool's fast Canvas header and PreviewGrid."""

    def __init__(self, master, *, on_sort=None, on_quick_filter=None):
        super().__init__(master, fg_color=BG_CARD, corner_radius=6)
        self.row_font = tkfont.Font(self, family="Segoe UI", size=9)
        self.header_font = tkfont.Font(self, family="Segoe UI", size=9, weight="bold")
        self.type_font = tkfont.Font(self, family="Consolas", size=8)
        self.header_height = max(26, self.header_font.metrics("linespace") + 10)
        self.row_height = max(24, self.row_font.metrics("linespace") + 8)

        self.names = ()
        self.column_types = {}
        self.fallback_columns = set()
        self.edges = [0]
        self._tip_window = None
        self._tip_column = None
        self._inspector = None
        self.table = None
        self.sort_order = {}
        self.on_sort = on_sort
        self.on_quick_filter = on_quick_filter
        self.actions_enabled = False

        self.header = tk.Canvas(
            self, height=self.header_height, bg=BG_HEADER, highlightthickness=0, bd=0, xscrollincrement=1,
        )
        self.grid_view = PreviewGrid(self, self.row_font, self.row_height, bg=BG_SURFACE, highlightthickness=0, bd=0)
        self.vertical = _create_scrollbar(self, "vertical", self.grid_view.yview, track_color=BG_CARD)
        self.horizontal = _create_scrollbar(self, "horizontal", self.grid_view.xview, track_color=BG_CARD)
        self.grid_view.configure(xscrollcommand=self._xview, yscrollcommand=self._yview)

        self.header.grid(row=0, column=0, sticky="ew", padx=(4, 0), pady=(4, 0))
        self.grid_view.grid(row=1, column=0, sticky="nsew", padx=(4, 0))
        self.vertical.grid(row=1, column=1, sticky="ns", padx=(4, 4), pady=(0, 2))
        self.horizontal.grid(row=2, column=0, sticky="ew", padx=(4, 0), pady=(3, 4))
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        for widget in (self.grid_view, self.header):
            for event in ("<Shift-MouseWheel>", "<Shift-Button-4>", "<Shift-Button-5>"):
                widget.bind(event, self._wheel_x)
        self.grid_view.bind("<Double-Button-1>", self._show_cell)
        self.header.bind("<Motion>", self._on_header_motion)
        self.header.bind("<Leave>", self._hide_header_tip)
        self.header.bind("<Unmap>", self._hide_header_tip)
        if on_sort is not None:
            self.header.bind("<Button-1>", self._sort_header)
        if on_quick_filter is not None:
            self.cell_menu = tk.Menu(
                self, tearoff=False, bg=BG_CARD, fg=TEXT_PRIMARY,
                activebackground=ACTIVE_RULE_BG, activeforeground=TEXT_PRIMARY, font=("Segoe UI", 9),
            )
            self.grid_view.bind("<Button-3>", self._quick_filter_menu)

    def set_actions_enabled(self, enabled):
        self.actions_enabled = enabled
        if self.on_sort is not None:
            self.header.configure(cursor="hand2" if enabled else "")

    def _sort_header(self, event):
        column = bisect_right(self.edges, self.header.canvasx(event.x)) - 1
        if self.actions_enabled and 0 <= column < len(self.names):
            self._hide_header_tip()
            self.on_sort(self.names[column])

    def _xview(self, first, last):
        self.horizontal.set(first, last)
        self.header.xview_moveto(first)
        self.grid_view.schedule_draw()

    def _yview(self, first, last):
        self.vertical.set(first, last)
        self.grid_view.schedule_draw()

    def _wheel_x(self, event):
        if event.num == 4:
            delta = -PREVIEW_WHEEL_PIXELS
        elif event.num == 5:
            delta = PREVIEW_WHEEL_PIXELS
        else:
            scale = 120 if self.tk.call("tk", "windowingsystem") == "win32" else 1
            delta = round(-event.delta / scale * PREVIEW_WHEEL_PIXELS)
        self.grid_view.xview_scroll(delta, "units")
        return "break"

    def _on_header_motion(self, event):
        if not self.names or len(self.edges) <= 1:
            self._hide_header_tip()
            return
        column = bisect_right(self.edges, self.header.canvasx(event.x)) - 1
        if not (0 <= column < len(self.names)):
            self._hide_header_tip()
            return
        if column == self._tip_column and self._tip_window is not None:
            return
        self._hide_header_tip()
        name = self.names[column]
        dtype = self.column_types.get(name)
        lines = [name]
        if dtype:
            lines.append(f"Type: {dtype}")
        if name in self.fallback_columns:
            lines.append("CSV fallback: read as text after validation")
        if name in self.sort_order:
            priority, direction = self.sort_order[name]
            lines.append(f"Sort priority {priority}: {'Ascending' if direction == 'ASC' else 'Descending'}")
        if self.on_sort is not None:
            lines.append("Click to cycle ascending, descending, and no sort.")
        if len(lines) == 1 and len(name) <= 18:
            return
        self._tip_column = column
        tip = tk.Toplevel(self.header)
        tip.wm_overrideredirect(True)
        x = self.header.winfo_rootx() + min(event.x + 8, max(8, self.header.winfo_width() - 160))
        y = self.header.winfo_rooty() + self.header_height + 2
        tip.wm_geometry(f"+{x}+{y}")
        tk.Label(
            tip,
            text="\n".join(lines),
            justify="left",
            bg=BG_HEADER,
            fg=TEXT_PRIMARY,
            font=("Consolas", 10),
            padx=8,
            pady=5,
            relief="solid",
            borderwidth=1,
        ).pack()
        self._tip_window = tip

    def _hide_header_tip(self, _event=None):
        self._tip_column = None
        if self._tip_window is not None:
            self._tip_window.destroy()
            self._tip_window = None

    def _cell_at(self, event):
        view = self.grid_view
        row = int(view.canvasy(event.y) // view.row_height)
        column = bisect_right(view.edges, view.canvasx(event.x)) - 1
        if 0 <= row < view.row_count and 0 <= column < len(view.columns):
            return row, column
        return None

    def _show_cell(self, event):
        cell = self._cell_at(event)
        if cell is not None:
            row, column = cell
            if self._inspector is not None and self._inspector.winfo_exists():
                self._inspector.destroy()
            self._inspector = CellInspector(
                self.winfo_toplevel(), self.names[column], row, self.grid_view.columns[column][row],
            )

    def _quick_filter_menu(self, event):
        cell = self._cell_at(event)
        if not self.actions_enabled or cell is None:
            return
        row, index = cell
        column = analysis.Column(self.names[index], self.column_types[self.names[index]])
        value = self.table.filter_value(row, index)
        rules = analysis.quick_filters(column, value)
        labels = {"Equals": "Filter to this value", "Does not equal": "Does not equal this value"}
        self.cell_menu.delete(0, "end")
        for rule in rules:
            self.cell_menu.add_command(
                label=labels.get(rule.operator, f"Filter: {rule.operator}"),
                command=lambda selected=rule: self.on_quick_filter(selected),
            )
        self.grid_view.selected_row = row
        self.grid_view.schedule_draw()
        try:
            self.cell_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.cell_menu.grab_release()

    def show(self, table=None, *, column_types=None, fallback_columns=(), sort_order=(), preserve_horizontal=False):
        left = bisect_right(self.edges, self.header.canvasx(0)) - 1
        offset = self.header.canvasx(0) - self.edges[left] if 0 <= left < len(self.names) else 0
        preserve_horizontal = preserve_horizontal and table is not None and table.headers == self.names
        self._hide_header_tip()
        self.header.delete("all")
        self.table = table
        self.names = table.headers if table else ()
        self.column_types = dict(column_types) if column_types else {}
        self.fallback_columns = set(fallback_columns)
        self.sort_order = {name: (position, direction) for position, (name, direction) in enumerate(sort_order, 1)}

        if not self.names:
            self.edges = [0]
            self.header.configure(scrollregion=(0, 0, 0, self.header_height))
            self.grid_view.set_data([], [0], 0)
            return

        columns = list(zip(*table.display_rows)) if table and table.rows else [()] * len(self.names)
        edges = [0]
        y_center = self.header_height / 2.0
        for name, values in zip(self.names, columns, strict=True):
            dtype = self.column_types.get(name)
            tag = None
            tag_width = 0
            if dtype:
                tag = _short_type(dtype) + ("*" if name in self.fallback_columns else "")
                tag_width = self.type_font.measure(tag) + 12
            sort_badge = ""
            sort_width = 0
            if name in self.sort_order:
                position, direction = self.sort_order[name]
                sort_badge = f"{position}{'↑' if direction == 'ASC' else '↓'}"
                sort_width = self.header_font.measure(sort_badge) + 12

            name_width = self.header_font.measure(name[:100]) + tag_width + sort_width + 16
            widths = [name_width]
            widths.extend(self.row_font.measure(format_preview_cell(value)[:100]) + 14 for value in values[:40])
            width = max(84, min(320, max(widths)))

            x = edges[-1]
            self.header.create_rectangle(
                x, 0, x + width, self.header_height,
                fill=ACTIVE_RULE_BG if sort_badge else BG_HEADER_CELL, outline=BORDER_SUBTLE, width=1,
            )
            max_name_width = max(24, width - tag_width - sort_width - 14)
            short_name = (
                name if self.header_font.measure(name[:100]) <= max_name_width
                else self.grid_view.fit_text(name, max_name_width)
            )
            self.header.create_text(
                x + 7, y_center, text=short_name, font=self.header_font, fill=TEXT_PRIMARY, anchor="w",
            )
            if tag is not None:
                tag_color = STATUS_INFO if name in self.fallback_columns else TEXT_SECONDARY
                self.header.create_text(
                    x + width - 7 - sort_width, y_center, text=tag, font=self.type_font, fill=tag_color, anchor="e",
                )
            if sort_badge:
                self.header.create_text(
                    x + width - 7, y_center, text=sort_badge, font=self.header_font, fill=STATUS_INFO, anchor="e",
                )
            edges.append(x + width)

        self.edges = edges
        self.header.configure(scrollregion=(0, 0, edges[-1], self.header_height))
        self.header.xview_moveto(0)
        self.grid_view.set_data(columns, edges, len(table.rows) if table else 0)
        if preserve_horizontal and 0 <= left < len(self.names):
            position = edges[left] + min(offset, edges[left + 1] - edges[left] - 1)
            self.grid_view.xview_moveto(position / edges[-1])


class ChartPanel(ctk.CTkFrame):
    """Dark-surface chart preview panel with smooth resizing and scroll."""

    def __init__(self, master):
        super().__init__(master, fg_color=BG_SURFACE, border_width=1, border_color=BORDER_SUBTLE, corner_radius=6)
        self.canvas = tk.Canvas(self, bg=BG_SURFACE, highlightthickness=0, bd=0)
        self.scrollbar = _create_scrollbar(self, "vertical", self.canvas.yview, track_color=BG_SURFACE)
        self.canvas.configure(yscrollcommand=self.scrollbar.set, yscrollincrement=14)
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=(4, 0), pady=4)
        self.scrollbar.grid(row=0, column=1, sticky="ns", padx=4, pady=4)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.canvas.bind("<Configure>", lambda _event: self._schedule())
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.canvas.bind(event, self._wheel)
        self.original = None
        self.photo = None
        self.job = None
        self.render_size = None
        self.empty_message = "Run an analysis to preview the chart."

    def _wheel(self, event):
        if self.original is None:
            return "break"
        direction = -1 if event.num == 4 or (event.num != 5 and event.delta > 0) else 1
        self.canvas.yview_scroll(direction * 3, "units")
        return "break"

    def show(self, content, *, empty_message="Run an analysis to preview the chart."):
        self.empty_message = empty_message
        if content:
            from PIL import Image

            self.original = Image.open(io.BytesIO(content))
        else:
            self.original = None
        self.render_size = None
        self.canvas.yview_moveto(0)
        self._schedule()

    def _schedule(self):
        if self.job is None:
            self.job = self.after_idle(self._redraw)

    def _redraw(self):
        self.job = None
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        size = (width, height)
        if size == self.render_size:
            return
        self.render_size = size
        self.canvas.delete("all")
        if self.original is None:
            self.photo = None
            self.canvas.configure(scrollregion=(0, 0, width, height))
            self.canvas.create_text(
                width / 2,
                height / 2,
                text=self.empty_message,
                font=("Segoe UI", 11),
                fill=TEXT_MUTED,
                justify="center",
            )
            return

        from PIL import Image, ImageTk

        target = max(1, min(width - 12, self.original.width))
        target_height = max(1, round(self.original.height * target / self.original.width))
        image = self.original.resize((target, target_height), Image.Resampling.LANCZOS)
        self.photo = ImageTk.PhotoImage(image, master=self.canvas)
        self.canvas.create_image(width / 2, 6, image=self.photo, anchor="n")
        self.canvas.configure(scrollregion=(0, 0, width, target_height + 12))


class ScrollableList(ctk.CTkFrame):
    """Recessed dark surface list with scrollbar and wheel support."""

    def __init__(self, master, *, height=112):
        super().__init__(master, fg_color=BG_SURFACE, border_width=1, border_color=BORDER_SUBTLE, corner_radius=6)
        self.canvas = tk.Canvas(
            self, height=height, bg=BG_SURFACE, highlightthickness=0, bd=0, yscrollincrement=12,
        )
        self.scrollbar = _create_scrollbar(self, "vertical", self.canvas.yview, track_color=BG_SURFACE)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=(4, 0), pady=4)
        self.scrollbar.grid(row=0, column=1, sticky="ns", padx=4, pady=4)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self.inner = tk.Frame(self.canvas, bg=BG_SURFACE)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._sync_region)
        self.canvas.bind("<Configure>", self._sync_width)

        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.winfo_toplevel().bind_all(event, self._on_wheel, add="+")

    def _sync_region(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all") or (0, 0, 0, 0))

    def _sync_width(self, event):
        self.canvas.itemconfigure(self._window, width=max(1, event.width))

    def _on_wheel(self, event):
        widget = event.widget
        if widget not in (self.canvas, self.inner) and not str(widget).startswith(f"{self.inner}."):
            return
        top, bottom = self.canvas.yview()
        if top <= 0.0 and bottom >= 1.0:
            return "break"
        step = (-1 if event.num == 4 else 1) if event.num in (4, 5) else (-1 if event.delta > 0 else 1)
        self.canvas.yview_scroll(step * 2, "units")
        return "break"

    def clear(self):
        for child in self.inner.winfo_children():
            child.destroy()

    def set_empty(self, message):
        self.clear()
        ctk.CTkLabel(
            self.inner, text=message, font=("Segoe UI", 11), text_color=TEXT_MUTED, anchor="w",
        ).pack(fill="x", padx=10, pady=12)


class FilterPopup(tk.Toplevel):
    def __init__(self, anchor, dismiss):
        super().__init__(anchor.winfo_toplevel())
        self.withdraw()
        self.overrideredirect(True)
        self.transient(anchor.winfo_toplevel())
        background = BG_CARD
        if self.tk.call("tk", "windowingsystem") == "win32":
            background = "#010203"
            self.attributes("-transparentcolor", background)
        self.configure(bg=background)
        self.anchor = anchor
        self.dismiss = dismiss
        self.card = _create_card(self)
        self.card.configure(bg_color=background)
        self.card.pack(fill="both", expand=True)
        self.content = tk.Frame(self.card, bg=BG_CARD)
        self.content.pack(fill="both", expand=True, padx=7, pady=7)
        self.bind("<FocusOut>", lambda _event: self.master.after_idle(self._check_focus))

    def _show(self, focus_target):
        self._fit()
        self.deiconify()
        self.lift()
        focus_target.focus_force()

    def _fit(self):
        self.update_idletasks()
        anchor = self.anchor
        width = max(self.popup_width, anchor.winfo_width(), self.winfo_reqwidth())
        height = self.winfo_reqheight()
        x = min(anchor.winfo_rootx(), self.winfo_screenwidth() - width)
        y = anchor.winfo_rooty() + anchor.winfo_height()
        if y + height > self.winfo_screenheight():
            y = anchor.winfo_rooty() - height
        self.geometry(f"{width}x{height}{x:+d}{y:+d}")

    def _check_focus(self):
        if self.winfo_exists():
            focus = self.focus_get()
            if focus is None or focus.winfo_toplevel() is not self:
                self.dismiss()


class FilterPicker(FilterPopup):
    MAX_ROWS = 9

    def __init__(self, anchor, choices, choose, dismiss, *, searchable=False, selected=None, label=str):
        super().__init__(anchor, dismiss)
        self.labels = {choice: label(choice) for choice in choices}
        self.choose = choose
        self.query = tk.StringVar(self)
        frame = self.content
        if searchable:
            ctk.CTkLabel(
                frame, text="Search columns", font=FILTER_FONT, text_color=TEXT_SECONDARY, anchor="w",
            ).pack(fill="x")
            search = ctk.CTkEntry(
                frame, textvariable=self.query, fg_color=BG_INPUT,
                text_color=TEXT_PRIMARY, border_color=BORDER_INPUT, font=FILTER_FONT,
            )
            search.pack(fill="x", pady=(0, 5))
            self.query.trace_add("write", self._search)

        self.options = tk.Frame(frame, bg=BG_CARD)
        self.options.pack(fill="both", expand=True)
        self.items = tk.StringVar(self)
        font_size = round(self.card._apply_widget_scaling(FILTER_FONT[1]))
        self.font = tkfont.Font(root=self, family=FILTER_FONT[0], size=-font_size)
        self.listbox = tk.Listbox(
            self.options, listvariable=self.items, width=1, exportselection=False,
            bg=BG_CARD, fg=TEXT_PRIMARY, selectbackground=BG_BUTTON_HOVER, selectforeground=TEXT_PRIMARY,
            font=self.font, highlightthickness=0, borderwidth=0, activestyle="none",
        )
        self.listbox.pack(side="left", fill="both", expand=True)
        self.scrollbar = _create_scrollbar(self.options, "vertical", self.listbox.yview)
        self.listbox.configure(yscrollcommand=self.scrollbar.set)
        self.popup_width = min(500, max(self.font.measure(label) for label in self.labels.values()) + 36)
        self.listbox.bind("<ButtonRelease-1>", self._click)
        focus_target = search if searchable else self.listbox
        focus_target.bind("<Up>", lambda _event: self._move(-1))
        focus_target.bind("<Down>", lambda _event: self._move(1))
        self.bind("<Return>", self._accept)
        self.bind("<Escape>", self._escape)
        self._search()
        if selected in self.matches:
            self._select(self.matches.index(selected))

        self._show(focus_target)

    def _search(self, *_):
        query = self.query.get().casefold()
        self.matches = tuple(choice for choice, label in self.labels.items() if query in label.casefold())
        self.items.set(tuple(self.labels[choice] for choice in self.matches) or ("No matching columns",))
        self.listbox.configure(height=max(1, min(self.MAX_ROWS, len(self.matches))))
        if len(self.matches) > self.MAX_ROWS:
            self.scrollbar.pack(side="right", fill="y", padx=(4, 0))
        else:
            self.scrollbar.pack_forget()
        if self.matches:
            self._select(0)
        if self.winfo_ismapped():
            self._fit()

    def _select(self, index):
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(index)
        self.listbox.activate(index)
        self.listbox.see(index)

    def _move(self, step):
        if self.matches:
            selected = self.listbox.curselection()
            index = selected[0] if selected else 0
            self._select(max(0, min(len(self.matches) - 1, index + step)))
        return "break"

    def _accept(self, _event):
        selected = self.listbox.curselection()
        if self.matches and selected:
            self.choose(self.matches[selected[0]])
        return "break"

    def _click(self, event):
        index = self.listbox.nearest(event.y)
        box = self.listbox.bbox(index)
        if box and box[1] <= event.y < box[1] + box[3]:
            return self._accept(event)

    def _escape(self, _event):
        self.dismiss()
        return "break"


class TemporalPartsPicker(FilterPopup):
    def __init__(self, anchor, choices, selected, dismiss, accept, cancel):
        super().__init__(anchor, dismiss)
        self.popup_width = 156
        self.variables = {}
        self.format = tk.StringVar(self)
        for part in choices:
            variable = self.variables[part] = tk.BooleanVar(self, value=part in selected)
            variable.trace_add("write", self._update_format)
            # Use a native checkbutton so Tab and Space work throughout the picker.
            check = tk.Checkbutton(
                self.content, text=part, variable=variable, anchor="w", highlightthickness=1,
                font=(FILTER_FONT[0], -round(self.card._apply_widget_scaling(FILTER_FONT[1]))),
                bg=BG_CARD, fg=TEXT_PRIMARY, activebackground=BG_BUTTON_HOVER,
                activeforeground=TEXT_PRIMARY, selectcolor=BG_CARD,
                highlightbackground=BG_CARD, highlightcolor=BORDER_INPUT, relief="flat",
            )
            check.pack(fill="x")
        ctk.CTkLabel(self.content, textvariable=self.format, font=FILTER_FONT, text_color=TEXT_SECONDARY).pack(
            fill="x", pady=(4, 2),
        )
        _create_button(self.content, "Done", accept, height=24).pack(fill="x")
        self.bind("<Return>", lambda _event: accept())
        self.bind("<Escape>", lambda _event: cancel())
        self._update_format()
        self._show(self.content.winfo_children()[0])

    def selection(self):
        return tuple(part for part, variable in self.variables.items() if variable.get())

    def _update_format(self, *_):
        self.format.set(analysis.temporal_format(self.selection()) or "Full value")


class FilterPill(ctk.CTkFrame):
    SEGMENT_HEIGHT = 30
    VALUE_INSET = 5

    def __init__(self, bar, column, number):
        super().__init__(
            bar.inner, fg_color=FILTER_PILL_BG, corner_radius=6, border_width=1,
            border_color=FILTER_PILL_BORDER,
        )
        self.bar = bar
        self.column = column
        self.number = number
        self.operator = analysis.filter_operators(column)[0]
        self.parts = ()
        self.values = []
        self.value_chips = []
        self.follow_latest_chip = False
        self.chip_geometry = None
        self.committed = None
        self.value = tk.StringVar(self)
        font_size = round(self._apply_widget_scaling(FILTER_FONT[1]))
        self.text_font = tkfont.Font(root=self, family=FILTER_FONT[0], size=-font_size)
        self.badge = ctk.CTkLabel(
            self, text=str(number), width=22, height=self.SEGMENT_HEIGHT,
            font=("Segoe UI", 10), text_color=FILTER_OPERATOR_TEXT,
        )
        self.badge.grid(row=0, column=1, padx=4, pady=3)
        self._divider(2)
        self.column_button = self._segment("", self.edit_column, FILTER_COLUMN_TEXT, 3)
        add_hover_tip(self.column_button, lambda: f"{self.column.name} ({self.column.data_type})")
        self._divider(4)
        self.operator_button = self._segment("", self.edit_operator, FILTER_OPERATOR_TEXT, 5)
        self._divider(6)
        self.parts_button = self._segment("", lambda: bar.pick_parts(self), FILTER_OPERATOR_TEXT, 7)
        add_hover_tip(self.parts_button, "Choose date or time parts")
        self.parts_divider = self._divider(8)
        self.value_area = tk.Frame(self, bg=FILTER_PILL_BG)
        self.value_area.grid(row=0, column=9, sticky="ns", padx=self.VALUE_INSET, pady=3)
        self.chip_canvas = tk.Canvas(
            self.value_area, bg=FILTER_PILL_BG, highlightthickness=0, bd=0, xscrollincrement=1,
        )
        self.chip_canvas.bind("<Configure>", self._show_latest_chip)
        self.chip_tray = tk.Frame(self.chip_canvas, bg=FILTER_PILL_BG)
        self.chip_window = self.chip_canvas.create_window(0, 0, window=self.chip_tray, anchor="nw")
        self.chip_arrows = (
            _create_button(self.value_area, "‹", lambda: self.scroll_chips(-1), width=18, height=22),
            _create_button(self.value_area, "›", lambda: self.scroll_chips(1), width=18, height=22),
        )
        self.entry = ctk.CTkEntry(
            self.value_area, textvariable=self.value, width=24, height=self.SEGMENT_HEIGHT, font=FILTER_FONT, justify="center",
            fg_color=FILTER_PILL_BG, text_color=FILTER_VALUE_TEXT, border_width=0, corner_radius=0,
        )
        self.entry.grid(row=0, column=3, sticky="ns")
        self.value_divider = self._divider(10)
        self.remove_button = self._segment("×", lambda: bar.remove(self), FILTER_OPERATOR_TEXT, 11)
        self.grid_columnconfigure((0, 12), minsize=1)
        self.entry.bind("<Return>", self.commit)
        self.entry.bind("<KeyPress-comma>", self.commit_value)
        self.entry.bind("<BackSpace>", self.backspace_value)
        self.entry.bind("<Escape>", self.escape)
        self.entry.bind("<FocusIn>", lambda _event: bar.begin_edit(self))
        self.entry.bind("<FocusOut>", lambda _event: bar.after_idle(bar.finish_if_blurred, self))
        self.entry.bind("<Enter>", lambda _event: self.entry.configure(fg_color=FILTER_PILL_HOVER))
        self.entry.bind("<Leave>", lambda _event: self.entry.configure(fg_color=FILTER_PILL_BG))
        self.bind("<Configure>", bar.queue_layout, add="+")
        self.value.trace_add("write", self._value_changed)
        self.refresh()

    def _segment(self, text, command, color, column):
        button = ctk.CTkButton(
            self, text=text, command=command, font=FILTER_FONT, anchor="center",
            width=28, height=self.SEGMENT_HEIGHT, border_spacing=5, corner_radius=0,
            fg_color=FILTER_PILL_BG, hover_color=FILTER_PILL_HOVER,
            text_color=color, text_color_disabled=TEXT_DISABLED_DIM,
        )
        button.grid(row=0, column=column, sticky="nsew", pady=3)
        return button

    def _divider(self, column):
        divider = tk.Frame(self, width=1, bg=FILTER_PILL_BORDER)
        divider.grid(row=0, column=column, sticky="ns", pady=1)
        return divider

    def _value_changed(self, *_):
        self.value_width = self.text_font.measure(self.value.get())
        self.bar.queue_layout()

    def size_value(self, available_width):
        segments = [self.column_button, self.operator_button, self.remove_button, self.badge]
        if self.parts_button.winfo_manager():
            segments.extend((self.parts_button, self.parts_divider))
        segments_width = sum(segment.winfo_reqwidth() for segment in segments)
        space = self._reverse_widget_scaling(available_width - segments_width - 23) - 2 * self.VALUE_INSET
        text_width = self._reverse_widget_scaling(self.value_width) + 16
        input_space = space / 2 if self.value_chips else space
        input_width = max(24, round(min(input_space, text_width)))
        _configure_changed(self.entry, width=input_width)
        self.layout_values(round(self._apply_widget_scaling(space - input_width)))

    @property
    def unary(self):
        return self.operator in analysis.UNARY_OPERATORS

    @property
    def multiple(self):
        return self.operator in analysis.MEMBERSHIP_OPERATORS

    def rule(self):
        if self.unary:
            return analysis.Filter(self.column.name, self.operator)
        if self.multiple:
            if self.values:
                return analysis.Filter(self.column.name, self.operator, values=tuple(self.values))
            return None
        if self.value.get():
            return analysis.Filter(self.column.name, self.operator, self.value.get(), self.parts)
        return None

    def refresh(self):
        name = self.column.name
        column_label = f"{name[:19]}…" if len(name) > 20 else name
        for button, label in (
            (self.column_button, column_label), (self.operator_button, self.operator_label(self.operator)),
            (self.parts_button, analysis.temporal_format(self.parts) or "Full value"),
        ):
            width = round(self._reverse_widget_scaling(self.text_font.measure(label))) + 22
            button.configure(text=label, width=width)
        if self.unary:
            self.value_area.grid_remove()
            self.value_divider.grid_remove()
        else:
            self.value_area.grid()
            self.value_divider.grid()
        if self.column.temporal_parts and not self.unary:
            self.parts_button.grid()
            self.parts_divider.grid()
        else:
            self.parts_button.grid_remove()
            self.parts_divider.grid_remove()
        self._value_changed()

    def operator_label(self, operator):
        symbol = analysis.COMPARISONS.get(operator)
        return f"{operator} ({symbol})" if self.column.numeric and symbol else operator

    def set_editing(self, editing):
        self.configure(border_color=BORDER_INPUT if editing else FILTER_PILL_BORDER)

    def set_enabled(self, enabled):
        state = "normal" if enabled else "disabled"
        for control in (
            self.column_button, self.operator_button, self.parts_button, self.remove_button, self.entry, *self.value_chips,
        ):
            _configure_changed(control, state=state)

    def focus_value(self):
        if self.unary:
            self.bar.finish_edit(self)
            self.bar.winfo_toplevel().focus_force()
        else:
            self.entry.focus_force()

    def edit_column(self):
        self.bar.pick(self.column_button, self.set_column, pill=self)

    def edit_operator(self):
        self.bar.pick(self.operator_button, self.set_operator, pill=self, operators=True)

    def set_column(self, column):
        compatible = column.category == self.column.category or (column.numeric and self.column.numeric)
        self.column = column
        operators = analysis.filter_operators(column)
        if not compatible or self.operator not in operators:
            self.operator = operators[0]
        parts = tuple(part for part in self.parts if part in column.temporal_parts)
        if not compatible or parts != self.parts:
            self.value.set("")
            self.clear_values()
        self.parts = parts
        self.refresh()
        self.focus_value()

    def set_operator(self, operator):
        multiple = operator in analysis.MEMBERSHIP_OPERATORS
        if self.multiple != multiple:
            self.clear_values()
            self.value.set("")
        self.operator = operator
        self.refresh()
        if multiple:
            self.bar.update_rule(self)
        self.focus_value()

    def set_parts(self, parts):
        if parts != self.parts:
            self.parts = parts
            self.value.set("")
            self.refresh()

    def commit(self, _event):
        if self.multiple:
            return self.commit_value(_event)
        self.bar.finish_edit(self, retry=True)
        self.bar.winfo_toplevel().focus_set()
        return "break"

    def commit_value(self, _event):
        if self.multiple:
            self.collect_value()
            self.bar.update_rule(self, retry=True)
            return "break"

    def collect_value(self):
        value = self.value.get()
        if not value:
            return
        self.value.set("")
        if value in self.values:
            return
        label = f"{value[:24]}…" if len(value) > 25 else value
        chip = _create_button(self.chip_tray, f"{label}  ×", lambda: self.remove_value(value), width=36, height=22)
        add_hover_tip(chip, lambda: f"Remove {value!r}")
        chip.pack(side="left", padx=(0, 4))
        self.value_chips.append(chip)
        self.values.append(value)
        self.follow_latest_chip = True
        self.bar.queue_layout()

    def remove_value(self, value):
        index = self.values.index(value)
        self.values.pop(index)
        self.value_chips.pop(index).destroy()
        self.bar.queue_layout()
        self.bar.update_rule(self)

    def clear_values(self):
        for chip in self.value_chips:
            chip.destroy()
        self.values.clear()
        self.value_chips.clear()

    def backspace_value(self, _event):
        if self.multiple and self.values and not self.value.get():
            self.remove_value(self.values[-1])
            return "break"

    def layout_values(self, available_width):
        if not self.value_chips:
            self.chip_canvas.grid_remove()
            for arrow in self.chip_arrows:
                arrow.grid_remove()
            self.chip_geometry = None
            return
        content_width = sum(chip.winfo_reqwidth() + 4 for chip in self.value_chips)
        height = round(self._apply_widget_scaling(self.SEGMENT_HEIGHT))
        overflow = content_width > available_width
        for arrow, column in zip(self.chip_arrows, (0, 2)):
            if overflow:
                arrow.grid(row=0, column=column)
            else:
                arrow.grid_remove()
        arrow_width = sum(arrow.winfo_reqwidth() for arrow in self.chip_arrows) if overflow else 0
        width = max(1, min(content_width, available_width - arrow_width))
        geometry = (width, content_width, height)
        if geometry != self.chip_geometry:
            self.chip_geometry = geometry
            self.chip_canvas.configure(width=width, height=height, scrollregion=(0, 0, content_width, height))
            self.chip_canvas.itemconfigure(self.chip_window, width=content_width, height=height)
            if self.follow_latest_chip:
                self.bar.after_idle(self._show_latest_chip)
        self.chip_canvas.grid(row=0, column=1)

    def _show_latest_chip(self, _event=None):
        if self.follow_latest_chip and self.chip_canvas.winfo_exists():
            self.chip_canvas.xview_moveto(1)

    def scroll_chips(self, direction):
        self.follow_latest_chip = False
        self.chip_canvas.xview_scroll(direction * max(24, self.chip_canvas.winfo_width() // 2), "units")

    def escape(self, _event):
        self.bar.winfo_toplevel().focus_set()
        return "break"


class FilterOrderDialog(ctk.CTkToplevel):
    EXAMPLE = "(1 AND 5 AND 3) OR (2 OR 4) AND 6"

    def __init__(self, master, current, apply):
        super().__init__(master)
        self.withdraw()
        self.title("Filter order")
        self.minsize(440, 0)
        self.configure(fg_color=BG_WINDOW)
        self.transient(master)
        ctk.CTkLabel(
            self, text="Use pill IDs, AND, OR, and parentheses. Clear for default.",
            anchor="w", text_color=TEXT_PRIMARY,
        ).pack(fill="x", padx=16, pady=(12, 6))
        self.entry = ctk.CTkEntry(
            self, placeholder_text=self.EXAMPLE, placeholder_text_color=TEXT_MUTED,
            font=("Consolas", 13), fg_color=BG_INPUT, border_color=BORDER_INPUT, text_color=TEXT_PRIMARY,
        )
        self.entry.pack(fill="x", padx=16)
        if current:
            self.entry.insert(0, current)
        ctk.CTkLabel(
            self, text=f"Example: {self.EXAMPLE}", font=("Consolas", 11), anchor="w", text_color=TEXT_MUTED,
        ).pack(fill="x", padx=16)
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=16, pady=(8, 12))
        self.error = ctk.CTkLabel(self, text="", anchor="w", justify="left", wraplength=400, text_color=STATUS_ERR)

        def submit(_event=None):
            try:
                apply(self.entry.get())
            except ValueError as exc:
                self.error.configure(text=str(exc))
                self.error.pack(before=footer, fill="x", padx=16)
                self._fit_height()
            else:
                self.destroy()
            return "break"

        _create_button(footer, "Apply", submit, width=84, primary=True).pack(side="right")
        _create_button(footer, "Cancel", self.destroy, width=84).pack(side="right", padx=(0, 6))
        self.bind("<Return>", submit)
        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Map>", self._focus_editor, add="+")
        self._fit_height(width=440)
        self.deiconify()

    def _fit_height(self, width=None):
        self.update_idletasks()
        width = width or round(self._reverse_window_scaling(self.winfo_width()))
        height = round(self._reverse_window_scaling(self.winfo_reqheight()))
        self.geometry(f"{width}x{height}")

    def _focus_editor(self, event):
        if event.widget is self:
            self.grab_set()
            self.master.after_idle(lambda: self.entry.focus_force() if self.winfo_exists() else None)


class ProfileSelectionDialog(ctk.CTkToplevel):
    def __init__(self, master, title, choices, selected, apply, *, searchable=False):
        super().__init__(master)
        self.withdraw()
        self.title(title)
        self.geometry("510x520")
        self.minsize(390, 330)
        self.configure(fg_color=BG_WINDOW)
        self.transient(master)
        self.included = set(selected)
        self.order = [*selected, *(choice for choice in choices if choice not in self.included)]
        self.apply = apply
        self.query = tk.StringVar(self)

        ctk.CTkLabel(
            self, text="Click a checkbox to include or exclude. Select an item to move it.",
            font=("Segoe UI", 11), text_color=TEXT_SECONDARY, anchor="w",
        ).pack(fill="x", padx=14, pady=(10, 6))
        if searchable:
            search = ctk.CTkEntry(
                self, textvariable=self.query, placeholder_text="Search source columns",
                fg_color=BG_INPUT, border_color=BORDER_INPUT, text_color=TEXT_PRIMARY,
            )
            search.pack(fill="x", padx=14, pady=(0, 6))
        toolbar = ctk.CTkFrame(self, fg_color="transparent")
        toolbar.pack(fill="x", padx=14, pady=(0, 6))
        _create_button(toolbar, "Select all", lambda: self._select_all(True), width=85).pack(side="left", padx=(0, 6))
        _create_button(toolbar, "Clear all", lambda: self._select_all(False), width=85).pack(side="left")
        self.count_label = ctk.CTkLabel(toolbar, text="", font=("Segoe UI", 11), text_color=TEXT_SECONDARY)
        self.count_label.pack(side="right")

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14)
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self.items = tk.StringVar(self)
        self.item_font = tkfont.Font(root=self, family="Segoe UI", size=-round(body._apply_widget_scaling(12)))
        self.listbox = tk.Listbox(
            body, listvariable=self.items, exportselection=False, width=1, activestyle="none",
            bg=BG_SURFACE, fg=TEXT_PRIMARY, selectbackground=ACTIVE_RULE_BG, selectforeground=TEXT_PRIMARY,
            font=self.item_font, highlightthickness=1, highlightbackground=BORDER_SUBTLE, borderwidth=0,
        )
        self.listbox.grid(row=0, column=0, sticky="nsew")
        vertical = _create_scrollbar(body, "vertical", self.listbox.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = _create_scrollbar(body, "horizontal", self.listbox.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.listbox.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.listbox.bind("<Button-1>", self._click)
        self.listbox.bind("<space>", self._toggle_selected)
        self.query.trace_add("write", lambda *_: self._render())

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=14, pady=10)
        _create_button(footer, "Move up", lambda: self._move(-1), width=82).pack(side="left", padx=(0, 6))
        _create_button(footer, "Move down", lambda: self._move(1), width=90).pack(side="left")
        self.apply_button = _create_button(footer, "Apply", self._submit, width=80, primary=True)
        self.apply_button.pack(side="right")
        _create_button(footer, "Cancel", self.destroy, width=80).pack(side="right", padx=(0, 6))
        self.bind("<Escape>", lambda _event: self.destroy())
        self._render()
        self.deiconify()
        self.after_idle(self._focus_list)

    def _focus_list(self):
        if self.winfo_exists():
            self.grab_set()
            self.listbox.focus_set()

    def _render(self, selected=None):
        query = self.query.get().casefold()
        self.visible = [choice for choice in self.order if query in choice.casefold()]
        self.items.set(tuple(f"{'☑' if choice in self.included else '☐'}   {choice}" for choice in self.visible))
        self.listbox.selection_clear(0, "end")
        if selected in self.visible:
            index = self.visible.index(selected)
            self.listbox.selection_set(index)
            self.listbox.activate(index)
            self.listbox.see(index)
        self.count_label.configure(text=f"{len(self.included)} of {len(self.order)} included")
        _set_button_state(self.apply_button, "normal" if self.included else "disabled", primary=True)

    def _select_all(self, include):
        self.included = set(self.order) if include else set()
        self._render()

    def _click(self, event):
        index = self.listbox.nearest(event.y)
        bounds = self.listbox.bbox(index)
        checkbox_width = self.item_font.measure("☑   ")
        if bounds and bounds[1] <= event.y < bounds[1] + bounds[3] and event.x < bounds[0] + checkbox_width:
            self._toggle(self.visible[index])
            return "break"

    def _toggle(self, choice):
        if choice in self.included:
            self.included.remove(choice)
        else:
            self.included.add(choice)
        self._render(choice)

    def _toggle_selected(self, _event=None):
        selected = self.listbox.curselection()
        if selected:
            self._toggle(self.visible[selected[0]])
        return "break"

    def _move(self, step):
        selected = self.listbox.curselection()
        if not selected:
            return
        index = selected[0]
        target = index + step
        if 0 <= target < len(self.visible):
            choice = self.visible[index]
            first = self.order.index(choice)
            second = self.order.index(self.visible[target])
            self.order[first], self.order[second] = self.order[second], self.order[first]
            self._render(choice)

    def _submit(self):
        if self.included:
            self.apply(tuple(choice for choice in self.order if choice in self.included))
            self.destroy()


class PillList(ScrollableList):
    def __init__(self, master):
        super().__init__(master, height=76)
        self.pills = []
        self.layout_job = None
        self.inner.bind("<Configure>", self.queue_layout, add="+")

    def queue_layout(self, _event=None):
        if self.layout_job is None:
            self.layout_job = self.after_idle(self._layout)

    def _fit_pill(self, pill, room):
        pass

    def _layout(self):
        self.layout_job = None
        width = self.inner.winfo_width()
        x = y = 4
        row_height = 0
        room = width - 8
        for pill in self.pills:
            self._fit_pill(pill, room)
            pill_width = pill.winfo_reqwidth()
            if x > 4 and x + pill_width + 4 > width:
                x, y, row_height = 4, y + row_height + 6, 0
            tk.Place.place_configure(pill, x=x, y=y)
            x += pill_width + 6
            row_height = max(row_height, pill.winfo_reqheight())
        height = y + row_height + 4
        self.inner.configure(height=height)
        self.canvas.configure(scrollregion=(0, 0, width, height))

    def reveal(self, widget):
        self.update_idletasks()
        top = self.canvas.canvasy(0)
        viewport = self.canvas.winfo_height()
        start = widget.winfo_rooty() - self.inner.winfo_rooty()
        end = start + widget.winfo_height()
        content_height = max(1, self.inner.winfo_height())
        if start < top:
            self.canvas.yview_moveto(start / content_height)
        elif end > top + viewport:
            self.canvas.yview_moveto((end - viewport + 12) / content_height)
        self.update_idletasks()


class FilterBar(PillList):
    def __init__(self, master, on_change):
        super().__init__(master)
        self.on_change = on_change
        self.columns = {}
        self.next_number = 1
        self.order = None
        self.picker = None
        self.picker_pill = None
        self.editing_pill = None
        self.winfo_toplevel().bind("<Button-1>", self._outside_click, add="+")

    def set_columns(self, columns):
        self.dismiss_picker(cleanup=False)
        self.editing_pill = None
        for pill in self.pills:
            pill.destroy()
        self.pills.clear()
        self.next_number = 1
        self.order = None
        self.columns = {column.name: column for column in columns}
        self.queue_layout()

    def set_enabled(self, enabled):
        if not enabled:
            self.dismiss_picker()
        for pill in self.pills:
            pill.set_enabled(enabled)

    def pick_filter(self, anchor):
        self.pick(anchor, self.add)

    def default_order(self):
        return combine("AND", (pill.number for pill in self.pills))

    def display_order(self):
        return render_filter_order(self.default_order() if self.order is None else self.order)

    def set_order(self, text):
        parsed = parse_filter_order(text, (pill.number for pill in self.pills))
        self.order = None if parsed == self.default_order() else parsed
        self.on_change()

    def pick(self, anchor, choose, *, pill=None, operators=False):
        self.dismiss_picker(cleanup=isinstance(self.picker, TemporalPartsPicker))
        if pill is not None:
            self.begin_edit(pill)
        self.picker_pill = pill
        choices = analysis.filter_operators(pill.column) if operators else tuple(self.columns)

        def selected(choice):
            self.dismiss_picker(cleanup=False)
            choose(choice if operators else self.columns[choice])

        self.picker = FilterPicker(
            anchor, choices, selected, self.dismiss_picker, searchable=not operators,
            selected=(pill.operator if operators else pill.column.name) if pill else None,
            label=pill.operator_label if operators else str,
        )

    def pick_parts(self, pill):
        self.dismiss_picker(cleanup=isinstance(self.picker, TemporalPartsPicker))
        self.begin_edit(pill)
        self.picker_pill = pill

        def cancel():
            self.dismiss_picker(cleanup=False)
            pill.focus_value()

        self.picker = TemporalPartsPicker(
            pill.parts_button, pill.column.temporal_parts, pill.parts, self.dismiss_picker,
            lambda: self.dismiss_picker(focus_value=True), cancel,
        )

    def dismiss_picker(self, *, cleanup=True, focus_value=False):
        if self.picker is not None:
            picker, pill = self.picker, self.picker_pill
            self.picker = self.picker_pill = None
            parts = picker.selection() if cleanup and isinstance(picker, TemporalPartsPicker) else None
            picker.destroy()
            if parts is not None:
                pill.set_parts(parts)
                if focus_value:
                    pill.focus_value()
                elif pill.rule() is not None:
                    self.finish_edit(pill)
                else:
                    self.editing_pill = None
                    pill.set_editing(False)
            elif cleanup and pill is not None:
                self.finish_edit(pill)

    def add(self, column, rule=None):
        pill = FilterPill(self, column, self.next_number)
        self.next_number += 1
        self.pills.append(pill)
        if self.order is not None:
            self.order = combine("AND", (self.order, pill.number))
        self.queue_layout()
        if rule is None:
            self.after_idle(self._focus_new, pill)
        else:
            pill.operator = rule.operator
            pill.value.set(rule.value)
            pill.refresh()
            self.update_rule(pill)
            self.after_idle(lambda: self.reveal(pill) if pill in self.pills else None)

    def _focus_new(self, pill):
        if pill in self.pills:
            self.reveal(pill)
            pill.focus_value()

    def remove(self, pill):
        if self.picker_pill is pill:
            self.dismiss_picker(cleanup=False)
        if self.editing_pill is pill:
            self.editing_pill = None
        self.pills.remove(pill)
        if self.order is not None:
            remaining = {item.number: item.number for item in self.pills}
            self.order = map_filter_order(self.order, remaining) or FilterLogic("AND", ())
        pill.destroy()
        self.queue_layout()
        if pill.committed is not None:
            self.on_change()

    def scope(self, source):
        pills = [pill for pill in self.pills if pill.committed is not None]
        filters = tuple(pill.committed for pill in pills)
        if self.order is None:
            return analysis.Scope(source, filters)
        positions = {pill.number: index for index, pill in enumerate(pills, start=1)}
        order = map_filter_order(self.order, positions)
        return analysis.Scope(source, filters, order or FilterLogic("AND", ()))

    def begin_edit(self, pill):
        if pill is self.editing_pill:
            return
        if self.editing_pill is not None:
            self.finish_edit(self.editing_pill)
        self.editing_pill = pill
        pill.set_editing(True)

    def finish_edit(self, pill, *, retry=False):
        if pill not in self.pills:
            return
        if self.editing_pill is pill:
            self.editing_pill = None
        if pill.multiple:
            pill.collect_value()
        if not pill.multiple and pill.rule() is None:
            self.remove(pill)
        else:
            pill.set_editing(False)
            self.update_rule(pill, retry=retry)

    def update_rule(self, pill, *, retry=False):
        rule = pill.rule()
        if rule != pill.committed or retry:
            pill.committed = rule
            self.on_change()

    def finish_if_blurred(self, pill):
        if self.editing_pill is not pill or self.picker_pill is pill:
            return
        focus = str(self.focus_get())
        if focus.startswith(f"{pill.entry}."):
            return
        self.finish_edit(pill)

    def _outside_click(self, event):
        widget = str(event.widget)
        if self.picker is not None and not widget.startswith(f"{self.picker.anchor}."):
            self.dismiss_picker(cleanup=isinstance(self.picker, TemporalPartsPicker))
        pill = self.editing_pill
        if pill is not None and not widget.startswith(f"{pill}."):
            self.finish_edit(pill)
            if str(self.focus_get()).startswith(f"{pill.entry}."):
                self.winfo_toplevel().focus_set()

    def _fit_pill(self, pill, room):
        if not pill.unary:
            pill.size_value(room)


class AggregationPill(ctk.CTkFrame):
    def __init__(self, bar, column, number):
        super().__init__(bar.inner, fg_color=FILTER_PILL_BG, corner_radius=6, border_width=1, border_color=FILTER_PILL_BORDER)
        self.bar = bar
        self.column = column
        self.method = analysis.aggregation_methods(column)[0]
        font_size = round(self._apply_widget_scaling(FILTER_FONT[1]))
        self.text_font = tkfont.Font(root=self, family=FILTER_FONT[0], size=-font_size)
        ctk.CTkLabel(self, text=str(number), width=22, font=("Segoe UI", 10), text_color=FILTER_OPERATOR_TEXT).pack(
            side="left", padx=4, pady=3,
        )
        self.column_button = self._segment(lambda: bar.pick_column(self.column_button, self.set_column, selected=self.column), FILTER_COLUMN_TEXT)
        self.method_button = self._segment(lambda: bar.pick_method(self), FILTER_OPERATOR_TEXT)
        self.remove_button = self._segment(lambda: bar.remove(self), FILTER_OPERATOR_TEXT)
        self.remove_button.configure(text="×", width=28)
        add_hover_tip(self.column_button, lambda: f"{self.column.name} ({self.column.data_type})" if self.column else "All rows")
        self.refresh()

    def _segment(self, command, color):
        tk.Frame(self, width=1, bg=FILTER_PILL_BORDER).pack(side="left", fill="y", pady=1)
        button = ctk.CTkButton(
            self, text="", command=command, font=FILTER_FONT, width=28, height=30, border_spacing=5,
            corner_radius=0, fg_color=FILTER_PILL_BG, hover_color=FILTER_PILL_HOVER,
            text_color=color, text_color_disabled=TEXT_DISABLED_DIM,
        )
        button.pack(side="left", pady=3)
        return button

    def refresh(self):
        name = self.column.name if self.column is not None else "All rows"
        label = f"{name[:19]}…" if len(name) > 20 else name
        for button, text in ((self.column_button, label), (self.method_button, self.method)):
            width = round(self._reverse_widget_scaling(self.text_font.measure(text))) + 22
            button.configure(text=text, width=width)
        self.bar.queue_layout()

    def set_column(self, column):
        if column != self.column:
            self.column = column
            methods = analysis.aggregation_methods(column)
            if self.method not in methods:
                self.method = methods[0]
            self.refresh()
            self.bar.on_change()

    def set_method(self, method):
        if method != self.method:
            self.method = method
            self.refresh()
            self.bar.on_change()

    def rule(self):
        return analysis.Aggregation(self.column.name if self.column is not None else None, self.method)

    def set_enabled(self, enabled):
        state = "normal" if enabled else "disabled"
        for button in (self.column_button, self.method_button, self.remove_button):
            _configure_changed(button, state=state)


class AggregationBar(PillList):
    def __init__(self, master, on_change):
        super().__init__(master)
        self.on_change = on_change
        self.columns = {}
        self.next_number = 1
        self.picker = None
        self.winfo_toplevel().bind("<Button-1>", self._outside_click, add="+")

    def set_columns(self, columns):
        self.dismiss_picker()
        for pill in self.pills:
            pill.destroy()
        self.pills.clear()
        self.columns = {column.name: column for column in columns}
        self.next_number = 1
        if columns:
            self._append(None)
        self.queue_layout()

    def set_enabled(self, enabled):
        if not enabled:
            self.dismiss_picker()
        for pill in self.pills:
            pill.set_enabled(enabled)

    def rules(self):
        return tuple(pill.rule() for pill in self.pills)

    def _append(self, column):
        pill = AggregationPill(self, column, self.next_number)
        self.next_number += 1
        self.pills.append(pill)
        self.queue_layout()
        return pill

    def add(self, column):
        pill = self._append(column)
        self.on_change()
        self.after_idle(lambda: self._focus_new(pill))

    def _focus_new(self, pill):
        if pill in self.pills:
            self.reveal(pill)
            if pill.method_button.cget("state") == "normal" and len(analysis.aggregation_methods(pill.column)) > 1:
                self.pick_method(pill)

    def remove(self, pill):
        self.dismiss_picker()
        self.pills.remove(pill)
        pill.destroy()
        self.queue_layout()
        self.on_change()

    def pick_column(self, anchor, choose, *, selected=None):
        choices = (None, *self.columns)
        self._pick(
            anchor, choices, lambda name: choose(self.columns.get(name)), searchable=True,
            selected=selected.name if selected is not None else None,
            label=lambda name: "All rows (Count rows)" if name is None else name,
        )

    def pick_method(self, pill):
        self._pick(pill.method_button, analysis.aggregation_methods(pill.column), pill.set_method, selected=pill.method)

    def _pick(self, anchor, choices, choose, **options):
        self.dismiss_picker()

        def selected(choice):
            self.dismiss_picker()
            choose(choice)

        self.picker = FilterPicker(anchor, choices, selected, self.dismiss_picker, **options)

    def dismiss_picker(self):
        if self.picker is not None:
            picker, self.picker = self.picker, None
            picker.destroy()

    def _outside_click(self, event):
        if self.picker is not None:
            anchor = str(self.picker.anchor)
            widget = str(event.widget)
            if widget != anchor and not widget.startswith(f"{anchor}."):
                self.dismiss_picker()


class AnalysisPage:
    """Card-based analysis tab matching data_cleaning_tool's split-pane feel."""

    def __init__(
        self, app, parent, title, subtitle, run_label, run_command, *,
        requirement="source", run_width=132, chart=False, table_title=None, on_sort=None, on_clear_sort=None,
    ):
        self.app = app
        self.section = None
        self.preview_image = None

        self.config_card = _create_card(parent)
        self.config_card.pack(fill="x", pady=(0, 8))

        header = ctk.CTkFrame(self.config_card, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(8, 6))
        ctk.CTkLabel(
            header, text=title, font=("Segoe UI", 12, "bold"), text_color=TEXT_SECTION, anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            header, text=subtitle, font=("Segoe UI", 11), text_color=TEXT_SECONDARY, anchor="w",
        ).pack(side="left", padx=(10, 0))

        self.run_button = app.button(
            header, run_label, run_command, width=run_width, height=28,
            requirement=requirement, side="right", primary=True, padx=(8, 0),
        )
        self.add = _create_button(
            header, "Add to Report", self.add_to_report, width=124, height=28, state="disabled",
        )
        self.add.pack(side="right")

        self.controls = ctk.CTkFrame(self.config_card, fg_color="transparent")
        self.controls.pack(fill="x", padx=12, pady=(0, 10))

        if chart:
            paned = ttk.PanedWindow(parent, orient="horizontal", style="Dark.TPanedwindow")
            paned.pack(fill="both", expand=True)
            table_card = _create_card(paned)
            chart_card = _create_card(paned)
            paned.add(table_card, weight=2)
            paned.add(chart_card, weight=3)

            chart_header = ctk.CTkFrame(chart_card, fg_color="transparent")
            chart_header.pack(fill="x", padx=12, pady=(8, 4))
            ctk.CTkLabel(
                chart_header, text="Chart Preview", font=("Segoe UI", 12, "bold"), text_color=TEXT_SECTION, anchor="w",
            ).pack(side="left")
            ctk.CTkLabel(
                chart_header, text="Included in HTML report", font=("Segoe UI", 11), text_color=TEXT_MUTED, anchor="e",
            ).pack(side="right")
            self.chart = ChartPanel(chart_card)
            self.chart.pack(fill="both", expand=True, padx=8, pady=(0, 8))
            table_heading = "Summary Table"
        else:
            table_card = _create_card(parent)
            table_card.pack(fill="both", expand=True)
            self.chart = None
            table_heading = "Profile Results"

        table_header = ctk.CTkFrame(table_card, fg_color="transparent")
        table_header.pack(fill="x", padx=12, pady=(8, 2))
        ctk.CTkLabel(
            table_header, text=table_title or table_heading, font=("Segoe UI", 12, "bold"), text_color=TEXT_SECTION, anchor="w",
        ).pack(side="left")
        self.detail_title = ctk.CTkLabel(
            table_header, text="", font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY, anchor="w",
        )
        self.detail_title.pack(side="left", padx=(12, 0), fill="x", expand=True)
        if on_sort is not None:
            self.clear_sort_button = _create_button(
                table_header, "Clear sort", on_clear_sort, width=86, height=26, state="disabled",
            )
            self.clear_sort_button.pack(side="right", padx=(8, 0))
            ctk.CTkLabel(
                table_header, text="Click headers to sort", font=("Segoe UI", 11), text_color=TEXT_SECONDARY,
            ).pack(side="right")

        self.detail = ctk.CTkLabel(
            table_card, text="", font=("Segoe UI", 11), text_color=TEXT_SECONDARY, anchor="w", justify="left",
        )
        self.detail.pack(fill="x", padx=12, pady=(0, 6))
        self.detail.bind("<Configure>", self._wrap_detail)

        self.table = ResultGrid(table_card, on_sort=on_sort)
        self.table.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.clear()

    def _wrap_detail(self, _event):
        # CTkLabel also sends resize events from its inner, already-wrapped text.
        width = max(120, round(self.detail.winfo_width() / self.detail._get_widget_scaling()) - 12)
        if self.detail.cget("wraplength") != width:
            self.detail.configure(wraplength=width)

    def clear(self):
        self.section = None
        self.preview_image = None
        self.detail_title.configure(text="")
        self.detail.configure(text="Run the analysis to view results for the active scope.")
        self.table.show()
        if self.chart is not None:
            self.chart.show(None, empty_message="Run an analysis to preview the chart.")

    def show(self, payload, *, sort_order=(), preserve_horizontal=False):
        section, preview_image = payload
        self.section = section
        self.preview_image = preview_image
        result = section.analysis
        self.detail_title.configure(text=f"{result.title}  |  {result.row_count:,} rows analyzed")
        self.detail.configure(text=" ".join(result.notes))
        self.table.show(result.table, sort_order=sort_order, preserve_horizontal=preserve_horizontal)
        if self.chart is not None:
            empty_msg = "No chartable rows in the current result." if section.image is None else ""
            self.chart.show(preview_image, empty_message=empty_msg)

    def add_to_report(self):
        if self.section is not None:
            self.app.add_section(self.section)


class AnalysisApp:
    def __init__(self, root):
        self.root = root
        self.source = None
        self.scope = None
        self.scope_rows = 0
        self.data_sort = ()
        self.requested_sort = ()
        self.filter_after = None
        self.previewing_filters = False
        self.filter_error = ""
        self.sections = []
        self.selected_section = None
        self.active = None
        self.closing = False
        self.actions = []
        self.current_tab = "Data"
        self.tab_buttons = {}
        self.tab_frames = {}

        _style_window(root)
        root.configure(fg_color=BG_WINDOW)
        root.title("Data Analysis Tool")
        window_width = min(1680, max(1260, int(root.winfo_screenwidth() / root._get_window_scaling()) - 48))
        root.geometry(f"{window_width}x780")
        root.minsize(1160, 620)
        root.protocol("WM_DELETE_WINDOW", self.close)

        # Top Bar: File Loader + Source Options
        top = ctk.CTkFrame(root, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(12, 8))
        self.open_button = self.button(
            top, "Open File", self.choose_source, width=96, height=30, bold=True, requirement="always", padx=(0, 6),
        )
        self.reload_button = self.button(
            top, "Reload", self.reload_source, width=74, height=30, requirement="source", padx=(0, 10),
        )
        prompt = (
            "Drag & drop or open a CSV, TSV, or Parquet file"
            if HAS_DND
            else "Open a CSV, TSV, or Parquet file"
        )
        self.source_label = ctk.CTkLabel(
            top, text=prompt, font=("Segoe UI", 12), text_color=TEXT_SECONDARY, anchor="w",
        )
        self.source_label.pack(side="left", fill="x", expand=True, padx=(0, 12))
        add_hover_tip(self.source_label, lambda: str(self.source.path) if self.source else "")

        self.delimiter = self.select(
            top, "Delimiter:", analysis.DELIMITERS, width=108, requirement="always",
            side="right", padx=(0, 0), command=self._source_option_changed,
            tooltip="Column delimiter used for CSV/TSV files.",
        )
        self.header_choice = self.select(
            top, "Header:", analysis.HEADERS, width=104, requirement="always",
            side="right", padx=(0, 12), command=self._source_option_changed,
            tooltip="Whether the first row of a CSV/TSV file contains column names.",
        )

        # Navigation Strip Card + Live Scope Indicator
        nav_card = _create_card(root)
        nav_card.pack(fill="x", padx=16, pady=(0, 8))

        nav_tray = ctk.CTkFrame(nav_card, fg_color=BG_SURFACE, corner_radius=6)
        nav_tray.pack(side="left", padx=6, pady=5)
        for name in TAB_NAMES:
            btn = ctk.CTkButton(
                nav_tray,
                text=name,
                height=28,
                width=110 if name in ("Distribution", "Aggregations") else 98,
                corner_radius=5,
                border_width=0,
                font=("Segoe UI", 12),
                fg_color="transparent",
                hover_color=BG_BUTTON_HOVER,
                text_color=TEXT_SECONDARY,
                command=lambda tab_name=name: self.select_tab(tab_name),
            )
            btn.pack(side="left", padx=2, pady=2)
            self.tab_buttons[name] = btn

        self.scope_pill = ctk.CTkLabel(
            nav_card,
            text="No dataset loaded",
            font=("Segoe UI", 11, "bold"),
            text_color=TEXT_MUTED,
            anchor="e",
        )
        self.scope_pill.pack(side="right", padx=12)

        # Stacked Tab Pages
        self.content = ctk.CTkFrame(root, fg_color="transparent")
        self.content.pack(fill="both", expand=True, padx=16, pady=0)
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)
        for name in TAB_NAMES:
            page = ctk.CTkFrame(self.content, fg_color="transparent")
            page.grid(row=0, column=0, sticky="nsew")
            self.tab_frames[name] = page

        self._build_data(self.tab_frames["Data"])
        self._build_analyses()
        self._build_report(self.tab_frames["Report"])

        # Bottom Status + Progress Bar
        bottom = ctk.CTkFrame(root, fg_color="transparent")
        bottom.pack(fill="x", padx=16, pady=(6, 12))

        action_row = ctk.CTkFrame(bottom, fg_color="transparent")
        action_row.pack(fill="x")
        self.status = ctk.CTkLabel(
            action_row,
            text="Open a CSV, TSV, or Parquet file to explore and analyze.",
            font=("Segoe UI", 12),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.status.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.cancel_button = ctk.CTkButton(
            action_row,
            text="Cancel",
            font=("Segoe UI", 12),
            width=84,
            height=30,
            corner_radius=6,
            border_width=1,
            fg_color=BG_DISABLED,
            hover_color=BG_DISABLED,
            border_color=BORDER_DISABLED,
            text_color=TEXT_MUTED,
            text_color_disabled=TEXT_MUTED,
            state="disabled",
            command=self.cancel,
        )
        self.cancel_button.pack(side="right")

        self.progress_bar = ctk.CTkProgressBar(
            bottom,
            orientation="horizontal",
            mode="determinate",
            height=8,
            corner_radius=4,
            fg_color=BG_SURFACE,
            progress_color=ACCENT_BLUE,
        )
        self.progress_bar.set(0)
        self.progress_bar.pack(fill="x", pady=(6, 0))

        self.select_tab("Data")
        self.update_controls()

    def select_tab(self, name):
        if name != "Aggregations" and self.current_tab == "Aggregations":
            self.aggregation_bar.dismiss_picker()
        if name != "Data" and self.current_tab == "Data":
            self.filter_bar.dismiss_picker()
            if self.filter_bar.editing_pill is not None:
                self.filter_bar.finish_edit(self.filter_bar.editing_pill)
                self.root.focus_set()
        self.current_tab = name
        self.tab_frames[name].tkraise()
        for tab_name, button in self.tab_buttons.items():
            active = tab_name == name
            _configure_changed(
                button,
                fg_color=ACCENT_BLUE if active else "transparent",
                hover_color=ACCENT_BLUE_HOVER if active else BG_BUTTON_HOVER,
                border_width=1 if active else 0,
                border_color=ACTIVE_RULE_BORDER if active else BG_SURFACE,
                text_color="#ffffff" if active else TEXT_SECONDARY,
                font=("Segoe UI", 12, "bold" if active else "normal"),
            )

    def button(
        self, parent, text, command, *, width=104, height=28, bold=False,
        primary=False, requirement="source", side="left", padx=(0, 6),
    ):
        control = _create_button(
            parent, text, command, width=width, height=height, bold=bold, primary=primary,
        )
        control.pack(side=side, padx=padx)
        self.actions.append((control, "button", requirement, primary))
        return control

    def select(
        self, parent, label, values=(), *, width=160, requirement="source",
        side="left", padx=(0, 12), command=None, tooltip=None,
    ):
        container = ctk.CTkFrame(parent, fg_color="transparent")
        container.pack(side=side, padx=padx)
        lbl = ctk.CTkLabel(
            container, text=label, font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY, anchor="w",
        )
        lbl.pack(side="left", padx=(0, 6))
        values_list = list(values)
        var = ctk.StringVar(value=values_list[0] if values_list else "")
        menu = _create_option_menu(
            container,
            var,
            values_list,
            width=width,
            command=command,
            height=26,
            state="normal" if requirement == "always" else "disabled",
        )
        menu.pack(side="left")
        if tooltip:
            add_hover_tip(lbl, tooltip)
            add_hover_tip(menu, tooltip)
        self.actions.append((menu, "menu", requirement, False))
        return menu

    def _build_data(self, parent):
        paned = ttk.PanedWindow(parent, orient="vertical", style="Dark.TPanedwindow")
        paned.pack(fill="both", expand=True)

        # Top Pane: Scope & Filters Card
        filter_card = _create_card(paned)
        paned.add(filter_card, weight=1)

        header = ctk.CTkFrame(filter_card, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(8, 6))
        ctk.CTkLabel(
            header, text="Scope & Filters", font=("Segoe UI", 12, "bold"), text_color=TEXT_SECTION, anchor="w",
        ).pack(side="left")
        self.filter_status = ctk.CTkLabel(
            header, text="All rows included", font=("Segoe UI", 11), text_color=TEXT_SECONDARY, anchor="w",
        )
        self.filter_bar = FilterBar(filter_card, self.filters_changed)
        self.add_filter_button = _create_button(
            header, "+ Filter", self.pick_filter_column, width=84, height=26, primary=True, state="disabled",
        )
        self.add_filter_button.pack(side="left", padx=(10, 0))
        self.filter_order_button = _create_button(
            header, "Filter order", self.open_filter_order, width=94, height=26, state="disabled",
        )
        self.filter_order_button.pack(side="left", padx=(6, 0))
        self.filter_status.pack(side="left", padx=(10, 8), fill="x", expand=True)
        self.filter_bar.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        # Bottom Pane: Data Preview Card
        preview_card = _create_card(paned)
        paned.add(preview_card, weight=3)

        preview_header = ctk.CTkFrame(preview_card, fg_color="transparent")
        preview_header.pack(fill="x", padx=12, pady=(8, 2))
        ctk.CTkLabel(
            preview_header, text="Data Preview", font=("Segoe UI", 12, "bold"), text_color=TEXT_SECTION, anchor="w",
        ).pack(side="left", padx=(0, 12))
        self.data_caption = ctk.CTkLabel(
            preview_header,
            text="Open a file to preview rows.",
            font=("Segoe UI", 11, "bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.data_caption.pack(side="left", fill="x", expand=True)

        self.clear_sort_button = _create_button(
            preview_header, "Clear sort", self.clear_data_sort, width=86, height=26, state="disabled",
        )
        self.clear_sort_button.pack(side="right", padx=(8, 0))
        ctk.CTkLabel(
            preview_header, text="Click headers to sort · Right-click cells to filter",
            font=("Segoe UI", 11), text_color=TEXT_SECONDARY,
        ).pack(side="right")

        self.data_grid = ResultGrid(preview_card, on_sort=self.cycle_data_sort, on_quick_filter=self.apply_quick_filter)
        self.data_grid.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def _build_analyses(self):
        self.profile_rows = ()
        self.profile_fields = analysis.PROFILE_FIELDS
        self.profile_string_lengths = tk.BooleanVar(self.root, value=False)
        self.profile_page = AnalysisPage(
            self,
            self.tab_frames["Profile"],
            "Column Profile",
            "Select the rows and statistics to summarize",
            "Summarize",
            self.run_profile,
            requirement="profile",
            run_width=116,
        )
        controls = self.profile_page.controls
        self.profile_rows_button = self.button(
            controls, "Rows", self.choose_profile_rows, width=156, height=28,
        )
        self.profile_fields_button = self.button(
            controls, "Columns", self.choose_profile_fields, width=156, height=28,
        )
        self.profile_lengths_checkbox = ctk.CTkCheckBox(
            controls, text="Use string lengths for statistics", variable=self.profile_string_lengths,
            command=self._profile_settings_changed, font=("Segoe UI", 11), text_color=TEXT_PRIMARY,
            fg_color=ACCENT_BLUE, hover_color=ACCENT_BLUE_HOVER, border_color=BORDER_INPUT,
            checkbox_width=18, checkbox_height=18, state="disabled",
        )
        self.profile_lengths_checkbox.pack(side="left", padx=(8, 0))
        add_hover_tip(self.profile_rows_button, "Choose the source columns to include as profile rows.")
        add_hover_tip(self.profile_fields_button, "Choose and reorder the profile statistics included in the table and report.")
        self._update_profile_selection_labels()

        self.aggregation_groups = ()
        self.aggregation_sort = ()
        self.requested_aggregation_sort = ()
        self.aggregation_sorting = False
        self.aggregation_limit = tk.StringVar(self.root, value=str(analysis.DEFAULT_GROUP_LIMIT))
        self.aggregations_page = AnalysisPage(
            self,
            self.tab_frames["Aggregations"],
            "Aggregations",
            "Group rows and calculate multiple statistics across the active scope",
            "Summarize",
            self.run_aggregations,
            requirement="aggregations",
            run_width=112,
            table_title="Aggregation Results", on_sort=self.cycle_aggregation_sort, on_clear_sort=self.clear_aggregation_sort,
        )
        controls = self.aggregations_page.controls
        row1 = ctk.CTkFrame(controls, fg_color="transparent")
        row1.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(row1, text="Group by:", font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY).pack(side="left", padx=(0, 6))
        self.group_button = self.button(row1, "Select columns", self.choose_aggregation_groups, width=224, requirement="group_columns")
        add_hover_tip(self.group_button, lambda: ", ".join(self.aggregation_groups))
        ctk.CTkLabel(row1, text="Show:", font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY).pack(side="left", padx=(8, 6))
        self.group_limit = ctk.CTkEntry(
            row1, width=82, height=28, corner_radius=6, border_width=1, font=("Segoe UI", 12),
            fg_color=BG_INPUT, border_color=BORDER_INPUT, text_color=TEXT_PRIMARY,
            textvariable=self.aggregation_limit,
        )
        self.group_limit.pack(side="left")
        self.actions.append((self.group_limit, "entry", "source", False))
        add_hover_tip(self.group_limit, "Enter the number of groups to show. Blank defaults to 10.")
        self.aggregation_add_button = self.button(
            row1, "+ Aggregation", lambda: self.aggregation_bar.pick_column(self.aggregation_add_button, self.aggregation_bar.add),
            width=118, primary=True, padx=(12, 0),
        )
        self.aggregation_bar = AggregationBar(controls, self._aggregation_settings_changed)
        self.aggregation_bar.pack(fill="x")
        self.aggregation_limit.trace_add("write", lambda *_: self._aggregation_settings_changed(reset_sort=False))

        self.distribution_page = AnalysisPage(
            self,
            self.tab_frames["Distribution"],
            "Numeric Distribution",
            "Equal-width histogram across finite numeric values",
            "Show Distribution",
            self.run_distribution,
            requirement="numeric",
            run_width=146,
            chart=True,
        )
        dist_controls = self.distribution_page.controls
        self.distribution_field = self.select(dist_controls, "Numeric column:", width=220, requirement="numeric")
        self.bin_count = self.select(
            dist_controls, "Bins:", ("20", "10", "30", "50"), width=86, requirement="numeric", padx=(0, 0),
        )

        self.correlation_page = AnalysisPage(
            self,
            self.tab_frames["Correlation"],
            "Pearson Correlation",
            "Linear correlation across finite numeric pairs",
            "Calculate Correlation",
            self.run_correlation,
            requirement="pair",
            run_width=162,
            chart=True,
        )
        corr_controls = self.correlation_page.controls
        self.x = self.select(corr_controls, "X column:", width=220, requirement="pair")
        self.y = self.select(corr_controls, "Y column:", width=220, requirement="pair", padx=(0, 0))

        self.pages = (self.profile_page, self.aggregations_page, self.distribution_page, self.correlation_page)

    def _build_report(self, parent):
        # Top Card: Report Details
        builder_card = _create_card(parent)
        builder_card.pack(fill="x", pady=(0, 8))

        header = ctk.CTkFrame(builder_card, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(8, 6))
        ctk.CTkLabel(
            header, text="Report Builder", font=("Segoe UI", 12, "bold"), text_color=TEXT_SECTION, anchor="w",
        ).pack(side="left")
        self.report_caption = ctk.CTkLabel(
            header, text="Add results from any analysis tab.", font=("Segoe UI", 11), text_color=TEXT_SECONDARY, anchor="w",
        )
        self.report_caption.pack(side="left", padx=(10, 0), fill="x", expand=True)
        self.button(
            header, "Save HTML Report...", self.save_report, width=155, height=28,
            primary=True, requirement="report", side="right", padx=(0, 0),
        )

        title_row = ctk.CTkFrame(builder_card, fg_color="transparent")
        title_row.pack(fill="x", padx=12, pady=(0, 10))
        ctk.CTkLabel(
            title_row, text="Title:", font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY,
        ).pack(side="left", padx=(0, 8))
        self.title = ctk.CTkEntry(
            title_row,
            height=28,
            corner_radius=6,
            border_width=1,
            font=("Segoe UI", 12),
            fg_color=BG_DISABLED,
            border_color=BORDER_DISABLED,
            text_color=TEXT_MUTED,
            placeholder_text="Report title",
            placeholder_text_color=TEXT_MUTED,
            state="disabled",
        )
        self.title.pack(side="left", fill="x", expand=True)
        self.actions.append((self.title, "entry", "source", False))

        # Split Pane: Included Sections + Report Notes
        paned = ttk.PanedWindow(parent, orient="vertical", style="Dark.TPanedwindow")
        paned.pack(fill="both", expand=True)

        sections_card = _create_card(paned)
        paned.add(sections_card, weight=3)

        sec_header = ctk.CTkFrame(sections_card, fg_color="transparent")
        sec_header.pack(fill="x", padx=12, pady=(8, 6))
        ctk.CTkLabel(
            sec_header, text="Included Sections", font=("Segoe UI", 12, "bold"), text_color=TEXT_SECTION, anchor="w",
        ).pack(side="left")
        self.remove_section_btn = self.button(
            sec_header, "Remove", self.remove_section, width=78, height=26,
            requirement="report_selection", side="right", padx=(6, 0),
        )
        self.move_down_btn = self.button(
            sec_header, "Move Down", lambda: self.move_section(1), width=92, height=26,
            requirement="report_selection", side="right", padx=(6, 0),
        )
        self.move_up_btn = self.button(
            sec_header, "Move Up", lambda: self.move_section(-1), width=82, height=26,
            requirement="report_selection", side="right", padx=(0, 0),
        )

        self.report_list = ScrollableList(sections_card, height=160)
        self.report_list.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.report_list.set_empty("No sections added yet. Run an analysis and click 'Add to Report'.")

        notes_card = _create_card(paned)
        paned.add(notes_card, weight=2)

        notes_header = ctk.CTkFrame(notes_card, fg_color="transparent")
        notes_header.pack(fill="x", padx=12, pady=(8, 4))
        ctk.CTkLabel(
            notes_header, text="Report Notes", font=("Segoe UI", 12, "bold"), text_color=TEXT_SECTION, anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            notes_header,
            text="Optional notes displayed at the top of the HTML report",
            font=("Segoe UI", 11),
            text_color=TEXT_MUTED,
            anchor="e",
        ).pack(side="right")

        self.notes = ctk.CTkTextbox(
            notes_card,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=6,
            text_color=TEXT_PRIMARY,
            font=("Segoe UI", 12),
            wrap="word",
            scrollbar_button_color=SCROLLBAR_BTN,
            scrollbar_button_hover_color=SCROLLBAR_HOVER,
        )
        self.notes.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.notes.configure(state="disabled")

    def update_controls(self):
        working = self.active is not None
        busy = working or self.filter_after is not None
        columns = self.source.columns if self.source else ()
        numeric = sum(col.numeric for col in columns)
        has_selection = (
            self.selected_section is not None and 0 <= self.selected_section < len(self.sections)
        )
        available = {
            "always": True,
            "source": bool(columns),
            "profile": bool(columns and self.profile_rows and self.profile_fields),
            "group_columns": any(col.scalar for col in columns),
            "aggregations": bool(self.aggregation_groups and self.aggregation_bar.pills),
            "numeric": numeric > 0,
            "pair": numeric > 1,
            "report": bool(self.sections),
            "report_selection": has_selection,
        }
        for control, kind, requirement, primary in self.actions:
            state = "normal" if available[requirement] and not busy else "disabled"
            if kind == "button":
                _set_button_state(control, state, primary=primary)
            elif kind == "entry":
                _set_entry_state(control, state)
            elif kind == "menu":
                _set_option_menu_state(control, state)

        _configure_changed(self.profile_lengths_checkbox, state="normal" if columns and not busy else "disabled")
        self.aggregation_bar.set_enabled(bool(columns and not busy))
        aggregation_sort_enabled = self.aggregations_page.section is not None and (
            not busy or (self.aggregation_sorting and working and not self.active.cancelled.is_set())
        )
        self.aggregations_page.table.set_actions_enabled(aggregation_sort_enabled)
        _set_button_state(
            self.aggregations_page.clear_sort_button,
            "normal" if aggregation_sort_enabled and self.requested_aggregation_sort else "disabled",
        )

        notes_state = "normal" if bool(columns) and not busy else "disabled"
        if str(self.notes._textbox.cget("state")) != notes_state:
            self.notes.configure(
                state=notes_state,
                fg_color=BG_SURFACE if notes_state == "normal" else BG_DISABLED,
                text_color=TEXT_PRIMARY if notes_state == "normal" else TEXT_MUTED,
            )

        for page in self.pages:
            has_section = page.section is not None
            already_added = has_section and any(existing is page.section for existing in self.sections)
            state = "normal" if has_section and not busy else "disabled"
            _configure_changed(page.add, text="In Report ✓" if already_added else "Add to Report")
            _set_button_state(page.add, state, active=already_added)

        filter_enabled = bool(columns) and (
            not working or (self.previewing_filters and not self.active.cancelled.is_set())
        )
        _set_button_state(self.add_filter_button, "normal" if filter_enabled else "disabled", primary=True)
        _set_button_state(self.filter_order_button, "normal" if filter_enabled else "disabled")
        self.filter_bar.set_enabled(filter_enabled)
        self.data_grid.set_actions_enabled(filter_enabled)
        _set_button_state(self.clear_sort_button, "normal" if filter_enabled and self.requested_sort else "disabled")
        _set_cancel_state(self.cancel_button, working and not self.active.cancelled.is_set())
        self._update_nav_badges()

    def _update_nav_badges(self):
        report_label = f"Report ({len(self.sections)})" if self.sections else "Report"
        _configure_changed(self.tab_buttons["Report"], text=report_label)
        if self.scope is None:
            _configure_changed(self.scope_pill, text="No dataset loaded", text_color=TEXT_MUTED)
        elif self.scope.active_filters:
            count = len(self.scope.active_filters)
            _configure_changed(
                self.scope_pill,
                text=f"Scope: {self.scope_rows:,} rows ({count} filter{'s' if count != 1 else ''})",
                text_color=STATUS_INFO,
            )
        else:
            _configure_changed(
                self.scope_pill,
                text=f"Scope: All {self.scope_rows:,} rows",
                text_color=TEXT_SECONDARY,
            )

    def _start(self, label, work, on_success, *, database=True, on_failure=None):
        if self.active is not None:
            return
        started = perf_counter()
        operation = self.active = analysis.Operation()
        result = SimpleQueue()
        self.update_controls()
        self.status.configure(text=label, text_color=STATUS_INFO)
        self.progress_bar.configure(mode="indeterminate")
        self.progress_bar.start()

        def run():
            try:
                if database:
                    with operation.connect() as con:
                        output = work(con)
                else:
                    output = work(operation)
                result.put((True, output))
            except Exception as exc:
                result.put((False, exc))

        def poll():
            try:
                succeeded, value = result.get_nowait()
            except Empty:
                if self.root.winfo_exists():
                    self.root.after(25, poll)
                return
            elapsed = perf_counter() - started
            self.active = None
            if self.closing or not self.root.winfo_exists():
                if self.root.winfo_exists():
                    self.progress_bar.stop()
                    self.root.destroy()
                return
            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate")
            cancelled = operation.cancelled.is_set()
            if not succeeded or (on_failure is not None and cancelled):
                self.progress_bar.set(0.0)
                if on_failure is not None:
                    on_failure(value, cancelled)
                elif cancelled:
                    self.status.configure(text="Operation cancelled.", text_color=TEXT_SECONDARY)
                else:
                    self.status.configure(text=f"Operation failed: {value}", text_color=STATUS_ERR)
                    messagebox.showerror("Data Analysis Tool", str(value), parent=self.root)
            else:
                self.progress_bar.set(1.0)
                on_success(value, elapsed)
            self.update_controls()

        threading.Thread(target=run, daemon=True).start()
        self.root.after(25, poll)

    def cancel(self):
        if self.active is not None:
            if self.previewing_filters:
                self._cancel_filter_timer()
            self.active.cancel()
            self.status.configure(text="Cancelling operation...", text_color=STATUS_ERR)
            self.update_controls()

    def close(self):
        if self.active is None:
            self.root.destroy()
            return
        if not messagebox.askyesno(
            "Operation Running",
            "An analysis operation is currently running. Cancel and close the window?",
            parent=self.root,
        ):
            return
        self.closing = True
        self.cancel()

    def choose_source(self):
        path = filedialog.askopenfilename(title="Open a dataset", filetypes=DATASETS, parent=self.root)
        if path:
            self.open_path(path)

    def reload_source(self):
        if self.source is not None:
            self.open_path(self.source.path)

    def _source_option_changed(self, _choice=None):
        if self.source is not None and self.source.path.suffix.lower() != ".parquet":
            self.reload_source()

    def open_path(self, path):
        if self.filter_after is not None:
            return
        delimiter, header = self.delimiter.get(), self.header_choice.get()

        def load(con):
            scope = analysis.Scope(analysis.open_source(con, path, delimiter, header))
            return scope, analysis.preview(con, scope)

        self._start("Inspecting schema, row count, and preview...", load, self._loaded)

    def _fill(self, menu, values, *, index=0, retain=False):
        values = list(values)
        previous = menu.get()
        menu.configure(values=values)
        if not values:
            menu.set("")
        elif not retain or previous not in values:
            menu.set(values[min(index, len(values) - 1)])

    def _loaded(self, payload, elapsed):
        scope, result = payload
        different_source = self.source != scope.source
        self.source = scope.source
        self.filter_error = ""
        self.requested_sort = ()
        self.filter_bar.set_columns(self.source.columns)
        if different_source:
            self.sections.clear()
            self.selected_section = None
            _set_entry_state(self.title, "normal")
            self.title.delete(0, "end")
            self.title.insert(0, f"{self.source.path.stem} analysis")
            self.notes.configure(state="normal")
            self.notes.delete("1.0", "end")
            self._render_report_list()

        columns = self.source.columns
        if different_source:
            self.profile_rows = tuple(col.name for col in columns)
        self._update_profile_selection_labels()
        self.source_label.configure(
            text=f"{self.source.path.name}  ({self.source.row_count:,} total rows, {len(columns):,} cols)",
            text_color=TEXT_PRIMARY,
        )
        self.aggregation_groups = tuple(col.name for col in columns if col.scalar)[:1]
        self.aggregation_sort = self.requested_aggregation_sort = ()
        self.aggregation_bar.set_columns(columns)
        self._update_aggregation_group_label()
        numeric = tuple(col.name for col in columns if col.numeric)
        self._fill(self.distribution_field, numeric)
        self._fill(self.x, numeric)
        self._fill(self.y, numeric, index=1)
        self._show_scope(scope, result)
        self.select_tab("Data")

        duration = format_duration(elapsed)
        if self.source.fallback_columns:
            names = ", ".join(self.source.fallback_columns[:3])
            more = len(self.source.fallback_columns) - 3
            if more > 0:
                names += f" and {more} more"
            self.status.configure(
                text=f"Loaded in {duration}. Read {names} as text after validating CSV types.",
                text_color=STATUS_INFO,
            )
        else:
            self.status.configure(text=f"Loaded in {duration}.", text_color=STATUS_OK)

    def _show_scope(self, scope, result, sort_order=(), *, clear_analyses=True, preserve_horizontal=False):
        self.scope = scope
        self.data_sort = sort_order
        self.scope_rows, table = result
        col_types = {col.name: col.data_type for col in scope.source.columns}
        self.data_grid.show(
            table, column_types=col_types, fallback_columns=scope.source.fallback_columns,
            sort_order=sort_order, preserve_horizontal=preserve_horizontal,
        )
        if clear_analyses:
            for page in self.pages:
                page.clear()
        applied = len(scope.active_filters)
        shown = min(self.scope_rows, analysis.PREVIEW_LIMIT)
        self.data_caption.configure(
            text=f"Showing first {shown:,} of {self.scope_rows:,} rows   |   Applied filters: {applied}",
            text_color=TEXT_PRIMARY,
        )
        self._refresh_filter_status()

    def _refresh_filter_status(self):
        if self.scope is None:
            return
        applied = len(self.scope.active_filters)
        if self.filter_error:
            text, color = self.filter_error, STATUS_ERR
        elif (self.filter_after is not None or self.previewing_filters) and self.filter_bar.scope(self.source) != self.scope:
            text, color = "Updating filters...", STATUS_INFO
        elif applied:
            text = f"{applied} active ({self.scope_rows:,} matching rows)"
            color = STATUS_OK
        else:
            text, color = "All rows included", TEXT_SECONDARY
        _configure_changed(self.filter_status, text=text, text_color=color)

    def pick_filter_column(self):
        self.filter_bar.pick_filter(self.add_filter_button)

    def open_filter_order(self):
        self.filter_bar.dismiss_picker()
        if self.filter_bar.editing_pill is not None:
            self.filter_bar.finish_edit(self.filter_bar.editing_pill)
        FilterOrderDialog(self.root, self.filter_bar.display_order(), self.filter_bar.set_order)

    def cycle_data_sort(self, name):
        if not self.data_grid.actions_enabled:
            return
        self.filter_bar.dismiss_picker()
        if self.filter_bar.editing_pill is not None:
            self.filter_bar.finish_edit(self.filter_bar.editing_pill)
        self.requested_sort = _cycle_sort_order(self.requested_sort, name)
        self.filters_changed()
        self.update_controls()

    def clear_data_sort(self):
        self.requested_sort = ()
        self.filters_changed()
        self.update_controls()

    def apply_quick_filter(self, rule):
        if not self.data_grid.actions_enabled:
            return
        self.filter_bar.dismiss_picker()
        if self.filter_bar.editing_pill is not None:
            self.filter_bar.finish_edit(self.filter_bar.editing_pill)
        self.filter_bar.add(self.source.column(rule.column), rule)

    def _cancel_filter_timer(self):
        if self.filter_after is not None:
            self.root.after_cancel(self.filter_after)
            self.filter_after = None

    def filters_changed(self):
        was_pending = self.filter_after is not None
        had_error = bool(self.filter_error)
        self._cancel_filter_timer()
        self.filter_error = ""
        if self.filter_bar.scope(self.source) != self.scope or self.requested_sort != self.data_sort:
            self.filter_after = self.root.after_idle(self._flush_filters)
        elif had_error and not self.previewing_filters:
            self.status.configure(text="Filters up to date.", text_color=TEXT_SECONDARY)
        self._refresh_filter_status()
        if was_pending != (self.filter_after is not None):
            self.update_controls()

    def _flush_filters(self):
        self.filter_after = None
        if self.active is not None:
            return
        scope = self.filter_bar.scope(self.source)
        sort_order = self.requested_sort
        scope_changed = scope != self.scope
        if not scope_changed and sort_order == self.data_sort:
            self._refresh_filter_status()
            self.update_controls()
            return

        def finish(result=None, error=None, cancelled=False):
            self.previewing_filters = False
            latest = self.filter_bar.scope(self.source)
            if cancelled:
                self.requested_sort = self.data_sort
                if latest != self.scope:
                    self.filter_error = "Filter update cancelled. Showing the last applied scope."
                self.status.configure(text="Preview update cancelled.", text_color=TEXT_SECONDARY)
            elif latest != scope or self.requested_sort != sort_order:
                if self.filter_after is None:
                    if latest != self.scope or self.requested_sort != self.data_sort:
                        self._flush_filters()
                    else:
                        self.status.configure(text="Preview up to date.", text_color=TEXT_SECONDARY)
            elif error is not None:
                self.requested_sort = self.data_sort
                if scope_changed:
                    self.filter_error = "Invalid filter. Showing the last applied scope."
                self.status.configure(text=str(error), text_color=STATUS_ERR)
            else:
                self._show_scope(scope, result, sort_order, clear_analyses=scope_changed, preserve_horizontal=True)
                message = f"{self.scope_rows:,} rows match the applied filters." if scope_changed else "Preview sorted."
                self.status.configure(
                    text=message, text_color=STATUS_OK,
                )
            self._refresh_filter_status()

        self.previewing_filters = True
        self._start(
            "Updating filters..." if scope_changed else "Sorting data preview...",
            lambda con: analysis.preview(con, scope, sort_order),
            lambda result, _elapsed: finish(result=result),
            on_failure=lambda error, cancelled: finish(error=error, cancelled=cancelled),
        )

    def run_page(self, page, analyze, *args):
        if self.scope is None:
            return
        scope = self.scope
        has_chart = page.chart is not None

        def work(con):
            section = make_section(analyze(con, scope, *args))
            preview_image = render_chart(section.analysis.chart, dark=True) if has_chart else None
            return section, preview_image

        def show(payload, elapsed):
            page.show(payload)
            self.status.configure(text=f"Completed in {format_duration(elapsed)}.", text_color=STATUS_OK)

        self._start("Analyzing the applied scope...", work, show)

    def _update_profile_selection_labels(self):
        total_rows = len(self.source.columns) if self.source else 0
        self.profile_rows_button.configure(text=f"Rows ({len(self.profile_rows)}/{total_rows})")
        self.profile_fields_button.configure(text=f"Columns ({len(self.profile_fields)}/{len(analysis.PROFILE_FIELDS)})")

    def _profile_settings_changed(self):
        self._update_profile_selection_labels()
        self.profile_page.clear()
        self.update_controls()

    def choose_profile_rows(self):
        def apply(selected):
            if selected != self.profile_rows:
                self.profile_rows = selected
                self._profile_settings_changed()

        ProfileSelectionDialog(
            self.root, "Profile rows — source columns", tuple(col.name for col in self.source.columns),
            self.profile_rows, apply, searchable=True,
        )

    def choose_profile_fields(self):
        def apply(selected):
            if selected != self.profile_fields:
                self.profile_fields = selected
                self._profile_settings_changed()

        ProfileSelectionDialog(
            self.root, "Profile columns — statistics", analysis.PROFILE_FIELDS, self.profile_fields, apply,
        )

    def run_profile(self):
        self.run_page(
            self.profile_page, analysis.profile, self.profile_rows, self.profile_fields, self.profile_string_lengths.get(),
        )

    def _update_aggregation_group_label(self):
        label = ", ".join(self.aggregation_groups)
        if len(label) > 27:
            label = f"{label[:24]}… ({len(self.aggregation_groups)})"
        self.group_button.configure(text=label or "Select columns")

    def choose_aggregation_groups(self):
        self.aggregation_bar.dismiss_picker()

        def apply(selected):
            if selected != self.aggregation_groups:
                self.aggregation_groups = selected
                self._aggregation_settings_changed()

        ProfileSelectionDialog(
            self.root, "Group by — source columns", tuple(col.name for col in self.source.columns if col.scalar),
            self.aggregation_groups, apply, searchable=True,
        )

    def _aggregation_settings_changed(self, *, reset_sort=True):
        self._update_aggregation_group_label()
        if reset_sort:
            self.aggregation_sort = self.requested_aggregation_sort = ()
        self.aggregations_page.clear()
        self.update_controls()

    def run_aggregations(self):
        self._run_aggregations()

    def cycle_aggregation_sort(self, name):
        if self.aggregations_page.table.actions_enabled:
            self.requested_aggregation_sort = _cycle_sort_order(self.requested_aggregation_sort, name)
            self._run_aggregations(sort_only=True)
            self.update_controls()

    def clear_aggregation_sort(self):
        self.requested_aggregation_sort = ()
        self._run_aggregations(sort_only=True)
        self.update_controls()

    def _run_aggregations(self, *, sort_only=False):
        if self.scope is None or self.active is not None:
            return
        self.aggregation_bar.dismiss_picker()
        try:
            limit = analysis.group_limit(self.aggregation_limit.get())
        except ValueError as error:
            self.status.configure(text=str(error), text_color=STATUS_ERR)
            self.group_limit.focus_set()
            return
        scope = self.scope
        groups = self.aggregation_groups
        rules = self.aggregation_bar.rules()
        sort_order = self.requested_aggregation_sort
        self.aggregation_sorting = sort_only

        def work(con):
            return make_section(analysis.group_summary(con, scope, groups, rules, limit, sort_order))

        def finish(section=None, elapsed=0, error=None, cancelled=False):
            self.aggregation_sorting = False
            if cancelled:
                self.requested_aggregation_sort = self.aggregation_sort
                self.status.configure(text="Aggregation cancelled.", text_color=TEXT_SECONDARY)
            elif self.requested_aggregation_sort != sort_order:
                if self.requested_aggregation_sort != self.aggregation_sort:
                    self._run_aggregations(sort_only=True)
                else:
                    self.status.configure(text="Aggregation results up to date.", text_color=STATUS_SECONDARY)
            elif error is not None:
                self.requested_aggregation_sort = self.aggregation_sort
                self.status.configure(text=f"Aggregation failed: {error}", text_color=STATUS_ERR)
                messagebox.showerror("Data Analysis Tool", str(error), parent=self.root)
            else:
                self.aggregation_sort = sort_order
                self.aggregations_page.show((section, None), sort_order=sort_order, preserve_horizontal=sort_only)
                self.status.configure(text=f"Completed in {format_duration(elapsed)}.", text_color=STATUS_OK)

        self._start(
            "Sorting aggregations..." if sort_only else "Calculating aggregations...", work,
            lambda section, elapsed: finish(section=section, elapsed=elapsed),
            on_failure=lambda error, cancelled: finish(error=error, cancelled=cancelled),
        )

    def run_distribution(self):
        self.run_page(
            self.distribution_page,
            analysis.distribution,
            self.distribution_field.get(),
            int(self.bin_count.get()),
        )

    def run_correlation(self):
        self.run_page(self.correlation_page, analysis.correlation, self.x.get(), self.y.get())

    def add_section(self, section):
        if self.active is not None:
            return
        for index, existing in enumerate(self.sections):
            if existing is section:
                self.selected_section = index
                self._render_report_list()
                self.status.configure(text="Section is already included in the report.", text_color=STATUS_INFO)
                self.update_controls()
                return
        self.sections.append(section)
        self.selected_section = len(self.sections) - 1
        self._render_report_list()
        self.status.configure(text=f"{len(self.sections):,} section(s) in the report.", text_color=STATUS_OK)
        self.update_controls()

    def _select_report_section(self, index):
        self.selected_section = index
        self._render_report_list()
        self.update_controls()

    def _render_report_list(self):
        self.report_list.clear()
        if not self.sections:
            self.selected_section = None
            self.report_list.set_empty("No sections added yet. Run an analysis and click 'Add to Report'.")
            self.report_caption.configure(text="Add results from any analysis tab.")
            return

        if self.selected_section is None or not (0 <= self.selected_section < len(self.sections)):
            self.selected_section = len(self.sections) - 1

        for index, section in enumerate(self.sections):
            result = section.analysis
            filters = result.scope.filter_description()
            selected = index == self.selected_section
            card = ctk.CTkFrame(
                self.report_list.inner,
                fg_color=ACTIVE_RULE_BG if selected else BG_CARD,
                border_width=1,
                border_color=ACTIVE_RULE_BORDER if selected else BORDER_SUBTLE,
                corner_radius=6,
            )
            card.pack(
                fill="x",
                padx=6,
                pady=(6 if index == 0 else 3, 6 if index == len(self.sections) - 1 else 3),
            )
            order_lbl = ctk.CTkLabel(
                card,
                text=f"#{index + 1}",
                width=34,
                font=("Consolas", 11, "bold"),
                text_color=TEXT_SECTION,
                anchor="center",
            )
            order_lbl.pack(side="left", padx=(8, 4), pady=8)

            info = ctk.CTkFrame(card, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=(2, 10), pady=6)
            title_lbl = ctk.CTkLabel(
                info,
                text=result.title,
                font=("Segoe UI", 12, "bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            title_lbl.pack(fill="x")
            meta_lbl = ctk.CTkLabel(
                info,
                text=f"{result.row_count:,} rows analyzed  ·  {filters}",
                font=("Segoe UI", 11),
                text_color=TEXT_SECONDARY,
                anchor="w",
            )
            meta_lbl.pack(fill="x")

            for widget in (card, order_lbl, info, title_lbl, meta_lbl):
                widget.bind("<Button-1>", lambda _event, idx=index: self._select_report_section(idx))

        count = len(self.sections)
        self.report_caption.configure(text=f"{count:,} section{'s' if count != 1 else ''} included")

    def move_section(self, step):
        if self.selected_section is None:
            return
        old = self.selected_section
        new = old + step
        if 0 <= new < len(self.sections):
            self.sections.insert(new, self.sections.pop(old))
            self.selected_section = new
            self._render_report_list()
            self.update_controls()

    def remove_section(self):
        if self.selected_section is None or not (0 <= self.selected_section < len(self.sections)):
            return
        self.sections.pop(self.selected_section)
        if self.sections:
            self.selected_section = min(self.selected_section, len(self.sections) - 1)
        else:
            self.selected_section = None
        self._render_report_list()
        self.update_controls()

    def save_report(self):
        if self.active is not None or not self.sections:
            return
        source = self.source
        path = filedialog.asksaveasfilename(
            title="Save HTML report",
            defaultextension=".html",
            filetypes=[("HTML report", "*.html")],
            initialfile=f"{source.path.stem}_report.html",
            parent=self.root,
        )
        if not path:
            return
        title = self.title.get()
        notes = self.notes.get("1.0", "end-1c")
        sections = tuple(self.sections)

        def saved(destination, elapsed):
            self.status.configure(
                text=f"Saved {destination.name} in {format_duration(elapsed)}.",
                text_color=STATUS_OK,
            )

        self._start(
            "Writing HTML report...",
            lambda operation: write_report(path, source, title, notes, sections, check=operation.check),
            saved,
            database=False,
        )


def main():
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

    app = AnalysisApp(root)
    if HAS_DND:
        root.drop_target_register(DND_FILES)

        def drop(event):
            paths = root.tk.splitlist(event.data)
            if paths and app.active is None:
                app.open_path(paths[0].strip())

        root.dnd_bind("<<Drop>>", drop)

    def maximize(event):
        if event.widget is root:
            root.unbind("<Map>", binding)
            if root.tk.call("tk", "windowingsystem") == "x11":
                root.attributes("-zoomed", True)
            else:
                root.state("zoomed")

    binding = root.bind("<Map>", maximize, add="+")
    root.mainloop()
