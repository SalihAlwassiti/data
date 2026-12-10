import gzip
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import duckdb

from . import cleaning_rules as rules
from . import cleaning_workers as workers
from .duckdb_queries import build_source_relation_sql, classify_data_type, quote_literal


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


def column(name, duck_type, **settings):
    return {
        "col": name, "duck_type": duck_type, "category": classify_data_type(duck_type),
        "keep_var": Value(True), **{f"{key}_var": Value(value) for key, value in settings.items()},
    }


def plan(source, columns, **overrides):
    settings = {
        "dedup_whole_rows": False, "first_by": rules.FIRST_OCCURRENCE, "dedup_mode": "Composite Key",
        "null_values": "'Null', 'NaN', 'None', 'N/A'", "case_insensitive": False,
        **overrides,
    }
    return rules.build_cleaning_plan(source, columns, **settings)


def worker_result(worker, *args):
    result = []
    errors = []
    worker(*args, lambda *values: result.extend(values), errors.append)
    if errors:
        raise RuntimeError(errors[0])
    return result


class CleaningPipelineTest(unittest.TestCase):
    def setUp(self):
        workers.begin_operation()

    def test_quoted_values_keep_literal_spaces_and_commas(self):
        self.assertEqual(
            rules.parse_null_tokens(r"' apple, pear ', 'it''s', 'it\'s', ''"),
            [" apple, pear ", "it's", ""],
        )
        self.assertEqual(rules.parse_find_replace_pairs("text", "'','b'", "' blank ','a,b'"), [("", " blank "), ("b", "a,b")])
        with self.assertRaisesRegex(ValueError, "use single quotes"):
            rules.parse_find_replace_pairs("text", "apple, pear", "")
        with self.assertRaisesRegex(ValueError, "use single quotes"):
            rules.parse_null_tokens("'Null',")

    def test_csv_typed_blanks_load_as_null_and_text_blanks_stay_empty(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d, "source.csv")
            source.write_text(
                'num,flag,day,note\n1,true,31/12/2022,foo\n"",,,""\n3,false,02/01/2023,\n',
                encoding="utf-8",
            )
            _, _, specs, count, nulls, numeric, stats, sample, _ = worker_result(
                workers.load_source_worker, str(source), build_source_relation_sql(str(source)),
            )
        self.assertEqual([spec["duck_type"] for spec in specs], ["BIGINT", "BOOLEAN", "DATE", "VARCHAR"])
        self.assertEqual((count, nulls), (3, 3))
        self.assertIn("Med: 2", numeric["num"][0])
        self.assertEqual(sample["note"].to_pylist(), ["foo", "", ""])
        self.assertEqual(sample["num"].to_pylist(), [1, None, 3])
        self.assertEqual(stats["note"]["null_pct"], "0%")

    def test_csv_text_fallback_preserves_late_values_and_unaffected_types(self):
        with tempfile.TemporaryDirectory() as d, duckdb.connect() as con:
            source = Path(d, "source.csv.gz")
            with gzip.open(source, "wt", encoding="utf-8") as stream:
                stream.write('numMinutes,"odd""name",points,flag\n,3,4,true\n')
                stream.write("12.5,3,4,true\n" * 30_000)
                stream.write("12:26,unknown,5,false\n")

            _, relation, specs, count, _, numeric, _, sample, _ = worker_result(
                workers.load_source_worker, str(source), build_source_relation_sql(str(source)),
            )
            self.assertEqual(count, 30_002)
            self.assertEqual([spec["duck_type"] for spec in specs], ["VARCHAR", "VARCHAR", "BIGINT", "BOOLEAN"])
            self.assertEqual([spec.get("csv_inferred_type") for spec in specs], ["DOUBLE", "BIGINT", None, None])
            self.assertEqual(sample["numMinutes"].to_pylist()[:2], ["", "12.5"])
            self.assertEqual(set(numeric), {"points"})

            kept = [spec["col"] for spec in specs]
            cleaned = plan(relation, [column(spec["col"], spec["duck_type"]) for spec in specs])
            _, _, preview_count, _, _ = worker_result(workers.preview_worker, cleaned, False)
            self.assertEqual(preview_count, count)
            destination = Path(d, "cleaned.parquet")
            _, written_count, _, _ = worker_result(
                workers.export_worker, cleaned, kept, str(destination), True, "all", None,
            )
            self.assertEqual(written_count, count)
            rows = con.execute("SELECT * FROM read_parquet(?) WHERE NOT flag", [str(destination)]).fetchall()
            self.assertEqual(rows, [("12:26", "unknown", 5, False)])

    def test_csv_inference_preserves_late_fractions_identifiers_and_timestamps(self):
        with tempfile.TemporaryDirectory() as d, duckdb.connect() as con:
            source = Path(d, "source.csv.gz")
            with gzip.open(source, "wt", encoding="utf-8") as stream:
                stream.write("amount,code,stamp,flag,wide\n")
                stream.write("12,1,2024-01-01,true,9007199254740993\n" * 60_000)
                stream.write("12.5,001,2024-01-01 08:07:06,false,12.5\n")
            _, relation, specs, count, _, _, _, sample, _ = worker_result(
                workers.load_source_worker, str(source), build_source_relation_sql(str(source)),
            )
            self.assertEqual(count, 60_001)
            self.assertEqual([spec["duck_type"] for spec in specs], ["DOUBLE", "VARCHAR", "TIMESTAMP", "BOOLEAN", "VARCHAR"])
            self.assertEqual(sample["wide"][0].as_py(), "9007199254740993")
            self.assertEqual(
                con.execute(f"SELECT * FROM {relation} WHERE NOT flag").fetchall(),
                [(12.5, "001", datetime(2024, 1, 1, 8, 7, 6), False, "12.5")],
            )

    def test_cast_filter_fill_and_dedup_execute_in_order(self):
        source = """(VALUES
            (1, '31/12/2022', '$10', 'Null', true),
            (1, '01/01/2023', '$30', 'HELLO', true),
            (NULL, '31/12/2022', 'N/A', '', true),
            (NULL, '', 'bad', '', true),
            (2, '02/02/2024', '$1000', 'later', true),
            (3, '01/01/2025', '$50', 'filtered out by flag', false)
        ) AS src(key, stamp, amount, label, flag)"""
        columns = [
            column("key", "INTEGER", dedup=True),
            column("stamp", "VARCHAR", cast="Date", date_format="%d/%m/%Y"),
            column("amount", "VARCHAR", find="'$'", cast="Integer", filter="< 100 OR IS NULL", fill="Average"),
            column("label", "VARCHAR", null=True, lower=True, find="''", replace="'blank'"),
            column("flag", "BOOLEAN", filter="= TRUE"),
        ]
        cleaned = plan(source, columns, first_by="stamp (last)")
        sample, stats, count, nulls, _ = worker_result(workers.preview_worker, cleaned, True)
        self.assertEqual((count, nulls), (3, 3))
        self.assertEqual(sample["amount"].to_pylist(), [30.0, 20.0, 20.0])
        self.assertEqual(sample["label"].to_pylist(), ["hello", "blank", "blank"])
        self.assertEqual(stats["amount"]["unique_count"], 2)
        early = plan(source, columns, first_by="stamp (first)")
        first, _, _, _, _ = worker_result(workers.preview_worker, early, False)
        self.assertEqual(first["label"].to_pylist(), [None, "blank", "blank"])

    def test_fills_use_source_order_and_keep_original_cast_is_safe(self):
        source = "(VALUES (1, NULL, NULL), (2, 25, 9), (3, NULL, NULL), (4, 50, NULL)) AS src(_row_id, a, b)"
        columns = [
            column("_row_id", "INTEGER"),
            column("a", "INTEGER", fill="Forward", find="'50'", replace="'invalid'"),
            column("b", "INTEGER", fill="Backward"),
        ]
        sample, _, _, _, _ = worker_result(workers.preview_worker, plan(source, columns), False)
        self.assertEqual(sample.column_names, ["_row_id", "a", "b"])
        self.assertEqual(sample["a"].to_pylist(), [None, 25, 25, 25])
        self.assertEqual(sample["b"].to_pylist(), [9, 9, None, None])

    def test_average_and_median_fill_use_numeric_values_in_text_columns(self):
        source = """(VALUES (1, '1', '1'), (2, '2', '2'), (3, '9', '9'),
                     (4, 'bad', 'NaN'), (5, NULL, ''), (6, NULL, NULL)) AS src(id, a, b)"""
        columns = [
            column("id", "INTEGER"),
            column("a", "VARCHAR", fill="Average"),
            column("b", "VARCHAR", fill="Median", empty=True),
        ]
        sample, _, _, _, _ = worker_result(workers.preview_worker, plan(source, columns), False)
        self.assertEqual(sample["a"].to_pylist(), ["1", "2", "9", "bad", "4.0", "4.0"])
        self.assertEqual(sample["b"].to_pylist(), ["1", "2", "9", "NaN", "2.0", "2.0"])

    def test_average_fill_preserves_large_integers_in_preview_and_export(self):
        source = "(VALUES (9007199254740993::BIGINT), (9007199254740994), (NULL)) AS src(amount)"
        cleaned = plan(source, [column("amount", "BIGINT", fill="Average")])
        expected = [Decimal("9007199254740993"), Decimal("9007199254740994"), Decimal("9007199254740993.5")]
        sample, _, _, _, _ = worker_result(workers.preview_worker, cleaned, False)
        self.assertEqual(sample["amount"].to_pylist(), expected)
        with tempfile.TemporaryDirectory() as d, duckdb.connect() as con:
            destination = Path(d, "filled.parquet")
            worker_result(workers.export_worker, cleaned, ["amount"], str(destination), True, "all", None)
            rows = con.execute("SELECT amount FROM read_parquet(?)", [str(destination)]).fetchall()
            self.assertEqual(rows, [(value,) for value in expected])

    def test_dedup_preserves_null_keys_and_whole_rows_use_all_columns(self):
        source = """(VALUES
            (1, DATE '2024-03-03'), (1, DATE '2024-02-02'),
            (NULL, DATE '2024-02-02'), (NULL, DATE '2024-02-02')
        ) AS src(key, stamp)"""
        columns = [column("key", "INTEGER", dedup=True), column("stamp", "DATE")]
        cleaned = plan(source, columns, dedup_mode="Per Column (Sequential)")
        sample, _, count, _, _ = worker_result(workers.preview_worker, cleaned, False)
        self.assertEqual(count, 3)
        self.assertEqual(sample["key"].to_pylist(), [1, None, None])
        self.assertEqual(sample["stamp"].to_pylist()[0].month, 3)
        columns[0]["dedup_var"] = Value(False)
        cleaned = plan(source, columns, dedup_whole_rows=True, first_by="stamp (last)")
        sample, _, count, _, _ = worker_result(workers.preview_worker, cleaned, False)
        self.assertEqual(count, 3)
        self.assertEqual(sample["key"].to_pylist(), [1, 1, None])

    def test_invalid_filters_report_the_column(self):
        source = "(VALUES (1)) AS src(amount)"
        with self.assertRaisesRegex(ValueError, "Column 'amount', Filtering"):
            plan(source, [column("amount", "INTEGER", filter="BETWEEN 1 AND")])
        with self.assertRaisesRegex(ValueError, "Column 'amount', Filtering"):
            plan(source, [column("amount", "INTEGER", filter="IN (1); SELECT 2")])
        for text in ("= 'bad integer'", "LIKE 'bad type'"):
            cleaned = plan(source, [column("amount", "INTEGER", filter=text)])
            with self.assertRaisesRegex(RuntimeError, "Column 'amount', Filtering"):
                worker_result(workers.preview_worker, cleaned, False)

    def test_export_counts_the_written_sample_and_commits_atomically(self):
        source = """(SELECT i, CASE i % 3 WHEN 0 THEN NULL WHEN 1 THEN '' ELSE 'a,b' END AS note
                     FROM range(1000) t(i)) AS src"""
        cleaned = plan(source, [column("i", "BIGINT"), column("note", "VARCHAR")])
        with tempfile.TemporaryDirectory() as d, duckdb.connect() as con:
            for fmt in ("csv", "parquet"):
                destination = Path(d, f"cleaned.{fmt}")
                path = quote_literal(destination.as_posix())
                is_parquet = fmt == "parquet"
                relation = (
                    f"read_parquet({path})" if is_parquet else f"read_csv_auto({path}, allow_quoted_nulls=false)"
                )
                for mode, limit in (("first_x", 20), ("random_pct", 50)):
                    _, count, nulls, _ = worker_result(
                        workers.export_worker, cleaned, ["i", "note"], str(destination), is_parquet, mode, limit,
                    )
                    data = con.execute(f"SELECT * FROM {relation}").fetchall()
                    self.assertEqual((count, nulls), (len(data), sum(note is None for _, note in data)))
                    ids = [i for i, _ in data]
                    self.assertEqual(ids, list(range(20)) if mode == "first_x" else sorted(set(ids)))

                previous = destination.read_bytes()
                with self.assertRaises(RuntimeError):
                    worker_result(
                        workers.export_worker, "SELECT no_such_column", ["i"], str(destination),
                        is_parquet, "all", None,
                    )
                self.assertEqual(destination.read_bytes(), previous)
                self.assertFalse(list(Path(d).glob(".tmp_duckclean_*")))

    def test_cancellation_before_commit_leaves_existing_export_in_place(self):
        def cancel_after_copy(*args, **kwargs):
            workers.interrupt_active_operation()
            return 1, 0

        with tempfile.TemporaryDirectory() as d:
            destination = Path(d, "cleaned.csv")
            destination.write_text("existing export", encoding="utf-8")
            with patch.object(workers, "export_counts", side_effect=cancel_after_copy):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    worker_result(
                        workers.export_worker, "SELECT 1 AS i", ["i"], str(destination), False, "all", None,
                    )
            self.assertEqual(destination.read_text(encoding="utf-8"), "existing export")
            self.assertFalse(list(Path(d).glob(".tmp_duckclean_*")))


if __name__ == "__main__":
    unittest.main()
