"""主窗口 — 三栏布局：树 / 多Tab查询(仿Navicat) / 表结构(表格+DDL双模式)"""

import os
import re
import time

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QSplitter, QVBoxLayout, QHBoxLayout,
    QLabel, QMenuBar, QMenu, QStatusBar, QMessageBox,
    QToolBar, QApplication, QTableView, QHeaderView,
    QPushButton, QTextEdit, QSizePolicy,
    QStackedWidget, QTabBar, QDialog, QStyle,
)
from PySide6.QtCore import Qt, QThread, QTimer, Signal, Slot, QSettings
from PySide6.QtGui import (
    QAction, QStandardItemModel, QStandardItem, QFont, QShortcut,
    QKeySequence, QIcon, QColor, QTextCursor, QTextDocument,
)

from config.app_settings import (
    WINDOW_TITLE, WINDOW_WIDTH, WINDOW_HEIGHT,
    WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT,
    SPLITTER_RATIO, PREVIEW_ROW_LIMIT, APP_ICON_PATH, APP_VERSION,
    DB_TYPES, DB_TYPE_LABELS,
)
from core.tree_manager import TreeManager
from core.saved_query_manager import SavedQueryManager
from core.connection_manager import ConnectionManager
from models.connection_config import ConnectionConfig
from ui.tree_panel import TreePanel
from ui.action_icons import action_icon
from ui.query_tab import QueryTab
from ui.save_query_dialog import SaveQueryDialog
from ui.find_bar import FindBar, FindableTableView
from ui.styles import MAIN_STYLE
from ui.garbage_collection import install_gui_garbage_collector
from ui.timestamp_converter_dialog import TimestampConverterDialog
from ui.driver_dialog import DriverDialog


