"""独立查询 Tab 组件 — 每个 Tab 包含：环境选择器 + SQL编辑器 + 数据结果表"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QApplication,
    QPushButton, QComboBox, QTableView, QHeaderView, QAbstractItemView,
    QSizePolicy, QMessageBox, QSplitter, QStyle,
    QMenu,
)
import threading
import time
from copy import deepcopy
from datetime import date, datetime, time as datetime_time
from decimal import Decimal

from PySide6.QtCore import (
    QItemSelectionModel, QObject, QRunnable, QSize, Qt, QThread, QThreadPool,
    QTimer, Signal, Slot,
)
from PySide6.QtGui import (
    QKeySequence, QShortcut,
)

from core.connection_manager import (
    ConnectionManager,
    QUERY_CANCELLED_MESSAGE,
    QueryExecutionResult,
    classify_sql_statement,
    get_transaction_confirmation_statements,
    split_sql_statements,
    validate_sql_safety,
)
from core.query_result_store import QueryResultStore
from core.query_editing import parse_single_table_select
from core.metadata_cache import connection_metadata_key
from core.timestamp_sql import get_timestamp_query_options, transform_sql_timestamps
from core.logging_utils import audit_event, sql_fingerprint
from models.connection_config import ConnectionConfig
from ui.sql_editor import SqlEditor, extract_table_references
from ui.export_dialog import ExportDialog
from ui.find_bar import FindBar, FindableTableView
from ui.query_result_model import QueryResultTableModel
from ui.result_cell_delegate import ResultCellDelegate
from config.app_settings import (
    DEFAULT_TABLE_QUERY_LIMIT,
    PREVIEW_ROW_LIMIT,
    TREE_SCHEMA_LEVEL_DB_TYPES,
)

RESULT_COLUMN_RESIZE_SAMPLE_LIMIT = 100
QUERY_WORKER_POOL_SIZE = max(1, min(QThread.idealThreadCount(), 8))
_QUERY_THREAD_POOL = QThreadPool()
_QUERY_THREAD_POOL.setMaxThreadCount(QUERY_WORKER_POOL_SIZE)
_QUERY_THREAD_POOL.setExpiryTimeout(30_000)


# ---------- 后台线程 ----------
class _DatabasesWorker(QThread):
    """后台获取数据库列表"""
    finished_signal = Signal(object, object)

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self._config = config

    def run(self):
        ok, payload = ConnectionManager.list_databases(self._config)
        self.finished_signal.emit(ok, payload)


class _CompletionWorker(QThread):
    """后台获取当前数据库的表和视图，用于 SQL 输入联想。"""

    finished_signal = Signal(object)

    def __init__(self, config, database, parent=None):
        super().__init__(parent)
        self._config = config
        self._database = database

    def run(self):
        names = []
        tables_ok, tables = ConnectionManager.list_tables(
            self._config, self._database
        )
        if tables_ok:
            names.extend(tables)
        views_ok, views = ConnectionManager.list_views(
            self._config, self._database
        )
        if views_ok:
            names.extend(views)
        self.finished_signal.emit(names)


class _ColumnsCompletionWorker(QThread):
    """后台按正在编辑的 SQL 表引用加载字段。"""

    finished_signal = Signal(object)

    def __init__(self, config, database, tables, parent=None):
        super().__init__(parent)
        self._config = config
        self.database = database
        self.tables = list(tables)

    def run(self):
        result = {}
        for table in self.tables:
            if self.isInterruptionRequested():
                break
            ok, columns = ConnectionManager.get_table_columns(
                self._config, self.database, table
            )
            result[table] = columns if ok else []
        self.finished_signal.emit(result)


class _QueryWorkerSignals(QObject):
    finished_signal = Signal(object, object)


class _QueryWorker(QRunnable):
    """在复用线程池中执行 SQL，复用线程级数据库连接。"""

    def __init__(self, config, database, sql, parent=None):
        super().__init__()
        self.setAutoDelete(False)
        self._signals = _QueryWorkerSignals(parent)
        self._config = config
        self._database = database
        self._sql = sql
        self._cancel_event = threading.Event()
        self._done_event = threading.Event()
        self._state_lock = threading.Lock()
        self._connection = None
        self._cursor = None
        self._state = "created"

    @property
    def finished_signal(self):
        return self._signals.finished_signal

    def start(self):
        with self._state_lock:
            if self._state != "created":
                raise RuntimeError("查询任务只能提交一次")
            self._state = "queued"
        _QUERY_THREAD_POOL.start(self)

    def isRunning(self):
        with self._state_lock:
            return self._state in {"queued", "running"}

    def wait(self, timeout=0xFFFFFFFF):
        if timeout == 0xFFFFFFFF:
            return self._done_event.wait()
        return self._done_event.wait(max(0, timeout) / 1000)

    def quit(self):
        self.request_cancel()

    def requestInterruption(self):
        self.request_cancel()

    def _set_connection(self, connection):
        with self._state_lock:
            self._connection = connection
            cancelled = self._cancel_event.is_set()
        if cancelled:
            self._cancel_object(connection)

    def _set_cursor(self, cursor):
        with self._state_lock:
            self._cursor = cursor
            cancelled = self._cancel_event.is_set()
        if cancelled:
            self._cancel_object(cursor)

    @staticmethod
    def _cancel_object(obj):
        if obj is None:
            return False
        for method_name in ("cancel", "interrupt"):
            method = getattr(obj, method_name, None)
            if callable(method):
                try:
                    method()
                    return True
                except Exception:
                    pass
        return False

    def request_cancel(self):
        self._cancel_event.set()
        with self._state_lock:
            cursor = self._cursor
            connection = self._connection
            queued = self._state == "queued"
        if queued and _QUERY_THREAD_POOL.tryTake(self):
            self._finish(False, QUERY_CANCELLED_MESSAGE)
            return
        cancelled = self._cancel_object(cursor)
        if not cancelled:
            cancelled = self._cancel_object(connection)
        # PyMySQL has no cancel API. Closing its socket is the only way to
        # unblock a query that is currently waiting in the server.
        if not cancelled and connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def is_cancel_requested(self):
        return self._cancel_event.is_set()

    def run(self):
        with self._state_lock:
            if self._state == "finished":
                return
            self._state = "running"
        if self._cancel_event.is_set():
            self._finish(False, QUERY_CANCELLED_MESSAGE)
            return
        result_store = QueryResultStore(PREVIEW_ROW_LIMIT)
        ok = False
        payload = "查询未能完成"
        try:
            ConnectionManager.retain_current_thread_connection_owner(
                QThread.currentThread()
            )
            ok, payload = ConnectionManager.execute_query(
                self._config,
                self._database,
                self._sql,
                PREVIEW_ROW_LIMIT,
                cancel_event=self._cancel_event,
                connection_callback=self._set_connection,
                cursor_callback=self._set_cursor,
                row_callback=result_store.append_batch,
            )
            if ok:
                execution_result = payload
                if execution_result.has_result_set:
                    parsed = parse_single_table_select(self._sql, self._config.db_type)
                    if parsed and ("schema" in parsed or self._can_resolve_edit_target()):
                        table = parsed["table"]
                        schema = parsed.get("schema")
                        key_options = {"table_is_quoted": parsed["table_quoted"]}
                        if self._config.db_type == "postgresql" and not parsed["table_quoted"]:
                            table = table.lower()
                        if schema is not None:
                            if self._config.db_type in {"postgresql", "oracle", "dm"}:
                                normalize = (
                                    str.lower if self._config.db_type == "postgresql"
                                    else str.upper
                                )
                                if not parsed["table_quoted"]:
                                    table = normalize(table)
                                if not parsed["schema_quoted"]:
                                    schema = normalize(schema)
                            key_options["table_schema"] = schema
                        keys_ok, primary_keys = ConnectionManager.get_table_primary_keys(
                            self._config,
                            self._database,
                            table,
                            **key_options,
                        )
                        column_indexes = {
                            str(name): index
                            for index, name in enumerate(execution_result.columns)
                        }
                        if (
                            keys_ok
                            and primary_keys
                            and len(column_indexes) == len(execution_result.columns)
                            and all(
                                str(key) in column_indexes
                                for key in primary_keys
                            )
                        ):
                            execution_result.edit_table = table
                            execution_result.edit_table_quoted = parsed["table_quoted"]
                            execution_result.edit_schema = schema
                            execution_result.edit_columns = list(
                                execution_result.columns
                            )
                            execution_result.edit_primary_keys = list(primary_keys)
                    result_store.finalize(
                        execution_result.columns,
                        execution_result.total_count,
                    )
                    execution_result.row_source = result_store
                else:
                    result_store.close()
            else:
                result_store.close()
        except Exception as exc:
            result_store.close()
            payload = (
                f"数据库已提交，但处理结果失败，请勿重复执行: {exc}"
                if ok else f"执行查询失败: {exc}"
            )
            ok = False
        finally:
            with self._state_lock:
                self._cursor = None
                self._connection = None
        self._finish(ok, payload)

    def _finish(self, ok, payload):
        with self._state_lock:
            self._state = "finished"
            self._done_event.set()
        self.finished_signal.emit(ok, payload)
        self._signals.deleteLater()

    def _can_resolve_edit_target(self):
        db_type = self._config.db_type
        if db_type in {"mysql", "sqlserver"}:
            return True
        if db_type == "postgresql":
            return True
        if db_type in {"oracle", "dm"}:
            return str(self._database or "").casefold() == str(
                self._config.user or ""
            ).casefold()
        return False


class _TablePreviewWorker(QThread):
    finished_signal = Signal(object, object)

    def __init__(self, config, database, table, parent=None):
        super().__init__(parent)
        self._config = config
        self._database = database
        self._table = table

    def run(self):
        try:
            ok, payload = ConnectionManager.query_table_preview(
                self._config, self._database, self._table, DEFAULT_TABLE_QUERY_LIMIT
            )
            if ok:
                columns, rows = payload
                result = QueryExecutionResult(
                    columns, rows, len(rows), None, "SELECT", True
                )
                schema = (
                    "dbo" if self._config.db_type == "sqlserver" else self._database
                )
                keys_ok, keys = ConnectionManager.get_table_primary_keys(
                    self._config, self._database, self._table,
                    table_is_quoted=True, table_schema=schema,
                )
                if keys_ok and keys:
                    result.edit_table = self._table
                    result.edit_table_quoted = True
                    result.edit_primary_keys = keys
                    result.edit_schema = schema
                payload = result
        except Exception as exc:
            ok, payload = False, str(exc)
        self.finished_signal.emit(ok, payload)


class _CellUpdateWorker(QThread):
    finished_signal = Signal(object, object)

    def __init__(
        self, config, database, table, column, value, primary_keys, key_values,
        expected_old_value=None, table_is_quoted=False, table_schema=None, parent=None,
    ):
        super().__init__(parent)
        self._config = config
        self._database = database
        self._table = table
        self._column = column
        self._value = value
        self._primary_keys = primary_keys
        self._key_values = key_values
        self._expected_old_value = expected_old_value
        self._table_is_quoted = table_is_quoted
        self._table_schema = table_schema

    def run(self):
        result = ConnectionManager.update_table_cell(
            self._config,
            self._database,
            self._table,
            self._column,
            self._value,
            self._primary_keys,
            self._key_values,
            expected_old_value=self._expected_old_value,
            table_is_quoted=self._table_is_quoted,
            table_schema=self._table_schema,
        )
        self.finished_signal.emit(*result)


class QueryTab(QWidget):
    """独立查询 Tab — 可装入 QTabWidget 中

    Signals:
        title_changed(str) — 标题变更时通知父级更新 Tab 标签
        status_message(str, int) — 状态栏消息转发
    """

    title_changed = Signal(str)
    status_message = Signal(str, int)

    def __init__(self, conn_id: str = "", database: str = "",
                 initial_sql: str = "", tab_title: str = "查询", parent=None):
        super().__init__(parent)
        self._current_conn_id = conn_id
        self._current_database = database
        self._target_database = database
        self._tab_title = tab_title
        self._databases_worker = None
        self._completion_worker = None
        self._column_completion_worker = None
        self._column_completion_cache = {}
        self._metadata_generation = 0
        self._query_worker = None
        self._cell_update_worker = None
        self._background_workers = set()
        self._query_generation = 0
        self._query_cancel_requested = False
        self._pending_table_preview = None
        self._query_started_at = None
        self._result_columns = []
        self._result_rows = []
        self._result_store = None
        self._result_origin = None
        self._result_edit_context = None
        self._result_total_count = 0
        self._result_context = "查询"
        self._completion_databases = []
        self._completion_tables = []
        self._completion_columns = []
        self._completion_current_table = ""
        self._saved_query_id = ""
        self._saved_query_name = ""
        self._saved_sql = ""
        self._is_dirty = False
        self._suppress_dirty = True
        self._table_preview_mode = False

        self._setup_ui()
        self._query_elapsed_timer = QTimer(self)
        self._query_elapsed_timer.setInterval(100)
        self._query_elapsed_timer.timeout.connect(self._update_query_elapsed)
        self.sql_edit.execute_requested.connect(self.run_sql)
        self._column_completion_timer = QTimer(self)
        self._column_completion_timer.setSingleShot(True)
        self._column_completion_timer.setInterval(250)
        self._column_completion_timer.timeout.connect(
            self._update_sql_column_completions
        )
        self.sql_edit.textChanged.connect(self._schedule_column_completions)
        self.sql_edit.textChanged.connect(self._on_sql_changed)
        if initial_sql:
            self.sql_edit.setPlainText(initial_sql)
        self._suppress_dirty = False
        self._set_dirty(bool(initial_sql.strip()))
        # 延迟设置环境（在父级调用 set_env 或外部注入 connected_configs 后）
        self._pending_conn_id = conn_id
        self._pending_db = database
        self._pending_sql = initial_sql

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # ---------- 环境选择栏 ----------
        env_bar = QWidget()
        env_bar.setObjectName("envBar")
        env_layout = QHBoxLayout(env_bar)
        env_layout.setContentsMargins(8, 4, 8, 4)
        env_layout.setSpacing(8)

        env_layout.addWidget(QLabel("连接:"))
        self.env_conn_combo = QComboBox()
        self.env_conn_combo.setObjectName("envConnCombo")
        self.env_conn_combo.setMinimumWidth(130)
        self.env_conn_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.env_conn_combo.currentIndexChanged.connect(self._on_env_conn_changed)
        env_layout.addWidget(self.env_conn_combo)

        self.env_db_label = QLabel("数据库:")
        env_layout.addWidget(self.env_db_label)
        self.env_db_combo = QComboBox()
        self.env_db_combo.setObjectName("envDbCombo")
        self.env_db_combo.setMinimumWidth(100)
        self.env_db_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.env_db_combo.currentTextChanged.connect(self._on_env_db_changed)
        env_layout.addWidget(self.env_db_combo)

        env_layout.addStretch()
        layout.addWidget(env_bar)

        # ---------- 操作按钮栏 ----------
        sql_bar = QWidget()
        sql_bar.setObjectName("sqlBar")
        bl = QHBoxLayout(sql_bar)
        bl.setContentsMargins(6, 4, 6, 4)
        bl.setSpacing(6)
        self.lbl_title = QLabel(self._tab_title)
        self.lbl_title.setStyleSheet("font-weight:bold;color:#333;")
        bl.addWidget(self.lbl_title)
        bl.addStretch()
        self.btn_run = QPushButton()
        self.btn_run.setObjectName("btnRunSql")
        self.btn_run.setFixedSize(34, 28)
        self.btn_run.setIconSize(QSize(16, 16))
        self.btn_run.setCursor(Qt.PointingHandCursor)
        self.btn_run.clicked.connect(self._on_run_button_clicked)
        self._set_run_button_state(False)
        bl.addWidget(self.btn_run)
        self.btn_clear = QPushButton("清空")
        self.btn_clear.clicked.connect(lambda: self.sql_edit.clear())
        bl.addWidget(self.btn_clear)
        self.btn_edit_query = QPushButton("✏️ 编辑查询")
        self.btn_edit_query.setCursor(Qt.PointingHandCursor)
        self.btn_edit_query.clicked.connect(self._show_sql_editor)
        self.btn_edit_query.hide()
        bl.addWidget(self.btn_edit_query)
        layout.addWidget(sql_bar)

        # ---------- SQL 编辑器 + 数据表（上下分割） ----------
        v_split = QSplitter(Qt.Vertical)
        v_split.setHandleWidth(2)

        self.sql_edit = SqlEditor()
        v_split.addWidget(self.sql_edit)

        # 数据结果区域
        self.data_wrap = QWidget()
        dl = QVBoxLayout(self.data_wrap)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(0)

        # 结果标题栏
        title_bar = QWidget()
        title_bar.setObjectName("dataTitleBar")
        tl = QHBoxLayout(title_bar)
        tl.setContentsMargins(12, 4, 12, 4)
        tl.setSpacing(8)
        self.data_title_label = QLabel("结果")
        self.data_title_label.setStyleSheet("font-weight:bold;color:#555;")
        tl.addWidget(self.data_title_label)
        tl.addStretch()
        self.btn_export = QPushButton()
        self.btn_export.setObjectName("btnDownloadResult")
        self.btn_export.setIcon(
            self.style().standardIcon(QStyle.SP_ArrowDown)
        )
        self.btn_export.setIconSize(QSize(16, 16))
        self.btn_export.setFixedSize(30, 28)
        self.btn_export.setToolTip("下载查询结果")
        self.btn_export.setCursor(Qt.PointingHandCursor)
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self._open_export_dialog)
        tl.addWidget(self.btn_export)
        dl.addWidget(title_bar)

        # 数据表
        self.data_model = QueryResultTableModel(self)
        self.data_model.cell_edit_requested.connect(
            self._on_result_cell_edit_requested
        )
        self.data_view = FindableTableView()
        self._result_cell_delegate = ResultCellDelegate(self.data_view)
        self.data_view.setItemDelegate(self._result_cell_delegate)
        self.data_view.setModel(self.data_model)
        self.data_view.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.data_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.data_view.customContextMenuRequested.connect(
            self._on_result_context_menu
        )
        self.data_view.setSelectionBehavior(QTableView.SelectItems)
        self.data_view.setSelectionMode(QTableView.ExtendedSelection)
        self.data_view.horizontalHeader().setContextMenuPolicy(
            Qt.CustomContextMenu
        )
        self.data_view.horizontalHeader().customContextMenuRequested.connect(
            self._on_result_header_context_menu
        )
        self._copy_result_shortcut = QShortcut(QKeySequence.Copy, self.data_view)
        self._copy_result_shortcut.activated.connect(self._copy_selected_result_cells)
        self.data_view.setAlternatingRowColors(True)
        self.data_view.horizontalHeader().setStretchLastSection(False)
        self.data_view.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.data_view.horizontalHeader().setResizeContentsPrecision(
            RESULT_COLUMN_RESIZE_SAMPLE_LIMIT
        )
        self.data_view.verticalHeader().setDefaultSectionSize(24)
        self.data_find_bar = FindBar(
            self.data_view.find_next, "在结果中搜索…（Ctrl+F）"
        )
        self.data_view.attach_find_bar(self.data_find_bar)
        self.data_view.status_message.connect(self.status_message)
        dl.addWidget(self.data_find_bar)
        dl.addWidget(self.data_view, 1)

        result_footer = QWidget()
        result_footer.setObjectName("resultFooter")
        footer_layout = QHBoxLayout(result_footer)
        footer_layout.setContentsMargins(12, 4, 12, 4)
        footer_layout.setSpacing(6)
        self.result_count_label = QLabel("")
        self.result_count_label.setObjectName("resultCountLabel")
        footer_layout.addWidget(self.result_count_label)
        self.edit_notice = QLabel()
        self.edit_notice.setStyleSheet("font-weight: 600; color: #c16a16;")
        footer_layout.addWidget(self.edit_notice)
        footer_layout.addStretch()
        self.query_elapsed_label = QLabel("用时：0.0 秒")
        self.query_elapsed_label.setObjectName("queryElapsedLabel")
        footer_layout.addWidget(self.query_elapsed_label)
        dl.addWidget(result_footer)

        v_split.addWidget(self.data_wrap)
        self._result_splitter = v_split
        self.data_wrap.hide()
        v_split.setSizes([1, 0])
        layout.addWidget(v_split, 1)

    # ==================== 环境选择器 ====================

    def populate_connections(self, connection_list: list):
        """填充连接下拉框。

        支持 [(conn_id, name, config), ...] 或
        [(conn_id, name, config, is_connected), ...]。
        仅展示已经建立连接的配置。
        """
        self.env_conn_combo.blockSignals(True)
        old_id = self.env_conn_combo.currentData()
        self.env_conn_combo.clear()
        self.env_conn_combo.addItem("-- 选择连接 --", "")

        for entry in connection_list:
            conn_id, name, config = entry[:3]
            is_connected = entry[3] if len(entry) > 3 else True
            if not is_connected:
                continue
            label = f"{name} ({config.host})"
            self.env_conn_combo.addItem(label, conn_id)

        # 恢复之前选中的连接；新 Tab 则使用构造时传入的连接。
        target = old_id or self._current_conn_id
        target_index = self.env_conn_combo.findData(target) if target else -1
        if target_index >= 0:
            self.env_conn_combo.setCurrentIndex(target_index)
        else:
            self.env_conn_combo.setCurrentIndex(0)
            self._invalidate_metadata_requests()
            self._current_conn_id = ""
            self._current_database = ""
            self.env_db_combo.clear()
            self.env_db_label.setText("数据库:")
        self.env_conn_combo.blockSignals(False)

        # blockSignals 期间不会触发数据库加载，主动为恢复的连接加载一次。
        if target_index >= 0 and target:
            self._on_env_conn_changed(target_index)
        else:
            self._sync_result_editability()

    def set_env(self, conn_id: str, database: str):
        """外部设置当前环境（不触发信号回调加载）"""
        self._current_conn_id = conn_id
        self._current_database = database
        self._target_database = database
        # 选连接
        for i in range(self.env_conn_combo.count()):
            if self.env_conn_combo.itemData(i) == conn_id:
                self.env_conn_combo.setCurrentIndex(i)
                break
        # 数据库会在 _on_env_conn_changed 中加载后恢复

    def _on_env_conn_changed(self, index: int):
        conn_id = self.env_conn_combo.currentData()
        self._invalidate_metadata_requests()
        if conn_id != self._current_conn_id:
            self._current_database = ""
            self._target_database = ""
        self._completion_databases = []
        self._completion_tables = []
        self._completion_columns = []
        self._completion_current_table = ""
        self._refresh_sql_completions()
        if not conn_id:
            self.env_db_combo.clear()
            self._current_conn_id = ""
            self._current_database = ""
            self.env_db_label.setText("数据库:")
            self._sync_result_editability()
            return
        self._current_conn_id = conn_id
        config = self._get_connection_config(conn_id)
        self.env_db_label.setText(
            "模式:" if config and config.db_type in TREE_SCHEMA_LEVEL_DB_TYPES
            else "数据库:"
        )
        # 触发主窗口通知以获取 config
        self._load_databases_for_conn(conn_id)
        self._sync_result_editability()

    def _load_databases_for_conn(self, conn_id: str):
        """加载数据库列表（需要外部提供 config getter）"""
        # 通过父级回调获取 config
        config = self._get_connection_config(conn_id)
        if config is None:
            return
        level_name = (
            "模式" if config.db_type in TREE_SCHEMA_LEVEL_DB_TYPES
            else "数据库"
        )
        self.env_db_label.setText(f"{level_name}:")

        self.env_db_combo.blockSignals(True)
        self.env_db_combo.clear()
        self.env_db_combo.addItem("⏳ 加载中…", "")
        self.env_db_combo.blockSignals(False)

        worker = _DatabasesWorker(config, self)
        generation = self._metadata_generation
        self._databases_worker = worker
        self._track_background_worker(worker)

        def _on_result(ok: bool, payload):
            if self._databases_worker is not worker or generation != self._metadata_generation:
                return
            self._databases_worker = None
            self.env_db_combo.blockSignals(True)
            self.env_db_combo.clear()
            if not ok:
                self.env_db_combo.addItem(f"❌ 加载失败", "")
                self.env_db_combo.blockSignals(False)
                self._sync_result_editability()
                self.status_message.emit(f"加载数据库列表失败: {payload}", 5000)
                return
            db_names = payload
            self._completion_databases = list(db_names)
            self._refresh_sql_completions()
            self.env_db_combo.addItem(f"-- 选择{level_name} --", "")
            for db in db_names:
                self.env_db_combo.addItem(f"▤ {db}", db)
            # 恢复数据库选择；连接级新查询不预选数据库。
            target_database = self._target_database or self._current_database
            if target_database and target_database in db_names:
                idx = self.env_db_combo.findData(target_database)
                if idx >= 0:
                    self.env_db_combo.setCurrentIndex(idx)
                    self._current_database = target_database
                    self._target_database = ""
                    self.env_db_combo.blockSignals(False)
                    self._sync_result_editability()
                    self._load_completion_objects(target_database)
                    return
            if db_names:
                self.env_db_combo.setCurrentIndex(0)
            self._current_database = ""
            self.env_db_combo.blockSignals(False)
            self._sync_result_editability()

        worker.finished_signal.connect(_on_result)
        worker.start()

    def _on_env_db_changed(self, text: str):
        db = self.env_db_combo.currentData()
        self._invalidate_metadata_requests()
        self._current_database = db or ""
        self._sync_result_editability()
        self._completion_tables = []
        self._completion_columns = []
        self._completion_current_table = ""
        self._refresh_sql_completions()
        if db:
            self._load_completion_objects(db)
            self._schedule_column_completions()

    def _load_completion_objects(self, database: str):
        """异步加载表/视图候选，不阻塞编辑器输入。"""
        conn_id = self.env_conn_combo.currentData() or self._current_conn_id
        config = self._get_connection_config(conn_id)
        if config is None or not database:
            return

        worker = _CompletionWorker(config, database, self)
        generation = self._metadata_generation
        self._completion_worker = worker
        self._track_background_worker(worker)

        def _on_result(names):
            if self._completion_worker is not worker or generation != self._metadata_generation:
                return
            self._completion_worker = None
            self._completion_tables = list(dict.fromkeys(names))
            self._refresh_sql_completions()

        worker.finished_signal.connect(_on_result)
        worker.start()

    def _refresh_sql_completions(self):
        self.sql_edit.set_completion_lists(
            db_names=self._completion_databases,
            table=self._completion_current_table,
            columns=self._completion_columns,
            table_names=self._completion_tables,
        )
        self.sql_edit.refresh_completion_popup()

    def _schedule_column_completions(self):
        self._column_completion_timer.start()

    def _update_sql_column_completions(self):
        """根据编辑中的 FROM/JOIN 表名补充 WHERE 等位置的字段候选。"""
        tables = extract_table_references(self.sql_edit.toPlainText())
        if not tables:
            self._completion_columns = []
            self._completion_current_table = ""
            self._refresh_sql_completions()
            return

        conn_id = self.env_conn_combo.currentData() or self._current_conn_id
        database = self.env_db_combo.currentData() or self._current_database
        self._completion_current_table = tables[0]
        config = self._get_connection_config(conn_id)
        if config is None or not conn_id or not database:
            self._completion_columns = []
            self._refresh_sql_completions()
            return
        config_key = connection_metadata_key(config)

        cached_columns = []
        missing_tables = []
        for table in tables:
            cache_key = (config_key, database, table)
            if cache_key in self._column_completion_cache:
                cached_columns.extend(self._column_completion_cache[cache_key])
            else:
                missing_tables.append(table)
        self._completion_columns = cached_columns
        self._refresh_sql_completions()

        if not missing_tables or not conn_id or not database:
            return
        if (
            self._column_completion_worker is not None
        ):
            # 当前请求完成后会按最新 SQL 再计算一次，避免输入过程阻塞 UI。
            return

        worker = _ColumnsCompletionWorker(
            config, database, missing_tables, self
        )
        self._column_completion_worker = worker
        generation = self._metadata_generation
        self._track_background_worker(worker)

        def _on_result(result):
            if self._column_completion_worker is not worker or generation != self._metadata_generation:
                return
            self._column_completion_worker = None
            for table, columns in result.items():
                cache_key = (config_key, database, table)
                self._column_completion_cache[cache_key] = list(columns)
            self._update_sql_column_completions()

        worker.finished_signal.connect(_on_result)
        worker.start()

    # ==================== 获取连接配置（由父级注入） ====================

    def _get_connection_config(self, conn_id: str) -> ConnectionConfig | None:
        """子类可覆盖或通过 lambda 注入"""
        return None

    def set_config_getter(self, getter):
        """注入连接配置获取函数: (conn_id) -> ConnectionConfig|None"""
        self._get_connection_config = getter
        self._schedule_column_completions()

    # ==================== 保存状态 ====================

    def _on_sql_changed(self):
        if self._suppress_dirty:
            return
        current_sql = self.sql_edit.toPlainText()
        if self._saved_query_id:
            self._set_dirty(current_sql != self._saved_sql)
        else:
            self._set_dirty(bool(current_sql.strip()))

    def _set_dirty(self, dirty: bool):
        changed = self._is_dirty != dirty
        self._is_dirty = dirty
        if changed or dirty:
            self._emit_display_title()

    def _emit_display_title(self):
        db = self._current_database or "--"
        if self._saved_query_name:
            base = f"{self._saved_query_name}（{db}）"
        else:
            base = f"{self._tab_title}（{db}）"
        title = f"{base} *" if self._is_dirty else base
        self.lbl_title.setText(title)
        self.title_changed.emit(title)

    def mark_saved(self, query_id: str, name: str, sql: str | None = None):
        self._saved_query_id = query_id
        self._saved_query_name = name
        self._tab_title = name
        self._saved_sql = self.sql_edit.toPlainText() if sql is None else sql
        self._is_dirty = False
        self._emit_display_title()

    def is_dirty(self) -> bool:
        return self._is_dirty

    def has_sql(self) -> bool:
        return bool(self.sql_edit.toPlainText().strip())

    def get_saved_query_id(self) -> str:
        return self._saved_query_id

    def get_saved_query_name(self) -> str:
        return self._saved_query_name

    # ==================== SQL 执行 ====================

    def _start_query_timer(self):
        self._query_started_at = time.monotonic()
        self.query_elapsed_label.setText("用时：0.00 秒")
        self._query_elapsed_timer.start()

    def _update_query_elapsed(self):
        if self._query_started_at is None:
            return
        elapsed = max(0.0, time.monotonic() - self._query_started_at)
        if elapsed < 60:
            text = f"用时：{elapsed:.2f} 秒"
        else:
            minutes, seconds = divmod(elapsed, 60)
            text = f"用时：{int(minutes)} 分 {seconds:.1f} 秒"
        self.query_elapsed_label.setText(text)

    def _finish_query_timer(self):
        self._update_query_elapsed()
        self._query_elapsed_timer.stop()
        self._query_started_at = None

    def _sql_for_execution(self) -> str:
        cursor = self.sql_edit.textCursor()
        if cursor.hasSelection():
            sql = cursor.selectedText().replace("\u2029", "\n")
        else:
            sql = self.sql_edit.toPlainText()
        sql = sql.strip()
        while sql.endswith(";"):
            sql = sql[:-1].rstrip()
        return sql

    def _confirm_transaction_statement(self, sql: str, db_type: str = "") -> bool:
        is_safe, safety_message = validate_sql_safety(sql, db_type)
        if not is_safe:
            QMessageBox.critical(self, "已阻止危险操作", safety_message)
            return False
        confirmation_statements = get_transaction_confirmation_statements(
            sql, db_type
        )
        if not confirmation_statements:
            return True

        labels = {
            "INSERT": "新增",
            "UPDATE": "更新",
            "DELETE": "删除",
            "MERGE": "合并更新",
            "PROCEDURAL": "过程块/存储过程调用",
            "DROP": "删除数据库对象",
            "DDL": "变更数据库结构",
            "EXTERNAL_DATA": "批量导入/导出或外部数据操作",
            "PRIVILEGE": "修改账号或权限",
        }
        operation_names = list(dict.fromkeys(
            labels[statement_type]
            for _, statement_type, _, _ in confirmation_statements
        ))
        high_risk_statements = [
            (position, statement_type, risk_reason)
            for position, statement_type, _, risk_reason
            in confirmation_statements
            if risk_reason
        ]
        has_high_risk = bool(high_risk_statements)
        operation_summary = "、".join(operation_names)
        box = QMessageBox(self)
        box.setWindowTitle("高危操作确认" if has_high_risk else "事务操作确认")
        box.setIcon(QMessageBox.Critical if has_high_risk else QMessageBox.Warning)
        if has_high_risk:
            box.setText(f"检测到高危操作（{operation_summary}）！")
            risk_labels = {
                "missing_where": "没有 WHERE 条件",
                "tautological_where": "WHERE 条件明显恒为真",
                "opaque_procedural_block": "内部操作无法可靠静态分析",
                "destructive_ddl": "删除数据库对象，操作可能不可逆",
                "schema_change": "结构变更可能持有排他锁或造成数据丢失",
                "external_data_access": "可能访问外部数据源或写入外部目标",
                "privilege_change": "改变账号、角色或权限范围",
            }
            statement_details = "、".join(
                f"第 {position} 条 {labels[statement_type]}："
                f"{risk_labels[risk_reason]}"
                for position, statement_type, risk_reason in high_risk_statements
            )
            box.setInformativeText(
                "仅在确认确实需要批量修改数据时继续。执行成功后事务会立即提交；"
                "提交前失败或取消时会尝试回滚当前事务，已提交的操作无法撤销。\n"
                f"风险语句：{statement_details}\n\n"
                f"SQL：\n{sql[:2000]}"
            )
            if any(
                risk_reason == "opaque_procedural_block"
                for _, _, risk_reason in high_risk_statements
            ):
                box.setInformativeText(
                    "过程块或存储过程调用的内部操作无法可靠静态分析，且可能包含显式 COMMIT，"
                    "因此执行失败或取消时不保证可回滚。请先人工审查完整脚本。\n"
                    f"风险语句：{statement_details}\n\n"
                    f"SQL：\n{sql[:2000]}"
                )
            elif any(
                risk_reason in {"destructive_ddl", "schema_change"}
                for _, _, risk_reason in high_risk_statements
            ):
                box.setInformativeText(
                    "结构变更可能阻塞其他会话或造成不可逆的数据损失。请确认目标连接、数据库和对象名称。"
                    "部分数据库会在执行 DDL 时隐式提交。\n"
                    f"风险语句：{statement_details}\n\n"
                    f"SQL：\n{sql[:2000]}"
                )
            elif any(
                risk_reason in {"external_data_access", "privilege_change"}
                for _, _, risk_reason in high_risk_statements
            ):
                box.setInformativeText(
                    "此操作可能访问外部文件/数据源，或改变数据库账号与权限。"
                    "请确认资源路径、目标对象和授权范围。\n"
                    f"风险语句：{statement_details}\n\n"
                    f"SQL：\n{sql[:2000]}"
                )
        else:
            box.setText(f"确认执行脚本中的写操作（{operation_summary}）吗？")
            box.setInformativeText(
                "执行成功后立即提交。提交前失败或取消时会尝试回滚当前事务，已提交的操作无法撤销。\n\n"
                f"SQL：\n{sql[:2000]}"
            )
        continue_button = box.addButton("继续执行", QMessageBox.AcceptRole)
        cancel_button = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel_button)
        box.exec()
        return box.clickedButton() is continue_button

    def _set_run_button_state(self, running: bool, cancelling: bool = False):
        self.btn_run.setProperty("running", running)
        self.btn_run.setProperty("cancelling", cancelling)
        icon_type = QStyle.SP_MediaPause if running else QStyle.SP_MediaPlay
        self.btn_run.setIcon(self.style().standardIcon(icon_type))
        self.btn_run.setToolTip("取消查询" if running else "执行查询 (F5)")
        self.btn_run.setEnabled(not cancelling)
        self.btn_run.style().unpolish(self.btn_run)
        self.btn_run.style().polish(self.btn_run)

    def _on_run_button_clicked(self):
        if self._query_worker is not None and self._query_worker.isRunning():
            self.cancel_query()
            return
        self.run_sql()

    def cancel_query(self):
        worker = self._query_worker
        if worker is None or not worker.isRunning():
            return
        self._query_cancel_requested = True
        self._set_run_button_state(True, cancelling=True)
        self.data_title_label.setText("正在取消查询…")
        self.result_count_label.setText("正在取消查询…")
        worker.request_cancel()

    def run_sql(self):
        if getattr(self, "_preview_worker", None) is not None:
            self.status_message.emit("表预览尚未完成，请稍后再执行查询", 3000)
            return
        if self._query_worker is not None:
            self.cancel_query()
            return
        if self._cell_update_worker is not None:
            self.status_message.emit("字段更新尚未完成，请稍后重试查询", 3000)
            return
        sql = self._sql_for_execution()
        if not sql:
            QMessageBox.information(self, "提示", "请输入 SQL 语句")
            return

        conn_id = self.env_conn_combo.currentData()
        database = self.env_db_combo.currentData()

        if not conn_id:
            QMessageBox.information(self, "提示", "请先在顶部选择连接")
            return
        if not database:
            QMessageBox.information(self, "提示", "请先在顶部选择数据库")
            return

        self._current_conn_id = conn_id
        self._current_database = database

        config = deepcopy(self._get_connection_config(conn_id))
        if config is None:
            QMessageBox.warning(self, "错误", "找不到连接配置")
            return
        conversion_options = get_timestamp_query_options()
        if (
            conversion_options["enabled"]
            and classify_sql_statement(sql, config.db_type) == "SELECT"
            and len(split_sql_statements(sql, db_type=config.db_type)) == 1
        ):
            try:
                converted_sql = transform_sql_timestamps(
                    sql,
                    conversion_options["direction"],
                    conversion_options["timezone"],
                    conversion_options["precision"],
                    config.db_type,
                )
            except ValueError as exc:
                QMessageBox.warning(self, "时间转换失败", str(exc))
                return
            if converted_sql != sql:
                sql = converted_sql
                self.status_message.emit("已按时间转换设置处理 SQL 时间字面量", 5000)
        if not self._confirm_transaction_statement(sql, config.db_type):
            return
        if not self._matches_environment(config, database):
            self.status_message.emit("连接或数据库已变更，已取消执行，请核对后重试", 5000)
            return

        self._show_result_panel()

        # 更新 Tab 标题为 SQL 摘要
        short_sql = sql[:50].replace("\n", " ").strip()
        if len(sql) > 50:
            short_sql += "…"
        if not self._saved_query_name:
            self._tab_title = short_sql
            self._emit_display_title()

        self.data_title_label.setText("⏳ 正在执行 SQL …")
        self._clear_result()
        self.result_count_label.setText("正在读取完整查询结果…")

        self._query_generation += 1
        query_generation = self._query_generation
        self._query_cancel_requested = False
        self._query_worker = _QueryWorker(config, database, sql, self)
        worker = self._query_worker
        audit_started_at = time.monotonic()
        self._set_run_button_state(True)
        self._start_query_timer()

        def _on_result(ok: bool, payload):
            if self._query_worker is not worker or query_generation != self._query_generation:
                if (
                    isinstance(payload, QueryExecutionResult)
                    and payload.row_source is not None
                ):
                    payload.row_source.close()
                return
            self._query_worker = None
            was_cancelled = not ok and str(payload).startswith(QUERY_CANCELLED_MESSAGE)
            audit_fields = {
                "connection_id": conn_id,
                "database": database,
                "db_type": config.db_type,
                "statement_type": classify_sql_statement(sql, config.db_type),
                "sql_sha256": sql_fingerprint(sql),
                "duration_ms": round(
                    (time.monotonic() - audit_started_at) * 1000, 2
                ),
                "success": bool(ok),
                "cancelled": was_cancelled,
            }
            if isinstance(payload, QueryExecutionResult):
                audit_fields["returned_rows"] = payload.total_count
                audit_fields["affected_rows"] = payload.affected_rows
            elif not ok:
                audit_fields["error"] = str(payload)
            audit_event("sql_executed", **audit_fields)
            self._query_cancel_requested = False
            self._set_run_button_state(False)
            self._finish_query_timer()
            if was_cancelled and payload == QUERY_CANCELLED_MESSAGE:
                self.data_title_label.setText(QUERY_CANCELLED_MESSAGE)
                self.result_count_label.clear()
                self.status_message.emit(QUERY_CANCELLED_MESSAGE, 3000)
                self._load_pending_table_preview()
                return
            if not ok:
                msg = str(payload)
                self.data_title_label.setText(f"❌ 执行失败：{msg}")
                self.result_count_label.clear()
                self.status_message.emit(f"执行失败: {msg}", 5000)
                QMessageBox.critical(self, "SQL 执行错误", msg)
                self._load_pending_table_preview()
                return
            execution_result = payload
            if not execution_result.has_result_set:
                statement_count = getattr(execution_result, "statement_count", 1)
                if statement_count > 1:
                    # 脚本（多条语句）执行：逐条影响行数无意义，只报总数
                    self.data_title_label.setText(
                        f"✅ 执行成功（共 {statement_count} 条语句）"
                    )
                    self.result_count_label.setText("事务已提交")
                    self.status_message.emit(
                        f"{statement_count} 条语句执行成功，事务已提交", 5000
                    )
                    self._load_pending_table_preview()
                    return
                operation_labels = {
                    "INSERT": "新增",
                    "UPDATE": "更新",
                    "DELETE": "删除",
                    "MERGE": "合并更新",
                }
                operation = operation_labels.get(
                    execution_result.statement_type,
                    execution_result.statement_type or "SQL",
                )
                affected = execution_result.affected_rows
                affected_text = "未知" if affected is None else f"{affected:,}"
                self.data_title_label.setText(f"✅ {operation}执行成功")
                self.result_count_label.setText(
                    f"影响 {affected_text} 行，事务已提交"
                )
                self.status_message.emit(
                    f"{operation}执行成功，影响 {affected_text} 行，事务已提交",
                    5000,
                )
                self._load_pending_table_preview()
                return

            result_store = execution_result.row_source
            self._fill_data_table(
                execution_result.columns,
                result_store.preview_rows,
                "查询",
                total_count=execution_result.total_count,
                result_store=result_store,
                origin=(config, database),
                edit_context=self._make_result_edit_context(
                    execution_result, config, database
                ),
            )
            self.data_title_label.setText(
                f"📋 查询结果（{len(execution_result.columns)} 列）"
            )
            self.status_message.emit(
                f"已返回 {execution_result.total_count:,} 行", 5000
            )
            self._load_pending_table_preview()

        worker.finished_signal.connect(_on_result)
        worker.start()

    def load_table_preview(self, config: ConnectionConfig, database: str, table: str):
        """加载表预览数据（双击树时调用）"""
        if self._cell_update_worker is not None:
            self._pending_table_preview = (config, database, table)
            self.status_message.emit("字段更新尚未完成，完成后加载所选表", 3000)
            return
        if self._query_worker is not None:
            self._pending_table_preview = (config, database, table)
            self.status_message.emit(
                "正在取消当前查询，取消后将加载所选表", 3000
            )
            self.cancel_query()
            return
        preview_worker = getattr(self, "_preview_worker", None)
        if preview_worker is not None:
            self._pending_table_preview = (config, database, table)
            self.status_message.emit(
                "当前表预览尚未完成，已排队加载最新选择", 3000
            )
            return
        self._pending_table_preview = None
        config = deepcopy(config)
        self._show_result_panel()
        self._current_database = database
        self._tab_title = table
        self._set_table_preview_mode()
        self._emit_display_title()

        self.sql_edit.setPlainText(
            ConnectionManager.default_select_sql(config, database, table)
        )
        self._set_table_preview_mode()
        self.data_title_label.setText(f"⏳ 正在加载 {database}.{table} …")
        self._clear_result()
        self.result_count_label.setText(
            f"正在读取表数据（最多 {DEFAULT_TABLE_QUERY_LIMIT} 条）…"
        )
        self._start_query_timer()

        self._preview_worker = _TablePreviewWorker(config, database, table, self)
        worker = self._preview_worker
        self._track_background_worker(worker)

        def _on_result(ok: bool, payload):
            if self._preview_worker is not worker:
                return
            self._preview_worker = None
            self._finish_query_timer()
            if not ok:
                self.data_title_label.setText(f"❌ {database}.{table} 加载失败：{payload}")
                self.result_count_label.clear()
                self.status_message.emit(f"加载失败: {payload}", 5000)
                self._load_pending_table_preview()
                return
            columns, rows = payload.columns, payload.rows
            self._fill_data_table(
                columns, rows, table,
                origin=(config, database),
                edit_context=self._make_result_edit_context(payload, config, database),
            )
            self.data_title_label.setText(
                f"📋 {database}.{table}（{len(columns)} 列）"
            )
            self.status_message.emit(f"已加载 {database}.{table}: {len(rows)} 行", 5000)
            self._load_pending_table_preview()

        worker.finished_signal.connect(_on_result)
        worker.start()

    def _set_table_preview_mode(self):
        """进入表预览模式：隐藏 SQL 编辑器，显示编辑查询按钮。"""
        self._table_preview_mode = True
        self.sql_edit.hide()
        self.btn_edit_query.show()
        self.btn_clear.hide()

    def _show_sql_editor(self):
        """退出表预览模式：显示 SQL 编辑器。"""
        self._table_preview_mode = False
        self.sql_edit.show()
        self.btn_edit_query.hide()
        self.btn_clear.show()

    def _load_pending_table_preview(self):
        pending = self._pending_table_preview
        if pending is None:
            return
        self._pending_table_preview = None
        QTimer.singleShot(0, lambda values=pending: self.load_table_preview(*values))

    def _clear_result(self):
        if self._result_store is not None:
            self._result_store.close()
            self._result_store = None
        self._result_columns = []
        self._result_rows = []
        self._result_total_count = 0
        self._result_edit_context = None
        self._result_origin = None
        self.edit_notice.clear()
        self._result_context = "查询"
        self.data_model.clear_result()
        self.data_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_count_label.clear()
        self.btn_export.setEnabled(False)

    def _fill_data_table(
        self,
        columns: list,
        rows: list,
        context: str = "查询",
        total_count: int | None = None,
        result_store: QueryResultStore | None = None,
        edit_context: dict | None = None,
        origin: tuple | None = None,
    ):
        self._show_result_panel()
        if self._result_store is not None and self._result_store is not result_store:
            self._result_store.close()
        self._result_store = result_store
        self._result_origin = origin
        self._result_edit_context = edit_context
        self.edit_notice.clear()
        self._result_columns = list(columns or [])
        self._result_rows = list(rows)
        self._result_total_count = (
            len(self._result_rows) if total_count is None else int(total_count)
        )
        self._result_context = context or "查询"
        self._completion_columns = list(columns or [])
        self._completion_current_table = (
            self._result_context if self._result_context != "查询" else ""
        )
        self._refresh_sql_completions()
        visible_rows = rows[:PREVIEW_ROW_LIMIT]
        self.data_model.set_result(
            columns or [],
            visible_rows,
            edit_context["editable_indexes"] if edit_context else (),
        )
        self._sync_result_editability()

        self._resize_result_columns(visible_rows)

        total_count = self._result_total_count
        if total_count > PREVIEW_ROW_LIMIT:
            self.result_count_label.setText(
                f"共 {total_count:,} 条记录，仅显示前 {PREVIEW_ROW_LIMIT} 条"
            )
        else:
            self.result_count_label.setText(f"共 {total_count:,} 条记录")
        self.btn_export.setEnabled(bool(self._result_columns))

    def _resize_result_columns(self, rows):
        view = self.data_view
        model = self.data_model
        cell_metrics = view.fontMetrics()
        header_metrics = view.horizontalHeader().fontMetrics()
        sample_rows = rows[:RESULT_COLUMN_RESIZE_SAMPLE_LIMIT]
        max_width = 360
        padding = 24

        for column in range(model.columnCount()):
            header = model.headerData(
                column, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole
            )
            width = header_metrics.horizontalAdvance(str(header or "")) + padding
            for row in sample_rows:
                value = row[column] if column < len(row) else None
                text = model._display_value(value)
                width = max(width, cell_metrics.horizontalAdvance(text) + padding)
                if width >= max_width:
                    break
            view.setColumnWidth(column, min(max_width, width))

    @staticmethod
    def _make_result_edit_context(result, config, database):
        if not result.edit_table or not result.edit_primary_keys:
            return None
        indexes = {}
        for index, name in enumerate(result.columns):
            normalized = str(name)
            if normalized in indexes:
                return None
            indexes[normalized] = index
        try:
            key_indexes = [
                indexes[str(key)]
                for key in result.edit_primary_keys
            ]
        except KeyError:
            return None
        editable_indexes = set(range(len(result.columns))) - set(key_indexes)
        if not editable_indexes:
            return None
        return {
            "config": config,
            "database": database,
            "table": result.edit_table,
            "table_is_quoted": result.edit_table_quoted,
            "table_schema": result.edit_schema,
            "primary_keys": list(result.edit_primary_keys),
            "key_indexes": key_indexes,
            "editable_indexes": editable_indexes,
        }

    @staticmethod
    def _parse_edited_value(text, original):
        if isinstance(original, bool):
            normalized = text.strip().casefold()
            if normalized in {"true", "1"}:
                return True
            if normalized in {"false", "0"}:
                return False
            raise ValueError("布尔值请输入 true/false 或 1/0")
        if isinstance(original, int):
            return int(text.strip())
        if isinstance(original, float):
            return float(text.strip())
        if isinstance(original, Decimal):
            return Decimal(text.strip())
        if isinstance(original, datetime):
            return datetime.fromisoformat(text.strip())
        if isinstance(original, date):
            return date.fromisoformat(text.strip())
        if isinstance(original, datetime_time):
            return datetime_time.fromisoformat(text.strip())
        return text

    def _on_result_cell_edit_requested(
        self, row_index, column_index, editor_text
    ):
        if not self._sync_result_editability():
            self.data_model.reject_edit(row_index, column_index)
            return
        context = self._result_edit_context
        if (
            not 0 <= row_index < len(self._result_rows)
            or column_index not in context["editable_indexes"]
        ):
            self.data_model.reject_edit(row_index, column_index)
            return
        old_value = self._result_rows[row_index][column_index]
        try:
            new_value = self._parse_edited_value(editor_text, old_value)
        except (ValueError, TypeError, ArithmeticError) as exc:
            self.data_model.reject_edit(row_index, column_index)
            QMessageBox.warning(self, "无法更新字段", str(exc))
            return
        key_values = [
            self._result_rows[row_index][key_index]
            for key_index in context["key_indexes"]
        ]
        primary_key_text = "\n".join(
            f"  {name}: {self._format_edit_confirmation_value(value)}"
            for name, value in zip(context["primary_keys"], key_values)
        )
        answer = QMessageBox.question(
            self,
            "确认更新数据库",
            "即将更新查询结果中的字段：\n"
            f"连接：{context['config'].name if context['config'] else '当前连接'}\n"
            f"数据库：{context['database']}\n"
            f"表：{context['table']}\n"
            f"字段：{self._result_columns[column_index]}\n"
            f"原值：{self._format_edit_confirmation_value(old_value)}\n"
            f"新值：{self._format_edit_confirmation_value(new_value)}\n"
            f"定位记录的主键：\n{primary_key_text}\n\n"
            "确认后会立即执行并提交数据库更新，页签关闭无法撤销。\n是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self.data_model.reject_edit(row_index, column_index)
            return
        worker = _CellUpdateWorker(
            context["config"],
            context["database"],
            context["table"],
            self._result_columns[column_index],
            new_value,
            context["primary_keys"],
            key_values,
            expected_old_value=old_value,
            table_is_quoted=context["table_is_quoted"],
            table_schema=context.get("table_schema"),
            parent=self,
        )
        self._cell_update_worker = worker
        self._sync_result_editability()
        self._track_background_worker(worker)

        def _on_updated(ok, payload):
            if self._cell_update_worker is not worker:
                return
            self._cell_update_worker = None
            if ok:
                if payload == 0:
                    self.data_model.reject_edit(row_index, column_index)
                    self.status_message.emit("值未变化，无需更新", 3000)
                else:
                    if self._result_store is not None:
                        try:
                            self._result_store.update_value(
                                row_index, column_index, new_value
                            )
                        except Exception as exc:
                            self.status_message.emit(
                                f"数据库已提交，但本地导出缓存更新失败: {exc}", 5000
                            )
                    self._result_rows[row_index][column_index] = new_value
                    self.data_model.commit_edit(
                        row_index, column_index, new_value
                    )
                    self.status_message.emit("字段更新成功，事务已提交", 3000)
            else:
                self.data_model.reject_edit(row_index, column_index)
                QMessageBox.warning(self, "字段更新失败", str(payload))
            self._sync_result_editability()
            self._load_pending_table_preview()

        worker.finished_signal.connect(_on_updated)
        worker.start()

    def _matches_environment(self, config, database):
        conn_id = self.env_conn_combo.currentData()
        return bool(
            conn_id and self.env_db_combo.currentData() == database
            and self._get_connection_config(conn_id) == config
        )

    def _sync_result_editability(self):
        enabled = self._result_edit_context is not None
        if enabled and self._result_origin:
            config, database = self._result_origin
            if (self._databases_worker is not None
                    and self.env_conn_combo.currentData() == config.id):
                enabled = False
                self.edit_notice.setText("正在核对连接，暂时只读")
            elif not self._matches_environment(config, database):
                enabled = False
                self._result_edit_context = None
                self.edit_notice.setText("环境已变更，结果只读，请重新查询")
        if enabled:
            enabled = self._cell_update_worker is None
            self.edit_notice.setText("双击编辑，确认后提交" if enabled else "正在提交修改…")
        self.data_model.set_editing_enabled(enabled)
        self.data_view.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            if enabled else QAbstractItemView.EditTrigger.NoEditTriggers
        )
        return enabled

    def _show_result_panel(self):
        if self.data_wrap.isHidden():
            self.data_wrap.show()
            self._result_splitter.setSizes([180, 400])

    def _copy_selected_result_cells(self):
        self._copy_result_cells("text")

    def _on_result_context_menu(self, pos):
        indexes = self.data_view.selectionModel().selectedIndexes()
        clicked = self.data_view.indexAt(pos)
        if clicked.isValid() and clicked not in indexes:
            self.data_view.clearSelection()
            self.data_view.setCurrentIndex(clicked)
            self.data_view.selectionModel().select(
                clicked,
                QItemSelectionModel.SelectionFlag.Select,
            )
            indexes = [clicked]
        if not indexes:
            return
        self._show_result_copy_menu(self.data_view.viewport().mapToGlobal(pos))

    def _on_result_header_context_menu(self, pos):
        column = self.data_view.horizontalHeader().logicalIndexAt(pos)
        if column < 0:
            return
        if not self.data_view.selectionModel().isColumnSelected(column):
            self.data_view.selectColumn(column)
        self._show_result_copy_menu(
            self.data_view.horizontalHeader().mapToGlobal(pos)
        )

    def _show_result_copy_menu(self, position):
        menu = QMenu(self)
        menu.addAction("复制表头字段", self._copy_result_headers)
        menu.addSeparator()
        menu.addAction("复制为纯文本", lambda: self._copy_result_cells("text"))
        menu.addAction(
            "复制为带表头表格",
            lambda: self._copy_result_cells("table"),
        )
        menu.addAction(
            "复制为 SQL 值元组",
            lambda: self._copy_result_cells("sql"),
        )
        menu.exec(position)

    def _copy_result_headers(self):
        columns = sorted({
            index.column()
            for index in self.data_view.selectionModel().selectedIndexes()
        })
        if not columns:
            return
        headers = [
            str(self.data_model.headerData(column, Qt.Orientation.Horizontal) or "")
            for column in columns
        ]
        QApplication.clipboard().setText("\t".join(headers))
        self.status_message.emit(f"已复制 {len(headers)} 个表头字段", 3000)

    @staticmethod
    def _format_edit_confirmation_value(value):
        if value is None:
            return "(NULL)"
        if isinstance(value, (bytes, bytearray)):
            return f"<二进制数据：{len(value)} 字节>"
        text = str(value)
        return text if len(text) <= 200 else text[:197] + "…"

    def _copy_result_cells(self, format_name: str):
        """复制选中单元格，可输出纯文本、带表头表格或 SQL 字面量。"""
        indexes = self.data_view.selectionModel().selectedIndexes()
        if not indexes:
            return

        selected = {(index.row(), index.column()) for index in indexes}
        row_indexes = sorted({row for row, _ in selected})
        column_indexes = sorted({column for _, column in selected})
        full_columns = (
            len(selected) == self.data_model.rowCount() * len(column_indexes)
            and row_indexes == list(range(self.data_model.rowCount()))
            and self.data_model.rowCount() > 0
        )

        def selected_rows():
            if format_name == "table":
                yield [
                    self.data_model.headerData(column, Qt.Horizontal, Qt.DisplayRole)
                    or ""
                    for column in column_indexes
                ]
            if full_columns:
                source = (
                    self._result_store.iter_rows()
                    if self._result_store is not None else self._result_rows
                )
                for row in source:
                    yield [row[column] if column < len(row) else None
                           for column in column_indexes]
            else:
                for row_index in row_indexes:
                    row = self._result_rows[row_index]
                    yield [
                        row[column]
                        if (row_index, column) in selected and column < len(row)
                        else None
                        for column in column_indexes
                    ]

        try:
            if format_name == "sql":
                separator = "\n" if full_columns and len(column_indexes) == 1 else ",\n"
                output = separator.join(
                    "(" + ", ".join(self._sql_literal(value) for value in row) + ")"
                    for row in selected_rows()
                )
            else:
                output = "\n".join(
                    "\t".join(self._text_cell(value) for value in row)
                    for row in selected_rows()
                )
        except (OSError, RuntimeError) as exc:
            QMessageBox.warning(self, "复制失败", f"查询结果不可用：{exc}")
            return
        QApplication.clipboard().setText(output)
        self.status_message.emit(
            f"已复制 {len(column_indexes)} 个完整列" if full_columns else
            f"已复制 {len(row_indexes)} 行、{len(column_indexes)} 列所选单元格", 3000
        )

    @staticmethod
    def _text_cell(value):
        return "" if value is None else str(value)

    @staticmethod
    def _sql_literal(value):
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return "1" if value else "0"
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, bytes):
            return "0x" + value.hex()
        return "'" + str(value).replace("'", "''") + "'"

    def _open_export_dialog(self):
        """打开当前结果的导出配置弹框。"""
        if not self._result_columns:
            return
        if self._result_origin:
            config, database = self._result_origin
            connection_id = config.id
        else:
            connection_id, database = self.get_conn_id(), self.get_database()
        dialog = ExportDialog(
            columns=self._result_columns,
            rows=self._result_rows,
            database=database,
            table=self._result_context,
            row_source=(
                self._result_store.iter_rows
                if self._result_store is not None
                else None
            ),
            row_count=self._result_total_count,
            parent=self,
        )
        def _on_exported(path: str, count: int):
            self.status_message.emit(f"已导出 {count} 行到 {path}", 10000)
            audit_event(
                "query_result_exported",
                connection_id=connection_id,
                database=database,
                row_count=count,
                output_path=path,
            )

        dialog.exported.connect(_on_exported)
        dialog.copied.connect(
            lambda count: audit_event(
                "query_result_copied",
                connection_id=connection_id,
                database=database,
                row_count=count,
            )
        )
        dialog.exec()

    def get_conn_id(self) -> str:
        return self.env_conn_combo.currentData() or self._current_conn_id

    def get_database(self) -> str:
        return self.env_db_combo.currentData() or self._current_database

    def get_tab_title(self) -> str:
        return self._tab_title

    def _invalidate_metadata_requests(self):
        self._metadata_generation += 1
        for attribute in ("_databases_worker", "_completion_worker", "_column_completion_worker"):
            worker = getattr(self, attribute)
            if worker is not None:
                worker.requestInterruption()
            setattr(self, attribute, None)

    def _track_background_worker(self, worker):
        self._background_workers.add(worker)
        worker.finished.connect(
            self._on_background_worker_finished, Qt.ConnectionType.QueuedConnection
        )

    @Slot()
    def _on_background_worker_finished(self):
        worker = self.sender()
        self._background_workers.discard(worker)
        worker.deleteLater()

    def awaiting_database_result(self):
        return self._cell_update_worker is not None or self._query_worker is not None

    def cleanup(self):
        """取消并等待 worker；仍未停止时返回 False，禁止销毁页签。"""
        if self.awaiting_database_result():
            self.cancel_query()
            return False
        self._pending_table_preview = None
        self._query_generation += 1
        self._invalidate_metadata_requests()
        self._column_completion_timer.stop()
        all_stopped = True
        workers = list(self._background_workers)
        for worker in (self._databases_worker, self._completion_worker,
                       self._column_completion_worker, getattr(self, '_preview_worker', None)):
            if worker is not None and worker not in workers:
                workers.append(worker)
        for w in workers:
            if w is not None and w.isRunning():
                try:
                    w.requestInterruption()
                    w.quit()
                    if not w.wait(5000):
                        all_stopped = False
                except Exception:
                    all_stopped = False
        if all_stopped:
            self._query_worker = None
            self._cell_update_worker = None
            self._databases_worker = None
            self._completion_worker = None
            self._column_completion_worker = None
            self._preview_worker = None
            self._query_elapsed_timer.stop()
            self._column_completion_timer.stop()
            self._clear_result()
        return all_stopped
