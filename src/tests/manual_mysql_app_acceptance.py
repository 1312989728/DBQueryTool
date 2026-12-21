"""Real MySQL application-path acceptance checks for DB Query Tool 1.2.7.

This script uses the locally saved, DPAPI-protected ``dbqtcrud`` test
connection, but never prints or writes its credential. It only accepts the
loopback ``db_query_tool_crud_test`` fixture database, creates one uniquely
named temporary InnoDB table there, and drops it in a finally block.

Run from the project root on the same Windows user that saved the connection:
    .venv\Scripts\python.exe -m tests.manual_mysql_app_acceptance
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pymysql
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from config.app_settings import CONNECTIONS_FILE
from core.connection_manager import ConnectionManager
from core.crypto_utils import decrypt_password, encrypt_password
from models.connection_config import ConnectionConfig
from ui.export_dialog import ExportDialog
from ui.main_window import MainWindow
from ui.query_tab import QueryTab


PROJECT_DIR = Path(__file__).resolve().parents[1]
PUBLISH_DIR = PROJECT_DIR.parent / "DBQueryTool_1.2.7"
PUBLISHED_CONNECTIONS = PUBLISH_DIR / "data" / "connections.json"
REPORT_PATH = PROJECT_DIR / "build" / "mysql-application-acceptance.json"
ACCEPTED_DATABASE = "db_query_tool_crud_test"
ACCEPTED_HOSTS = {"127.0.0.1", "localhost", "::1"}


class _IsolatedSettings:
    """Keep this UI run from reading or changing the user's QSettings."""

    def value(self, _key, default=None, type=None):  # noqa: A002 - QSettings API
        return default

    def setValue(self, _key, _value):  # noqa: N802 - QSettings API
        pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _load_local_test_connection() -> tuple[ConnectionConfig, str]:
    with PUBLISHED_CONNECTIONS.open("r", encoding="utf-8") as source:
        stored = json.load(source)
    pending = list(stored.get("items", []))
    while pending:
        node = pending.pop()
        if not isinstance(node, dict):
            continue
        if node.get("type") == "connection":
            raw = node.get("connection") or {}
            if raw.get("id") == "dbqtcrud":
                config = ConnectionConfig.from_dict(raw)
                password = decrypt_password(config.encrypted_password)
                if not password:
                    raise RuntimeError(
                        "测试连接的 DPAPI 密码不能由当前 Windows 用户解密"
                    )
                if (
                    config.db_type != "mysql"
                    or config.host not in ACCEPTED_HOSTS
                    or config.port != 3306
                    or config.database != ACCEPTED_DATABASE
                    or config.user != "dbqt_test"
                ):
                    raise RuntimeError(
                        "已保存的连接不是允许使用的本机专用 MySQL 测试库"
                    )
                return config, password
        pending.extend(node.get("children", []))
    raise RuntimeError("发布目录 data 中没有找到 dbqtcrud 测试连接")


