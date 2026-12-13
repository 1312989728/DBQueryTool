"""通用查找浮层与可搜索表格视图。

FindBar           —— 悬浮在控件上方的搜索条（输入框 / 计数 / 上一下一 / 关闭），
                     通过回调驱动目标控件完成搜索与跳转，不绑定具体控件类型。
FindableTableView —— 查询结果表与表结构表共用的 QTableView 子类：
                     Ctrl+F 打开搜索、Shift+滚轮横向滑动、右键复制字段值/字段名。
"""

from PySide6.QtCore import QItemSelectionModel, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableView,
    QWidget,
)


class _FindLineEdit(QLineEdit):
    """搜索输入框：Shift+Enter 向上查找，Esc 关闭浮层。"""

    find_previous = Signal()
    escape_pressed = Signal()

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and (
            event.modifiers() & Qt.ShiftModifier
        ):
            self.find_previous.emit()
            event.accept()
            return
        if event.key() == Qt.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class FindBar(QWidget):
    """搜索浮层：输入实时高亮全部匹配，Enter 下一个、Shift+Enter 上一个。

    search_callback(text, forward) -> (current, total)
        由宿主控件实现：text 变化时 forward 恒为 True 并从第一个匹配开始；
        total 为匹配总数，current 为当前匹配序号（1 起），无匹配返回 (0, 0)。
    """

    def __init__(self, search_callback, placeholder="搜索…", parent=None):
        super().__init__(parent)
        self._search = search_callback
        self._focus_target = None
        self.setObjectName("findBar")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)

        self.edit = _FindLineEdit()
        self.edit.setPlaceholderText(placeholder)
        self.edit.setClearButtonEnabled(True)
        self.edit.textChanged.connect(self._on_text_changed)
        self.edit.returnPressed.connect(self._find_next)
        self.edit.find_previous.connect(self._find_previous)
        self.edit.escape_pressed.connect(self.close)
        layout.addWidget(self.edit, 1)

        self.count_label = QLabel("")
        self.count_label.setObjectName("findCountLabel")
        layout.addWidget(self.count_label)

        self.btn_prev = QPushButton("↑")
        self.btn_prev.setObjectName("btnFindNav")
        self.btn_prev.setToolTip("上一个 (Shift+Enter)")
        self.btn_prev.setFixedSize(26, 24)
        self.btn_prev.setCursor(Qt.PointingHandCursor)
        self.btn_prev.clicked.connect(self._find_previous)
        layout.addWidget(self.btn_prev)

        self.btn_next = QPushButton("↓")
        self.btn_next.setObjectName("btnFindNav")
        self.btn_next.setToolTip("下一个 (Enter)")
        self.btn_next.setFixedSize(26, 24)
        self.btn_next.setCursor(Qt.PointingHandCursor)
        self.btn_next.clicked.connect(self._find_next)
        layout.addWidget(self.btn_next)

        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("btnFindClose")
        self.btn_close.setToolTip("关闭 (Esc)")
        self.btn_close.setFixedSize(26, 24)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.close)
        layout.addWidget(self.btn_close)

        self.hide()

    # ---------- 对外接口 ----------

    def open_for(self, text: str = ""):
        """显示并聚焦搜索条；text 非空时预填内容。"""
        self.show()
        self.edit.setText(text)
        self.edit.setFocus()
        self.edit.selectAll()

    def set_focus_target(self, widget):
        """关闭搜索条后归还焦点的目标控件。"""
        self._focus_target = widget

    def closeEvent(self, event):
        super().closeEvent(event)
        self._search("", True)
        if self._focus_target is not None:
            self._focus_target.setFocus()

    # ---------- 内部逻辑 ----------

    def _on_text_changed(self, text: str):
        current, total = self._search(text, True)
        self._update_count(current, total)

    def _find_next(self):
        current, total = self._search(self.edit.text(), True)
        self._update_count(current, total)

    def _find_previous(self):
        current, total = self._search(self.edit.text(), False)
        self._update_count(current, total)

    def _update_count(self, current: int, total: int):
        if not self.edit.text():
            self.count_label.setText("")
        elif total <= 0:
            self.count_label.setText("无匹配")
        else:
            self.count_label.setText(f"{current}/{total}")


