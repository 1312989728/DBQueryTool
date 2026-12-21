"""Verify that real MySQL join results cannot start a database cell update.

Run: python -m tests.manual_mysql_join_readonly
Only the saved local dbqtcrud fixture is accepted. The current application
process and user configuration are not changed. Two uniquely named test tables
are removed in finally; the report contains no password or ciphertext.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pymysql
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractItemView, QLineEdit

from core.connection_manager import ConnectionManager
from tests.manual_mysql_app_acceptance import (
    ACCEPTED_DATABASE,
    PROJECT_DIR,
    PUBLISHED_CONNECTIONS,
    PUBLISH_DIR,
    _inject_test_environment,
    _load_local_test_connection,
    _run_query,
    _sha256,
)
from ui.query_tab import QueryTab
from ui.styles import MAIN_STYLE


def main() -> int:
    config_hash = _sha256(PUBLISHED_CONNECTIONS)
    config, password = _load_local_test_connection()
    observer = pymysql.connect(
        host=config.host, port=config.port, user=config.user,
        password=password.encode("utf-8"), database=ACCEPTED_DATABASE,
        charset="utf8mb4", autocommit=True, connect_timeout=5,
        read_timeout=10, write_timeout=10,
    )
    suffix = uuid.uuid4().hex[:12]
    parents, details = f"dbqt_join_p_{suffix}", f"dbqt_join_d_{suffix}"
    report_path = PROJECT_DIR / "build" / "mysql-join-readonly-acceptance.json"
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    tab = QueryTab()
    tab.setStyleSheet(MAIN_STYLE)
    tab.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    tab.resize(900, 500)
    tab.show()
    _inject_test_environment(tab, config)
    report = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "app_version": "1.2.7",
        "published_exe_sha256": _sha256(PUBLISH_DIR / "DBQueryTool_1.2.7.exe"),
        "execution_layer": "Source QueryTab + actual MySQL; not packaged EXE UI automation",
        "database": ACCEPTED_DATABASE,
        "checks": [],
        "status": "failed",
    }
    checks = report["checks"]

    def snapshot():
        with observer.cursor() as cursor:
            cursor.execute(f"SELECT * FROM `{parents}` ORDER BY id")
            parent_values = list(cursor.fetchall())
            cursor.execute(f"SELECT * FROM `{details}` ORDER BY id")
            return parent_values, list(cursor.fetchall())

    try:
        with observer.cursor() as cursor:
            cursor.execute("SELECT VERSION()")
            report["mysql_server_version"] = cursor.fetchone()[0]
            cursor.execute(
                f"CREATE TABLE `{parents}` (id INT PRIMARY KEY, name VARCHAR(60)) "
                "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                f"CREATE TABLE `{details}` (id INT PRIMARY KEY, parent_id INT, "
                "detail VARCHAR(60)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.executemany(
                f"INSERT INTO `{parents}` VALUES (%s,%s)",
                [(1, "联表用户甲"), (2, "联表用户乙"), (3, "无明细用户")],
            )
            cursor.executemany(
                f"INSERT INTO `{details}` VALUES (%s,%s,%s)",
                [(1, 1, "明细一"), (2, 1, "明细二"), (3, 2, "明细三"), (4, 99, "孤立明细")],
            )
        original = snapshot()
        base = f"SELECT p.id, p.name, d.detail FROM `{parents}` p"
        cases = [
            ("INNER JOIN", base + f" INNER JOIN `{details}` d ON p.id=d.parent_id"),
            ("LEFT JOIN", base + f" LEFT JOIN `{details}` d ON p.id=d.parent_id"),
            ("RIGHT JOIN", base + f" RIGHT JOIN `{details}` d ON p.id=d.parent_id"),
            ("CROSS JOIN", base + f" CROSS JOIN `{details}` d"),
            ("comma join", base + f", `{details}` d WHERE p.id=d.parent_id"),
            ("JOIN USING", base + f" JOIN `{details}` d USING (id)"),
            ("NATURAL JOIN", base + f" NATURAL JOIN `{details}` d"),
            (
                "self join with duplicate columns",
                f"SELECT p.*, d.* FROM `{parents}` p JOIN `{parents}` d ON p.id=d.id",
            ),
        ]
        for label, sql in cases:
            started = time.monotonic()
            # Start from an editable result to detect stale edit context/flags.
            ok, error = _run_query(app, tab, f"SELECT * FROM `{parents}` ORDER BY id")
            assert ok, error
            assert tab._result_edit_context is not None
            assert tab.data_model.flags(tab.data_model.index(0, 1)) & Qt.ItemFlag.ItemIsEditable
            with patch.object(
                ConnectionManager, "get_table_primary_keys",
                wraps=ConnectionManager.get_table_primary_keys,
            ) as keys:
                ok, error = _run_query(app, tab, sql)
                assert ok, error
                assert not keys.called, "Join query unexpectedly requested update-target primary keys"
            assert tab.data_model.rowCount() > 0, "Fixture join returned no rows"
            assert tab._result_edit_context is None, "Join left an editable result context"
            assert tab.data_view.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
            for row in range(tab.data_model.rowCount()):
                for column in range(tab.data_model.columnCount()):
                    assert not (tab.data_model.flags(tab.data_model.index(row, column))
                                & Qt.ItemFlag.ItemIsEditable)
            index = tab.data_model.index(0, 1)
            tab.data_view.scrollTo(index)
            tab.data_view.setCurrentIndex(index)
            app.processEvents()
            with (
                patch("ui.query_tab._CellUpdateWorker") as update_worker,
                patch("ui.query_tab.QMessageBox.question") as question,
                patch("ui.query_tab.QMessageBox.warning") as warning,
                patch("ui.query_tab.QMessageBox.critical") as critical,
            ):
                point = tab.data_view.visualRect(index).center()
                QTest.mouseClick(tab.data_view.viewport(), Qt.MouseButton.LeftButton, pos=point)
                QTest.mouseDClick(tab.data_view.viewport(), Qt.MouseButton.LeftButton, pos=point)
                QTest.keyClick(tab.data_view, Qt.Key.Key_F2)
                QTest.qWait(25)
                assert not tab.data_model.setData(index, "禁止联表回写测试")
                assert not update_worker.called, "Join double-click started an UPDATE worker"
                assert not question.called and not warning.called and not critical.called, (
                    "Join double-click unexpectedly opened a confirmation/error prompt"
                )
                assert tab.data_view.state() != QAbstractItemView.State.EditingState
                assert not [
                    editor for editor in tab.data_view.viewport().findChildren(QLineEdit)
                    if editor.isVisible()
                ], "Read-only result opened an editor"
            assert snapshot() == original, "Test data changed after the join edit gesture"
            checks.append({
                "name": label, "status": "passed",
                "returned_rows": tab.data_model.rowCount(),
                "double_click_and_F2_read_only": True,
                "no_update_worker_or_error_dialog": True,
                "data_unchanged": True,
                "duration_ms": round((time.monotonic() - started) * 1000, 2),
            })
        report["status"] = "passed"
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        tab.cleanup()
        tab.close()
        tab.deleteLater()
        app.processEvents()
        ConnectionManager.close_all_connections()
        with observer.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS `{details}`")
            cursor.execute(f"DROP TABLE IF EXISTS `{parents}`")
            cursor.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema=%s AND table_name IN (%s,%s)",
                (ACCEPTED_DATABASE, parents, details),
            )
            report["temporary_tables_remaining"] = cursor.fetchone()[0]
        observer.close()
        report["connections_file_unchanged"] = _sha256(PUBLISHED_CONNECTIONS) == config_hash
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for item in checks:
        print(f"[PASSED] {item['name']}: read-only, no UPDATE/error, data unchanged")
    print(f"status={report['status']} count={len(checks)} report={report_path}")
    print(f"tables_remaining={report['temporary_tables_remaining']} "
          f"connections_unchanged={report['connections_file_unchanged']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
