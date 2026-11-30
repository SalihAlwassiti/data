if __package__:
    from .display_formatting import format_preview_cell, get_pct_red_colors
else:
    from display_formatting import format_preview_cell, get_pct_red_colors


def clear_treeview(tree):
    tree.delete(*tree.get_children())
    tree["columns"] = ()


def rebuild_preview_header_bar(
    tree, header_canvas, columns, stats_by_column, header_bold_font, stat_font, stat_bold_font
):
    """Render column headers directly as lightweight Canvas items for fast horizontal scrolling."""
    header_canvas.delete("all")
    header_h = max(26, header_bold_font.metrics("linespace") + 10)
    y_center = header_h / 2.0

    if not columns:
        header_canvas.configure(height=header_h, scrollregion=(0, 0, 0, header_h))
        return

    header_canvas.configure(height=header_h)
    x = 0
    for col in columns:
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

        tree.column(col, width=col_width, minwidth=col_width, anchor="w", stretch=False)
        x += col_width

    header_canvas.configure(scrollregion=(0, 0, x, header_h))
    header_canvas.xview_moveto(0)


def render_treeview(
    tree, arrow_table, stats_by_column, *, header_canvas, header_bold_font, stat_font, stat_bold_font
):
    clear_treeview(tree)
    cols = arrow_table.column_names
    tree["columns"] = cols
    rebuild_preview_header_bar(
        tree, header_canvas, cols, stats_by_column or {}, header_bold_font, stat_font, stat_bold_font
    )

    py_cols = []
    for column in arrow_table.columns:
        py_cols.append(column.to_pylist())
        yield
    for row_vals in zip(*py_cols):
        tree.insert("", "end", values=[format_preview_cell(v) for v in row_vals])
        yield