class FindableTableView(QTableView):
    """支持 Ctrl+F 搜索、Shift+滚轮横向滑动、右键复制字段值/字段名的表格。"""

    status_message = Signal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._find_bar = None
        self._find_query = ""
        self._find_all = []      # [(kind, target)] kind: "cell" -> QModelIndex, "header" -> 列号
        self._find_pos = -1

    # ---------- 查找 ----------

    def attach_find_bar(self, find_bar: FindBar):
        """绑定搜索浮层；Ctrl+F 时由 find_bar 驱动本表完成搜索。"""
        self._find_bar = find_bar
        self._find_bar.set_focus_target(self)

    def find_bar(self):
        return self._find_bar

    def show_find_bar(self):
        if self._find_bar is not None:
            self._find_bar.open_for(self._find_query)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key_F and (event.modifiers() & Qt.ControlModifier):
            self.show_find_bar()
            event.accept()
            return
        if (
            event.key() == Qt.Key_Escape
            and self._find_bar is not None
            and self._find_bar.isVisible()
        ):
            self._find_bar.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def _collect_matches(self, text: str):
        """重建匹配列表：先单元格（行优先），再表头列名。"""
        self._find_all = []
        self._find_pos = -1
        if not text:
            return
        haystack = text.casefold()
        model = self.model()
        if model is None:
            return
        for row in range(model.rowCount()):
            for col in range(model.columnCount()):
                index = model.index(row, col)
                value = model.data(index)
                if value is not None and haystack in str(value).casefold():
                    self._find_all.append(("cell", index))
        for col in range(model.columnCount()):
            header = model.headerData(col, Qt.Horizontal)
            if header is not None and haystack in str(header).casefold():
                self._find_all.append(("header", col))

    def find_next(self, text: str, forward: bool = True):
        """搜索并跳转到当前匹配；返回 (当前序号, 总数)，无匹配返回 (0, 0)。"""
        if text != self._find_query:
            self._find_query = text
            self._collect_matches(text)
        total = len(self._find_all)
        if total == 0:
            self.selectionModel().clearSelection()
            return 0, 0
        step = 1 if forward else -1
        self._find_pos = (self._find_pos + step) % total
        kind, target = self._find_all[self._find_pos]
        selection = self.selectionModel()
        selection.clearSelection()
        if kind == "cell":
            selection.select(target, QItemSelectionModel.ClearAndSelect)
            self.setCurrentIndex(target)
            self.scrollTo(target)
        else:
            self._select_column(target)
        for other_kind, other_target in self._find_all:
            if (other_kind, other_target) == (kind, target):
                continue
            if other_kind == "cell":
                selection.select(other_target, QItemSelectionModel.Select)
        return self._find_pos + 1, total

    def _select_column(self, col: int):
        """表头匹配：选中整列并滚动到该列可见。"""
        model = self.model()
        if model is None or model.rowCount() == 0:
            return
        first = model.index(0, col)
        selection = self.selectionModel()
        for row in range(model.rowCount()):
            selection.select(model.index(row, col), QItemSelectionModel.Select)
        self.setCurrentIndex(first)
        self.scrollTo(first)

    # ---------- 横向滚动 ----------

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ShiftModifier:
            hbar = self.horizontalScrollBar()
            if hbar is not None and hbar.maximum() > hbar.minimum():
                delta = event.pixelDelta().y()
                if delta == 0:
                    delta = event.angleDelta().y()
                if delta:
                    if abs(delta) >= 120:
                        delta = int(delta / 120) * hbar.singleStep()
                    hbar.setValue(hbar.value() - delta)
                event.accept()
                return
        super().wheelEvent(event)

    # ---------- 右键复制 ----------

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        header = self.horizontalHeader()
        model = self.model()
        if model is None:
            return

        if event.pos().y() <= header.height():
            self._header_context_menu(menu, header.logicalIndexAt(event.pos().x()))
        else:
            index = self.indexAt(event.pos())
            if index.isValid():
                self._cell_context_menu(menu, index)
            else:
                return
        menu.exec(event.globalPos())
        menu.deleteLater()
        event.accept()

    def _cell_context_menu(self, menu: QMenu, index):
        value = index.data()
        display = "" if value is None else str(value)
        header_name = self._header_text(index.column())
        copy_value = menu.addAction("复制字段值")
        copy_value.setEnabled(bool(display))
        copy_value.triggered.connect(
            lambda: self._copy_text(display, "字段值已复制")
        )
        copy_name = menu.addAction("复制字段名")
        copy_name.setEnabled(bool(header_name))
        copy_name.triggered.connect(
            lambda: self._copy_text(header_name, "字段名已复制")
        )
        menu.addSeparator()
        copy_row = menu.addAction("复制整行")
        copy_row.triggered.connect(lambda: self._copy_row(index.row()))

    def _header_context_menu(self, menu: QMenu, col: int):
        if col < 0:
            return
        header_name = self._header_text(col)
        copy_name = menu.addAction("复制字段名")
        copy_name.setEnabled(bool(header_name))
        copy_name.triggered.connect(
            lambda: self._copy_text(header_name, "字段名已复制")
        )

    def _header_text(self, col: int) -> str:
        model = self.model()
        if model is None:
            return ""
        value = model.headerData(col, Qt.Horizontal)
        return "" if value is None else str(value)

    def _copy_text(self, text: str, message: str):
        from PySide6.QtWidgets import QApplication

        if text:
            QApplication.clipboard().setText(text)
            self.status_message.emit(message, 3000)

    def _copy_row(self, row: int):
        from PySide6.QtWidgets import QApplication

        model = self.model()
        if model is None:
            return
        cells = []
        for col in range(model.columnCount()):
            index = model.index(row, col)
            value = index.data()
            cells.append("" if value is None else str(value))
        QApplication.clipboard().setText("\t".join(cells))
        self.status_message.emit(f"已复制第 {row + 1} 行", 3000)
