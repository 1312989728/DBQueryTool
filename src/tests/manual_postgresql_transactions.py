"""Run with python -m tests.manual_postgresql_transactions PATH_TO_POSTGRES_BIN."""

import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import psycopg2
from PySide6.QtWidgets import QApplication

from core.connection_manager import ConnectionManager, LOCK_WAIT_SECONDS, QUERY_CANCELLED_MESSAGE
from core.crypto_utils import encrypt_password
from models.connection_config import ConnectionConfig
from ui.query_tab import QueryTab


@contextmanager
def temporary_server(binaries):
    with tempfile.TemporaryDirectory(prefix="dbqt-check-") as directory:
        root = Path(directory)
        cluster = root / "cluster"
        password = secrets.token_hex(24)
        password_file = root / "init.pw"
        password_file.write_text(password, encoding="ascii")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        subprocess.run([
            binaries / "initdb", "-D", cluster, "--no-locale", "-E", "UTF8", "-U", "dbqt",
            "--auth=scram-sha-256", f"--pwfile={password_file}",
        ], check=True)
        password_file.unlink()
        control = [binaries / "pg_ctl", "-D", cluster, "-w"]
        subprocess.run(control + [
            "-l", root / "server.log", "-o", f"-h 127.0.0.1 -p {port} -c statement_timeout=15000", "start"
        ], check=True)
        try:
            config = ConnectionConfig(
                id="isolated-pg", db_type="postgresql", host="127.0.0.1", port=port,
                user="dbqt", database="postgres", encrypted_password=encrypt_password(password),
            )
            observer = psycopg2.connect(
                host=config.host, port=port, user=config.user, dbname="postgres", password=password,
            )
            try:
                yield config, observer
            finally:
                observer.close()
                ConnectionManager.close_connection(config.id)
        finally:
            subprocess.run(control + ["-m", "fast", "stop"], check=True)


class TransactionChecks(unittest.TestCase):
    def setUp(self):
        self.observer.rollback()
        self.cursor = self.observer.cursor()
        self.addCleanup(self.cursor.close)
        self.cursor.execute("CREATE TABLE users (id int PRIMARY KEY, name text)")
        self.cursor.execute("INSERT INTO users VALUES (7, 'old'), (8, 'other')")
        self.observer.commit()
        self.addCleanup(self.remove_test_table)

    def remove_test_table(self):
        self.observer.rollback()
        self.cursor.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE NOWAIT")
        self.cursor.execute("DROP TABLE users")
        self.observer.commit()

    def check_rows(self, expected="old"):
        self.cursor.execute("SELECT * FROM users ORDER BY id FOR UPDATE NOWAIT")
        self.assertEqual(self.cursor.fetchall(), [(7, expected), (8, "other")])
        self.observer.rollback()

    def test_preview_edit(self):
        tab = QueryTab(self.config.id, "public")
        try:
            tab.set_config_getter({self.config.id: self.config}.get)
            tab.populate_connections([(self.config.id, "Local", self.config)])
            tab.load_table_preview(self.config, "public", "users")
            self.assertTrue(tab._databases_worker.wait(10000))
            self.assertTrue(tab._preview_worker.wait(10000))
            self.app.processEvents()
            self.assertEqual(tab.env_db_combo.currentData(), "public")
            row = next(index for index, values in enumerate(tab._result_rows) if values[0] == 7)
            for value in ("first", "second"):
                self.assertTrue(tab.data_model.setData(tab.data_model.index(row, 1), value))
                self.assertTrue(tab._cell_update_worker.wait(10000))
                self.app.processEvents()
                self.check_rows(value)
            tab.env_db_combo.setCurrentIndex(0)
            self.assertFalse(tab.data_model.setData(tab.data_model.index(row, 1), "wrong"))
            self.check_rows("second")
        finally:
            tab.cleanup()
            tab.deleteLater()
            self.app.processEvents()

    def update(self):
        return ConnectionManager.update_table_cell(
            self.config, "public", "users", "name", "changed", ["id"], [7],
            expected_old_value="old", table_schema="public",
        )

    def test_concurrent_edit(self):
        self.cursor.execute("UPDATE users SET name='external' WHERE id=7")
        self.observer.commit()
        ok, message = self.update()
        self.assertFalse(ok)
        self.assertIn("已回滚", message)
        self.check_rows("external")

    def test_lock_wait(self):
        self.cursor.execute("SELECT * FROM users WHERE id=7 FOR UPDATE")
        started = time.monotonic()
        ok, message = self.update()
        elapsed = time.monotonic() - started
        self.assertFalse(ok)
        self.assertIn("lock timeout", message)
        self.assertLess(elapsed, LOCK_WAIT_SECONDS + 3)
        print(f"Lock wait {elapsed:.3f}s", flush=True)
        self.observer.rollback()
        self.check_rows()

    def test_shorter_server_timeout(self):
        self.cursor.execute("ALTER ROLE dbqt SET lock_timeout = '300ms'")
        self.observer.commit()
        ConnectionManager.close_connection(self.config.id)
        try:
            ok, result = ConnectionManager.execute_query(self.config, "public", "SHOW lock_timeout")
            self.assertTrue(ok, result)
            self.assertEqual(result.rows, [["300ms"]])
        finally:
            self.cursor.execute("ALTER ROLE dbqt RESET lock_timeout")
            self.observer.commit()
            ConnectionManager.close_connection(self.config.id)

    def test_script_failure(self):
        ok, message = ConnectionManager.execute_query(
            self.config, "public", "UPDATE users SET name='changed' WHERE id=7; SELECT 1/0"
        )
        self.assertFalse(ok)
        self.assertIn("已回滚", message)
        self.check_rows()

    def test_cancel_before_commit(self):
        cancel = threading.Event()
        ok, message = ConnectionManager.execute_query(
            self.config, "public", "UPDATE users SET name='changed' WHERE id=7 RETURNING id",
            row_callback=lambda rows: cancel.set(), cancel_event=cancel,
        )
        self.assertFalse(ok)
        self.assertEqual(message, QUERY_CANCELLED_MESSAGE)
        self.check_rows()

    def test_cancel_while_blocked_releases_previous_write(self):
        self.cursor.execute("SELECT * FROM users WHERE id=8 FOR UPDATE")
        ready = threading.Event()
        cancel = threading.Event()
        sessions = []

        def publish(connection):
            sessions.append(connection)
            ready.set()

        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(
                ConnectionManager.execute_query, self.config, "public",
                "UPDATE users SET name='first' WHERE id=7; UPDATE users SET name='second' WHERE id=8",
                connection_callback=publish, cancel_event=cancel,
            )
            self.assertTrue(ready.wait(5))
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                self.cursor.execute(
                    "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))",
                    (sessions[0].get_backend_pid(),),
                )
                if self.cursor.fetchone()[0]:
                    break
                time.sleep(0.02)
            else:
                self.fail("Expected a blocked second update")
            cancel.set()
            sessions[0].cancel()
            self.assertEqual(result.result(timeout=3), (False, QUERY_CANCELLED_MESSAGE))
            self.check_rows()

    def test_data_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "users.dump"
            options = [
                "-h", self.config.host, "-p", str(self.config.port), "-U", self.config.user,
                "-d", self.config.database, "--no-password",
            ]
            environment = dict(os.environ, PGPASSWORD=self.observer.info.password)
            subprocess.run([
                self.binaries / "pg_dump", *options, "-Fc", "-t", "public.users", "-f", archive,
            ], check=True, env=environment, timeout=20)
            self.cursor.execute("DROP TABLE users")
            self.observer.commit()
            subprocess.run([
                self.binaries / "pg_restore", *options, "--single-transaction", archive,
            ], check=True, env=environment, timeout=20)
            self.check_rows()


if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    TransactionChecks.app = QApplication([])
    TransactionChecks.binaries = Path(sys.argv[1]).resolve()
    with temporary_server(TransactionChecks.binaries) as server:
        TransactionChecks.config, TransactionChecks.observer = server
        unittest.main(argv=[sys.argv[0]], verbosity=2)
