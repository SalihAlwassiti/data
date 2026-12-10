from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from openpyxl import Workbook
import pyarrow as pa
import pyarrow.parquet as pq

from . import parquet_conversion
from .tabular_reader import inspect_source


class ConversionIntegrityTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def convert(self, source, destination, types, *, arrow=False, **options):
        reports = []
        parquet_conversion.convert_to_parquet_streaming(
            source, destination, list(types), {}, types, arrow, "Auto", Event(),
            lambda *_: None, lambda *args: reports.append(args), **options,
        )
        return reports[0]

    def test_folders_and_archives_reject_unselected_schema_differences(self):
        folder = self.root / "inputs"
        folder.mkdir()
        first = folder / "01.csv"
        first.write_text("id,name\n1,A\n", encoding="utf-8")
        second = folder / "02.csv"
        destination = self.root / "existing.parquet"
        destination.write_bytes(b"earlier export")
        for content, missing in (("id,revenue\n2,9\n", "'name'"), ("sku,total\nB,11\n", "'id', 'name'")):
            second.write_text(content, encoding="utf-8")
            archive = self.root / "inputs.zip"
            with ZipFile(archive, "w") as file:
                for member in (first, second):
                    file.write(member, member.name)
            for source in (folder, archive):
                with self.subTest(source=source.name, content=content):
                    with patch.object(parquet_conversion, "BATCH_ROW_LIMIT", 1):
                        message, failed = self.convert(
                            source, destination, {"id": "string[pyarrow]"}, expected_columns=["name", "id"],
                        )
                    self.assertTrue(failed)
                    self.assertIn("02.csv", message)
                    self.assertIn(f"Missing columns: {missing}", message)
                    self.assertIn("Unexpected columns", message)
                    self.assertEqual(destination.read_bytes(), b"earlier export")
                    self.assertFalse(list(self.root.glob(".parquet-conversion-*.tmp")))

    def test_matching_columns_in_different_orders_are_aligned_by_name(self):
        folder = self.root / "inputs"
        folder.mkdir()
        (folder / "01.csv").write_text("id,name\n1,A\n", encoding="utf-8")
        (folder / "02.csv").write_text("name,id\nB,2\n", encoding="utf-8")
        output = self.root / "aligned.parquet"
        message, failed = self.convert(folder, output, {"id": "string[pyarrow]", "name": "string[pyarrow]"})
        self.assertFalse(failed, message)
        self.assertEqual(pq.read_table(output).to_pylist(), [{"id": "1", "name": "A"}, {"id": "2", "name": "B"}])

    def test_both_csv_modes_reject_invalid_records_even_with_projection(self):
        source = self.root / "bad.csv"
        output = self.root / "output.parquet"
        cases = (
            ("id,value\n1,ok\n2,keep,extra\n", "Expected 2 fields, found 3"),
            ("id;value\n1;ok\n2\n", "Expected 2 fields, found 1"),
            ('id,value\n1,ok\n2,"bad"suffix\n', "Malformed CSV at data line 2"),
        )
        for body, error in cases:
            source.write_text(body, encoding="utf-8")
            for arrow in (False, True):
                with self.subTest(body=body, arrow=arrow):
                    message, failed = self.convert(source, output, {"id": "string[pyarrow]"}, arrow=arrow)
                    self.assertTrue(failed)
                    self.assertIn(error, message)
                    self.assertFalse(output.exists())

    def test_csv_preview_and_export_preserve_text_nulls_and_quoted_blanks(self):
        source = self.root / "literal.csv"
        source.write_bytes(
            b'id,value,note\r\n001,NA,"quoted ""text"", and\r\na new line"\r\n002,"NULL",""\r\n'
            b'003,None,\r\n004,"",  padded  \r\n005,,x\r\n'
        )
        expected = [
            {"id": "001", "value": "NA", "note": 'quoted "text", and\r\na new line'},
            {"id": "002", "value": "NULL", "note": ""},
            {"id": "003", "value": "None", "note": None},
            {"id": "004", "value": "", "note": "  padded  "},
            {"id": "005", "value": None, "note": "x"},
        ]
        columns, sample, _ = inspect_source(source)
        self.assertEqual(pa.Table.from_pandas(sample).to_pylist(), expected)
        for arrow in (False, True):
            output = self.root / f"{arrow}.parquet"
            message, failed = self.convert(
                source, output, {name: "string[pyarrow]" for name in columns}, arrow=arrow,
            )
            self.assertFalse(failed, message)
            self.assertEqual(pq.read_table(output).to_pylist(), expected)

    def test_rejected_format_change_keeps_the_existing_destination(self):
        source = self.root / "coded.csv"
        source.write_text("id,notes\n2,a\n001,b\n,missing\n", encoding="utf-8")
        _, sample, _ = inspect_source(source, sample_rows=1)
        output = self.root / "output.parquet"
        output.write_bytes(b"earlier export")
        warnings = []
        types = {"id": "int64[pyarrow]", "notes": "string[pyarrow]"}

        message, failed = self.convert(
            source, output, types, sample=sample, confirm_changes=lambda changes: warnings.append(changes) or False,
        )
        self.assertTrue(failed)
        self.assertEqual(message, "Conversion cancelled.")
        self.assertEqual(warnings, [{"id": 1}])
        self.assertEqual(output.read_bytes(), b"earlier export")
        self.assertFalse(list(self.root.glob(".parquet-conversion-*.tmp")))

        message, failed = self.convert(source, output, types, confirm_changes=lambda _changes: True)
        self.assertFalse(failed, message)
        self.assertEqual(pq.read_table(output)["id"].to_pylist(), [2, 1, None])

    def test_empty_strings_become_null_only_for_non_text_types(self):
        source = self.root / "mixed.csv"
        source.write_text(
            'text,integer,flag,day,label,bytes\n'
            'test,12,true,2025-10-27,blue,data\n'
            '"","","","","",""\n'
            ',,,,,\n',
            encoding="utf-8",
        )
        types = {
            "text": "string[pyarrow]", "integer": "int64[pyarrow]", "flag": "bool[pyarrow]",
            "day": "date32[pyarrow]", "label": "category", "bytes": "binary[pyarrow]",
        }
        for arrow in (False, True):
            output = self.root / f"mixed-{arrow}.parquet"
            message, failed = self.convert(source, output, types, arrow=arrow)
            self.assertFalse(failed, message)
            table = pq.read_table(output)
            self.assertEqual(table["text"].to_pylist(), ["test", "", None])
            for name in table.column_names[1:]:
                self.assertEqual(table[name].to_pylist()[1:], [None, None])

    def test_empty_dictionary_values_can_become_null_without_replacing_existing_nulls(self):
        source = self.root / "dictionary.parquet"
        pq.write_table(pa.table({"value": pa.array(["4", "", None]).dictionary_encode()}), source)
        output = self.root / "converted.parquet"
        message, failed = self.convert(source, output, {"value": "int64[pyarrow]"})
        self.assertFalse(failed, message)
        self.assertEqual(pq.read_table(output)["value"].to_pylist(), [4, None, None])

    def test_nonempty_invalid_text_cannot_be_silently_cast_to_null(self):
        source = self.root / "bool.csv"
        source.write_text('flag\ntrue\n" "\n', encoding="utf-8")
        output = self.root / "output.parquet"
        message, failed = self.convert(source, output, {"flag": "bool[pyarrow]"})
        self.assertTrue(failed)
        self.assertIn("Unrecognized boolean", message)
        self.assertFalse(output.exists())

    def test_xlsx_formulas_use_cached_results_or_report_the_missing_cell(self):
        source = self.root / "formulas.xlsx"
        workbook = Workbook()
        workbook.active.title = "Calculations"
        workbook.active.append(["A", "B", "Product"])
        workbook.active.append([1, 2, None])
        workbook.active.append([2, 3, "=A3*B3"])
        workbook.save(source)
        _, sample, _ = inspect_source(source)
        self.assertEqual(sample["Product"].tolist(), [None, "=A3*B3"])

        output = self.root / "output.parquet"
        output.write_bytes(b"earlier export")
        types = {"A": "int64[pyarrow]", "Product": "int64[pyarrow]"}
        with (
            patch.object(parquet_conversion, "BATCH_ROW_LIMIT", 1),
            patch("csv_to_parquet_tool.tabular_reader.SAMPLE_ROW_LIMIT", 1),
        ):
            message, failed = self.convert(source, output, types)
        self.assertTrue(failed)
        self.assertIn("'Calculations', cell C3, has no cached result", message)
        self.assertEqual(output.read_bytes(), b"earlier export")
        self.assertFalse(list(self.root.glob(".parquet-conversion-*.tmp")))

        message, failed = self.convert(source, output, {"A": types["A"]})
        self.assertFalse(failed, message)
        self.assertEqual(pq.read_table(output)["A"].to_pylist(), [1, 2])

        cached = self.root / "cached.xlsx"
        worksheet_path = "xl/worksheets/sheet1.xml"
        with ZipFile(source) as original, ZipFile(cached, "w") as modified:
            for name in original.namelist():
                contents = original.read(name)
                if name == worksheet_path:
                    sheet = ElementTree.fromstring(contents)
                    sheet.find(".//{*}c[@r='C3']/{*}v").text = "6"
                    contents = ElementTree.tostring(sheet)
                modified.writestr(name, contents)
        message, failed = self.convert(cached, output, types)
        self.assertFalse(failed, message)
        self.assertEqual(pq.read_table(output)["Product"].to_pylist(), [None, 6])


if __name__ == "__main__":
    unittest.main()
