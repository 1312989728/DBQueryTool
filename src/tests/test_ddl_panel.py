import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication
from ui.main_window import MainWindow


class DdlPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        with patch('ui.main_window.QSettings') as settings, patch('ui.main_window.TreeManager.load'), patch('ui.main_window.SavedQueryManager.load'):
            settings.return_value.value.return_value = 0
            self.window = MainWindow()
        self.addCleanup(self.window.close)
        self.window.show()
        self.window.btn_info_ddl.click()
        self.app.processEvents()

    def test_fit_long_table_name_and_restore_layout(self):
        window = self.window
        window.info_title_label.setText('very_long_table_name_' * 40)
        for width, expected in [(1366, 280), (1920, 360), (2560, 400), (1600, 320)]:
            window.resize(width, 720)
            self.app.processEvents()
            left, center, right = window.splitter.sizes()
            self.assertEqual(left, 320)
            self.assertAlmostEqual(right, expected, delta=2)
            self.assertGreater(center, 400)
        window.showMaximized()
        self.app.processEvents()
        window.showNormal()
        self.app.processEvents()
        self.assertAlmostEqual(window.right_panel.width(), 320, delta=2)

    def test_manual_preference_close_and_copy(self):
        window = self.window
        window.resize(1600, 800)
        window.splitter.moveSplitter(1250, 2)
        preferred = window.right_panel.width()
        window._settings.setValue.assert_called_with('layout/ddlWidth', preferred)
        window.btn_close_info.click()
        self.assertTrue(window.right_panel.isHidden())
        window.resize(1920, 800)
        window.btn_ddl_view.click()
        self.app.processEvents()
        self.assertEqual(window.right_panel.width(), preferred)
        self.assertFalse(hasattr(window, 'btn_save_ddl'))
        self.assertFalse(window.btn_copy_info.text())
        self.assertFalse(window.btn_copy_info.icon().isNull())
        window._current_ddl_text = 'CREATE TABLE demo(id INT);'
        with patch('ui.main_window.QApplication.clipboard') as clipboard:
            window.btn_copy_info.click()
            clipboard.return_value.setText.assert_called_once_with(window._current_ddl_text)
            self.assertTrue(window._copy_feedback.isActive())
