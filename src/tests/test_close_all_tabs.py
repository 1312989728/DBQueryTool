import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox
from ui.main_window import MainWindow


class CloseAllTabsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_clean_tabs_close_without_confirmation_and_recreate_one_tab(self):
        window = MainWindow()
        try:
            window._add_query_tab()
            with patch("ui.main_window.QMessageBox.question") as confirm:
                window._close_all_tabs_without_saving()
            confirm.assert_not_called()
            self.assertEqual(window.tab_bar.count(), 1)
        finally:
            window.close()

    def test_pending_commit_blocks_all_close_paths_without_clearing_other_results(self):
        window = MainWindow()
        first = window._current_query_tab()
        first._fill_data_table(["id"], [[1]])
        pending = window._add_query_tab()
        pending._cell_update_worker = object()
        try:
            self.assertFalse(window._close_query_tab(pending))
            window._close_all_tabs_without_saving()
            self.assertFalse(window.close())
            self.assertEqual(window.tab_bar.count(), 2)
            self.assertEqual(first._result_rows, [[1]])
            self.assertFalse(pending.cleanup())
        finally:
            pending._cell_update_worker = None
            window.close()

    def test_dirty_tabs_require_explicit_discard_confirmation(self):
        window = MainWindow()
        try:
            tab = window._current_query_tab()
            tab.sql_edit.setPlainText("SELECT 1")
            self.assertTrue(tab.is_dirty())
            with patch("ui.main_window.QMessageBox.question", return_value=QMessageBox.No):
                window._close_all_tabs_without_saving()
            self.assertEqual(window.tab_bar.count(), 1)
            self.assertTrue(tab.is_dirty())
            with patch("ui.main_window.QMessageBox.question", return_value=QMessageBox.Yes):
                window._close_all_tabs_without_saving()
            self.assertEqual(window.tab_bar.count(), 1)
            self.assertFalse(window._current_query_tab().has_sql())
        finally:
            window.close()

    def test_cleared_saved_query_still_requires_discard_confirmation(self):
        window = MainWindow()
        try:
            tab = window._current_query_tab()
            tab.sql_edit.setPlainText("SELECT 1")
            tab.mark_saved("saved-query", "Saved query", "SELECT 1")
            tab.sql_edit.clear()
            self.assertTrue(tab.is_dirty())
            self.assertFalse(tab.has_sql())

            with patch(
                "ui.main_window.QMessageBox.question",
                return_value=QMessageBox.No,
            ) as confirm:
                window._close_all_tabs_without_saving()

            confirm.assert_called_once()
            self.assertIs(window._current_query_tab(), tab)
            self.assertTrue(tab.is_dirty())

            with patch(
                "ui.main_window.QMessageBox.question",
                return_value=QMessageBox.Yes,
            ) as confirm:
                window._close_all_tabs_without_saving()

            confirm.assert_called_once()
            self.assertEqual(window.tab_bar.count(), 1)
            self.assertIsNot(window._current_query_tab(), tab)
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
