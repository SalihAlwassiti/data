from base64 import b64encode
from dataclasses import dataclass
from datetime import datetime
from html import escape
from io import BytesIO
import math
import os
from pathlib import Path
import tempfile

from .analysis import Analysis


@dataclass(frozen=True)
class ReportSection:
    analysis: Analysis
    image: bytes | None = None


def display_value(value):
    if value is None:
        return "(NULL)"
    if value == "":
        return '"" (empty)'
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def _plot_label(value, max_length=36):
    label = display_value(value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return label if len(label) <= max_length else label[:max_length - 1] + "…"


def render_chart(chart, *, dark=False):
    """Render a chart image for the desktop preview or self-contained HTML report."""
    if chart is None or not chart.points:
        return None

    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.dates import AutoDateLocator, ConciseDateFormatter
    from matplotlib.figure import Figure

    if dark:
        surface = "#1b1d1f"
        spine_color = "#3e4247"
        tick_color = "#9ca3af"
        label_color = "#dce4ee"
        series_color = "#3b8ed0"
        zero_color = "#6b7280"
        grid_color = "#3e4247"
        grid_alpha = 0.55
    else:
        surface = "white"
        spine_color = "#b9c6d6"
        tick_color = "#35465c"
        label_color = "#293e55"
        series_color = "#1976ad"
        zero_color = "#536981"
        grid_color = "#b9c6d6"
        grid_alpha = 0.28

    if chart.kind == "bars":
        height = min(16, max(3.2, 0.32 * len(chart.points) + 1.3))
    else:
        height = 3.6
    figure = Figure(figsize=(8.4, height), dpi=110, facecolor=surface, layout="constrained")
    axes = figure.add_subplot()
    axes.set_facecolor(surface)
    axes.spines[["top", "right"]].set_visible(False)
    axes.spines[["left", "bottom"]].set_color(spine_color)
    axes.set_axisbelow(True)
    axes.tick_params(colors=tick_color, labelsize=9)
    axes.xaxis.label.set_color(label_color)
    axes.yaxis.label.set_color(label_color)
    color = series_color

    if chart.kind == "bars":
        rows = [(key, float(value)) for key, value in chart.points if value is not None and math.isfinite(float(value))]
        if not rows:
            return None
        labels, values = zip(*rows)
        positions = range(len(rows))
        axes.barh(positions, values, color=color, height=0.65)
        axes.set_yticks(positions, [_plot_label(key) for key in labels])
        axes.invert_yaxis()
        axes.set_xlabel(_plot_label(chart.y_label, 70))
        axes.grid(axis="x", color=grid_color, alpha=grid_alpha)
        axes.axvline(0, color=zero_color, linewidth=0.7)
    elif chart.kind == "histogram":
        bounds = [(low, high) for low, high, _ in chart.points]
        positions = range(len(bounds))
        axes.bar(positions, [count for _, _, count in chart.points], color=color, width=0.94)
        step = max(1, math.ceil(len(bounds) / 6))
        ticks = list(positions)[::step]
        axes.set_xticks(ticks, [f"{bounds[i][0]:.4g}\nto {bounds[i][1]:.4g}" for i in ticks])
        axes.set_xlabel(_plot_label(chart.x_label, 70))
        axes.set_ylabel(chart.y_label)
        axes.grid(axis="y", color=grid_color, alpha=grid_alpha)
    else:
        points = [(x, y) for x, y in chart.points if x is not None and y is not None and math.isfinite(float(y))]
        if not points:
            return None
        x, y = zip(*points)
        if chart.kind == "line":
            axes.plot(x, y, color=color, linewidth=2, marker="o", markersize=4)
            locator = AutoDateLocator()
            axes.xaxis.set_major_locator(locator)
            axes.xaxis.set_major_formatter(ConciseDateFormatter(locator))
        else:
            axes.scatter(x, y, color=color, alpha=0.58 if dark else 0.52, s=17, linewidths=0)
        axes.set_xlabel(_plot_label(chart.x_label, 70))
        axes.set_ylabel(_plot_label(chart.y_label, 70))
        axes.grid(color=grid_color, alpha=grid_alpha)

    output = BytesIO()
    FigureCanvasAgg(figure).print_png(output)
    return output.getvalue()


def make_section(result):
    return ReportSection(result, render_chart(result.chart))


def _render_section(section):
    result = section.analysis
    filters = " and ".join(rule.description() for rule in result.scope.filters) or "All rows"
    head = "".join(f"<th scope='col'>{escape(name)}</th>" for name in result.table.headers)
    rows = "".join(
        "<tr>" + "".join(f"<td>{escape(display_value(value))}</td>" for value in row) + "</tr>"
        for row in result.table.rows
    )
    if not rows:
        rows = f"<tr><td colspan='{len(result.table.headers)}'>No results for this selection.</td></tr>"
    notes = "".join(f"<p class='note'>{escape(note)}</p>" for note in result.notes)
    chart = ""
    if section.image is not None:
        image = b64encode(section.image).decode("ascii")
        chart = f"<img alt='{escape(result.title, quote=True)} chart' src='data:image/png;base64,{image}'>"
    return (
        f"<section><h2>{escape(result.title)}</h2>"
        f"<p class='scope'>{result.row_count:,} rows analyzed · {escape(filters)}</p>"
        f"{notes}{chart}<div class='table-wrap'><table><thead><tr>{head}</tr></thead>"
        f"<tbody>{rows}</tbody></table></div></section>"
    )


_REPORT_STYLE = """
:root {color-scheme: light; --ink: #152842; --muted: #516178; --line: #d9e2ee; --accent: #176fa0;}
* {box-sizing: border-box;}
body {margin: 0; background: #edf3f8; color: var(--ink); font: 15px/1.55 system-ui, sans-serif;}
main {max-width: 1160px; padding: 44px 32px; margin: auto;}
header {background: #142d47; color: white; padding: 30px 34px; border-radius: 12px;}
header p {margin: 8px 0 0; color: #dbe7f3; overflow-wrap: anywhere;}
h1 {font-size: 34px; line-height: 1.18; margin: 0; overflow-wrap: anywhere;}
h2 {font-size: 21px; line-height: 1.3; margin: 0 0 10px; overflow-wrap: anywhere;}
section {background: white; border: 1px solid var(--line); border-radius: 12px; padding: 25px 28px; margin: 18px 0;}
.scope {color: var(--accent); font-weight: 600; overflow-wrap: anywhere;}
.note {color: var(--muted); margin: 6px 0; overflow-wrap: anywhere;}
.notes {white-space: pre-wrap; overflow-wrap: anywhere;}
img {display: block; width: auto; max-width: 100%; max-height: 850px; margin: 12px 0;}
.table-wrap {overflow-x: auto;}
table {border-collapse: collapse; width: 100%; text-align: left; font-variant-numeric: tabular-nums;}
td,th {padding: 7px 10px; border-bottom: 1px solid var(--line); overflow-wrap: anywhere;}
th {background: #e6eff7; color: #183858;}
tbody tr:nth-child(even) {background: #f7f9fc;}
@media (max-width: 650px) {main {padding: 18px 12px;} header,section {padding: 18px;} h1 {font-size: 27px;}}
@media print {body,header {background: white; color: black;} main {padding: 0;} header p {color: #334155;}
section {border: 0; padding: 8px 0;} thead {display: table-header-group;} tr,img {break-inside: avoid;}}
"""


def write_report(destination, source, title, notes, sections, *, check=lambda: None):
    """Save a complete HTML report atomically outside the source path."""
    if not sections:
        raise ValueError("Add at least one analysis to the report.")
    if any(section.analysis.scope.source != source for section in sections):
        raise ValueError("All sections must come from the open dataset.")
    check()
    source.verify()
    destination = Path(destination).resolve()
    if destination == source.path or (destination.exists() and destination.samefile(source.path)):
        raise ValueError("Choose a report destination different from the input file.")
    if destination.suffix.lower() not in (".html", ".htm"):
        raise ValueError("Use an .html file name for the report.")

    title = title.strip() or f"{source.path.stem} analysis"
    date = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    intro = f"<section><h2>Notes</h2><div class='notes'>{escape(notes.strip())}</div></section>" if notes.strip() else ""
    fallbacks = ""
    if source.fallback_columns:
        names = ", ".join(source.fallback_columns)
        fallbacks = f"<p>CSV columns retained as text after validation: {escape(names)}</p>"
    heading = (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)}</title><style>{_REPORT_STYLE}</style></head><body><main>"
        f"<header><h1>{escape(title)}</h1><p>{escape(source.path.name)} · {source.row_count:,} source rows "
        f"· {len(source.columns):,} columns</p><p>Generated {escape(date)}</p>{fallbacks}</header>{intro}"
    )
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=destination.parent, prefix=".analysis-report-", suffix=".tmp", delete=False,
        ) as output:
            temporary = Path(output.name)
            output.write(heading)
            for section in sections:
                check()
                output.write(_render_section(section))
            output.write("</main></body></html>")
            output.flush()
            os.fsync(output.fileno())
        source.verify()
        check()
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination
