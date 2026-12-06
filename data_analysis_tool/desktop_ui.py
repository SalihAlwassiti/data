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
TAB_NAMES = ("Data", "Profile", "Groups", "Distribution", "Correlation", "Report")
NULL_OPERATORS = ("Is NULL", "Is not NULL", "Is empty")


def _configure_changed(widget, **options):
    changes = {key: value for key, value in options.items() if widget.cget(key) != value}
    if changes:
        widget.configure(**changes)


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

    def __init__(self, master):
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

    def _show_cell(self, event):
        view = self.grid_view
        row = int(view.canvasy(event.y) // view.row_height)
        column = bisect_right(view.edges, view.canvasx(event.x)) - 1
        if 0 <= row < view.row_count and 0 <= column < len(view.columns):
            if self._inspector is not None and self._inspector.winfo_exists():
                self._inspector.destroy()
            self._inspector = CellInspector(
                self.winfo_toplevel(), self.names[column], row, view.columns[column][row],
            )

    def show(self, table=None, *, column_types=None, fallback_columns=()):
        self._hide_header_tip()
        self.header.delete("all")
        self.names = table.headers if table else ()
        self.column_types = dict(column_types) if column_types else {}
        self.fallback_columns = set(fallback_columns)

        if not self.names:
            self.edges = [0]
            self.header.configure(scrollregion=(0, 0, 0, self.header_height))
            self.grid_view.set_data([], [0], 0)
            return

        columns = list(zip(*table.rows)) if table and table.rows else [()] * len(self.names)
        edges = [0]
        y_center = self.header_height / 2.0
        for name, values in zip(self.names, columns, strict=True):
            dtype = self.column_types.get(name)
            tag = None
            tag_width = 0
            if dtype:
                tag = _short_type(dtype) + ("*" if name in self.fallback_columns else "")
                tag_width = self.type_font.measure(tag) + 12

            name_width = self.header_font.measure(name[:100]) + tag_width + 16
            widths = [name_width]
            widths.extend(self.row_font.measure(format_preview_cell(value)[:100]) + 14 for value in values[:40])
            width = max(84, min(320, max(widths)))

            x = edges[-1]
            self.header.create_rectangle(
                x, 0, x + width, self.header_height, fill=BG_HEADER_CELL, outline=BORDER_SUBTLE, width=1,
            )
            max_name_width = max(24, width - tag_width - 14)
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
                    x + width - 7, y_center, text=tag, font=self.type_font, fill=tag_color, anchor="e",
                )
            edges.append(x + width)

        self.edges = edges
        self.header.configure(scrollregion=(0, 0, edges[-1], self.header_height))
        self.header.xview_moveto(0)
        self.grid_view.set_data(columns, edges, len(table.rows) if table else 0)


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


