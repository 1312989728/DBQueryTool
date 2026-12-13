"""Headless tests for SQL editor comment toggling (Ctrl+/)."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ui.sql_editor import SqlEditor


class SqlEditorCommentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.editor = SqlEditor()

    def _select_all(self):
        self.editor.selectAll()

    def _select(self, start: int, end: int):
        cursor = self.editor.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, cursor.MoveMode.KeepAnchor)
        self.editor.setTextCursor(cursor)

    def test_comment_current_line_without_selection(self):
        self.editor.setPlainText("SELECT 1;\nSELECT 2;")
        self.editor.moveCursor(self.editor.textCursor().MoveOperation.End)
        self.editor.toggle_comment()
        self.assertEqual(
            self.editor.toPlainText(), "SELECT 1;\n-- SELECT 2;"
        )
        self.editor.toggle_comment()
        self.assertEqual(
            self.editor.toPlainText(), "SELECT 1;\nSELECT 2;"
        )

    def test_comment_whole_block_keeps_selection(self):
        self.editor.setPlainText("SELECT a FROM t;\nWHERE b = 1;\n-- c\n\n  indented")
        self._select_all()
        self.editor.toggle_comment()
        self.assertEqual(
            self.editor.toPlainText(),
            "-- SELECT a FROM t;\n-- WHERE b = 1;\n-- -- c\n\n--   indented",
        )
        self.assertTrue(self.editor.textCursor().hasSelection())

    def test_uncomment_whole_block(self):
        self.editor.setPlainText("SELECT a FROM t;\nWHERE b = 1;\n-- c\n\n  indented")
        self._select_all()
        self.editor.toggle_comment()
        self.editor.toggle_comment()
        self.assertEqual(
            self.editor.toPlainText(),
            "SELECT a FROM t;\nWHERE b = 1;\n-- c\n\n  indented",
        )

    def test_mixed_block_comments_all_then_uncomments(self):
        self.editor.setPlainText("-- a\nb\nc")
        self._select_all()
        self.editor.toggle_comment()
        self.assertEqual(
            self.editor.toPlainText(), "-- -- a\n-- b\n-- c"
        )
        self.editor.toggle_comment()
        self.assertEqual(self.editor.toPlainText(), "-- a\nb\nc")

    def test_partial_selection_extends_to_full_lines(self):
        self.editor.setPlainText("line1\nline2\nline3")
        self._select(0, 11)  # 覆盖 line1 与 line2 开头
        self.editor.toggle_comment()
        self.assertEqual(
            self.editor.toPlainText(), "-- line1\n-- line2\nline3"
        )
        self.assertTrue(self.editor.textCursor().hasSelection())

    def test_selection_ending_at_line_start_excludes_empty_block(self):
        self.editor.setPlainText("aa\nbb\ncc")
        self._select(0, 3)  # 恰好选中 "aa\n"
        self.editor.toggle_comment()
        self.assertEqual(self.editor.toPlainText(), "-- aa\nbb\ncc")

    def test_fully_commented_block_uncomments(self):
        self.editor.setPlainText("-- a\n-- b")
        self._select_all()
        self.editor.toggle_comment()
        self.assertEqual(self.editor.toPlainText(), "a\nb")

    def test_empty_document_is_noop(self):
        self.editor.setPlainText("")
        self.editor.toggle_comment()
        self.assertEqual(self.editor.toPlainText(), "")


if __name__ == "__main__":
    unittest.main()