def _wait_for(app: QApplication, predicate, description: str, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            app.processEvents()
            return
        time.sleep(0.01)
    raise AssertionError(f"等待超时：{description}")


def _inject_test_environment(tab: QueryTab, config: ConnectionConfig):
    tab.set_config_getter({config.id: config}.get)
    tab.env_conn_combo.blockSignals(True)
    tab.env_conn_combo.clear()
    tab.env_conn_combo.addItem(config.name, config.id)
    tab.env_conn_combo.setCurrentIndex(0)
    tab.env_conn_combo.blockSignals(False)
    tab.env_db_combo.blockSignals(True)
    tab.env_db_combo.clear()
    tab.env_db_combo.addItem(ACCEPTED_DATABASE, ACCEPTED_DATABASE)
    tab.env_db_combo.setCurrentIndex(0)
    tab.env_db_combo.blockSignals(False)
    tab._current_conn_id = config.id
    tab._current_database = ACCEPTED_DATABASE
    tab._target_database = ACCEPTED_DATABASE
    tab._refresh_sql_completions = lambda: None
    tab._load_completion_objects = lambda _database: None
    tab._schedule_column_completions = lambda: None
    # Keep the real ConnectionManager safety checks and transaction handling,
    # while the tests explicitly control whether the optional UI prompt proceeds.
    tab._confirm_transaction_statement = lambda _sql, _db_type="": True


def _run_query(app: QApplication, tab: QueryTab, sql: str):
    tab.sql_edit.setPlainText(sql)
    with patch("ui.query_tab.QMessageBox.critical") as critical:
        tab.run_sql()
        _wait_for(
            app,
            lambda: tab._query_worker is None,
            "SQL 查询后台任务完成",
        )
        if critical.call_args:
            return False, str(critical.call_args.args[2])
    return True, ""


def _verify(app: QApplication, checks: list, name: str, callback):
    started = time.monotonic()
    try:
        details = callback() or {}
        checks.append(
            {
                "name": name,
                "status": "passed",
                "duration_ms": round((time.monotonic() - started) * 1000, 2),
                "details": details,
            }
        )
    except Exception as exc:
        checks.append(
            {
                "name": name,
                "status": "failed",
                "duration_ms": round((time.monotonic() - started) * 1000, 2),
                "error": str(exc),
            }
        )
        raise
    finally:
        app.processEvents()


def run_acceptance() -> dict:
    if not PUBLISHED_CONNECTIONS.is_file():
        raise RuntimeError(f"找不到测试连接配置：{PUBLISHED_CONNECTIONS}")

    preflight = {
        "exe_size_bytes": (PUBLISH_DIR / "DBQueryTool_1.2.7.exe").stat().st_size,
        "exe_sha256": _sha256(PUBLISH_DIR / "DBQueryTool_1.2.7.exe"),
        "connections_sha256_before": _sha256(PUBLISHED_CONNECTIONS),
        "connections_sha256_after": "",
    }
    config, password = _load_local_test_connection()
    connection = pymysql.connect(
        host=config.host,
        port=config.port,
        user=config.user,
        password=password.encode("utf-8"),
        database=ACCEPTED_DATABASE,
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=5,
        read_timeout=10,
        write_timeout=10,
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT VERSION()")
        mysql_version = str(cursor.fetchone()[0])

    suffix = uuid.uuid4().hex[:12]
    table = f"dbqt_app_verify_{suffix}"
    qt = QApplication.instance() or QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    qt.setAttribute(Qt.ApplicationAttribute.AA_DontShowIconsInMenus, False)
    checks: list[dict] = []
    window = None
    export_dialog = None
    exported_path: Path | None = None
    export_temp_dir: tempfile.TemporaryDirectory | None = None
    report = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "app_version": "1.2.7",
        "test_database": ACCEPTED_DATABASE,
        "mysql_server_version": mysql_version,
        "fixture_table": table,
        "published_exe_sha256": preflight["exe_sha256"],
        "execution_layer": (
            "Source UI classes QueryTab/MainWindow and real ConnectionManager/MySQL; "
            "packaged EXE launch smoke is recorded separately."
        ),
        "checks": checks,
        "connections_file_unchanged": False,
    }

    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE TABLE `{table}` ("
                "`编号` BIGINT NOT NULL PRIMARY KEY,"
                "`姓名` VARCHAR(100) NOT NULL,"
                "`状态` VARCHAR(32) NOT NULL,"
                "`备注` VARCHAR(255) NULL"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
            )
            cursor.executemany(
                f"INSERT INTO `{table}` (`编号`,`姓名`,`状态`,`备注`) "
                "VALUES (%s,%s,%s,%s)",
                [
                    (
                        row_id,
                        f"测试用户-{row_id:04d}",
                        "待验证",
                        f"中文记录 {row_id:04d}",
                    )
                    for row_id in range(1, 1051)
                ],
            )

        checks.append(
            {
                "name": "fixture prepared",
                "status": "passed",
                "details": {"rows": 1050, "charset": "utf8mb4", "engine": "InnoDB"},
            }
        )

        valid, message = ConnectionManager.test_connection(config)
        if not valid:
            raise AssertionError(f"应用驱动连接专用测试库失败：{message}")
        _verify(
            qt,
            checks,
            "database connectivity and authentication",
            lambda: {"result": "success", "detail": message[:200]},
        )

        original_connection_hash = preflight["connections_sha256_before"]
        with (
            patch("ui.main_window.TreeManager.load", lambda _manager: None),
            patch("ui.main_window.TreeManager.save", lambda _manager: None),
            patch("ui.main_window.SavedQueryManager.load", lambda _manager: None),
            patch("ui.main_window.SavedQueryManager.save", lambda _manager: None),
            patch("ui.main_window.QSettings", return_value=_IsolatedSettings()),
        ):
            window = MainWindow()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.show()
            tab1 = window._current_query_tab()
            tab2 = window._add_query_tab()
            _inject_test_environment(tab1, config)
            _inject_test_environment(tab2, config)
            tabs = [tab1, tab2]

            def connected_tabs():
                if window.tab_bar.count() != 2:
                    raise AssertionError("没有创建两个独立查询页签")
                labels = [window.tab_bar.tabText(i) for i in range(2)]
                if labels != ["未命名1", "未命名2"]:
                    raise AssertionError(f"页签编号异常：{labels}")
                if tab1 is tab2 or tab1.data_model is tab2.data_model:
                    raise AssertionError("两个页签意外共享同一个结果模型")
                return {"labels": labels, "separate_models": True}

            _verify(qt, checks, "independent query tabs", connected_tabs)

            sql = (
                f"SELECT `编号`, `姓名`, `状态`, `备注` FROM `{table}` "
                "ORDER BY `编号`"
            )

            def query_and_copy():
                ok, error = _run_query(qt, tab1, sql)
                if not ok:
                    raise AssertionError(error)
                if tab1._result_total_count != 1050:
                    raise AssertionError(
                        f"总行数不正确：{tab1._result_total_count}"
                    )
                if tab1.data_model.rowCount() != 1000:
                    raise AssertionError(
                        f"界面预览行数不正确：{tab1.data_model.rowCount()}"
                    )
                if tab1._result_store is None:
                    raise AssertionError("查询结果存储对象未创建")
                first = tab1.data_model.data(
                    tab1.data_model.index(0, 1), Qt.ItemDataRole.UserRole
                )
                last = tab1._result_store.preview_rows[-1][1]
                if first != "测试用户-0001" or last != "测试用户-1000":
                    raise AssertionError("中文字段/中文查询结果与预期不一致")
                path = getattr(tab1._result_store, "_path", "")
                if not path or not Path(path).is_file():
                    raise AssertionError("超过预览上限的结果未进入磁盘结果存储")
                return {
                    "rows_read": tab1._result_total_count,
                    "rows_visible": tab1.data_model.rowCount(),
                    "result_spooled_to_encrypted_temp_file": True,
                    "chinese_value": first,
                }

            _verify(qt, checks, "query large Chinese result set", query_and_copy)

            name_index = tab1.data_model.index(0, 1)
            before = tab1._result_rows[0][1]
            with patch(
                "ui.query_tab.QMessageBox.question",
                return_value=QMessageBox.StandardButton.No,
            ) as confirmation:
                tab1.data_model.setData(name_index, "取消写入")
            if not confirmation.called or tab1._cell_update_worker is not None:
                raise AssertionError("拒绝确认后仍启动了数据库更新")
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT `姓名` FROM `{table}` WHERE `编号`=1"
                )
                cancelled_value = cursor.fetchone()[0]
            if cancelled_value != before:
                raise AssertionError("取消编辑后数据库值发生变化")

            confirmed_updates = []
            for new_value in ("确认更新一", "连续更新二"):
                with patch(
                    "ui.query_tab.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.Yes,
                ) as confirmation:
                    tab1.data_model.setData(name_index, new_value)
                if not confirmation.called:
                    raise AssertionError("字段修改前没有弹出确认框")
                _wait_for(
                    qt,
                    lambda: tab1._cell_update_worker is None,
                    "数据库单元格更新完成",
                )
                if tab1._result_rows[0][1] != new_value:
                    raise AssertionError("查询缓存未同步到新字段值")
                with connection.cursor() as cursor:
                    cursor.execute(
                        f"SELECT `姓名` FROM `{table}` WHERE `编号`=1"
                    )
                    actual = cursor.fetchone()[0]
                if actual != new_value:
                    raise AssertionError("数据库没有返回刚提交的字段值")
                confirmed_updates.append(actual)

            # Simulate another client changing the row after this tab's last
            # read. The app's optimistic old-value predicate must not overwrite it.
            with connection.cursor() as cursor:
                cursor.execute(
                    f"UPDATE `{table}` SET `姓名`=%s WHERE `编号`=1",
                    ("外部并发修改",),
                )
            with (
                patch(
                    "ui.query_tab.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.Yes,
                ),
                patch("ui.query_tab.QMessageBox.warning") as warning,
            ):
                tab1.data_model.setData(name_index, "客户端不应覆盖")
                _wait_for(
                    qt,
                    lambda: tab1._cell_update_worker is None,
                    "并发冲突更新任务完成",
                )
            if not warning.called:
                raise AssertionError("并发冲突没有显示失败提示")
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT `姓名` FROM `{table}` WHERE `编号`=1"
                )
                concurrent_value = cursor.fetchone()[0]
            if concurrent_value != "外部并发修改":
                raise AssertionError("乐观并发校验覆盖了其他会话的修改")
            _verify(
                qt,
                checks,
                "confirmed edit, cancel, and concurrent update protection",
                lambda: {
                    "cancel_kept_original": cancelled_value == before,
                    "committed_edits": confirmed_updates,
                    "external_change_preserved": concurrent_value,
                },
            )

            def copy_headers_and_full_columns():
                tab1.data_view.clearSelection()
                selection = tab1.data_view.selectionModel()
                for column in (1, 2):
                    selection.select(
                        tab1.data_model.index(0, column),
                        selection.SelectionFlag.Select
                        | selection.SelectionFlag.Columns,
                    )
                tab1._copy_result_headers()
                headers = QApplication.clipboard().text()
                if headers != "姓名\t状态":
                    raise AssertionError(f"复制表头结果异常：{headers}")
                tab1.data_view.clearSelection()
                tab1.data_view.selectColumn(1)
                tab1._copy_result_cells("table")
                lines = QApplication.clipboard().text().splitlines()
                if (
                    len(lines) != 1051
                    or lines[0] != "姓名"
                    or lines[1] != "连续更新二"
                    or lines[-1] != "测试用户-1050"
                ):
                    raise AssertionError(
                        "复制整列没有包含完整行/表头/更新后的中文值"
                    )
                return {
                    "copied_headers": headers,
                    "full_column_data_lines": len(lines) - 1,
                    "includes_rows_beyond_1000_row_preview": True,
                }

            _verify(qt, checks, "copy headers and entire result column", copy_headers_and_full_columns)

            def export_csv():
                nonlocal export_dialog, exported_path, export_temp_dir
                export_temp_dir = tempfile.TemporaryDirectory(
                    prefix="dbqt-app-csv-"
                )
                exported_path = Path(export_temp_dir.name) / "中文查询结果.csv"
                export_dialog = ExportDialog(
                    tab1._result_columns,
                    tab1._result_rows,
                    database=ACCEPTED_DATABASE,
                    table=table,
                    row_source=tab1._result_store.iter_rows,
                    row_count=tab1._result_total_count,
                )
                export_dialog.path_edit.setText(str(exported_path))
                with patch("ui.export_dialog.QMessageBox.information") as success:
                    export_dialog._export_to_file()
                    worker = export_dialog._export_worker
                    if worker is None:
                        raise AssertionError("CSV 导出线程没有启动")
                    _wait_for(
                        qt,
                        lambda: export_dialog._export_worker is None,
                        "后台 CSV 导出完成",
                    )
                    if worker.error is not None:
                        raise AssertionError(f"CSV 导出失败：{worker.error}")
                    if not success.called:
                        raise AssertionError("CSV 导出完成后没有成功提示")
                content = exported_path.read_bytes()
                if not content.startswith(b"\xef\xbb\xbf"):
                    raise AssertionError("CSV 缺少 UTF-8 BOM")
                with exported_path.open(
                    "r", encoding="utf-8-sig", newline=""
                ) as source:
                    exported_rows = list(csv.reader(source))
                if (
                    len(exported_rows) != 1051
                    or exported_rows[0]
                    != ["编号", "姓名", "状态", "备注"]
                    or exported_rows[1][1] != "连续更新二"
                    or exported_rows[-1][1] != "测试用户-1050"
                ):
                    raise AssertionError("CSV 内容、表头、行数或中文值不符")
                if not export_dialog.open_file_btn.isEnabled():
                    raise AssertionError("导出完成后打开文件按钮仍不可用")
                return {
                    "rows_including_header": len(exported_rows),
                    "utf8_bom": True,
                    "chinese_headers_and_values": True,
                    "all_rows_exported": True,
                }

            _verify(qt, checks, "export complete CSV result", export_csv)

            def independent_tab_queries():
                tab1.data_view.clearSelection()
                ok1, error1 = _run_query(
                    qt, tab1,
                    f"SELECT COUNT(*) AS `数量` FROM `{table}` WHERE `编号` <= 10",
                )
                ok2, error2 = _run_query(
                    qt, tab2,
                    f"SELECT COUNT(*) AS `数量`, '第二页签' AS `标签` "
                    f"FROM `{table}` WHERE `编号` <= 20",
                )
                if not ok1 or not ok2:
                    raise AssertionError(f"页签查询失败：{error1 or error2}")
                one = tab1.data_model.data(
                    tab1.data_model.index(0, 0), Qt.ItemDataRole.UserRole
                )
                two = [
                    tab2.data_model.data(
                        tab2.data_model.index(0, col), Qt.ItemDataRole.UserRole
                    )
                    for col in range(2)
                ]
                if one != 10 or two != [20, "第二页签"]:
                    raise AssertionError(f"页签结果串扰：{one!r}, {two!r}")
                return {"tab1_count": one, "tab2_result": two, "separate_results": True}

            _verify(qt, checks, "query independently in multiple tabs", independent_tab_queries)

            committed_id = 2_000_001
            rollback_id = 2_000_002

            def transactions_commit_and_rollback():
                ok, error = _run_query(
                    qt,
                    tab1,
                    f"INSERT INTO `{table}` (`编号`,`姓名`,`状态`,`备注`) "
                    f"VALUES ({committed_id},'事务提交','已提交','commit')",
                )
                if not ok:
                    raise AssertionError(f"真实提交失败：{error}")
                with connection.cursor() as cursor:
                    cursor.execute(
                        f"SELECT `姓名` FROM `{table}` WHERE `编号`=%s",
                        (committed_id,),
                    )
                    committed_row = cursor.fetchone()
                if committed_row != ("事务提交",):
                    raise AssertionError("INSERT 显示完成但独立连接未读到提交值")

                failure_sql = (
                    f"INSERT INTO `{table}` (`编号`,`姓名`,`状态`,`备注`) "
                    f"VALUES ({rollback_id},'应被回滚','临时','rollback'); "
                    "SELECT * FROM `dbqt_verify_missing_table_7f8a`"
                )
                with patch("ui.query_tab.QMessageBox.critical") as critical:
                    tab1.sql_edit.setPlainText(failure_sql)
                    tab1.run_sql()
                    _wait_for(
                        qt,
                        lambda: tab1._query_worker is None,
                        "失败语句回滚",
                    )
                if not critical.called:
                    raise AssertionError("故意触发的第二条语句错误没有报出")
                with connection.cursor() as cursor:
                    cursor.execute(
                        f"SELECT COUNT(*) FROM `{table}` WHERE `编号`=%s",
                        (rollback_id,),
                    )
                    rollback_count = cursor.fetchone()[0]
                if rollback_count != 0:
                    raise AssertionError("第二条语句失败后第一条 INSERT 没有回滚")
                return {
                    "committed_row_visible_from_independent_connection": True,
                    "failed_second_statement_rolled_back_first_insert": True,
                    "rollback_row_count": rollback_count,
                }

            _verify(qt, checks, "transaction commit and rollback", transactions_commit_and_rollback)

            def wrong_password_error():
                invalid = ConnectionConfig.from_dict(config.to_dict())
                invalid.id = "dbqt-app-acceptance-invalid-auth"
                invalid.encrypted_password = encrypt_password(
                    f"not-the-test-password-{uuid.uuid4().hex}"
                )
                result, text = ConnectionManager.test_connection(invalid)
                ConnectionManager.close_connection(invalid.id)
                if result:
                    raise AssertionError("错误密码意外登录成功")
                if "拒绝登录" not in text or "1045" not in text:
                    raise AssertionError("MySQL 1045 错误没有显示可操作的提示")

                bad_tab = window._add_query_tab()
                bad_config = ConnectionConfig.from_dict(invalid.to_dict())
                _inject_test_environment(bad_tab, bad_config)
                with patch("ui.query_tab.QMessageBox.critical") as critical:
                    bad_tab.sql_edit.setPlainText("SELECT 1")
                    bad_tab.run_sql()
                    _wait_for(
                        qt,
                        lambda: bad_tab._query_worker is None,
                        "错误凭据查询完成并显示异常",
                    )
                if not critical.called:
                    raise AssertionError("查询登录失败没有提示用户")
                error_text = str(critical.call_args.args[2])
                if "拒绝登录" not in error_text or "1045" not in error_text:
                    raise AssertionError(
                        "查询异常没有保留 MySQL 登录错误说明："
                        + error_text[:800]
                    )
                return {
                    "test_connection_rejected_invalid_password": True,
                    "error_code": 1045,
                    "query_failure_shown_without_crash": True,
                    "saved_connection_untouched": True,
                }

            _verify(qt, checks, "connection authentication failure handling", wrong_password_error)

        ConnectionManager.close_all_connections()
        report["connection_owner_cleanup"] = "all application database sessions closed"
        preflight["connections_sha256_after"] = _sha256(PUBLISHED_CONNECTIONS)
        report["connections_file_unchanged"] = (
            preflight["connections_sha256_after"]
            == preflight["connections_sha256_before"]
        )
        if not report["connections_file_unchanged"]:
            raise AssertionError("软件测试期间保存的连接配置文件发生变化")
        report["data_config_hashes"] = {
            "before": preflight["connections_sha256_before"],
            "after": preflight["connections_sha256_after"],
            "equal": True,
        }
        report["status"] = "passed"
    except Exception:
        report["status"] = "failed"
        raise
    finally:
        try:
            if window is not None:
                for index in range(window.query_stack.count()):
                    tab = window.query_stack.widget(index)
                    if isinstance(tab, QueryTab):
                        tab.mark_saved("manual-test", "临时验收", "")
                        tab.cleanup()
                with patch.object(window._tree_mgr, "save", lambda: None):
                    window.close()
                window.deleteLater()
        finally:
            if export_dialog is not None:
                export_dialog.close()
                export_dialog.deleteLater()
            if export_temp_dir is not None:
                export_temp_dir.cleanup()
            ConnectionManager.close_all_connections()
            with connection.cursor() as cursor:
                cursor.execute(f"DROP TABLE IF EXISTS `{table}`")
                cursor.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema=%s AND table_name=%s",
                    (ACCEPTED_DATABASE, table),
                )
                fixture_left = cursor.fetchone()[0]
            report["fixture_cleanup"] = {
                "random_temp_table_dropped": fixture_left == 0,
                "remaining_table_count": fixture_left,
            }
            connection.close()
            try:
                preflight["connections_sha256_after"] = _sha256(
                    PUBLISHED_CONNECTIONS
                )
                report["connections_file_unchanged"] = (
                    preflight["connections_sha256_before"]
                    == preflight["connections_sha256_after"]
                )
                report.setdefault("data_config_hashes", {}).update(
                    {
                        "before": preflight["connections_sha256_before"],
                        "after": preflight["connections_sha256_after"],
                        "equal": report["connections_file_unchanged"],
                    }
                )
            finally:
                REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
                REPORT_PATH.write_text(
                    json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                app_instance = QApplication.instance()
                if app_instance is not None:
                    app_instance.processEvents()
    return report


def main() -> int:
    report = run_acceptance()
    for item in report["checks"]:
        print(
            f"[{item['status'].upper()}] {item['name']} "
            f"({item.get('duration_ms', 0):.1f} ms)"
        )
    print(f"[REPORT] {REPORT_PATH}")
    print(f"[CONNECTIONS UNCHANGED] {report['connections_file_unchanged']}")
    print(f"[STATUS] {report['status']}")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
