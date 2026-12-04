from datetime import date
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from . import analysis
from .reporting import make_section, write_report


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.operation = analysis.Operation()
        connection = self.operation.connect()
        self.con = connection.__enter__()
        self.addCleanup(connection.__exit__, None, None, None)

    def open_fixture(self):
        path = self.folder / "sample[1].csv"
        path.write_bytes(
            b'region,score,cost,day\nEast,2,4,31/12/2024\nWest,4,8,20/02/2025\n'
            b'"",6,12,01/01/2025\n,8,16,\n'
        )
        return analysis.open_source(self.con, path)

    def test_preview_preserves_text_blanks_and_filters_are_typed(self):
        source = self.open_fixture()
        count, table = analysis.preview(self.con, analysis.Scope(source))
        self.assertEqual(count, 4)
        self.assertEqual(table.rows[0][-1], date(2024, 12, 31))
        self.assertEqual([row[0] for row in table.rows], ["East", "West", "", None])

        scope = analysis.Scope(source, (
            analysis.Filter("region", "Is empty"), analysis.Filter("score", "At least", "5"),
        ))
        self.assertEqual(analysis.preview(self.con, scope)[1].rows, (("", 6, 12, date(2025, 1, 1)),))
        with self.assertRaisesRegex(ValueError, "is not valid for score"):
            analysis.preview(self.con, analysis.Scope(source, (analysis.Filter("score", "Equals", "hello"),)))
        literal = analysis.Scope(source, (analysis.Filter("region", "Equals", "a' OR true --"),))
        self.assertEqual(analysis.preview(self.con, literal)[0], 0)

    def test_csv_retains_late_type_mismatches_as_text(self):
        path = self.folder / "mixed.csv.gz"
        with gzip.open(path, "wt", encoding="utf8") as output:
            output.write("score,id\n")
            output.write("12.5,001\n" * 30_000)
            output.write("12:26,002\n")
        source = analysis.open_source(self.con, path)
        self.assertEqual(source.row_count, 30_001)
        self.assertEqual(source.fallback_columns, ("score",))
        scope = analysis.Scope(source, (analysis.Filter("score", "Equals", "12:26"),))
        self.assertEqual(analysis.preview(self.con, scope)[1].rows, (("12:26", "002"),))

    def test_ragged_input_fails_and_no_header_retains_the_first_record(self):
        bad = self.folder / "bad.csv"
        bad.write_bytes(b"name,x\nA,2\nB,3,4\n")
        with self.assertRaises(duckdb.Error):
            analysis.open_source(self.con, bad)
        headerless = self.folder / "values.tsv"
        headerless.write_bytes(b"1\t2\n3\t4\n")
        source = analysis.open_source(self.con, headerless, header_choice="No header")
        self.assertEqual(analysis.preview(self.con, analysis.Scope(source))[1].rows, ((1, 2), (3, 4)))

    def test_profile_groups_histogram_and_correlation_share_applied_scope(self):
        source = self.open_fixture()
        scope = analysis.Scope(source, (analysis.Filter("score", "At least", "4"),))
        profile = analysis.profile(self.con, scope)
        self.assertEqual(profile.row_count, 3)
        self.assertEqual(profile.table.rows[0][2:4], (1, 1))
        self.assertEqual(profile.table.rows[1][5:10], (4, 8, 6.0, 6.0, 2.0))

        groups = analysis.group_summary(self.con, scope, "region", "Average", "score", limit=2)
        self.assertEqual(groups.row_count, 3)
        self.assertEqual(groups.table.rows, ((None, 1, 8.0), ("", 1, 6.0)))
        trend = analysis.group_summary(
            self.con, scope, "day", "Count rows", period="Month", order="Group ascending",
        )
        self.assertEqual(trend.chart.kind, "line")
        self.assertEqual([row[1] for row in trend.table.rows], [1, 1, 1])

        histogram = analysis.distribution(self.con, scope, "score", 3)
        self.assertEqual([row[2] for row in histogram.table.rows], [1, 1, 1])
        correlation = analysis.correlation(self.con, scope, "score", "cost")
        self.assertEqual(correlation.table.rows, (("score", "cost", 3, 1.0),))

    def test_parquet_profiles_keep_nan_infinity_and_null_separate(self):
        path = self.folder / "input.parquet"
        self.con.execute(
            f"COPY (SELECT * FROM (VALUES (1.0::DOUBLE, ''), ('NaN'::DOUBLE, NULL), "
            f"('Infinity'::DOUBLE, 'NULL'), (NULL, 'a')) AS t(value, note)) TO {analysis.quote_literal(path.as_posix())}",
        ).fetchall()
        source = analysis.open_source(self.con, path)
        result = analysis.profile(self.con, analysis.Scope(source))
        self.assertEqual(result.row_count, 4)
        self.assertEqual(result.table.rows[0][2], 1)
        self.assertEqual(result.table.rows[0][5:11], (1.0, 1.0, 1.0, 1.0, None, 2))
        self.assertEqual(result.table.rows[1][2:4], (1, 1))

    def test_report_is_self_contained_and_refuses_to_overwrite_source(self):
        scope = analysis.Scope(self.open_fixture())
        section = make_section(analysis.group_summary(self.con, scope, "region", "Count rows"))
        output = self.folder / "report.html"
        write_report(output, scope.source, "<Summary>", "Keep A & B", [section])
        report = output.read_text(encoding="utf-8")
        self.assertIn("&lt;Summary&gt;", report)
        self.assertIn("Keep A &amp; B", report)
        self.assertIn("data:image/png;base64,", report)
        self.assertIn("4 rows analyzed", report)
        with self.assertRaisesRegex(ValueError, "different from the input file"):
            write_report(scope.source.path, scope.source, "Report", "", [section])
        self.assertFalse(list(self.folder.glob(".analysis-report-*.tmp")))

    def test_source_changes_invalidate_the_scope(self):
        source = self.open_fixture()
        source.path.write_bytes(b"replaced\n")
        with self.assertRaisesRegex(ValueError, "input file changed"):
            analysis.profile(self.con, analysis.Scope(source))


if __name__ == "__main__":
    unittest.main()
