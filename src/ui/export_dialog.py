"""查询结果导出弹框。"""

from datetime import datetime
from itertools import islice
from pathlib import Path

from core.result_export import (
    atomic_write, iter_transformed_rows, portable_export_value as _portable_export_value,
    safe_filename, transform_rows, write_csv, write_excel, write_excel_file,
)

from PySide6.QtCore import QStandardPaths, Qt, Signal, QThread, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


_MAX_TRANSPOSE_ROWS = 10000
_MAX_CLIPBOARD_ROWS = 10000


def desktop_directory() -> Path:
    """返回系统桌面目录；桌面不可用时回退到当前用户主目录。"""
    candidates = []
    qt_desktop = QStandardPaths.writableLocation(QStandardPaths.DesktopLocation)
    if qt_desktop:
        candidates.append(Path(qt_desktop))
    candidates.append(Path.home() / "Desktop")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return Path.home()


class ExportDialog(QDialog):
    """配置、预览并导出当前查询结果。"""

    exported = Signal(str, int)
    copied = Signal(int)

    def __init__(
        self,
        columns: list,
        rows: list | None,
        database: str,
        table: str = "查询",
        row_source=None,
        row_count: int | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._columns = list(columns)
        self._rows = list(rows or [])
        self._row_source = row_source
        self._row_count = (
            len(self._rows) if row_count is None else int(row_count)
        )
        self._database = database or "数据库"
        self._table = table or "查询"
        self._last_exported_path: Path | None = None
        self._export_worker = None
        self._close_after_export = False

        self.setObjectName("exportDialog")
        self.setWindowTitle("导出数据")
        self.resize(1080, 620)
        self.setMinimumSize(840, 500)

        self._setup_ui()
        self._set_default_path()
        self._refresh_preview()

    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 14)
        root.setSpacing(12)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setObjectName("exportSplitter")
        splitter.setHandleWidth(1)
        self.settings_panel = self._create_settings_panel()
        splitter.addWidget(self.settings_panel)
        splitter.addWidget(self._create_preview_panel())
        splitter.setSizes([390, 650])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch()

        self.export_btn = QPushButton("导出到文件")
        self.export_btn.setObjectName("btnExportPrimary")
        self.export_btn.clicked.connect(self._export_to_file)
        buttons.addWidget(self.export_btn)
        self.export_status = QLabel("")
        buttons.addWidget(self.export_status)

        self.open_folder_btn = QPushButton("打开所在文件夹")
        self.open_folder_btn.setEnabled(False)
        self.open_folder_btn.clicked.connect(self._open_export_folder)
        buttons.addWidget(self.open_folder_btn)

        self.open_file_btn = QPushButton("打开导出文件")
        self.open_file_btn.setEnabled(False)
        self.open_file_btn.clicked.connect(self._open_exported_file)
        buttons.addWidget(self.open_file_btn)

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)

        self.copy_btn = QPushButton("复制到剪贴板")
        self.copy_btn.clicked.connect(self._copy_to_clipboard)
        buttons.addWidget(self.copy_btn)
        root.addLayout(buttons)

    def _create_settings_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("exportSettingsPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 18, 16)
        layout.setSpacing(12)

        title = QLabel("导出配置")
        title.setObjectName("exportPanelTitle")
        layout.addWidget(title)

        layout.addWidget(QLabel("导出格式"))
        self.format_combo = QComboBox()
        self.format_combo.addItem("CSV (.csv)", "csv")
        self.format_combo.addItem("Excel 工作簿 (.xlsx)", "xlsx")
        self.format_combo.currentIndexChanged.connect(self._on_format_changed)
        layout.addWidget(self.format_combo)

        self.csv_options_widget = QWidget()
        csv_options = QVBoxLayout(self.csv_options_widget)
        csv_options.setContentsMargins(0, 0, 0, 0)
        csv_options.setSpacing(6)

        encoding_row = QHBoxLayout()
        encoding_row.addWidget(QLabel("CSV 编码"))
        self.csv_encoding_combo = QComboBox()
        self.csv_encoding_combo.addItem("UTF-8 with BOM（Excel 推荐）", "utf-8-sig")
        self.csv_encoding_combo.addItem("UTF-8", "utf-8")
        self.csv_encoding_combo.addItem("GB18030（兼容旧版 Excel）", "gb18030")
        self.csv_encoding_combo.currentIndexChanged.connect(self._update_csv_options_hint)
        encoding_row.addWidget(self.csv_encoding_combo, 1)
        csv_options.addLayout(encoding_row)

        delimiter_row = QHBoxLayout()
        delimiter_row.addWidget(QLabel("CSV 分隔符"))
        self.csv_delimiter_combo = QComboBox()
        self.csv_delimiter_combo.addItem("逗号 (,)", ",")
        self.csv_delimiter_combo.addItem("制表符 (Tab)", "\t")
        self.csv_delimiter_combo.addItem("分号 (;)", ";")
        self.csv_delimiter_combo.currentIndexChanged.connect(self._update_csv_options_hint)
        delimiter_row.addWidget(self.csv_delimiter_combo, 1)
        csv_options.addLayout(delimiter_row)

        self.csv_options_hint = QLabel()
        self.csv_options_hint.setObjectName("exportCsvOptionsHint")
        self.csv_options_hint.setWordWrap(True)
        csv_options.addWidget(self.csv_options_hint)
        layout.addWidget(self.csv_options_widget)
        self._update_csv_options_hint()

        self.transpose_check = QCheckBox("转置")
        self.transpose_check.setChecked(False)
        self.transpose_check.toggled.connect(self._refresh_preview)
        layout.addWidget(self.transpose_check)

        self.row_titles_check = QCheckBox("添加行标题")
        self.row_titles_check.setChecked(True)
        self.row_titles_check.toggled.connect(self._refresh_preview)
        layout.addWidget(self.row_titles_check)

        self.column_titles_check = QCheckBox("添加列标题")
        self.column_titles_check.setChecked(False)
        self.column_titles_check.toggled.connect(self._refresh_preview)
        layout.addWidget(self.column_titles_check)

        layout.addSpacing(10)
        layout.addWidget(QLabel("输出文件"))
        path_row = QHBoxLayout()
        path_row.setSpacing(6)
        self.path_edit = QLineEdit()
        self.path_edit.setObjectName("exportPathEdit")
        self.path_edit.textChanged.connect(self._on_path_changed)
        path_row.addWidget(self.path_edit, 1)

        browse_btn = QPushButton()
        browse_btn.setIcon(self.style().standardIcon(QStyle.SP_DirOpenIcon))
        browse_btn.setObjectName("btnExportBrowse")
        browse_btn.setFixedSize(34, 32)
        browse_btn.setToolTip("选择保存位置和文件名")
        browse_btn.clicked.connect(self._browse_output)
        path_row.addWidget(browse_btn)
        layout.addLayout(path_row)

        self.path_hint = QLabel()
        self.path_hint.setObjectName("exportPathHint")
        self.path_hint.setWordWrap(True)
        self.path_hint.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.path_hint)

        layout.addStretch()
        return panel

    def _create_preview_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("exportPreviewPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 16, 16, 16)
        layout.setSpacing(10)

        title = QLabel("导出预览（显示前 10 行）")
        title.setObjectName("exportPanelTitle")
        layout.addWidget(title)

        self.preview_table = QTableWidget()
        self.preview_table.setObjectName("exportPreviewTable")
        self.preview_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.preview_table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.preview_table.setSelectionBehavior(QTableWidget.SelectItems)
        self.preview_table.verticalHeader().setVisible(False)
        self.preview_table.horizontalHeader().setVisible(False)
        self.preview_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.Interactive
        )
        self.preview_table.setAlternatingRowColors(True)
        self.preview_table.setFont(QFont("Consolas", 10))
        self.preview_table.setHorizontalScrollMode(QTableWidget.ScrollPerPixel)
        layout.addWidget(self.preview_table, 1)
        return panel

    def _default_stem(self) -> str:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return safe_filename(f"{self._database}-{self._table}-{timestamp}")

    def _set_default_path(self):
        suffix = self.format_combo.currentData()
        path = desktop_directory() / f"{self._default_stem()}.{suffix}"
        self.path_edit.setText(str(path.resolve()))

    def _on_path_changed(self, path: str):
        self.path_hint.setText(path)
        self.path_edit.setToolTip(path)

    def _on_format_changed(self):
        suffix = "." + self.format_combo.currentData()
        current_text = self.path_edit.text().strip()
        if current_text:
            self.path_edit.setText(str(Path(current_text).with_suffix(suffix)))
        else:
            self._set_default_path()
        self.csv_options_widget.setVisible(self.format_combo.currentData() == "csv")
        self._refresh_preview()

    def _update_csv_options_hint(self):
        encoding = self.csv_encoding_combo.currentText()
        delimiter = self.csv_delimiter_combo.currentText()
        self.csv_options_hint.setText(
            f"当前设置：{encoding}；{delimiter}。设置会在导出时生效。"
        )

    def _browse_output(self):
        fmt = self.format_combo.currentData()
        file_filter = (
            "CSV 文件 (*.csv)" if fmt == "csv" else "Excel 文件 (*.xlsx)"
        )
        path, _ = QFileDialog.getSaveFileName(
            self, "选择输出文件", self.path_edit.text(), file_filter
        )
        if path:
            suffix = "." + fmt
            selected = Path(path)
            if selected.suffix.lower() != suffix:
                selected = selected.with_suffix(suffix)
            self.path_edit.setText(str(selected))

    def transformed_rows(self) -> list[list]:
        return list(self._iter_transformed_rows())

    def _iter_source_rows(self):
        if self._row_source is not None:
            yield from self._row_source()
            return
        yield from self._rows

    def _iter_transformed_rows(self):
        return iter_transformed_rows(
            self._columns, self._iter_source_rows(), self.transpose_check.isChecked(),
            self._include_header_row(), self._include_index_column(),
        )

    def _preview_rows(self) -> list[list]:
        """只构造预览所需数据；非转置模式避免复制整个结果集。"""
        if self.transpose_check.isChecked():
            preview_source = list(islice(self._iter_source_rows(), 100))
            return transform_rows(
                self._columns,
                preview_source,
                transpose=True,
                include_column_titles=self._include_header_row(),
                include_row_titles=self._include_index_column(),
            )[:10]
        header_count = 1 if self._include_header_row() else 0
        source_limit = max(10 - header_count, 0)
        return transform_rows(
            self._columns,
            list(islice(self._iter_source_rows(), source_limit)),
            transpose=False,
            include_column_titles=self._include_header_row(),
            include_row_titles=self._include_index_column(),
        )[:10]

    def _refresh_preview(self):
        rows = self._preview_rows()
        column_count = max((len(row) for row in rows), default=0)
        self.preview_table.clearContents()
        self.preview_table.setRowCount(len(rows))
        self.preview_table.setColumnCount(column_count)
        header_rows = 1 if self._include_header_row() else 0
        header_columns = self._header_column_count()
        for row_index, row in enumerate(rows):
            for column_index, value in enumerate(row):
                item = QTableWidgetItem("" if value is None else str(_portable_export_value(value)))
                if row_index < header_rows or column_index < header_columns:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.preview_table.setItem(row_index, column_index, item)
        self.preview_table.resizeColumnsToContents()
        for column_index in range(column_count):
            self.preview_table.setColumnWidth(
                column_index,
                min(self.preview_table.columnWidth(column_index), 260),
            )

    def _validated_path(self) -> Path | None:
        raw_path = self.path_edit.text().strip()
        if not raw_path:
            QMessageBox.warning(self, "导出失败", "请选择输出文件")
            return None

        expected_suffix = "." + self.format_combo.currentData()
        path = Path(raw_path)
        if path.suffix.lower() != expected_suffix:
            path = path.with_suffix(expected_suffix)
        path = path.with_name(f"{safe_filename(path.stem)}{expected_suffix}")
        self.path_edit.setText(str(path))

        if not path.parent.is_dir():
            QMessageBox.warning(self, "导出失败", "输出目录不存在")
            return None
        if path.exists():
            reply = QMessageBox.question(
                self,
                "覆盖文件",
                f"文件已存在，是否覆盖？\n{path}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return None
        return path

    def _export_to_file(self):
        if self._export_worker is not None:
            return
        path = self._validated_path()
        if path is None:
            return
        if (
            self.transpose_check.isChecked()
            and self._row_count > _MAX_TRANSPOSE_ROWS
        ):
            QMessageBox.warning(
                self,
                "无法转置",
                f"当前结果有 {self._row_count:,} 行，转置会生成过多列并耗尽内存。"
                f"请将结果缩小到 {_MAX_TRANSPOSE_ROWS:,} 行以内，或取消转置后导出。",
            )
            return
        source = self._row_source
        memory_rows = self._rows
        worker = _ExportWorker(
            path, self.format_combo.currentData(), list(self._columns),
            source if source is not None else lambda: iter(memory_rows),
            self.transpose_check.isChecked(), self._include_header_row(),
            self._include_index_column(), self.csv_encoding_combo.currentData(),
            self.csv_delimiter_combo.currentData(), self,
        )
        self._export_worker = worker
        self.export_btn.setEnabled(False)
        self.copy_btn.setEnabled(False)
        self.settings_panel.setEnabled(False)
        self.export_status.setText("正在导出…")
        worker.finished.connect(self._on_export_finished)
        worker.start()

    def _on_export_finished(self):
        worker = self._export_worker
        if worker is None:
            return
        self._export_worker = None
        worker.deleteLater()
        self.export_btn.setEnabled(True)
        self.copy_btn.setEnabled(True)
        self.settings_panel.setEnabled(True)
        if self._close_after_export:
            self._close_after_export = False
            self.reject()
            return
        if isinstance(worker.error, _ExportCancelled):
            self.export_status.setText("导出已取消")
            return
        if isinstance(worker.error, ImportError):
            self.export_status.setText("导出失败")
            QMessageBox.warning(
                self,
                "缺少依赖",
                "导出 Excel 需要 openpyxl>=3.1.0，请先安装项目依赖。",
            )
            return
        if worker.error is not None:
            self.export_status.setText("导出失败")
            QMessageBox.critical(self, "导出失败", f"未修改原文件。\n\n{worker.error}")
            return
        self.export_status.setText("导出完成")
        resolved_path = worker.path.resolve()
        self._last_exported_path = resolved_path
        self.open_folder_btn.setEnabled(True)
        self.open_file_btn.setEnabled(True)
        self.exported.emit(str(resolved_path), self._row_count)
        QMessageBox.information(
            self,
            "导出成功",
            f"已成功导出 {self._row_count:,} 行数据。\n\n保存位置：\n{resolved_path}\n\n"
            "可直接使用下方按钮打开文件或所在文件夹。",
        )

    def reject(self):
        if self._export_worker is not None:
            self._close_after_export = True
            self._export_worker.requestInterruption()
            self.export_status.setText("正在取消导出…")
            return
        super().reject()

    def closeEvent(self, event):
        if self._export_worker is not None:
            self.reject()
            event.ignore()
            return
        super().closeEvent(event)

    def _open_export_folder(self):
        """使用系统文件管理器打开最近一次导出所在目录。"""
        path = self._last_exported_path
        if path is None or not path.is_file():
            QMessageBox.warning(self, "无法打开", "导出文件不存在或已被移动。")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
            QMessageBox.warning(self, "无法打开", "系统文件管理器无法打开该目录。")

    def _open_exported_file(self):
        """使用系统默认程序打开最近一次导出的文件。"""
        path = self._last_exported_path
        if path is None or not path.is_file():
            QMessageBox.warning(self, "无法打开", "导出文件不存在或已被移动。")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, "无法打开", "系统没有可用于打开此文件的默认程序。")

    def _include_header_row(self) -> bool:
        """界面“行标题”表示位于数据上方的字段标题行。"""
        return self.row_titles_check.isChecked()

    def _include_index_column(self) -> bool:
        """界面“列标题”表示位于数据左侧的序号标题列。"""
        return self.column_titles_check.isChecked()

    def _header_column_count(self) -> int:
        count = 1 if self._include_index_column() else 0
        if self.transpose_check.isChecked():
            count += 1
        return count

    _atomic_write = staticmethod(atomic_write)
    _write_csv = staticmethod(write_csv)
    _write_excel = staticmethod(write_excel)
    _write_excel_file = staticmethod(write_excel_file)

    def _copy_to_clipboard(self):
        if self._export_worker is not None:
            return
        if self._row_count > _MAX_CLIPBOARD_ROWS:
            QMessageBox.warning(
                self,
                "数据量过大",
                f"当前结果有 {self._row_count:,} 行。为避免应用内存耗尽，"
                f"剪贴板复制最多支持 {_MAX_CLIPBOARD_ROWS:,} 行，请改用导出到文件。",
            )
            return
        rows = self.transformed_rows()
        text = "\n".join(
            "\t".join("" if value is None else str(_portable_export_value(value)) for value in row)
            for row in rows
        )
        QApplication.clipboard().setText(text)
        self.copied.emit(self._row_count)
        QMessageBox.information(
            self, "复制完成", f"已复制当前结果的 {self._row_count} 行数据"
        )


class _ExportCancelled(Exception):
    pass


class _ExportWorker(QThread):
    def __init__(
        self, path, format_name, columns, source, transpose, header, index,
        encoding, delimiter, parent=None,
    ):
        super().__init__(parent)
        self.path = path
        self.error = None
        self._format = format_name
        self._columns = columns
        self._source = source
        self._transpose = transpose
        self._header = header
        self._index = index
        self._encoding = encoding
        self._delimiter = delimiter

    def _check_cancelled(self):
        if self.isInterruptionRequested():
            raise _ExportCancelled()

    def _source_rows(self):
        self._check_cancelled()
        for row in self._source():
            self._check_cancelled()
            yield row

    def _output_rows(self):
        return iter_transformed_rows(
            self._columns, self._source_rows(), self._transpose, self._header, self._index,
        )

    def run(self):
        try:
            if self._format == "csv":
                write_csv(
                    self.path, self._output_rows(), self._encoding, self._delimiter,
                    check_cancelled=self._check_cancelled,
                )
            else:
                write_excel(
                    self.path, self._output_rows(), int(self._header),
                    int(self._index) + int(self._transpose),
                    check_cancelled=self._check_cancelled,
                )
        except Exception as exc:
            self.error = exc
