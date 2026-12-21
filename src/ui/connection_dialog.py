"""数据库连接配置弹窗 — 支持 MySQL / SQL Server / Oracle / PostgreSQL / 达梦 DM"""

import uuid
import os
import queue
import threading
from urllib.parse import urlsplit
from typing import Optional
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QSpinBox, QPushButton, QTabWidget,
    QWidget, QFormLayout, QComboBox, QMessageBox,
    QCheckBox, QFileDialog, QGroupBox, QTextEdit, QToolButton,
)
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from models.connection_config import ConnectionConfig
from core.connection_manager import ConnectionManager, sqlserver_drivers
from core.crypto_utils import encrypt_password, PasswordProtectionError
from config.app_settings import (
    BASE_DIR,
    CONNECTION_TIMEOUT,
    DEFAULT_PORTS,
    DB_TYPE_LABELS,
    SCHEMA_LEVEL_DB_TYPES,
)
from ui.connection_error_dialog import show_connection_failure
from ui.database_multi_select import DatabaseMultiSelect


def _parse_host_port(value: str) -> tuple[Optional[str], Optional[int]]:
    """从主机地址输入中解析 (host, port)。

    支持以下形式：
    - http://193.169.203.10:59640/（含 scheme 的 URL，路径与查询忽略）
    - 193.169.203.10:59640（无 scheme 的主机:端口）
    - mysql://user:pw@10.0.0.8:3306/mydb（JDBC 风格，忽略用户名密码）
    - [::1]:5432（IPv6）

    无法解析或端口无效时返回 (None, None)，由调用方决定是否改写输入。
    """
    text = (value or "").strip()
    if not text:
        return None, None
    try:
        parts = urlsplit(text if "://" in text else "//" + text)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None, None
    if not host:
        return None, None
    return host, port


def _password_eye_icon(crossed: bool) -> QIcon:
    """绘制轻量的密码可见性图标，不依赖额外图片资源。"""
    pixmap = QPixmap(20, 20)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor("#667085"), 1.6)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)

    path = QPainterPath()
    path.moveTo(2.5, 10)
    path.cubicTo(6, 4.5, 14, 4.5, 17.5, 10)
    path.cubicTo(14, 15.5, 6, 15.5, 2.5, 10)
    painter.drawPath(path)
    painter.drawEllipse(8, 8, 4, 4)
    if crossed:
        painter.drawLine(3, 3, 17, 17)
    painter.end()
    return QIcon(pixmap)


class _TestConnectionWorker:
    """使用守护线程测试连接，避免阻塞驱动导致 QThread 销毁闪退。"""

    def __init__(self, config: ConnectionConfig):
        self.config = config
        self._thread: threading.Thread | None = None
        self._result_queue: queue.Queue[tuple[bool, str]] = queue.Queue(maxsize=1)

    def start(self):
        self._thread = threading.Thread(
            target=self._run,
            name=f"connection-test-{self.config.id}",
            daemon=True,
        )
        self._thread.start()

    def _run(self):
        try:
            success, msg = ConnectionManager.test_connection(self.config)
        except Exception as exc:
            success, msg = False, f"连接失败: {exc}"
        self._result_queue.put((success, msg))

    def take_result(self) -> tuple[bool, str] | None:
        try:
            return self._result_queue.get_nowait()
        except queue.Empty:
            return None


class _FetchDatabasesWorker:
    """后台获取数据库列表，与测试连接共用守护线程模式。"""

    def __init__(self, config: ConnectionConfig):
        self.config = config
        self._thread: threading.Thread | None = None
        self._result_queue: queue.Queue[tuple[bool, list[str] | str]] = queue.Queue(maxsize=1)

    def start(self):
        self._thread = threading.Thread(
            target=self._run,
            name=f"fetch-databases-{self.config.id}",
            daemon=True,
        )
        self._thread.start()

    def _run(self):
        try:
            success, payload = ConnectionManager.list_databases(self.config)
        except Exception as exc:
            success, payload = False, f"获取失败: {exc}"
        self._result_queue.put((success, payload))

    def take_result(self) -> tuple[bool, list[str] | str] | None:
        try:
            return self._result_queue.get_nowait()
        except queue.Empty:
            return None


