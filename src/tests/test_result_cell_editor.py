"""Tests for the inline editor used by query results and table previews."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLineEdit
from PySide6.QtCore import Qt

from ui.query_tab import QueryTab
from ui.result_cell_delegate import ResultCellDelegate


class ResultCellEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tab = QueryTab()
        self.tab._refresh_sql_completions = lambda: None
        self.tab.resize(520, 300)
        self.tab.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.tab.show()
        self.app.processEvents()

    def tearDown(self):
        self.tab.close()
        self.tab.deleteLater()
        self.app.processEvents()

    def _open_editor(self, row, column):
        view = self.tab.data_view
        index = self.tab.data_model.index(row, column)
        view.scrollTo(index)
        view.edit(index)
        self.app.processEvents()
        editors = [
            editor
            for editor in view.viewport().findChildren(QLineEdit)
            if editor.objectName() == ResultCellDelegate.EDITOR_OBJECT_NAME
        ]
        self.assertEqual(len(editors), 1)
        return editors[0]

    def _fill(self, columns, rows):
        self.tab._fill_data_table(
            columns,
            rows,
            edit_context={"editable_indexes": set(range(len(columns)))},
        )
        self.app.processEvents()

    def test_editor_expands_to_show_full_chinese_value(self):
        value = "测试用户B"
        self._fill(["name"], [[value]])
        self.tab.data_view.setColumnWidth(0, 48)
        self.app.processEvents()

        editor = self._open_editor(0, 0)
        metrics = editor.fontMetrics()
        self.assertEqual(editor.text(), value)
        self.assertGreaterEqual(
            editor.width(),
            metrics.horizontalAdvance(value) + 12,
        )
        self.assertGreaterEqual(editor.height(), metrics.height() + 6)
        self.assertIn("padding: 0px 4px;", editor.styleSheet())

    def test_long_value_editor_stays_inside_viewport(self):
        long_text = "很长的备注内容" * 40
        self._fill(["name", "note"], [["测试用户B", long_text]])
        self.tab.data_view.setColumnWidth(0, 70)
        self.tab.data_view.setColumnWidth(1, 70)
        self.app.processEvents()

        editor = self._open_editor(0, 1)
        viewport = self.tab.data_view.viewport()
        geometry = editor.geometry()
        self.assertLessEqual(geometry.width(), viewport.width())
        self.assertGreaterEqual(geometry.x(), 0)
        self.assertLessEqual(geometry.x() + geometry.width(), viewport.width())
        self.assertGreaterEqual(geometry.y(), 0)
        self.assertLessEqual(geometry.y() + geometry.height(), viewport.height())
        self.assertGreater(geometry.width(), self.tab.data_view.columnWidth(1))

    def test_editing_does_not_permanently_resize_column(self):
        value = "测试用户B"
        self._fill(["name"], [[value]])
        self.tab.data_view.setColumnWidth(0, 48)
        self.app.processEvents()

        self._open_editor(0, 0)

        self.assertEqual(self.tab.data_view.columnWidth(0), 48)


if __name__ == "__main__":
    unittest.main()
