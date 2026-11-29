import pandas as pd
import pyarrow as pa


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
    "--- Floating Point ---",
    "float32[pyarrow]",
    "float64[pyarrow]",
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


def infer_optimal_pyarrow_type(series, allow_narrow=False):
    """Suggest a safe wide PyArrow dtype by default, or narrow widths when explicitly requested."""
    if series is None:
        return "string[pyarrow]"

    non_null = series.dropna()
    if non_null.empty:
        return "string[pyarrow]"

    dtype_str = str(series.dtype).lower()

    if "bool" in dtype_str:
        return "bool[pyarrow]"
    if "int" in dtype_str:
        if not allow_narrow:
            return "int64[pyarrow]"
        min_val, max_val = non_null.min(), non_null.max()
        if min_val >= 0:
            if max_val <= 255:
                return "uint8[pyarrow]"
            if max_val <= 65535:
                return "uint16[pyarrow]"
            if max_val <= 4294967295:
                return "uint32[pyarrow]"
            return "uint64[pyarrow]"
        if -128 <= min_val and max_val <= 127:
            return "int8[pyarrow]"
        if -32768 <= min_val and max_val <= 32767:
            return "int16[pyarrow]"
        if -2147483648 <= min_val and max_val <= 2147483647:
            return "int32[pyarrow]"
        return "int64[pyarrow]"
    if "float" in dtype_str or "double" in dtype_str:
        return "float64[pyarrow]"
    if "date32" in dtype_str:
        return "date32[pyarrow]"
    if "timestamp" in dtype_str or "datetime" in dtype_str:
        return "timestamp[us][pyarrow]"

    if allow_narrow and len(non_null) >= 20:
        unique_ratio = non_null.nunique() / len(non_null)
        if unique_ratio <= 0.15 and non_null.nunique() <= 50:
            return "category"

    return "string[pyarrow]"


def apply_conversions(df, conversions):
    """Apply user-specified conversions vectorized with per-column error context."""
    for col, raw_type in conversions.items():
        if col not in df.columns:
            continue

        lower_type = raw_type.lower()

        try:
            # 1. Category conversion
            if lower_type == "category":
                df[col] = df[col].astype("string[pyarrow]").astype("category")

            # 2. Date / Datetime parsing
            elif (
                lower_type.startswith(("date32", "timestamp[", "datetime64"))
                or lower_type in ("date", "datetime", "timestamp")
            ):
                parsed = pd.to_datetime(df[col], format="mixed")
                if getattr(parsed.dt, "tz", None) is not None:
                    parsed = parsed.dt.tz_convert("UTC").dt.tz_localize(None)

                if lower_type.startswith("date32") or lower_type == "date":
                    df[col] = parsed.dt.floor("D").astype("date32[pyarrow]")
                elif lower_type.startswith("timestamp[s"):
                    df[col] = parsed.dt.floor("s").astype(raw_type)
                elif lower_type.startswith("timestamp[ms"):
                    df[col] = parsed.dt.floor("ms").astype(raw_type)
                elif lower_type.startswith(("timestamp[", "datetime64")):
                    df[col] = parsed.astype(raw_type)
                else:
                    df[col] = parsed.astype("timestamp[us][pyarrow]")

            # 3. Boolean conversion
            elif lower_type in ("bool", "boolean", "bool[pyarrow]"):
                s = df[col].astype("string[pyarrow]").str.strip().replace("", pd.NA).str.lower()
                mapped = s.map(
                    {
                        "true": True,
                        "false": False,
                        "1": True,
                        "0": False,
                        "1.0": True,
                        "0.0": False,
                        "yes": True,
                        "no": False,
                        "t": True,
                        "f": False,
                        "y": True,
                        "n": False,
                    }
                )
                invalid_mask = s.notna() & mapped.isna()
                if invalid_mask.any():
                    bad_samples = df.loc[invalid_mask, col].dropna().astype(str).unique()[:5].tolist()
                    raise ValueError(f"Unrecognized boolean value(s): {bad_samples}")

                target_bool = "bool[pyarrow]" if lower_type == "bool" and mapped.isna().any() else raw_type
                df[col] = mapped.astype(target_bool)

            # 4. Binary conversion
            elif lower_type in ("binary", "binary[pyarrow]"):
                df[col] = df[col].astype("string[pyarrow]").astype("binary[pyarrow]")

            # 5. All other specified dtypes
            else:
                df[col] = df[col].astype(raw_type)

        except Exception as col_err:
            raise ValueError(f"Column '{col}' failed conversion to '{raw_type}': {col_err}") from col_err


def normalize_arrow_table(table, conversions):
    """Ensure uniform Arrow column types across row groups."""
    fields = []
    columns = []
    for i, field in enumerate(table.schema):
        col_data = table.column(i)
        col_name = field.name
        user_type = conversions.get(col_name, "").lower()

        if pa.types.is_null(field.type) and not user_type:
            new_type = pa.string()
            col_data = col_data.cast(new_type)
            field = pa.field(col_name, new_type)

        elif pa.types.is_dictionary(field.type):
            unified_dict = pa.dictionary(pa.int32(), pa.string())
            if not pa.types.is_string(field.type.value_type):
                col_data = col_data.cast(pa.string()).dictionary_encode()
            col_data = col_data.cast(unified_dict)
            field = pa.field(col_name, unified_dict)

        fields.append(field)
        columns.append(col_data)

    return pa.Table.from_arrays(columns, schema=pa.schema(fields))
