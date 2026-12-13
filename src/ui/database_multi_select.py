"""数据库多选控件 — header 摘要 + 二级弹框选择。

交互：
- header：仅展示已选中的数据库（以 chips 标签形式），
  未选中任何库时显示占位提示「全部数据库」。
- 点击 header（或「选择」按钮）打开二级弹框：搜索过滤 + 勾选多选
  + 全选/清空（仅作用于当前过滤结果）+ 新增自定义库。
- 弹框列表里**单击整行即切换勾选**（不必去点那个小方框），勾选后该行
  库名变蓝、前面的复选框同步填充为蓝色；未勾选的行恢复常规深灰。
- 「获取列表」按钮请求外部拉取库列表，获取成功后由调用方
  set_candidates() 填充候选并自动弹框供勾选。
- 弹框中确定后回写勾选并重建 chips；取消则丢弃改动。

相比旧版内嵌折叠面板（列表高度被表单挤压、候选多时无法正常勾选），
二级弹框拥有独立、充足且可调整的窗口尺寸，勾选体验更接近
Navicat / DBeaver 的库选择器。
"""

import time

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFrame, QLabel, QLineEdit,
    QPushButton, QToolButton, QListWidget, QListWidgetItem, QScrollArea,
    QDialog, QDialogButtonBox, QApplication, QStyledItemDelegate, QStyle,
)
from PySide6.QtCore import Qt, Signal, QRectF
from PySide6.QtGui import QColor, QPainter, QPen, QPainterPath


_CHIP_STYLE = """
QToolButton {
    background-color: #e8f0fe;
    color: #1890ff;
    border: 1px solid #b7d7fb;
    border-radius: 10px;
    padding: 2px 8px;
    font-size: 12px;
}
QToolButton:hover {
    background-color: #d6e9ff;
    border-color: #1890ff;
}
"""

_HEADER_STYLE = """
QWidget#dbMultiSelectHeader {
    background-color: #ffffff;
    border: 1px solid #cccccc;
    border-radius: 4px;
    min-height: 30px;
}
QWidget#dbMultiSelectHeader:hover {
    border-color: #999999;
}
QToolButton#dbFetchBtn {
    border: none;
    background: transparent;
    color: #1890ff;
    padding: 2px 6px;
    font-size: 12px;
}
QToolButton#dbFetchBtn:hover {
    color: #096dd9;
    text-decoration: underline;
}
QToolButton#dbFetchBtn:disabled {
    color: #999999;
}
QToolButton#dbSelectBtn {
    border: none;
    background: transparent;
    color: #666666;
    padding: 2px 6px;
    font-size: 12px;
}
QToolButton#dbSelectBtn:hover {
    color: #1890ff;
}
"""

_DIALOG_STYLE = """
QDialog#dbSelectDialog {
    background-color: #ffffff;
}
QLabel#dbCountLabel {
    color: #666666;
    font-size: 12px;
}
QLineEdit#dbSearchEdit, QLineEdit#dbAddEdit {
    background-color: #ffffff;
    color: #333333;
    border: 1px solid #cccccc;
    border-radius: 4px;
    padding: 4px 8px;
    font-size: 12px;
}
QLineEdit#dbSearchEdit:focus, QLineEdit#dbAddEdit:focus {
    border-color: #3399ff;
}
QListWidget#dbCandidateList {
    background-color: #ffffff;
    color: #333333;
    border: 1px solid #e0e0e0;
    border-radius: 4px;
    font-size: 12px;
    outline: none;
}
QPushButton#dbAddBtn {
    background-color: #f0f0f0;
    color: #333333;
    border: 1px solid #cccccc;
    border-radius: 4px;
    padding: 2px 10px;
    font-size: 12px;
    min-width: 0;
}
QPushButton#dbAddBtn:hover {
    background-color: #e0e0e0;
    border-color: #999999;
}
QPushButton#dbQuickBtn {
    background-color: transparent;
    color: #1890ff;
    border: none;
    padding: 2px 8px;
    font-size: 12px;
}
QPushButton#dbQuickBtn:hover {
    color: #096dd9;
    text-decoration: underline;
}
"""

_PLACEHOLDER_STYLE = "color: #999999; font-size: 12px;"

# 候选列表的三种文本色 / 配色：勾选行主色蓝、未勾选深灰
_CHECKED_TEXT_COLOR = "#1890ff"
_NORMAL_TEXT_COLOR = "#333333"
_CHECKED_BOX_COLOR = "#1890ff"
_NORMAL_BOX_BORDER = "#c0c4cc"
_BOX_FILL = "#ffffff"
_ROW_HOVER_BG = "#eef4fc"
_ROW_SELECTED_BG = "#f2f7ff"


