from dataclasses import dataclass, replace
import re

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

if __package__:
    from .temporal_values import cast_temporal, infer_text_temporal, infer_timestamp_timezone, parse_temporal_options
else:
    from temporal_values import cast_temporal, infer_text_temporal, infer_timestamp_timezone, parse_temporal_options


BEST_DATA_TYPES = [
    "--- Text & Categorical ---",
    "string[pyarrow]",
    "category",
    "--- Signed Integers ---",
    "int8[pyarrow]",
    "int16[pyarrow]",
    "int32[pyarrow]",
    "int64[pyarrow]",
    "--- Unsigned Integers ---",
    "uint8[pyarrow]",
    "uint16[pyarrow]",
    "uint32[pyarrow]",
    "uint64[pyarrow]",
    "--- Floating Point & Decimal ---",
    "float32[pyarrow]",
    "float64[pyarrow]",
    "decimal128[pyarrow]",
    "--- Boolean ---",
    "bool[pyarrow]",
    "--- Date & Time ---",
    "date32[pyarrow]",
    "timestamp[s][pyarrow]",
    "timestamp[ms][pyarrow]",
    "timestamp[us][pyarrow]",
    "timestamp[ns][pyarrow]",
    "--- Binary ---",
    "binary[pyarrow]",
]

_DECIMAL_OPTIONS = re.compile(r"(?:\(\s*(\d+)\s*,\s*(\d+)\s*\)|(\d+)\s*,\s*(\d+))")
_DICTIONARY_TYPE = pa.dictionary(pa.int32(), pa.string())
_CAST_ERRORS = (pa.ArrowInvalid, pa.ArrowTypeError, pa.ArrowNotImplementedError, TypeError, ValueError, OverflowError)
_BOOL_VALUES = {
    "true": True, "false": False, "1": True, "0": False, "1.0": True, "0.0": False,
    "yes": True, "no": False, "t": True, "f": False, "y": True, "n": False,
}


@dataclass(frozen=True)
class ColumnSuggestion:
    data_type: str = "string[pyarrow]"
    narrow_type: str | None = None
    options: str = ""


@dataclass(frozen=True)
class ColumnConversion:
    arrow_type: pa.DataType
    date_format: str | None = None


def column_options_kind(data_type):
    if data_type.startswith("timestamp["):
        return "timestamp"
    if data_type == "date32[pyarrow]":
        return "date"
    if data_type == "decimal128[pyarrow]":
        return "decimal"
    return None


def parse_column_conversion(data_type, options=""):
    options = options.strip()
    kind = column_options_kind(data_type)
    if kind == "decimal":
        match = _DECIMAL_OPTIONS.fullmatch(options)
        if not match:
            raise ValueError("Enter decimal precision and scale as (precision, scale), for example (18, 2).")
        precision, scale = (int(value) for value in match.groups() if value is not None)
        if not 1 <= precision <= 38 or not 0 <= scale <= precision:
            raise ValueError("Decimal precision must be 1–38 and scale must be 0–precision.")
        return ColumnConversion(pa.decimal128(precision, scale))
    if kind in {"date", "timestamp"}:
        date_format, zone = parse_temporal_options(options, timestamp=kind == "timestamp")
        unit = data_type.removeprefix("timestamp[").split("]", 1)[0]
        target = pa.date32() if kind == "date" else pa.timestamp(unit, zone)
        return ColumnConversion(target, date_format)
    if data_type == "category":
        return ColumnConversion(_DICTIONARY_TYPE)
    if data_type == "string[pyarrow]":
        return ColumnConversion(pa.large_string())
    return ColumnConversion(pa.type_for_alias(data_type.removesuffix("[pyarrow]")))


def needs_timestamp_timezone(conversion):
    return pa.types.is_timestamp(conversion.arrow_type) and conversion.arrow_type.tz is None


