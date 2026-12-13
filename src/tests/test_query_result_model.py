"""Tests for the lightweight query result model."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ui.query_result_model import QueryResultTableModel


class QueryResultTableModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = QueryResultTableModel()

    def test_presents_values_and_headers_without_materializing_items(self):
        self.model.set_result(
            ["name", "empty", "payload", "count"],
            [["Ada", None, b"abc", 7]],
        )

        self.assertEqual(self.model.rowCount(), 1)
        self.assertEqual(self.model.columnCount(), 4)
        self.assertEqual(
            [self.model.headerData(column, Qt.Orientation.Horizontal)
             for column in range(4)],
            ["name", "empty", "payload", "count"],
        )
        self.assertEqual(
            self.model.headerData(0, Qt.Orientation.Vertical), "1"
        )
        self.assertEqual(
            self.model.data(self.model.index(0, 0)), "Ada"
        )
        self.assertEqual(
            self.model.data(self.model.index(0, 1)), "(NULL)"
        )
        self.assertEqual(
            self.model.data(self.model.index(0, 2)), "<bytes:3>"
        )
        self.assertEqual(
            self.model.data(
                self.model.index(0, 2), Qt.ItemDataRole.UserRole
            ),
            b"abc",
        )
        self.assertEqual(
            self.model.data(self.model.index(0, 3)), "7"
        )

    def test_parent_indexes_and_out_of_range_sections_are_empty(self):
        self.model.set_result(["name"], [["Ada"]])
        parent = self.model.index(0, 0)

        self.assertEqual(self.model.rowCount(parent), 0)
        self.assertEqual(self.model.columnCount(parent), 0)
        self.assertIsNone(
            self.model.headerData(-1, Qt.Orientation.Horizontal)
        )
        self.assertIsNone(
            self.model.headerData(1, Qt.Orientation.Vertical)
        )
        self.assertIsNone(self.model.data(self.model.index(2, 0)))

    def test_ragged_result_rows_render_missing_values_as_null(self):
        self.model.set_result(["name", "age"], [["Ada"]])

        self.assertEqual(self.model.data(self.model.index(0, 1)), "(NULL)")
        self.assertFalse(
            self.model.flags(self.model.index(0, 1))
            & Qt.ItemFlag.ItemIsEditable
        )

    def test_only_configured_non_binary_values_can_be_edited(self):
        self.model.set_result(
            ["name", "nullable", "payload"],
            [["Ada", None, b"abc"]],
            editable_columns={0, 1, 2},
        )

        self.assertTrue(
            self.model.flags(self.model.index(0, 0))
            & Qt.ItemFlag.ItemIsEditable
        )
        self.assertTrue(
            self.model.flags(self.model.index(0, 1))
            & Qt.ItemFlag.ItemIsEditable
        )
        self.assertFalse(
            self.model.flags(self.model.index(0, 2))
            & Qt.ItemFlag.ItemIsEditable
        )
        self.model.set_editing_enabled(False)
        self.assertFalse(
            self.model.flags(self.model.index(0, 0))
            & Qt.ItemFlag.ItemIsEditable
        )

    def test_null_cell_can_be_edited_and_committed(self):
        self.model.set_result(["name"], [[None]], editable_columns={0})
        requested = []
        self.model.cell_edit_requested.connect(
            lambda row, column, text: requested.append((row, column, text))
        )
        index = self.model.index(0, 0)

        self.assertTrue(self.model.setData(index, "Ada"))
        self.assertEqual(requested, [(0, 0, "Ada")])
        self.assertIsNone(self.model.data(index, Qt.ItemDataRole.UserRole))
        self.assertTrue(self.model.commit_edit(0, 0, "Ada"))
        self.assertEqual(self.model.data(index), "Ada")
        self.assertEqual(self.model.data(index, Qt.ItemDataRole.UserRole), "Ada")

    def test_draft_emits_request_and_commit_updates_user_data(self):
        self.model.set_result(["count"], [[1]], editable_columns={0})
        requested = []
        changes = []
        self.model.cell_edit_requested.connect(
            lambda row, column, text: requested.append((row, column, text))
        )
        self.model.dataChanged.connect(
            lambda first, last, roles: changes.append((first.row(), first.column()))
        )
        index = self.model.index(0, 0)

        self.assertTrue(self.model.setData(index, "2"))
        self.assertEqual(requested, [(0, 0, "2")])
        self.assertEqual(self.model.data(index), "2")
        self.assertEqual(self.model.data(index, Qt.ItemDataRole.UserRole), 1)

        self.assertTrue(self.model.commit_edit(0, 0, 2))
        self.assertEqual(self.model.data(index), "2")
        self.assertEqual(self.model.data(index, Qt.ItemDataRole.UserRole), 2)
        self.assertEqual(changes, [(0, 0), (0, 0)])

    def test_rejected_draft_restores_value_and_invalid_commit_is_ignored(self):
        self.model.set_result(["name"], [["Ada"]], editable_columns={0})
        index = self.model.index(0, 0)

        self.assertTrue(self.model.setData(index, "Grace"))
        self.model.reject_edit(0, 0)

        self.assertEqual(self.model.data(index), "Ada")
        self.assertFalse(self.model.commit_edit(4, 0, "Grace"))
        self.assertEqual(self.model.data(index), "Ada")

    def test_reset_clears_drafts_and_supports_tuple_rows(self):
        self.model.set_result(["name"], [("Ada",)], editable_columns={0})
        index = self.model.index(0, 0)
        self.model.setData(index, "Grace")
        resets = []
        self.model.modelReset.connect(lambda: resets.append(True))

        self.model.set_result(["name"], [("Lin",)])

        self.assertEqual(resets, [True])
        self.assertEqual(self.model.data(self.model.index(0, 0)), "Lin")
        self.assertEqual(self.model._draft_values, {})
        self.assertFalse(
            self.model.flags(self.model.index(0, 0))
            & Qt.ItemFlag.ItemIsEditable
        )


if __name__ == "__main__":
    unittest.main()
