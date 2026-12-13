import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ui.tree_panel import _make_tree_icon


class TreeIconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def _pixels(icon):
        image = icon.pixmap(18, 18).toImage()
        return tuple(
            image.pixel(x, y)
            for y in range(image.height())
            for x in range(image.width())
        )

    def test_object_types_have_distinct_rendered_icons(self):
        table = _make_tree_icon("table")
        view = _make_tree_icon("view")
        database = _make_tree_icon("database")

        self.assertNotEqual(self._pixels(table), self._pixels(view))
        self.assertNotEqual(self._pixels(table), self._pixels(database))

    def test_connections_are_color_coded_by_database_type(self):
        mysql = _make_tree_icon("connection", "mysql")
        oracle = _make_tree_icon("connection", "oracle")

        self.assertNotEqual(self._pixels(mysql), self._pixels(oracle))

    def test_icons_are_cached_case_insensitively(self):
        self.assertIs(
            _make_tree_icon("connection", "MySQL"),
            _make_tree_icon("connection", "mysql"),
        )


if __name__ == "__main__":
    unittest.main()