def resolve_timestamp_timezone(conversion, sample):
    if not needs_timestamp_timezone(conversion):
        return conversion
    zone = infer_timestamp_timezone(sample, conversion.date_format) if sample is not None else None
    if zone is None and conversion.date_format and re.search(r"(?<!%)%[zZ]", conversion.date_format):
        zone = "UTC"
    return replace(conversion, arrow_type=pa.timestamp(conversion.arrow_type.unit, zone)) if zone else conversion


def infer_column_type(series):
    if series is None:
        return ColumnSuggestion()

    dtype = series.dtype
    if isinstance(dtype, pd.ArrowDtype):
        arrow_type = dtype.pyarrow_dtype
        if pa.types.is_dictionary(arrow_type) and (
            pa.types.is_string(arrow_type.value_type) or pa.types.is_large_string(arrow_type.value_type)
        ):
            return ColumnSuggestion("category")
        if pa.types.is_timestamp(arrow_type):
            return ColumnSuggestion(f"timestamp[{arrow_type.unit}][pyarrow]", options=arrow_type.tz or "")
        if pa.types.is_date(arrow_type):
            return ColumnSuggestion("date32[pyarrow]")
        if pa.types.is_decimal128(arrow_type) and 0 <= arrow_type.scale <= arrow_type.precision:
            return ColumnSuggestion(
                "decimal128[pyarrow]", options=f"({arrow_type.precision}, {arrow_type.scale})",
            )
        if pa.types.is_binary(arrow_type) or pa.types.is_large_binary(arrow_type) or pa.types.is_fixed_size_binary(arrow_type):
            return ColumnSuggestion("binary[pyarrow]")

    non_null = series.dropna()
    if pd.api.types.is_datetime64_any_dtype(dtype):
        unit = series.dt.unit
        zone = getattr(dtype, "tz", None)
        return ColumnSuggestion(f"timestamp[{unit}][pyarrow]", options=str(zone) if zone else "")
    if pd.api.types.is_bool_dtype(dtype):
        return ColumnSuggestion("bool[pyarrow]")
    if pd.api.types.is_integer_dtype(dtype):
        return _suggest_integer(non_null)
    if pd.api.types.is_float_dtype(dtype):
        return ColumnSuggestion("float64[pyarrow]")
    if non_null.empty:
        return ColumnSuggestion()

    kind = pd.api.types.infer_dtype(non_null, skipna=True)
    if kind == "boolean":
        return ColumnSuggestion("bool[pyarrow]")
    if kind == "integer":
        return _suggest_integer(non_null)
    if kind in {"floating", "mixed-integer-float"}:
        return ColumnSuggestion("float64[pyarrow]")
    if kind == "date" or kind == "datetime" and all(value.hour == value.minute == value.second == value.microsecond == 0 for value in non_null):
        # Excel gives date-formatted cells as midnight datetime values.
        return ColumnSuggestion("date32[pyarrow]")
    if kind in {"datetime", "datetime64"}:
        zone = infer_timestamp_timezone(non_null)
        return ColumnSuggestion("timestamp[us][pyarrow]", options=zone or "")
    if kind == "bytes":
        return ColumnSuggestion("binary[pyarrow]")
    if kind in {"string", "unicode"}:
        temporal = infer_text_temporal(non_null)
        if temporal:
            name, options = temporal
            return ColumnSuggestion(name, options=options)
        if len(non_null) >= 20:
            unique = non_null.nunique()
            if unique <= 50 and unique / len(non_null) <= 0.15:
                return ColumnSuggestion(narrow_type="category")
    return ColumnSuggestion()


def _suggest_integer(non_null):
    if non_null.empty:
        return ColumnSuggestion("int64[pyarrow]")

    minimum, maximum = int(non_null.min()), int(non_null.max())
    if minimum >= 0:
        choices = [(bits, 0, (1 << bits) - 1) for bits in (8, 16, 32, 64)]
        prefix = "uint"
    else:
        choices = [(bits, -(1 << (bits - 1)), (1 << (bits - 1)) - 1) for bits in (8, 16, 32, 64)]
        prefix = "int"

    for index, (_, lower, upper) in enumerate(choices):
        if lower <= minimum and maximum <= upper:
            wider_bits = choices[min(index + 1, len(choices) - 1)][0]
            default = "uint64" if maximum > (1 << 63) - 1 else "int64"
            return ColumnSuggestion(f"{default}[pyarrow]", f"{prefix}{wider_bits}[pyarrow]")
    return ColumnSuggestion()


