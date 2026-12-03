from bisect import bisect_left, bisect_right
import tkinter as tk

if __package__:
    from .display_formatting import format_preview_cell, get_pct_red_colors
else:
    from display_formatting import format_preview_cell, get_pct_red_colors


class PreviewGrid(tk.Canvas):
    """Draw the visible cells so each can have its own text color."""

    def __init__(self, master, font, row_height, **kwargs):
        super().__init__(master, xscrollincrement=1, yscrollincrement=row_height, **kwargs)
        self.font = font
        self.row_height = row_height
        self.columns = []
        self.edges = [0]
        self.row_count = 0
        self.selected_row = None
        self.draw_job = None
        self.bind("<Configure>", self.schedule_draw)
        self.bind("<Button-1>", self.select_row)
        self.bind("<Up>", lambda event: self.move_selection(-1))
        self.bind("<Down>", lambda event: self.move_selection(1))
        self.bind("<MouseWheel>", self.scroll_rows)
        self.bind("<Button-4>", self.scroll_rows)
        self.bind("<Button-5>", self.scroll_rows)

    def set_data(self, columns, edges, row_count):
        self.columns = columns
        self.edges = edges
        self.row_count = row_count
        self.selected_row = None
        self.configure(scrollregion=(0, 0, edges[-1], row_count * self.row_height))
        self.xview_moveto(0)
        self.yview_moveto(0)
        self.schedule_draw()

    def scroll_rows(self, event):
        step = (-1 if event.num == 4 else 1) if event.num in (4, 5) else (-1 if event.delta > 0 else 1)
        self.yview_scroll(step * 3, "units")
        return "break"

    def select_row(self, event):
        self.focus_set()
        row = int(self.canvasy(event.y) // self.row_height)
        self.selected_row = row if 0 <= row < self.row_count else None
        self.schedule_draw()

    def move_selection(self, step):
        if self.row_count:
            row = 0 if self.selected_row is None else self.selected_row + step
            self.selected_row = min(max(0, row), self.row_count - 1)
            top = self.canvasy(0)
            y = self.selected_row * self.row_height
            if y < top or y + self.row_height > top + self.winfo_height():
                self.yview_moveto(y / (self.row_count * self.row_height))
            self.schedule_draw()
        return "break"

    def schedule_draw(self, _event=None):
        if self.draw_job is None:
            self.draw_job = self.after_idle(self.draw_visible)

    def draw_visible(self):
        self.draw_job = None
        self.delete("all")
        x_left = self.canvasx(0)
        x_right = self.canvasx(self.winfo_width())
        first_col = max(0, bisect_right(self.edges, x_left) - 1)
        end_col = min(len(self.columns), bisect_left(self.edges, x_right))
        first_row = max(0, int(self.canvasy(0) // self.row_height))
        end_row = min(self.row_count, 1 + int(self.canvasy(self.winfo_height()) // self.row_height))
        for row in range(first_row, end_row):
            top = row * self.row_height
            if row == self.selected_row:
                self.create_rectangle(x_left, top, x_right, top + self.row_height, fill="#1f4e72", width=0)
            for col in range(first_col, end_col):
                val = self.columns[col][row]
                color = "#fca5a5" if val is None else "#fcd34d" if val == "" else "#dce4ee"
                left, right = self.edges[col : col + 2]
                text = self.fit_text(format_preview_cell(val), right - left - 10)
                self.create_text(left + 5, top + self.row_height / 2, text=text, font=self.font, fill=color, anchor="w")

    def fit_text(self, text, width):
        if self.font.measure(text) <= width:
            return text
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if self.font.measure(text[:mid] + "…") <= width:
                low = mid
            else:
                high = mid - 1
        return text[:low] + "…"


def rebuild_preview_header_bar(
    header_canvas, columns, stats_by_column, header_bold_font, stat_font, stat_bold_font
):
    """Render column headers directly as lightweight Canvas items for fast horizontal scrolling."""
    header_canvas.delete("all")
    header_h = max(26, header_bold_font.metrics("linespace") + 10)
    y_center = header_h / 2.0

    if not columns:
        header_canvas.configure(height=header_h, scrollregion=(0, 0, 0, header_h))
        return [0]

    header_canvas.configure(height=header_h)
    edges = [0]
    for col in columns:
        x = edges[-1]
        stats = stats_by_column.get(col)

        name_w = header_bold_font.measure(col) + 10
        if stats:
            null_text = f"Null: {stats['null_pct']}"
            blank_text = f"Blank: {stats['blank_pct']}"
            null_bg, null_fg = get_pct_red_colors(stats["null_pct_val"])
            blank_bg, blank_fg = get_pct_red_colors(stats["blank_pct_val"])

            null_w = stat_font.measure(null_text) + 10
            blank_w = stat_font.measure(blank_text) + 10

            uniq_cnt = stats.get("unique_count")
            if uniq_cnt is not None:
                uniq_text = f"Unique: {uniq_cnt:,}"
                uniq_w = stat_font.measure(uniq_text) + 10
                col_width = max(72, name_w + null_w + blank_w + uniq_w + 10)
            else:
                uniq_text = None
                col_width = max(72, name_w + null_w + blank_w + 8)
        else:
            null_text = None
            blank_text = None
            uniq_text = None
            col_width = max(72, name_w + 8)

        header_canvas.create_rectangle(
            x, 0, x + col_width, header_h, fill="#2b2d30", outline="#3e4247", width=1
        )
        header_canvas.create_text(
            x + 5, y_center, text=col, font=header_bold_font, fill="#dce4ee", anchor="w"
        )

        if stats:
            cur_x = x + name_w
            header_canvas.create_rectangle(
                cur_x, 4, cur_x + null_w, header_h - 4, fill=null_bg, outline=""
            )
            header_canvas.create_text(
                cur_x + null_w / 2.0,
                y_center,
                text=null_text,
                font=stat_bold_font if stats["null_pct_val"] > 0 else stat_font,
                fill=null_fg,
                anchor="center",
            )
            cur_x += null_w + 2

            header_canvas.create_rectangle(
                cur_x, 4, cur_x + blank_w, header_h - 4, fill=blank_bg, outline=""
            )
            header_canvas.create_text(
                cur_x + blank_w / 2.0,
                y_center,
                text=blank_text,
                font=stat_bold_font if stats["blank_pct_val"] > 0 else stat_font,
                fill=blank_fg,
                anchor="center",
            )
            cur_x += blank_w + 2

            if uniq_text is not None:
                header_canvas.create_text(
                    cur_x + 2,
                    y_center,
                    text=uniq_text,
                    font=stat_font,
                    fill="#9ca3af",
                    anchor="w",
                )

        edges.append(x + col_width)

    header_canvas.configure(scrollregion=(0, 0, edges[-1], header_h))
    header_canvas.xview_moveto(0)
    return edges


def render_preview_grid(
    grid, arrow_table, stats_by_column, *, header_canvas, header_bold_font, stat_font, stat_bold_font
):
    edges = rebuild_preview_header_bar(
        header_canvas, arrow_table.column_names, stats_by_column or {}, header_bold_font, stat_font, stat_bold_font
    )

    py_cols = []
    for column in arrow_table.columns:
        py_cols.append(column.to_pylist())
        yield
    grid.set_data(py_cols, edges, arrow_table.num_rows)
