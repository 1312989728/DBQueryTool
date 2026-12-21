"""全局应用配置"""

import os
import sys

APP_VERSION = "1.2.7"

# ---------- 路径配置 ----------
# 打包后以 exe 所在目录为数据根目录，便于整个文件夹备份和迁移。
IS_FROZEN = bool(getattr(sys, "frozen", False))
if IS_FROZEN:
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    RESOURCE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    RESOURCE_DIR = BASE_DIR

APP_ICON_PATH = os.path.join(RESOURCE_DIR, "assets", "dbquerytool.png")

# 数据存储目录
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

# 连接配置持久化文件
CONNECTIONS_FILE = os.path.join(DATA_DIR, "connections.json")

# 已保存 SQL 查询（按连接和数据库归档）
SAVED_QUERIES_FILE = os.path.join(DATA_DIR, "saved_queries.json")

# 运行日志与结构化审计日志。日志会自动轮换，避免长期运行无限增长。
LOG_DIR = os.path.join(DATA_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)
APP_LOG_FILE = os.path.join(LOG_DIR, "application.log")
AUDIT_LOG_FILE = os.path.join(LOG_DIR, "audit.jsonl")
CRASH_LOG_FILE = os.path.join(LOG_DIR, "crash.log")

# 仅用于读取并迁移旧 Fernet 配置。Windows 新密码使用当前用户 DPAPI，
# 不再创建或依赖可随发布目录复制的密钥文件。
KEY_DIR = (
    DATA_DIR
    if IS_FROZEN
    else os.path.join(os.path.expanduser("~"), ".db_query_tool")
)
os.makedirs(KEY_DIR, exist_ok=True)

# 密钥文件路径
KEY_FILE = os.path.join(KEY_DIR, "fernet.key")

# ---------- 窗口配置 ----------
WINDOW_TITLE = "DB Query Tool"
WINDOW_WIDTH = 1400
WINDOW_HEIGHT = 800
WINDOW_MIN_WIDTH = 1000
WINDOW_MIN_HEIGHT = 600

# ---------- 面板比例 ----------
# 左侧:中间:右侧 的初始比例
SPLITTER_RATIO = [320, 720, 360]

# ---------- 树结构配置 ----------
# 文件夹最大嵌套层数（从树根开始计数，根下第1层为1）
MAX_FOLDER_DEPTH = 5

# ---------- 数据库配置 ----------
# 默认端口
DEFAULT_PORTS = {
    "mysql": 3306,
    "sqlserver": 1433,
    "oracle": 1521,
    "postgresql": 5432,
    "dm": 5236,
}

# 连接超时（秒）
CONNECTION_TIMEOUT = 5

# SQL Server 系统 ODBC 驱动的微软官方下载页。
SQLSERVER_ODBC_DOWNLOAD_URL = (
    "https://learn.microsoft.com/sql/connect/odbc/"
    "download-odbc-driver-for-sql-server"
)

# Oracle Instant Client Windows x64 官方下载页（旧版服务器需 Thick 模式）。
ORACLE_INSTANT_CLIENT_DOWNLOAD_URL = (
    "https://www.oracle.com/database/technologies/"
    "instant-client/winx64-64-downloads.html"
)

# 达梦数据库官方下载页（驱动缺失或需要客户端组件时引导用户）。
DM_DOWNLOAD_URL = "https://www.dameng.com/list_103.html"

# 达梦 dmPython 驱动在 PyPI 上的包名，用于错误提示中的安装指引。
DM_PYPI_PACKAGE = "dmPython"

# 查询结果表格最多渲染的行数；完整结果仍用于计数和导出。
PREVIEW_ROW_LIMIT = 1000

# 双击表或从表上下文新建查询时，默认只从数据库读取前 100 条。
DEFAULT_TABLE_QUERY_LIMIT = 100

# ---------- 支持的数据库类型 ----------
DB_TYPES = ["mysql", "sqlserver", "oracle", "postgresql", "dm"]
DB_TYPE_LABELS = {
    "mysql": "MySQL",
    "sqlserver": "SQL Server",
    "oracle": "Oracle",
    "postgresql": "PostgreSQL",
    "dm": "达梦 DM",
}

# 达梦没有「多数据库」概念：一个实例一个库、库内多个模式（Schema）。
# 树中“数据库”层在达梦下按模式解析，UI 文案随之切换。
SCHEMA_LEVEL_DB_TYPES = frozenset({"dm"})

TREE_SCHEMA_LEVEL_DB_TYPES = frozenset({"postgresql", "dm"})

# 达梦“数据库”层的中文称谓，供树面板/弹窗按方言展示。
SCHEMA_LEVEL_LABEL = "模式"