def suggest_csv_column_type(series):
    """Infer suggestions from a raw text sample without rewriting the sample."""
    candidates = _null_empty_strings(series)
    non_null = candidates.dropna().str.strip()
    if not non_null.empty:
        if non_null.str.lower().isin(["true", "false"]).all():
            return ColumnSuggestion("bool[pyarrow]")
        numbers = pd.to_numeric(non_null, errors="coerce", dtype_backend="pyarrow")
        if numbers.notna().all():
            return infer_column_type(numbers)
    return infer_column_type(candidates)


def _is_text_type(data_type):
    return pa.types.is_string(data_type) or pa.types.is_large_string(data_type)


def _null_empty_strings(series):
    """Treat exact empty strings as missing for a non-text conversion."""
    dtype = series.dtype
    if isinstance(dtype, pd.ArrowDtype):
        source = dtype.pyarrow_dtype
        value_type = source.value_type if pa.types.is_dictionary(source) else source
        if _is_text_type(value_type):
            values = series.array.__arrow_array__()
            if source != value_type:
                values = pc.cast(values, value_type)
            empty = pc.equal(values, "")
            if pc.any(empty).as_py():
                values = pc.if_else(empty, pa.scalar(None, type=value_type), values)
                return pd.Series(values, index=series.index, dtype=pd.ArrowDtype(value_type))
    elif pd.api.types.is_object_dtype(dtype) or isinstance(dtype, (pd.StringDtype, pd.CategoricalDtype)):
        empty = series.astype(object).map(lambda value: isinstance(value, str) and value == "")
        if empty.any():
            return series.mask(empty)
    return series


def build_converted_table(frame, conversions):
    arrays = []
    for name, series in frame.items():
        conversion = conversions.get(name)
        if conversion is None:
            array = pa.array(series, from_pandas=True)
            if pa.types.is_null(array.type):
                array = array.cast(pa.string())
        else:
            try:
                if not _is_text_type(conversion.arrow_type):
                    series = _null_empty_strings(series)
                array = _convert_column(series, conversion)
            except _CAST_ERRORS as exc:
                raise ValueError(f"Column '{name}' failed conversion to {conversion.arrow_type}: {exc}") from exc
        if array.null_count != int(series.isna().sum()):
            raise ValueError(f"Column '{name}' cannot be converted without changing its null values.")
        arrays.append(array)
    return pa.Table.from_arrays(arrays, names=list(frame.columns))


def _convert_column(series, conversion):
    target = conversion.arrow_type
    if pa.types.is_timestamp(target) or pa.types.is_date(target):
        temporal_source = series
        if _is_binary_series(series):
            text = _as_text(series)
            temporal_source = pd.Series(text, index=series.index, dtype=pd.ArrowDtype(pa.string()))
        result = cast_temporal(temporal_source, target, conversion.date_format)
        invalid_count = result.null_count - int(series.isna().sum())
        if invalid_count > 0:
            bad = series[series.notna() & result.is_null().to_numpy(zero_copy_only=False)].head(5).tolist()
            raise ValueError(f"Unrecognized or invalid date/time value(s): {bad}")
        return result

    if pa.types.is_boolean(target):
        values = _as_text(series)
        text = pd.Series(values, index=series.index, dtype=pd.ArrowDtype(pa.string()))
        text = text.str.strip().str.lower()
        mapped = text.map(_BOOL_VALUES)
        invalid = text.notna() & mapped.isna()
        if invalid.any():
            raise ValueError(f"Unrecognized boolean value(s): {series[invalid].head(5).tolist()}")
        return pa.array(mapped, type=target, from_pandas=True)

    if pa.types.is_dictionary(target):
        return pc.dictionary_encode(_as_text(series))
    if _is_text_type(target):
        return _as_text(series, target)

    try:
        values = pa.array(series, from_pandas=True)
    except _CAST_ERRORS:
        return _convert_mixed_values(series, target)
    return _checked_cast(values, target)


