"""Tests for query result table presentation settings."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QAbstractItemView
from PySide6.QtCore import Qt

from ui.query_tab import QueryTab, RESULT_COLUMN_RESIZE_SAMPLE_LIMIT


class QueryResultPresentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tab = QueryTab()

    def tearDown(self):
        self.tab.close()
        self.tab.deleteLater()
        self.app.processEvents()

    def test_column_auto_resize_checks_only_a_bounded_sample(self):
        self.assertEqual(
            self.tab.data_view.horizontalHeader().resizeContentsPrecision(),
            RESULT_COLUMN_RESIZE_SAMPLE_LIMIT,
        )

    def test_column_width_uses_header_and_caps_long_sample_values(self):
        self.tab._refresh_sql_completions = lambda: None
        rows = [["short"] for _ in range(RESULT_COLUMN_RESIZE_SAMPLE_LIMIT + 1)]
        rows[-1][0] = "x" * 1000

        self.tab._fill_data_table(["name"], rows)

        self.assertLess(self.tab.data_view.columnWidth(0), 360)

    def test_long_headers_are_capped(self):
        self.tab._refresh_sql_completions = lambda: None
        self.tab._fill_data_table(["header" * 100], [["value"]])

        self.assertEqual(self.tab.data_view.columnWidth(0), 360)

    def test_result_preview_is_published_with_one_model_reset(self):
        self.tab._refresh_sql_completions = lambda: None
        reset_events = []
        self.tab.data_model.modelReset.connect(lambda: reset_events.append(True))
        rows = [[f"{row}:{column}" for column in range(12)] for row in range(1000)]

        self.tab._fill_data_table(
            [f"column_{column}" for column in range(12)], rows
        )

        self.assertEqual(reset_events, [True])
        self.assertEqual(self.tab.data_model.rowCount(), 1000)
        self.assertEqual(self.tab.data_model.columnCount(), 12)

    def test_read_only_results_disable_view_edit_triggers(self):
        self.tab._refresh_sql_completions = lambda: None
        self.tab._fill_data_table(["value"], [["sample"]])

        self.assertEqual(
            self.tab.data_view.editTriggers(),
            QAbstractItemView.EditTrigger.NoEditTriggers,
        )

    def test_editable_results_keep_cell_edit_triggers(self):
        self.tab._refresh_sql_completions = lambda: None
        self.tab._fill_data_table(
            ["value"],
            [["sample"]],
            edit_context={"editable_indexes": {0}},
        )

        self.assertTrue(
            self.tab.data_model.flags(self.tab.data_model.index(0, 0))
            & Qt.ItemFlag.ItemIsEditable
        )
        self.assertNotEqual(
            self.tab.data_view.editTriggers(),
            QAbstractItemView.EditTrigger.NoEditTriggers,
        )


if __name__ == "__main__":
    unittest.main()
