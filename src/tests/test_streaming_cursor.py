import threading
import unittest
from unittest.mock import patch

import pymysql

from core.connection_manager import ConnectionManager, _execution_cursor
from models.connection_config import ConnectionConfig


class _Cursor:
    description = [("id",)]

    def __init__(self, connection):
        self.connection = connection
        self.position = 0
        self.executed = []
        self.pending_rows_at_close = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.pending_rows_at_close = not self.connection.closed and self.position < 3

    def close(self):
        self.__exit__()

    def execute(self, sql):
        self.executed.append(sql)
        self.position = 0

    def fetchmany(self, size):
        if self.position == 3:
            return []
        self.position += 1
        return [(self.position,)]


class _Connection(pymysql.connections.Connection):
    def __init__(self):
        self.closed = False
        self.cursor_classes = []
        self.test_cursor = _Cursor(self)
        self.commits = 0
        self.rollbacks = 0

    def cursor(self, cursor=None):
        self.cursor_classes.append(cursor)
        return self.test_cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


class StreamingCursorTests(unittest.TestCase):
    def setUp(self):
        self.config = ConnectionConfig(id="streaming", db_type="mysql")
        self.connection = _Connection()

    def _execute(self, sql="SELECT * FROM users", **kwargs):
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=self.connection,
        ), patch("core.connection_manager._select_database"):
            return ConnectionManager.execute_query(self.config, "db", sql, **kwargs)

    def test_callback_query_uses_unbuffered_cursor_and_consumes_complete_result(self):
        rows = []
        ok, result = self._execute(row_callback=rows.extend)
        self.assertTrue(ok, result)
        self.assertEqual(self.connection.cursor_classes, [pymysql.cursors.SSCursor])
        self.assertEqual(rows, [[1], [2], [3]])
        self.assertEqual(result.total_count, 3)
        self.assertEqual(self.connection.commits, 1)
        self.assertFalse(self.connection.closed)
        self.assertFalse(self.connection.test_cursor.pending_rows_at_close)

    def test_callback_failure_closes_session_before_unbuffered_cursor_exit(self):
        def fail(_rows):
            raise OSError("disk full")

        ok, message = self._execute(row_callback=fail)
        self.assertFalse(ok)
        self.assertIn("disk full", message)
        self.assertTrue(self.connection.closed)
        self.assertIsNone(self.connection.test_cursor.pending_rows_at_close)
        self.assertEqual(self.connection.commits, 0)

    def test_cancellation_during_fetch_does_not_drain_remaining_result(self):
        cancel = threading.Event()
        ok, message = self._execute(row_callback=lambda _rows: cancel.set(), cancel_event=cancel)
        self.assertFalse(ok)
        self.assertEqual(message, "查询已取消")
        self.assertEqual(self.connection.test_cursor.position, 1)
        self.assertTrue(self.connection.closed)
        self.assertIsNone(self.connection.test_cursor.pending_rows_at_close)

    def test_intermediate_script_result_is_consumed_before_next_statement(self):
        rows = []
        ok, result = self._execute("SELECT * FROM users; SELECT * FROM teams", row_callback=rows.extend)
        self.assertTrue(ok, result)
        self.assertEqual(rows, [[1], [2], [3]])
        self.assertEqual(len(self.connection.test_cursor.executed), 2)

    def test_nonstreaming_queries_keep_default_cursor(self):
        ok, result = self._execute()
        self.assertTrue(ok, result)
        self.assertEqual(self.connection.cursor_classes, [None])

    def test_safe_executable_comment_reaches_driver_without_rewriting(self):
        sql = "/*!50000 SELECT id FROM users */"
        rows = []
        ok, result = self._execute(sql, row_callback=rows.extend)
        self.assertTrue(ok, result)
        self.assertEqual(self.connection.test_cursor.executed, [sql])
        self.assertEqual(result.statement_type, "SELECT")

    def test_destructive_executable_comment_never_opens_connection(self):
        with patch.object(ConnectionManager, "get_or_open_connection") as opener:
            ok, message = ConnectionManager.execute_query(
                self.config, "db", "/*! DROP TABLE users */"
            )
        self.assertFalse(ok)
        self.assertIn("已禁止", message)
        opener.assert_not_called()

    def test_mixed_version_delete_is_rejected_before_opening_connection(self):
        with patch.object(ConnectionManager, "get_or_open_connection") as opener:
            ok, message = ConnectionManager.execute_query(
                self.config, "db",
                "/*!50000 DELETE FROM users */ /*!80000 WHERE id=7 */",
            )
        self.assertFalse(ok)
        self.assertIn("WHERE", message)
        opener.assert_not_called()

    def test_other_dialects_keep_default_cursor(self):
        self.config.db_type = "oracle"
        with _execution_cursor(self.connection, self.config, True):
            pass
        self.assertEqual(self.connection.cursor_classes, [None])


if __name__ == "__main__":
    unittest.main()
