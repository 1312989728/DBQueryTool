"""左侧树形面板 — 使用 QTreeWidget + 右键菜单 + 连接懒加载浏览 + 底部搜索过滤"""

import threading
import uuid

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTreeWidget, QTreeWidgetItem,
    QMenu, QMessageBox, QInputDialog, QLineEdit, QPushButton, QSizePolicy,
    QLabel, QAbstractItemView,
)
from PySide6.QtCore import Qt, Signal, Slot, QThread, QMimeData, QTimer, QRectF
from PySide6.QtGui import (
    QAction, QBrush, QColor, QFont, QIcon, QDrag, QPainter, QPainterPath,
    QPen, QPixmap,
)

from core.tree_manager import TreeManager
from core.connection_manager import ConnectionManager
from core.metadata_cache import MetadataCache, connection_metadata_key
from core.saved_query_manager import SavedQueryManager
from models.tree_item import TreeNode
from models.connection_config import ConnectionConfig
from ui.folder_dialog import FolderDialog
from ui.connection_dialog import ConnectionDialog
from ui.connection_error_dialog import show_connection_failure
from config.app_settings import (
    MAX_FOLDER_DEPTH,
    DB_TYPE_LABELS,
    TREE_SCHEMA_LEVEL_DB_TYPES,
)


def _level_label_for(db_type: str) -> str:
    """“数据库”层在 PostgreSQL/达梦下表示模式（Schema）。"""
    return "模式" if db_type in TREE_SCHEMA_LEVEL_DB_TYPES else "数据库"


# ---------- 节点数据角色 ----------
ROLE_NODE_ID = Qt.UserRole        # str: 节点ID（仅持久型有效）
ROLE_NODE_TYPE = Qt.UserRole + 1  # str: folder / connection / database / tables_folder / ...
ROLE_DB_TYPE = Qt.UserRole + 2    # str: MySQL/MSSQL/Oracle（仅 connection）
ROLE_CONFIG = Qt.UserRole + 3     # ConnectionConfig（connection 节点）
ROLE_META = Qt.UserRole + 4       # dict: 浏览型节点的运行时元数据

# 拖拽传递节点 ID 的 MIME 类型
_MIME_NODE_ID = "application/x-dbqtree-node"


# ---------- 连接状态显示方案 ----------
# 未连接：中性灰 + 空心圆前缀（不粗体）
# 已连接：饱和绿 + 实心圆前缀 + 粗体（视觉上明显区分）
_COLOR_DISCONNECTED = QColor(0x9e, 0x9e, 0x9e)   # 中性灰
_COLOR_CONNECTED = QColor(0x0c, 0xa5, 0x6a)      # 饱和绿（比之前的绿更鲜明）
_COLOR_DEFAULT = QColor(0x33, 0x33, 0x33)

_STATUS_DOT_OFF = "○"   # 未连接状态点
_STATUS_DOT_ON = "●"    # 已连接状态点

# 搜索命中高亮色（橙红）
_COLOR_SEARCH_HIT = QColor(0xd4, 0x6b, 0x08)

# 拖拽落点高亮色（浅蓝背景）
_COLOR_DROP_HIGHLIGHT = QColor(0xd6, 0xe9, 0xff)

# 连接中状态点
_STATUS_DOT_CONNECTING = "◐"

# 缓存字体供复用
_BOLD_FONT = QFont()
_BOLD_FONT.setBold(True)
_NORMAL_FONT = QFont()
_NORMAL_FONT.setBold(False)
_SEARCH_HIT_FONT = QFont()
_SEARCH_HIT_FONT.setBold(True)

_TREE_ICON_CACHE = {}
_DB_ICON_COLORS = {
    "mysql": QColor("#d58b17"),
    "sqlserver": QColor("#397db5"),
    "oracle": QColor("#c74634"),
    "postgresql": QColor("#426f9c"),
    "dm": QColor("#348b68"),
}
_NODE_ICON_COLORS = {
    "folder": QColor("#c18b28"),
    "tables_folder": QColor("#4085ad"),
    "views_folder": QColor("#8062a8"),
    "queries_folder": QColor("#47876d"),
    "table": QColor("#367ea8"),
    "view": QColor("#7858a4"),
    "saved_query": QColor("#39836b"),
    "column": QColor("#657d91"),
    "database": QColor("#b27c22"),
}


def _make_tree_icon(node_type, db_type=None):
    cache_key = (node_type, (db_type or "").casefold())
    if cache_key in _TREE_ICON_CACHE:
        return _TREE_ICON_CACHE[cache_key]

    color = (
        _DB_ICON_COLORS.get((db_type or "").casefold(), QColor("#526b7d"))
        if node_type == "connection"
        else _NODE_ICON_COLORS.get(node_type, _NODE_ICON_COLORS["folder"])
    )
    image = QPixmap(18, 18)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(color, 1.25))
    painter.setBrush(QColor("#ffffff"))

    if node_type == "connection":
        for top in (2.5, 7, 11.5):
            painter.drawRoundedRect(QRectF(2.5, top, 13, 3.5), 1, 1)
            painter.setBrush(color)
            painter.drawEllipse(QRectF(4, top + 1, 1.2, 1.2))
            painter.setBrush(QColor("#ffffff"))
    elif node_type == "database":
        painter.drawEllipse(QRectF(3, 2, 12, 4))
        painter.drawLine(3, 4, 3, 13)
        painter.drawLine(15, 4, 15, 13)
        painter.drawArc(QRectF(3, 10, 12, 4), 180 * 16, 180 * 16)
        painter.drawArc(QRectF(3, 6, 12, 4), 180 * 16, 180 * 16)
    elif node_type in ("folder", "tables_folder", "views_folder", "queries_folder"):
        path = QPainterPath()
        path.moveTo(2.25, 5)
        path.lineTo(7.5, 5)
        path.lineTo(9, 6.5)
        path.lineTo(15.75, 6.5)
        path.lineTo(15, 15)
        path.lineTo(2.25, 15)
        path.closeSubpath()
        painter.setBrush(QColor(color.red(), color.green(), color.blue(), 36))
        painter.drawPath(path)
        painter.drawLine(2.75, 7.25, 15.5, 7.25)
    elif node_type == "table":
        painter.drawRoundedRect(QRectF(2.5, 2.5, 13, 13), 1, 1)
        painter.drawLine(2.5, 6.5, 15.5, 6.5)
        painter.drawLine(2.5, 10.5, 15.5, 10.5)
        painter.drawLine(6.75, 2.5, 6.75, 15.5)
        painter.drawLine(11, 2.5, 11, 15.5)
    elif node_type == "view":
        eye = QPainterPath()
        eye.moveTo(2.5, 9)
        eye.quadTo(9, 2.5, 15.5, 9)
        eye.quadTo(9, 15.5, 2.5, 9)
        painter.drawPath(eye)
        painter.setBrush(color)
        painter.drawEllipse(QRectF(6.5, 6.5, 5, 5))
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QRectF(8, 8, 2, 2))
    elif node_type == "saved_query":
        painter.drawRoundedRect(QRectF(3, 1.75, 12, 14.5), 1, 1)
        painter.drawLine(5.25, 5, 12.75, 5)
        painter.drawLine(5.25, 7.5, 12.75, 7.5)
        painter.drawLine(5.25, 10, 9, 10)
        painter.drawLine(5.25, 12.5, 11, 12.5)
    elif node_type == "column":
        painter.drawRoundedRect(QRectF(3, 2, 12, 14), 1, 1)
        painter.drawLine(7, 2.5, 7, 15.5)
        painter.drawLine(9, 5, 13, 5)
        painter.drawLine(9, 8, 13, 8)
        painter.drawLine(9, 11, 13, 11)
    else:
        painter.drawRoundedRect(QRectF(2.5, 2.5, 13, 13), 2, 2)

    painter.end()
    icon = QIcon(image)
    _TREE_ICON_CACHE[cache_key] = icon
    return icon


# ---------- 元数据加载线程 ----------
class _MetadataWorker(QThread):
    """后台执行元数据/数据查询的线程，通过信号回主线程

    kind 取值:
      "databases"  -> args=(config,)
      "tables"     -> args=(config, database)
      "views"      -> args=(config, database)
      "columns"    -> args=(config, database, table)
      "preview"    -> args=(config, database, table)
    """
    finished_signal = Signal(object, object)  # (ok, payload_or_error)

    def __init__(self, kind: str, args: tuple, parent=None):
        super().__init__(parent)
        self._kind = kind
        self._args = args

    def run(self):
        try:
            if self._kind == "databases":
                ok, payload = ConnectionManager.list_databases(self._args[0])
            elif self._kind == "tables":
                ok, payload = ConnectionManager.list_tables(
                    self._args[0], self._args[1]
                )
            elif self._kind == "views":
                ok, payload = ConnectionManager.list_views(
                    self._args[0], self._args[1]
                )
            elif self._kind == "columns":
                ok, payload = ConnectionManager.get_table_columns(*self._args)
            else:
                ok, payload = False, "未知查询类型"

            self.finished_signal.emit(ok, payload)
        except Exception as e:
            self.finished_signal.emit(False, f"加载失败: {e}")


# ---------- 连接测试线程（用于"连接"动作：验证并打开连接） ----------
class _ConnectWorker(QThread):
    """后台执行 test_connection，用于「连接」动作"""
    finished_signal = Signal(bool, str)

    def __init__(self, config: ConnectionConfig, parent=None):
        super().__init__(parent)
        self._config = config

    def run(self):
        ok, msg = ConnectionManager.test_connection(self._config)
        self.finished_signal.emit(ok, msg)


