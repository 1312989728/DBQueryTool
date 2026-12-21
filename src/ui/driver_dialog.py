from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QHeaderView, QHBoxLayout, QLabel,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from config.app_settings import (
    BASE_DIR, DB_TYPE_LABELS, DM_DOWNLOAD_URL, ORACLE_INSTANT_CLIENT_DOWNLOAD_URL,
    SQLSERVER_ODBC_DOWNLOAD_URL,
)
from core.driver_status import inspect_driver


class DriverDialog(QDialog):
    urls = {"sqlserver": SQLSERVER_ODBC_DOWNLOAD_URL, "oracle": ORACLE_INSTANT_CLIENT_DOWNLOAD_URL,
            "dm": DM_DOWNLOAD_URL}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("驱动管理器")
        self.resize(720, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        layout.addWidget(QLabel("本机驱动检查   ·   选择数据库查看驱动位置和配置方法。检测不会连接数据库。"))
        self.table = QTableWidget(len(DB_TYPE_LABELS), 3)
        self.table.setHorizontalHeaderLabels(["数据库", "驱动与版本", "本机状态"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(35)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 135)
        self.table.setColumnWidth(2, 110)
        self.table.setMinimumHeight(218)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table, 2)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.download = QPushButton("官方下载页")
        self.download.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.urls[self.selected])))
        actions.addWidget(self.download)
        self.driver_dir = Path(BASE_DIR) / "drivers"
        folder = QPushButton("打开驱动目录")
        folder.clicked.connect(self.open_directory)
        actions.addWidget(folder)
        copy = QPushButton("复制报告")
        copy.clicked.connect(self.copy_report)
        actions.addWidget(copy)
        actions.addStretch()
        refresh = QPushButton("重新检测")
        refresh.clicked.connect(self.refresh)
        actions.addWidget(refresh)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        close.setDefault(True)
        actions.addWidget(close)
        self.table.itemSelectionChanged.connect(self.show_details)
        self.refresh()

    def open_directory(self):
        directory = self.driver_dir / {"sqlserver": "SQLServer", "oracle": "Oracle"}.get(self.selected, "")
        if not directory.is_dir():
            directory = self.driver_dir if self.driver_dir.is_dir() else Path(BASE_DIR)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def refresh(self):
        self.statuses = {key: inspect_driver(key) for key in DB_TYPE_LABELS}
        for row, (key, status) in enumerate(self.statuses.items()):
            self.table.setItem(row, 0, QTableWidgetItem(DB_TYPE_LABELS[key]))
            self.table.setItem(row, 1, QTableWidgetItem(status.name))
            state = QTableWidgetItem("已就绪" if status.available else "需处理")
            state.setForeground(QColor("#14795c" if status.available else "#b54708"))
            self.table.setItem(row, 2, state)
        if self.table.currentRow() < 0:
            self.table.selectRow(next((index for index, status in enumerate(self.statuses.values())
                                       if not status.available), 0))
        self.show_details()

    def show_details(self):
        self.selected = tuple(self.statuses)[max(0, self.table.currentRow())]
        status = self.statuses[self.selected]
        self.download.setEnabled(self.selected in self.urls)
        detail = status.detail
        if self.selected == "sqlserver" and (self.driver_dir / "SQLServer/msodbcsql.msi").is_file():
            detail += "\n点击“打开驱动目录”，可手动安装微软离线包 msodbcsql.msi。"
        self.details.setPlainText(f"{status.location}\n\n{detail}")

    def copy_report(self):
        QApplication.clipboard().setText("\n\n".join(
            f"{DB_TYPE_LABELS[key]} · {status.name} · {'已就绪' if status.available else '需处理'}\n"
            f"{status.location}\n{status.detail}" for key, status in self.statuses.items()
        ))