# Qt.CheckState.Checked 的数值（2）。PySide6 的 index.data(Qt.CheckStateRole)
# 返回的是 int，而 Qt.CheckState 是普通 Enum（不能 int() 转换），两边只能按数值比。
_CHECKED_STATE_VALUE = 2


def _is_checked(index) -> bool:
    """判断索引是否为勾选态。

    PySide6 的 ``index.data(Qt.CheckStateRole)`` 返回 **int**（0/1/2），
    直接 ``== Qt.Checked`` 恒为 False，``int(Qt.Checked)`` 又会抛 TypeError，
    所以分别处理「返回枚举」和「返回整数」两种情形。
    """
    state = index.data(Qt.CheckStateRole)
    if state is None:
        return False
    if state == Qt.Checked:  # 某些版本直接返回枚举
        return True
    try:
        return int(state) == _CHECKED_STATE_VALUE
    except (TypeError, ValueError):
        return False


class _CheckableItemDelegate(QStyledItemDelegate):
    """自绘列表行：左边是一个方框，勾选时方框填充蓝色并画白色对勾，
    同时整行库名变成蓝色。

    为什么不用 QSS 的 ``::indicator``：那条规则只能改方框外观，改不了
    “勾选时库名同步变蓝”，而且样式表里的 ``color`` 会盖掉逐项设置的前景色。
    自绘一次把方框和文字都接管，行为可预期。
    """

    BOX_SIZE = 14
    BOX_LEFT = 8
    TEXT_GAP = 10
    SEPARATOR = 6

    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        checked = _is_checked(index)
        hovered = bool(option.state & QStyle.State_MouseOver)
        selected = bool(option.state & QStyle.State_Selected)
        rect = option.rect

        if selected:
            painter.fillRect(rect, QColor(_ROW_SELECTED_BG))
        elif hovered:
            painter.fillRect(rect, QColor(_ROW_HOVER_BG))

        box = QRectF(
            rect.left() + self.BOX_LEFT,
            rect.center().y() - self.BOX_SIZE / 2.0 + 0.5,
            self.BOX_SIZE,
            self.BOX_SIZE,
        )
        if checked:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(_CHECKED_BOX_COLOR))
            painter.drawRoundedRect(box, 3, 3)

            tick = QPainterPath()
            tick.moveTo(box.left() + 3.2, box.center().y())
            tick.lineTo(box.center().x() - 0.8, box.bottom() - 3.8)
            tick.lineTo(box.right() - 2.8, box.top() + 4.2)
            painter.setPen(
                QPen(QColor("#ffffff"), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            )
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(tick)
        else:
            painter.setPen(QPen(QColor(_NORMAL_BOX_BORDER), 1))
            painter.setBrush(QColor(_BOX_FILL))
            painter.drawRoundedRect(box, 3, 3)

        text = str(index.data(Qt.DisplayRole) or "")
        text_left = int(box.right()) + self.TEXT_GAP
        text_rect = rect.adjusted(
            text_left - rect.left(), 0, -self.SEPARATOR, 0
        )
        painter.setPen(QColor(_CHECKED_TEXT_COLOR if checked else _NORMAL_TEXT_COLOR))
        elided = option.fontMetrics.elidedText(
            text, Qt.ElideRight, text_rect.width()
        )
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        """不接管任何编辑/勾选事件：勾选统一由列表的整行单击处理。

        QStyledItemDelegate 默认会自己去点“原生复选框区域”翻转状态，
        与整行单击叠加就会一次点击翻两次（等于没反应），所以这里直接返回。
        """
        return False


class _CandidateList(QListWidget):
    """候选列表：空格 / 回车切换当前行勾选。

    自绘 delegate 关掉了默认的勾选事件处理，键盘操作要自己补回来，
    否则纯键盘用户没法勾选。
    """

    toggleRequested = Signal(object)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            item = self.currentItem()
            if item is not None:
                self.toggleRequested.emit(item)
                event.accept()
                return
        super().keyPressEvent(event)


class _ClickableFrame(QFrame):
    """可点击的 header 容器，点击空白区域时发出 clicked 信号。"""

    clicked = Signal()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class DatabaseSelectDialog(QDialog):
    """选择展示数据库的二级弹框。

    - **单击列表任意位置即切换该行勾选**（不必精准点中小方框）。
    - 勾选后该行库名变蓝、左侧方框填充为蓝色并显示白色对勾。
    - 搜索框实时过滤候选列表（不区分大小写）。
    - 全选 / 清空只作用于当前过滤可见的条目。
    - 支持新增自定义库名（自动勾选）。
    - 确定后通过 selected_names() 读取勾选结果；取消则放弃改动。
    """

    def __init__(
        self,
        candidates: list[str],
        checked: list[str],
        parent=None,
        level_label: str = "数据库",
    ):
        super().__init__(parent)
        self.setObjectName("dbSelectDialog")
        self._level_label = level_label or "数据库"
        self.setWindowTitle(f"选择展示的{self._level_label}")
        self.setStyleSheet(_DIALOG_STYLE)
        self.setMinimumSize(460, 480)
        self.resize(480, 540)
        # 弹框拥有独立窗口，用户可自由拉伸调整大小。
        self.setSizeGripEnabled(True)

        self._candidates: list[str] = [n for n in candidates if isinstance(n, str) and n]
        self._checked: set[str] = {n for n in checked if isinstance(n, str) and n}

        # 双击抑制：记录上一次被翻转的行与时间
        self._last_click_at = 0.0
        self._last_click_name = ""

        self._setup_ui()
        self._rebuild_list()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        tip = QLabel(
            f"勾选要展示的{self._level_label}，单击整行即可勾选，留空表示展示全部。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #666666; font-size: 12px;")
        layout.addWidget(tip)

        # ---- 搜索行：搜索框 + 计数 ----
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("dbSearchEdit")
        self.search_edit.setPlaceholderText(f"🔍 搜索{self._level_label}…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_search_filter)
        search_row.addWidget(self.search_edit, 1)
        self.count_label = QLabel("")
        self.count_label.setObjectName("dbCountLabel")
        search_row.addWidget(self.count_label, 0)
        layout.addLayout(search_row)

        # ---- 候选列表 ----
        self.list_widget = _CandidateList()
        self.list_widget.setObjectName("dbCandidateList")
        self.list_widget.setMinimumHeight(280)
        self.list_widget.setItemDelegate(_CheckableItemDelegate(self.list_widget))
        # 悬停高亮与手型光标：整行可点，光标要提示这一点
        self.list_widget.setMouseTracking(True)
        self.list_widget.viewport().setMouseTracking(True)
        self.list_widget.setCursor(Qt.PointingHandCursor)
        self.list_widget.itemChanged.connect(self._on_item_changed)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        self.list_widget.toggleRequested.connect(self.toggle_item)
        layout.addWidget(self.list_widget, 1)

        # ---- 快捷操作：全选 / 清空（仅作用于过滤结果） ----
        quick_row = QHBoxLayout()
        quick_row.setSpacing(4)
        select_all_btn = QPushButton("全选当前结果")
        select_all_btn.setObjectName("dbQuickBtn")
        select_all_btn.setCursor(Qt.PointingHandCursor)
        select_all_btn.setToolTip("勾选当前搜索结果中的全部数据库")
        select_all_btn.clicked.connect(self._select_all_visible)
        quick_row.addWidget(select_all_btn)
        clear_btn = QPushButton("清空当前结果")
        clear_btn.setObjectName("dbQuickBtn")
        clear_btn.setCursor(Qt.PointingHandCursor)
        clear_btn.setToolTip("取消当前搜索结果中全部数据库的勾选")
        clear_btn.clicked.connect(self._clear_all_visible)
        quick_row.addWidget(clear_btn)
        quick_row.addStretch(1)
        layout.addLayout(quick_row)

        # ---- 新增自定义库 ----
        add_row = QHBoxLayout()
        add_row.setSpacing(4)
        self.add_edit = QLineEdit()
        self.add_edit.setObjectName("dbAddEdit")
        self.add_edit.setPlaceholderText(f"输入自定义{self._level_label}名，回车或点击新增…")
        self.add_edit.returnPressed.connect(self._on_add)
        add_row.addWidget(self.add_edit, 1)
        self.add_btn = QPushButton("新增")
        self.add_btn.setObjectName("dbAddBtn")
        self.add_btn.setCursor(Qt.PointingHandCursor)
        self.add_btn.setToolTip(f"把输入框中的名称加入候选并勾选（用于尚未列出的{self._level_label}）")
        self.add_btn.clicked.connect(self._on_add)
        add_row.addWidget(self.add_btn, 0)
        layout.addLayout(add_row)

        # ---- 确定 / 取消 ----
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel
        )
        buttons.button(QDialogButtonBox.Ok).setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.search_edit.setFocus()

    # ==================== 公开 API ====================

    def selected_names(self) -> list[str]:
        """返回勾选结果，顺序与候选列表一致（确定后调用）。"""
        return [n for n in self._candidates if n in self._checked]

    # ==================== 候选列表维护 ====================

    def _rebuild_list(self):
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for name in self._candidates:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if name in self._checked else Qt.Unchecked)
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)
        self._apply_search_filter()

    def _apply_search_filter(self):
        keyword = self.search_edit.text().strip().lower()
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item is None:
                continue
            hidden = bool(keyword) and keyword not in item.text().lower()
            item.setHidden(hidden)
        self._update_count()

    def _visible_items(self) -> list[QListWidgetItem]:
        return [
            self.list_widget.item(i)
            for i in range(self.list_widget.count())
            if not self.list_widget.item(i).isHidden()
            and self.list_widget.item(i) is not None
        ]

    def _select_all_visible(self):
        for item in self._visible_items():
            if item.checkState() != Qt.Checked:
                item.setCheckState(Qt.Checked)

    def _clear_all_visible(self):
        for item in self._visible_items():
            if item.checkState() != Qt.Unchecked:
                item.setCheckState(Qt.Unchecked)

    def _on_item_changed(self, item: QListWidgetItem):
        if item is None:
            return
        if item.checkState() == Qt.Checked:
            self._checked.add(item.text())
        else:
            self._checked.discard(item.text())
        self._update_count()

    def _on_item_clicked(self, item: QListWidgetItem):
        """单击整行即切换勾选。

        双击时 Qt 会连发两次 itemClicked，若每次都翻转，用户双击就会
        “翻两次等于没变”。这里在双击间隔内忽略同一行的重复点击，
        让「快速点两下」与「点一下」结果一致。
        """
        if item is None:
            return
        now = time.monotonic()
        interval = QApplication.doubleClickInterval() / 1000.0
        if (
            item.text() == self._last_click_name
            and now - self._last_click_at <= interval
        ):
            self._last_click_at = 0.0
            self._last_click_name = ""
            return
        self._last_click_at = now
        self._last_click_name = item.text()
        self.toggle_item(item)

    def toggle_item(self, item: QListWidgetItem):
        """翻转单行勾选状态。"""
        if item is None:
            return
        item.setCheckState(
            Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked
        )

    def _update_count(self):
        self.count_label.setText(
            f"已选 {len(self._checked)} / {len(self._candidates)}"
        )

    # ==================== 新增 ====================

    def _on_add(self):
        name = self.add_edit.text().strip()
        if not name:
            return
        if name not in self._candidates:
            self._candidates.append(name)
        self._checked.add(name)
        self.add_edit.clear()
        self._rebuild_list()
        # 重新应用过滤，让新加的库名在当前搜索条件下可见（匹配时）
        self._apply_search_filter()


