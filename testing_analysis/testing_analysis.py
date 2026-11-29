from datetime import datetime
import html as html_lib
import math
import os
import re
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import duckdb

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    HAS_DND = True
except ImportError:
    HAS_DND = False

MAX_CORR_COLS = 14

selected_source = None
source_relation_sql = ""
active_where_clause = ""
col_specs_global = []
stats_rows_global = []
corr_data_global = None
pinned_sections = []
latest_dist_chart = None
latest_grp_result = None
latest_rel_result = None

con_lock = threading.Lock()
active_duckdb_con = None
is_busy = False


# --- SQL & Formatting Helpers ---
def quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def quote_literal(val):
    return "'" + str(val).replace("'", "''") + "'"


def escape_glob(path_str):
    return path_str.replace("[", "[[]").replace("*", "[*]").replace("?", "[?]")


def classify_type(duck_type):
    t = str(duck_type).upper().strip()
    if any(k in t for k in ("LIST", "ARRAY", "MAP", "STRUCT", "[]")):
        return "complex"
    if "BOOL" in t:
        return "boolean"
    if not t.startswith("INTERVAL") and any(k in t for k in ("DATE", "TIMESTAMP", "TIME")):
        return "temporal"
    if re.search(r"\b(FLOAT|DOUBLE|REAL|HALFFLOAT)\b", t):
        return "float"
    if re.search(r"\b(INT|TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT|DECIMAL|NUMERIC)\b", t):
        return "integer"
    if re.search(r"\b(VARCHAR|CHAR|TEXT|STRING|UTF8)\b", t):
        return "text"
    return "other"


def is_numeric(cat):
    return cat in ("integer", "float")


def safe_num(col, cat):
    q = quote_ident(col)
    return f"CASE WHEN isnan({q}) OR isinf({q}) THEN NULL ELSE {q} END" if cat == "float" else q


def fmt_num(val, decimals=2):
    if val is None:
        return "—"
    if isinstance(val, int) and not isinstance(val, bool):
        return f"{val:,}"
    try:
        f = float(val)
    except (TypeError, ValueError):
        return str(val)
    if math.isnan(f) or math.isinf(f):
        return str(val)
    if f == 0.0:
        return "0"
    if f.is_integer() and abs(f) < 1e15:
        return f"{int(round(f)):,}"
    if abs(f) < 0.01 or abs(f) >= 1e12:
        return f"{f:.3g}"
    return f"{{:,.{decimals}f}}".format(f).rstrip("0").rstrip(".")


def fmt_compact(val):
    if val is None:
        return ""
    try:
        f = float(val)
    except (TypeError, ValueError):
        return str(val)
    if math.isnan(f) or math.isinf(f):
        return str(val)
    af = abs(f)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if af >= (1e4 if div == 1e3 else div):
            return f"{f / div:.2f}".rstrip("0").rstrip(".") + suf
    return "0" if f == 0 else (f"{int(round(f)):,}" if f.is_integer() else f"{f:.2f}".rstrip("0").rstrip("."))


def corr_color(r):
    if r is None or math.isnan(r):
        return "#f4f4f5", "#666666"
    r = max(-1.0, min(1.0, float(r)))
    t = abs(r)
    if r >= 0:
        c = (round(255 - 35 * t), round(255 - 217 * t), round(255 - 217 * t))
    else:
        c = (round(255 - 218 * t), round(255 - 156 * t), round(255 - 20 * t))
    return f"#{c[0]:02x}{c[1]:02x}{c[2]:02x}", ("#ffffff" if t >= 0.58 else "#111111")


def setup_views(con, rel_sql, where_clause=""):
    con.execute(f"CREATE TEMP VIEW raw_data AS SELECT * FROM {rel_sql}")
    w = where_clause.strip()
    con.execute(f"CREATE TEMP VIEW data AS SELECT * FROM raw_data" + (f" WHERE ({w})" if w else ""))


def run_async(fn, *args):
    def _wrap():
        global active_duckdb_con
        con = None
        try:
            con = duckdb.connect(database=":memory:")
            with con_lock:
                active_duckdb_con = con
            fn(con, *args)
        except Exception as e:
            root.after(0, _on_error, str(e))
        finally:
            with con_lock:
                if active_duckdb_con is con:
                    active_duckdb_con = None
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    threading.Thread(target=_wrap, daemon=True).start()


