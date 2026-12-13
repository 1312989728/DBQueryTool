import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from ui.main_window import MainWindow


class TabTitleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_tab_labels_are_short_auto_numbered_titles(self):
        window = MainWindow()
        try:
            self.assertEqual(window.tab_bar.tabText(0), "\u672a\u547d\u540d1")
            window._add_query_tab(tab_title="a long table or saved query name")
            self.assertEqual(window.tab_bar.tabText(1), "\u672a\u547d\u540d2")
            self.assertEqual(window.tab_bar.tabToolTip(1), "a long table or saved query name")
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
