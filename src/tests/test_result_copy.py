"""Headless tests for copying complete result columns."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QItemSelectionModel, QPoint, Qt
from PySide6.QtTest import QTest

from ui.query_tab import QueryTab


class _ResultStore:
    def __init__(self, rows):
        self.rows = rows

    def iter_rows(self):
        yield from self.rows


class _UnavailableResultStore:
    def iter_rows(self):
        raise RuntimeError("查询结果临时文件不可用")
        yield


class ResultColumnCopyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tab = QueryTab()
        self.tab._refresh_sql_completions = lambda: None
        self.tab._fill_data_table(
            ["name"], [["first"], ["second"]]
        )
        self.tab._result_rows = [["first"], ["second"]]
        self.tab._result_store = _ResultStore(
            [["first"], ["second"], ["third"]]
        )
        self.tab.data_view.selectColumn(0)

    def tearDown(self):
        self.tab.close()
        self.tab.deleteLater()
        self.app.processEvents()

    def test_copies_entire_result_column_without_a_table_header(self):
        self.tab._copy_result_cells("text")
        self.assertEqual(
            QApplication.clipboard().text(), "first\nsecond\nthird"
        )

    def test_copies_full_result_column_with_a_header(self):
        self.tab._copy_result_cells("table")
        self.assertEqual(
            QApplication.clipboard().text(), "name\nfirst\nsecond\nthird"
        )

    def test_copies_only_selected_column_headers(self):
        self.tab._result_store = None
        self.tab._fill_data_table(
            ["id", "name", "state"], [[1, "first", "active"]]
        )
        self.tab.data_view.clearSelection()
        self.tab.data_view.selectionModel().select(
            self.tab.data_model.index(0, 1),
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Columns,
        )
        self.tab.data_view.selectionModel().select(
            self.tab.data_model.index(0, 2),
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Columns,
        )

        self.tab._copy_result_headers()

        self.assertEqual(QApplication.clipboard().text(), "name\tstate")

    def test_copies_full_result_column_as_sql_values(self):
        self.tab._result_store = _ResultStore(
            [[1], [None], ["O'Reilly"]]
        )
        self.tab._copy_result_cells("sql")
        self.assertEqual(
            QApplication.clipboard().text(), "(1)\n(NULL)\n('O''Reilly')"
        )

    def test_missing_result_store_reports_error_without_raising(self):
        self.tab._result_store = _UnavailableResultStore()
        with patch("ui.query_tab.QMessageBox.warning") as warning:
            self.tab._copy_result_cells("text")
        warning.assert_called_once()

    def _select_two_full_columns(self):
        self.tab._result_store = None
        self.tab._fill_data_table(["id", "name"], [[1, "first"], [2, "second"]])
        self.tab._result_store = _ResultStore(
            [[1, "first"], [2, "second"], [3, "third"]]
        )
        selection = self.tab.data_view.selectionModel()
        for column in (0, 1):
            selection.select(
                self.tab.data_model.index(0, column),
                QItemSelectionModel.SelectionFlag.Select
                | QItemSelectionModel.SelectionFlag.Columns,
            )

    def test_multiple_full_columns_copy_rows_beyond_preview(self):
        self._select_two_full_columns()
        for format_name, expected in (
            ("text", "1\tfirst\n2\tsecond\n3\tthird"),
            ("table", "id\tname\n1\tfirst\n2\tsecond\n3\tthird"),
            ("sql", "(1, 'first'),\n(2, 'second'),\n(3, 'third')"),
        ):
            with self.subTest(format_name=format_name):
                self.tab._copy_result_cells(format_name)
                self.assertEqual(QApplication.clipboard().text(), expected)

    def test_header_context_menu_preserves_multiple_selected_columns(self):
        self._select_two_full_columns()
        selected = self.tab.data_view.selectionModel().selectedIndexes()
        with patch.object(self.tab, "_show_result_copy_menu"):
            self.tab._on_result_header_context_menu(QPoint(5, 5))
        self.assertEqual(
            self.tab.data_view.selectionModel().selectedIndexes(), selected
        )

    def test_control_click_header_selects_multiple_columns(self):
        self._select_two_full_columns()
        self.tab.data_view.clearSelection()
        self.tab.resize(800, 600)
        self.tab.show()
        self.app.processEvents()
        header = self.tab.data_view.horizontalHeader()
        for column, modifiers in (
            (0, Qt.KeyboardModifier.NoModifier),
            (1, Qt.KeyboardModifier.ControlModifier),
        ):
            QTest.mouseClick(
                header.viewport(), Qt.MouseButton.LeftButton, modifiers,
                QPoint(header.sectionViewportPosition(column) + 5, 5),
            )
        self.assertTrue(self.tab.data_view.selectionModel().isColumnSelected(0))
        self.assertTrue(self.tab.data_view.selectionModel().isColumnSelected(1))

    def test_sparse_selection_copies_only_selected_preview_cells(self):
        self._select_two_full_columns()
        self.tab.data_view.clearSelection()
        selection = self.tab.data_view.selectionModel()
        for row, column in ((0, 0), (1, 1)):
            selection.select(
                self.tab.data_model.index(row, column),
                QItemSelectionModel.SelectionFlag.Select,
            )
        self.tab._copy_result_cells("table")
        self.assertEqual(
            QApplication.clipboard().text(), "id\tname\n1\t\n\tsecond"
        )


if __name__ == "__main__":
    unittest.main()
