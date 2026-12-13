import csv
import os
import tempfile
import threading
import unittest
from pathlib import Path
from decimal import Decimal
from datetime import datetime, time as datetime_time, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import load_workbook
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from ui.export_dialog import (
    ExportDialog, _ExportCancelled, _ExportWorker, safe_filename, transform_rows,
    iter_transformed_rows,
)
from core.query_result_store import QueryResultStore


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_filename_cleanup(self):
        self.assertEqual(safe_filename('ERP:订单/明细*?'), "ERP_订单_明细__")
        self.assertEqual(safe_filename("CON"), "_CON")

    def test_background_export_keeps_ui_responsive_and_uses_option_snapshot(self):
        started = threading.Event()
        release = threading.Event()
        ui_ticks = []
        dialog = ExportDialog(["name"], [["preview"]], "test")

        def slow_rows():
            started.set()
            release.wait(2)
            yield ["first"]
            yield ["second"]

        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "export.csv"
                dialog.path_edit.setText(str(path))
                dialog._row_source = slow_rows
                with patch("ui.export_dialog.QMessageBox.information") as success:
                    dialog._export_to_file()
                    worker = dialog._export_worker
                    try:
                        self.assertTrue(started.wait(1))
                        QTimer.singleShot(0, lambda: ui_ticks.append(True))
                        self.app.processEvents()
                        self.assertEqual(ui_ticks, [True])
                        dialog._row_source = lambda: iter([["changed"]])
                        dialog.column_titles_check.setChecked(True)
                        self.assertFalse(dialog.export_btn.isEnabled())
                    finally:
                        release.set()
                        self.assertTrue(worker.wait(2000))
                    self.app.processEvents()
                    success.assert_called_once()
                with path.open(encoding="utf-8-sig", newline="") as handle:
                    self.assertEqual(list(csv.reader(handle)), [["name"], ["first"], ["second"]])
                self.assertIsNone(dialog._export_worker)
                self.assertTrue(dialog.open_file_btn.isEnabled())
        finally:
            dialog.deleteLater()
            self.app.processEvents()

    def test_cancel_export_waits_for_worker_and_preserves_existing_file(self):
        started = threading.Event()
        release = threading.Event()
        dialog = ExportDialog(["name"], [["preview"]], "test")

        def slow_rows():
            started.set()
            release.wait(2)
            yield ["new data"]

        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "existing.csv"
                path.write_bytes(b"original")
                dialog._row_source = slow_rows
                with patch.object(dialog, "_validated_path", return_value=path), patch(
                    "ui.export_dialog.QMessageBox.information"
                ) as success:
                    dialog._export_to_file()
                    worker = dialog._export_worker
                    try:
                        self.assertTrue(started.wait(1))
                        dialog.reject()
                        self.assertIs(dialog._export_worker, worker)
                        self.assertTrue(worker.isInterruptionRequested())
                    finally:
                        release.set()
                        self.assertTrue(worker.wait(2000))
                    self.app.processEvents()
                    success.assert_not_called()
                self.assertIsNone(dialog._export_worker)
                self.assertEqual(path.read_bytes(), b"original")
                self.assertEqual(list(Path(directory).glob(".existing.*.csv")), [])
        finally:
            dialog.deleteLater()
            self.app.processEvents()

    def test_worker_layout_matches_existing_transform_for_csv_and_excel(self):
        columns = ["name", "amount"]
        rows = [["first", 3], ["second", None]]
        with tempfile.TemporaryDirectory() as directory:
            for format_name in ("csv", "xlsx"):
                for transpose in (False, True):
                    with self.subTest(format_name=format_name, transpose=transpose):
                        path = Path(directory) / f"export.{format_name}"
                        worker = _ExportWorker(
                            path, format_name, columns, lambda: iter(rows), transpose,
                            True, True, "utf-8-sig", ",",
                        )
                        worker.run()
                        self.assertIsNone(worker.error)
                        expected = transform_rows(columns, rows, transpose, True, True)
                        if format_name == "csv":
                            with path.open(encoding="utf-8-sig", newline="") as handle:
                                self.assertEqual(list(csv.reader(handle)), [
                                    [str(value) for value in row] for row in expected
                                ])
                        else:
                            workbook = load_workbook(path, read_only=True)
                            try:
                                actual = list(workbook.active.values)
                                self.assertEqual(actual, [
                                    tuple(None if value == "" else value for value in row)
                                    for row in expected
                                ])
                            finally:
                                workbook.close()

    def test_cancellation_after_writer_finishes_does_not_replace_target(self):
        def cancelled():
            raise _ExportCancelled()

        with tempfile.TemporaryDirectory() as directory:
            for suffix, writer in (("csv", ExportDialog._write_csv),
                                   ("xlsx", ExportDialog._write_excel)):
                with self.subTest(suffix=suffix):
                    path = Path(directory) / f"existing.{suffix}"
                    path.write_bytes(b"original")
                    with self.assertRaises(_ExportCancelled):
                        writer(path, [["new"]], check_cancelled=cancelled)
                    self.assertEqual(path.read_bytes(), b"original")
                    self.assertEqual(list(Path(directory).glob(f".existing.*.{suffix}")), [])

    def test_normal_and_transposed_layouts(self):
        columns = ["姓名", "金额"]
        rows = [["张三", 10], ["李四", None]]
        self.assertEqual(
            transform_rows(columns, rows, include_column_titles=True, include_row_titles=True),
            [["", "姓名", "金额"], [1, "张三", 10], [2, "李四", ""]],
        )
        self.assertEqual(
            transform_rows(
                columns,
                rows,
                transpose=True,
                include_column_titles=True,
                include_row_titles=False,
            ),
            [["字段", 1, 2], ["姓名", "张三", "李四"], ["金额", 10, ""]],
        )

    def test_nontransposed_transform_consumes_source_lazily(self):
        consumed = []

        def source():
            for number in range(1000):
                consumed.append(number)
                yield [number, None]

        rows = iter_transformed_rows(["id", "value"], source(), False, True, False)
        self.assertEqual(next(rows), ["id", "value"])
        self.assertEqual(consumed, [])
        self.assertEqual(next(rows), [0, ""])
        self.assertEqual(consumed, [0])

    def test_shared_layout_handles_ragged_rows_for_all_title_options(self):
        for transpose in (False, True):
            for header in (False, True):
                for index in (False, True):
                    with self.subTest(transpose=transpose, header=header, index=index):
                        rows = list(iter_transformed_rows(
                            ["id", "value"], [[1], [2, None, "extra"]],
                            transpose, header, index,
                        ))
                        if transpose:
                            expected = [["id", 1, 2], ["value", "", ""]]
                            if index:
                                expected = [[number, *row] for number, row in enumerate(expected, 1)]
                            if header:
                                expected.insert(0, ([""] if index else []) + ["字段", 1, 2])
                        else:
                            expected = [[1, ""], [2, ""]]
                            if index:
                                expected = [[number, *row] for number, row in enumerate(expected, 1)]
                            if header:
                                expected.insert(0, ([""] if index else []) + ["id", "value"])
                        self.assertEqual(rows, expected)

    def test_preview_is_limited_to_ten_final_rows(self):
        rows = [[index] for index in range(20)]
        dialog = ExportDialog(["序号"], rows, "测试库")
        try:
            preview = dialog._preview_rows()
            self.assertEqual(len(preview), 10)
            self.assertEqual(preview[0], ["序号"])
            self.assertEqual(preview[-1], [8])
        finally:
            dialog.close()

    def test_csv_encoding_and_delimiter_options(self):
        dialog = ExportDialog(["名称"], [["张三"]], "测试库")
        try:
            dialog.csv_encoding_combo.setCurrentIndex(1)
            dialog.csv_delimiter_combo.setCurrentIndex(2)
            self.assertEqual(dialog.csv_encoding_combo.currentData(), "utf-8")
            self.assertEqual(dialog.csv_delimiter_combo.currentData(), ";")
            self.assertIn("UTF-8", dialog.csv_options_hint.text())
            self.assertIn("分号", dialog.csv_options_hint.text())

            dialog.format_combo.setCurrentIndex(1)
            self.assertTrue(dialog.csv_options_widget.isHidden())
            dialog.format_combo.setCurrentIndex(0)
            self.assertFalse(dialog.csv_options_widget.isHidden())
        finally:
            dialog.close()

    def test_open_export_file_and_folder_use_system_handlers(self):
        dialog = ExportDialog(["名称"], [["张三"]], "测试库")
        try:
            self.assertFalse(dialog.open_folder_btn.isEnabled())
            self.assertFalse(dialog.open_file_btn.isEnabled())
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "result.csv"
                path.write_text("name\\n张三\\n", encoding="utf-8")
                dialog._last_exported_path = path
                dialog.open_folder_btn.setEnabled(True)
                dialog.open_file_btn.setEnabled(True)
                opened = []
                with patch("ui.export_dialog.QDesktopServices.openUrl", side_effect=lambda url: opened.append(url) or True):
                    dialog._open_export_folder()
                    dialog._open_exported_file()
                self.assertEqual(len(opened), 2)
                self.assertEqual(Path(opened[0].toLocalFile()), Path(directory))
                self.assertEqual(Path(opened[1].toLocalFile()), path)
        finally:
            dialog.close()

    def test_atomic_export_failure_preserves_existing_files_and_cleans_temp(self):
        def failing_rows():
            yield ["新数据"]
            raise RuntimeError("模拟写入失败")

        with tempfile.TemporaryDirectory() as directory:
            export_dir = Path(directory)
            for suffix, writer in (
                (".csv", ExportDialog._write_csv),
                (".xlsx", ExportDialog._write_excel),
            ):
                path = export_dir / f"existing{suffix}"
                original = b"existing content"
                path.write_bytes(original)
                with self.assertRaisesRegex(RuntimeError, "模拟写入失败"):
                    writer(path, failing_rows())
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(
                    list(export_dir.glob(f".{path.stem}.*{suffix}")), []
                )

    def test_csv_and_xlsx_preserve_all_rows_and_chinese(self):
        rows = [["名称", "金额"]] + [[f"记录{index}", index] for index in range(25)]
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "result.csv"
            xlsx_path = Path(directory) / "result.xlsx"
            ExportDialog._write_csv(csv_path, iter(rows))
            self.assertTrue(csv_path.read_bytes().startswith(b"\xef\xbb\xbf"))
            with csv_path.open("r", encoding="utf-8-sig", newline="") as source:
                self.assertEqual(len(list(csv.reader(source))), len(rows))

            ExportDialog._write_excel(xlsx_path, iter(rows), header_rows=1)
            workbook = load_workbook(xlsx_path, read_only=True)
            sheet = workbook.active
            loaded = list(sheet.iter_rows(values_only=True))
            workbook.close()
            self.assertEqual(len(loaded), len(rows))
            self.assertEqual(loaded[1], ("记录0", 0))

    def test_csv_export_neutralizes_formula_prefixes(self):
        values = [
            "=1+1",
            "+cmd|' /C calc'!A0",
            "-1+1",
            "@SUM(A1:A2)",
            "  =HYPERLINK(\"https://example.invalid\")",
            "\t=1+1",
            "safe text",
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "safe.csv"
            ExportDialog._write_csv(path, ([value] for value in values))
            with path.open("r", encoding="utf-8-sig", newline="") as source:
                exported = [row[0] for row in csv.reader(source)]

        self.assertEqual(
            exported,
            ["'" + value if index < 6 else value for index, value in enumerate(values)],
        )

    def test_xlsx_export_stores_untrusted_strings_as_text(self):
        formula = "=HYPERLINK(\"https://example.invalid\")"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "safe.xlsx"
            ExportDialog._write_excel(path, [["value"], [formula]], header_rows=1)
            workbook = load_workbook(path, read_only=True, data_only=False)
            try:
                cell = workbook.active["A2"]
                self.assertEqual(cell.value, formula)
                self.assertEqual(cell.data_type, "s")
            finally:
                workbook.close()

    def test_excel_rejects_text_truncation_and_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "existing.xlsx"
            path.write_bytes(b"original")
            with self.assertRaisesRegex(ValueError, "字符上限"):
                ExportDialog._write_excel(path, [["x" * 32768]])
            self.assertEqual(path.read_bytes(), b"original")
            self.assertEqual(list(Path(directory).glob(".existing.*.xlsx")), [])

    def test_excel_preserves_maximum_length_text(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "maximum.xlsx"
            text = "中" * 32767
            ExportDialog._write_excel(path, [[text]])
            workbook = load_workbook(path, read_only=True)
            try:
                self.assertEqual(workbook.active["A1"].value, text)
            finally:
                workbook.close()

    def test_excel_rejects_row_and_column_limits_without_replacing_file(self):
        for limit_name, limit, rows in (
            ("_EXCEL_MAX_ROWS", 2, [[1], [2], [3]]),
            ("_EXCEL_MAX_COLUMNS", 2, [[1, 2, 3]]),
        ):
            with self.subTest(limit_name=limit_name), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "existing.xlsx"
                path.write_bytes(b"original")
                with patch(f"core.result_export.{limit_name}", limit):
                    with self.assertRaisesRegex(ValueError, "上限"):
                        ExportDialog._write_excel(path, rows)
                self.assertEqual(path.read_bytes(), b"original")

    def test_excel_failure_after_streaming_starts_cleans_internal_xml(self):
        from openpyxl.worksheet._writer import ALL_TEMP_FILES

        def failing_rows():
            for row in range(501):
                yield [row]
            raise RuntimeError("late source failure")

        before = set(ALL_TEMP_FILES)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "existing.xlsx"
            path.write_bytes(b"original")
            with self.assertRaisesRegex(RuntimeError, "late source failure"):
                ExportDialog._write_excel(path, failing_rows())
            self.assertEqual(path.read_bytes(), b"original")
        self.assertEqual(set(ALL_TEMP_FILES), before)

    def test_excel_preserves_long_integer_and_decimal_precision_as_text(self):
        values = [9007199254740993, -1234567890123456,
                  Decimal("123456789012345.6789"), 42, Decimal("12.5")]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "precision.xlsx"
            ExportDialog._write_excel(path, [values])
            workbook = load_workbook(path, read_only=True)
            try:
                cells = list(next(workbook.active.rows))
                self.assertEqual([cell.value for cell in cells], [
                    "9007199254740993", "-1234567890123456",
                    "123456789012345.6789", 42, 12.5,
                ])
                self.assertEqual([cell.data_type for cell in cells], ["s", "s", "s", "n", "n"])
            finally:
                workbook.close()

    def test_csv_preserves_text_exceeding_excel_cell_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "complete.csv"
            text = "中" * 32768
            ExportDialog._write_csv(path, [[text]])
            with path.open(encoding="utf-8-sig", newline="") as handle:
                self.assertEqual(next(csv.reader(handle)), [text])

    def test_csv_and_excel_preserve_binary_timezone_and_special_numbers(self):
        values = [
            b"\x00\xff\x80", bytearray(b"\xff"), memoryview(b"\x80"),
            datetime(2026, 12, 13, 12, 30, 1, 123456, timezone(timedelta(hours=8))),
            datetime_time(12, 30, tzinfo=timezone.utc),
            datetime(2026, 12, 13, 12, 30, 1, 123456),
            float("inf"), float("-inf"), float("nan"),
        ]
        expected = [
            "0x00ff80", "0xff", "0x80", "2026-12-13T12:30:01.123456+08:00",
            "12:30:00+00:00", "2026-12-13T12:30:01.123456", "inf", "-inf", "nan",
        ]
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "types.csv"
            excel_path = Path(directory) / "types.xlsx"
            ExportDialog._write_csv(csv_path, [values])
            ExportDialog._write_excel(excel_path, [values])
            with csv_path.open(encoding="utf-8-sig", newline="") as handle:
                csv_values = next(csv.reader(handle))
                expected_csv = list(expected)
                expected_csv[-2] = "'-inf"
                self.assertEqual(csv_values, expected_csv)
            workbook = load_workbook(excel_path, read_only=True)
            try:
                self.assertEqual(list(next(workbook.active.values)), expected)
            finally:
                workbook.close()

    def test_excel_validates_length_after_binary_normalization(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "original.xlsx"
            path.write_bytes(b"original")
            with self.assertRaisesRegex(ValueError, "字符上限"):
                ExportDialog._write_excel(path, [[b"\xff" * 16383]])
            self.assertEqual(path.read_bytes(), b"original")

    def test_excel_preserves_decimal_exponents_outside_reliable_numeric_range(self):
        values = [Decimal("1E+30"), Decimal("1E-400"), Decimal("NaN"), Decimal("Infinity")]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "decimal.xlsx"
            ExportDialog._write_excel(path, [values])
            workbook = load_workbook(path, read_only=True)
            try:
                self.assertEqual(list(next(workbook.active.values)), [str(value) for value in values])
            finally:
                workbook.close()

    def test_export_from_closed_result_fails_without_replacing_existing_file(self):
        store = QueryResultStore(0)
        store.append_batch([[1]])
        store.finalize(["id"])
        store.close()
        with tempfile.TemporaryDirectory() as directory:
            for format_name in ("csv", "xlsx"):
                with self.subTest(format_name=format_name):
                    path = Path(directory) / f"existing.{format_name}"
                    path.write_bytes(b"original")
                    worker = _ExportWorker(
                        path, format_name, ["id"], store.iter_rows, False,
                        True, False, "utf-8-sig", ",",
                    )
                    worker.run()
                    self.assertIsInstance(worker.error, RuntimeError)
                    self.assertIn("已关闭", str(worker.error))
                    self.assertEqual(path.read_bytes(), b"original")


if __name__ == "__main__":
    unittest.main()
