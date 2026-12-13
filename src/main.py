""" 数据库连接查询器 — 程序入口"""

import sys
import os
import ctypes
import logging

# 确保项目根目录在 sys.path 中，支持从任意位置启动
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt, QLockFile
from PySide6.QtGui import QIcon
from config.app_settings import APP_ICON_PATH, APP_VERSION, DATA_DIR
from core.logging_utils import (
    audit_event,
    configure_logging,
    install_exception_hooks,
)
from core.query_result_store import cleanup_stale_query_result_files

configure_logging()

from ui.main_window import MainWindow


def _set_windows_app_identity():
    """让 Windows 任务栏将程序识别为独立应用，而不是 Python 进程。"""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "DBQueryTool.Desktop.1"
        )
    except (AttributeError, OSError):
        # 某些精简 Windows 环境不提供该 API，不影响程序启动。
        pass


def main():
    logger = logging.getLogger(__name__)
    _set_windows_app_identity()

    # 高 DPI 支持
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    install_exception_hooks()
    app.setApplicationName("DB Query Tool")
    app.setOrganizationName("DBQueryTool")
    app.setApplicationVersion(APP_VERSION)
    if os.path.isfile(APP_ICON_PATH):
        app.setWindowIcon(QIcon(APP_ICON_PATH))

    try:
        instance_lock = QLockFile(os.path.join(DATA_DIR, ".instance.lock"))
        instance_lock.setStaleLockTime(30_000)
        if not instance_lock.tryLock(100):
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(None, "程序已运行", "DB Query Tool 已经在运行。")
            return 2
        removed_temp_files = cleanup_stale_query_result_files()
        if removed_temp_files:
            logger.info("已清理 %s 个遗留查询临时文件", removed_temp_files)
        window = MainWindow()
        window.show()
        audit_event("application_started", version=app.applicationVersion())
        exit_code = app.exec()
        audit_event("application_stopped", exit_code=exit_code)
        return exit_code
    except Exception:
        logger.critical("应用启动失败", exc_info=True)
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(None, "启动失败", "程序启动失败，详细信息已写入日志。")
        return 1


if __name__ == "__main__":
    sys.exit(main())
