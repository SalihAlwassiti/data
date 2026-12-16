from datetime import datetime
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from .analysis import Filter, Scope, distribution, open_source, preview
from .filter_order import parse_filter_order


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.con = duckdb.connect()
        self.addCleanup(self.con.close)

    def test_compressed_csv_inference_preserves_late_values(self):
        path = self.root / "data.csv.gz"
        with gzip.open(path, "wt", encoding="utf-8") as stream:
            stream.write("amount,code,stamp,flag\n")
            stream.write("12,1,2024-01-01,true\n" * 60_000)
            stream.write("12.5,001,2024-01-02 01:23:45,false\n")
        source = open_source(self.con, path)
        self.assertEqual(source.row_count, 60_001)
        count, table = preview(self.con, Scope(source, (Filter("flag", "Equals", "false"),)))
        self.assertEqual(count, 1)
        self.assertEqual(table.rows, ((12.5, "001", datetime(2024, 1, 2, 1, 23, 45), False),))

    def test_integer_filters_compare_fractional_bounds_without_rounding(self):
        path = self.root / "data.csv"
        path.write_text("value,label\n12,a\n13,b\n14,c\n,d\n", encoding="utf-8")
        source = open_source(self.con, path)
        expected = {
            "Equals": (), "Does not equal": (12, 13, 14), "Greater than": (13, 14),
            "At least": (13, 14), "Less than": (12,), "At most": (12,),
        }
        for operator, values in expected.items():
            with self.subTest(operator=operator):
                count, table = preview(self.con, Scope(source, (Filter("value", operator, "12.5"),)))
                self.assertEqual(count, len(values))
                self.assertEqual(tuple(value for value, _ in table.rows), values)

    def test_integer_filters_keep_high_precision_bounds(self):
        path = self.root / "data.csv"
        path.write_text("value\n9007199254740992\n9007199254740993\n9007199254740994\n", encoding="utf-8")
        source = open_source(self.con, path)
        for operator, bound, values in (
            ("Greater than", "9007199254740992.5", ((9007199254740993,), (9007199254740994,))),
            ("Equals", "9.007199254740993e15", ((9007199254740993,),)),
            ("At least", "1e50", ()),
        ):
            with self.subTest(operator=operator, bound=bound):
                _, table = preview(self.con, Scope(source, (Filter("value", operator, bound),)))
                self.assertEqual(table.rows, values)

    def test_histogram_counts_values_at_displayed_bin_boundaries(self):
        path = self.root / "data.csv"
        path.write_text("value\n" + "".join(f"{i}\n" for i in range(12)), encoding="utf-8")
        source = open_source(self.con, path)
        scope = Scope(source, (Filter("value", "At most", "10"),))
        result = distribution(self.con, scope, "value", bins=10)
        self.assertEqual(result.table.rows, tuple((i, i + 1, 1 if i < 9 else 2) for i in range(10)))
        self.assertEqual(result.chart.points, result.table.rows)

    def test_temporal_filters_compare_selected_parts_across_years(self):
        path = self.root / "dates.parquet"
        self.con.execute(
            """
            COPY (
                SELECT * FROM (VALUES
                    (1, DATE '2020-02-29', TIME '11:24:07.5', TIMESTAMP '2020-02-29 11:24:07.5'),
                    (2, DATE '2024-02-29', TIME '12:25:08', TIMESTAMP '2024-02-29 12:25:08'),
                    (3, DATE '2025-03-01', TIME '12:24:07', TIMESTAMP '2025-03-01 12:24:07'),
                    (4, DATE 'infinity', NULL, NULL),
                    (5, NULL, NULL, NULL)
                ) AS dates(id, birthday, clock, stamp)
            ) TO ? (FORMAT PARQUET)
            """,
            [str(path)],
        )
        source = open_source(self.con, path)
        cases = (
            (Filter("birthday", "Equals", "02-29", ("Day", "Month")), (1, 2)),
            (Filter("birthday", "Greater than", "02-29", ("Month", "Day")), (3,)),
            (Filter("clock", "Equals", "24:07", ("Minute", "Second")), (1, 3)),
            (Filter("stamp", "At least", "02-29 12", ("Month", "Day", "Hour")), (2, 3)),
            (Filter("birthday", "Equals", "2024-02-29"), (2,)),
        )
        for rule, expected in cases:
            with self.subTest(rule=rule):
                count, table = preview(self.con, Scope(source, (rule,)))
                self.assertEqual(count, len(expected))
                self.assertEqual(tuple(row[0] for row in table.rows), expected)
        with self.assertRaisesRegex(ValueError, "MM-DD"):
            preview(self.con, Scope(source, (Filter("birthday", "Equals", "02-30", ("Month", "Day")),)))
        with self.assertRaisesRegex(ValueError, "available date or time parts"):
            preview(self.con, Scope(source, (Filter("birthday", "Equals", "04", ("Hour",)),)))


    def test_flat_filters_require_all_active_rules(self):
        path = self.root / "groups.csv"
        path.write_text("score,label\n1,red\n2,blue\n3,red\n4,green\n", encoding="utf-8")
        source = open_source(self.con, path)
        red = Filter("label", "Equals", "red")
        low = Filter("score", "Less than", "3")
        inactive = Filter("score", "Is any of")
        scope = Scope(source, (red, inactive, low))
        count, table = preview(self.con, scope)
        self.assertEqual(count, 1)
        self.assertEqual(table.rows, ((1, "red"),))
        self.assertEqual(distribution(self.con, scope, "score", bins=5).row_count, 1)
        self.assertEqual(scope.filter_description(), "label equals 'red' and score less than '3'")

    def test_filter_order_uses_parentheses_and_sql_precedence(self):
        path = self.root / "filter_order.csv"
        path.write_text("value\n1\n2\n3\n4\n5\n6\n", encoding="utf-8")
        source = open_source(self.con, path)
        rules = (
            Filter("value", "At most", "3"),
            Filter("value", "Equals", "4"),
            Filter("value", "At least", "2"),
            Filter("value", "Equals", "5"),
            Filter("value", "At most", "5"),
            Filter("value", "Less than", "5"),
        )
        order = parse_filter_order("(1 AND 5 AND 3) or (2 OR 4) AND 6", range(1, 7))
        scope = Scope(source, rules, order)
        self.assertEqual(preview(self.con, scope)[1].rows, ((2,), (3,), (4,)))
        self.assertEqual(distribution(self.con, scope, "value", bins=5).row_count, 3)
        self.assertFalse(preview(self.con, Scope(source, rules))[1].rows)
        self.assertIn(" OR ", scope.filter_description())

    def test_filter_order_validates_and_skips_inactive_pills(self):
        path = self.root / "filter_order.csv"
        path.write_text("value\n1\n2\n3\n", encoding="utf-8")
        source = open_source(self.con, path)
        rules = (
            Filter("value", "Equals", "1"), Filter("value", "Is any of"), Filter("value", "Equals", "3"),
        )
        order = parse_filter_order("(1 OR 2) AND (1 OR 3)", (1, 2, 3))
        scope = Scope(source, rules, order)
        self.assertEqual(preview(self.con, scope)[1].rows, ((1,),))
        self.assertEqual(preview(self.con, Scope(source, rules, order=3))[1].rows, ((3,),))
        self.assertIsNone(parse_filter_order("   ", (1, 2, 3)))
        for expression in ("(1 OR 2", "1 AND", "1 2", "1 + 2", "1 OR 4", "()"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                parse_filter_order(expression, (1, 2, 3))

    def test_membership_preserves_text_and_exact_integer_values(self):
        path = self.root / "membership.csv"
        path.write_text("score,label\n1,O'Brien\n2,blue\n9007199254740993,\"\"\n,\n", encoding="utf-8")
        source = open_source(self.con, path)
        for rule, expected in (
            (Filter("label", "Is any of", values=("O'Brien", "")), (1, 9007199254740993)),
            (Filter("label", "Is none of", values=("blue",)), (1, 9007199254740993)),
            (Filter("score", "Is any of", values=("9007199254740993", "1.5", "1e100")), (9007199254740993,)),
            (Filter("score", "Is none of", values=("2", "1.5")), (1, 9007199254740993)),
            (Filter("score", "Is none of", values=("1e100",)), (1, 2, 9007199254740993)),
            (Filter("score", "Is any of"), (1, 2, 9007199254740993, None)),
        ):
            with self.subTest(rule=rule):
                count, table = preview(self.con, Scope(source, (rule,)))
                self.assertEqual(count, len(expected))
                self.assertEqual(tuple(row[0] for row in table.rows), expected)


if __name__ == "__main__":
    unittest.main()
