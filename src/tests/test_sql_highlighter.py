"""Headless coverage for SQL syntax highlighting and editor-only behavior."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QTextCursor, QTextDocument
from PySide6.QtWidgets import QApplication

from ui.sql_editor import SqlEditor, SqlSyntaxHighlighter


class SqlHighlighterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._highlighters = []

    def _document(self, text):
        document = QTextDocument()
        highlighter = SqlSyntaxHighlighter(document)
        self._highlighters.append(highlighter)
        document.setPlainText(text)
        highlighter.rehighlight()
        document.markContentsDirty(0, document.characterCount())
        return document

    @staticmethod
    def _color_at(document, position):
        block = document.findBlock(position)
        offset = position - block.position()
        for item in block.layout().formats():
            if item.start <= offset < item.start + item.length:
                return item.format.foreground().color().name()
        return "#000000"

    def test_keywords_functions_and_table_context_are_blue(self):
        text = "SELECT COUNT(id) FROM sales.orders WHERE id = :order_id"
        document = self._document(text)
        self.assertEqual(self._color_at(document, text.index("SELECT")), "#005cc5")
        self.assertEqual(self._color_at(document, text.index("COUNT")), "#005cc5")
        self.assertEqual(self._color_at(document, text.index("sales.orders")), "#005cc5")

    def test_protected_spans_preserve_safe_styles(self):
        text = "SELECT 'FROM 42 :no ( )', `WHERE`, [JOIN], \"ORDER\", 42, :id, @name, ? -- SELECT 8"
        document = self._document(text)
        self.assertEqual(self._color_at(document, text.index("'FROM")), "#c41a16")
        self.assertEqual(self._color_at(document, text.index("`WHERE`")), "#795e26")
        self.assertEqual(self._color_at(document, text.index("[JOIN]")), "#795e26")
        self.assertEqual(self._color_at(document, text.index('\"ORDER\"')), "#795e26")
        self.assertEqual(self._color_at(document, text.index("42,")), "#6f42c1")
        self.assertEqual(self._color_at(document, text.index(":id")), "#a15c00")
        self.assertEqual(self._color_at(document, text.index("@name")), "#a15c00")
        self.assertEqual(self._color_at(document, text.index("? --")), "#a15c00")
        self.assertEqual(self._color_at(document, text.index("-- SELECT")), "#6a737d")

    def test_multiline_comments_are_carried_between_blocks(self):
        text = "SELECT 1\n/* FROM hidden\nJOIN hidden */\nFROM visible"
        document = self._document(text)
        self.assertEqual(self._color_at(document, text.index("hidden")), "#6a737d")
        self.assertEqual(self._color_at(document, text.rindex("hidden")), "#6a737d")
        self.assertEqual(self._color_at(document, text.index("visible")), "#005cc5")

    def test_token_boundaries_do_not_highlight_identifier_substrings(self):
        text = "SELECT fromage, countable, item42, :value FROM real_table"
        document = self._document(text)
        self.assertNotEqual(self._color_at(document, text.index("fromage")), "#005cc5")
        self.assertNotEqual(self._color_at(document, text.index("countable")), "#005cc5")
        self.assertNotEqual(self._color_at(document, text.index("42")), "#6f42c1")
        self.assertEqual(self._color_at(document, text.index("real_table")), "#005cc5")


class SqlEditorBehaviorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.editor = SqlEditor()

    def tearDown(self):
        self.editor.deleteLater()

    def test_gutter_expands_for_line_count_and_zoom_resets(self):
        initial_width = self.editor.line_number_area_width()
        self.editor.setPlainText("\n".join("line" for _ in range(100)))
        self.assertGreater(self.editor.line_number_area_width(), initial_width)
        initial_size = self.editor.font().pointSize()
        self.editor.zoom_in()
        self.assertGreater(self.editor.font().pointSize(), initial_size)
        self.editor.zoom_out()
        self.editor.reset_zoom()
        self.assertEqual(self.editor.font().pointSize(), 10)
        self.assertEqual(self.editor.viewportMargins().left(), self.editor.line_number_area_width())

    def test_bracket_matching_ignores_comments_and_literals(self):
        text = "SELECT (value) -- (ignored)\nWHERE name = '(ignored)'"
        self.editor.setPlainText(text)
        cursor = self.editor.textCursor()
        cursor.setPosition(text.index("(") + 1)
        self.editor.setTextCursor(cursor)
        self.assertEqual(self.editor._matching_bracket_positions(), (text.index("("), text.index(")")))
        cursor.setPosition(text.index("ignored)") + len("ignored)"))
        self.editor.setTextCursor(cursor)
        self.assertIsNone(self.editor._matching_bracket_positions())

    def test_current_line_and_bracket_selections_are_nonvisual_state(self):
        self.editor.setPlainText("SELECT (id)")
        cursor = self.editor.textCursor()
        cursor.setPosition(self.editor.toPlainText().index("(") + 1)
        self.editor.setTextCursor(cursor)
        self.editor._do_update_extra_selections()
        selections = self.editor.extraSelections()
        self.assertEqual(len(selections), 3)
        self.assertFalse(selections[0].cursor.hasSelection())
        self.assertTrue(selections[1].cursor.hasSelection())
        self.assertTrue(selections[2].cursor.hasSelection())


if __name__ == "__main__":
    unittest.main()
