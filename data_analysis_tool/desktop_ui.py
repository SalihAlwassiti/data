import io
from pathlib import Path
from queue import Empty, SimpleQueue
import threading
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

import customtkinter as ctk

from data_cleaning_tool.preview_table import PreviewGrid

from . import analysis
from .reporting import display_value, make_section, write_report


BG = "#242424"
PANEL = "#2b2b2b"
SURFACE = "#1b1d1f"
HEADER = "#30343a"
INPUT = "#373b40"
BORDER = "#454a52"
TEXT = "#dce4ee"
MUTED = "#a7b2c2"
BLUE = "#1f6aa5"
INFO = "#8dc5fb"
SUCCESS = "#6edcb3"
ERROR = "#fca5a5"
DATASETS = [
    ("Data files", "*.parquet *.csv *.tsv *.csv.gz *.tsv.gz"),
    ("Parquet", "*.parquet"),
    ("Delimited text", "*.csv *.tsv *.csv.gz *.tsv.gz"),
]


def _style(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(
        "Analysis.TCombobox", fieldbackground=INPUT, background=INPUT, foreground=TEXT,
        bordercolor=BORDER, lightcolor=INPUT, darkcolor=INPUT, arrowcolor=TEXT, padding=4,
    )
    style.map("Analysis.TCombobox", fieldbackground=[("readonly", INPUT), ("disabled", SURFACE)],
              foreground=[("readonly", TEXT), ("disabled", MUTED)])
    style.configure("Analysis.Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=TEXT,
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, rowheight=25)
    style.configure("Analysis.Treeview.Heading", background=HEADER, foreground=TEXT, relief="flat")
    style.map("Analysis.Treeview", background=[("selected", "#254e6c")], foreground=[("selected", TEXT)])
    root.option_add("*TCombobox*Listbox.background", INPUT)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", BLUE)
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")


class ResultGrid(ctk.CTkFrame):
    def __init__(self, master):
        super().__init__(master, fg_color=SURFACE, border_width=1, border_color=BORDER)
        self.row_font = tkfont.Font(self, family="Segoe UI", size=10)
        self.header_font = tkfont.Font(self, family="Segoe UI", size=10, weight="bold")
        self.header = tk.Canvas(self, height=29, bg=HEADER, highlightthickness=0, xscrollincrement=1)
        self.grid_view = PreviewGrid(self, self.row_font, 25, bg=SURFACE, highlightthickness=0)
        self.horizontal = ctk.CTkScrollbar(self, orientation="horizontal", command=self.grid_view.xview)
        self.vertical = ctk.CTkScrollbar(self, orientation="vertical", command=self.grid_view.yview)
        self.grid_view.configure(xscrollcommand=self._xview, yscrollcommand=self._yview)
        self.header.grid(row=0, column=0, sticky="ew", padx=(3, 0), pady=(3, 0))
        self.grid_view.grid(row=1, column=0, sticky="nsew", padx=(3, 0))
        self.vertical.grid(row=1, column=1, sticky="ns", padx=3)
        self.horizontal.grid(row=2, column=0, sticky="ew", padx=(3, 0))
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        for widget in (self.grid_view, self.header):
            for event in ("<Shift-MouseWheel>", "<Shift-Button-4>", "<Shift-Button-5>"):
                widget.bind(event, self._wheel_x)
        self.grid_view.bind("<Double-Button-1>", self._show_cell)

    def _xview(self, first, last):
        self.horizontal.set(first, last)
        self.header.xview_moveto(first)
        self.grid_view.schedule_draw()

    def _yview(self, first, last):
        self.vertical.set(first, last)
        self.grid_view.schedule_draw()

    def _wheel_x(self, event):
        direction = -1 if event.num == 4 or (event.num != 5 and event.delta > 0) else 1
        self.grid_view.xview_scroll(direction * 125, "units")
        return "break"

    def _show_cell(self, event):
        from bisect import bisect_right

        view = self.grid_view
        row = int(view.canvasy(event.y) // view.row_height)
        column = bisect_right(view.edges, view.canvasx(event.x)) - 1
        if 0 <= row < view.row_count and 0 <= column < len(view.columns):
            messagebox.showinfo(
                self.names[column], display_value(view.columns[column][row]), parent=self.winfo_toplevel(),
            )

    def show(self, table=None):
        self.header.delete("all")
        self.names = table.headers if table else ()
        columns = list(zip(*table.rows)) if table and table.rows else [()] * len(self.names)
        edges = [0]
        for name, values in zip(self.names, columns, strict=True):
            widths = [self.header_font.measure(name[:100])]
            widths.extend(self.row_font.measure(display_value(value)[:100]) for value in values[:16])
            width = max(100, min(280, max(widths) + 20))
            x = edges[-1]
            short = name if self.header_font.measure(name[:100]) <= width - 12 else self.grid_view.fit_text(name, width - 12)
            self.header.create_text(x + 7, 14, text=short, font=self.header_font, fill=TEXT, anchor="w")
            self.header.create_line(x + width - 1, 5, x + width - 1, 24, fill=BORDER)
            edges.append(x + width)
        self.header.configure(scrollregion=(0, 0, edges[-1], 29))
        self.grid_view.set_data(columns, edges, len(table.rows) if table else 0)


class ChartPanel(ctk.CTkFrame):
    def __init__(self, master):
        super().__init__(master, fg_color=SURFACE)
        self.canvas = tk.Canvas(self, bg=SURFACE, highlightthickness=0)
        scrollbar = ctk.CTkScrollbar(self, orientation="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set, yscrollincrement=12)
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        scrollbar.grid(row=0, column=1, sticky="ns", padx=4)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.canvas.bind("<Configure>", lambda _event: self._schedule())
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Button-4>", self._wheel)
        self.canvas.bind("<Button-5>", self._wheel)
        self.original = None
        self.photo = None
        self.job = None
        self.render_width = None

    def _wheel(self, event):
        direction = -1 if event.num == 4 or (event.num != 5 and event.delta > 0) else 1
        self.canvas.yview_scroll(direction * 3, "units")
        return "break"

    def show(self, content):
        if content:
            from PIL import Image

            self.original = Image.open(io.BytesIO(content))
        else:
            self.original = None
        self.render_width = None
        self.canvas.yview_moveto(0)
        self._schedule()

    def _schedule(self):
        if self.job is None:
            self.job = self.after_idle(self._redraw)

    def _redraw(self):
        self.job = None
        width = self.canvas.winfo_width()
        if width <= 1 or width == self.render_width:
            return
        self.render_width = width
        self.canvas.delete("all")
        if self.original is None:
            self.photo = None
            self.canvas.configure(scrollregion=(0, 0, 0, 0))
            return
        from PIL import Image, ImageTk

        target = min(width - 8, self.original.width)
        height = max(1, round(self.original.height * target / self.original.width))
        if target <= 0:
            return
        image = self.original.resize((target, height), Image.Resampling.LANCZOS)
        self.photo = ImageTk.PhotoImage(image, master=self.canvas)
        self.canvas.create_image(width / 2, 4, image=self.photo, anchor="n")
        self.canvas.configure(scrollregion=(0, 0, width, height + 8))


class AnalysisPage:
    def __init__(self, app, parent, chart=False):
        self.app = app
        self.section = None
        self.toolbar = ctk.CTkFrame(parent, fg_color="transparent")
        self.toolbar.pack(fill="x", pady=(2, 6))
        self.detail = ctk.CTkLabel(parent, text="", text_color=MUTED, anchor="w", justify="left")
        self.detail.pack(fill="x", padx=3, pady=(0, 8))
        self.detail.bind("<Configure>", self._wrap_detail)
        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.pack(fill="both", expand=True)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=2 if chart else 1)
        self.table = ResultGrid(body)
        self.table.grid(row=0, column=0, sticky="nsew", padx=(0, 6) if chart else 0)
        self.chart = ChartPanel(body) if chart else None
        if self.chart is not None:
            body.grid_columnconfigure(1, weight=3)
            self.chart.grid(row=0, column=1, sticky="nsew")
        self.add = ctk.CTkButton(self.toolbar, text="Add to report", width=120, command=self.add_to_report, state="disabled")
        self.add.pack(side="right", padx=(8, 0))
        self.clear()

    def _wrap_detail(self, event):
        width = max(100, event.width - 10)
        if self.detail.cget("wraplength") != width:
            self.detail.configure(wraplength=width)

    def clear(self):
        self.section = None
        self.detail.configure(text="")
        self.table.show()
        if self.chart:
            self.chart.show(None)

    def show(self, section):
        self.section = section
        result = section.analysis
        self.detail.configure(text=f"{result.title}  ·  {result.row_count:,} rows analyzed\n" + " ".join(result.notes))
        self.table.show(result.table)
        if self.chart:
            self.chart.show(section.image)

    def add_to_report(self):
        if self.section is not None:
            self.app.add_section(self.section)


class AnalysisApp:
    def __init__(self, root):
        self.root = root
        self.source = None
        self.scope = None
        self.drafts = []
        self.sections = []
        self.active = None
        self.closing = False
        self.actions = []
        _style(root)
        root.configure(fg_color=BG)
        root.title("Data Analysis Tool")
        root.geometry("1420x820")
        root.minsize(1100, 620)
        root.protocol("WM_DELETE_WINDOW", self.close)

        top = ctk.CTkFrame(root, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(14, 8))
        self.open_button = self.button(top, "Open data file", self.choose_source, requirement="always")
        self.reload_button = self.button(top, "Reload", self.reload_source)
        self.source_label = ctk.CTkLabel(top, text="Choose a CSV, TSV, or Parquet file", anchor="w", text_color=MUTED)
        self.source_label.pack(side="left", padx=12, fill="x", expand=True)
        self.header_choice = self.select(top, "CSV header", analysis.HEADERS, width=12, requirement="always")
        self.delimiter = self.select(top, "Delimiter", analysis.DELIMITERS, width=12, requirement="always")
        for control in (self.header_choice, self.delimiter):
            control.bind("<<ComboboxSelected>>", self._source_option_changed)

        self.tabs = ctk.CTkTabview(root, fg_color=PANEL, border_width=1, border_color=BORDER)
        self.tabs.pack(fill="both", expand=True, padx=18, pady=(0, 7))
        for name in ("Data", "Profile", "Groups", "Distribution", "Correlation", "Report"):
            self.tabs.add(name)
        self._build_data(self.tabs.tab("Data"))
        self._build_analyses()
        self._build_report(self.tabs.tab("Report"))

        footer = ctk.CTkFrame(root, fg_color="transparent")
        footer.pack(fill="x", padx=18, pady=(0, 12))
        self.cancel_button = ctk.CTkButton(
            footer, text="Cancel", width=86, command=self.cancel, fg_color="#9c2633", hover_color="#76212d", state="disabled",
        )
        self.cancel_button.pack(side="right")
        self.status = ctk.CTkLabel(footer, text="Ready", text_color=MUTED, anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        self.update_controls()

    def button(self, parent, text, command, *, width=108, requirement="source", side="left"):
        control = ctk.CTkButton(parent, text=text, width=width, command=command, height=29)
        control.pack(side=side, padx=(0, 6))
        self.actions.append((control, "normal", requirement))
        return control

    def select(self, parent, label, values=(), *, width=18, requirement="source"):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.pack(side="left", padx=(0, 8))
        ctk.CTkLabel(frame, text=label, text_color=MUTED, anchor="w", height=18).pack(fill="x")
        combo = ttk.Combobox(frame, values=tuple(values), width=width, style="Analysis.TCombobox", state="readonly")
        combo.pack(fill="x")
        if values:
            combo.current(0)
        self.actions.append((combo, "readonly", requirement))
        return combo

    def _build_data(self, parent):
        toolbar = ctk.CTkFrame(parent, fg_color="transparent")
        toolbar.pack(fill="x", pady=(2, 6))
        self.filter_column = self.select(toolbar, "Column", width=24)
        self.filter_operator = self.select(toolbar, "Condition", analysis.OPERATORS, width=16)
        edit = ctk.CTkFrame(toolbar, fg_color="transparent")
        edit.pack(side="left", padx=(0, 8))
        ctk.CTkLabel(edit, text="Value", text_color=MUTED, anchor="w", height=18).pack(fill="x")
        self.filter_value = ctk.CTkEntry(edit, width=176, height=29, fg_color=INPUT, border_color=BORDER)
        self.filter_value.pack()
        self.filter_value.bind("<Return>", lambda _event: self.add_filter())
        self.actions.append((self.filter_value, "normal", "filter_value"))
        self.filter_operator.bind("<<ComboboxSelected>>", lambda _event: self.update_controls())
        for text, command in (
            ("Add filter", self.add_filter), ("Remove", self.remove_filter),
            ("Clear filters", self.clear_filters), ("Apply filters", self.apply_filters),
        ):
            self.button(toolbar, text, command, width=88)

        self.filter_list = ttk.Treeview(parent, columns=("expression",), show="", height=3, style="Analysis.Treeview")
        self.filter_list.pack(fill="x", pady=(0, 5))
        self.data_caption = ctk.CTkLabel(parent, text="", anchor="w", text_color=MUTED)
        self.data_caption.pack(fill="x", pady=(0, 4))
        self.data_grid = ResultGrid(parent)
        self.data_grid.pack(fill="both", expand=True)

    def _build_analyses(self):
        self.profile_page = AnalysisPage(self, self.tabs.tab("Profile"))
        self.button(self.profile_page.toolbar, "Run profile", lambda: self.run_page(self.profile_page, analysis.profile))

        self.groups_page = AnalysisPage(self, self.tabs.tab("Groups"), chart=True)
        toolbar = self.groups_page.toolbar
        self.group = self.select(toolbar, "Group by", width=18, requirement="groups")
        self.method = self.select(toolbar, "Statistic", analysis.METHODS, width=13, requirement="groups")
        self.measure = self.select(toolbar, "Measure", width=18, requirement="measure")
        self.period = self.select(toolbar, "Date grouping", analysis.PERIODS, width=11, requirement="period")
        self.group_order = self.select(toolbar, "Sort by", analysis.ORDERS, width=14, requirement="groups")
        self.group_limit = self.select(toolbar, "Show", ("20", "5", "10", "50", "100"), width=5, requirement="groups")
        self.group.bind("<<ComboboxSelected>>", lambda _event: self._group_fields())
        self.method.bind("<<ComboboxSelected>>", lambda _event: self._group_fields())
        self.button(toolbar, "Summarize", self.run_groups, width=92, requirement="groups")

        self.distribution_page = AnalysisPage(self, self.tabs.tab("Distribution"), chart=True)
        toolbar = self.distribution_page.toolbar
        self.distribution_field = self.select(toolbar, "Numeric column", width=25, requirement="numeric")
        self.bin_count = self.select(toolbar, "Bins", ("20", "10", "30", "50"), width=6, requirement="numeric")
        self.button(toolbar, "Show distribution", self.run_distribution, width=126, requirement="numeric")

        self.correlation_page = AnalysisPage(self, self.tabs.tab("Correlation"), chart=True)
        toolbar = self.correlation_page.toolbar
        self.x = self.select(toolbar, "X column", width=23, requirement="pair")
        self.y = self.select(toolbar, "Y column", width=23, requirement="pair")
        self.button(toolbar, "Calculate correlation", self.run_correlation, width=146, requirement="pair")
        self.pages = (self.profile_page, self.groups_page, self.distribution_page, self.correlation_page)

    def _build_report(self, parent):
        toolbar = ctk.CTkFrame(parent, fg_color="transparent")
        toolbar.pack(fill="x", pady=(3, 8))
        ctk.CTkLabel(toolbar, text="Report title", text_color=MUTED).pack(side="left", padx=(0, 7))
        self.title = ctk.CTkEntry(toolbar, height=30, fg_color=INPUT, border_color=BORDER, placeholder_text="Report title")
        self.title.pack(side="left", fill="x", expand=True, padx=(0, 9))
        self.button(toolbar, "Save HTML report", self.save_report, width=133, requirement="report", side="right")
        self.report_list = ttk.Treeview(
            parent, columns=("section", "rows", "filters"), show="headings", height=6, style="Analysis.Treeview",
        )
        for key, title, width in (("section", "Section", 440), ("rows", "Rows analyzed", 125), ("filters", "Applied filters", 300)):
            self.report_list.heading(key, text=title)
            self.report_list.column(key, width=width, anchor="e" if key == "rows" else "w", stretch=key != "rows")
        self.report_list.pack(fill="x")
        ordering = ctk.CTkFrame(parent, fg_color="transparent")
        ordering.pack(fill="x", pady=(7, 10))
        self.button(ordering, "Move up", lambda: self.move_section(-1), width=85, requirement="report")
        self.button(ordering, "Move down", lambda: self.move_section(1), width=91, requirement="report")
        self.button(ordering, "Remove section", self.remove_section, width=114, requirement="report")
        self.report_caption = ctk.CTkLabel(ordering, text="Add results from any analysis tab.", text_color=MUTED)
        self.report_caption.pack(side="left", padx=6)
        ctk.CTkLabel(parent, text="Notes", text_color=MUTED, anchor="w").pack(fill="x", pady=(0, 4))
        self.notes = ctk.CTkTextbox(parent, fg_color=SURFACE, border_width=1, border_color=BORDER,
                                     text_color=TEXT, wrap="word")
        self.notes.pack(fill="both", expand=True)

    def update_controls(self):
        busy = self.active is not None
        columns = self.source.columns if self.source else ()
        numeric = sum(col.numeric for col in columns)
        method = self.method.get()
        group = next((col for col in columns if col.name == self.group.get()), None)
        available = {
            "always": True, "source": bool(columns), "groups": group is not None,
            "measure": group is not None and method != "Count rows",
            "period": bool(group and group.calendar), "numeric": numeric > 0, "pair": numeric > 1,
            "report": bool(self.sections),
            "filter_value": bool(columns) and self.filter_operator.get() not in ("Is NULL", "Is not NULL", "Is empty"),
        }
        for control, active_state, requirement in self.actions:
            state = active_state if available[requirement] and not busy else "disabled"
            if str(control.cget("state")) != state:
                control.configure(state=state)
        for page in self.pages:
            state = "normal" if page.section is not None and not busy else "disabled"
            if page.add.cget("state") != state:
                page.add.configure(state=state)
        self.cancel_button.configure(state="normal" if busy and not self.active.cancelled.is_set() else "disabled")

    def _start(self, label, work, on_success, *, database=True):
        if self.active is not None:
            return
        operation = self.active = analysis.Operation()
        result = SimpleQueue()
        self.update_controls()
        self.status.configure(text=label, text_color=INFO)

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
                self.root.after(25, poll)
                return
            self.active = None
            if self.closing:
                self.root.destroy()
                return
            if not succeeded:
                if operation.cancelled.is_set():
                    self.status.configure(text="Operation cancelled.", text_color=MUTED)
                else:
                    self.status.configure(text="Operation failed.", text_color=ERROR)
                    messagebox.showerror("Data Analysis Tool", str(value), parent=self.root)
            else:
                on_success(value)
            self.update_controls()

        threading.Thread(target=run, daemon=True).start()
        self.root.after(25, poll)

    def cancel(self):
        if self.active is not None:
            self.active.cancel()
            self.status.configure(text="Cancelling…", text_color=MUTED)
            self.update_controls()

    def close(self):
        if self.active is None:
            self.root.destroy()
        else:
            self.closing = True
            self.cancel()

    def choose_source(self):
        path = filedialog.askopenfilename(title="Open a dataset", filetypes=DATASETS, parent=self.root)
        if path:
            self.open_path(path)

    def reload_source(self):
        if self.source is not None:
            self.open_path(self.source.path)

    def _source_option_changed(self, _event):
        if self.source is not None and self.source.path.suffix.lower() != ".parquet":
            self.reload_source()

    def open_path(self, path):
        delimiter, header = self.delimiter.get(), self.header_choice.get()

        def load(con):
            scope = analysis.Scope(analysis.open_source(con, path, delimiter, header))
            return scope, analysis.preview(con, scope)

        self._start("Reading schema, row count, and preview…", load, self._loaded)

    def _fill(self, combo, values, *, index=0, retain=False):
        values = tuple(values)
        previous = combo.get()
        combo.configure(values=values)
        if not retain or previous not in values:
            combo.set(values[min(index, len(values) - 1)] if values else "")

    def _loaded(self, payload):
        scope, result = payload
        different_source = self.source != scope.source
        self.source = scope.source
        self.drafts.clear()
        if different_source:
            self.sections.clear()
            self.title.delete(0, "end")
            self.title.insert(0, f"{self.source.path.stem} analysis")
            self.notes.delete("1.0", "end")
            self._render_report_list()
        columns = self.source.columns
        self.source_label.configure(
            text=f"{self.source.path.name}   ·   {self.source.row_count:,} rows   ·   {len(columns):,} columns",
            text_color=TEXT,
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
        self.tabs.set("Data")
        if self.source.fallback_columns:
            names = ", ".join(self.source.fallback_columns[:3])
            more = len(self.source.fallback_columns) - 3
            if more > 0:
                names += f" and {more} more"
            self.status.configure(text=f"Opened dataset. Read {names} as text after validating CSV types.", text_color=INFO)
        else:
            self.status.configure(text="Opened dataset.", text_color=SUCCESS)

    def _show_scope(self, scope, result):
        self.scope = scope
        self.scope_rows, table = result
        self.data_grid.show(table)
        for page in self.pages:
            page.clear()
        self._render_filters()

    def _render_filters(self):
        self.filter_list.delete(*self.filter_list.get_children())
        for index, rule in enumerate(self.drafts):
            self.filter_list.insert("", "end", iid=str(index), values=(rule.description(),))
        if self.scope is not None:
            shown = min(self.scope_rows, analysis.PREVIEW_LIMIT)
            applied = len(self.scope.filters)
            pending = "   ·   Apply filters to use your edits" if tuple(self.drafts) != self.scope.filters else ""
            self.data_caption.configure(
                text=f"Showing first {shown:,} of {self.scope_rows:,} rows   ·   {applied} applied filters{pending}",
            )

    def add_filter(self):
        if self.source is None or self.active is not None:
            return
        op = self.filter_operator.get()
        rule = analysis.Filter(
            self.filter_column.get(), op,
            "" if op in ("Is NULL", "Is not NULL", "Is empty") else self.filter_value.get(),
        )
        self.drafts.append(rule)
        self._render_filters()

    def remove_filter(self):
        selection = self.filter_list.selection()
        for index in sorted(map(int, selection), reverse=True):
            self.drafts.pop(index)
        self._render_filters()

    def clear_filters(self):
        self.drafts.clear()
        self._render_filters()

    def apply_filters(self):
        if self.source is None:
            return
        scope = analysis.Scope(self.source, tuple(self.drafts))

        def show(result):
            self._show_scope(scope, result)
            self.status.configure(text=f"{self.scope_rows:,} rows match the applied filters.", text_color=SUCCESS)

        self._start("Applying filters…", lambda con: analysis.preview(con, scope), show)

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

        def show(section):
            page.show(section)
            self.status.configure(text="Analysis complete.", text_color=SUCCESS)

        self._start("Analyzing the applied scope…", lambda con: make_section(analyze(con, scope, *args)), show)

    def run_groups(self):
        self.run_page(
            self.groups_page, analysis.group_summary, self.group.get(), self.method.get(),
            self.measure.get(), self.period.get(), self.group_order.get(), int(self.group_limit.get()),
        )

    def run_distribution(self):
        self.run_page(self.distribution_page, analysis.distribution, self.distribution_field.get(), int(self.bin_count.get()))

    def run_correlation(self):
        self.run_page(self.correlation_page, analysis.correlation, self.x.get(), self.y.get())

    def add_section(self, section):
        if self.active is not None:
            return
        if not any(existing is section for existing in self.sections):
            self.sections.append(section)
            self._render_report_list(len(self.sections) - 1)
        self.status.configure(text=f"{len(self.sections):,} sections in the report.", text_color=SUCCESS)
        self.update_controls()

    def _render_report_list(self, selected=None):
        self.report_list.delete(*self.report_list.get_children())
        for index, section in enumerate(self.sections):
            result = section.analysis
            filters = " and ".join(rule.description() for rule in result.scope.filters) or "All rows"
            self.report_list.insert("", "end", iid=str(index), values=(result.title, f"{result.row_count:,}", filters))
        if selected is not None:
            self.report_list.selection_set(str(selected))
            self.report_list.see(str(selected))
        caption = f"{len(self.sections):,} sections" if self.sections else "Add results from any analysis tab."
        self.report_caption.configure(text=caption)

    def move_section(self, step):
        selection = self.report_list.selection()
        if selection:
            old = int(selection[0])
            new = old + step
            if 0 <= new < len(self.sections):
                self.sections.insert(new, self.sections.pop(old))
                self._render_report_list(new)

    def remove_section(self):
        selection = self.report_list.selection()
        if selection:
            self.sections.pop(int(selection[0]))
            self._render_report_list()
            self.update_controls()

    def save_report(self):
        if self.active is not None or not self.sections:
            return
        source = self.source
        path = filedialog.asksaveasfilename(
            title="Save HTML report", defaultextension=".html", filetypes=[("HTML report", "*.html")],
            initialfile=f"{source.path.stem}_report.html", parent=self.root,
        )
        if not path:
            return
        title = self.title.get()
        notes = self.notes.get("1.0", "end-1c")
        sections = tuple(self.sections)

        def saved(destination):
            self.status.configure(text=f"Saved {destination.name}.", text_color=SUCCESS)

        self._start(
            "Writing report…", lambda operation: write_report(path, source, title, notes, sections, check=operation.check),
            saved, database=False,
        )


def main():
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    try:
        from tkinterdnd2 import DND_FILES, TkinterDnD
    except ImportError:
        root = ctk.CTk()
        app = AnalysisApp(root)
    else:
        class DropWindow(ctk.CTk, TkinterDnD.DnDWrapper):
            def __init__(self):
                super().__init__()
                self.TkdndVersion = TkinterDnD.require(self)

        root = DropWindow()
        app = AnalysisApp(root)
        root.drop_target_register(DND_FILES)

        def drop(event):
            paths = root.tk.splitlist(event.data)
            if paths and app.active is None:
                app.open_path(paths[0])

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
