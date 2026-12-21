"""结果表单元格编辑委托：让双击编辑框完整显示当前值。"""

from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QLineEdit,
    QStyledItemDelegate,
)


class ResultCellDelegate(QStyledItemDelegate):
    """结果网格的内联编辑器。

    全局 QLineEdit 样式带有 6px 上下内边距，比结果表的 24px 行高还大，
    直接复用会把文字纵向裁掉；按单元格宽度摆放又会横向裁掉较长的值。
    这里改用紧凑编辑样式，并按内容扩展编辑器，同时限制在表格可视区内。
    """

    EDITOR_OBJECT_NAME = "resultCellEditor"
    TEXT_PADDING = 4
    CURSOR_ALLOWANCE = 4
    VERTICAL_ALLOWANCE = 8

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        if isinstance(editor, QLineEdit):
            editor.setObjectName(self.EDITOR_OBJECT_NAME)
            editor.setStyleSheet(
                f"QLineEdit#{self.EDITOR_OBJECT_NAME} {{"
                " padding: 0px 4px;"
                " border: 1px solid #3399ff;"
                " border-radius: 2px;"
                " background-color: #ffffff;"
                " color: #333333;"
                " selection-background-color: #3399ff;"
                " selection-color: #ffffff;"
                "}"
            )
        return editor

    def updateEditorGeometry(self, editor, option, index):
        if not isinstance(editor, QLineEdit):
            super().updateEditorGeometry(editor, option, index)
            return
        rect = QRect(option.rect)
        view = self.parent()
        if isinstance(view, QAbstractItemView):
            bounds = view.viewport().rect()
        else:
            parent = editor.parentWidget()
            bounds = parent.rect() if parent is not None else rect

        text = index.data(Qt.ItemDataRole.EditRole)
        if text is None:
            text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        text_width = max(
            (
                option.fontMetrics.horizontalAdvance(line)
                for line in str(text).splitlines() or [str(text)]
            ),
            default=0,
        )
        wanted_width = max(
            rect.width(),
            text_width
            + 2 * self.TEXT_PADDING
            + 2
            + self.CURSOR_ALLOWANCE,
        )
        width = min(wanted_width, max(1, bounds.width()))
        height = min(
            max(rect.height(), option.fontMetrics.height() + self.VERTICAL_ALLOWANCE),
            max(1, bounds.height()),
        )

        x = rect.x()
        if x + width > bounds.x() + bounds.width():
            x = bounds.x() + bounds.width() - width
        x = max(bounds.x(), x)
        y = rect.y() + (rect.height() - height) // 2
        if y + height > bounds.y() + bounds.height():
            y = bounds.y() + bounds.height() - height
        y = max(bounds.y(), y)
        editor.setGeometry(QRect(x, y, width, height))