# --- Unified Chart Renderer (Tkinter Canvas + Vector SVG) ---
def render_chart(canvas, spec):
    canvas.delete("all")
    w = max(canvas.winfo_width(), 500)
    h = max(canvas.winfo_height(), 300)
    if not spec:
        canvas.create_text(w / 2, h / 2, text="Select a column or run an analysis.", fill="#666666", font=("Segoe UI", 9))
        return ""

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'style="width:100%;max-width:{w}px;height:auto;background:#fff;border:1px solid #e2e8f0;border-radius:8px;font-family:Segoe UI,Arial,sans-serif;">'
    ]

    def rect(x1, y1, x2, y2, fill="", outline=""):
        canvas.create_rectangle(x1, y1, x2, y2, fill=fill, outline=outline)
        rx, ry, rw, rh = min(x1, x2), min(y1, y2), max(0, abs(x2 - x1)), max(0, abs(y2 - y1))
        svg.append(f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" fill="{fill or "none"}" stroke="{outline or "none"}"/>')

    def line(x1, y1, x2, y2, fill="#cbd5e1", width=1, dash=None):
        kw = {"fill": fill, "width": width}
        if dash:
            kw["dash"] = dash
        canvas.create_line(x1, y1, x2, y2, **kw)
        d_attr = f' stroke-dasharray="{",".join(map(str, dash))}"' if dash else ""
        svg.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{fill}" stroke-width="{width}"{d_attr}/>')

    def dot(x, y, r=2.5, fill="#2563eb"):
        canvas.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline="")
        svg.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{fill}"/>')

    def text(x, y, txt, size=8, bold=False, fill="#1e293b", anchor="center"):
        wt = "bold" if bold else "normal"
        canvas.create_text(x, y, text=txt, font=("Segoe UI", size, wt), fill=fill, anchor=anchor)
        ta = "start" if "w" in anchor else ("end" if "e" in anchor else "middle")
        svg.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size + 2}" font-weight="{wt}" fill="{fill}" text-anchor="{ta}" dy="0.35em">{html_lib.escape(str(txt))}</text>')

    text(16, 18, spec.get("title", ""), size=10, bold=True, fill="#0f172a", anchor="w")
    if spec.get("subtitle"):
        text(16, 35, spec["subtitle"], size=8, fill="#64748b", anchor="w")

    top, bot, left, right = (52 if spec.get("subtitle") else 38), 50, 66, 22
    ctype = spec.get("type", "bar")

    if ctype == "hbar":
        labels, vals = spec.get("labels", []), spec.get("values", [])
        if not labels:
            text(w / 2, h / 2, "No non-null values.", fill="#64748b")
        else:
            left = min(200, max(90, max(len(str(x)) for x in labels) * 6 + 16))
            pw, ph = max(80, w - left - 60), max(80, h - top - 20)
            mv = max(vals) or 1.0
            sh = ph / len(labels)
            bh = max(8, min(26, sh * 0.68))
            for i, (lb, v) in enumerate(zip(labels, vals)):
                cy = top + (i + 0.5) * sh
                bw = (v / mv) * pw
                text(left - 8, cy, str(lb)[:26] + ("…" if len(str(lb)) > 26 else ""), anchor="e")
                rect(left, cy - bh / 2, left + bw, cy + bh / 2, fill="#2563eb")
                text(left + bw + 6, cy, fmt_compact(v), bold=True, anchor="w")
            line(left, top, left, top + ph, fill="#94a3b8")

    elif ctype in ("bar", "hist", "line"):
        labels, vals = spec.get("labels", []), spec.get("values", [])
        if not labels:
            text(w / 2, h / 2, "No data points.", fill="#64748b")
        else:
            pw, ph = max(100, w - left - right), max(100, h - top - bot)
            min_v = min(0.0, min(vals)) if ctype == "line" else 0.0
            max_v = max(vals)
            if max_v <= min_v:
                max_v = min_v + 1.0
            for ti in range(6):
                frac = ti / 5
                yv = top + ph * (1 - frac)
                line(left, yv, left + pw, yv, fill="#e2e8f0" if ti else "#94a3b8")
                text(left - 8, yv, fmt_compact(min_v + (max_v - min_v) * frac), fill="#64748b", anchor="e")

            n = len(labels)
            step_lbl = max(1, math.ceil(n / max(1, int(pw // 68))))
            if ctype == "line":
                pts = [(left + (pw / 2 if n == 1 else (i / (n - 1)) * pw), top + ph * (1 - (v - min_v) / (max_v - min_v))) for i, v in enumerate(vals)]
                for i in range(len(pts) - 1):
                    line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], fill="#2563eb", width=2)
                for i, ((px, py), lb) in enumerate(zip(pts, labels)):
                    if n <= 60:
                        dot(px, py, r=3, fill="#1d4ed8")
                    if i % step_lbl == 0:
                        text(px, top + ph + 14, str(lb)[:13])
            else:
                sw = pw / n
                bw = max(4, sw * (0.90 if ctype == "hist" else 0.68))
                fill_c = "#0d9488" if ctype == "hist" else "#2563eb"
                for i, (lb, v) in enumerate(zip(labels, vals)):
                    cx = left + (i + 0.5) * sw
                    bh = (v / max_v) * ph
                    rect(cx - bw / 2, top + ph - bh, cx + bw / 2, top + ph, fill=fill_c, outline="#ffffff" if ctype == "hist" else "")
                    if i % step_lbl == 0:
                        text(cx, top + ph + 14, str(lb)[:13])

                xmin, xmax = spec.get("x_min"), spec.get("x_max")
                if xmin is not None and xmax is not None and xmax > xmin:
                    for rv, rlbl, rcol in spec.get("ref_lines", []):
                        if xmin <= rv <= xmax:
                            rx = left + ((rv - xmin) / (xmax - xmin)) * pw
                            line(rx, top, rx, top + ph, fill=rcol, width=2, dash=(4, 3))
                            text(rx + 4, top + 10, rlbl, bold=True, fill=rcol, anchor="w")

    elif ctype == "scatter":
        xs, ys = spec.get("xs", []), spec.get("ys", [])
        if not xs:
            text(w / 2, h / 2, "No paired values.", fill="#64748b")
        else:
            pw, ph = max(100, w - left - right), max(100, h - top - bot)
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            x1 = x0 + 1.0 if x1 <= x0 else x1
            y1 = y0 + 1.0 if y1 <= y0 else y1
            for ti in range(6):
                frac = ti / 5
                yv = top + ph * (1 - frac)
                line(left, yv, left + pw, yv, fill="#e2e8f0" if ti else "#94a3b8")
                text(left - 8, yv, fmt_compact(y0 + (y1 - y0) * frac), fill="#64748b", anchor="e")
                text(left + pw * frac, top + ph + 14, fmt_compact(x0 + (x1 - x0) * frac), fill="#64748b")
            line(left, top, left, top + ph, fill="#94a3b8")
            text(left + pw / 2, h - 12, spec.get("x_label", ""), bold=True)
            text(16, top - 12, spec.get("y_label", ""), bold=True, anchor="w")
            for xv, yv in zip(xs, ys):
                dot(left + ((xv - x0) / (x1 - x0)) * pw, top + ph * (1 - (yv - y0) / (y1 - y0)))
            slope, intercept = spec.get("slope"), spec.get("intercept")
            if slope is not None and intercept is not None:
                py1 = max(top, min(top + ph, top + ph * (1 - ((slope * x0 + intercept - y0) / (y1 - y0)))))
                py2 = max(top, min(top + ph, top + ph * (1 - ((slope * x1 + intercept - y0) / (y1 - y0)))))
                line(left, py1, left + pw, py2, fill="#dc2626", width=2, dash=(5, 3))

    svg.append("</svg>")
    return "\n".join(svg)


# --- Core Profiling & Correlation Pipeline ---
def load_source(path):
    if is_busy:
        return
    if not os.path.isfile(path) or not path.lower().endswith((".parquet", ".csv", ".tsv", ".csv.gz")):
        messagebox.showerror("Invalid File", "Please select a single .parquet or .csv file.")
        return
    norm = escape_glob(path.replace("\\", "/"))
    rel_sql = f"read_parquet({quote_literal(norm)})" if norm.lower().endswith(".parquet") else f"read_csv_auto({quote_literal(norm)})"
    run_analysis(path, rel_sql, "")


def run_analysis(path, rel_sql, where_clause):
    global is_busy
    is_busy = True
    set_controls("disabled")
    cancel_btn.config(state="normal")
    status_lbl.config(text="Computing statistical summaries and correlations...", fg="#1f6aa5")
    run_async(_analysis_worker, path, rel_sql, where_clause)


def _analysis_worker(con, path, rel_sql, where_clause):
    t0 = time.perf_counter()
    setup_views(con, rel_sql, where_clause)
    desc = con.execute("DESCRIBE SELECT * FROM data").fetchall()
    if not desc:
        raise ValueError("No columns found in dataset.")

    specs = [{"col": d[0], "type": d[1], "cat": classify_type(d[1])} for d in desc]
    parts = ["COUNT(*)"]
    for s in specs:
        c, cat = s["col"], s["cat"]
        q = quote_ident(c)
        if is_numeric(cat):
            sn = safe_num(c, cat)
            parts.extend([f"MIN({sn})", f"QUANTILE_CONT({sn}, 0.25)", f"MEDIAN({sn})", f"AVG({sn})", f"QUANTILE_CONT({sn}, 0.75)", f"MAX({sn})", f"STDDEV_SAMP({sn})"])
        elif cat in ("temporal", "boolean"):
            parts.extend([f"MIN({q})", f"MAX({q})"])

    agg = con.execute(f"SELECT {', '.join(parts)} FROM data").fetchall()[0]
    total_rows = agg[0] or 0

    stats_rows = []
    off = 1
    for s in specs:
        c, cat = s["col"], s["cat"]
        row = {"col": c, "type": s["type"], "cat": cat, "min": "—", "q25": "—", "median": "—", "mean": "—", "q75": "—", "max": "—", "stddev": "—", "top": "—"}
        if is_numeric(cat):
            vals = agg[off : off + 7]
            off += 7
            for k, v in zip(("min", "q25", "median", "mean", "q75", "max", "stddev"), vals):
                row[k] = fmt_num(v)
        elif cat in ("temporal", "boolean"):
            row["min"] = str(agg[off]) if agg[off] is not None else "—"
            row["max"] = str(agg[off + 1]) if agg[off + 1] is not None else "—"
            off += 2
        stats_rows.append(row)

    # Top mode value for categorical/boolean columns
    cat_cols = [s["col"] for s in specs if s["cat"] in ("text", "boolean")][:40]
    if cat_cols and total_rows > 0:
        unions = [
            f"(SELECT {i} AS idx, CAST({quote_ident(c)} AS VARCHAR) AS v, COUNT(*) AS n "
            f"FROM data WHERE {quote_ident(c)} IS NOT NULL GROUP BY 2 ORDER BY 3 DESC LIMIT 1)"
            for i, c in enumerate(cat_cols)
        ]
        modes = {r[0]: (r[1], r[2]) for r in con.execute(" UNION ALL ".join(unions)).fetchall()}
        by_name = {r["col"]: r for r in stats_rows}
        for i, c in enumerate(cat_cols):
            if i in modes:
                v, n = modes[i]
                by_name[c]["top"] = f"{v[:22] + '…' if len(v) > 22 else v} ({n:,})"

    # Numeric correlation matrix
    num_specs = [s for s in specs if is_numeric(s["cat"])][:MAX_CORR_COLS]
    corr_data = None
    if len(num_specs) >= 2 and total_rows >= 2:
        exprs, pairs = [], []
        for i in range(len(num_specs)):
            for j in range(i + 1, len(num_specs)):
                exprs.append(f"corr({safe_num(num_specs[i]['col'], num_specs[i]['cat'])}, {safe_num(num_specs[j]['col'], num_specs[j]['cat'])})")
                pairs.append((i, j))
        cvals = con.execute(f"SELECT {', '.join(exprs)} FROM data").fetchall()[0]
        n = len(num_specs)
        mat = [[1.0 if i == j else None for j in range(n)] for i in range(n)]
        ranked = []
        for (i, j), rv in zip(pairs, cvals):
            mat[i][j] = mat[j][i] = rv
            if rv is not None and not math.isnan(rv):
                ranked.append((num_specs[i]["col"], num_specs[j]["col"], float(rv)))
        ranked.sort(key=lambda x: abs(x[2]), reverse=True)
        corr_data = {"cols": [s["col"] for s in num_specs], "matrix": mat, "pairs": ranked}

    root.after(0, _on_analysis_done, path, rel_sql, where_clause, specs, stats_rows, total_rows, corr_data, time.perf_counter() - t0)


def _on_analysis_done(path, rel_sql, where_clause, specs, stats_rows, total_rows, corr_data, elapsed):
    global selected_source, source_relation_sql, active_where_clause, col_specs_global, stats_rows_global, corr_data_global, is_busy
    is_busy = False
    is_new = selected_source != path
    selected_source, source_relation_sql, active_where_clause = path, rel_sql, where_clause
    col_specs_global, stats_rows_global, corr_data_global = specs, stats_rows, corr_data

    if is_new:
        pinned_sections.clear()
        refresh_pinned()

    file_lbl.config(text=f"{os.path.basename(path)}{' [Filtered]' if where_clause else ''}  ({total_rows:,} rows, {len(specs)} cols)", fg="#111111")
    kpi_rows.config(text=f"{total_rows:,}")
    kpi_cols.config(text=f"{len(specs)}  ({sum(is_numeric(s['cat']) for s in specs)} num / {sum(s['cat'] == 'text' for s in specs)} txt)")
    kpi_corr.config(text=f"{corr_data['pairs'][0][0]} & {corr_data['pairs'][0][1]} ({corr_data['pairs'][0][2]:+.2f})" if (corr_data and corr_data["pairs"]) else "—")
    kpi_size.config(text=f"{os.path.getsize(path) / (1024 * 1024):.2f} MB")

    fill_tree(stats_tree, [(r["col"], r["type"], r["min"], r["q25"], r["median"], r["mean"], r["q75"], r["max"], r["stddev"], r["top"]) for r in stats_rows])

    all_cols = [s["col"] for s in specs]
    num_cols = [s["col"] for s in specs if is_numeric(s["cat"])]
    grp_c1.config(values=all_cols)
    grp_c2.config(values=["(None)"] + all_cols)
    grp_m.config(values=["* (Row Count)"] + all_cols)
    rel_x.config(values=all_cols)
    rel_y.config(values=num_cols or all_cols)

    if all_cols and (is_new or grp_c1_v.get() not in all_cols):
        grp_c1_v.set(all_cols[0])
        grp_c2_v.set("(None)")
        grp_m_v.set(num_cols[0] if num_cols else "* (Row Count)")
        rel_x_v.set(num_cols[0] if len(num_cols) >= 2 else all_cols[0])
        rel_y_v.set(num_cols[1] if len(num_cols) >= 2 else (num_cols[0] if num_cols else all_cols[0]))

    draw_corr_matrix(corr_data)
    set_controls("normal")
    cancel_btn.config(state="disabled")
    status_lbl.config(text=f"Analyzed in {elapsed * 1000:.0f} ms." if elapsed < 1 else f"Analyzed in {elapsed:.2f}s.", fg="#27ae60")

    kids = stats_tree.get_children()
    if kids:
        stats_tree.selection_set(kids[0])
        on_select_stat_col()


# --- Interactive Tab Handlers ---
def on_select_stat_col(_e=None):
    if is_busy or not selected_source or not stats_tree.selection():
        return
    cname = stats_tree.item(stats_tree.selection()[0], "values")[0]
    spec = next((s for s in col_specs_global if s["col"] == cname), None)
    if spec:
        run_async(_dist_worker, source_relation_sql, active_where_clause, spec)


def _dist_worker(con, rel_sql, where_clause, spec):
    setup_views(con, rel_sql, where_clause)
    c, cat = spec["col"], spec["cat"]
    q = quote_ident(c)
    if is_numeric(cat):
        s = safe_num(c, cat)
        lo, hi, cnt, avg_v, med_v = con.execute(f"SELECT MIN({s}), MAX({s}), COUNT({s}), AVG({s}), MEDIAN({s}) FROM data").fetchall()[0]
        if not cnt or lo is None or hi is None:
            cs = {"type": "hist", "title": f"Distribution: {c}", "subtitle": "No non-null values", "labels": [], "values": []}
        elif float(lo) == float(hi):
            cs = {"type": "hist", "title": f"Distribution: {c}", "subtitle": f"Constant = {fmt_num(lo)} (n={cnt:,})", "labels": [fmt_compact(lo)], "values": [cnt]}
        else:
            f0, f1, bins = float(lo), float(hi), 16
            step = (f1 - f0) / bins
            rows = dict(con.execute(f"SELECT LEAST(GREATEST(FLOOR(({s} - {f0}) / {step})::INT, 0), {bins - 1}), COUNT(*) FROM data WHERE {s} IS NOT NULL GROUP BY 1").fetchall())
            refs = [(float(avg_v), f"Mean: {fmt_compact(avg_v)}", "#dc2626")] if avg_v is not None else []
            if med_v is not None:
                refs.append((float(med_v), f"Med: {fmt_compact(med_v)}", "#7c3aed"))
            cs = {
                "type": "hist",
                "title": f"Histogram: {c}",
                "subtitle": f"n = {cnt:,}  |  Range: [{fmt_compact(f0)}, {fmt_compact(f1)}]",
                "labels": [fmt_compact(f0 + (b + 0.5) * step) for b in range(bins)],
                "values": [rows.get(b, 0) for b in range(bins)],
                "x_min": f0,
                "x_max": f1,
                "ref_lines": refs,
            }
    elif cat == "temporal":
        days = con.execute(f"SELECT date_diff('day', MIN({q}), MAX({q})) FROM data").fetchall()[0][0] or 0
        unit = "year" if days > 1460 else ("month" if days > 90 else "day")
        rows = con.execute(f"SELECT CAST(date_trunc('{unit}', {q}) AS VARCHAR), COUNT(*) FROM data WHERE {q} IS NOT NULL GROUP BY 1 ORDER BY 1 LIMIT 120").fetchall()
        cs = {"type": "line", "title": f"Time Trend ({unit.title()}): {c}", "subtitle": f"{len(rows)} periods", "labels": [r[0][:10] for r in rows], "values": [r[1] for r in rows]}
    else:
        rows = con.execute(f"SELECT COALESCE(CAST({q} AS VARCHAR), 'NULL'), COUNT(*) FROM data GROUP BY 1 ORDER BY 2 DESC LIMIT 12").fetchall()
        cs = {"type": "hbar", "title": f"Top Values: {c}", "subtitle": f"Top {len(rows)} categories", "labels": [r[0] for r in rows], "values": [r[1] for r in rows]}
    root.after(0, _set_dist_chart, cs)


def _set_dist_chart(cs):
    global latest_dist_chart
    latest_dist_chart = cs
    render_chart(dist_canvas, cs)


def run_groupby():
    if is_busy or not selected_source:
        return
    s1 = next((s for s in col_specs_global if s["col"] == grp_c1_v.get()), None)
    s2 = next((s for s in col_specs_global if s["col"] == grp_c2_v.get()), None)
    sm = next((s for s in col_specs_global if s["col"] == grp_m_v.get()), None)
    agg = grp_agg_v.get()
    if not s1:
        return
    if agg in ("SUM", "AVG", "MEDIAN", "STDDEV") and (not sm or not is_numeric(sm["cat"])):
        messagebox.showwarning("Numeric Metric Required", f"'{agg}' requires a numeric Metric column.")
        return
    run_async(_groupby_worker, source_relation_sql, active_where_clause, s1, s2, sm, agg, grp_grain_v.get(), grp_topn_v.get(), grp_ctype_v.get())


def _groupby_worker(con, rel_sql, where_clause, s1, s2, sm, agg, grain, topn, ctype):
    setup_views(con, rel_sql, where_clause)
    gexpr = lambda sp: f"CAST(date_trunc('{grain.lower()}', {quote_ident(sp['col'])}) AS DATE)" if (sp["cat"] == "temporal" and grain != "Raw") else quote_ident(sp["col"])
    g1_lbl = f"{s1['col']} ({grain})" if (s1["cat"] == "temporal" and grain != "Raw") else s1["col"]

    if sm is None:
        agg_sql, v_lbl = "COUNT(*)", "Row Count"
    else:
        qm = quote_ident(sm["col"])
        sn = safe_num(sm["col"], sm["cat"]) if is_numeric(sm["cat"]) else qm
        agg_sql = f"COUNT(DISTINCT {qm})" if agg == "COUNT DISTINCT" else (f"STDDEV_SAMP({sn})" if agg == "STDDEV" else f"{agg}({sn})")
        v_lbl = f"{agg}({sm['col']})"

    lim = "" if topn == "All" else f"LIMIT {int(topn.split()[1])}"
    ord_by = "1 ASC" if (s1["cat"] == "temporal" and grain != "Raw") else "val DESC"

    if s2:
        rows = con.execute(f"SELECT COALESCE(CAST({gexpr(s1)} AS VARCHAR),'NULL'), COALESCE(CAST({gexpr(s2)} AS VARCHAR),'NULL'), COUNT(*), {agg_sql} AS val FROM data GROUP BY 1,2 ORDER BY {ord_by} {lim}").fetchall()
        hdrs = [g1_lbl, s2["col"], "Row Count", v_lbl]
        clbls, cvals = [f"{r[0]} | {r[1]}" for r in rows[:25]], [float(r[3] or 0) for r in rows[:25]]
    else:
        rows = con.execute(f"SELECT COALESCE(CAST({gexpr(s1)} AS VARCHAR),'NULL'), COUNT(*), {agg_sql} AS val FROM data GROUP BY 1 ORDER BY {ord_by} {lim}").fetchall()
        hdrs = [g1_lbl, "Row Count", v_lbl]
        clbls, cvals = [str(r[0]) for r in rows[:30]], [float(r[2] or 0) for r in rows[:30]]

    ckey = "line" if ctype == "Line Trend" else ("hbar" if ctype == "Horizontal Bar" else "bar")
    cs = {"type": ckey, "title": f"{v_lbl} by {g1_lbl}" + (f" & {s2['col']}" if s2 else ""), "subtitle": f"{len(rows)} groups", "labels": clbls, "values": cvals}
    root.after(0, _on_groupby_done, hdrs, rows, cs)


def _on_groupby_done(hdrs, rows, cs):
    global latest_grp_result
    latest_grp_result = {"headers": hdrs, "rows": rows, "chart": cs}
    grp_tree["columns"] = hdrs
    for h in hdrs:
        grp_tree.heading(h, text=h, anchor="w")
        grp_tree.column(h, width=max(105, len(h) * 8 + 18), anchor="w")
    fill_tree(grp_tree, [[fmt_num(v) if (i >= len(hdrs) - 2 and isinstance(v, (int, float))) else str(v) for i, v in enumerate(r)] for r in rows])
    render_chart(grp_canvas, cs)


def draw_corr_matrix(cdata):
    corr_canvas.delete("all")
    fill_tree(corr_tree, [])
    if not cdata or len(cdata["cols"]) < 2:
        corr_canvas.create_text(210, 130, text="Need at least 2 numeric columns.", fill="#666666", font=("Segoe UI", 9))
        return
    cols, mat = cdata["cols"], cdata["matrix"]
    n = len(cols)
    lm, tm, sz = 110, 74, max(32, min(48, int(420 / n)))
    for j, c in enumerate(cols):
        corr_canvas.create_text(lm + (j + 0.5) * sz, tm - 8, text=c[:11] + ("…" if len(c) > 11 else ""), font=("Segoe UI", 8, "bold"), angle=35, anchor="w")
    for i, rname in enumerate(cols):
        corr_canvas.create_text(lm - 6, tm + (i + 0.5) * sz, text=rname[:14] + ("…" if len(rname) > 14 else ""), font=("Segoe UI", 8, "bold"), anchor="e")
        for j in range(n):
            v = mat[i][j]
            bg, fg = corr_color(v)
            x1, y1 = lm + j * sz, tm + i * sz
            corr_canvas.create_rectangle(x1, y1, x1 + sz, y1 + sz, fill=bg, outline="#cbd5e1")
            corr_canvas.create_text(x1 + sz / 2, y1 + sz / 2, text="—" if (v is None or math.isnan(v)) else f"{v:.2f}", font=("Consolas", 8, "bold"), fill=fg)
    fill_tree(corr_tree, [(a, b, f"{r:+.4f}", f"{'Strong' if abs(r) >= 0.7 else ('Moderate' if abs(r) >= 0.4 else 'Weak')} {'+' if r >= 0 else '-'}") for a, b, r in cdata["pairs"]])


def run_relationship():
    if is_busy or not selected_source:
        return
    sx = next((s for s in col_specs_global if s["col"] == rel_x_v.get()), None)
    sy = next((s for s in col_specs_global if s["col"] == rel_y_v.get()), None)
    if not sx or not sy or not is_numeric(sy["cat"]):
        messagebox.showwarning("Invalid Selection", "Y must be a numeric column.")
        return
    run_async(_rel_worker, source_relation_sql, active_where_clause, sx, sy)


def _rel_worker(con, rel_sql, where_clause, sx, sy):
    setup_views(con, rel_sql, where_clause)
    yn = safe_num(sy["col"], sy["cat"])
    if is_numeric(sx["cat"]):
        xn = safe_num(sx["col"], sx["cat"])
        n, r, sl, ic, r2 = con.execute(f"SELECT COUNT(*), corr({xn},{yn}), regr_slope({yn},{xn}), regr_intercept({yn},{xn}), regr_r2({yn},{xn}) FROM data WHERE {xn} IS NOT NULL AND {yn} IS NOT NULL").fetchall()[0]
        pts = con.execute(f"SELECT {xn},{yn} FROM data WHERE {xn} IS NOT NULL AND {yn} IS NOT NULL USING SAMPLE 600 ROWS").fetchall()
        rs = f"{r:+.4f}" if (r is not None and not math.isnan(r)) else "—"
        r2s = f"{r2:.4f}" if (r2 is not None and not math.isnan(r2)) else "—"
        cs = {
            "type": "scatter",
            "title": f"{sy['col']} vs. {sx['col']}",
            "subtitle": f"n = {n:,}  |  Pearson r = {rs}  |  R² = {r2s}",
            "x_label": sx["col"],
            "y_label": sy["col"],
            "xs": [float(p[0]) for p in pts],
            "ys": [float(p[1]) for p in pts],
            "slope": float(sl) if (sl is not None and not math.isnan(sl)) else None,
            "intercept": float(ic) if (ic is not None and not math.isnan(ic)) else None,
        }
        hdrs, rows = ["Metric", "Value"], [("Paired Rows", f"{n:,}"), ("Pearson r", rs), ("R²", r2s), ("OLS Slope", fmt_num(sl, 4)), ("OLS Intercept", fmt_num(ic, 4))]
    elif sx["cat"] == "temporal":
        qx = quote_ident(sx["col"])
        days = con.execute(f"SELECT date_diff('day', MIN({qx}), MAX({qx})) FROM data").fetchall()[0][0] or 0
        unit = "year" if days > 1460 else ("month" if days > 90 else "day")
        res = con.execute(f"SELECT CAST(date_trunc('{unit}', {qx}) AS VARCHAR), AVG({yn}), MEDIAN({yn}), COUNT(*) FROM data WHERE {qx} IS NOT NULL AND {yn} IS NOT NULL GROUP BY 1 ORDER BY 1 LIMIT 120").fetchall()
        cs = {"type": "line", "title": f"Mean {sy['col']} over {sx['col']} ({unit.title()})", "subtitle": f"{len(res)} periods", "labels": [r[0][:10] for r in res], "values": [float(r[1] or 0) for r in res]}
        hdrs, rows = [sx["col"], f"Mean {sy['col']}", f"Median {sy['col']}", "Count"], [(r[0][:10], fmt_num(r[1]), fmt_num(r[2]), f"{r[3]:,}") for r in res[:30]]
    else:
        qx = quote_ident(sx["col"])
        res = con.execute(f"SELECT COALESCE(CAST({qx} AS VARCHAR),'NULL'), AVG({yn}), MEDIAN({yn}), COUNT(*) FROM data WHERE {yn} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 15").fetchall()
        cs = {"type": "hbar", "title": f"Mean {sy['col']} by {sx['col']}", "subtitle": f"Top {len(res)} categories", "labels": [r[0] for r in res], "values": [float(r[1] or 0) for r in res]}
        hdrs, rows = [sx["col"], f"Mean {sy['col']}", f"Median {sy['col']}", "Count"], [(r[0], fmt_num(r[1]), fmt_num(r[2]), f"{r[3]:,}") for r in res]
    root.after(0, _on_rel_done, cs, hdrs, rows)


def _on_rel_done(cs, hdrs, rows):
    global latest_rel_result
    latest_rel_result = {"chart": cs, "headers": hdrs, "rows": rows}
    render_chart(rel_canvas, cs)


# --- Report Builder & Export ---
def pin_section(res, canvas):
    if not res:
        messagebox.showinfo("Nothing to Pin", "Run an analysis first.")
        return
    cs = res["chart"]
    pinned_sections.append({"title": cs["title"], "subtitle": cs.get("subtitle", ""), "headers": res["headers"], "rows": res["rows"][:40], "svg": render_chart(canvas, cs)})
    refresh_pinned()
    status_lbl.config(text=f"Pinned '{cs['title']}' to Report Builder.", fg="#1f6aa5")


def refresh_pinned():
    pinned_lb.delete(0, "end")
    for i, s in enumerate(pinned_sections, 1):
        pinned_lb.insert("end", f"{i}. {s['title']} ({len(s['rows'])} rows)")


def export_report():
    if not selected_source or not stats_rows_global:
        return
    base = os.path.splitext(os.path.basename(selected_source))[0]
    out = filedialog.asksaveasfilename(
        title="Export Analysis Report",
        initialfile=f"{base}_analysis_report.html",
        defaultextension=".html",
        filetypes=[("HTML Executive Report (with Charts)", "*.html"), ("Markdown Report", "*.md")],
    )
    if not out:
        return
    title = rep_title_v.get().strip() or f"Analysis Report — {os.path.basename(selected_source)}"
    notes = rep_notes.get("1.0", "end").strip()
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    if out.lower().endswith(".md"):
        lines = [f"# {title}", "", f"* **Source**: `{os.path.basename(selected_source)}` | **Generated**: {now} | **Rows**: {kpi_rows.cget('text')} | **Columns**: {kpi_cols.cget('text')}", ""]
        if active_where_clause:
            lines.append(f"* **Filter**: `{active_where_clause}`\n")
        if notes:
            lines.extend(["## Executive Takeaways", "", notes, ""])
        if rep_inc_stats.get():
            lines.extend(["## Column Statistical Summary", "", "| Column | Type | Min | 25% | Median | Mean | 75% | Max | Std Dev | Top Value |", "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |"])
            for r in stats_rows_global:
                lines.append(f"| {r['col']} | `{r['type']}` | {r['min']} | {r['q25']} | {r['median']} | {r['mean']} | {r['q75']} | {r['max']} | {r['stddev']} | {r['top']} |")
            lines.append("")
        if rep_inc_corr.get() and corr_data_global and corr_data_global["pairs"]:
            lines.extend(["## Top Numeric Correlations", "", "| Column A | Column B | Pearson r |", "| :--- | :--- | :--- |"])
            for a, b, rv in corr_data_global["pairs"][:20]:
                lines.append(f"| {a} | {b} | `{rv:+.4f}` |")
            lines.append("")
        for sec in pinned_sections:
            lines.extend([f"## {sec['title']}", f"*{sec['subtitle']}*\n", "| " + " | ".join(map(str, sec["headers"])) + " |", "| " + " | ".join(":---" for _ in sec["headers"]) + " |"])
            for r in sec["rows"]:
                lines.append("| " + " | ".join(str(v).replace("|", "\\|") for v in r) + " |")
            lines.append("")
        body = "\n".join(lines)
    else:
        cards = []
        if notes:
            cards.append(f'<div class="card"><h2>Executive Takeaways</h2><p style="white-space:pre-wrap">{html_lib.escape(notes)}</p></div>')
        if rep_inc_stats.get():
            trs = "".join(f"<tr><td><b>{html_lib.escape(r['col'])}</b></td><td><code>{html_lib.escape(r['type'])}</code></td><td>{r['min']}</td><td>{r['q25']}</td><td>{r['median']}</td><td>{r['mean']}</td><td>{r['q75']}</td><td>{r['max']}</td><td>{r['stddev']}</td><td>{html_lib.escape(r['top'])}</td></tr>" for r in stats_rows_global)
            cards.append(f'<div class="card"><h2>Column Statistical Summary</h2><table><thead><tr><th>Column</th><th>Type</th><th>Min</th><th>25%</th><th>Median</th><th>Mean</th><th>75%</th><th>Max</th><th>Std Dev</th><th>Top Value</th></tr></thead><tbody>{trs}</tbody></table></div>')
        if rep_inc_corr.get() and corr_data_global and corr_data_global["pairs"]:
            trs = "".join(f"<tr><td>{html_lib.escape(a)}</td><td>{html_lib.escape(b)}</td><td><span class='badge' style='background:{corr_color(rv)[0]};color:{corr_color(rv)[1]}'>{rv:+.4f}</span></td></tr>" for a, b, rv in corr_data_global["pairs"][:20])
            cards.append(f'<div class="card"><h2>Top Numeric Correlations</h2><table><thead><tr><th>Column A</th><th>Column B</th><th>Pearson r</th></tr></thead><tbody>{trs}</tbody></table></div>')
        for sec in pinned_sections:
            ths = "".join(f"<th>{html_lib.escape(str(h))}</th>" for h in sec["headers"])
            trs = "".join("<tr>" + "".join(f"<td>{html_lib.escape(str(v))}</td>" for v in r) + "</tr>" for r in sec["rows"])
            cards.append(f'<div class="card"><h2>{html_lib.escape(sec["title"])}</h2><p class="muted">{html_lib.escape(sec["subtitle"])}</p>{sec["svg"]}<table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table></div>')
        body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html_lib.escape(title)}</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;background:#f8fafc;color:#0f172a;padding:24px}}.wrap{{max-width:1160px;margin:auto}}
.hdr{{background:#0f172a;color:#fff;padding:20px 24px;border-radius:10px;margin-bottom:16px}}.hdr h1{{margin:0 0 4px;font-size:20px}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:16px}}.kpi{{background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:12px}}
.kpi b{{font-size:18px;display:block;margin-top:4px}}.card{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:18px;margin-bottom:16px;overflow-x:auto}}
h2{{margin:0 0 10px;font-size:15px;border-bottom:1px solid #e2e8f0;padding-bottom:6px}}table{{width:100%;border-collapse:collapse;font-size:12px;margin-top:10px}}
th,td{{text-align:left;padding:7px 9px;border-bottom:1px solid #e2e8f0;white-space:nowrap}}th{{background:#f1f5f9}}.badge{{padding:2px 6px;border-radius:4px;font-weight:600}}</style></head>
<body><div class="wrap"><div class="hdr"><h1>{html_lib.escape(title)}</h1><div>Source: {html_lib.escape(os.path.basename(selected_source))} | {now}</div></div>
<div class="kpis"><div class="kpi">TOTAL ROWS<b>{kpi_rows.cget("text")}</b></div><div class="kpi">COLUMNS<b>{kpi_cols.cget("text")}</b></div>
<div class="kpi">TOP CORRELATION<b>{html_lib.escape(kpi_corr.cget("text"))}</b></div><div class="kpi">FILE SIZE<b>{kpi_size.cget("text")}</b></div></div>
{"".join(cards)}</div></body></html>"""

    tmp = tempfile.NamedTemporaryFile(dir=os.path.dirname(os.path.abspath(out)), delete=False, mode="w", encoding="utf-8")
    tmp.write(body)
    tmp.close()
    os.replace(tmp.name, out)
    status_lbl.config(text=f"Report saved to {os.path.basename(out)}.", fg="#27ae60")


# --- UI Helpers & Lifecycle ---
def fill_tree(tree, rows):
    tree.delete(*tree.get_children())
    for r in rows:
        tree.insert("", "end", values=r)


def add_combo(parent, var, values=None, width=16):
    cb = ttk.Combobox(parent, textvariable=var, values=values or [], state="readonly", width=width, font=("Segoe UI", 8))
    cb.pack(side="left", padx=(0, 8))
    return cb


def set_controls(state):
    eff = state if selected_source else "disabled"
    open_btn.config(state=state)
    for w in (filter_entry, apply_btn, clear_btn, refresh_btn, export_btn, grp_run_btn, grp_pin_btn, rel_run_btn, rel_pin_btn):
        w.config(state=eff)


def _on_error(msg):
    global is_busy
    is_busy = False
    set_controls("normal")
    cancel_btn.config(state="disabled")
    status_lbl.config(text="Cancelled." if "interrupt" in msg.lower() else f"Error: {msg}", fg="#c0392b")
    if "interrupt" not in msg.lower():
        messagebox.showerror("Analysis Error", msg)


def cancel_query():
    with con_lock:
        if active_duckdb_con:
            try:
                active_duckdb_con.interrupt()
            except Exception:
                pass
    cancel_btn.config(state="disabled")


# --- Desktop Window ---
root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
root.title("Data Analysis & Reporting Tool")
root.geometry("1400x780")
root.minsize(1180, 600)

if HAS_DND:
    root.drop_target_register(DND_FILES)
    root.dnd_bind("<<Drop>>", lambda e: load_source(root.tk.splitlist(e.data)[0].strip()))

top = tk.Frame(root)
top.pack(fill="x", padx=16, pady=(12, 6))

open_btn = tk.Button(top, text="Open File", font=("Segoe UI", 10, "bold"), width=11, command=lambda: (p := filedialog.askopenfilename(filetypes=[("Parquet & CSV", "*.parquet *.csv *.tsv *.csv.gz")])) and load_source(p))
open_btn.pack(side="left")
file_lbl = tk.Label(top, text="Drag & drop or open a cleaned .parquet or .csv file" if HAS_DND else "Open a cleaned .parquet or .csv file", font=("Segoe UI", 10), fg="#555555")
file_lbl.pack(side="left", padx=12)

export_btn = tk.Button(top, text="Export Report...", font=("Segoe UI", 10, "bold"), bg="#1f6aa5", fg="white", width=15, state="disabled", command=export_report)
export_btn.pack(side="right")
refresh_btn = tk.Button(top, text="Re-Analyze", font=("Segoe UI", 9, "bold"), width=11, state="disabled", command=lambda: run_analysis(selected_source, source_relation_sql, filter_var.get().strip()))
refresh_btn.pack(side="right", padx=(0, 8))
cancel_btn = tk.Button(top, text="Cancel", font=("Segoe UI", 9), width=8, state="disabled", command=cancel_query)
cancel_btn.pack(side="right", padx=(0, 6))

# Filter Slice Bar
fbar = tk.LabelFrame(root, text="Analysis Slice (Optional SQL WHERE Filter)", font=("Segoe UI", 8, "bold"), padx=10, pady=5)
fbar.pack(fill="x", padx=16, pady=(0, 6))
filter_var = tk.StringVar()
filter_entry = tk.Entry(fbar, textvariable=filter_var, font=("Consolas", 9), width=65, state="disabled")
filter_entry.bind("<Return>", lambda _e: run_analysis(selected_source, source_relation_sql, filter_var.get().strip()) if selected_source else None)
filter_entry.pack(side="left", padx=(0, 6))
apply_btn = tk.Button(fbar, text="Apply Slice", font=("Segoe UI", 8, "bold"), state="disabled", command=lambda: run_analysis(selected_source, source_relation_sql, filter_var.get().strip()))
apply_btn.pack(side="left", padx=(0, 4))
clear_btn = tk.Button(fbar, text="Reset", font=("Segoe UI", 8), state="disabled", command=lambda: (filter_var.set(""), run_analysis(selected_source, source_relation_sql, "")))
clear_btn.pack(side="left")

# KPI Cards
kpis = tk.Frame(root)
kpis.pack(fill="x", padx=16, pady=(0, 6))


def kpi_card(title):
    f = tk.Frame(kpis, bd=1, relief="groove", bg="#ffffff", padx=12, pady=6)
    f.pack(side="left", fill="x", expand=True, padx=4)
    tk.Label(f, text=title, font=("Segoe UI", 8, "bold"), fg="#64748b", bg="#ffffff", anchor="w").pack(fill="x")
    lbl = tk.Label(f, text="—", font=("Segoe UI", 11, "bold"), fg="#0f172a", bg="#ffffff", anchor="w")
    lbl.pack(fill="x", pady=(2, 0))
    return lbl


kpi_rows, kpi_cols, kpi_corr, kpi_size = kpi_card("TOTAL ROWS"), kpi_card("COLUMNS"), kpi_card("STRONGEST CORRELATION"), kpi_card("FILE SIZE")

# Notebook Tabs
nb = ttk.Notebook(root)
nb.pack(fill="both", expand=True, padx=16, pady=4)

# Tab 1: Statistical Summary & Distributions
t1 = tk.Frame(nb)
nb.add(t1, text="  1. Statistical Summary & Distributions  ")
p1 = ttk.PanedWindow(t1, orient="horizontal")
p1.pack(fill="both", expand=True, padx=6, pady=6)

t1_left = tk.Frame(p1)
p1.add(t1_left, weight=3)
stat_cols = ("Column", "Type", "Min", "25%", "Median", "Mean", "75%", "Max", "Std Dev", "Top Value")
stats_tree = ttk.Treeview(t1_left, columns=stat_cols, show="headings")
for c in stat_cols:
    stats_tree.heading(c, text=c, anchor="w")
    stats_tree.column(c, width=130 if c in ("Column", "Top Value") else (95 if c == "Type" else 74), anchor="w", stretch=False)
stats_tree.bind("<<TreeviewSelect>>", on_select_stat_col)
sy1 = ttk.Scrollbar(t1_left, orient="vertical", command=stats_tree.yview)
sx1 = ttk.Scrollbar(t1_left, orient="horizontal", command=stats_tree.xview)
stats_tree.configure(yscrollcommand=sy1.set, xscrollcommand=sx1.set)
stats_tree.grid(row=0, column=0, sticky="nsew")
sy1.grid(row=0, column=1, sticky="ns")
sx1.grid(row=1, column=0, sticky="ew")
t1_left.grid_rowconfigure(0, weight=1)
t1_left.grid_columnconfigure(0, weight=1)

t1_right = tk.LabelFrame(p1, text="Distribution", font=("Segoe UI", 9, "bold"), padx=6, pady=6)
p1.add(t1_right, weight=2)
dist_canvas = tk.Canvas(t1_right, bg="#ffffff", highlightthickness=0)
dist_canvas.pack(fill="both", expand=True)
dist_canvas.bind("<Configure>", lambda _e: render_chart(dist_canvas, latest_dist_chart))

# Tab 2: Group By & Aggregations
t2 = tk.Frame(nb)
nb.add(t2, text="  2. Group By & Aggregations  ")
gctrl = tk.Frame(t2)
gctrl.pack(fill="x", padx=8, pady=8)

grp_c1_v, grp_c2_v, grp_grain_v, grp_m_v, grp_agg_v, grp_topn_v, grp_ctype_v = (
    tk.StringVar(), tk.StringVar(value="(None)"), tk.StringVar(value="Month"), tk.StringVar(), tk.StringVar(value="SUM"), tk.StringVar(value="Top 20"), tk.StringVar(value="Bar Chart")
)
tk.Label(gctrl, text="Group By:", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 4))
grp_c1 = add_combo(gctrl, grp_c1_v, width=16)
tk.Label(gctrl, text="Then:", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 4))
grp_c2 = add_combo(gctrl, grp_c2_v, width=14)
tk.Label(gctrl, text="Date:", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 4))
add_combo(gctrl, grp_grain_v, ["Raw", "Day", "Week", "Month", "Quarter", "Year"], width=8)
tk.Label(gctrl, text="Metric:", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 4))
grp_m = add_combo(gctrl, grp_m_v, width=16)
add_combo(gctrl, grp_agg_v, ["SUM", "AVG", "MEDIAN", "MIN", "MAX", "COUNT", "COUNT DISTINCT", "STDDEV"], width=13)
add_combo(gctrl, grp_topn_v, ["Top 10", "Top 20", "Top 50", "All"], width=8)
add_combo(gctrl, grp_ctype_v, ["Bar Chart", "Horizontal Bar", "Line Trend"], width=13)

grp_run_btn = tk.Button(gctrl, text="Run", font=("Segoe UI", 8, "bold"), width=7, state="disabled", command=run_groupby)
grp_run_btn.pack(side="left", padx=(0, 6))
grp_pin_btn = tk.Button(gctrl, text="+ Pin to Report", font=("Segoe UI", 8, "bold"), state="disabled", command=lambda: pin_section(latest_grp_result, grp_canvas))
grp_pin_btn.pack(side="right")

p2 = ttk.PanedWindow(t2, orient="horizontal")
p2.pack(fill="both", expand=True, padx=8, pady=(0, 8))
t2_left = tk.Frame(p2)
p2.add(t2_left, weight=2)
grp_tree = ttk.Treeview(t2_left, show="headings")
gy = ttk.Scrollbar(t2_left, orient="vertical", command=grp_tree.yview)
grp_tree.configure(yscrollcommand=gy.set)
grp_tree.pack(side="left", fill="both", expand=True)
gy.pack(side="right", fill="y")

t2_right = tk.LabelFrame(p2, text="Aggregated Chart", font=("Segoe UI", 9, "bold"), padx=6, pady=6)
p2.add(t2_right, weight=3)
grp_canvas = tk.Canvas(t2_right, bg="#ffffff", highlightthickness=0)
grp_canvas.pack(fill="both", expand=True)
grp_canvas.bind("<Configure>", lambda _e: render_chart(grp_canvas, latest_grp_result["chart"]) if latest_grp_result else None)

# Tab 3: Correlations & Relationships
t3 = tk.Frame(nb)
nb.add(t3, text="  3. Correlations & Relationships  ")
p3 = ttk.PanedWindow(t3, orient="horizontal")
p3.pack(fill="both", expand=True, padx=8, pady=8)

t3_left = tk.LabelFrame(p3, text="Correlation Matrix & Ranked Pairs", font=("Segoe UI", 9, "bold"), padx=6, pady=6)
p3.add(t3_left, weight=3)
corr_canvas = tk.Canvas(t3_left, bg="#ffffff", height=300, highlightthickness=0)
corr_canvas.pack(fill="both", expand=True)
corr_tree = ttk.Treeview(t3_left, columns=("Col A", "Col B", "Pearson r", "Strength"), show="headings", height=7)
for ct, wt in (("Col A", 145), ("Col B", 145), ("Pearson r", 85), ("Strength", 120)):
    corr_tree.heading(ct, text=ct, anchor="w")
    corr_tree.column(ct, width=wt, anchor="w")
corr_tree.pack(fill="x", pady=(6, 0))

t3_right = tk.LabelFrame(p3, text="2-Variable Explorer", font=("Segoe UI", 9, "bold"), padx=6, pady=6)
p3.add(t3_right, weight=3)
rctrl = tk.Frame(t3_right)
rctrl.pack(fill="x", pady=(0, 6))
rel_x_v, rel_y_v = tk.StringVar(), tk.StringVar()
tk.Label(rctrl, text="X:", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 4))
rel_x = add_combo(rctrl, rel_x_v, width=18)
tk.Label(rctrl, text="Y (Numeric):", font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 4))
rel_y = add_combo(rctrl, rel_y_v, width=18)
rel_run_btn = tk.Button(rctrl, text="Plot", font=("Segoe UI", 8, "bold"), width=7, state="disabled", command=run_relationship)
rel_run_btn.pack(side="left", padx=(0, 6))
rel_pin_btn = tk.Button(rctrl, text="+ Pin to Report", font=("Segoe UI", 8, "bold"), state="disabled", command=lambda: pin_section(latest_rel_result, rel_canvas))
rel_pin_btn.pack(side="right")

rel_canvas = tk.Canvas(t3_right, bg="#ffffff", highlightthickness=0)
rel_canvas.pack(fill="both", expand=True)
rel_canvas.bind("<Configure>", lambda _e: render_chart(rel_canvas, latest_rel_result["chart"]) if latest_rel_result else None)

# Tab 4: Report Builder
t4 = tk.Frame(nb)
nb.add(t4, text="  4. Report Builder  ")
rc = tk.Frame(t4, padx=12, pady=10)
rc.pack(fill="both", expand=True)

tk.Label(rc, text="Report Title:", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w", pady=(0, 6))
rep_title_v = tk.StringVar(value="Executive Data Analysis Report")
tk.Entry(rc, textvariable=rep_title_v, font=("Segoe UI", 9), width=60).grid(row=0, column=1, sticky="w", padx=8, pady=(0, 6))

rep_inc_stats = tk.BooleanVar(value=True)
tk.Checkbutton(rc, text="Include Column Statistical Summary Table", variable=rep_inc_stats, font=("Segoe UI", 9)).grid(row=1, column=0, columnspan=2, sticky="w")
rep_inc_corr = tk.BooleanVar(value=True)
tk.Checkbutton(rc, text="Include Top Numeric Correlations Table", variable=rep_inc_corr, font=("Segoe UI", 9)).grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 8))

tk.Label(rc, text="Executive Takeaways / Analyst Notes:", font=("Segoe UI", 9, "bold")).grid(row=3, column=0, columnspan=2, sticky="w")
rep_notes = tk.Text(rc, height=6, font=("Segoe UI", 9), wrap="word")
rep_notes.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(4, 10))

ph = tk.Frame(rc)
ph.grid(row=5, column=0, columnspan=2, sticky="ew")
tk.Label(ph, text="Pinned Charts & Tables:", font=("Segoe UI", 9, "bold")).pack(side="left")
tk.Button(ph, text="Remove Selected", font=("Segoe UI", 8), command=lambda: (pinned_lb.curselection() and (pinned_sections.pop(pinned_lb.curselection()[0]), refresh_pinned()))).pack(side="right")

pinned_lb = tk.Listbox(rc, height=7, font=("Consolas", 9))
pinned_lb.grid(row=6, column=0, columnspan=2, sticky="nsew", pady=(4, 8))
rc.grid_rowconfigure(6, weight=1)
rc.grid_columnconfigure(1, weight=1)

status_lbl = tk.Label(root, text="Open a cleaned Parquet or CSV file to analyze and build reports.", font=("Segoe UI", 9), fg="#555555", anchor="w")
status_lbl.pack(fill="x", padx=16, pady=(4, 10))

root.mainloop()