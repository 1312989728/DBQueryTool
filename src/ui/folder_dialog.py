"""分组创建/重命名弹窗"""

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QMessageBox,
)
from PySide6.QtCore import Qt


class FolderDialog(QDialog):
    """新建或重命名分组对话框。"""

    def __init__(self, parent=None, title="新建分组", default_name="新建分组"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setFixedSize(380, 150)

        self._setup_ui(default_name)

    def _setup_ui(self, default_name: str):
        layout = QVBoxLayout(self)
        layout.setSpacing(16)
        layout.setContentsMargins(20, 20, 20, 20)

        # 名称输入
        name_layout = QVBoxLayout()
        lbl = QLabel("分组名称:")
        lbl.setStyleSheet("font-weight: bold;")
        name_layout.addWidget(lbl)

        self.name_edit = QLineEdit(default_name)
        self.name_edit.setPlaceholderText("请输入分组名称")
        self.name_edit.selectAll()
        self.name_edit.returnPressed.connect(self._on_ok)
        name_layout.addWidget(self.name_edit)
        layout.addLayout(name_layout)

        # 按钮
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(cancel_btn)

        ok_btn = QPushButton("确定")
        ok_btn.setObjectName("btnSave")
        ok_btn.setDefault(True)
        ok_btn.setAutoDefault(True)
        ok_btn.clicked.connect(self._on_ok)
        btn_layout.addWidget(ok_btn)

        layout.addLayout(btn_layout)

    def _on_ok(self):
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "分组名称不能为空！")
            return
        self.accept()

    def get_folder_name(self) -> str:
        """获取用户输入的分组名称。"""
        return self.name_edit.text().strip()