class _GlobalObjectSearchWorker(QThread):
    finished_signal = Signal(object, object)

    def __init__(self, connections, terms, parent=None, catalog_cache=None):
        super().__init__(parent)
        self._connections = [
            (connection_id, name, ConnectionConfig.from_dict(config.to_dict()), connected)
            for connection_id, name, config, connected in connections
        ]
        self._catalog_cache = catalog_cache
        self._terms = list(terms)
        self._cancel_event = threading.Event()
        self.cancelled = False
        self.results = []
        self.errors = []

    def request_cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def _cancelled(self):
        return self._cancel_event.is_set() or self.isInterruptionRequested()

    def _matches(self, value):
        normalized = str(value or "").casefold()
        return all(term in normalized for term in self._terms)

    def _read_metadata(self, config_key, kind, database, loader):
        if self._catalog_cache is None:
            return loader()
        return self._catalog_cache.read((config_key, kind, database), loader)

    def run(self):
        results = []
        errors = []
        for connection_id, connection_name, config, _connected in self._connections:
            if self._cancelled():
                break
            connection_hit = self._matches(connection_name)
            config_key = connection_metadata_key(config)
            ok, databases = self._read_metadata(
                config_key, "databases", "",
                lambda: ConnectionManager.list_databases(config),
            )
            if not ok:
                errors.append(f"{connection_name}: {databases}")
                databases = []
            if config.databases:
                allowed = set(config.databases)
                selected = [database for database in databases if database in allowed]
                if selected or config.db_type != "postgresql":
                    databases = selected
            matched_databases = []
            for database in databases:
                if self._cancelled():
                    break
                path = f"{connection_name} {database}"
                database_hit = self._matches(path)
                tables_ok, tables = self._read_metadata(
                    config_key, "tables", database,
                    lambda: ConnectionManager.list_tables(config, database),
                )
                if not tables_ok:
                    errors.append(f"{connection_name}/{database} 表: {tables}")
                    tables = []
                if self._cancelled():
                    break
                views_ok, views = self._read_metadata(
                    config_key, "views", database,
                    lambda: ConnectionManager.list_views(config, database),
                )
                if not views_ok:
                    errors.append(f"{connection_name}/{database} 视图: {views}")
                    views = []
                matched_tables = [
                    str(table) for table in tables
                    if self._matches(f"{path} {table}")
                ]
                matched_views = [
                    str(view) for view in views
                    if self._matches(f"{path} {view}")
                ]
                if database_hit or matched_tables or matched_views:
                    matched_databases.append({
                        "database": str(database),
                        "database_hit": database_hit,
                        "tables": matched_tables,
                        "views": matched_views,
                    })
            if connection_hit or matched_databases:
                results.append({
                    "connection_id": connection_id,
                    "connection_name": connection_name,
                    "config": config,
                    "connection_hit": connection_hit,
                    "databases": matched_databases,
                })
        self.cancelled = self._cancelled()
        self.results = results
        self.errors = errors
        self.finished_signal.emit(results, errors)


class _DragDropTree(QTreeWidget):
    """支持拖拽分组/连接节点到其它分组（或根）的树控件。

    仅 folder 与 connection 可作为拖拽源；仅 folder 与空白根区域可作为落点。
    底层数据移动由 TreePanel 通过回调完成，控件本身不直接改数据模型，
    而是把 `(source_node_id, target_folder_id)` 交给外部处理，避免
    QTreeWidgetItem 结构与其背后的 TreeNode 数据不一致。
    """
    drop_requested = Signal(str, str)  # (source_node_id, target_folder_id)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._can_drop_cb = lambda source_id, target_id: True
        self._drop_highlight_item = None
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)

    def set_drop_policy(self, can_drop_cb):
        """注入落点合法性校验回调，供 dragMove/drop 时判断是否可放置。"""
        self._can_drop_cb = can_drop_cb

    def startDrag(self, actions):
        """仅允许 folder / connection 作为拖拽源，携带节点 ID。"""
        item = self.currentItem()
        if item is None:
            selected = self.selectedItems()
            if not selected:
                return
            item = selected[0]
        node_type = item.data(0, ROLE_NODE_TYPE)
        node_id = item.data(0, ROLE_NODE_ID)
        if node_type not in ("folder", "connection") or not node_id:
            return
        mime = QMimeData()
        mime.setData(_MIME_NODE_ID, node_id.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.MoveAction)

    def _source_id(self, event) -> str:
        mime = event.mimeData()
        if mime is None or not mime.hasFormat(_MIME_NODE_ID):
            return ""
        return bytes(mime.data(_MIME_NODE_ID)).decode("utf-8", "ignore")

    def _target_from_event(self, event):
        """返回 (target_item, target_id)。

        空白处 target_id='__root__'；拖到分组返回该分组 item 与 ID；
        拖到连接/浏览节点等非法目标时 target_id=None。
        """
        item = self.itemAt(event.position().toPoint())
        if item is None:
            return None, "__root__"
        if item.data(0, ROLE_NODE_TYPE) == "folder":
            return item, item.data(0, ROLE_NODE_ID)
        return None, None

    def dragEnterEvent(self, event):
        if event.mimeData() and event.mimeData().hasFormat(_MIME_NODE_ID):
            event.acceptProposedAction()
        else:
            event.ignore()
            self._clear_drop_highlight()

    def dragMoveEvent(self, event):
        if not (event.mimeData() and event.mimeData().hasFormat(_MIME_NODE_ID)):
            event.ignore()
            self._clear_drop_highlight()
            return
        source_id = self._source_id(event)
        target_item, target_id = self._target_from_event(event)
        if target_id is not None and self._can_drop_cb(source_id, target_id):
            event.acceptProposedAction()
            # 拖到分组时整行高亮，直观提示落点
            self._set_drop_highlight(target_item)
        else:
            event.ignore()
            self._clear_drop_highlight()

    def dropEvent(self, event):
        self._clear_drop_highlight()
        if not (event.mimeData() and event.mimeData().hasFormat(_MIME_NODE_ID)):
            event.ignore()
            return
        source_id = self._source_id(event)
        _, target_id = self._target_from_event(event)
        if target_id is None or source_id == target_id:
            event.ignore()
            return
        if not self._can_drop_cb(source_id, target_id):
            event.ignore()
            return
        event.setDropAction(Qt.MoveAction)
        event.accept()
        self.drop_requested.emit(source_id, target_id)

    def dragLeaveEvent(self, event):
        self._clear_drop_highlight()
        super().dragLeaveEvent(event)

    def _set_drop_highlight(self, item):
        if item is self._drop_highlight_item:
            return
        self._clear_drop_highlight()
        if item is None:
            return
        item.setBackground(0, QBrush(_COLOR_DROP_HIGHLIGHT))
        self._drop_highlight_item = item

    def _clear_drop_highlight(self):
        if self._drop_highlight_item is not None:
            self._drop_highlight_item.setBackground(0, QBrush())
            self._drop_highlight_item = None


