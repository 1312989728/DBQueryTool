"""Headless tests for the database multi-select widget and dialog."""

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui.database_multi_select import DatabaseMultiSelect, DatabaseSelectDialog


class DatabaseMultiSelectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = DatabaseMultiSelect()

    def test_fetch_button_emits_signal(self):
        emitted = []
        self.widget.fetch_requested.connect(lambda: emitted.append(True))
        self.widget.fetch_btn.click()
        self.assertEqual(emitted, [True])

    def test_set_fetching_toggles_button(self):
        self.widget.set_fetching(True)
        self.assertFalse(self.widget.fetch_btn.isEnabled())
        self.assertEqual(self.widget.fetch_btn.text(), "获取中…")
        self.widget.set_fetching(False)
        self.assertTrue(self.widget.fetch_btn.isEnabled())
        self.assertEqual(self.widget.fetch_btn.text(), "获取列表")

    def test_set_checked_keeps_unknown_names(self):
        self.widget.set_checked(["db_a", "custom_x"])
        # 未知的 custom_x 应补充进候选并可读回
        self.assertEqual(self.widget.checked_databases(), ["db_a", "custom_x"])

    def test_set_candidates_preserves_valid_checked(self):
        self.widget.set_checked(["db_a", "db_b", "gone"])
        self.widget.set_candidates(["db_a", "db_c"])
        # db_b/gone 不在新候选中但此前已勾选 → 保留为候选并保持勾选
        checked = self.widget.checked_databases()
        self.assertIn("db_a", checked)
        self.assertIn("db_b", checked)
        self.assertIn("gone", checked)
        self.assertNotIn("db_c", checked)

    def test_open_select_dialog_commit(self):
        self.widget.set_candidates(["db_a", "db_b", "db_c"])
        dialog = DatabaseSelectDialog(["db_a", "db_b", "db_c"], ["db_b"])
        dialog._select_all_visible()
        with mock.patch.object(
            DatabaseSelectDialog, "exec", return_value=DatabaseSelectDialog.Accepted
        ), mock.patch.object(
            DatabaseSelectDialog,
            "selected_names",
            return_value=dialog.selected_names(),
        ):
            self.widget.open_select_dialog()
        self.assertEqual(self.widget.checked_databases(), ["db_a", "db_b", "db_c"])

    def test_open_select_dialog_cancel_keeps_state(self):
        self.widget.set_checked(["db_a"])
        with mock.patch.object(
            DatabaseSelectDialog, "exec", return_value=DatabaseSelectDialog.Rejected
        ):
            self.widget.open_select_dialog()
        self.assertEqual(self.widget.checked_databases(), ["db_a"])

    def test_chip_removal(self):
        self.widget.set_checked(["db_a", "db_b"])
        self.widget._remove_checked("db_a")
        self.assertEqual(self.widget.checked_databases(), ["db_b"])

    def test_level_label_switches_placeholder_text(self):
        self.widget.set_level_label("模式")
        texts = []
        for i in range(self.widget.chips_layout.count()):
            item = self.widget.chips_layout.itemAt(i)
            widget = item.widget() if item is not None else None
            if widget is not None and hasattr(widget, "text"):
                texts.append(widget.text())
        self.assertTrue(any("全部模式" in text for text in texts))

    def test_dialog_title_uses_level_label(self):
        dialog = DatabaseSelectDialog(["a"], [], level_label="模式")
        self.assertIn("模式", dialog.windowTitle())


class DatabaseSelectDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.names = ["alpha", "beta", "gamma_db", "delta"]
        self.dialog = DatabaseSelectDialog(self.names, ["beta"])

    def _item_texts(self, visible_only=True):
        result = []
        for i in range(self.dialog.list_widget.count()):
            item = self.dialog.list_widget.item(i)
            if item is None:
                continue
            if visible_only and item.isHidden():
                continue
            result.append(item.text())
        return result

    def test_initial_check_states(self):
        states = {
            self.dialog.list_widget.item(i).text():
            self.dialog.list_widget.item(i).checkState()
            for i in range(self.dialog.list_widget.count())
        }
        self.assertEqual(states["beta"], Qt.Checked)
        self.assertEqual(states["alpha"], Qt.Unchecked)

    def test_search_filter(self):
        self.dialog.search_edit.setText("db")
        self.assertEqual(self._item_texts(), ["gamma_db"])
        self.dialog.search_edit.setText("")
        self.assertEqual(self._item_texts(), self.names)

    def test_select_all_visible_respects_filter(self):
        self.dialog.search_edit.setText("a")
        # 命中 alpha / gamma_db / delta
        self.dialog._select_all_visible()
        self.assertEqual(
            self.dialog.selected_names(), ["alpha", "beta", "gamma_db", "delta"]
        )

    def test_clear_all_visible_respects_filter(self):
        self.dialog.search_edit.setText("beta")
        self.dialog._clear_all_visible()
        self.assertEqual(self.dialog.selected_names(), [])

    def test_add_custom_name_checked_and_filtered_in(self):
        self.dialog.search_edit.setText("custom")
        self.dialog.add_edit.setText("custom_db1")
        self.dialog._on_add()
        self.assertEqual(self._item_texts(), ["custom_db1"])
        self.assertIn("custom_db1", self.dialog.selected_names())
        # 输入框已清空
        self.assertEqual(self.dialog.add_edit.text(), "")

    def test_selected_names_follows_candidate_order(self):
        self.dialog._select_all_visible()
        self.assertEqual(self.dialog.selected_names(), self.names)

    def test_single_click_toggles(self):
        """单击整行即勾选，再点一下取消。"""
        item = self.dialog.list_widget.item(0)  # alpha
        self.dialog._on_item_clicked(item)
        self.assertIn("alpha", self.dialog.selected_names())
        self.dialog._last_click_at = 0.0  # 清除双击抑制，模拟隔一会儿再点
        self.dialog._on_item_clicked(item)
        self.assertNotIn("alpha", self.dialog.selected_names())

    def test_fast_double_click_flips_only_once(self):
        """快速点两下不会被翻转两次（否则等于没反应）。"""
        item = self.dialog.list_widget.item(3)  # delta，初始未选中
        self.assertNotIn("delta", self.dialog.selected_names())
        self.dialog._on_item_clicked(item)
        self.dialog._on_item_clicked(item)
        self.assertIn("delta", self.dialog.selected_names())

    def test_mouse_click_on_row_toggles_once(self):
        """真实鼠标点击（含方框区域）只翻转一次，不会与默认勾选逻辑打架。"""
        dialog = self.dialog
        dialog.show()
        self.app.processEvents()
        item = dialog.list_widget.item(0)
        rect = dialog.list_widget.visualItemRect(item)
        if rect.isNull() or rect.height() <= 0:
            self.skipTest("离屏平台未完成布局，跳过坐标点击用例")
        viewport = dialog.list_widget.viewport()
        for offset in (20, 8):  # 行中部 + 方框附近
            expected = item.checkState() != Qt.Checked
            QTest.mouseClick(
                viewport, Qt.LeftButton, Qt.NoModifier,
                QPoint(rect.left() + offset, rect.center().y()),
            )
            dialog._last_click_at = 0.0
            self.assertEqual(
                item.checkState() == Qt.Checked, expected,
                f"offset={offset} 时点击未按预期翻转一次",
            )
        dialog.close()

    def test_delegate_paints_checked_row_blue(self):
        """勾选行的库名用主色蓝，未勾选用深灰。"""
        from ui.database_multi_select import (
            _CHECKED_TEXT_COLOR, _NORMAL_TEXT_COLOR, _CheckableItemDelegate,
        )

        self.assertIsInstance(
            self.dialog.list_widget.itemDelegate(), _CheckableItemDelegate
        )
        self.assertEqual(_CHECKED_TEXT_COLOR.lower(), "#1890ff")
        self.assertEqual(_NORMAL_TEXT_COLOR.lower(), "#333333")

    def test_is_checked_matches_real_check_state(self):
        """自绘时判断勾选态必须与 item.checkState() 一致。

        回归点：PySide6 的 index.data(Qt.CheckStateRole) 返回 int，
        而 Qt.CheckState 不是 IntEnum（int(Qt.Checked) 会抛 TypeError），
        一度导致自绘永远按“未勾选”画，勾了也不变蓝。
        """
        from ui.database_multi_select import _is_checked

        view = self.dialog.list_widget
        for i in range(view.count()):
            item = view.item(i)
            self.assertEqual(
                _is_checked(view.indexFromItem(item)),
                item.checkState() == Qt.Checked,
                f"{item.text()} 的勾选判定与 checkState() 不一致",
            )

    def test_space_key_toggles_current_row(self):
        """键盘空格仍可切换勾选（自绘 delegate 关掉了默认事件处理）。"""
        dialog = self.dialog
        dialog.show()
        self.app.processEvents()
        view = dialog.list_widget
        view.setFocus()
        view.setCurrentRow(3)  # delta，初始未选中
        item = view.item(3)
        QTest.keyClick(view, Qt.Key_Space)
        self.assertEqual(item.checkState(), Qt.Checked)
        QTest.keyClick(view, Qt.Key_Space)
        self.assertEqual(item.checkState(), Qt.Unchecked)
        dialog.close()

    def test_count_label_updates(self):
        self.assertEqual(self.dialog.count_label.text(), "已选 1 / 4")
        self.dialog._select_all_visible()
        self.assertEqual(self.dialog.count_label.text(), "已选 4 / 4")


if __name__ == "__main__":
    unittest.main()
