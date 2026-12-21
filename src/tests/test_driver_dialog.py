import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QWidget

from core.connection_manager import (
    _build_sqlserver_connection_string, _ensure_oracle_client_mode,
    _format_connection_error, ConnectionManager,
)
from core.driver_status import missing_dm_files
from models.connection_config import ConnectionConfig
from ui.connection_dialog import ConnectionDialog
from ui.driver_dialog import DriverDialog
from ui.main_window import ExitDialog
from ui.styles import MAIN_STYLE


class DriverTests(unittest.TestCase):
    def test_selected_driver_is_used_and_does_not_silently_fall_back(self):
        driver = "ODBC Driver 17 for SQL Server"
        newer = "ODBC Driver 18 for SQL Server"
        module = Mock()
        module.drivers.return_value = [driver, newer]
        config = ConnectionConfig.from_dict({"db_type": "sqlserver"})
        self.assertEqual(_build_sqlserver_connection_string(config, "", module)[1], newer)
        config.sqlserver_driver = driver
        restored = ConnectionConfig.from_dict(config.to_dict())
        self.assertEqual(_build_sqlserver_connection_string(restored, "", module)[1], driver)
        module.drivers.return_value = [newer]
        with self.assertRaisesRegex(RuntimeError, "指定的 64 位驱动不可用"):
            _build_sqlserver_connection_string(restored, "", module)

    def test_old_driver_is_not_reported_as_available(self):
        with patch("pyodbc.drivers", return_value=["SQL Server"]):
            self.assertFalse(ConnectionManager.get_sqlserver_driver_status()[0])

    def test_mysql_errors_keep_the_code_and_differentiate_causes(self):
        for code, hint in ((1045, "登录"), (2003, "网络"), (2059, "插件"), (2026, "TLS")):
            message = _format_connection_error(ConnectionConfig(), Exception(code, "original"))
            self.assertIn(hint, message)
            self.assertIn(str(code), message)

    def test_dm_check_matches_running_python(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            filename = f"dmPython.cp{sys.version_info.major}{sys.version_info.minor}-win_amd64.pyd"
            self.assertIn(filename, missing_dm_files(root))
            (root / filename).touch()
            self.assertNotIn(filename, missing_dm_files(root))
            self.assertIn("dmssl/ssleay32.dll", missing_dm_files(root))

    def test_oracle_different_loaded_client_requires_restart(self):
        module = Mock()
        module.is_thin_mode.return_value = False
        config = ConnectionConfig(oracle_thick_mode=True, oracle_client_dir="C:/Oracle/other")
        with patch("os.path.isdir", return_value=True), patch("os.path.isfile", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "重启"):
                _ensure_oracle_client_mode(module, config)


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.parent.setStyleSheet(MAIN_STYLE)
        self.addCleanup(self.parent.deleteLater)

    def test_missing_preference_survives_editing(self):
        config = ConnectionConfig(db_type="sqlserver", sqlserver_driver="Missing SQL Server")
        dialog = ConnectionDialog(self.parent, config=config)
        self.assertEqual(dialog._collect_config().sqlserver_driver, config.sqlserver_driver)
        dialog.driver_combo.setCurrentIndex(0)
        self.assertEqual(dialog._collect_config().sqlserver_driver, "")

    def test_driver_dialog_offline_refresh(self):
        with patch("pyodbc.drivers", return_value=["SQL Server"]) as installed:
            dialog = DriverDialog(self.parent)
            self.assertFalse(dialog.statuses["sqlserver"].available)
            installed.return_value = ["ODBC Driver 18 for SQL Server"]
            dialog.refresh()
            self.assertTrue(dialog.statuses["sqlserver"].available)
            self.assertEqual(len(dialog.statuses), 5)

    def test_exit_buttons_fit_and_are_distinct(self):
        for label, result in (("全部保存并退出", QDialog.Accepted), ("全部不保存退出", ExitDialog.DISCARD),
                              ("取消", QDialog.Rejected)):
            dialog = ExitDialog(self.parent, 12)
            dialog.setAttribute(Qt.WA_DontShowOnScreen)
            dialog.show()
            self.app.processEvents()
            button = next(item for item in dialog.findChildren(QPushButton) if item.text() == label)
            self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(label) + 34)
            self.assertTrue(dialog.rect().contains(button.geometry()))
            QTimer.singleShot(0, button.click)
            self.assertEqual(dialog.exec(), result)

    def test_exit_defaults_to_cancel(self):
        for key in (Qt.Key_Return, Qt.Key_Escape):
            dialog = ExitDialog(self.parent, 1)
            dialog.setAttribute(Qt.WA_DontShowOnScreen)
            QTimer.singleShot(0, lambda: QTest.keyClick(dialog, key))
            QTimer.singleShot(500, dialog.accept)
            self.assertEqual(dialog.exec(), QDialog.Rejected)
