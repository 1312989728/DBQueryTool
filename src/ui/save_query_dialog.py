"""保存 SQL 查询弹框。"""

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)

from core.connection_manager import ConnectionManager


class _DatabaseWorker(QThread):
    finished_signal = Signal(object, object)

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self._config = config

    def run(self):
        ok, payload = ConnectionManager.list_databases(self._config)
        self.finished_signal.emit(ok, payload)


class SaveQueryDialog(QDialog):
    def __init__(
        self,
        connections: list,
        current_connection_id: str = "",
        current_database: str = "",
        query_name: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("saveQueryDialog")
        self.setWindowTitle("保存查询")
        self.setMinimumWidth(470)
        self._connections = list(connections)
        self._initial_connection_id = current_connection_id
        self._initial_database = current_database
        self._database_worker = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(form.labelAlignment())

        self.name_edit = QLineEdit(query_name)
        self.name_edit.setPlaceholderText("请输入查询名称")
        self.name_edit.selectAll()
        form.addRow("查询名称：", self.name_edit)

        self.location_label = QLabel()
        self.location_label.setObjectName("saveQueryLocation")
        self.location_label.setWordWrap(True)
        form.addRow("保存位置：", self.location_label)

        self.connection_combo = QComboBox()
        for entry in self._connections:
            conn_id, name, config = entry[:3]
            self.connection_combo.addItem(name, (conn_id, config))
        form.addRow("连接：", self.connection_combo)

        self.database_combo = QComboBox()
        form.addRow("数据库：", self.database_combo)
        root.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.button(QDialogButtonBox.Save).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.name_edit.textChanged.connect(self._update_location)
        self.connection_combo.currentIndexChanged.connect(
            self._on_connection_changed
        )
        self.database_combo.currentTextChanged.connect(self._update_location)

        # itemData 保存的是 (id, config)，需要手工定位连接 id。
        target_index = next(
            (
                index for index in range(self.connection_combo.count())
                if (self.connection_combo.itemData(index) or ("", None))[0]
                == current_connection_id
            ),
            0 if self.connection_combo.count() else -1,
        )
        if target_index >= 0:
            self.connection_combo.blockSignals(True)
            self.connection_combo.setCurrentIndex(target_index)
            self.connection_combo.blockSignals(False)
            self._on_connection_changed(target_index)
        self._update_location()
        self.name_edit.setFocus()

    def _on_connection_changed(self, index: int):
        data = self.connection_combo.itemData(index)
        if not data:
            self.database_combo.clear()
            self._update_location()
            return
        conn_id, config = data
        fallback = (
            self._initial_database
            if conn_id == self._initial_connection_id
            else getattr(config, "database", "")
        )
        self.database_combo.clear()
        if fallback:
            self.database_combo.addItem(fallback, fallback)
        self.database_combo.addItem("正在加载数据库…", "")
        self.database_combo.setEnabled(False)

        if self._database_worker is not None and self._database_worker.isRunning():
            try:
                self._database_worker.finished_signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        worker = _DatabaseWorker(config, self)
        self._database_worker = worker

        def _on_result(ok, payload):
            if self._database_worker is not worker:
                return
            self._database_worker = None
            current = fallback
            self.database_combo.blockSignals(True)
            self.database_combo.clear()
            names = list(payload) if ok else []
            if current and current not in names:
                names.insert(0, current)
            for database in names:
                self.database_combo.addItem(database, database)
            if current:
                selected = self.database_combo.findData(current)
                if selected >= 0:
                    self.database_combo.setCurrentIndex(selected)
            self.database_combo.setEnabled(True)
            self.database_combo.blockSignals(False)
            self._update_location()

        worker.finished_signal.connect(_on_result)
        worker.start()
        self._update_location()

    def _update_location(self):
        connection_name = self.connection_combo.currentText().strip() or "未选择连接"
        database = self.database_combo.currentData() or self._initial_database
        query_name = self.name_edit.text().strip() or "未命名查询"
        parts = [connection_name]
        if database:
            parts.append(str(database))
        parts.extend(["查询", query_name])
        self.location_label.setText(" / ".join(parts))

    def _validate_and_accept(self):
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "无法保存", "请输入查询名称")
            self.name_edit.setFocus()
            return
        if not self.connection_combo.currentData():
            QMessageBox.warning(self, "无法保存", "请选择连接")
            return
        if not self.database_combo.currentData():
            QMessageBox.warning(self, "无法保存", "请选择数据库")
            return
        self._stop_worker()
        self.accept()

    def values(self) -> tuple[str, str, str]:
        conn_id, _config = self.connection_combo.currentData()
        return (
            self.name_edit.text().strip(),
            conn_id,
            str(self.database_combo.currentData() or ""),
        )

    def reject(self):
        self._stop_worker()
        super().reject()

    def _stop_worker(self):
        if self._database_worker is not None and self._database_worker.isRunning():
            try:
                self._database_worker.finished_signal.disconnect()
            except (RuntimeError, TypeError):
                pass
            self._database_worker.quit()
            self._database_worker.wait(2000)