class DatabaseMultiSelect(QWidget):
    """多选数据库控件：header 摘要 + 二级弹框选择。

    - set_candidates(names): 获取到库列表后填充候选（保留已勾选且未消失的库）。
    - set_checked(names): 编辑时预置已选库。
    - checked_databases(): 获取当前已选库（空列表表示"展示全部"）。
    - open_select_dialog(): 打开二级弹框供搜索勾选（获取列表成功后可自动调用）。
    - fetch_requested 信号：请求外部执行"获取数据库列表"。
    """

    fetch_requested = Signal()

    def __init__(self, parent=None, level_label: str = "数据库"):
        super().__init__(parent)
        self._candidates: list[str] = []
        self._checked: list[str] = []
        self._level_label = level_label or "数据库"

        self._setup_ui()
        self._rebuild_chips()

    def _setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)

        # ---- header：已选 chips + 获取列表 + 选择 ----
        self.header = _ClickableFrame()
        self.header.setObjectName("dbMultiSelectHeader")
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.setStyleSheet(_HEADER_STYLE)
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(8, 3, 4, 3)
        header_layout.setSpacing(4)

        # chips 横向滚动区
        self.chips_scroll = QScrollArea()
        self.chips_scroll.setWidgetResizable(True)
        self.chips_scroll.setFrameShape(QFrame.NoFrame)
        self.chips_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.chips_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.chips_scroll.setFixedHeight(26)
        self.chips_scroll.viewport().setStyleSheet("background: transparent;")
        chips_host = QWidget()
        self.chips_layout = QHBoxLayout(chips_host)
        self.chips_layout.setContentsMargins(0, 0, 0, 0)
        self.chips_layout.setSpacing(4)
        self.chips_scroll.setWidget(chips_host)
        header_layout.addWidget(self.chips_scroll, 1)

        self.fetch_btn = QToolButton()
        self.fetch_btn.setObjectName("dbFetchBtn")
        self.fetch_btn.setText("获取列表")
        self.fetch_btn.setToolTip(
            f"获取{self._level_label}列表，成功后弹框勾选要展示的{self._level_label}"
        )
        self.fetch_btn.setCursor(Qt.PointingHandCursor)
        self.fetch_btn.clicked.connect(lambda: self.fetch_requested.emit())
        header_layout.addWidget(self.fetch_btn, 0)

        self.select_btn = QToolButton()
        self.select_btn.setObjectName("dbSelectBtn")
        self.select_btn.setText("选择 ▾")
        self.select_btn.setToolTip(
            f"打开弹框，搜索并勾选要展示的{self._level_label}"
        )
        self.select_btn.setCursor(Qt.PointingHandCursor)
        self.select_btn.clicked.connect(self.open_select_dialog)
        header_layout.addWidget(self.select_btn, 0)

        self.header.clicked.connect(self.open_select_dialog)
        outer.addWidget(self.header)

    # ==================== 公开 API ====================

    def checked_databases(self) -> list[str]:
        """返回当前已选数据库名（空列表 = 展示全部）。"""
        return list(self._checked)

    def set_candidates(self, names: list[str]):
        """用获取到的库列表填充候选，同时保留之前勾选且仍未消失的库。"""
        incoming = [n for n in names if isinstance(n, str) and n]
        # 之前勾选但不在新候选中的库（可能是自定义库），保留为候选
        for n in self._checked:
            if n not in incoming:
                incoming.append(n)
        self._candidates = incoming
        checked_set = set(self._checked)
        self._checked = [n for n in self._candidates if n in checked_set]
        self._rebuild_chips()

    def set_checked(self, names: list[str]):
        """编辑时预置已选库；未知的库名会补充进候选。"""
        names = [n for n in names if n]
        for n in names:
            if n not in self._candidates:
                self._candidates.append(n)
        self._checked = list(names)
        self._rebuild_chips()

    def set_fetching(self, fetching: bool):
        """切换「获取列表」按钮的加载态。"""
        self.fetch_btn.setEnabled(not fetching)
        self.fetch_btn.setText("获取中…" if fetching else "获取列表")

    def set_level_label(self, label: str):
        """切换层级称谓（数据库 / 模式），同步更新提示与占位文案。"""
        label = label or "数据库"
        if label == self._level_label:
            return
        self._level_label = label
        self.fetch_btn.setToolTip(
            f"获取{label}列表，成功后弹框勾选要展示的{label}"
        )
        self.select_btn.setToolTip(f"打开弹框，搜索并勾选要展示的{label}")
        self._rebuild_chips()

    def open_select_dialog(self):
        """打开二级弹框；确定后回写勾选并重建 chips，取消则保持原状。"""
        dialog = DatabaseSelectDialog(
            self._candidates,
            self._checked,
            parent=self.window(),
            level_label=self._level_label,
        )
        if dialog.exec() == QDialog.Accepted:
            self._checked = dialog.selected_names()
            self._rebuild_chips()

    # ==================== chips 维护 ====================

    def _rebuild_chips(self):
        while self.chips_layout.count():
            child = self.chips_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

        if not self._checked:
            placeholder = QLabel(f"全部{self._level_label}（留空展示全部）")
            placeholder.setStyleSheet(_PLACEHOLDER_STYLE)
            self.chips_layout.addWidget(placeholder)
        else:
            for name in self._checked:
                self.chips_layout.addWidget(self._make_chip(name))
        self.chips_layout.addStretch(1)
        self.header.setToolTip(
            f"点击打开弹框勾选要展示的{self._level_label}（留空=展示全部）"
            + ("" if not self._checked else "\n" + "、".join(self._checked))
        )

    def _make_chip(self, name: str) -> QToolButton:
        chip = QToolButton()
        chip.setText(f"{name} ✕")
        chip.setToolTip(f"点击移除「{name}」")
        chip.setCursor(Qt.PointingHandCursor)
        chip.setStyleSheet(_CHIP_STYLE)
        chip.clicked.connect(lambda _=False, n=name: self._remove_checked(n))
        return chip

    def _remove_checked(self, name: str):
        if name in self._checked:
            self._checked.remove(name)
        self._rebuild_chips()
