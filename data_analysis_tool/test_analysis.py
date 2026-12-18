from datetime import date, datetime
from decimal import Decimal
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from .analysis import (
    PROFILE_FIELDS, Aggregation, Filter, Scope, distribution, group_limit, group_summary, open_source, preview, profile,
    quick_filters,
)
from .filter_order import parse_filter_order
from .reporting import make_section, write_report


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

    def test_profile_displays_four_decimal_places_and_inapplicable_statistics(self):
        path = self.root / "profile.parquet"
        self.con.execute(
            """
            COPY (SELECT 42 AS quantity, 1.234567::DOUBLE AS rate,
                         123.456789::DECIMAL(12, 6) AS amount, '' AS label,
                         DATE '2024-01-01' AS day, NULL::DOUBLE AS missing)
            TO ? (FORMAT PARQUET)
            """,
            [str(path)],
        )
        source = open_source(self.con, path)
        scope = Scope(source)
        fields = ("Column", "Type", "NULLs", "Blanks", "Unique (Approx.)", "Zero count", "Min", "Max", "Mean", "Median (Approx.)")
        result = profile(self.con, scope, fields=fields)
        rows = {row[0]: row[2:] for row in result.table.display_rows}
        self.assertEqual(rows["quantity"], (0, "-", 1, 0, 42, 42, "42.0000", "42.0000"))
        self.assertEqual(rows["rate"], (0, "-", 1, 0, "1.2346", "1.2346", "1.2346", "1.2346"))
        self.assertEqual(rows["amount"], (0, "-", 1, 0, "123.4568", "123.4568", "123.4568", "123.4568"))
        self.assertEqual(rows["label"], (0, 1, 1, "-", "-", "-", "-", "-"))
        self.assertEqual(rows["day"], (0, "-", 1, "-", date(2024, 1, 1), date(2024, 1, 1), "-", "-"))
        self.assertEqual(rows["missing"], (1, "-", 0, 0, None, None, None, None))
        self.assertEqual(result.table.rows[2][6], Decimal("123.456789"))

        _, data = preview(self.con, scope)
        self.assertEqual(data.display_rows, data.rows)
        self.assertEqual(data.display_rows[0][1:3], (1.234567, Decimal("123.456789")))

        destination = self.root / "report.html"
        write_report(destination, source, "Profile", "", (make_section(result),))
        html = destination.read_text(encoding="utf-8")
        self.assertIn("<td>1.2346</td>", html)
        self.assertIn("<td>-</td>", html)
        self.assertIn("<td>(NULL)</td>", html)

    def test_profile_selection_percentages_string_lengths_mode_and_samples(self):
        path = self.root / "profile_selection.parquet"
        self.con.execute(
            """
            COPY (SELECT * FROM (VALUES
                (1, 0, 'Unknown'), (1, 1, 'Unknown'), (1, 0, '  '), (1, NULL, NULL),
                (2, 999, 'excluded')
            ) AS data(group_id, amount, label)) TO ? (FORMAT PARQUET)
            """,
            [str(path)],
        )
        source = open_source(self.con, path)
        scope = Scope(source, (Filter("group_id", "Equals", "1"),))
        fields = (
            "Column", "Mode & Mode %", "NULL %", "Blank %", "Zero %", "Unique % (Approx.)",
            "Min", "Max", "Mean", "Median (Approx.)", "Sample values",
        )
        result = profile(self.con, scope, ("label", "amount"), fields, True)
        self.assertEqual(result.row_count, 4)
        self.assertEqual(result.table.headers, fields)
        label, amount = result.table.display_rows
        self.assertEqual(label[:-1], ("label", '50% "Unknown"', "25%", "25%", "-", "50%", 2, 7, "5.3333", "7.0000"))
        self.assertEqual(amount[:-1], ("amount", "50% 0", "25%", "-", "50%", "50%", 0, 1, "0.3333", "0.0000"))
        self.assertCountEqual(label[-1].split(", "), ['"Unknown"', '"Unknown"', '"  "'])
        self.assertCountEqual(amount[-1].split(", "), ["0", "0", "1"])
        self.assertEqual(profile(self.con, scope).table.headers, PROFILE_FIELDS)

        destination = self.root / "selected.html"
        write_report(destination, source, "Profile", "", (make_section(result),))
        html = destination.read_text(encoding="utf-8")
        self.assertIn("<th scope='col'>Mode &amp; Mode %</th>", html)
        self.assertNotIn("<th scope='col'>Type</th>", html)
        self.assertNotIn("<td>group_id</td>", html)
        self.assertNotIn("<td>excluded</td>", html)
        self.assertLess(html.index("<td>label</td>"), html.index("<td>amount</td>"))

    def test_profile_only_queries_selected_statistics(self):
        path = self.root / "selected.csv"
        path.write_text("one,two\n1,0\n2,2\n", encoding="utf-8")
        source = open_source(self.con, path)
        queries = []

        class RecordingConnection:
            def execute(inner_self, sql, params):
                queries.append(sql)
                return self.con.execute(sql, params)

        result = profile(RecordingConnection(), Scope(source), ("two",), ("Zero %", "Column", "Zero count"))
        self.assertEqual(result.table.rows, (("50%", "two", 1),))
        self.assertEqual(len(queries), 1)
        self.assertEqual(queries[0].count("COUNT_IF"), 1)
        projection = queries[0].split(" FROM ", 1)[0]
        for omitted in ('"one"', "histogram(", "random()", "approx_quantile(", "approx_count_distinct("):
            self.assertNotIn(omitted, projection)

    def test_preview_sorts_all_matching_rows_in_selected_column_order(self):
        path = self.root / "sorting.parquet"
        self.con.execute(
            """
            COPY (SELECT i AS id, CASE WHEN i = 0 THEN NULL ELSE i % 3 END AS bucket,
                         i % 2 AS keep FROM range(500) AS data(i)) TO ? (FORMAT PARQUET)
            """, [str(path)],
        )
        source = open_source(self.con, path)
        scope = Scope(source, (Filter("keep", "Equals", "0"),))
        count, table = preview(self.con, scope, (("bucket", "ASC"), ("id", "DESC")))
        self.assertEqual(count, 250)
        expected = sorted(
            [(i, i % 3 if i else None, 0) for i in range(0, 500, 2)],
            key=lambda row: (row[1] is None, row[1], -row[0]),
        )
        self.assertEqual(table.rows, tuple(expected[:200]))
        _, table = preview(self.con, scope, (("id", "DESC"), ("bucket", "ASC")))
        self.assertEqual(table.rows[0], (498, 0, 0))
        self.assertEqual(table.rows[-1][0], 100)
        _, table = preview(self.con, Scope(source, (Filter("id", "At most", "6"),)), (("bucket", "DESC"), ("id", "ASC")))
        self.assertEqual(tuple(row[0] for row in table.rows), (2, 5, 1, 4, 3, 6, 0))
        for invalid in ((("id", "ASC"), ("id", "DESC")), (("id", "invalid"),), (("missing", "ASC"),)):
            with self.subTest(order=invalid), self.assertRaises(ValueError):
                preview(self.con, scope, invalid)

    def test_quick_filters_use_cell_values_including_exact_temporal_values(self):
        path = self.root / "quick_filters.parquet"
        self.con.execute(
            """
            COPY (SELECT * FROM (VALUES
                (1, 'O''Brien', 9007199254740993::BIGINT, TIMESTAMP_NS '2024-01-01 00:00:00.123456789', DATE 'infinity'),
                (2, '', 9007199254740994, TIMESTAMP_NS '2024-01-01 00:00:00.123456788', DATE '9999-12-31'),
                (3, NULL, NULL, NULL, NULL),
                (4, ' ', 0, TIMESTAMP_NS '2024-01-01 00:00:00', DATE '2024-01-01')
            ) AS data(id, label, number, stamp, day)) TO ? (FORMAT PARQUET)
            """, [str(path)],
        )
        source = open_source(self.con, path)
        _, table = preview(self.con, Scope(source), (("id", "ASC"),))
        for row_index, column_index, expected_equal, expected_other in (
            (0, 1, (1,), (2, 4)),
            (1, 1, (2,), (1, 4)),
            (2, 1, (3,), (1, 2, 4)),
            (3, 1, (4,), (1, 2)),
            (0, 2, (1,), (2, 4)),
            (0, 3, (1,), (2, 4)),
            (0, 4, (1,), (2, 4)),
        ):
            column = source.columns[column_index]
            rules = quick_filters(column, table.filter_value(row_index, column_index))
            for rule, expected in zip(rules, (expected_equal, expected_other)):
                with self.subTest(rule=rule):
                    filtered = preview(self.con, Scope(source, (rule,)), (("id", "ASC"),))[1]
                    self.assertEqual(tuple(row[0] for row in filtered.rows), expected)

    def test_multiple_group_columns_and_aggregation_pills_use_the_filtered_scope(self):
        path = self.root / "aggregation.parquet"
        self.con.execute(
            """
            COPY (SELECT * FROM (VALUES
                ('East', 'A', 2.0::DOUBLE, 'x', DATE '2024-01-01', 1),
                ('East', 'A', 4.0, NULL, DATE '2024-01-02', 1),
                ('East', 'B', 8.0, 'label', DATE '2024-01-03', 1),
                ('West', 'A', 5.0, 'x', DATE '2024-01-04', 1),
                ('West', 'A', 'NaN'::DOUBLE, NULL, NULL, 1),
                (NULL, 'B', NULL, NULL, NULL, 1),
                ('East', 'A', 100.0, 'excluded', DATE '2024-01-05', 0)
            ) AS data(region, category, amount, label, day, keep)) TO ? (FORMAT PARQUET)
            """, [str(path)],
        )
        source = open_source(self.con, path)
        scope = Scope(source, (Filter("keep", "Equals", "1"),))
        rules = (
            Aggregation(None, "Count rows"), Aggregation("amount", "Sum"), Aggregation("amount", "Average"),
            Aggregation("label", "Count values"), Aggregation("day", "Minimum"),
        )
        result = group_summary(self.con, scope, ("region", "category"), rules)
        self.assertEqual(result.row_count, 6)
        self.assertEqual(result.table.headers, (
            "region", "category", "Count rows", "Sum of amount", "Average of amount", "Count values of label", "Minimum of day",
        ))
        self.assertEqual(result.table.rows, (
            ("East", "A", 2, 6.0, 3.0, 1, date(2024, 1, 1)),
            ("East", "B", 1, 8.0, 8.0, 1, date(2024, 1, 3)),
            ("West", "A", 2, 5.0, 5.0, 1, date(2024, 1, 4)),
            (None, "B", 1, None, None, 0, None),
        ))
        sorted_result = group_summary(
            self.con, scope, ("region", "category"), rules, 2, (("Count rows", "DESC"), ("Sum of amount", "ASC")),
        )
        self.assertEqual(sorted_result.table.rows, (result.table.rows[2], result.table.rows[0]))
        self.assertEqual(sorted_result.row_count, 6)
        self.assertIn("Showing 2 of 4 groups.", sorted_result.notes)
        self.assertIsNone(sorted_result.chart)
        destination = self.root / "aggregation.html"
        write_report(destination, source, "Aggregations", "", (make_section(sorted_result),))
        html = destination.read_text(encoding="utf-8")
        self.assertIn("<th scope='col'>Sum of amount</th>", html)
        self.assertNotIn("<img", html)
        self.assertLess(html.index("<td>West</td>"), html.index("<td>East</td>"))

    def test_aggregation_show_and_sort_before_limit(self):
        path = self.root / "many_groups.parquet"
        self.con.execute("COPY (SELECT i AS id, i AS amount FROM range(300) AS data(i)) TO ? (FORMAT PARQUET)", [str(path)])
        scope = Scope(open_source(self.con, path))
        rules = (Aggregation("amount", "Sum"),)
        self.assertEqual(group_limit(""), 10)
        self.assertEqual(group_limit(" 150 "), 150)
        for invalid in ("0", "-1", "1.5", "abc", str(2**63)):
            with self.assertRaises(ValueError):
                group_limit(invalid)
        default = group_summary(self.con, scope, ("id",), rules)
        self.assertEqual(len(default.table.rows), 10)
        top = group_summary(self.con, scope, ("id",), rules, 150, (("Sum of amount", "DESC"),))
        self.assertEqual(len(top.table.rows), 150)
        self.assertEqual(top.table.rows[0], (299, 299))
        self.assertEqual(top.table.rows[-1], (150, 150))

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