class ConnectionDialog(QDialog):
    """新建或编辑数据库连接"""

    def __init__(
        self,
        parent=None,
        config: ConnectionConfig = None,
        folders: list[tuple[str, str]] | None = None,
        current_folder_id: str = "__root__",
    ):
        """
        Args:
            parent: 父窗口
            config: 如果是编辑已有连接则传入，None 表示新建
            folders: 分组选项 [(id, 显示名), ...]，首项应为根节点
            current_folder_id: 当前所属分组 ID（仅编辑时用于预选中）
        """
        super().__init__(parent)
        self._editing = config is not None
        self._config = config or ConnectionConfig(id=uuid.uuid4().hex[:8])
        self._folders = folders or [("__root__", "📁 根节点")]
        self._current_folder_id = current_folder_id or "__root__"
        self._plain_password = ""  # 明文密码（临时保存用于测试连接）
        self._test_worker: _TestConnectionWorker | None = None
        self._test_timer = QTimer(self)
        self._test_timer.setSingleShot(True)
        self._test_timer.setInterval(CONNECTION_TIMEOUT * 1000)
        self._test_timer.timeout.connect(self._on_test_timeout)
        self._test_poll_timer = QTimer(self)
        self._test_poll_timer.setInterval(50)
        self._test_poll_timer.timeout.connect(self._poll_test_result)
        self._fetch_db_worker: _FetchDatabasesWorker | None = None
        self._fetch_db_timer = QTimer(self)
        self._fetch_db_timer.setSingleShot(True)
        self._fetch_db_timer.setInterval(CONNECTION_TIMEOUT * 1000)
        self._fetch_db_timer.timeout.connect(self._on_fetch_db_timeout)
        self._fetch_db_poll_timer = QTimer(self)
        self._fetch_db_poll_timer.setInterval(50)
        self._fetch_db_poll_timer.timeout.connect(self._poll_fetch_db_result)

        self.setWindowTitle("编辑连接" if self._editing else "新建连接")
        self.setMinimumSize(560, 540)

        self._setup_ui()
        self._load_config()

        # 主机地址支持 URL / 主机:端口 粘贴，失焦或回车时自动解析
        self.host_edit.editingFinished.connect(self._apply_host_port_parsing)

        # 数据库类型变化时自动切换默认端口
        self.db_type_combo.currentIndexChanged.connect(self._on_db_type_changed)
        self.oracle_mode_combo.currentIndexChanged.connect(
            self._on_oracle_mode_changed
        )
        self.oracle_thick_check.toggled.connect(
            self._on_oracle_thick_mode_changed
        )

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(12)
        main_layout.setContentsMargins(16, 16, 16, 16)

        # ---- 数据库类型选择 ----
        type_layout = QHBoxLayout()
        type_layout.addWidget(QLabel("数据库类型:"))
        self.db_type_combo = QComboBox()
        for db_type, label in DB_TYPE_LABELS.items():
            self.db_type_combo.addItem(label, db_type)
        type_layout.addWidget(self.db_type_combo)
        type_layout.addStretch()
        main_layout.addLayout(type_layout)

        # ---- 标签页 ----
        self.tab_widget = QTabWidget()
        self.tab_widget.addTab(self._create_basic_tab(), "基本设置")
        self.tab_widget.addTab(self._create_advanced_tab(), "高级选项")
        main_layout.addWidget(self.tab_widget)

        # ---- 按钮 ----
        btn_layout = QHBoxLayout()

        self.test_btn = QPushButton("测试连接")
        self.test_btn.setObjectName("btnTest")
        self.test_btn.clicked.connect(self._on_test_connection)
        btn_layout.addWidget(self.test_btn)

        btn_layout.addStretch()

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(cancel_btn)

        self.save_btn = QPushButton("保存")
        self.save_btn.setObjectName("btnSave")
        self.save_btn.setToolTip("无需测试成功也可保存完整连接配置")
        self.save_btn.clicked.connect(self._on_save)
        btn_layout.addWidget(self.save_btn)

        main_layout.addLayout(btn_layout)

    def _create_basic_tab(self) -> QWidget:
        """基本设置页签"""
        widget = QWidget()
        form = QFormLayout(widget)
        form.setSpacing(10)
        form.setContentsMargins(12, 16, 12, 16)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("给连接起个好记的名字")
        form.addRow("连接名称:", self.name_edit)

        # 所属分组（仅编辑时展示；新建连接的分组由右键入口决定）
        self.folder_label = QLabel("所属分组:")
        self.folder_combo = QComboBox()
        for fid, fname in self._folders:
            self.folder_combo.addItem(fname, fid)
        form.addRow(self.folder_label, self.folder_combo)
        if not self._editing:
            self.folder_label.setVisible(False)
            self.folder_combo.setVisible(False)

        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText(
            "例如 192.168.1.1 或粘贴 http://IP:端口/ 自动解析"
        )
        form.addRow("主机地址:", self.host_edit)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(3306)
        form.addRow("端口号:", self.port_spin)

        self.user_edit = QLineEdit("root")
        form.addRow("用户名:", self.user_edit)

        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("输入密码")
        self.password_toggle_btn = QToolButton()
        self.password_toggle_btn.setObjectName("btnPasswordVisibility")
        self.password_toggle_btn.setCheckable(True)
        self.password_toggle_btn.setAutoRaise(True)
        self.password_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.password_toggle_btn.setFixedSize(28, 28)
        self.password_toggle_btn.setIconSize(QSize(20, 20))
        self.password_toggle_btn.toggled.connect(
            self._set_password_visible
        )
        self._set_password_visible(False)

        password_row = QWidget()
        password_layout = QHBoxLayout(password_row)
        password_layout.setContentsMargins(0, 0, 0, 0)
        password_layout.setSpacing(4)
        password_layout.addWidget(self.password_edit, 1)
        password_layout.addWidget(self.password_toggle_btn)
        form.addRow("密码:", password_row)

        self.database_edit = QLineEdit()
        self.database_edit.setPlaceholderText("默认数据库（可选）")
        self.database_label = QLabel("数据库:")
        form.addRow(self.database_label, self.database_edit)

        # ---- 选择展示数据库（多选下拉：获取列表 + 勾选 + 新增） ----
        self.db_selector = DatabaseMultiSelect()
        self.db_selector.fetch_requested.connect(self._on_fetch_databases)
        self.db_selector_label = QLabel("展示数据库:")
        form.addRow(self.db_selector_label, self.db_selector)

        return widget

    def _create_advanced_tab(self) -> QWidget:
        """高级选项页签"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(12)
        layout.setContentsMargins(12, 16, 12, 16)

        # ---- Oracle 专用 ----
        self.oracle_group = QGroupBox("Oracle 连接模式")
        oracle_layout = QFormLayout(self.oracle_group)
        oracle_layout.setSpacing(8)

        self.oracle_mode_combo = QComboBox()
        self.oracle_mode_combo.addItem("SID", "sid")
        self.oracle_mode_combo.addItem("Service Name", "service_name")
        oracle_layout.addRow("连接模式:", self.oracle_mode_combo)

        self.oracle_sid_edit = QLineEdit("ORCL")
        self.oracle_identifier_label = QLabel("SID:")
        oracle_layout.addRow(self.oracle_identifier_label, self.oracle_sid_edit)

        self.oracle_thick_check = QCheckBox(
            "使用 Thick 模式（兼容旧版 Oracle）"
        )
        oracle_layout.addRow("", self.oracle_thick_check)

        self.oracle_client_dir_edit = QLineEdit()
        self.oracle_client_dir_edit.setToolTip(
            "Windows 下请将 Instant Client 放在纯英文路径中，例如 "
            "D:\\Oracle\\instantclient_19_31。"
        )
        self.oracle_client_dir_edit.setPlaceholderText(
            "选择包含 oci.dll 的 Instant Client 目录"
        )
        self.oracle_client_browse_btn = QPushButton("选择...")
        self.oracle_client_browse_btn.clicked.connect(
            self._choose_oracle_client_dir
        )
        oracle_client_row = QWidget()
        oracle_client_layout = QHBoxLayout(oracle_client_row)
        oracle_client_layout.setContentsMargins(0, 0, 0, 0)
        oracle_client_layout.setSpacing(6)
        oracle_client_layout.addWidget(self.oracle_client_dir_edit, 1)
        oracle_client_layout.addWidget(self.oracle_client_browse_btn)
        self.oracle_client_dir_label = QLabel("Instant Client 目录:")
        self.oracle_client_dir_row = oracle_client_row
        oracle_layout.addRow(
            self.oracle_client_dir_label, self.oracle_client_dir_row
        )

        self.oracle_thick_help = QLabel(
            "遇到 DPY-3010 时启用。首次从 Thin 切换后，"
            "需保存连接并重启应用。"
        )
        self.oracle_thick_help.setWordWrap(True)
        self.oracle_thick_help.setStyleSheet("color:#667085; font-size:12px;")
        oracle_layout.addRow("", self.oracle_thick_help)
        self._on_oracle_thick_mode_changed(False)

        layout.addWidget(self.oracle_group)

        # ---- SQL Server 专用 ----
        self.mssql_group = QGroupBox("SQL Server 选项")
        mssql_layout = QFormLayout(self.mssql_group)
        mssql_layout.setSpacing(8)

        self.instance_edit = QLineEdit()
        self.instance_edit.setPlaceholderText("命名实例（可选，如 SQLEXPRESS）")
        mssql_layout.addRow("实例名:", self.instance_edit)

        self.driver_combo = QComboBox()
        self.driver_combo.addItem("自动选择（优先 18，其次 17）", "")
        try:
            for driver in sqlserver_drivers():
                self.driver_combo.addItem(driver, driver)
        except RuntimeError as error:
            self.driver_combo.setToolTip(str(error))
        mssql_layout.addRow("ODBC 驱动:", self.driver_combo)

        self.trust_server_certificate_check = QCheckBox(
            "信任服务器证书（不验证证书链）"
        )
        self.trust_server_certificate_check.setToolTip(
            "默认启用 TLS 并验证服务器证书。仅在使用自签名证书或明确接受中间人风险时勾选。"
        )
        mssql_layout.addRow("TLS:", self.trust_server_certificate_check)

        layout.addWidget(self.mssql_group)

        # ---- 达梦 DM 专用 ----
        self.dm_group = QGroupBox("达梦 DM 选项")
        dm_layout = QVBoxLayout(self.dm_group)
        dm_layout.setSpacing(6)

        dm_status_row = QHBoxLayout()
        dm_status_row.setSpacing(8)
        self.dm_status_label = QLabel("正在检测达梦驱动…")
        self.dm_status_label.setWordWrap(True)
        dm_status_row.addWidget(self.dm_status_label, 1)
        self.dm_check_btn = QPushButton("检测驱动")
        self.dm_check_btn.setToolTip("检查 dmPython 达梦 Python 驱动是否可用")
        self.dm_check_btn.clicked.connect(self._refresh_dm_status)
        dm_status_row.addWidget(self.dm_check_btn, 0)
        dm_layout.addLayout(dm_status_row)

        self.dm_help = QLabel(
            "达梦使用官方 dmPython 驱动（2.6 及以上版本的安装包已自带"
            "运行库，通常无需另装达梦客户端）。"
            "达梦为单库多模式：连接后树中的“模式”即库内 Schema，"
            "“展示模式”决定连接展开后显示哪些 Schema。"
        )
        self.dm_help.setWordWrap(True)
        self.dm_help.setStyleSheet("color:#667085; font-size:12px;")
        dm_layout.addWidget(self.dm_help)

        layout.addWidget(self.dm_group)

        # ---- 备注 ----
        notes_group = QGroupBox("备注")
        notes_layout = QVBoxLayout(notes_group)
        self.notes_edit = QTextEdit()
        self.notes_edit.setMaximumHeight(80)
        self.notes_edit.setPlaceholderText("添加备注信息（可选）")
        notes_layout.addWidget(self.notes_edit)
        layout.addWidget(notes_group)

        layout.addStretch()
        return widget

    def _apply_host_port_parsing(self):
        """将主机地址栏的 URL / 主机:端口 解析为纯主机地址并填充端口。

        仅在输入明显为 URL（含 ://）或 host:port 形式时改写，
        普通主机名（localhost / 域名 / IP）保持用户原样，避免意外改动。
        """
        text = self.host_edit.text().strip()
        if not text:
            return
        host, port = _parse_host_port(text)
        if host is None:
            return
        if "://" not in text and port is None:
            return
        self.host_edit.setText(host)
        if port is not None:
            self.port_spin.setValue(port)

    def _on_db_type_changed(self, index: int):
        """数据库类型切换时更新默认端口和可见的高级选项"""
        db_type = self.db_type_combo.currentData()

        # 更新默认端口
        default_port = DEFAULT_PORTS.get(db_type, 3306)
        self.port_spin.setValue(default_port)

        # 控制高级选项的可见性
        self.oracle_group.setVisible(db_type == "oracle")
        self.mssql_group.setVisible(db_type == "sqlserver")
        self.dm_group.setVisible(db_type == "dm")

        # 达梦默认连接目标是模式；PostgreSQL 连接数据库内按模式浏览。
        if db_type in SCHEMA_LEVEL_DB_TYPES:
            self.database_label.setText("默认模式:")
            self.database_edit.setPlaceholderText(
                "默认模式（可选，留空使用登录用户同名模式）"
            )
            self.db_selector_label.setText("展示模式:")
            self.db_selector.set_level_label("模式")
        elif db_type == "postgresql":
            self.database_label.setText("数据库:")
            self.database_edit.setPlaceholderText("连接数据库（默认 postgres）")
            self.db_selector_label.setText("展示模式:")
            self.db_selector.set_level_label("模式")
        else:
            self.database_label.setText("数据库:")
            self.database_edit.setPlaceholderText("默认数据库（可选）")
            self.db_selector_label.setText("展示数据库:")
            self.db_selector.set_level_label("数据库")

        if db_type == "dm":
            self._refresh_dm_status()

    def _refresh_dm_status(self):
        """刷新达梦驱动检测结果。"""
        available, info = ConnectionManager.get_dm_driver_status()
        prefix = "✅ " if available else "⚠️ "
        self.dm_status_label.setText(prefix + info)
        self.dm_status_label.setStyleSheet(
            "color:#2e7d32; font-size:12px;" if available
            else "color:#c62828; font-size:12px;"
        )

    def _on_oracle_mode_changed(self, _index: int):
        """让 Oracle 标识符输入项与 SID / Service Name 模式保持一致。"""
        service_mode = self.oracle_mode_combo.currentData() == "service_name"
        self.oracle_identifier_label.setText(
            "Service Name:" if service_mode else "SID:"
        )
        self.oracle_sid_edit.setPlaceholderText(
            "请输入管理员提供的 Service Name"
            if service_mode
            else "请输入监听器中注册的 SID"
        )

    def _set_password_visible(self, visible: bool):
        """切换密码明文显示，并同步更新小眼睛状态。"""
        self.password_edit.setEchoMode(
            QLineEdit.Normal if visible else QLineEdit.Password
        )
        self.password_toggle_btn.setIcon(
            _password_eye_icon(crossed=visible)
        )
        self.password_toggle_btn.setToolTip(
            "隐藏密码" if visible else "显示密码"
        )

    def _on_oracle_thick_mode_changed(self, enabled: bool):
        self.oracle_client_dir_label.setVisible(enabled)
        self.oracle_client_dir_row.setVisible(enabled)
        self.oracle_thick_help.setVisible(enabled)

    def _choose_oracle_client_dir(self):
        start_dir = self.oracle_client_dir_edit.text().strip()
        if not os.path.isdir(start_dir):
            start_dir = os.path.join(BASE_DIR, "drivers", "Oracle")
        if not os.path.isdir(start_dir):
            start_dir = os.path.expanduser("~")
        selected = QFileDialog.getExistingDirectory(
            self, "选择 Oracle Instant Client 目录", start_dir
        )
        if selected:
            self.oracle_client_dir_edit.setText(
                os.path.normpath(selected)
            )

    def _load_config(self):
        """将现有配置加载到 UI 控件"""
        c = self._config

        # 数据库类型
        idx = self.db_type_combo.findData(c.db_type)
        if idx >= 0:
            self.db_type_combo.setCurrentIndex(idx)
        self._on_db_type_changed(idx)

        # 基本设置
        self.name_edit.setText(c.name)
        idx = self.folder_combo.findData(self._current_folder_id)
        if idx >= 0:
            self.folder_combo.setCurrentIndex(idx)
        self.host_edit.setText(c.host)
        self.port_spin.setValue(c.port)
        self.user_edit.setText(c.user)
        self.database_edit.setText(c.database)

        # Oracle
        idx = self.oracle_mode_combo.findData(c.oracle_mode)
        if idx >= 0:
            self.oracle_mode_combo.setCurrentIndex(idx)
        self._on_oracle_mode_changed(idx)
        self.oracle_sid_edit.setText(c.oracle_sid)
        self.oracle_thick_check.setChecked(c.oracle_thick_mode)
        self.oracle_client_dir_edit.setText(c.oracle_client_dir)
        self._on_oracle_thick_mode_changed(c.oracle_thick_mode)

        # SQL Server
        self.instance_edit.setText(c.instance)
        driver_index = self.driver_combo.findData(c.sqlserver_driver)
        if driver_index < 0:
            driver_index = self.driver_combo.count()
            self.driver_combo.addItem(f"不可用 · {c.sqlserver_driver}", c.sqlserver_driver)
        self.driver_combo.setCurrentIndex(driver_index)
        self.trust_server_certificate_check.setChecked(
            c.trust_server_certificate
        )

        # 备注
        self.notes_edit.setPlainText(c.notes)

        # 限定展示数据库
        self.db_selector.set_checked(c.databases or [])

    def _collect_config(self) -> ConnectionConfig:
        """从 UI 控件收集连接配置"""
        db_type = self.db_type_combo.currentData()

        config = ConnectionConfig(
            id=self._config.id,
            name=self.name_edit.text().strip(),
            db_type=db_type,
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            user=self.user_edit.text().strip(),
            database=self.database_edit.text().strip(),
            instance=self.instance_edit.text().strip(),
            sqlserver_driver=self.driver_combo.currentData(),
            trust_server_certificate=(
                self.trust_server_certificate_check.isChecked()
            ),
            oracle_mode=self.oracle_mode_combo.currentData(),
            oracle_sid=self.oracle_sid_edit.text().strip(),
            oracle_thick_mode=self.oracle_thick_check.isChecked(),
            oracle_client_dir=self.oracle_client_dir_edit.text().strip(),
            notes=self.notes_edit.toPlainText().strip(),
            databases=self.db_selector.checked_databases(),
        )

        # 处理密码：如果用户输入了新密码则加密
        plain_pwd = self.password_edit.text()
        if plain_pwd:
            config.encrypted_password = encrypt_password(plain_pwd)
        else:
            # 保留原来的加密密码（编辑时未修改密码的情况）
            config.encrypted_password = self._config.encrypted_password

        return config

    def _on_test_connection(self):
        """测试连接"""
        # 先验证基本输入
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "请输入连接名称！")
            return

        # 粘贴 URL 后直接点按钮时，先解析主机/端口再校验
        self._apply_host_port_parsing()

        host = self.host_edit.text().strip()
        if not host:
            QMessageBox.warning(self, "提示", "请输入主机地址！")
            return

        # 临时构建配置用于测试
        try:
            config = self._collect_config()
        except PasswordProtectionError as exc:
            QMessageBox.critical(self, "密码保存失败", str(exc))
            return

        # 禁用测试按钮，显示等待状态
        self.test_btn.setEnabled(False)
        self.test_btn.setText("正在测试...")

        self._test_worker = _TestConnectionWorker(config)
        self._test_timer.start()
        self._test_poll_timer.start()
        self._test_worker.start()

    def _poll_test_result(self):
        worker = self._test_worker
        if worker is None:
            self._test_poll_timer.stop()
            return
        result = worker.take_result()
        if result is not None:
            self._on_test_result(worker, *result)

    def _on_test_result(
        self, worker: _TestConnectionWorker, success: bool, message: str
    ):
        """测试连接结果回调"""
        if worker is not self._test_worker:
            return

        self._test_timer.stop()
        self._test_poll_timer.stop()
        self._detach_test_worker()
        self.test_btn.setEnabled(True)
        self.test_btn.setText("测试连接")

        if success:
            QMessageBox.information(self, "连接成功", message)
        else:
            show_connection_failure(self, worker.config, message)

    def _on_test_timeout(self):
        """超过五秒立即恢复界面，并忽略驱动稍后返回的旧结果。"""
        worker = self._test_worker
        if worker is None:
            return

        # 计时器与 50ms 轮询可能同时到期；先接收已在五秒内返回的结果。
        result = worker.take_result()
        if result is not None:
            self._on_test_result(worker, *result)
            return

        self._detach_test_worker()
        self.test_btn.setEnabled(True)
        self.test_btn.setText("测试连接")
        QMessageBox.warning(
            self,
            "连接失败",
            f"连接测试超过 {CONNECTION_TIMEOUT} 秒未响应，已按失败处理。",
        )

    def _on_save(self):
        """保存连接配置"""
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "请输入连接名称！")
            return

        # 粘贴 URL 后直接点保存时，先解析主机/端口再校验
        self._apply_host_port_parsing()

        host = self.host_edit.text().strip()
        if not host:
            QMessageBox.warning(self, "提示", "请输入主机地址！")
            return

        try:
            self._config = self._collect_config()
        except PasswordProtectionError as exc:
            QMessageBox.critical(self, "密码保存失败", str(exc))
            return
        # 保存不依赖测试结果；若测试仍在运行，断开后续 UI 回调。
        self._cleanup_worker()
        self.accept()

    def _on_fetch_databases(self):
        """获取数据库列表并展示为勾选列表。"""
        try:
            config = self._collect_config()
        except PasswordProtectionError as exc:
            QMessageBox.critical(self, "获取失败", str(exc))
            return
        self.db_selector.set_fetching(True)
        self._fetch_db_worker = _FetchDatabasesWorker(config)
        self._fetch_db_timer.start()
        self._fetch_db_poll_timer.start()
        self._fetch_db_worker.start()

    def _poll_fetch_db_result(self):
        worker = self._fetch_db_worker
        if worker is None:
            self._fetch_db_poll_timer.stop()
            return
        result = worker.take_result()
        if result is not None:
            self._fetch_db_timer.stop()
            self._fetch_db_poll_timer.stop()
            self._fetch_db_worker = None
            self.db_selector.set_fetching(False)
            success, payload = result
            if not success:
                QMessageBox.warning(self, "获取失败", str(payload))
                return
            db_names: list[str] = payload
            # 填充候选（控件内部会保留已勾选的库），并弹出二级弹框供搜索勾选
            self.db_selector.set_candidates(db_names)
            self.db_selector.open_select_dialog()

    def _on_fetch_db_timeout(self):
        worker = self._fetch_db_worker
        if worker is None:
            return
        result = worker.take_result()
        if result is not None:
            self._poll_fetch_db_result()
            return
        self._fetch_db_worker = None
        self._fetch_db_poll_timer.stop()
        self.db_selector.set_fetching(False)
        QMessageBox.warning(
            self, "获取超时",
            f"获取数据库列表超过 {CONNECTION_TIMEOUT} 秒未响应。",
        )

    def get_config(self) -> ConnectionConfig:
        """获取最终保存的连接配置"""
        return self._config

    def get_parent_folder_id(self) -> str:
        """获取用户选择的所属分组 ID（仅编辑时有效）。"""
        return self.folder_combo.currentData() or "__root__"

    def closeEvent(self, event):
        """关闭窗口时清理后台线程"""
        self._cleanup_worker()
        super().closeEvent(event)

    def reject(self):
        """取消/关闭对话框"""
        self._cleanup_worker()
        super().reject()

    def _cleanup_worker(self):
        """关闭弹框时不等待可能阻塞的驱动线程。"""
        self._test_timer.stop()
        self._test_poll_timer.stop()
        self._fetch_db_timer.stop()
        self._fetch_db_poll_timer.stop()
        self._detach_test_worker()
        self._fetch_db_worker = None

    def _detach_test_worker(self):
        """断开 UI 回调；守护线程可安全等待底层驱动自行返回。"""
        worker = self._test_worker
        self._test_worker = None
        if worker is None:
            return
