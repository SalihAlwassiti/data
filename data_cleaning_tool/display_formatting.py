import math


def format_duration(seconds):
    if seconds < 1.0:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60.0:
        return f"{seconds:.2f}s"
    mins, secs = divmod(seconds, 60)
    return f"{int(mins)}m {secs:.1f}s"


def format_preview_cell(val):
    if val is None:
        return "NULL"
    s = str(val).replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    if s == "":
        return '"" (empty)'
    return s


def format_numeric_stat(val):
    if val is None:
        return "NULL"
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return str(val)
    if math.isnan(fval):
        return "NaN"
    if math.isinf(fval):
        return "Inf" if fval > 0 else "-Inf"
    if fval == 0.0:
        return "0"
    for scale, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(fval) >= scale:
            short = f"{fval / scale:.2f}".rstrip("0").rstrip(".")
            return f"{short}{suffix}"
    if abs(fval) < 0.01:
        return f"{fval:.4g}"
    return f"{fval:,.2f}".rstrip("0").rstrip(".")


def format_pct(count, total):
    if total <= 0 or count <= 0:
        return "0%"
    if count >= total:
        return "100%"
    pct = (count / total) * 100.0
    if pct < 0.1:
        return "<0.1%"
    return f"{pct:.1f}%"


def get_pct_red_colors(pct_val):
    """Return dark-mode (bg_hex, fg_hex) scaling smoothly from soft dark red (>0%) to max red (>=20%)."""
    if pct_val <= 0.0:
        return "#2b2d30", "#9ca3af"

    t = min(pct_val / 20.0, 1.0)
    # Interpolate from subtle dark red (#5c2121) to saturated red (#dc2626)
    r = round(92 + (220 - 92) * t)
    g = round(33 + (38 - 33) * t)
    b = round(33 + (38 - 33) * t)
    bg_hex = f"#{r:02x}{g:02x}{b:02x}"
    fg_hex = "#ffffff" if t >= 0.45 else "#fecaca"
    return bg_hex, fg_hex