def _is_binary_series(series):
    dtype = series.dtype
    if not isinstance(dtype, pd.ArrowDtype):
        return False
    source = dtype.pyarrow_dtype
    if pa.types.is_dictionary(source):
        source = source.value_type
    return pa.types.is_binary(source) or pa.types.is_large_binary(source) or pa.types.is_fixed_size_binary(source)


def _as_text(series, target=pa.string()):
    if _is_binary_series(series):
        return _checked_cast(series.array.__arrow_array__(), target)
    return series.astype("string[pyarrow]").array.__arrow_array__().cast(target)


def _checked_cast(values, target):
    if pa.types.is_dictionary(values.type):
        values = pc.cast(values, values.type.value_type)
    if pa.types.is_null(values.type):
        return pa.nulls(len(values), type=target)

    if pa.types.is_decimal(target) and pa.types.is_floating(values.type):
        # Preserve the decimal text of a workbook float and reject digits lost at the requested scale.
        values = pc.cast(values, pa.string())
    if pa.types.is_binary(target) and not (
        pa.types.is_binary(values.type) or pa.types.is_large_binary(values.type) or pa.types.is_fixed_size_binary(values.type)
    ):
        values = pc.cast(values, pa.string())

    string_source = pa.types.is_string(values.type) or pa.types.is_large_string(values.type)
    if string_source and (pa.types.is_integer(target) or pa.types.is_floating(target) or pa.types.is_decimal(target)):
        values = pc.utf8_trim_whitespace(values)
        if pa.types.is_integer(target):
            values = pc.replace_substring_regex(values, pattern=r"^\+([0-9])", replacement=r"\1")

    result = pc.cast(values, target)
    if pa.types.is_floating(target) and pc.any(pc.is_inf(result)).as_py():
        if string_source:
            explicit_inf = pc.match_substring_regex(values, r"^[+-]?inf(?:inity)?$", ignore_case=True)
            overflow = pc.and_(pc.is_inf(result), pc.invert(explicit_inf))
        elif pa.types.is_floating(values.type):
            overflow = pc.and_(pc.is_inf(result), pc.is_finite(values))
        else:
            overflow = pc.is_inf(result)
        if pc.any(overflow).as_py():
            raise ValueError("Floating-point value is outside the selected type's range.")
    return result


def _convert_mixed_values(series, target):
    """Excel can mix native numbers, strings, and empty cells in the same column."""
    result = []
    for value, missing in zip(series, series.isna()):
        if missing:
            result.append(None)
        else:
            scalar = pa.array([value], from_pandas=False)
            result.append(_checked_cast(scalar, target)[0].as_py())
    return pa.array(result, type=target, from_pandas=False)


def count_format_changes(series, converted):
    """Count values that do not compare equal after round-tripping the selected type."""
    try:
        original = pa.array(series, from_pandas=True)
        if pa.types.is_dictionary(original.type):
            original = pc.cast(original, original.type.value_type)
        if pa.types.is_dictionary(converted.type):
            converted = pc.cast(converted, converted.type.value_type)
        if original.type == converted.type or converted.null_count == len(converted):
            return 0
        if _is_text_type(original.type) and _is_text_type(converted.type):
            return 0
        restored = pc.cast(converted, original.type)
        different = pc.not_equal(original, restored)
        if pa.types.is_floating(original.type):
            both_nan = pc.and_(pc.is_nan(original), pc.is_nan(restored))
            different = pc.and_(different, pc.invert(both_nan))
        return pc.sum(different).as_py() or 0
    except _CAST_ERRORS:
        # An unsupported round trip cannot establish that the cast is lossless.
        return len(converted) - converted.null_count
