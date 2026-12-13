from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor, QFont


class QueryResultTableModel(QAbstractTableModel):
    cell_edit_requested = Signal(int, int, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._columns = []
        self._rows = []
        self._editable_columns = set()
        self._editing_enabled = False
        self._draft_values = {}
        self._null_color = QColor(0xb0, 0xb0, 0xb0)
        self._null_font = QFont()
        self._null_font.setItalic(True)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._columns)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row_index = index.row()
        column_index = index.column()
        if (
            row_index < 0
            or column_index < 0
            or row_index >= len(self._rows)
            or column_index >= len(self._columns)
        ):
            return None
        row = self._rows[row_index]
        value = row[column_index] if column_index < len(row) else None
        if role == Qt.ItemDataRole.UserRole:
            return value
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return self._draft_values.get(
                (row_index, column_index), self._display_value(value)
            )
        if role == Qt.ItemDataRole.ForegroundRole and self._is_special_value(value):
            return self._null_color
        if role == Qt.ItemDataRole.FontRole and value is None:
            return self._null_font
        return None

    def headerData(
        self, section, orientation, role=Qt.ItemDataRole.DisplayRole
    ):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return (
                self._columns[section]
                if 0 <= section < len(self._columns)
                else None
            )
        return str(section + 1) if 0 <= section < len(self._rows) else None

    def flags(self, index):
        flags = super().flags(index)
        if not index.isValid() or not self._editing_enabled:
            return flags
        row_index = index.row()
        column_index = index.column()
        if (
            0 <= row_index < len(self._rows)
            and 0 <= column_index < len(self._columns)
            and column_index in self._editable_columns
            and column_index < len(self._rows[row_index])
            and not self._is_binary_value(self._rows[row_index][column_index])
        ):
            return flags | Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole or not self.flags(index) & Qt.ItemFlag.ItemIsEditable:
            return False
        row_index = index.row()
        column_index = index.column()
        original = self._rows[row_index][column_index]
        text = str(value)
        if text == self._display_value(original):
            return False
        self._draft_values[(row_index, column_index)] = text
        self.dataChanged.emit(
            index,
            index,
            [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole],
        )
        self.cell_edit_requested.emit(row_index, column_index, text)
        return True

    def set_result(self, columns, rows, editable_columns=()):
        self.beginResetModel()
        self._columns = list(columns or [])
        self._rows = [
            row if isinstance(row, list) else list(row)
            for row in (rows or [])
        ]
        self._editable_columns = set(editable_columns or ())
        self._editing_enabled = bool(self._editable_columns)
        self._draft_values.clear()
        self.endResetModel()

    def clear_result(self):
        self.set_result([], [])

    def set_editing_enabled(self, enabled):
        enabled = bool(enabled and self._editable_columns)
        if self._editing_enabled == enabled:
            return
        self._editing_enabled = enabled
        if self._rows and self._columns:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._rows) - 1, len(self._columns) - 1),
                [],
            )

    def reject_edit(self, row_index, column_index):
        if not self._is_valid_cell(row_index, column_index):
            return
        if self._draft_values.pop((row_index, column_index), None) is not None:
            self._emit_cell_changed(row_index, column_index)

    def commit_edit(self, row_index, column_index, value):
        if not self._is_valid_cell(row_index, column_index):
            return False
        self._rows[row_index][column_index] = value
        self._draft_values.pop((row_index, column_index), None)
        self._emit_cell_changed(row_index, column_index)
        return True

    @staticmethod
    def _display_value(value):
        if value is None:
            return "(NULL)"
        if isinstance(value, (bytes, bytearray)):
            return f"<bytes:{len(value)}>"
        return str(value)

    @staticmethod
    def _is_special_value(value):
        return value is None or isinstance(value, (bytes, bytearray))

    @staticmethod
    def _is_binary_value(value):
        return isinstance(value, (bytes, bytearray))

    def _emit_cell_changed(self, row_index, column_index):
        index = self.index(row_index, column_index)
        if not index.isValid():
            return
        self.dataChanged.emit(
            index,
            index,
            [
                Qt.ItemDataRole.DisplayRole,
                Qt.ItemDataRole.EditRole,
                Qt.ItemDataRole.UserRole,
            ],
        )

    def _is_valid_cell(self, row_index, column_index):
        return (
            0 <= row_index < len(self._rows)
            and 0 <= column_index < len(self._columns)
            and column_index < len(self._rows[row_index])
        )
