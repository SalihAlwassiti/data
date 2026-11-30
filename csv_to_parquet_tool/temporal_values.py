from datetime import date, datetime
import re
import warnings
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc


_OFFSET = re.compile(r"(?:UTC|GMT)?([+-])(\d{1,2})(?::?(\d{2}))?", re.IGNORECASE)
_YEAR_FIRST = r"\d{4}[-/]\d{1,2}[-/]\d{1,2}"
_ISO_LIKE = _YEAR_FIRST + r"(?:[Tt ]\d{1,2}:\d{2}.*)?"
_DAY_MONTH_DATE = re.compile(r"\d{1,2}([/.-])\d{1,2}\1\d{4}")


def normalize_timezone(value):
    value = value.strip()
    if value.upper() in {"UTC", "GMT", "Z"}:
        return "UTC"
    offset = _OFFSET.fullmatch(value)
    if offset:
        sign, hours, minutes = offset.groups()
        hours, minutes = int(hours), int(minutes or 0)
        if hours < 24 and minutes < 60:
            return f"{sign}{hours:02d}:{minutes:02d}" if hours or minutes else "UTC"
    else:
        try:
            return ZoneInfo(value).key
        except (ZoneInfoNotFoundError, ValueError):
            pass
    raise ValueError(f"Unknown timezone '{value}'. Use UTC, UTC+03:00, or a name such as Europe/Paris.")


def parse_temporal_options(text, *, timestamp):
    """Parse an optional format, timezone, or a format followed by a pipe and timezone."""
    if not text:
        return None, None

    date_format, zone = text, None
    if timestamp:
        before, separator, after = text.rpartition("|")
        if separator and "%" not in after:
            date_format = before.strip() or None
            zone = normalize_timezone(after) if after.strip() else None
        elif "%" not in text and text not in {"mixed", "ISO8601"}:
            return None, normalize_timezone(text)

    if date_format:
        if "%" not in date_format and date_format not in {"mixed", "ISO8601"}:
            raise ValueError("Use a date format such as %d/%m/%Y.")
        try:
            pd.to_datetime(["example"], format=date_format, errors="coerce")
        except (ValueError, TypeError, re.error) as exc:
            raise ValueError(f"Invalid date format '{date_format}': {exc}") from exc
    return date_format, zone


def _parse_temporal(series, date_format=None):
    dtype = series.dtype
    if isinstance(dtype, pd.ArrowDtype) and pa.types.is_timestamp(dtype.pyarrow_dtype):
        native = series.array.__arrow_array__().to_pandas()
        return pd.Series(native.array, index=series.index)
    if pd.api.types.is_datetime64_any_dtype(dtype):
        return series

    kind = pd.api.types.infer_dtype(series, skipna=True)
    if kind in {"date", "datetime", "datetime64"}:
        return pd.to_datetime(series, errors="coerce")
    if kind not in {"string", "unicode", "empty"} and date_format:
        # Workbook cells can already contain real dates alongside text.
        return series.map(lambda value: _parse_one(value, date_format))
    source = series.astype("string[pyarrow]").str.strip()
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="In a future version of pandas, parsing datetimes with mixed time zones")
        warnings.filterwarnings("error", message=r"Parsed string .* included an un-recognized timezone")
        try:
            parsed = pd.to_datetime(source, format=date_format or "mixed", errors="coerce")
        except (ValueError, FutureWarning):
            return series.map(lambda value: _parse_one(value, date_format))
    if pd.api.types.is_datetime64_any_dtype(parsed.dtype):
        return parsed
    # Parse mixed offsets individually so sub-microsecond precision is retained.
    return series.map(lambda value: _parse_one(value, date_format))


def _parse_one(value, date_format):
    if isinstance(value, (date, datetime)):
        return pd.Timestamp(value)
    if isinstance(value, str):
        with warnings.catch_warnings():
            warnings.filterwarnings("error", message=r"Parsed string .* included an un-recognized timezone")
            try:
                return pd.to_datetime(value.strip(), format=date_format or "mixed", errors="coerce")
            except FutureWarning:
                return pd.NaT
    return pd.NaT


def _inferred_zone(parsed):
    if pd.api.types.is_datetime64_any_dtype(parsed.dtype):
        zone = parsed.dt.tz
        return normalize_timezone(str(zone)) if zone is not None else None
    zones = {
        normalize_timezone(str(value.tzinfo))
        for value in parsed.dropna()
        if value.tzinfo is not None
    }
    return next(iter(zones)) if len(zones) == 1 else "UTC" if zones else None


