from datetime import datetime
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from .analysis import Filter, Scope, distribution, open_source, preview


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


if __name__ == "__main__":
    unittest.main()
