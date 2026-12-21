"""全局 QSS 样式表 — 白底浅色主题"""

MAIN_STYLE = """
/* ========== 全局 ========== */
QMainWindow {
    background-color: #ffffff;
    color: #333333;
}

QWidget {
    font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 13px;
    color: #333333;
}

/* ========== 树控件 ========== */
QTreeWidget {
    background-color: #ffffff;
    color: #2b2b2b;
    border: none;
    outline: none;
    font-size: 13px;
    /* 统一节点行高，避免不同类型节点跳动 */
}

QTreeWidget::item {
    padding: 6px 4px;
    border-radius: 3px;
    border: none;
}

QTreeWidget::item:hover {
    background-color: #eef4fc;
}

QTreeWidget::item:selected {
    background-color: #cfe3fb;
    color: #1f1f1f;
}

/* 分支线：浅灰，统一各层缩进感 */
QTreeWidget::branch {
    background: transparent;
}

QTreeWidget::branch:has-children:!has-siblings:closed,
QTreeWidget::branch:closed:has-children:has-siblings {
    border-image: none;
}

QTreeWidget::branch:open:has-children:!has-siblings,
QTreeWidget::branch:open:has-children:has-siblings {
    border-image: none;
}

/* 展开/收起箭头区底色与悬停态 */
QTreeWidget::branch:has-siblings:!adjoins-item {
    background: transparent;
}

QTreeWidget::branch:!has-children:!has-siblings:!adjoins-item,
QTreeWidget::branch:has-children:!has-siblings:!adjoins-item,
QTreeWidget::branch:has-siblings:has-children:!adjoins-item {
    background: transparent;
}

/* ========== 分割器 ========== */
QSplitter::handle {
    background-color: #e0e0e0;
    width: 2px;
    height: 2px;
}

QSplitter::handle:hover {
    background-color: #bdbdbd;
}

/* ========== 对话框 ========== */
QDialog {
    background-color: #ffffff;
    color: #333333;
}

QLabel {
    color: #333333;
}

QLineEdit, QSpinBox {
    background-color: #ffffff;
    color: #333333;
    border: 1px solid #cccccc;
    border-radius: 4px;
    padding: 6px 8px;
    selection-background-color: #3399ff;
    selection-color: #ffffff;
}

QLineEdit:focus, QSpinBox:focus {
    border-color: #3399ff;
}

QToolButton#btnPasswordVisibility {
    border: none;
    border-radius: 4px;
    background: transparent;
    padding: 2px;
}

QToolButton#btnPasswordVisibility:hover {
    background: #eef2f6;
}

QToolButton#btnPasswordVisibility:pressed,
QToolButton#btnPasswordVisibility:checked {
    background: #e4eaf1;
}

QComboBox {
    background-color: #ffffff;
    color: #333333;
    border: 1px solid #cccccc;
    border-radius: 4px;
    padding: 6px 8px;
}

QComboBox:hover {
    border-color: #999999;
}

QComboBox:focus {
    border-color: #3399ff;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #ffffff;
    color: #333333;
    selection-background-color: #cce5ff;
    border: 1px solid #cccccc;
}

/* ========== 按钮 ========== */
QPushButton {
    background-color: #f0f0f0;
    color: #333333;
    border: 1px solid #cccccc;
    border-radius: 4px;
    padding: 6px 16px;
    min-width: 70px;
}

QPushButton:hover {
    background-color: #e0e0e0;
    border-color: #999999;
}

QPushButton:pressed {
    background-color: #cccccc;
}

QPushButton:disabled {
    background-color: #f5f5f5;
    color: #999999;
    border-color: #e0e0e0;
}

QPushButton#btnTest {
    background-color: #1890ff;
    color: #ffffff;
    border: none;
    font-weight: bold;
}

QPushButton#btnTest:hover {
    background-color: #40a9ff;
}

QPushButton#btnTest:pressed {
    background-color: #096dd9;
}

QPushButton#btnRunSql {
    background-color: #52c41a;
    color: #ffffff;
    border: none;
    border-radius: 4px;
    padding: 0;
}

QPushButton#btnRunSql:hover {
    background-color: #73d13d;
}

QPushButton#btnRunSql[running="true"] {
    background-color: #d4380d;
}

QPushButton#btnRunSql[running="true"]:hover {
    background-color: #ff4d4f;
}

QPushButton#btnRunSql:disabled {
    background-color: #ffccc7;
}

QPushButton#btnSave {
    background-color: #52c41a;
    color: #ffffff;
    border: none;
    font-weight: bold;
}

QPushButton#btnSave:hover {
    background-color: #73d13d;
}

QPushButton#btnSave:pressed {
    background-color: #389e0d;
}

QPushButton#btnDelete {
    background-color: #ff4d4f;
    color: #ffffff;
    border: none;
}

QPushButton#btnDelete:hover {
    background-color: #ff7875;
}

/* ========== 标签页 ========== */
QTabWidget::pane {
    background-color: #ffffff;
    border: 1px solid #e0e0e0;
    border-radius: 4px;
    top: -1px;
}

QTabBar::tab {
    background-color: #f5f5f5;
    color: #666666;
    border: 1px solid #e0e0e0;
    border-bottom: none;
    padding: 8px 20px;
    margin-right: 2px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
}

QTabBar::tab:selected {
    background-color: #ffffff;
    color: #1890ff;
    border-bottom: 2px solid #1890ff;
}

QTabBar::tab:hover:!selected {
    background-color: #e8f0fe;
}

/* ========== 菜单栏 ========== */
QMenuBar {
    background-color: #ffffff;
    color: #333333;
    border-bottom: 1px solid #e0e0e0;
    padding: 2px;
}

QMenuBar::item {
    padding: 6px 12px;
    border-radius: 4px;
}

QMenuBar::item:selected {
    background-color: #e8f0fe;
}

/* ========== 菜单 ========== */
QMenu {
    background-color: #ffffff;
    color: #333333;
    border: 1px solid #e0e0e0;
    border-radius: 4px;
    padding: 4px;
}

QMenu::item {
    padding: 6px 30px 6px 16px;
    border-radius: 3px;
}

QMenu::item:selected {
    background-color: #e8f0fe;
}

QMenu::separator {
    height: 1px;
    background-color: #e0e0e0;
    margin: 4px 8px;
}

/* ========== 工具栏 ========== */
QToolBar {
    background-color: #fafafa;
    border-bottom: 1px solid #e0e0e0;
    padding: 4px;
    spacing: 4px;
}

QToolBar QPushButton {
    background-color: transparent;
    border: 1px solid transparent;
    padding: 4px 10px;
}

QToolBar QPushButton:hover {
    background-color: #e8f0fe;
    border-color: #cce5ff;
}

/* ========== 状态栏 ========== */
QStatusBar {
    background-color: #fafafa;
    color: #666666;
    border-top: 1px solid #e0e0e0;
    padding: 2px 8px;
}

/* ========== 消息框 ========== */
QMessageBox {
    background-color: #ffffff;
    color: #333333;
}

QMessageBox QLabel {
    color: #333333;
}

/* ========== 滚动条 ========== */
QScrollBar:vertical {
    background-color: #f5f5f5;
    width: 8px;
    margin: 0;
}

QScrollBar::handle:vertical {
    background-color: #cccccc;
    border-radius: 4px;
    min-height: 30px;
}

QScrollBar::handle:vertical:hover {
    background-color: #999999;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
}

QScrollBar:horizontal {
    background-color: #f5f5f5;
    height: 8px;
    margin: 0;
}

QScrollBar::handle:horizontal {
    background-color: #cccccc;
    border-radius: 4px;
    min-width: 30px;
}

QScrollBar::handle:horizontal:hover {
    background-color: #999999;
}

QScrollBar::add-line:horizontal,
QScrollBar::sub-line:horizontal {
    width: 0;
}

/* ========== 占位标签 ========== */
QLabel#placeholderLabel {
    color: #cccccc;
    font-size: 16px;
    font-style: italic;
}

/* ========== 数据标题 ========== */
QLabel#dataTitleLabel {
    font-weight: bold;
    color: #333333;
}

/* ========== SQL 工具条 ========== */
QWidget#sqlBar {
    background-color: #fafafa;
    border-bottom: 1px solid #e0e0e0;
}

QPlainTextEdit#sqlEdit {
    border: none;
    background-color: #ffffff;
    color: #2b2b2b;
    padding: 8px;
    font-family: "Consolas", "Microsoft YaHei", monospace;
    font-size: 13px;
    selection-background-color: #3399ff;
    selection-color: #ffffff;
}

/* ========== 搜索框 ========== */
QWidget#searchBar {
    background-color: #fafafa;
    border-top: 1px solid #e0e0e0;
}

QLineEdit#searchBox {
    border: 1px solid #cccccc;
    border-radius: 14px;
    padding: 4px 8px 4px 12px;
    background-color: #ffffff;
}

QLineEdit#searchBox:focus {
    border-color: #3399ff;
}

QPushButton#btnSearchClear {
    min-width: 0;
    border: none;
    background: transparent;
    color: #999999;
    padding: 0 4px;
    font-size: 14px;
}

QPushButton#btnSearchClear:hover {
    color: #ff4d4f;
}

/* ========== 分组框 ========== */
QGroupBox {
    color: #333333;
    border: 1px solid #e0e0e0;
    border-radius: 6px;
    margin-top: 12px;
    padding: 12px 8px 8px 8px;
    font-weight: bold;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #1890ff;
}

/* ========== 文本编辑器 ========== */
QTextEdit, QPlainTextEdit {
    background-color: #ffffff;
    color: #333333;
    border: 1px solid #cccccc;
    border-radius: 4px;
    padding: 4px;
    selection-background-color: #3399ff;
    selection-color: #ffffff;
}

QTextEdit:focus, QPlainTextEdit:focus {
    border-color: #3399ff;
}

/* ========== 环境选择栏 ========== */
QWidget#envBar {
    background-color: #fafafa;
    border-bottom: 1px solid #e0e0e0;
}

QWidget#envBar QComboBox {
    border: 1px solid #cccccc;
    border-radius: 4px;
    padding: 4px 8px;
    background-color: #ffffff;
    min-height: 24px;
}

QWidget#envBar QComboBox:hover {
    border-color: #999999;
}

QWidget#envBar QComboBox:focus {
    border-color: #3399ff;
}

QWidget#envBar QLabel {
    color: #555555;
    font-weight: bold;
    font-size: 12px;
}

/* ========== 数据标题栏 ========== */
QWidget#dataTitleBar {
    background-color: #fafafa;
    border-bottom: 1px solid #e0e0e0;
}

QWidget#resultFooter {
    background-color: #fafafa;
    border-top: 1px solid #e0e0e0;
}

QLabel#resultCountLabel {
    color: #666666;
    font-size: 12px;
}

QLabel#queryElapsedLabel {
    color: #667085;
    font-size: 12px;
}

/* ========== 查找浮层（FindBar） ========== */
QWidget#findBar {
    background-color: #f7f8fa;
    border-top: 1px solid #d8dde3;
    border-bottom: 1px solid #d8dde3;
}

QWidget#findBar QLineEdit {
    background-color: #ffffff;
    color: #333333;
    border: 1px solid #c4c9d0;
    border-radius: 4px;
    padding: 4px 8px;
    font-family: "Consolas", "Microsoft YaHei", monospace;
    font-size: 12px;
    min-height: 22px;
}

QWidget#findBar QLineEdit:focus {
    border-color: #3399ff;
}

QLabel#findCountLabel {
    color: #667085;
    font-size: 12px;
    min-width: 48px;
}

QPushButton#btnFindNav {
    background-color: #ffffff;
    color: #444444;
    border: 1px solid #c4c9d0;
    border-radius: 4px;
    padding: 0;
    font-size: 12px;
    font-weight: bold;
}

QPushButton#btnFindNav:hover {
    background-color: #e8f0fe;
    border-color: #3399ff;
    color: #1890ff;
}

QPushButton#btnFindClose {
    background-color: transparent;
    color: #888888;
    border: none;
    border-radius: 4px;
    padding: 0;
    font-size: 12px;
}

QPushButton#btnFindClose:hover {
    background-color: #ffe1e1;
    color: #ff4d4f;
}

/* ========== 信息面板标题栏 ========== */
QWidget#infoTitleBar {
    background-color: #fafafa;
    border-bottom: 1px solid #e0e0e0;
}

/* ========== 信息面板模式切换按钮 ========== */
QPushButton#btnGlobalTreeSearch, QPushButton#infoAction {
    background: transparent;
    border: none;
    padding: 0;
    min-width: 0;
}
QPushButton#btnGlobalTreeSearch:hover, QPushButton#infoAction:hover {
    background: #e3effc;
}
QPushButton#btnInfoMode {
    background-color: #f0f0f0;
    color: #666666;
    border: 1px solid #cccccc;
    border-radius: 4px;
    padding: 3px 6px;
    font-size: 12px;
    min-width: 40px;
}

QPushButton#btnInfoMode:hover {
    background-color: #e0e0e0;
}

QPushButton#btnInfoMode:checked {
    background-color: #1890ff;
    color: #ffffff;
    border-color: #1890ff;
}

/* ========== DDL 文本视图 ========== */
QTextEdit#ddlTextEdit {
    border: none;
    background-color: #ffffff;
    color: #2b2b2b;
    font-family: "Consolas", "Courier New", monospace;
    font-size: 12px;
    padding: 8px;
    selection-background-color: #3399ff;
    selection-color: #ffffff;
}

/* ========== 查询 Tab 栏（仿 Navicat） ========== */
QTabBar#queryTabBar {
    background-color: #f0f0f0;
    border-bottom: 1px solid #d0d0d0;
    min-height: 30px;
}

QTabBar#queryTabBar::tab {
    background-color: #e8e8e8;
    color: #555555;
    border: 1px solid #d0d0d0;
    border-bottom: none;
    padding: 6px 14px 6px 10px;
    margin-right: 1px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    min-width: 60px;
}

QTabBar#queryTabBar::tab:selected {
    background-color: #ffffff;
    color: #1890ff;
    border-bottom: 2px solid #1890ff;
    font-weight: bold;
}

QTabBar#queryTabBar::tab:hover:!selected {
    background-color: #f5f5f5;
}

QTabBar#queryTabBar::close-button {
    image: none;
    border-radius: 2px;
    background-color: transparent;
}

QTabBar#queryTabBar::close-button:hover {
    background-color: #ff4d4f;
}

/* ========== 新建 Tab 按钮 ========== */
QPushButton#btnAddTab {
    background-color: #f0f0f0;
    color: #666666;
    border: 1px solid #d0d0d0;
    border-radius: 4px;
    font-size: 16px;
    font-weight: bold;
    margin: 2px 4px;
}

QPushButton#btnAddTab:hover {
    background-color: #1890ff;
    color: #ffffff;
    border-color: #1890ff;
}

/* ========== 查询 Tab 关闭按钮 ========== */
QPushButton#btnTabClose {
    background-color: transparent;
    color: #777777;
    border: none;
    border-radius: 3px;
    padding: 0;
    min-width: 18px;
    max-width: 18px;
    font-size: 15px;
    font-weight: bold;
}

QPushButton#btnTabClose:hover {
    background-color: #ff4d4f;
    color: #ffffff;
}

/* ========== 工具栏最右侧 DDL 按钮 ========== */
QPushButton#btnDdlView {
    background-color: #f0f0f0;
    color: #555555;
    border: 1px solid #c8c8c8;
    border-radius: 4px;
    padding: 0;
    min-width: 34px;
    max-width: 34px;
    font-size: 10px;
    font-weight: bold;
}

QPushButton#btnDdlView:hover {
    background-color: #e8f0fe;
    border-color: #1890ff;
    color: #1890ff;
}

QPushButton#btnDdlView:checked {
    background-color: #1890ff;
    color: #ffffff;
    border-color: #1890ff;
}

/* ========== 查询堆栈容器 ========== */
QStackedWidget#queryStack {
    background-color: #ffffff;
}

/* ========== 查询结果下载按钮 ========== */
QPushButton#btnDownloadResult {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 4px;
    min-width: 0;
}

QPushButton#btnDownloadResult:hover {
    background-color: #e8f0fe;
    border-color: #b7d7fb;
}

QPushButton#btnDownloadResult:pressed {
    background-color: #d6e9ff;
}

QPushButton#btnDownloadResult:disabled {
    background-color: transparent;
    border-color: transparent;
}

/* ========== 导出数据弹框 ========== */
QDialog#exportDialog {
    background-color: #eeeeee;
}

QDialog#exportDialog QWidget#exportSettingsPanel,
QDialog#exportDialog QWidget#exportPreviewPanel {
    background-color: #f5f5f5;
}

QDialog#exportDialog QWidget#exportSettingsPanel {
    border-right: 1px solid #d7d7d7;
}

QDialog#exportDialog QLabel#exportPanelTitle {
    color: #333333;
    font-size: 14px;
    font-weight: bold;
}

QDialog#exportDialog QCheckBox {
    spacing: 8px;
    min-height: 24px;
}

QDialog#exportDialog QLineEdit#exportPathEdit {
    background-color: #ffffff;
}

QDialog#exportDialog QLabel#exportPathHint {
    color: #777777;
    font-size: 11px;
}

QDialog#exportDialog QPushButton#btnExportBrowse {
    background-color: #ffffff;
    border: 1px solid #c8c8c8;
    padding: 4px;
    min-width: 0;
}

QDialog#exportDialog QPushButton#btnExportBrowse:hover {
    background-color: #e8f0fe;
    border-color: #1890ff;
}

QDialog#exportDialog QPushButton#btnExportPrimary {
    background-color: #1890ff;
    color: #ffffff;
    border-color: #1890ff;
    font-weight: bold;
}

QDialog#exportDialog QPushButton#btnExportPrimary:hover {
    background-color: #40a9ff;
    border-color: #40a9ff;
}

QTableWidget#exportPreviewTable {
    background-color: #ffffff;
    alternate-background-color: #fafafa;
    border: 1px solid #d8d8d8;
    gridline-color: #e4e4e4;
    selection-background-color: #cfe3fb;
    selection-color: #222222;
}

QTableWidget#exportPreviewTable::item {
    padding: 3px 6px;
}

/* ========== SQL 输入联想 ========== */
QAbstractItemView#sqlCompletionPopup {
    background-color: #ffffff;
    color: #2b2b2b;
    border: 1px solid #b8c8dc;
    border-radius: 3px;
    padding: 3px;
    outline: none;
    font-family: "Consolas", "Microsoft YaHei", monospace;
    font-size: 13px;
}

QAbstractItemView#sqlCompletionPopup::item {
    min-height: 24px;
    padding: 3px 8px;
}

QAbstractItemView#sqlCompletionPopup::item:hover {
    background-color: #eef4fc;
}

QAbstractItemView#sqlCompletionPopup::item:selected {
    background-color: #cfe3fb;
    color: #1f1f1f;
}

QDialog#saveQueryDialog {
    background-color: #f4f4f4;
}

QDialog#saveQueryDialog QLabel#saveQueryLocation {
    color: #555555;
    background-color: #ffffff;
    border: 1px solid #d7d7d7;
    border-radius: 3px;
    padding: 7px 8px;
}
"""