def infer_timestamp_timezone(series, date_format=None):
    dtype = series.dtype
    if isinstance(dtype, pd.ArrowDtype) and pa.types.is_timestamp(dtype.pyarrow_dtype):
        return dtype.pyarrow_dtype.tz
    return _inferred_zone(_parse_temporal(series, date_format))


def infer_text_temporal(non_null):
    """Recognize date-like text without interpreting ambiguous day and month positions."""
    first = non_null.iloc[0]
    if not isinstance(first, str):
        return None
    first = first.strip()
    if re.fullmatch(_ISO_LIKE, first):
        text = non_null.astype("string[pyarrow]").str.strip()
        if not text.str.fullmatch(_ISO_LIKE).all():
            return None
        parsed = _parse_temporal(text, "ISO8601")
        if parsed.isna().any():
            date_parts = text.str.replace(r"[Tt ].*$", "", regex=True)
            if _parse_temporal(date_parts, "ISO8601").isna().any():
                return None
            parsed = _parse_temporal(text)
            if parsed.isna().any():
                return None
        if text.str.fullmatch(_YEAR_FIRST).all():
            return "date32[pyarrow]", ""
        zone = _inferred_zone(parsed)
        unit = "ns" if text.str.contains(r":\d{2}[.,]\d{7,}").any() else "us"
        return f"timestamp[{unit}][pyarrow]", zone or ""

    match = _DAY_MONTH_DATE.fullmatch(first)
    if not match:
        return None
    separator = match[1]
    text = non_null.astype("string[pyarrow]").str.strip()
    sep = re.escape(separator)
    if not text.str.fullmatch(rf"\d{{1,2}}{sep}\d{{1,2}}{sep}\d{{4}}").all():
        return None
    parts = text.str.split(separator, expand=True)
    day_first = (parts[0].astype(int) > 12).any()
    month_first = (parts[1].astype(int) > 12).any()
    if day_first == month_first:
        return None
    fields = ("%d", "%m", "%Y") if day_first else ("%m", "%d", "%Y")
    date_format = separator.join(fields)
    if _parse_temporal(text, date_format).isna().any():
        return None
    return "date32[pyarrow]", date_format


def cast_temporal(series, target, date_format):
    """Parse temporal cells and preserve or assign the output timezone."""
    dtype = series.dtype
    if pa.types.is_date(target) and isinstance(dtype, pd.ArrowDtype) and pa.types.is_date(dtype.pyarrow_dtype):
        return pc.cast(series.array.__arrow_array__(), target)
    parsed = _parse_temporal(series, date_format)
    vectorized = pd.api.types.is_datetime64_any_dtype(parsed.dtype)
    if pa.types.is_date(target):
        dates = parsed.dt.date if vectorized else parsed.map(lambda value: value.date() if pd.notna(value) else None)
        return pa.array(dates, type=target, from_pandas=True)

    zone = target.tz
    if vectorized:
        if parsed.dt.tz is not None:
            if zone is None:
                raise ValueError("Found timezone-aware values. Set a timezone such as UTC for this column.")
            parsed = parsed.dt.tz_convert(zone)
        elif zone is not None:
            parsed = parsed.dt.tz_localize(zone, ambiguous="NaT", nonexistent="NaT")
        try:
            return pa.array(parsed.dt.as_unit(target.unit), type=target, from_pandas=True)
        except (pd.errors.OutOfBoundsDatetime, OverflowError):
            # One timestamp may be outside the selected precision's representable range.
            pass

    def convert(value):
        if pd.isna(value):
            return None
        stamp = pd.Timestamp(value)
        if stamp.tzinfo is not None:
            if zone is None:
                raise ValueError("Found timezone-aware values. Set a timezone such as UTC for this column.")
            stamp = stamp.tz_convert(zone)
        elif zone is not None:
            stamp = stamp.tz_localize(zone, ambiguous="NaT", nonexistent="NaT")
        if pd.isna(stamp):
            return None
        try:
            return stamp.as_unit(target.unit)
        except (pd.errors.OutOfBoundsDatetime, OverflowError):
            return None

    return pa.array(parsed.map(convert), type=target, from_pandas=True)