class ExitDialog(QDialog):
    DISCARD = 2

    def __init__(self, parent, count):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("退出 DB Query Tool")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 20)
        layout.setSpacing(22)
        body = QHBoxLayout()
        body.setSpacing(16)
        icon = QLabel()
        icon.setPixmap(self.style().standardIcon(QStyle.SP_MessageBoxWarning).pixmap(36, 36))
        body.addWidget(icon, 0, Qt.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(10)
        title = QLabel(f"有 {count} 个查询页签包含未保存的修改。")
        title.setStyleSheet("font-size: 15px; font-weight: 600;")
        text.addWidget(title)
        description = QLabel("保存选项仅针对查询文本，已提交的数据库修改不会撤销。")
        description.setWordWrap(True)
        text.addWidget(description)
        body.addLayout(text, 1)
        layout.addLayout(body)
        actions = QHBoxLayout()
        actions.setSpacing(12)
        actions.addStretch()
        for label, callback in (
            ("全部保存并退出", self.accept),
            ("全部不保存退出", lambda: self.done(self.DISCARD)),
            ("取消", self.reject),
        ):
            button = QPushButton(label, self)
            button.ensurePolished()
            button.setMinimumWidth(max(100, button.fontMetrics().horizontalAdvance(label) + 48))
            button.setAutoDefault(False)
            button.clicked.connect(callback)
            actions.addWidget(button)
            if label == "取消":
                button.setDefault(True)
                button.setFocus()
        layout.addLayout(actions)
        self.setMinimumWidth(520)


# ---------- 后台线程 ----------
class _ColumnsWorker(QThread):
    """后台获取表字段列表（右侧面板）"""
    finished_signal = Signal(object, object)

    def __init__(self, config, database, table, parent=None):
        super().__init__(parent)
        self._config = config
        self._database = database
        self._table = table

    def run(self):
        try:
            ok, payload = ConnectionManager.get_table_columns(
                self._config, self._database, self._table
            )
        except Exception as exc:
            ok, payload = False, str(exc)
        self.finished_signal.emit(ok, payload)


class _DdlWorker(QThread):
    """后台获取建表 SQL"""
    finished_signal = Signal(object, object)

    def __init__(self, config, database, table, parent=None):
        super().__init__(parent)
        self._config = config
        self._database = database
        self._table = table

    def run(self):
        try:
            ok, payload = ConnectionManager.get_table_ddl(
                self._config, self._database, self._table
            )
        except Exception as exc:
            ok, payload = False, str(exc)
        self.finished_signal.emit(ok, payload)


class MainWindow(QMainWindow):
    """应用程序主窗口"""

    _background_worker_finished = Signal(object)

    def __init__(self):
        super().__init__()
        install_gui_garbage_collector()
        self._tree_mgr = TreeManager()
        self._tree_mgr.load()
        self._saved_query_mgr = SavedQueryManager()
        self._saved_query_mgr.load()

        self._cols_worker = None
        self._ddl_worker = None
        self._background_workers = set()
        self._background_worker_finished.connect(
            self._forget_background_worker,
            Qt.ConnectionType.QueuedConnection,
        )

        # 右侧 DDL/表结构面板的显示状态
        self._right_panel_visible = True
        self._settings = QSettings("DBQueryTool", "DB Query Tool")
        self._right_panel_width = self._settings.value("layout/ddlWidth", 0, type=int)
        self._left_panel_width = SPLITTER_RATIO[0]

        # 当前上下文（用于右侧面板）
        self._current_conn_id = ""
        self._current_database = ""
        self._current_table = ""
        self._current_ddl_text = ""
        self._current_ddl_source = ""
        self._current_ddl_status = ""
        self._ddl_find_index = -1
        self._ddl_find_query = ""

        # Tab 计数
        self._tab_counter = 0

        self._setup_window()
        self._setup_menu_bar()
        self._setup_tool_bar()
        self._setup_status_bar()
        self._setup_central_widget()
        self._apply_style()
        self._setup_shortcuts()

        load_warnings = [
            warning for warning in (
                self._tree_mgr.load_warning,
                self._saved_query_mgr.load_warning,
            ) if warning
        ]
        if load_warnings:
            QTimer.singleShot(
                0,
                lambda: QMessageBox.warning(
                    self,
                    "数据恢复提醒",
                    "\n".join(load_warnings),
                ),
            )

        # 初始打开一个查询 Tab
        self._add_query_tab()

    # ==================== 窗口基本设置 ====================

    def _setup_window(self):
        self.setWindowTitle(WINDOW_TITLE)
        if os.path.isfile(APP_ICON_PATH):
            self.setWindowIcon(QIcon(APP_ICON_PATH))
        self.resize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setMinimumSize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)

        screen = QApplication.primaryScreen()
        if screen:
            center = screen.availableGeometry().center()
            geo = self.frameGeometry()
            geo.moveCenter(center)
            self.move(geo.topLeft())

    # ==================== 菜单栏 ====================

    def _setup_menu_bar(self):
        menubar = self.menuBar()

        file_menu = menubar.addMenu("文件(&F)")
        save_query_action = QAction("保存查询(&S)", self)
        save_query_action.setShortcut("Ctrl+S")
        save_query_action.triggered.connect(self._save_current_query)
        file_menu.addAction(save_query_action)
        file_menu.addSeparator()
        new_connection_action = QAction("新建连接(&C)", self)
        new_connection_action.setShortcut("Ctrl+N")
        new_connection_action.triggered.connect(self._on_new_root_connection)
        file_menu.addAction(new_connection_action)
        new_folder_action = QAction("新建分组(&G)", self)
        new_folder_action.setShortcut("Ctrl+Shift+N")
        new_folder_action.triggered.connect(self._on_new_root_folder)
        file_menu.addAction(new_folder_action)
        file_menu.addSeparator()
        exit_action = QAction("退出(&X)", self)
        exit_action.setShortcut("Alt+F4")
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        edit_menu = menubar.addMenu("编辑(&E)")
        new_tab_action = QAction("新建查询 Tab(&T)", self)
        new_tab_action.setShortcut("Ctrl+T")
        new_tab_action.triggered.connect(self._add_query_tab_from_selection)
        edit_menu.addAction(new_tab_action)
        close_tab_action = QAction("关闭当前 Tab(&W)", self)
        close_tab_action.setShortcut("Ctrl+W")
        close_tab_action.triggered.connect(self._close_current_tab)
        edit_menu.addAction(close_tab_action)
        close_all_discard_action = QAction("全部关闭且不保存…", self)
        close_all_discard_action.triggered.connect(self._close_all_tabs_without_saving)
        edit_menu.addAction(close_all_discard_action)

        tools_menu = menubar.addMenu("工具(&T)")
        refresh_action = QAction("刷新连接树(&R)", self)
        refresh_action.setShortcut("F5")
        refresh_action.triggered.connect(self._on_refresh)
        tools_menu.addAction(refresh_action)
        timestamp_action = QAction("时间戳转换器…", self)
        timestamp_action.triggered.connect(self._open_timestamp_converter)
        tools_menu.addAction(timestamp_action)
        drivers_action = tools_menu.addAction("驱动管理器…")
        drivers_action.triggered.connect(lambda: DriverDialog(self).exec())
        tools_menu.addSeparator()

        self.ddl_view_action = QAction("DDL视图", self)
        self.ddl_view_action.setCheckable(True)
        self.ddl_view_action.setChecked(True)
        self.ddl_view_action.setToolTip("显示或隐藏右侧表结构与 DDL 面板")
        self.ddl_view_action.toggled.connect(self._set_right_panel_visible)
        tools_menu.addAction(self.ddl_view_action)

        help_menu = menubar.addMenu("帮助(&H)")
        about_action = QAction("关于(&A)", self)
        about_action.triggered.connect(self._on_about)
        help_menu.addAction(about_action)

    def _open_timestamp_converter(self):
        TimestampConverterDialog(self).exec()

    # ==================== 工具栏 ====================

    def _setup_tool_bar(self):
        toolbar = QToolBar("工具栏")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        new_connection_btn = QAction("🔌 新建连接", self)
        new_connection_btn.triggered.connect(self._on_new_root_connection)
        toolbar.addAction(new_connection_btn)
        new_folder_btn = QAction("📁 新建分组", self)
        new_folder_btn.triggered.connect(self._on_new_root_folder)
        toolbar.addAction(new_folder_btn)
        toolbar.addSeparator()
        new_query_btn = QAction("➕ 新建查询", self)
        new_query_btn.triggered.connect(self._add_query_tab_from_selection)
        toolbar.addAction(new_query_btn)
        toolbar.addSeparator()
        refresh_btn = QAction("🔄 刷新", self)
        refresh_btn.triggered.connect(self._on_refresh)
        toolbar.addAction(refresh_btn)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        toolbar.addWidget(spacer)

        self.btn_ddl_view = QPushButton("DDL")
        self.btn_ddl_view.setObjectName("btnDdlView")
        self.btn_ddl_view.setCheckable(True)
        self.btn_ddl_view.setChecked(True)
        self.btn_ddl_view.setFixedSize(34, 26)
        self.btn_ddl_view.setToolTip("显示或隐藏右侧 DDL 视图")
        self.btn_ddl_view.setCursor(Qt.PointingHandCursor)
        self.btn_ddl_view.toggled.connect(self.ddl_view_action.setChecked)
        self.ddl_view_action.toggled.connect(self.btn_ddl_view.setChecked)
        toolbar.addWidget(self.btn_ddl_view)

    # ==================== 右侧面板显示控制 ====================

    def _set_right_panel_visible(self, visible: bool):
        """显示或隐藏右侧表结构/DDL面板，并保留用户调整后的宽度。"""
        if not hasattr(self, "right_panel"):
            return

        self._right_panel_visible = visible
        self.right_panel.setVisible(visible)
        if visible:
            self._fit_right_panel()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "right_panel") and self._right_panel_visible:
            self._fit_right_panel()

    def _fit_right_panel(self):
        total = self.splitter.width() - 2 * self.splitter.handleWidth()
        left = min(self._left_panel_width, max(220, total - 660))
        default = min(400, round(min(total * 0.205, total * 0.125 + 120)))
        limit = min(total - left - 400, total // 3)
        width = max(232, min(self._right_panel_width or default, limit))
        self.splitter.setSizes([left, max(0, total - left - width), width])

    def _remember_panel_width(self, position, index):
        if index == 1:
            self._left_panel_width = self.splitter.sizes()[0]
        if index == 2 and self._right_panel_visible:
            self._right_panel_width = self.splitter.sizes()[2]
            self._settings.setValue("layout/ddlWidth", self._right_panel_width)

    def _sync_right_panel_action(self):
        """保持 QAction 状态与面板可见性一致。"""
        if hasattr(self, "ddl_view_action"):
            self.ddl_view_action.blockSignals(True)
            self.ddl_view_action.setChecked(self._right_panel_visible)
            self.ddl_view_action.blockSignals(False)

    # ==================== 状态栏 ====================

    def _setup_status_bar(self):
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("就绪")

    def set_status(self, message: str, timeout: int = 5000):
        self.status_bar.showMessage(message, timeout)

    # ==================== 快捷键 ====================

    def _setup_shortcuts(self):
        # Ctrl+T 已通过菜单绑定，这里也确保全局生效
        QShortcut(QKeySequence("Ctrl+T"), self, self._add_query_tab_from_selection)
        QShortcut(QKeySequence("Ctrl+W"), self, self._close_current_tab)

    # ==================== 中央区域 ====================

    def _setup_central_widget(self):
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(2)

        # -- 左侧树 --
        self.tree_panel = TreePanel(self._tree_mgr, self._saved_query_mgr)
        self.tree_panel.connection_selected.connect(self._on_connection_selected)
        self.tree_panel.connection_state_changed.connect(self._on_connection_state_changed)
        self.tree_panel.view_table_data.connect(self._on_view_table_data)
        self.tree_panel.view_table_info.connect(self._on_view_table_info)
        self.tree_panel.new_query_requested.connect(self._add_query_tab)
        self.tree_panel.open_saved_query_requested.connect(
            self._open_saved_query
        )
        self.splitter.addWidget(self.tree_panel)
        self.tree_panel.setMinimumWidth(200)
        self.splitter.setCollapsible(0, False)

        # -- 中间：多 Tab 查询区（模拟 Navicat TabBar） --
        self.center_panel = self._create_center_panel()
        self.splitter.addWidget(self.center_panel)

        # -- 右侧：表结构（表格 + DDL 双模式） --
        self.right_panel = self._create_info_panel()
        self.splitter.addWidget(self.right_panel)

        self.splitter.setSizes(SPLITTER_RATIO)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setCollapsible(2, False)
        self.splitter.setCollapsible(1, False)
        self.splitter.splitterMoved.connect(self._remember_panel_width)
        self.setCentralWidget(self.splitter)

    # ==================== 中间面板：动态多 Tab ====================

    def _create_center_panel(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # -- 自定义 TabBar + 叠加层 --
        self.tab_bar = QTabBar()
        self.tab_bar.setObjectName("queryTabBar")
        self.tab_bar.setTabsClosable(False)
        self.tab_bar.setMovable(True)
        self.tab_bar.setExpanding(False)
        self.tab_bar.setDrawBase(False)
        self.tab_bar.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tab_bar.customContextMenuRequested.connect(self._on_tab_context_menu)
        self.tab_bar.tabMoved.connect(self._on_tab_moved)
        self.tab_bar.currentChanged.connect(self._on_tab_index_changed)

        # "+" 按钮 — 放在 TabBar 右侧
        tab_bar_row = QWidget()
        tbr = QHBoxLayout(tab_bar_row)
        tbr.setContentsMargins(0, 0, 0, 0)
        tbr.setSpacing(0)
        tbr.addWidget(self.tab_bar, 1)
        self.btn_add_tab = QPushButton("+")
        self.btn_add_tab.setObjectName("btnAddTab")
        self.btn_add_tab.setFixedSize(28, 28)
        self.btn_add_tab.setToolTip("新建查询 Tab (Ctrl+T)")
        self.btn_add_tab.setCursor(Qt.PointingHandCursor)
        self.btn_add_tab.clicked.connect(self._add_query_tab_from_selection)
        tbr.addWidget(self.btn_add_tab, 0)
        tbr.addSpacing(4)
        layout.addWidget(tab_bar_row)

        # -- StackedWidget 存放所有 QueryTab --
        self.query_stack = QStackedWidget()
        self.query_stack.setObjectName("queryStack")
        layout.addWidget(self.query_stack, 1)

        return widget

    # ==================== QueryTab 管理 ====================

    def _add_query_tab_from_selection(self):
        """新建查询，并继承左侧当前选中的连接/数据库/表上下文。"""
        context = self.tree_panel.get_selected_query_context()
        if not context:
            return self._add_query_tab()

        conn_id = context.get("conn_id", "")
        database = context.get("database", "")
        table = context.get("table", "")
        sql = ""
        if table:
            config = self.tree_panel.get_connection_config(conn_id)
            if config is not None:
                sql = ConnectionManager.default_select_sql(
                    config, database, table
                )
        return self._add_query_tab(
            conn_id, database, sql, table or database or "查询"
        )

    def _add_query_tab(self, conn_id: str = "", database: str = "",
                       initial_sql: str = "", tab_title: str = "",
                       saved_query=None):
        """新建一个查询 Tab"""
        self._tab_counter += 1
        if not tab_title:
            tab_title = f"查询 {self._tab_counter}"

        tab = QueryTab(conn_id, database, initial_sql, tab_title)
        display_title = chr(26410) + chr(21629) + chr(21517) + str(self._tab_counter)
        tab.setProperty("display_tab_title", display_title)
        if saved_query is not None:
            tab.mark_saved(saved_query.id, saved_query.name, saved_query.sql)
        tab.set_config_getter(self.tree_panel.get_connection_config)
        tab.title_changed.connect(
            lambda title, t=tab: self._on_query_tab_title_changed(t, title))
        tab.status_message.connect(self.set_status)

        idx = self.query_stack.addWidget(tab)
        tab_index = self.tab_bar.addTab(display_title)
        self.tab_bar.setTabData(tab_index, tab)
        self.tab_bar.setTabToolTip(tab_index, tab.lbl_title.text())

        close_btn = QPushButton("×")
        close_btn.setObjectName("btnTabClose")
        close_btn.setFixedSize(18, 18)
        close_btn.setToolTip("关闭查询 (Ctrl+W)")
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(lambda _checked=False, t=tab: self._close_query_tab(t))
        self.tab_bar.setTabButton(
            tab_index, QTabBar.ButtonPosition.RightSide, close_btn
        )
        self.tab_bar.setCurrentIndex(tab_index)

        # 填充已连接的连接列表
        self._populate_tab_connections(tab)

        return tab

    def _populate_tab_connections(self, tab: QueryTab):
        """新建查询 Tab 时展示全部保存的连接。"""
        tab.populate_connections(self.tree_panel.get_all_connection_configs())

    def _on_query_tab_title_changed(self, tab: QueryTab, title: str):
        """Tab 标题只更新提示文本，页签标签保持短编号。"""
        for i in range(self.tab_bar.count()):
            if self.tab_bar.tabData(i) is tab:
                self.tab_bar.setTabToolTip(i, title)
                break

    def _on_tab_index_changed(self, index: int):
        """TabBar 切换时按 Tab 数据同步 StackedWidget。"""
        tab = self.tab_bar.tabData(index) if index >= 0 else None
        if tab is not None:
            self.query_stack.setCurrentWidget(tab)

    def _on_tab_moved(self, from_index: int, to_index: int):
        """TabBar 拖动后保持当前页面与标签关联。"""
        tab = self.tab_bar.tabData(to_index)
        if tab is not None:
            self.query_stack.setCurrentWidget(tab)

    def _waiting_for_database_results(self, tabs):
        pending = [tab for tab in tabs if isinstance(tab, QueryTab) and tab.awaiting_database_result()]
        if not pending:
            return False
        for tab in pending:
            tab.cancel_query()
        self.set_status("正在等待数据库返回结果，暂未关闭。请核对执行结果后再关闭，已提交的修改无法撤销。", 10000)
        return True

    def _close_query_tab(self, tab: QueryTab):
        """按 QueryTab 实例关闭，避免拖动排序后关闭错误页面。"""
        if self._waiting_for_database_results([tab]):
            return False
        if not self._confirm_query_tab_close(tab):
            return False
        bar_index = -1
        for i in range(self.tab_bar.count()):
            if self.tab_bar.tabData(i) is tab:
                bar_index = i
                break
        if bar_index < 0:
            return False
        if not tab.cleanup():
            self.set_status("查询仍在取消中，为避免程序闪退，请稍后再关闭页签")
            QMessageBox.information(
                self,
                "正在取消查询",
                "后台查询尚未完全停止。为保护应用稳定性，本次暂不关闭页签，"
                "请稍后重试。",
            )
            return False
        self.query_stack.removeWidget(tab)
        self.tab_bar.removeTab(bar_index)
        tab.deleteLater()
        if self.query_stack.count() == 0:
            self._add_query_tab()
        return True

    def _on_tab_close_requested(self, index: int):
        """兼容按索引关闭 Tab。"""
        tab = self.tab_bar.tabData(index) if index >= 0 else None
        if tab is not None:
            self._close_query_tab(tab)

    def _close_current_tab(self):
        """关闭当前 Tab"""
        idx = self.tab_bar.currentIndex()
        tab = self.tab_bar.tabData(idx) if idx >= 0 else None
        if tab is not None:
            self._close_query_tab(tab)

    def _close_all_tabs_without_saving(self):
        """确认后丢弃所有页签中的未保存 SQL，并关闭全部页签。"""
        tabs = [
            self.tab_bar.tabData(index)
            for index in range(self.tab_bar.count())
            if isinstance(self.tab_bar.tabData(index), QueryTab)
        ]
        if not tabs or self._waiting_for_database_results(tabs):
            return

        dirty_tabs = [tab for tab in tabs if tab.is_dirty()]
        if dirty_tabs:
            reply = QMessageBox.question(
                self,
                "全部关闭且不保存",
                f"将关闭全部 {len(tabs)} 个页签，并丢弃 {len(dirty_tabs)} 个未保存的查询修改。\n\n"
                "已提交的数据库修改不会撤销。是否继续？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

        # 先确保后台任务全部停止，再批量移除控件，避免留下半关闭状态。
        for tab in tabs:
            if not tab.cleanup():
                QMessageBox.information(
                    self,
                    "正在取消查询",
                    "有后台任务尚未停止。为保护应用稳定性，页签暂未关闭，请稍后重试。",
                )
                return

        for tab in tabs:
            for index in range(self.tab_bar.count()):
                if self.tab_bar.tabData(index) is tab:
                    self.tab_bar.removeTab(index)
                    break
            self.query_stack.removeWidget(tab)
            tab.deleteLater()

        # 保持应用至少有一个可操作的空白页签。
        if self.tab_bar.count() == 0:
            self._add_query_tab()

    def _current_query_tab(self) -> QueryTab | None:
        """获取当前激活的 QueryTab"""
        idx = self.tab_bar.currentIndex()
        tab = self.tab_bar.tabData(idx) if idx >= 0 else None
        return tab if isinstance(tab, QueryTab) else None

    def _on_tab_context_menu(self, pos):
        """Tab 右键菜单：关闭当前/其他/右侧/左侧。"""
        index = self.tab_bar.tabAt(pos)
        if index < 0:
            return
        menu = QMenu(self)
        menu.addAction("关闭当前标签", lambda: self._on_tab_close_requested(index))
        if self.tab_bar.count() > 1:
            menu.addSeparator()
            menu.addAction("关闭其他标签", lambda: self._close_other_tabs(index))
            menu.addAction("关闭右侧标签", lambda: self._close_tabs_right(index))
            menu.addAction("关闭左侧标签", lambda: self._close_tabs_left(index))
        menu.addSeparator()
        menu.addAction("全部关闭且不保存…", self._close_all_tabs_without_saving)
        menu.exec(self.tab_bar.mapToGlobal(pos))

    def _close_other_tabs(self, keep_index: int):
        for i in reversed(range(self.tab_bar.count())):
            if i != keep_index:
                tab = self.tab_bar.tabData(i)
                if tab is not None:
                    self._close_query_tab(tab)

    def _close_tabs_right(self, index: int):
        for i in reversed(range(index + 1, self.tab_bar.count())):
            tab = self.tab_bar.tabData(i)
            if tab is not None:
                self._close_query_tab(tab)

    def _close_tabs_left(self, index: int):
        for i in reversed(range(index)):
            tab = self.tab_bar.tabData(i)
            if tab is not None:
                self._close_query_tab(tab)

    # ==================== 查询保存 ====================

    def _save_current_query(self):
        tab = self._current_query_tab()
        if tab is not None:
            self._save_query_tab(tab)

    def _save_query_tab(self, tab: QueryTab) -> bool:
        sql = tab.sql_edit.toPlainText()
        if not sql.strip():
            QMessageBox.information(self, "保存查询", "当前没有可保存的 SQL")
            return False

        default_name = tab.get_saved_query_name() or tab.get_tab_title()
        if default_name.startswith("查询 ") and default_name[3:].isdigit():
            default_name = ""
        dialog = SaveQueryDialog(
            self.tree_panel.get_all_connection_configs(),
            current_connection_id=tab.get_conn_id(),
            current_database=tab.get_database(),
            query_name=default_name,
            parent=self,
        )
        if dialog.exec() != QDialog.Accepted:
            return False
        name, connection_id, database = dialog.values()

        current_id = tab.get_saved_query_id()
        existing = self._saved_query_mgr.find_by_name(
            connection_id, database, name
        )
        if existing is not None and existing.id != current_id:
            reply = QMessageBox.question(
                self,
                "覆盖查询",
                f"查询“{name}”已存在，是否覆盖？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return False
            current_id = existing.id

        previous = self._saved_query_mgr.get(tab.get_saved_query_id())
        previous_location = (
            (previous.connection_id, previous.database) if previous else None
        )
        saved_query = self._saved_query_mgr.upsert(
            name=name,
            connection_id=connection_id,
            database=database,
            sql=sql,
            query_id=current_id,
        )
        tab.mark_saved(saved_query.id, saved_query.name, saved_query.sql)
        tab.set_env(connection_id, database)
        if previous_location and previous_location != (connection_id, database):
            self.tree_panel.refresh_saved_queries(*previous_location)
        self.tree_panel.refresh_saved_queries(connection_id, database)
        self.set_status(
            f"查询“{saved_query.name}”已保存到 {database}", 5000
        )
        return True

    def _confirm_query_tab_close(self, tab: QueryTab) -> bool:
        if not tab.is_dirty():
            return True
        message_box = QMessageBox(self)
        message_box.setWindowTitle("保存查询")
        message_box.setIcon(QMessageBox.Question)
        message_box.setText("当前查询尚未保存，关闭前是否保存？")
        save_button = message_box.addButton("保存", QMessageBox.AcceptRole)
        discard_button = message_box.addButton(
            "不保存", QMessageBox.DestructiveRole
        )
        cancel_button = message_box.addButton("取消", QMessageBox.RejectRole)
        message_box.setDefaultButton(save_button)
        message_box.exec()
        clicked_button = message_box.clickedButton()
        if clicked_button is cancel_button:
            return False
        if clicked_button is save_button:
            return self._save_query_tab(tab)
        return clicked_button is discard_button

    def _open_saved_query(self, query_id: str):
        query = self._saved_query_mgr.get(query_id)
        if query is None:
            QMessageBox.warning(self, "打开查询", "找不到已保存的查询")
            return
        self._add_query_tab(
            conn_id=query.connection_id,
            database=query.database,
            initial_sql=query.sql,
            tab_title=query.name,
            saved_query=query,
        )

    def _find_or_open_result_tab(self, conn_id, database, table) -> QueryTab:
        """在当前 Tab 或者新建 Tab 中打开表数据（占用当前 Tab）"""
        tab = self._current_query_tab()
        if tab is None:
            tab = self._add_query_tab()
        return tab

    # ==================== 右侧面板：表结构（表格 + DDL 双模式） ====================

    def _create_info_panel(self) -> QWidget:
        widget = QWidget()
        widget.setMinimumWidth(232)
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # -- 标题 + 模式切换按钮 --
        title_bar = QWidget()
        title_bar.setObjectName("infoTitleBar")
        hl = QHBoxLayout(title_bar)
        hl.setContentsMargins(8, 4, 8, 4)
        hl.setSpacing(4)

        self.btn_info_table = QPushButton("表结构")
        self.btn_info_table.setCheckable(True)
        self.btn_info_table.setChecked(True)
        self.btn_info_table.setObjectName("btnInfoMode")
        self.btn_info_table.setCursor(Qt.PointingHandCursor)
        self.btn_info_table.clicked.connect(lambda: self._switch_info_mode("table"))
        hl.addWidget(self.btn_info_table)

        self.btn_info_ddl = QPushButton("DDL")
        self.btn_info_ddl.setCheckable(True)
        self.btn_info_ddl.setChecked(False)
        self.btn_info_ddl.setObjectName("btnInfoMode")
        self.btn_info_ddl.setCursor(Qt.PointingHandCursor)
        self.btn_info_ddl.clicked.connect(lambda: self._switch_info_mode("ddl"))
        hl.addWidget(self.btn_info_ddl)

        hl.addStretch()
        self.btn_copy_info = QPushButton()
        self.btn_close_info = QPushButton()
        for button, icon, label in ((self.btn_copy_info, "copy", "复制选中行"),
                                    (self.btn_close_info, "close", "关闭右侧面板")):
            button.setObjectName("infoAction")
            button.setIcon(action_icon(icon))
            button.setAccessibleName(label)
            button.setToolTip(label)
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedSize(26, 26)
            hl.addWidget(button)
        self.btn_copy_info.clicked.connect(self._on_copy_info)
        self.btn_close_info.clicked.connect(lambda: self.ddl_view_action.setChecked(False))
        self._copy_feedback = QTimer(self)
        self._copy_feedback.setSingleShot(True)
        self._copy_feedback.timeout.connect(lambda: self.btn_copy_info.setIcon(action_icon("copy")))

        layout.addWidget(title_bar)
        self.info_title_label = QLabel("请选择表或视图")
        self.info_title_label.setTextFormat(Qt.PlainText)
        self.info_title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.info_title_label.setContentsMargins(8, 4, 8, 4)
        self.info_title_label.setStyleSheet("font-weight:bold;color:#405469;")
        layout.addWidget(self.info_title_label)

        # -- 内容区域（StackedWidget） --
        self.info_stack = QStackedWidget()
        self.info_stack.setObjectName("infoStack")

        # 表格视图
        self.info_model = QStandardItemModel()
        self.info_view = FindableTableView()
        self.info_view.setModel(self.info_model)
        self.info_view.setEditTriggers(QTableView.NoEditTriggers)
        self.info_view.setSelectionBehavior(QTableView.SelectRows)
        self.info_view.setSelectionMode(QTableView.ExtendedSelection)
        self.info_view.verticalHeader().setVisible(False)
        self.info_view.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.info_view.verticalHeader().setDefaultSectionSize(24)
        self.info_find_bar = FindBar(
            self.info_view.find_next, "在表结构中搜索…（Ctrl+F）"
        )
        self.info_view.attach_find_bar(self.info_find_bar)
        self.info_view.status_message.connect(self.set_status)
        table_widget = QWidget()
        table_layout = QVBoxLayout(table_widget)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(0)
        table_layout.addWidget(self.info_find_bar)
        table_layout.addWidget(self.info_view, 1)
        self.info_stack.addWidget(table_widget)  # index 0

        # DDL 来源/状态，区分数据库原生 DDL 与系统元数据生成结果。
        self.ddl_status_label = QLabel("等待选择表")
        self.ddl_status_label.setObjectName("ddlStatusLabel")
        self.ddl_status_label.setWordWrap(True)
        self.ddl_status_label.setContentsMargins(8, 4, 8, 4)

        self.ddl_text_edit = QTextEdit()
        self.ddl_text_edit.setReadOnly(True)
        self.ddl_text_edit.setLineWrapMode(QTextEdit.NoWrap)
        self.ddl_text_edit.setObjectName("ddlTextEdit")
        self.ddl_text_edit.setFont(QFont("Consolas", 10))
        self.ddl_text_edit.setPlaceholderText("点击左侧的表以查看建表 SQL")
        self.ddl_find_bar = FindBar(
            self._ddl_find_next, "在 DDL 中搜索…（Ctrl+F）"
        )
        self.ddl_find_bar.set_focus_target(self.ddl_text_edit)
        self._ddl_find_shortcut = QShortcut(
            QKeySequence("Ctrl+F"), self.ddl_text_edit
        )
        self._ddl_find_shortcut.activated.connect(self.ddl_find_bar.open_for)
        self._ddl_escape_shortcut = QShortcut(
            QKeySequence("Esc"), self.ddl_text_edit
        )
        self._ddl_escape_shortcut.activated.connect(self.ddl_find_bar.close)
        ddl_widget = QWidget()
        ddl_layout = QVBoxLayout(ddl_widget)
        ddl_layout.setContentsMargins(0, 0, 0, 0)
        ddl_layout.setSpacing(0)
        ddl_layout.addWidget(self.ddl_status_label)
        ddl_layout.addWidget(self.ddl_find_bar)
        ddl_layout.addWidget(self.ddl_text_edit, 1)
        self.info_stack.addWidget(ddl_widget)  # index 1

        layout.addWidget(self.info_stack, 1)

        self._current_info_mode = "table"
        return widget

    def _switch_info_mode(self, mode: str):
        """切换右侧面板显示模式"""
        self._current_info_mode = mode
        self.btn_info_table.setChecked(mode == "table")
        self.btn_info_ddl.setChecked(mode == "ddl")
        label = "复制 DDL" if mode == "ddl" else "复制选中行"
        self.btn_copy_info.setToolTip(label)
        self.btn_copy_info.setAccessibleName(label)

        if mode == "table":
            self.info_stack.setCurrentIndex(0)
        else:
            self.info_stack.setCurrentIndex(1)
            if not self._current_ddl_text and self._current_conn_id \
                    and self._current_database and self._current_table:
                self._load_ddl()

    def _ddl_find_next(self, text: str, forward: bool = True):
        """在 DDL 文本中搜索：实时高亮全部匹配，Enter 定位当前匹配。"""
        if text != self._ddl_find_query:
            self._ddl_find_query = text
            self._ddl_find_index = -1
        if not text:
            cursor = self.ddl_text_edit.textCursor()
            cursor.clearSelection()
            self.ddl_text_edit.setTextCursor(cursor)
            self.ddl_text_edit.setExtraSelections([])
            return 0, 0
        document = self.ddl_text_edit.document()
        plain = document.toPlainText()
        haystack = text.casefold()
        positions = [match.start() for match in re.finditer(re.escape(haystack), plain.casefold())]
        if not positions:
            self.ddl_text_edit.setExtraSelections([])
            return 0, 0
        current = self._ddl_find_index = (self._ddl_find_index + (1 if forward else -1)) % len(positions)
        target = positions[current]

        highlights = []
        fmt = QTextEdit.ExtraSelection()
        fmt.format.setBackground(QColor("#fff3a0"))
        for pos in positions:
            selection = QTextEdit.ExtraSelection()
            selection.format.setBackground(QColor("#fff3a0"))
            selection.cursor = QTextCursor(document)
            selection.cursor.setPosition(pos)
            selection.cursor.setPosition(pos + len(text), QTextCursor.MoveMode.KeepAnchor)
            highlights.append(selection)
        self.ddl_text_edit.setExtraSelections(highlights)

        cursor = QTextCursor(document)
        cursor.setPosition(target)
        cursor.setPosition(target + len(text), QTextCursor.MoveMode.KeepAnchor)
        self.ddl_text_edit.setTextCursor(cursor)
        self.ddl_text_edit.ensureCursorVisible()
        return current + 1, len(positions)

    def _on_copy_info(self):
        if self._current_info_mode == "ddl":
            text = self._current_ddl_text
            if not text.strip():
                self.set_status("暂无可复制的 DDL")
                return
            QApplication.clipboard().setText(text)
            self.set_status("DDL 已复制到剪贴板")
        else:
            model = self.info_model
            selection = self.info_view.selectionModel()
            if not selection or not selection.hasSelection():
                self.set_status("请先选中要复制的行")
                return
            rows = set()
            for idx in selection.selectedIndexes():
                rows.add(idx.row())
            lines = []
            for r in sorted(rows):
                cells = []
                for c in range(model.columnCount()):
                    item = model.item(r, c)
                    cells.append(item.text() if item else "")
                lines.append("\t".join(cells))
            if lines:
                QApplication.clipboard().setText("\n".join(lines))
                self.set_status(f"已复制 {len(lines)} 行")
        self.btn_copy_info.setIcon(action_icon("done"))
        self._copy_feedback.start(1200)

    # ==================== 双击左侧树：打开表数据 ====================

    def _on_view_table_data(self, conn_id: str, database: str, table: str):
        """双击表/视图 → 在当前激活的 Tab 中加载"""
        config = self.tree_panel.get_connection_config(conn_id)
        if config is None:
            self.set_status("找不到连接配置")
            return

        # 空白 Tab 可以复用；已有 SQL 的查询必须保留并新开一个 Tab。
        tab = self._current_query_tab()
        created_new_tab = tab is None or tab.has_sql() or tab.is_dirty()
        if created_new_tab:
            tab = self._add_query_tab(
                conn_id=conn_id,
                database=database,
                tab_title=table,
            )

        # 设置环境
        if not created_new_tab:
            tab.populate_connections(
                self.tree_panel.get_all_connection_configs()
            )
        tab.set_env(conn_id, database)
        tab.load_table_preview(config, database, table)

    # ==================== 单击左侧树：显示表结构 ====================

    def _on_view_table_info(self, conn_id: str, database: str, table: str):
        config = self.tree_panel.get_connection_config(conn_id)
        if config is None:
            return
        self._current_conn_id = conn_id
        self._current_database = database
        self._current_table = table
        self._ddl_worker = None
        self.info_title_label.setText(f"{database}.{table}")
        self.info_title_label.setToolTip(f"{database}.{table}")

        # 重置 DDL 缓存
        self._current_ddl_text = ""
        self._current_ddl_source = ""
        self._current_ddl_status = ""
        self._ddl_find_index = -1
        self.ddl_text_edit.clear()
        self.ddl_status_label.setText("等待加载 DDL")
        self.ddl_text_edit.setPlaceholderText("切换到「DDL」查看建表 SQL")

        self._load_table_columns(config, database, table)
        # 用户停留在 DDL 模式时，切换表后立即加载新表 DDL。
        if self._current_info_mode == "ddl":
            self._load_ddl()

    def _load_table_columns(self, config, database, table):
        """加载字段列表到表格视图"""
        self.info_model.clear()
        worker = _ColumnsWorker(config, database, table, self)
        self._cols_worker = worker
        self._track_background_worker(worker)

        def _on_result(ok: bool, payload):
            if self._cols_worker is not worker:
                return
            self._cols_worker = None
            if not ok:
                self.info_model.clear()
                self.info_title_label.setText(f"❌ {database}.{table} 获取字段失败：{payload}")
                return
            cols = payload
            self.info_model.setHorizontalHeaderLabels(["列名", "类型", "注释"])
            bold = QFont(); bold.setBold(True)
            for c in cols:
                name_item = QStandardItem(c.get("name", ""))
                name_item.setFont(bold)
                name_item.setEditable(False)
                type_item = QStandardItem(c.get("type", ""))
                type_item.setEditable(False)
                comment_item = QStandardItem(c.get("comment", "") or "")
                comment_item.setEditable(False)
                self.info_model.appendRow([name_item, type_item, comment_item])
            self.info_title_label.setText(f"{database}.{table}  ({len(cols)} 字段)")

        worker.finished_signal.connect(_on_result)
        worker.start()

    def _load_ddl(self):
        if not self._current_conn_id or not self._current_database or not self._current_table:
            return
        config = self.tree_panel.get_connection_config(self._current_conn_id)
        if config is None:
            return

        self.ddl_text_edit.setPlainText("正在获取建表 SQL …")
        self.ddl_status_label.setText("正在加载 DDL …")
        worker = _DdlWorker(config, self._current_database, self._current_table, self)
        self._ddl_worker = worker
        self._track_background_worker(worker)

        def _on_result(ok: bool, payload):
            if self._ddl_worker is not worker:
                return
            self._ddl_worker = None
            if not ok:
                self._current_ddl_text = ""
                self._current_ddl_source = ""
                self._current_ddl_status = ""
                self.ddl_status_label.setText("DDL 获取失败")
                self.ddl_text_edit.setPlainText(f"获取 DDL 失败：{payload}")
                self.set_status(f"获取 DDL 失败：{payload}", 8000)
                return
            self._current_ddl_text = payload.ddl
            self._current_ddl_source = payload.source
            self._current_ddl_status = payload.status
            self.ddl_status_label.setText(
                f"来源：{payload.source}｜状态：{payload.status}"
            )
            self.ddl_text_edit.setPlainText(payload.ddl)
            self.set_status(f"DDL 已加载（{payload.status}）")

        worker.finished_signal.connect(_on_result)
        worker.start()

    def _track_background_worker(self, worker):
        self._background_workers.add(worker)
        worker.finished.connect(
            lambda *_args, completed_worker=worker:
                self._background_worker_finished.emit(completed_worker)
        )

    @Slot(object)
    def _forget_background_worker(self, worker):
        self._background_workers.discard(worker)
        worker.deleteLater()

    # ==================== 连接状态变更 ====================

    def _on_connection_state_changed(self, conn_id: str, is_connected: bool):
        """连接/断开时同步所有 QueryTab 的环境选择器"""
        connected = self.tree_panel.get_all_connection_configs()
        for i in range(self.query_stack.count()):
            tab = self.query_stack.widget(i)
            tab.populate_connections(connected)

    # ==================== F5 快捷键 ====================

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_F5:
            tab = self._current_query_tab()
            if tab:
                tab.run_sql()
            event.accept()
            return
        super().keyPressEvent(event)

    # ==================== 样式 ====================

    def _apply_style(self):
        self.setStyleSheet(MAIN_STYLE)

    # ==================== 槽函数 ====================

    def _on_new_root_folder(self):
        self.tree_panel._on_new_folder_at_root()

    def _on_new_root_connection(self):
        self.tree_panel._on_new_connection_at_root()

    def _on_refresh(self):
        self._tree_mgr.load()
        self.tree_panel.refresh()
        self.set_status("连接树已刷新")

    def _on_about(self):
        supported = " / ".join(DB_TYPE_LABELS[t] for t in DB_TYPES)
        QMessageBox.about(
            self,
            "关于 DB Query Tool",
            "<h3>DB Query Tool</h3>"
            "<p>仿 Navicat 数据库连接查询器</p>"
            "<p>版本: " + APP_VERSION + "</p><hr>"
            "<p>支持：" + supported + "</p>"
            "<p>特性：多 Tab 独立查询 / 环境选择器 / 表结构+DDL 双模式</p>",
        )

    def _on_connection_selected(self, connection_id: str):
        node = self._tree_mgr.find_node(connection_id)
        if node and node.connection:
            self.set_status(f"已选择连接: {node.name} ({node.connection.host})")

    def closeEvent(self, event):
        tabs = [
            self.query_stack.widget(index)
            for index in range(self.query_stack.count())
        ]
        if self._waiting_for_database_results(tabs):
            event.ignore()
            return
        dirty_tabs = [
            tab for tab in tabs
            if isinstance(tab, QueryTab) and tab.is_dirty()
        ]
        if dirty_tabs:
            choice = ExitDialog(self, len(dirty_tabs)).exec()
            if choice == QDialog.Accepted:
                if not all(self._save_query_tab(tab) for tab in dirty_tabs):
                    event.ignore()
                    return
            elif choice != ExitDialog.DISCARD:
                event.ignore()
                return
        # 清理所有 Tab 中的 worker
        for i in range(self.query_stack.count()):
            tab = self.query_stack.widget(i)
            if isinstance(tab, QueryTab) and not tab.cleanup():
                self.set_status("后台查询仍在取消中，请稍后再退出")
                event.ignore()
                return
        if not self._wait_for_background_workers():
            self.set_status("后台数据库操作仍在结束中，请稍后再退出")
            event.ignore()
            return
        if not self.tree_panel.cleanup():
            self.set_status("连接树后台操作仍在结束中，请稍后再退出")
            event.ignore()
            return
        ConnectionManager.close_all_connections()
        self._tree_mgr.save()
        event.accept()

    def _wait_for_background_workers(self, timeout_ms=5000):
        workers = tuple(self._background_workers)
        for worker in workers:
            if worker.isRunning():
                worker.requestInterruption()
                worker.quit()
        deadline = time.monotonic() + max(0, timeout_ms) / 1000
        for worker in workers:
            if worker.isRunning():
                try:
                    remaining_ms = max(
                        0, int((deadline - time.monotonic()) * 1000)
                    )
                    if not worker.wait(remaining_ms):
                        return False
                except Exception:
                    return False
        return True
