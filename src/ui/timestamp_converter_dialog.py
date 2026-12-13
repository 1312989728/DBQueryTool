from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from core.timestamp_sql import get_timestamp_query_options
from core.time_conversion import local_time_to_timestamp, timestamp_to_local_time


class TimestampConverterDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("时间戳转换")
        self.setMinimumWidth(560)
        self._settings = QSettings("DBQueryTool", "DB Query Tool")
        options = get_timestamp_query_options(self._settings)

        root = QVBoxLayout(self)
        root.addWidget(
            QLabel("支持 Unix 秒/毫秒时间戳及 IANA 时区（如 Asia/Shanghai）。")
        )
        time_form = QFormLayout()
        self.time_input = QLineEdit()
        self.time_input.setPlaceholderText(
            "例如 2026-12-12 19:30:00 或带时区的 ISO 8601"
        )
        time_form.addRow("日期时间", self.time_input)
        convert_time_button = QPushButton("转为时间戳")
        convert_time_button.clicked.connect(self._convert_time)
        time_form.addRow("", convert_time_button)
        self.timestamp_output = QLineEdit()
        self.timestamp_output.setReadOnly(True)
        time_form.addRow("秒 / 毫秒", self.timestamp_output)
        root.addLayout(time_form)

        stamp_form = QFormLayout()
        self.timestamp_input = QLineEdit()
        self.timestamp_input.setPlaceholderText(
            "例如 1797075000 或 1797075000000"
        )
        stamp_form.addRow("Unix 时间戳", self.timestamp_input)
        self.timestamp_unit_combo = QComboBox()
        self.timestamp_unit_combo.addItem("自动识别", "auto")
        self.timestamp_unit_combo.addItem("秒", "seconds")
        self.timestamp_unit_combo.addItem("毫秒", "milliseconds")
        stamp_form.addRow("输入单位", self.timestamp_unit_combo)
        convert_timestamp_button = QPushButton("转为日期时间")
        convert_timestamp_button.clicked.connect(self._convert_timestamp)
        stamp_form.addRow("", convert_timestamp_button)
        self.time_output = QLineEdit()
        self.time_output.setReadOnly(True)
        stamp_form.addRow("日期时间", self.time_output)
        root.addLayout(stamp_form)

        settings_group = QGroupBox("查询自动转换")
        settings_form = QFormLayout(settings_group)
        self.query_conversion_checkbox = QCheckBox(
            "执行 SELECT 前自动转换严格匹配的时间字面量"
        )
        self.query_conversion_checkbox.setChecked(options["enabled"])
        settings_form.addRow("启用", self.query_conversion_checkbox)

        self.direction_combo = QComboBox()
        self.direction_combo.addItem(
            "日期时间 → Unix 时间戳", "datetime_to_timestamp"
        )
        self.direction_combo.addItem(
            "Unix 时间戳 → 日期时间", "timestamp_to_datetime"
        )
        direction_index = self.direction_combo.findData(options["direction"])
        self.direction_combo.setCurrentIndex(max(0, direction_index))
        settings_form.addRow("转换方向", self.direction_combo)

        self.precision_combo = QComboBox()
        self.precision_combo.addItem("秒", "seconds")
        self.precision_combo.addItem("毫秒", "milliseconds")
        precision_index = self.precision_combo.findData(options["precision"])
        self.precision_combo.setCurrentIndex(max(0, precision_index))
        settings_form.addRow("输出精度", self.precision_combo)

        self.timezone_input = QLineEdit(options["timezone"])
        self.timezone_input.setPlaceholderText("local、UTC 或 Asia/Shanghai")
        settings_form.addRow("时区", self.timezone_input)
        warning = QLabel(
            "默认关闭。启用后会转换 SQL 中匹配格式的时间字面量；"
            "10/13 位数字也可能是业务编号。"
        )
        warning.setWordWrap(True)
        settings_form.addRow("说明", warning)
        root.addWidget(settings_group)

        controls = QHBoxLayout()
        controls.addStretch()
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.accept)
        controls.addWidget(close_button)
        root.addLayout(controls)

        self.query_conversion_checkbox.toggled.connect(self._save_settings)
        self.direction_combo.currentIndexChanged.connect(self._save_settings)
        self.precision_combo.currentIndexChanged.connect(self._save_settings)
        self.timezone_input.editingFinished.connect(self._save_settings)

    def _save_settings(self, *_):
        self._settings.setValue(
            "timestamp_conversion/enabled",
            self.query_conversion_checkbox.isChecked(),
        )
        self._settings.setValue(
            "timestamp_conversion/direction", self.direction_combo.currentData()
        )
        self._settings.setValue(
            "timestamp_conversion/precision", self.precision_combo.currentData()
        )
        timezone_name = self.timezone_input.text().strip() or "local"
        self._settings.setValue("timestamp_conversion/timezone", timezone_name)
        self._settings.sync()

    def _convert_time(self):
        try:
            seconds, milliseconds = local_time_to_timestamp(
                self.time_input.text(), self.timezone_input.text()
            )
        except ValueError as exc:
            QMessageBox.warning(self, "无法转换", str(exc))
            return
        self.timestamp_output.setText(f"{seconds} / {milliseconds}")

    def _convert_timestamp(self):
        try:
            converted = timestamp_to_local_time(
                self.timestamp_input.text(), self.timezone_input.text(),
                self.timestamp_unit_combo.currentData(),
            )
        except ValueError as exc:
            QMessageBox.warning(self, "无法转换", str(exc))
            return
        self.time_output.setText(converted)
