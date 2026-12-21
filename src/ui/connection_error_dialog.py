"""数据库连接失败的统一提示与官方驱动下载入口。"""

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox

from config.app_settings import (
    DM_DOWNLOAD_URL,
    ORACLE_INSTANT_CLIENT_DOWNLOAD_URL,
    SQLSERVER_ODBC_DOWNLOAD_URL,
)
from core.connection_manager import ConnectionManager
from models.connection_config import ConnectionConfig


def show_connection_failure(
    parent, config: ConnectionConfig, message: str
) -> None:
    """展示连接错误；SQL Server 缺驱动时提供微软官方入口。"""
    if config.db_type == "dm":
        available, info = ConnectionManager.get_dm_driver_status()
        if available:
            QMessageBox.warning(parent, "连接失败", message)
            return
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("缺少达梦驱动")
        box.setText("未检测到可用的达梦 Python 驱动 dmPython。")
        box.setInformativeText(
            f"{info}\n\n可执行 pip install dmPython 安装该驱动；"
            "使用打包版时请确认发布包中的达梦驱动文件完整。"
        )
        open_button = box.addButton(
            "打开达梦官方下载页", QMessageBox.AcceptRole
        )
        box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(open_button)
        box.exec()
        if box.clickedButton() is open_button:
            QDesktopServices.openUrl(QUrl(DM_DOWNLOAD_URL))
        return

    if config.db_type == "oracle" and any(
        marker in message
        for marker in (
            "DPY-3010", "DPI-1047", "Oracle Instant Client", "oci.dll"
        )
    ):
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("需要 Oracle Instant Client")
        box.setText("Oracle 旧版服务器需要使用 Thick 模式连接。")
        box.setInformativeText(
            f"{message}\n\n下载并解压 Instant Client 后，请在连接的"
            "“高级选项”中勾选 Thick 模式并选择解压目录。"
        )
        open_button = box.addButton(
            "打开 Oracle 官方下载页", QMessageBox.AcceptRole
        )
        box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(open_button)
        box.exec()
        if box.clickedButton() is open_button:
            QDesktopServices.openUrl(QUrl(ORACLE_INSTANT_CLIENT_DOWNLOAD_URL))
        return

    if config.db_type != "sqlserver":
        QMessageBox.warning(parent, "连接失败", message)
        return

    available, driver_or_error = ConnectionManager.get_sqlserver_driver_status(config.sqlserver_driver)
    if available:
        QMessageBox.warning(parent, "连接失败", message)
        return

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle("缺少 SQL Server 驱动")
    box.setText("未检测到可用的 SQL Server ODBC 驱动。")
    box.setInformativeText(
        f"{driver_or_error}\n\n可打开微软官方下载页安装驱动，"
        "安装完成后返回程序重新测试连接。"
    )
    open_button = box.addButton("打开官方下载页", QMessageBox.AcceptRole)
    box.addButton("取消", QMessageBox.RejectRole)
    box.setDefaultButton(open_button)
    box.exec()
    if box.clickedButton() is open_button:
        QDesktopServices.openUrl(QUrl(SQLSERVER_ODBC_DOWNLOAD_URL))