class TreePanel(QWidget):
    """左侧树形面板"""

    # 当选中连接节点时发射信号
    connection_selected = Signal(str)  # connection_id

    # 连接状态变更信号（conn_id, is_connected）
    connection_state_changed = Signal(str, bool)

    # 请求新建查询：(connection_id, database, sql, tab_title)
    new_query_requested = Signal(str, str, str, str)

    # 双击表/视图节点时发射，请求主面板显示数据
    # (connection_id, database, table)
    view_table_data = Signal(str, str, str)

    # 单击/双击表/视图节点时发射，请求右侧面板显示表结构
    view_table_info = Signal(str, str, str)

    # 打开已保存查询：(query_id)
    open_saved_query_requested = Signal(str)

    def __init__(
        self,
        tree_manager: TreeManager,
        saved_query_manager: SavedQueryManager | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._tree_mgr = tree_manager
        self._saved_query_mgr = saved_query_manager

        # 监听数据变更
        self._tree_mgr.on_changed(self._on_tree_data_changed)

        # 已懒加载过的 browse 节点项集合（QTreeWidgetItem 内存引用，避免重复加载）
        self._loaded_items: set = set()
        # 运行中的 worker 列表，防止被 GC
        self._workers: list = []
        # 已连接的连接 ID 集合（运行时状态，不持久化）
        self._connected_ids: set = set()
        # "正在连接中" 的连接 ID 集合（防止重复点击）
        self._connecting_ids: set = set()
        self._global_search_worker = None
        self._catalog_cache = MetadataCache()
        self._global_search_generation = 0
        self._global_search_root = None
        self._global_search_pending = False
        self._shutting_down = False

        self._setup_ui()
        self._rebuild_tree()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(0)

        self.tree = _DragDropTree()
        self.tree.set_drop_policy(self._drag_can_drop)
        self.tree.drop_requested.connect(self._on_drag_drop)
        self.tree.setColumnCount(1)
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(22)
        self.tree.setAnimated(True)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.itemCollapsed.connect(self._on_item_collapsed)

        # 支持右键点击空白区域
        self.tree.setSelectionMode(QTreeWidget.ExtendedSelection)

        layout.addWidget(self.tree, 1)

        self._setup_search_bar(layout)

    def _setup_search_bar(self, parent_layout: QVBoxLayout):
        """底部搜索框"""
        bar = QWidget()
        bar.setObjectName("searchBar")
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(6, 4, 4, 4)
        bar_layout.setSpacing(4)

        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("searchBox")
        self.search_edit.setPlaceholderText("筛选连接 / 库 / 表 / 视图…（空格分隔多词）")
        self.search_edit.setClearButtonEnabled(False)
        self._search_filter_timer = QTimer(self)
        self._search_filter_timer.setSingleShot(True)
        self._search_filter_timer.setInterval(120)
        self._search_filter_timer.timeout.connect(self._apply_queued_search_filter)
        self._global_search_timer = QTimer(self)
        self._global_search_timer.setSingleShot(True)
        self._global_search_timer.setInterval(500)
        self._global_search_timer.timeout.connect(self._run_pending_global_search)
        self.search_edit.textChanged.connect(self._queue_search_filter)
        self.search_edit.returnPressed.connect(self._on_global_search)

        self.btn_clear = QPushButton("✕", bar)
        self.btn_clear.setObjectName("btnSearchClear")
        self.btn_clear.setFixedSize(22, 22)
        self.btn_clear.setCursor(Qt.PointingHandCursor)
        self.btn_clear.setToolTip("清除搜索")
        self.btn_clear.clicked.connect(self._clear_search)
        self.btn_clear.hide()

        # 用容器叠放，让清除按钮浮在输入框右侧
        wrap = QWidget()
        wrap_l = QHBoxLayout(wrap)
        wrap_l.setContentsMargins(0, 0, 0, 0)
        wrap_l.setSpacing(0)
        wrap_l.addWidget(self.search_edit, 1)
        wrap_l.addWidget(self.btn_clear, 0, Qt.AlignRight)

        bar_layout.addWidget(wrap, 1)

        self.btn_global_search = QPushButton("全库", bar)
        self.btn_global_search.setObjectName("btnGlobalTreeSearch")
        self.btn_global_search.setToolTip("搜索所有已保存连接中的数据库、表和视图")
        self.btn_global_search.setCursor(Qt.PointingHandCursor)
        self.btn_global_search.clicked.connect(self._on_global_search)
        bar_layout.addWidget(self.btn_global_search, 0)

        # 命中数量计数显示
        self.search_count_label = QLabel("", bar)
        self.search_count_label.setObjectName("searchCount")
        self.search_count_label.setStyleSheet("color:#888; font-size:12px;")
        self.search_count_label.hide()
        bar_layout.addWidget(self.search_count_label, 0)

        parent_layout.addWidget(bar)

        # 记忆过滤关键词，空格分隔时按 AND 方式匹配。
        self._filter_keyword = ""
        self._filter_terms: list[str] = []

    # ==================== 树重建 ====================

    def _rebuild_tree(self):
        """从 TreeManager 重新构建整个 QTreeWidget"""
        self._invalidate_global_search()
        self.tree.blockSignals(True)
        self.tree.clear()

        # 展开状态记忆：记录哪些节点之前是展开的
        expanded_ids = set()
        if hasattr(self, '_expanded_ids'):
            expanded_ids = self._expanded_ids
        self._expanded_ids = set()

        # 重置已加载浏览项集合
        self._loaded_items = set()

        for child in self._tree_mgr.get_top_level_items():
            self._add_tree_node(child, None, expanded_ids)

        self.tree.blockSignals(False)
        if self._filter_keyword:
            self._apply_filter()

    def _add_tree_node(
        self,
        node: TreeNode,
        parent_item: QTreeWidgetItem | None,
        expanded_ids: set,
    ):
        """递归添加节点到 QTreeWidget（仅持久型 + 已展开的浏览型子节点）"""
        if parent_item is None:
            item = QTreeWidgetItem(self.tree)
        else:
            item = QTreeWidgetItem(parent_item)

        self._update_item_display(item, node)

        # 恢复展开状态
        if node.id in expanded_ids:
            item.setExpanded(True)
            self._expanded_ids.add(node.id)

        # 递归添加子节点（持久型直接遍历；连接节点的浏览型子节点此时为空）
        if node.is_folder():
            for child in node.children:
                if child.type in ("folder", "connection"):
                    self._add_tree_node(child, item, expanded_ids)
            # 默认展开第一层
            if parent_item is None:
                item.setExpanded(True)
                self._expanded_ids.add(node.id)

    def _update_item_display(self, item: QTreeWidgetItem, node: TreeNode):
        """更新单个 QTreeWidgetItem 的显示"""
        # 存储节点数据
        item.setData(0, ROLE_NODE_ID, node.id)
        item.setData(0, ROLE_NODE_TYPE, node.type)

        if node.is_folder():
            item.setText(0, node.name)
            self._set_tree_icon(item, "folder")
            item.setData(0, ROLE_DB_TYPE, "")
            item.setData(0, ROLE_CONFIG, None)
            item.setData(0, ROLE_META, {})
            item.setForeground(0, QBrush(_COLOR_DEFAULT))
            # 分组支持子节点展开
            item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        elif node.is_connection():
            # 根据数据库类型显示不同图标
            db_type = node.connection.db_type if node.connection else "mysql"
            connected = self._is_connected(node.id)
            dot = _STATUS_DOT_ON if connected else _STATUS_DOT_OFF
            item.setText(0, f"{dot}  {node.name}")
            self._set_tree_icon(item, "connection", db_type)
            item.setData(0, ROLE_DB_TYPE, db_type)
            item.setData(0, ROLE_CONFIG, node.connection)
            item.setData(0, ROLE_META, {})
            # 已连接时整行使用绿色，状态点和连接名都会清晰显示。
            color = _COLOR_CONNECTED if connected else _COLOR_DISCONNECTED
            item.setForeground(0, QBrush(color))
            item.setFont(0, _BOLD_FONT if connected else _NORMAL_FONT)
            # 连接节点支持展开浏览（库列表）
            item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

            # 提示文本
            conn = node.connection
            tooltip = (
                f"{DB_TYPE_LABELS.get(conn.db_type, conn.db_type)}\n"
                f"{conn.host}:{conn.port}"
            )
            if conn.database:
                database_label = (
                    "数据库" if conn.db_type == "postgresql"
                    else _level_label_for(conn.db_type)
                )
                tooltip += f"\n{database_label}: {conn.database}"
            tooltip += (
                "  ● 已连接（双击/展开浏览库表）" if connected
                else "  ○ 未连接（双击或展开以连接）"
            )
            item.setToolTip(0, tooltip)
        else:
            # 浏览型节点（database / tables_folder / views_folder / table / view / column）
            self._update_browsable_display(item, node)

    def _update_browsable_display(self, item: QTreeWidgetItem, node: TreeNode):
        """浏览型节点的显示"""
        if node.type == "tables_folder":
            item.setText(0, "表")
        elif node.type == "views_folder":
            item.setText(0, "视图")
        elif node.type == "queries_folder":
            item.setText(0, "查询")
        else:
            item.setText(0, node.name)
        self._set_tree_icon(item, node.type)

        item.setData(0, ROLE_DB_TYPE, "")
        item.setData(0, ROLE_CONFIG, None)
        item.setData(0, ROLE_META, node.meta)
        item.setForeground(0, QBrush(_COLOR_DEFAULT))

        # database / tables_folder / views_folder 都可再展开
        if node.type in (
            "database", "tables_folder", "views_folder", "queries_folder"
        ):
            item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        else:
            item.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicator)

    # ---------- 浏览型节点的 UI 辅助 ----------

    def _make_browsable_item(
        self,
        parent_item: QTreeWidgetItem,
        browse_type: str,
        name: str,
        meta: dict,
    ) -> QTreeWidgetItem:
        """在 parent_item 下创建并列出一个浏览型 QTreeWidgetItem"""
        node_meta = dict(meta)
        node_meta["type"] = browse_type
        node_meta.setdefault("name", name)
        child = QTreeWidgetItem(parent_item)
        child.setData(0, ROLE_NODE_TYPE, browse_type)
        child.setData(0, ROLE_META, node_meta)
        child.setData(0, ROLE_CONFIG, None)
        child.setData(0, ROLE_DB_TYPE, "")
        child.setData(0, ROLE_NODE_ID, "")
        child.setForeground(0, QBrush(_COLOR_DEFAULT))

        if browse_type == "tables_folder":
            child.setText(0, "表")
            child.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        elif browse_type == "views_folder":
            child.setText(0, "视图")
            child.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        elif browse_type == "queries_folder":
            child.setText(0, "查询")
            child.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        elif browse_type == "database":
            child.setText(0, name)
            child.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        elif browse_type == "table":
            child.setText(0, name)
            child.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicator)
        elif browse_type == "view":
            child.setText(0, name)
            child.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicator)
        elif browse_type == "saved_query":
            child.setText(0, name)
            child.setToolTip(0, node_meta.get("sql", ""))
            child.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicator)
        else:
            child.setText(0, name)
            child.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicator)
        self._set_tree_icon(child, browse_type)

        return child

    def _set_loading(self, parent_item: QTreeWidgetItem):
        """在 parent_item 下插入一个"加载中…"占位项"""
        loading = QTreeWidgetItem(parent_item)
        loading.setText(0, " ⏳ 加载中…")
        loading.setData(0, ROLE_NODE_TYPE, "_loading")
        loading.setForeground(0, QBrush(_COLOR_DISCONNECTED))
        return loading

    def _clear_children(self, item: QTreeWidgetItem):
        """清空 item 的所有子项"""
        while item.childCount() > 0:
            item.removeChild(item.child(0))

    def _item_name(self, item: QTreeWidgetItem) -> str:
        """Return a stable object name independent of its display icon."""
        node_type = item.data(0, ROLE_NODE_TYPE)
        meta = item.data(0, ROLE_META) or {}
        keys = {
            "database": "database",
            "table": "table",
            "view": "view",
            "saved_query": "name",
        }
        key = keys.get(node_type)
        if key and meta.get(key):
            return str(meta[key])
        if node_type == "connection":
            if meta.get("name"):
                return str(meta["name"])
            conn_id = item.data(0, ROLE_NODE_ID)
            node = self._tree_mgr.find_node(conn_id) if conn_id else None
            if node and node.is_connection():
                return node.name
            return item.text(0).strip().lstrip("○●◐ ").strip()
        return item.text(0).strip()

    # ==================== 连接状态 ====================

    def _is_connected(self, conn_id: str) -> bool:
        return conn_id in self._connected_ids

    def _connect(self, conn_id: str):
        """连接动作：后台 test_connection，成功后置为已连接、刷新图标、自动展开列库"""
        if conn_id in self._connected_ids or conn_id in self._connecting_ids:
            return
        node = self._tree_mgr.find_node(conn_id)
        if node is None or not node.is_connection():
            return

        self._connecting_ids.add(conn_id)
        config = node.connection
        worker = _ConnectWorker(config, self)
        self._workers.append(worker)

        def _on_result(ok: bool, msg: str):
            self._connecting_ids.discard(conn_id)
            try:
                self._workers.remove(worker)
            except ValueError:
                pass
            if self._shutting_down:
                return
            if not ok:
                show_connection_failure(self, config, msg)
                return
            # 成功：置为已连接
            self._connected_ids.add(conn_id)
            item = self._find_tree_item_by_conn_id(conn_id)
            if item is not None:
                self._refresh_connection_text(item, connected=True)
                # 自动展开并懒加载库列表
                item.setExpanded(True)
                self._refresh_connection_children(item)
            self.connection_selected.emit(conn_id)
            self.connection_state_changed.emit(conn_id, True)

        worker.finished_signal.connect(_on_result)
        worker.start()

    def _disconnect(self, conn_id: str):
        """断开连接：清状态、清空浏览子节点、图标变灰"""
        if conn_id not in self._connected_ids:
            return
        self._connected_ids.discard(conn_id)
        ConnectionManager.close_connection(conn_id)

        item = self._find_tree_item_by_conn_id(conn_id)
        if item is not None:
            # 清空已加载的浏览子节点，恢复未展开状态
            self._clear_children(item)
            self._loaded_items.discard(item)
            self._expanded_ids.discard(conn_id)
            self._refresh_connection_text(item, connected=False)
            item.setExpanded(False)
        self.connection_state_changed.emit(conn_id, False)

    def _refresh_connection_text(
        self, item: QTreeWidgetItem, connected: bool
    ):
        """仅更新连接节点的文本与颜色（保留名称）"""
        node_id = item.data(0, ROLE_NODE_ID)
        node = self._tree_mgr.find_node(node_id) if node_id else None
        if node is None or not node.is_connection():
            return
        db_type = node.connection.db_type if node.connection else "mysql"
        dot = _STATUS_DOT_ON if connected else _STATUS_DOT_OFF
        item.setText(0, f"{dot}  {node.name}")
        self._set_tree_icon(item, "connection", db_type)
        color = _COLOR_CONNECTED if connected else _COLOR_DISCONNECTED
        item.setForeground(0, QBrush(color))
        # 已连接加粗 / 断开恢复正常
        item.setFont(0, _BOLD_FONT if connected else _NORMAL_FONT)
        # 同步 tooltip 状态行
        conn = node.connection
        tooltip = (
            f"{DB_TYPE_LABELS.get(conn.db_type, conn.db_type)}\n"
            f"{conn.host}:{conn.port}"
        )
        if conn.database:
                database_label = (
                    "数据库" if conn.db_type == "postgresql"
                    else _level_label_for(conn.db_type)
                )
                tooltip += f"\n{database_label}: {conn.database}"
        tooltip += (
            "  ● 已连接（双击/展开浏览库表）" if connected
            else "  ○ 未连接（双击或展开以连接）"
        )
        item.setToolTip(0, tooltip)

    def _find_tree_item_by_conn_id(self, conn_id: str) -> QTreeWidgetItem | None:
        """在 QTreeWidget 中找到指定连接 ID 的顶层或连接项"""
        def _walk(parent: QTreeWidgetItem):
            for i in range(parent.childCount()):
                it = parent.child(i)
                if (it.data(0, ROLE_NODE_TYPE) == "connection"
                        and it.data(0, ROLE_NODE_ID) == conn_id):
                    return it
                r = _walk(it)
                if r:
                    return r
            return None

        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if (it.data(0, ROLE_NODE_TYPE) == "connection"
                    and it.data(0, ROLE_NODE_ID) == conn_id):
                return it
            r = _walk(it)
            if r:
                return r
        return None

    # ==================== 元数据查询调度 ====================

    def _start_metadata_worker(
        self, kind: str, args: tuple, on_ok, on_err=None
    ) -> None:
        """启动一个后台元数据查询线程"""
        worker = _MetadataWorker(kind, args, self)
        self._workers.append(worker)

        def _on_result(ok: bool, payload):
            # 完成后从列表移除
            try:
                self._workers.remove(worker)
            except ValueError:
                pass
            if self._shutting_down:
                return
            if ok:
                on_ok(payload)
            elif on_err:
                on_err(payload)
            else:
                QMessageBox.warning(self, "加载失败", str(payload))

        worker.finished_signal.connect(_on_result)
        worker.start()

    def _refresh_connection_children(self, item: QTreeWidgetItem):
        """刷新连接节点下的数据库列表"""
        config = item.data(0, ROLE_CONFIG)
        if config is None:
            return
        self._clear_children(item)
        self._loaded_items.discard(item)
        self._set_loading(item)

        # 恢复 item 展开态
        self.tree.blockSignals(True)
        item.setExpanded(True)
        self.tree.blockSignals(False)

        def _ok(db_names):
            self._clear_children(item)
            # 若连接配置了限定展示的数据库列表，则只展示勾选的库
            allowed = set(config.databases) if config.databases else None
            if (
                config.db_type == "postgresql"
                and allowed is not None
                and not any(name in allowed for name in db_names)
            ):
                allowed = None
            for db in db_names:
                if allowed is not None and db not in allowed:
                    continue
                meta = {"database": db, "type": "database"}
                self._make_browsable_item(item, "database", db, meta)
            self._loaded_items.add(item)
            # 重新对底层数据赋 config（QTreeWidgetItem 重置后需恢复引用）
            item.setData(0, ROLE_CONFIG, config)
            # 应用过滤
            self._apply_filter()

        self._start_metadata_worker("databases", (config,), _ok)

    def _refresh_database_children(self, item: QTreeWidgetItem):
        """刷新数据库节点：填入【表】/【视图】/【查询】三个分组。"""
        config = item.parent().data(0, ROLE_CONFIG) if item.parent() else None
        meta = item.data(0, ROLE_META) or {}
        database = meta.get("database", "")
        if config is None or not database:
            return

        self._clear_children(item)
        self._loaded_items.discard(item)
        # 先放两个分组占位（每个分组展开时再各自懒加载）
        tf = self._make_browsable_item(item, "tables_folder", "表", {"database": database})
        vf = self._make_browsable_item(item, "views_folder", "视图", {"database": database})
        qf = self._make_browsable_item(item, "queries_folder", "查询", {"database": database})
        self._loaded_items.add(item)
        # 自动展开数据库节点
        self.tree.blockSignals(True)
        item.setExpanded(True)
        self.tree.blockSignals(False)
        # 不自动展开表/视图分组，让用户点开
        # 若正在过滤，两个分组默认保留可见
        self._apply_filter()

    def _refresh_folder_children(self, item: QTreeWidgetItem, is_views: bool):
        """刷新【表】/【视图】分组的子节点"""
        db_item = item.parent()
        if db_item is None:
            return
        conn_item = db_item.parent()
        if conn_item is None:
            return
        config = conn_item.data(0, ROLE_CONFIG)
        meta = db_item.data(0, ROLE_META) or {}
        database = meta.get("database", "")
        if config is None or not database:
            return

        kind = "views" if is_views else "tables"
        self._clear_children(item)
        self._loaded_items.discard(item)
        self._set_loading(item)
        self.tree.blockSignals(True)
        item.setExpanded(True)
        self.tree.blockSignals(False)

        def _ok(names):
            self._clear_children(item)
            browse_type = "view" if is_views else "table"
            for n in names:
                m = {"database": database, browse_type: n}
                self._make_browsable_item(item, browse_type, n, m)
            self._loaded_items.add(item)
            self._apply_filter()

        self._start_metadata_worker(kind, (config, database), _ok)

    def _refresh_queries_children(self, item: QTreeWidgetItem):
        """刷新本地保存的查询列表，无需访问数据库。"""
        db_item = item.parent()
        conn_item = db_item.parent() if db_item is not None else None
        if db_item is None or conn_item is None:
            return
        conn_id = conn_item.data(0, ROLE_NODE_ID) or ""
        db_meta = db_item.data(0, ROLE_META) or {}
        database = db_meta.get("database", "")
        self._clear_children(item)
        if self._saved_query_mgr is not None:
            for query in self._saved_query_mgr.list_queries(conn_id, database):
                self._make_browsable_item(
                    item,
                    "saved_query",
                    query.name,
                    {
                        "query_id": query.id,
                        "connection_id": query.connection_id,
                        "database": query.database,
                        "sql": query.sql,
                    },
                )
        self._loaded_items.add(item)
        self.tree.blockSignals(True)
        item.setExpanded(True)
        self.tree.blockSignals(False)
        self._apply_filter()

    def refresh_saved_queries(self, connection_id: str, database: str):
        """保存或删除后刷新当前树中匹配的“查询”分组。"""
        def _walk(item: QTreeWidgetItem):
            if item.data(0, ROLE_NODE_TYPE) == "queries_folder":
                db_item = item.parent()
                conn_item = db_item.parent() if db_item is not None else None
                db_meta = db_item.data(0, ROLE_META) if db_item is not None else {}
                if (
                    conn_item is not None
                    and conn_item.data(0, ROLE_NODE_ID) == connection_id
                    and (db_meta or {}).get("database") == database
                ):
                    self._refresh_queries_children(item)
                    return
            for index in range(item.childCount()):
                _walk(item.child(index))

        for index in range(self.tree.topLevelItemCount()):
            _walk(self.tree.topLevelItem(index))

    def _load_columns(self, item: QTreeWidgetItem):
        """加载表/视图的字段列表（懒加载）"""
        parent_item = item.parent()
        if parent_item is None:
            return
        # 找到连接节点
        db_item = parent_item.parent()
        if db_item is None:
            return
        conn_item = db_item.parent()
        if conn_item is None:
            return
        config = conn_item.data(0, ROLE_CONFIG)
        db_meta = db_item.data(0, ROLE_META) or {}
        database = db_meta.get("database", "")
        meta = item.data(0, ROLE_META) or {}
        table = meta.get("table") or meta.get("view") or self._item_name(item)
        if config is None or not database:
            return

        self._clear_children(item)
        self._set_loading(item)
        self.tree.blockSignals(True)
        item.setExpanded(True)
        self.tree.blockSignals(False)

        def _ok(cols):
            self._clear_children(item)
            item.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicator)
            info = QTreeWidgetItem(item)
            info.setText(0, f" {len(cols)} 列")
            info.setData(0, ROLE_NODE_TYPE, "_info")
            for c in cols:
                col_text = f"    {c['name']}  {c.get('type', '')}".rstrip()
                ci = QTreeWidgetItem(item)
                ci.setText(0, col_text)
                ci.setData(0, ROLE_NODE_TYPE, "column")
            self._loaded_items.add(item)

        self._start_metadata_worker("columns", (config, database, table), _ok)

    # ==================== 展开事件（懒加载） ====================

    def _on_item_expanded(self, item: QTreeWidgetItem):
        """节点展开时触发懒加载"""
        # 过滤模式下不触发懒加载干扰；插入子项时主动 setExpanded 已 blockSignals
        if self._filter_keyword:
            return

        if item in self._loaded_items:
            return  # 已加载过

        node_type = item.data(0, ROLE_NODE_TYPE)
        config = item.data(0, ROLE_CONFIG)

        if node_type == "connection":
            # 未连接时直接连接；连接成功后会自动展开并懒加载库列表
            conn_id = item.data(0, ROLE_NODE_ID)
            if not self._is_connected(conn_id):
                # 暂时收起，连接成功后再展开（避免空壳展开）
                self.tree.blockSignals(True)
                item.setExpanded(False)
                self.tree.blockSignals(False)
                if conn_id not in self._connecting_ids:
                    self._connect(conn_id)
                return
            self._refresh_connection_children(item)
        elif node_type == "database":
            self._refresh_database_children(item)
        elif node_type == "tables_folder":
            self._refresh_folder_children(item, is_views=False)
        elif node_type == "views_folder":
            self._refresh_folder_children(item, is_views=True)
        elif node_type == "queries_folder":
            self._refresh_queries_children(item)
        elif node_type in ("table", "view"):
            self._load_columns(item)

    def _on_item_collapsed(self, item: QTreeWidgetItem):
        """收起连接时记录状态（不卸载数据，保留已加载数据以便再展开）"""
        conn_id = item.data(0, ROLE_NODE_ID) if item.data(0, ROLE_NODE_TYPE) == "connection" else None
        if conn_id:
            self._expanded_ids.discard(conn_id)

    # ==================== 数据变更回调 ====================

    def _on_tree_data_changed(self):
        """TreeManager 数据变更时重建树"""
        self._save_expanded_state()
        self._rebuild_tree()

    def _save_expanded_state(self):
        """保存所有展开节点的 ID"""
        expanded = set()

        def _collect(item: QTreeWidgetItem):
            if item.isExpanded():
                node_id = item.data(0, ROLE_NODE_ID)
                if node_id:
                    expanded.add(node_id)
            for i in range(item.childCount()):
                _collect(item.child(i))

        for i in range(self.tree.topLevelItemCount()):
            _collect(self.tree.topLevelItem(i))

        self._expanded_ids = expanded

    # ==================== 右键菜单 ====================

    def _on_context_menu(self, pos):
        """显示右键菜单"""
        item = self.tree.itemAt(pos)
        menu = QMenu(self)

        if item is None:
            menu.addAction("🔌 新建连接", self._on_new_connection_at_root)
            menu.addAction("📁 新建分组", self._on_new_folder_at_root)
        else:
            node_type = item.data(0, ROLE_NODE_TYPE)
            node_id = item.data(0, ROLE_NODE_ID)

            if node_type == "folder":
                self._build_folder_menu(menu, item, node_id)
            elif node_type == "connection":
                self._build_connection_menu(menu, item, node_id)
            elif node_type == "database":
                context = self._query_context_for_item(item)
                if context:
                    menu.addAction("✏️ 新建查询", lambda c=context: self._emit_new_query(c))
                    menu.addSeparator()
                menu.addAction("🔄 刷新", lambda: self._refresh_database_children(item))
            elif node_type in ("tables_folder", "views_folder"):
                is_views = node_type == "views_folder"
                menu.addAction("🔄 刷新", lambda: self._refresh_folder_children(item, is_views))
            elif node_type == "queries_folder":
                context = self._query_context_for_item(item.parent())
                if context:
                    menu.addAction(
                        "✏️ 新建查询", lambda c=context: self._emit_new_query(c)
                    )
                    menu.addSeparator()
                menu.addAction("🔄 刷新", lambda: self._refresh_queries_children(item))
            elif node_type in ("table", "view"):
                self._build_browse_leaf_menu(menu, item)
            elif node_type == "saved_query":
                query_id = (item.data(0, ROLE_META) or {}).get("query_id", "")
                menu.addAction(
                    "📝 打开查询",
                    lambda qid=query_id: self.open_saved_query_requested.emit(qid),
                )
                menu.addSeparator()
                menu.addAction(
                    "🗑️ 删除",
                    lambda qid=query_id, it=item: self._delete_saved_query(qid, it),
                )
            elif node_type in ("column", "_info", "_loading"):
                pass  # 这些项不弹菜单

        if menu.actions():
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _build_folder_menu(self, menu: QMenu, item: QTreeWidgetItem, node_id: str):
        node = self._tree_mgr.find_node(node_id)
        can_add_folder = node is not None and node.get_depth() < MAX_FOLDER_DEPTH

        act_new_folder = menu.addAction("📁 新建子分组", lambda: self._on_new_folder(node_id))
        act_new_folder.setEnabled(can_add_folder)
        if not can_add_folder:
            act_new_folder.setToolTip(
                f"已达到最大分组嵌套层数 ({MAX_FOLDER_DEPTH} 层)"
            )

        menu.addAction("🔌 新建连接", lambda: self._on_new_connection(node_id))
        menu.addSeparator()
        menu.addAction("✏️ 重命名", lambda: self._on_rename(item, node_id))
        menu.addSeparator()
        delete_action = menu.addAction("🗑️ 删除", lambda: self._on_delete(node_id))
        delete_action.setObjectName("btnDelete")

    def _build_connection_menu(self, menu: QMenu, item: QTreeWidgetItem, node_id: str):
        connected = self._is_connected(node_id)
        level = _level_label_for(item.data(0, ROLE_DB_TYPE) or "mysql")

        refresh = menu.addAction(f"🔄 刷新{level}列表", lambda: self._refresh_connection_children(item))
        refresh.setEnabled(connected)
        if not connected:
            refresh.setToolTip("请先连接")

        if connected:
            menu.addAction("✏️ 新建查询", lambda: self._emit_new_query({
                "conn_id": node_id, "database": "", "table": "",
                "node_type": "connection", "connected": True,
            }))
            menu.addSeparator()
            menu.addAction("🔌 断开连接", lambda: self._disconnect(node_id))
        else:
            menu.addAction("🔌 连接", lambda: self._connect(node_id))

        menu.addSeparator()
        menu.addAction("📋 复制连接", lambda: self._on_duplicate_connection(node_id))
        menu.addAction("📂 移动到分组", lambda: self._on_move_connection_menu(item, node_id))
        menu.addSeparator()
        menu.addAction("✏️ 编辑连接", lambda: self._on_edit_connection(node_id))
        menu.addAction("⚡ 测试连接", lambda: self._on_test_connection_menu(node_id))
        menu.addSeparator()
        delete_action = menu.addAction("🗑️ 删除", lambda: self._on_delete(node_id))

    def _build_browse_leaf_menu(self, menu: QMenu, item: QTreeWidgetItem):
        meta = item.data(0, ROLE_META) or {}
        db_item = item.parent().parent() if (item.parent() and item.parent().parent()) else None
        conn_item = db_item.parent() if (db_item and db_item.parent()) else None
        conn_id = ""
        database = meta.get("database", "")
        if conn_item is not None and db_item is not None:
            conn_id = conn_item.data(0, ROLE_NODE_ID) or ""
            db_meta = db_item.data(0, ROLE_META) or {}
            if not database:
                database = db_meta.get("database", "")
        table = meta.get("table") or meta.get("view") or self._item_name(item)

        context = self._query_context_for_item(item)
        if context:
            menu.addAction("✏️ 新建查询", lambda c=context: self._emit_new_query(c))
            menu.addSeparator()
        menu.addAction("👁️ 查看数据", lambda: self._on_view_data(conn_id, database, table))
        menu.addAction("🔄 查看字段", lambda: self._load_columns(item))

    def _delete_saved_query(self, query_id: str, item: QTreeWidgetItem):
        if self._saved_query_mgr is None or not query_id:
            return
        reply = QMessageBox.question(
            self,
            "删除查询",
            f"确定删除查询“{self._item_name(item)}”吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes and self._saved_query_mgr.delete(query_id):
            parent = item.parent()
            if parent is not None:
                self._refresh_queries_children(parent)

    def _on_view_data(self, conn_id: str, database: str, table: str):
        """请求主面板显示表数据，并向右侧请求表结构"""
        if conn_id and database and table:
            self.view_table_data.emit(conn_id, database, table)
            self.view_table_info.emit(conn_id, database, table)

    def _on_view_info(self, conn_id: str, database: str, table: str):
        """仅请求右侧面板显示表结构（单击树时）"""
        if conn_id and database and table:
            self.view_table_info.emit(conn_id, database, table)

    def _query_context_for_item(self, item: QTreeWidgetItem) -> dict | None:
        """解析连接、数据库、表/视图节点的新建查询上下文。"""
        if item is None:
            return None
        node_type = item.data(0, ROLE_NODE_TYPE)

        if node_type == "connection":
            conn_id = item.data(0, ROLE_NODE_ID) or ""
            if not conn_id or not self._is_connected(conn_id):
                return None
            return {
                "conn_id": conn_id, "database": "", "table": "",
                "node_type": node_type, "connected": True,
            }

        if node_type == "database":
            conn_item = item.parent()
            if conn_item is None:
                return None
            conn_id = conn_item.data(0, ROLE_NODE_ID) or ""
            meta = item.data(0, ROLE_META) or {}
            database = meta.get("database", "")
            if not conn_id or not database or not self._is_connected(conn_id):
                return None
            return {
                "conn_id": conn_id, "database": database, "table": "",
                "node_type": node_type, "connected": True,
            }

        if node_type in ("tables_folder", "views_folder", "queries_folder"):
            db_item = item.parent()
            conn_item = db_item.parent() if db_item is not None else None
            if db_item is None or conn_item is None:
                return None
            conn_id = conn_item.data(0, ROLE_NODE_ID) or ""
            database = (db_item.data(0, ROLE_META) or {}).get("database", "")
            if not conn_id or not database or not self._is_connected(conn_id):
                return None
            return {
                "conn_id": conn_id, "database": database, "table": "",
                "node_type": node_type, "connected": True,
            }

        if node_type in ("table", "view"):
            folder_item = item.parent()
            db_item = folder_item.parent() if folder_item is not None else None
            conn_item = db_item.parent() if db_item is not None else None
            if db_item is None or conn_item is None:
                return None
            conn_id = conn_item.data(0, ROLE_NODE_ID) or ""
            db_meta = db_item.data(0, ROLE_META) or {}
            meta = item.data(0, ROLE_META) or {}
            database = meta.get("database") or db_meta.get("database", "")
            table = meta.get("table") or meta.get("view") or self._item_name(item)
            if not conn_id or not database or not table or not self._is_connected(conn_id):
                return None
            return {
                "conn_id": conn_id, "database": database, "table": table,
                "node_type": node_type, "connected": True,
            }
        return None

    def _emit_new_query(self, context: dict):
        """按节点上下文生成方言 SQL 并请求主窗口创建查询 Tab。"""
        conn_id = context.get("conn_id", "")
        database = context.get("database", "")
        table = context.get("table", "")
        config = self.get_connection_config(conn_id)
        if config is None or not self._is_connected(conn_id):
            return
        sql = (
            ConnectionManager.default_select_sql(config, database, table)
            if table else ""
        )
        title = table or (database if database else "查询")
        self.new_query_requested.emit(conn_id, database, sql, title)

    def get_selected_query_context(self) -> dict | None:
        """返回当前选中连接/数据库/表可用于新建查询的上下文。"""
        items = self.tree.selectedItems()
        if not items:
            return None
        return self._query_context_for_item(items[0])

    # ==================== 新建操作 ====================

    def _on_new_folder_at_root(self):
        """在根节点下新建分组。"""
        dlg = FolderDialog(self, title="新建分组")
        if dlg.exec() == FolderDialog.Accepted:
            name = dlg.get_folder_name()
            result = self._tree_mgr.add_folder(name, parent_id="__root__")
            if result is None:
                QMessageBox.warning(
                    self, "错误",
                    f"创建失败！已达到最大嵌套层数限制 ({MAX_FOLDER_DEPTH} 层)"
                )

    def _on_new_folder(self, parent_id: str):
        """在指定分组下新建子分组。"""
        remaining = self._tree_mgr.check_folder_depth(parent_id)
        if remaining <= 0:
            QMessageBox.warning(
                self, "嵌套限制",
                f"已达到最大分组嵌套层数 ({MAX_FOLDER_DEPTH} 层)，无法再创建子分组。"
            )
            return

        dlg = FolderDialog(self, title="新建子分组")
        if dlg.exec() == FolderDialog.Accepted:
            name = dlg.get_folder_name()
            self._tree_mgr.add_folder(name, parent_id=parent_id)

    def _on_new_connection_at_root(self):
        """不依赖分组，直接在根节点下新建数据库连接。"""
        self._on_new_connection("__root__")

    def _on_new_connection(self, parent_id: str = "__root__"):
        """在根节点或指定分组下新建数据库连接。"""
        dlg = ConnectionDialog(self)
        if dlg.exec() == ConnectionDialog.Accepted:
            config = dlg.get_config()
            self._tree_mgr.add_connection(config, parent_id=parent_id)

    # ==================== 编辑操作 ====================

    def _on_edit_connection(self, node_id: str):
        """编辑已有连接"""
        node = self._tree_mgr.find_node(node_id)
        if node is None or not node.is_connection():
            return

        current_folder_id = node.parent.id if node.parent else "__root__"
        folders = self._collect_folder_options()
        dlg = ConnectionDialog(
            self,
            config=node.connection,
            folders=folders,
            current_folder_id=current_folder_id,
        )
        if dlg.exec() == ConnectionDialog.Accepted:
            config = dlg.get_config()
            self._tree_mgr.update_connection(config)
            # 若编辑时修改了所属分组，则移动节点
            new_folder_id = dlg.get_parent_folder_id()
            if new_folder_id != current_folder_id:
                self._tree_mgr.move_node(node_id, new_folder_id)
            # 编辑后关闭其缓存的数据库连接，使后续浏览用新配置；并断开状态
            self._disconnect(node_id)
            ConnectionManager.close_connection(node_id)

    def _collect_folder_options(self) -> list[tuple[str, str]]:
        """收集所有分组选项 [(id, 缩进显示名), ...]，首项为根节点。"""
        options: list[tuple[str, str]] = [("__root__", "📁 根节点")]

        def _walk(node, depth: int):
            for child in node.children:
                if child.is_folder():
                    options.append(
                        (child.id, "  " * depth + "📁 " + child.name)
                    )
                    _walk(child, depth + 1)

        _walk(self._tree_mgr.root, 0)
        return options

    def _on_rename(self, item: QTreeWidgetItem, node_id: str):
        """重命名分组。"""
        node = self._tree_mgr.find_node(node_id)
        if node is None:
            return

        dlg = FolderDialog(self, title="重命名分组", default_name=node.name)
        if dlg.exec() == FolderDialog.Accepted:
            new_name = dlg.get_folder_name()
            self._tree_mgr.rename_node(node_id, new_name)

    def _on_delete(self, node_id: str):
        """删除节点"""
        node = self._tree_mgr.find_node(node_id)
        if node is None:
            return

        label = "分组" if node.is_folder() else "连接"
        msg = f"确定要删除{label} \"{node.name}\" 吗？"
        if node.is_folder() and node.children:
            msg += f"\n\n该分组下有 {len(node.children)} 个子项，将一并删除。"

        reply = QMessageBox.question(
            self, "确认删除", msg,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            if node.is_connection():
                self._disconnect(node_id)
                ConnectionManager.close_connection(node_id)
            self._tree_mgr.delete_node(node_id)

    def _on_duplicate_connection(self, node_id: str):
        """复制连接：打开编辑弹窗，预填复制配置，用户修改后保存。"""
        node = self._tree_mgr.find_node(node_id)
        if node is None or not node.is_connection():
            return
        src = node.connection
        new_config = ConnectionConfig(
            id=uuid.uuid4().hex[:8],
            name=src.name + " 副本",
            db_type=src.db_type,
            host=src.host,
            port=src.port,
            user=src.user,
            encrypted_password=src.encrypted_password,
            database=src.database,
            instance=src.instance,
            trust_server_certificate=src.trust_server_certificate,
            oracle_mode=src.oracle_mode,
            oracle_sid=src.oracle_sid,
            oracle_thick_mode=src.oracle_thick_mode,
            oracle_client_dir=src.oracle_client_dir,
            notes=src.notes,
            databases=list(src.databases),
        )
        current_folder_id = node.parent.id if node.parent else "__root__"
        folders = self._collect_folder_options()
        dlg = ConnectionDialog(
            self,
            config=new_config,
            folders=folders,
            current_folder_id=current_folder_id,
        )
        if dlg.exec() == ConnectionDialog.Accepted:
            config = dlg.get_config()
            parent_id = dlg.get_parent_folder_id() or "__root__"
            self._tree_mgr.add_connection(config, parent_id=parent_id)

    def _on_move_connection_menu(self, item: QTreeWidgetItem, node_id: str):
        """右键移动连接到分组：弹出子菜单列出所有分组。"""
        menu = QMenu(self)
        menu.addAction("📂 根节点", lambda nid=node_id: self._tree_mgr.move_node(nid, "__root__"))

        def _collect_folders(node, depth=0):
            for child in node.children:
                if child.is_folder():
                    prefix = "  " * depth
                    fid = child.id
                    name = child.name
                    menu.addAction(
                        f"{prefix}📁 {name}",
                        lambda nid=node_id, fid=fid: self._tree_mgr.move_node(nid, fid),
                    )
                    _collect_folders(child, depth + 1)

        _collect_folders(self._tree_mgr.root, 0)

        menu.exec(self.tree.viewport().mapToGlobal(
            self.tree.visualItemRect(item).bottomLeft()
        ))

    # ==================== 拖拽移动 ====================

    def _drag_can_drop(self, source_id: str, target_id: str) -> bool:
        """拖拽落点合法性校验。

        规则：
        - 不能拖到自身；
        - 目标必须是分组或根（空白区域即根）；
        - 不能拖到自身后代（避免循环引用）；
        - 分组移动需满足最大嵌套深度限制。
        """
        if not source_id or source_id == target_id:
            return False
        source = self._tree_mgr.find_node(source_id)
        if source is None:
            return False
        if target_id == "__root__":
            target = self._tree_mgr.root
        else:
            target = self._tree_mgr.find_node(target_id)
        if target is None or not target.is_folder():
            return False
        # 不能拖到自身后代（folder 才有后代；根节点不可能是某节点后代）避免循环引用
        if source.is_folder() and source.find_node_by_id(target_id) is not None:
            return False
        # 分组拖动需校验新位置的嵌套深度
        if source.is_folder():
            new_depth = target.get_depth() + 1 + self._max_folder_chain(source)
            if new_depth > MAX_FOLDER_DEPTH:
                return False
        return True

    def _max_folder_chain(self, node) -> int:
        """计算 node 向下最长的文件夹链长度（不含自身；用于拖拽深度校验）。"""
        deepest = 0
        for child in node.children:
            if child.is_folder():
                deepest = max(deepest, 1 + self._max_folder_chain(child))
        return deepest

    def _on_drag_drop(self, source_id: str, target_id: str):
        """执行拖拽移动。底层 move_node 会通过变更回调自动重建树。"""
        if not self._drag_can_drop(source_id, target_id):
            return
        if not self._tree_mgr.move_node(source_id, target_id):
            QMessageBox.warning(self, "移动失败", "无法移动到目标位置。")

    # ==================== 测试连接 ====================

    def _on_test_connection_menu(self, node_id: str):
        """从右键菜单测试连接"""
        node = self._tree_mgr.find_node(node_id)
        if node is None or not node.is_connection():
            return

        config = node.connection
        worker = _ConnectWorker(config, self)
        self._workers.append(worker)

        def _on_result(success: bool, message: str):
            try:
                self._workers.remove(worker)
            except ValueError:
                pass
            if self._shutting_down:
                return
            self._show_test_result(success, message, config)
            worker.deleteLater()

        worker.finished_signal.connect(_on_result)
        worker.start()

    def _show_test_result(
        self, success: bool, message: str, config: ConnectionConfig
    ):
        """显示测试连接结果（在主线程中）"""
        if success:
            QMessageBox.information(self, "连接成功", message)
        else:
            show_connection_failure(self, config, message)

    # ==================== 单击/双击 ====================

    def _on_item_clicked(self, item: QTreeWidgetItem, column: int):
        """单击节点：容器展开/收起，表/视图显示结构。"""
        node_type = item.data(0, ROLE_NODE_TYPE)

        # 可展开节点统一支持单击切换，避免必须双击小箭头。
        if node_type == "folder":
            item.setExpanded(not item.isExpanded())
            return

        if node_type == "connection":
            conn_id = item.data(0, ROLE_NODE_ID)
            if not self._is_connected(conn_id):
                self._connect(conn_id)
            else:
                self.connection_selected.emit(conn_id)
                item.setExpanded(not item.isExpanded())
            return

        if node_type == "database":
            if not item.isExpanded():
                if item not in self._loaded_items:
                    self._refresh_database_children(item)
                else:
                    item.setExpanded(True)
            elif item not in self._loaded_items:
                # 搜索过滤时自动展开但未加载 → 强制加载
                self._refresh_database_children(item)
            else:
                item.setExpanded(False)
            return

        if node_type in ("tables_folder", "views_folder", "queries_folder"):
            if not item.isExpanded():
                if item not in self._loaded_items:
                    if node_type == "queries_folder":
                        self._refresh_queries_children(item)
                    else:
                        self._refresh_folder_children(
                            item, is_views=(node_type == "views_folder")
                        )
                else:
                    item.setExpanded(True)
            elif item not in self._loaded_items:
                # 搜索过滤时自动展开但未加载 → 强制加载
                if node_type == "queries_folder":
                    self._refresh_queries_children(item)
                else:
                    self._refresh_folder_children(
                        item, is_views=(node_type == "views_folder")
                    )
            else:
                item.setExpanded(False)
            return

        if node_type in ("table", "view"):
            meta = item.data(0, ROLE_META) or {}
            db_item = item.parent().parent() if (
                item.parent() and item.parent().parent()
            ) else None
            conn_item = db_item.parent() if db_item is not None else None
            if conn_item is None or db_item is None:
                return
            conn_id = conn_item.data(0, ROLE_NODE_ID) or ""
            db_meta = db_item.data(0, ROLE_META) or {}
            database = meta.get("database") or db_meta.get("database", "")
            table = meta.get("table") or meta.get("view") or self._item_name(item)
            self._on_view_info(conn_id, database, table)

    def _on_item_double_clicked(self, item: QTreeWidgetItem, column: int):
        """双击表/视图打开数据；分组双击进入重命名。"""
        node_type = item.data(0, ROLE_NODE_TYPE)
        node_id = item.data(0, ROLE_NODE_ID)

        if node_type == "folder":
            # 分组保留双击重命名，单击只负责展开/收起。
            self._on_rename(item, node_id)
            return

        if node_type == "saved_query":
            query_id = (item.data(0, ROLE_META) or {}).get("query_id", "")
            if query_id:
                self.open_saved_query_requested.emit(query_id)
            return

        if node_type not in ("table", "view"):
            # 连接、数据库和分组节点的展开/收起由单击处理。
            return

        meta = item.data(0, ROLE_META) or {}
        db_item = item.parent().parent() if (
            item.parent() and item.parent().parent()
        ) else None
        conn_item = db_item.parent() if db_item is not None else None
        if conn_item is None or db_item is None:
            return
        conn_id = conn_item.data(0, ROLE_NODE_ID) or ""
        db_meta = db_item.data(0, ROLE_META) or {}
        database = meta.get("database") or db_meta.get("database", "")
        table = meta.get("table") or meta.get("view") or self._item_name(item)
        self._on_view_data(conn_id, database, table)

    # ==================== 搜索过滤 ====================

    def _queue_search_filter(self, text: str):
        self._on_search_changed(text, defer_filter=True)

    def _on_search_changed(self, text: str, defer_filter: bool = False):
        # 支持空格分隔的多词查询。全部词项都匹配时才命中，词项可出现在名称的不同位置。
        keyword = text.strip().casefold()
        self._global_search_generation += 1
        if (
            self._global_search_worker is not None
            and self._global_search_worker.isRunning()
        ):
            self._global_search_worker.request_cancel()
            self.btn_global_search.setText("取消中")
            self.btn_global_search.setEnabled(False)
        self._remove_global_search_root()
        self._filter_terms = [term for term in keyword.split() if term]
        self._filter_keyword = keyword
        self._global_search_timer.stop()
        self._global_search_pending = bool(keyword)
        if keyword:
            self._global_search_timer.start()
        # 控制清除按钮显示
        self.btn_clear.setVisible(bool(keyword))
        if not keyword and hasattr(self, "search_count_label"):
            self.search_count_label.hide()
            self.search_count_label.setText("")
            self._remove_global_search_root()
        if self._global_search_worker is None:
            self.btn_global_search.setText("全库")
            self.btn_global_search.setEnabled(True)
        if defer_filter:
            self._search_filter_timer.start()
        else:
            self._apply_filter()

    def _apply_queued_search_filter(self):
        self._apply_filter()

    def _invalidate_global_search(self):
        self._catalog_cache.clear()
        self._global_search_generation += 1
        worker = self._global_search_worker
        if worker is not None and worker.isRunning():
            worker.request_cancel()
            if hasattr(self, "btn_global_search"):
                self.btn_global_search.setText("取消中")
                self.btn_global_search.setEnabled(False)
        self._remove_global_search_root()
        if self._filter_keyword and not self._shutting_down:
            self._global_search_pending = True
            self._global_search_timer.start()

    def _run_pending_global_search(self):
        if not self._global_search_pending or self._shutting_down:
            return
        if self._global_search_worker is not None:
            return
        self._start_global_search()

    def _on_global_search(self):
        if self._global_search_worker is None:
            self._catalog_cache.clear()
        self._start_global_search()

    def _start_global_search(self):
        self._global_search_timer.stop()
        self._global_search_pending = False
        worker = self._global_search_worker
        if worker is not None:
            worker.request_cancel()
            self.btn_global_search.setText("取消中")
            self.btn_global_search.setEnabled(False)
            return
        terms = [term for term in self.search_edit.text().casefold().split() if term]
        if not terms:
            self.search_edit.setFocus()
            self.search_count_label.setToolTip("请先输入搜索关键字")
            return
        self._remove_global_search_root()
        self._global_search_generation += 1
        generation = self._global_search_generation
        keyword = self.search_edit.text().strip()
        worker = _GlobalObjectSearchWorker(
            self.get_all_connection_configs(), terms, self,
            catalog_cache=self._catalog_cache,
        )
        self._global_search_worker = worker
        self.btn_global_search.setText("停止")
        self.btn_global_search.setEnabled(True)
        self.search_count_label.setText("全库搜索中…")
        self.search_count_label.setToolTip("")
        self.search_count_label.show()

        worker.search_generation = generation
        worker.search_keyword = keyword
        worker.finished.connect(
            self._on_global_search_finished, Qt.ConnectionType.QueuedConnection
        )
        worker.start()

    @Slot()
    def _on_global_search_finished(self):
        worker = self.sender()
        worker.deleteLater()
        if self._global_search_worker is not worker:
            return
        self._global_search_worker = None
        self.btn_global_search.setText("全库")
        self.btn_global_search.setEnabled(True)
        if self._shutting_down:
            return
        if self._global_search_pending and not self._global_search_timer.isActive():
            self._global_search_timer.start(0)
        if (
            worker.search_generation != self._global_search_generation
            or worker.search_keyword.casefold() != self.search_edit.text().strip().casefold()
        ):
            return
        self._show_global_search_results(
            worker.search_keyword, worker.results, worker.errors, worker.cancelled
        )

    def _show_global_search_results(self, keyword, results, errors, cancelled=False):
        root = QTreeWidgetItem(self.tree)
        root.setText(0, f"全局搜索：{keyword}")
        root.setData(0, ROLE_NODE_TYPE, "search_results")
        root.setData(0, ROLE_NODE_ID, "")
        root.setData(0, ROLE_META, {"name": keyword})
        self._set_tree_icon(root, "folder")
        self._global_search_root = root
        hit_count = 0
        for connection in results:
            connection_item = QTreeWidgetItem(root)
            connection_id = connection["connection_id"]
            connection_name = connection["connection_name"]
            config = connection["config"]
            connection_item.setText(
                0, f"{_STATUS_DOT_ON if self._is_connected(connection_id) else _STATUS_DOT_OFF} {connection_name}"
            )
            connection_item.setData(0, ROLE_NODE_ID, connection_id)
            connection_item.setData(0, ROLE_NODE_TYPE, "connection")
            connection_item.setData(0, ROLE_DB_TYPE, config.db_type)
            connection_item.setData(0, ROLE_CONFIG, config)
            connection_item.setData(0, ROLE_META, {"name": connection_name})
            connection_item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            self._set_tree_icon(connection_item, "connection", config.db_type)
            if connection["connection_hit"]:
                hit_count += 1
                self._highlight_item(connection_item)
            for database in connection["databases"]:
                database_item = QTreeWidgetItem(connection_item)
                database_name = database["database"]
                database_item.setText(0, database_name)
                database_item.setData(0, ROLE_NODE_ID, "")
                database_item.setData(0, ROLE_NODE_TYPE, "database")
                database_item.setData(0, ROLE_META, {"database": database_name})
                database_item.setData(0, ROLE_CONFIG, None)
                database_item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                self._set_tree_icon(database_item, "database")
                if database["database_hit"]:
                    hit_count += 1
                    self._highlight_item(database_item)
                for node_type, group_name, object_names in (
                    ("tables_folder", "表", database["tables"]),
                    ("views_folder", "视图", database["views"]),
                ):
                    if not object_names:
                        continue
                    group = QTreeWidgetItem(database_item)
                    group.setText(0, group_name)
                    group.setData(0, ROLE_NODE_TYPE, node_type)
                    group.setData(0, ROLE_META, {"database": database_name})
                    group.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                    self._set_tree_icon(group, node_type)
                    for object_name in object_names:
                        item = QTreeWidgetItem(group)
                        item.setText(0, object_name)
                        item.setData(0, ROLE_NODE_TYPE, "table" if node_type == "tables_folder" else "view")
                        item.setData(0, ROLE_META, {
                            "database": database_name,
                            "table" if node_type == "tables_folder" else "view": object_name,
                        })
                        item.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicator)
                        self._set_tree_icon(item, "table" if node_type == "tables_folder" else "view")
                        self._highlight_item(item)
                        hit_count += 1
        self.tree.expandItem(root)
        self._apply_filter()
        suffix = "（部分结果）" if cancelled else ""
        error_suffix = f"，{len(errors)} 处读取失败" if errors else ""
        self.search_count_label.setText(f"{hit_count} 项{suffix}{error_suffix}")
        self.search_count_label.setToolTip("\n".join(errors))
        self.search_count_label.show()

    def _remove_global_search_root(self):
        root = self._global_search_root
        if root is None:
            return
        index = self.tree.indexOfTopLevelItem(root)
        if index >= 0:
            self.tree.takeTopLevelItem(index)
        self._global_search_root = None

    def _set_tree_icon(self, item, node_type, db_type=None):
        item.setIcon(0, _make_tree_icon(node_type, db_type))

    def _update_search_count(self, hit_count: int):
        """更新底部命中计数显示"""
        if not getattr(self, "search_count_label", None):
            return
        if not self._filter_keyword:
            self.search_count_label.hide()
            return
        self.search_count_label.setText(f"{hit_count} 项")
        self.search_count_label.show()

    def _clear_search(self):
        self.search_edit.clear()
        self.search_edit.setFocus()

    def cleanup(self, timeout_ms: int = 5000) -> bool:
        self._global_search_timer.stop()
        self._global_search_pending = False
        workers = list(self._workers)
        if self._global_search_worker is not None:
            workers.append(self._global_search_worker)
        unique_workers = []
        for worker in workers:
            if not any(worker is existing for existing in unique_workers):
                unique_workers.append(worker)
        for worker in unique_workers:
            if not worker.isRunning():
                continue
            if worker is self._global_search_worker:
                worker.request_cancel()
            else:
                worker.requestInterruption()
            worker.quit()
            if not worker.wait(timeout_ms):
                return False
        self._search_filter_timer.stop()
        self._shutting_down = True
        return True

    def _apply_filter(self):
        """根据关键字过滤树：仅对浏览型节点（库/表/视图）按名称模糊匹配。

        - 关键字为空：恢复全部可见。
        - 关键字非空：folder/connection 节点保留可见；浏览型节点按名称包含匹配，
          匹配项保留可见并递归让其父链可见、自动展开；不匹配的隐藏。
          未加载的对象由后台全库检索补充，无需先展开。
        """
        keyword = self._filter_keyword
        self.tree.blockSignals(True)
        hits: list = []
        try:
            if not keyword:
                self._set_visible_all(True)
                self._reset_highlight()
                self._update_search_count(0)
                return

            def _matches(item: QTreeWidgetItem) -> bool:
                # 图标和连接状态点不参与搜索。多词采用 AND，词项可出现在名称的不同位置。
                name = self._item_name(item).casefold()
                parent = item.parent()
                ancestors = []
                while parent is not None:
                    if parent is self._global_search_root:
                        name = " ".join([name, *ancestors])
                        break
                    if parent.data(0, ROLE_NODE_TYPE) in ("connection", "database"):
                        ancestors.append(self._item_name(parent).casefold())
                    parent = parent.parent()
                return all(term in name for term in self._filter_terms)

            def _filter_recursive(item: QTreeWidgetItem) -> bool:
                """返回 item 或其任意后代是否应可见（匹配或后代替配）"""
                node_type = item.data(0, ROLE_NODE_TYPE)
                is_browse = node_type in (
                    "database", "tables_folder", "views_folder", "queries_folder",
                    "table", "view", "saved_query",
                )
                is_container = node_type in (
                    "folder", "connection", "database",
                    "tables_folder", "views_folder", "queries_folder",
                    "search_results",
                )

                if is_container:
                    # 容器：可见性 = 自身匹配 OR 任意子节点应可见
                    child_visible = False
                    for i in range(item.childCount()):
                        if _filter_recursive(item.child(i)):
                            child_visible = True
                    # 普通文件夹只用于承载命中项；连接节点本身也可按连接名称命中。
                    if node_type in ("folder", "search_results"):
                        item.setHidden(not child_visible)
                        if child_visible:
                            item.setExpanded(True)
                        return not item.isHidden()
                    if node_type == "connection":
                        self_match = _matches(item)
                        visible = self_match or child_visible
                        item.setHidden(not visible)
                        if child_visible:
                            item.setExpanded(True)
                        if self_match:
                            hits.append(item)
                            self._highlight_item(item)
                        return visible
                    else:
                        # database / tables_folder / views_folder：本身按名匹配
                        self_match = (
                            node_type == "database" and _matches(item)
                        )
                        if (self_match or child_visible):
                            item.setHidden(False)
                            if self_match or child_visible:
                                item.setExpanded(True)
                            if self_match:
                                hits.append(item)
                                self._highlight_item(item)
                            return True
                        else:
                            item.setHidden(True)
                            return False
                elif is_browse:
                    # table / view 叶子：按名匹配
                    hit = _matches(item)
                    item.setHidden(not hit)
                    if hit:
                        hits.append(item)
                        self._highlight_item(item)
                    return hit
                elif node_type in ("column", "_info", "_loading"):
                    # 字段/信息/加载中：跟随父级，自身不参与匹配（隐藏）
                    item.setHidden(True)
                    return False
                else:
                    item.setHidden(False)
                    return False

            # 自顶向下
            any_visible = False
            for i in range(self.tree.topLevelItemCount()):
                it = self.tree.topLevelItem(i)
                if _filter_recursive(it):
                    any_visible = True
            self._update_search_count(len(hits))
        finally:
            self.tree.blockSignals(False)

    def _highlight_item(self, item: QTreeWidgetItem):
        """搜索命中高亮：橙红粗体"""
        item.setForeground(0, QBrush(_COLOR_SEARCH_HIT))
        item.setFont(0, _SEARCH_HIT_FONT)

    def _reset_item_highlight(self, item: QTreeWidgetItem):
        """恢复单节点默认前景/字体（保留连接节点已连接状态色/粗体）"""
        node_type = item.data(0, ROLE_NODE_TYPE)
        if node_type == "connection":
            cid = item.data(0, ROLE_NODE_ID)
            connected = self._is_connected(cid) if cid else False
            item.setForeground(0, QBrush(_COLOR_CONNECTED if connected else _COLOR_DISCONNECTED))
            item.setFont(0, _BOLD_FONT if connected else _NORMAL_FONT)
        else:
            item.setForeground(0, QBrush(_COLOR_DEFAULT))
            item.setFont(0, _NORMAL_FONT)

    def _reset_highlight(self):
        """清除全部节点高亮（恢复默认前景/字体）"""
        def _walk(item: QTreeWidgetItem):
            self._reset_item_highlight(item)
            for i in range(item.childCount()):
                _walk(item.child(i))
        for i in range(self.tree.topLevelItemCount()):
            _walk(self.tree.topLevelItem(i))

    def _set_visible_all(self, visible: bool):
        """递归设置所有项可见性；恢复默认折叠状态保持简洁"""
        def _walk(item: QTreeWidgetItem):
            item.setHidden(not visible)
            for i in range(item.childCount()):
                _walk(item.child(i))

        for i in range(self.tree.topLevelItemCount()):
            _walk(self.tree.topLevelItem(i))

    # ==================== 公开方法 ====================

    def refresh(self):
        """外部调用刷新树"""
        self._save_expanded_state()
        self._rebuild_tree()

    def get_connection_config(self, conn_id: str) -> ConnectionConfig | None:
        """根据连接 ID 获取连接配置（供主面板查询数据用）"""
        node = self._tree_mgr.find_node(conn_id)
        if node and node.is_connection():
            return node.connection
        return None

    def get_all_connection_configs(self) -> list:
        """获取所有已保存的数据库连接，不要求当前已建立底层连接。

        Returns:
            [(conn_id, name, config, is_connected), ...]
        """
        result = []

        def _walk(node):
            if node.is_connection() and node.connection:
                result.append((
                    node.id,
                    node.name,
                    node.connection,
                    self._is_connected(node.id),
                ))
                return
            for child in node.children:
                _walk(child)

        for node in self._tree_mgr.get_top_level_items():
            _walk(node)
        return result

    def get_connected_connection_configs(self) -> list:
        """获取所有已连接连接的信息列表
        
        Returns:
            [(conn_id, name, config), ...]
        """
        result = []
        for conn_id in self._connected_ids:
            node = self._tree_mgr.find_node(conn_id)
            if node and node.is_connection() and node.connection:
                result.append((conn_id, node.name, node.connection))
        return result

    def get_selected_connection_id(self) -> str | None:
        """获取当前选中的连接节点 ID（如果是连接节点的话）"""
        items = self.tree.selectedItems()
        if not items:
            return None
        item = items[0]
        if item.data(0, ROLE_NODE_TYPE) == "connection":
            return item.data(0, ROLE_NODE_ID)
        return None