class AnalysisPage:
    """Card-based analysis tab matching data_cleaning_tool's split-pane feel."""

    def __init__(
        self, app, parent, title, subtitle, run_label, run_command, *,
        requirement="source", run_width=132, chart=False,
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
            table_header, text=table_heading, font=("Segoe UI", 12, "bold"), text_color=TEXT_SECTION, anchor="w",
        ).pack(side="left")
        self.detail_title = ctk.CTkLabel(
            table_header, text="", font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY, anchor="w",
        )
        self.detail_title.pack(side="left", padx=(12, 0), fill="x", expand=True)

        self.detail = ctk.CTkLabel(
            table_card, text="", font=("Segoe UI", 11), text_color=TEXT_SECONDARY, anchor="w", justify="left",
        )
        self.detail.pack(fill="x", padx=12, pady=(0, 6))
        self.detail.bind("<Configure>", self._wrap_detail)

        self.table = ResultGrid(table_card)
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

    def show(self, payload):
        section, preview_image = payload
        self.section = section
        self.preview_image = preview_image
        result = section.analysis
        self.detail_title.configure(text=f"{result.title}  |  {result.row_count:,} rows analyzed")
        self.detail.configure(text=" ".join(result.notes))
        self.table.show(result.table)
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
        self.drafts = []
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
                width=98 if name != "Distribution" else 110,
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
        self.filter_status.pack(side="left", padx=(10, 0), fill="x", expand=True)

        self.apply_filters_btn = self.button(
            header, "Apply Filters", self.apply_filters, width=108, height=26,
            primary=True, side="right", padx=(8, 0),
        )
        self.clear_filters_btn = self.button(
            header, "Clear Filters", self.clear_filters, width=96, height=26,
            side="right", padx=(0, 0),
        )

        builder = ctk.CTkFrame(filter_card, fg_color="transparent")
        builder.pack(fill="x", padx=12, pady=(0, 8))
        self.filter_column = self.select(builder, "Column:", width=190)
        self.filter_operator = self.select(
            builder, "Condition:", analysis.OPERATORS, width=148,
            command=lambda _choice: self.update_controls(),
        )
        ctk.CTkLabel(
            builder, text="Value:", font=("Segoe UI", 11, "bold"), text_color=TEXT_PRIMARY,
        ).pack(side="left", padx=(0, 6))
        self.filter_value = ctk.CTkEntry(
            builder,
            width=200,
            height=26,
            corner_radius=6,
            border_width=1,
            font=("Consolas", 11),
            fg_color=BG_DISABLED,
            border_color=BORDER_DISABLED,
            text_color=TEXT_MUTED,
            placeholder_text="Filter value...",
            placeholder_text_color=TEXT_MUTED,
            state="disabled",
        )
        self.filter_value.pack(side="left", padx=(0, 10))
        self.filter_value.bind("<Return>", lambda _event: self.add_filter())
        self.actions.append((self.filter_value, "entry", "filter_value", False))
        self.button(builder, "+ Add Filter", self.add_filter, width=98, height=26, bold=True)

        self.filter_list = ScrollableList(filter_card, height=96)
        self.filter_list.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.filter_list.set_empty("No filters added. Dataset analyses run on all rows until filters are added and applied.")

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

        self.data_grid = ResultGrid(preview_card)
        self.data_grid.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def _build_analyses(self):
        self.profile_page = AnalysisPage(
            self,
            self.tab_frames["Profile"],
            "Column Profile",
            "Per-column completeness, distinct estimates, and numeric spread",
            "Run Profile",
            lambda: self.run_page(self.profile_page, analysis.profile),
            run_width=116,
        )
        ctk.CTkLabel(
            self.profile_page.controls,
            text=(
                "Computes NULLs, empty strings, approximate distinct counts, min/max, mean, "
                "approximate median, sample standard deviation, and non-finite counts for the active scope."
            ),
            font=("Segoe UI", 11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).pack(fill="x")

        self.groups_page = AnalysisPage(
            self,
            self.tab_frames["Groups"],
            "Group Summary",
            "Aggregate metrics and calendar trends across the active scope",
            "Summarize",
            self.run_groups,
            requirement="groups",
            run_width=112,
            chart=True,
        )
        row1 = ctk.CTkFrame(self.groups_page.controls, fg_color="transparent")
        row1.pack(fill="x", pady=(0, 6))
        self.group = self.select(
            row1, "Group by:", width=185, requirement="groups",
            command=lambda _choice: self._group_fields(),
        )
        self.method = self.select(
            row1, "Statistic:", analysis.METHODS, width=140, requirement="groups",
            command=lambda _choice: self._group_fields(),
        )
        self.measure = self.select(row1, "Measure:", width=185, requirement="measure", padx=(0, 0))

        row2 = ctk.CTkFrame(self.groups_page.controls, fg_color="transparent")
        row2.pack(fill="x")
        self.period = self.select(
            row2, "Date grouping:", analysis.PERIODS, width=124, requirement="period",
            tooltip="Calendar bucket when grouping by a date or timestamp column.",
        )
        self.group_order = self.select(row2, "Sort by:", analysis.ORDERS, width=155, requirement="groups")
        self.group_limit = self.select(
            row2, "Show:", ("20", "5", "10", "50", "100"), width=82, requirement="groups", padx=(0, 0),
        )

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

        self.pages = (self.profile_page, self.groups_page, self.distribution_page, self.correlation_page)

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
        busy = self.active is not None
        columns = self.source.columns if self.source else ()
        numeric = sum(col.numeric for col in columns)
        method = self.method.get()
        group = next((col for col in columns if col.name == self.group.get()), None)
        has_selection = (
            self.selected_section is not None and 0 <= self.selected_section < len(self.sections)
        )
        available = {
            "always": True,
            "source": bool(columns),
            "groups": group is not None,
            "measure": group is not None and method != "Count rows",
            "period": bool(group and group.calendar),
            "numeric": numeric > 0,
            "pair": numeric > 1,
            "report": bool(self.sections),
            "report_selection": has_selection,
            "filter_value": bool(columns) and self.filter_operator.get() not in NULL_OPERATORS,
        }
        for control, kind, requirement, primary in self.actions:
            state = "normal" if available[requirement] and not busy else "disabled"
            if kind == "button":
                _set_button_state(control, state, primary=primary)
            elif kind == "entry":
                _set_entry_state(control, state)
            elif kind == "menu":
                _set_option_menu_state(control, state)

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

        _set_cancel_state(self.cancel_button, busy and not self.active.cancelled.is_set())
        self._update_nav_badges()

    def _update_nav_badges(self):
        report_label = f"Report ({len(self.sections)})" if self.sections else "Report"
        _configure_changed(self.tab_buttons["Report"], text=report_label)
        if self.scope is None:
            _configure_changed(self.scope_pill, text="No dataset loaded", text_color=TEXT_MUTED)
        elif self.scope.filters:
            count = len(self.scope.filters)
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

    def _start(self, label, work, on_success, *, database=True):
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
            if not succeeded:
                self.progress_bar.set(0.0)
                if operation.cancelled.is_set():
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
        self.drafts.clear()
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
        self.source_label.configure(
            text=f"{self.source.path.name}  ({self.source.row_count:,} total rows, {len(columns):,} cols)",
            text_color=TEXT_PRIMARY,
        )
        self._fill(self.filter_column, (col.name for col in columns))
        self._fill(self.group, (col.name for col in columns if col.scalar))
        numeric = tuple(col.name for col in columns if col.numeric)
        self._fill(self.method, analysis.METHODS if numeric else analysis.METHODS[:2], retain=True)
        self._fill(self.distribution_field, numeric)
        self._fill(self.x, numeric)
        self._fill(self.y, numeric, index=1)
        self._group_fields()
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

    def _show_scope(self, scope, result):
        self.scope = scope
        self.scope_rows, table = result
        col_types = {col.name: col.data_type for col in scope.source.columns}
        self.data_grid.show(table, column_types=col_types, fallback_columns=scope.source.fallback_columns)
        for page in self.pages:
            page.clear()
        self._render_filters()

    def _render_filters(self):
        self.filter_list.clear()
        pending_edits = self.scope is not None and tuple(self.drafts) != self.scope.filters
        if not self.drafts:
            self.filter_list.set_empty(
                "No filters added. Dataset analyses run on all rows until filters are added and applied."
            )
        else:
            for index, rule in enumerate(self.drafts):
                row_frame = ctk.CTkFrame(
                    self.filter_list.inner,
                    fg_color=ACTIVE_RULE_BG if pending_edits else BG_CARD,
                    border_width=1,
                    border_color=ACTIVE_RULE_BORDER if pending_edits else BORDER_SUBTLE,
                    corner_radius=6,
                )
                row_frame.pack(fill="x", padx=6, pady=(4 if index == 0 else 2, 4 if index == len(self.drafts) - 1 else 2))

                ctk.CTkLabel(
                    row_frame,
                    text="WHERE" if index == 0 else "AND",
                    width=48,
                    font=("Consolas", 10, "bold"),
                    text_color=TEXT_SECTION,
                    anchor="w",
                ).pack(side="left", padx=(10, 6), pady=4)

                ctk.CTkLabel(
                    row_frame,
                    text=rule.description(),
                    font=("Consolas", 11),
                    text_color=TEXT_PRIMARY,
                    anchor="w",
                ).pack(side="left", fill="x", expand=True, pady=4)

                ctk.CTkLabel(
                    row_frame,
                    text="Pending" if pending_edits else "Applied",
                    font=("Segoe UI", 10, "bold"),
                    text_color=STATUS_INFO if pending_edits else STATUS_OK,
                ).pack(side="left", padx=(8, 10))

                remove_btn = _create_button(
                    row_frame, "Remove", lambda idx=index: self.remove_filter(idx),
                    width=68, height=22,
                )
                remove_btn.pack(side="right", padx=(0, 8), pady=4)

        if self.scope is not None:
            shown = min(self.scope_rows, analysis.PREVIEW_LIMIT)
            applied = len(self.scope.filters)
            self.data_caption.configure(
                text=f"Showing first {shown:,} of {self.scope_rows:,} rows   |   Applied filters: {applied}",
                text_color=TEXT_PRIMARY,
            )
            if pending_edits:
                self.filter_status.configure(
                    text=f"{len(self.drafts)} draft filter(s) — click Apply Filters to update scope",
                    text_color=STATUS_INFO,
                )
            elif applied:
                self.filter_status.configure(
                    text=f"{applied} filter{'s' if applied != 1 else ''} active ({self.scope_rows:,} matching rows)",
                    text_color=STATUS_OK,
                )
            else:
                self.filter_status.configure(text="All rows included", text_color=TEXT_SECONDARY)

    def add_filter(self):
        if self.source is None or self.active is not None:
            return
        op = self.filter_operator.get()
        rule = analysis.Filter(
            self.filter_column.get(),
            op,
            "" if op in NULL_OPERATORS else self.filter_value.get(),
        )
        self.drafts.append(rule)
        self._render_filters()

    def remove_filter(self, index):
        if self.active is not None or not (0 <= index < len(self.drafts)):
            return
        self.drafts.pop(index)
        self._render_filters()

    def clear_filters(self):
        if not self.drafts:
            return
        self.drafts.clear()
        self._render_filters()

    def apply_filters(self):
        if self.source is None:
            return
        scope = analysis.Scope(self.source, tuple(self.drafts))

        def show(result, elapsed):
            self._show_scope(scope, result)
            self.status.configure(
                text=f"{self.scope_rows:,} rows match the applied filters ({format_duration(elapsed)}).",
                text_color=STATUS_OK,
            )

        self._start("Applying filters...", lambda con: analysis.preview(con, scope), show)

    def _group_fields(self):
        if self.source is None:
            return
        measure_options = self.source.columns
        if self.method.get() not in ("Count rows", "Count values"):
            measure_options = [col for col in measure_options if col.numeric]
        self._fill(self.measure, (col.name for col in measure_options), retain=True)
        group = next((col for col in self.source.columns if col.name == self.group.get()), None)
        if not group or not group.calendar:
            self.period.set("As stored")
        self.update_controls()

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

    def run_groups(self):
        self.run_page(
            self.groups_page,
            analysis.group_summary,
            self.group.get(),
            self.method.get(),
            self.measure.get(),
            self.period.get(),
            self.group_order.get(),
            int(self.group_limit.get()),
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
            filters = " and ".join(rule.description() for rule in result.scope.filters) or "All rows"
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
