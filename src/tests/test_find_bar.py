"""Headless tests for the find bar and findable table view."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QStandardItemModel, QStandardItem
from PySide6.QtWidgets import QApplication

from ui.find_bar import FindBar, FindableTableView


class FindableTableViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.view = FindableTableView()
        model = QStandardItemModel(2, 2)
        model.setHorizontalHeaderLabels(["名字", "Age"])
        model.setItem(0, 0, QStandardItem("Alice"))
        model.setItem(0, 1, QStandardItem("30"))
        model.setItem(1, 0, QStandardItem("Bob"))
        model.setItem(1, 1, QStandardItem("25"))
        self.view.setModel(model)

    def test_match_cell_case_insensitive(self):
        current, total = self.view.find_next("ALICE", True)
        self.assertEqual((current, total), (1, 1))

    def test_match_header(self):
        current, total = self.view.find_next("age", True)
        self.assertEqual((current, total), (1, 1))

    def test_no_match_clears(self):
        current, total = self.view.find_next("zzz", True)
        self.assertEqual((current, total), (0, 0))

    def test_multiple_matches_cycle_and_wrap(self):
        # "a" 命中单元格 Alice 与表头 Age，共 2 处
        current, total = self.view.find_next("a", True)
        self.assertEqual((current, total), (1, 2))
        current, total = self.view.find_next("a", True)
        self.assertEqual((current, total), (2, 2))
        current, total = self.view.find_next("a", True)
        self.assertEqual((current, total), (1, 2))
        current, total = self.view.find_next("a", False)
        self.assertEqual((current, total), (2, 2))

    def test_query_change_resets_position(self):
        current, total = self.view.find_next("a", True)
        self.assertEqual(current, 1)
        current, total = self.view.find_next("b", True)
        self.assertEqual((current, total), (1, 1))

    def test_clear_query(self):
        current, total = self.view.find_next("", True)
        self.assertEqual((current, total), (0, 0))

    def test_find_bar_wiring_and_count_label(self):
        from PySide6.QtWidgets import QWidget

        host = QWidget()
        host.show()
        bar = FindBar(self.view.find_next, "搜索…", parent=host)
        bar.show()
        self.view.attach_find_bar(bar)
        self.view.show_find_bar()
        self.assertTrue(bar.isVisible())
        bar.edit.setText("a")
        self.assertEqual(bar.count_label.text(), "1/2")
        bar._find_next()
        self.assertEqual(bar.count_label.text(), "2/2")
        bar.edit.setText("")
        self.assertEqual(bar.count_label.text(), "")
        bar.close()


if __name__ == "__main__":
    unittest.main()
