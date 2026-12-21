from dataclasses import dataclass

from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPushButton, QTableView, QVBoxLayout,
)


KINDS = {"connection": "连接", "database": "数据库", "table": "表",
         "view": "视图", "saved_query": "已保存查询"}


@dataclass(frozen=True)
class SearchHit:
    connection_id: str
    connection: str
    kind: str
    name: str
    database: str = ""
    query_id: str = ""

    def rank(self, terms):
        name = self.name.casefold()
        if not any(term in name for term in terms):
            return None
        path = f"{self.connection} {self.database} {self.name}".casefold()
        if not all(term in path for term in terms):
            return None
        if name == " ".join(terms) or name in terms:
            return 0
        return 1 if name.startswith(tuple(terms)) else 2


class ResultModel(QAbstractTableModel):
    headers = ("对象名称", "类型", "数据库", "所属连接")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.headers)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.headers[section]

    def data(self, index, role):
        if index.isValid() and role in (Qt.DisplayRole, Qt.ToolTipRole):
            hit = self.rows[index.row()]
            return (hit.name, KINDS[hit.kind], hit.database or "—", hit.connection)[index.column()]

    def append(self, hits):
        if hits:
            self.beginInsertRows(QModelIndex(), len(self.rows), len(self.rows) + len(hits) - 1)
            self.rows.extend(hits)
            self.endInsertRows()

    def reset_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


class ObjectSearchDialog(QDialog):
    search_requested = Signal(object, object, str)
    stop_requested = Signal()
    chosen = Signal(object, bool)

    def __init__(self, connections, current_id, parent):
        super().__init__(parent)
        self.setWindowTitle("全局搜索")
        self.setWindowModality(Qt.WindowModal)
        self.resize(760, 460)
        self.connections = connections
        self.running = False
        self.terms = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        search_bar = QHBoxLayout()
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("输入对象名称，空格分隔多个关键词，如 广州 order")
        self.keyword.setClearButtonEnabled(True)
        self.keyword.returnPressed.connect(self.start)
        search_bar.addWidget(self.keyword, 1)
        self.search = QPushButton("搜索")
        self.search.clicked.connect(self.toggle)
        search_bar.addWidget(self.search)
        layout.addLayout(search_bar)
        filters = QHBoxLayout()
        self.scope = QComboBox()
        self.scope.addItem("已连接的服务器", "connected")
        if current_id:
            self.scope.addItem("当前连接", (current_id,))
        self.scope.addItem("全部连接（含未连接）", "all")
        for connection_id, name, config, connected in connections:
            self.scope.addItem(f"指定连接 · {name}", (connection_id,))
        self.kind = QComboBox()
        self.kind.addItem("全部对象", "")
        for kind, label in KINDS.items():
            self.kind.addItem(label, kind)
        filters.addWidget(QLabel("范围"))
        filters.addWidget(self.scope, 2)
        filters.addSpacing(12)
        filters.addWidget(QLabel("类型"))
        filters.addWidget(self.kind, 1)
        layout.addLayout(filters)
        self.table = QTableView()
        self.model = ResultModel(self)
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.setColumnWidth(1, 100)
        self.table.doubleClicked.connect(lambda: self.choose(True))
        self.table.selectionModel().currentRowChanged.connect(self.update_actions)
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QShortcut(QKeySequence(key), self.table, self.choose, context=Qt.WidgetShortcut)
        layout.addWidget(self.table)
        footer = QHBoxLayout()
        self.status = QLabel("仅检索对象名称，不读取表内数据")
        footer.addWidget(self.status, 1)
        self.locate = QPushButton("定位对象")
        self.locate.clicked.connect(self.choose)
        self.open_object = QPushButton("打开对象")
        self.open_object.clicked.connect(lambda: self.choose(True))
        footer.addWidget(self.locate)
        footer.addWidget(self.open_object)
        layout.addLayout(footer)
        for button in (self.search, self.locate, self.open_object):
            button.setAutoDefault(False)
        self.keyword.textChanged.connect(self.reset)
        self.scope.currentIndexChanged.connect(self.reset)
        self.kind.currentIndexChanged.connect(self.reset)
        self.update_actions()

    def reset(self):
        if self.running:
            self.stop_requested.emit()
        self.running = False
        self.search.setText("搜索")
        self.model.reset_rows([])
        self.status.setText("仅检索对象名称，不读取表内数据")
        self.status.setToolTip("")
        self.update_actions()

    def toggle(self):
        if self.running:
            self.stop_requested.emit()
            self.finish([], True)
        else:
            self.start()

    def start(self):
        if self.running:
            return
        self.reset()
        self.terms = self.keyword.text().casefold().split()
        scope = self.scope.currentData()
        connections = [entry for entry in self.connections if scope == "all"
                       or (entry[3] if scope == "connected" else entry[0] in scope)]
        if not self.terms or not connections:
            self.status.setText("请输入关键词" if not self.terms else "此范围没有连接，请更换范围")
            return
        self.running = True
        self.search.setText("停止")
        self.status.setText("正在检索…")
        self.search_requested.emit(connections, self.terms, self.kind.currentData())

    def progress(self, hits, index, total):
        self.model.append(hits)
        self.status.setText(f"正在检索 {index}/{total} 个连接，找到 {len(self.model.rows)} 项")

    def finish(self, errors, cancelled):
        self.running = False
        self.search.setText("搜索")
        rows = self.model.rows
        current = self.table.currentIndex()
        selected = rows[current.row()] if current.isValid() else None
        rows = sorted(rows, key=lambda hit: (hit.rank(self.terms), hit.name.casefold(), hit.connection))
        self.model.reset_rows(rows)
        if rows:
            self.table.selectRow(rows.index(selected) if selected else 0)
            if self.keyword.hasFocus():
                self.table.setFocus()
        text = f"找到 {len(rows)} 项"
        if cancelled:
            text += "（已停止，仅显示部分结果）"
        if errors:
            text += f"，{len(errors)} 处读取失败（悬停查看）"
        self.status.setText(text)
        self.status.setToolTip("\n".join(errors))
        self.update_actions()

    def update_actions(self):
        valid = self.table.currentIndex().isValid()
        self.locate.setEnabled(valid)
        self.open_object.setEnabled(valid)

    def choose(self, preview=False):
        index = self.table.currentIndex()
        if index.isValid():
            hit = self.model.rows[index.row()]
            self.accept()
            self.chosen.emit(hit, preview)
