import threading
import unittest
from unittest.mock import patch

import psycopg2

from core.connection_manager import ConnectionManager
from models.connection_config import ConnectionConfig


class _Cursor:
    rowcount = -1

    def __init__(self, connection, name):
        self.connection = connection
        self.name = name
        self.description = None
        self.position = 0
        self.closed = False
        self.fetch_sizes = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.closed = True

    def execute(self, sql):
        if self.connection.error:
            raise RuntimeError(self.connection.error)
        if self.name is None:
            self.description = [("id",)]

    def fetchmany(self, size):
        self.fetch_sizes.append(size)
        self.description = [("id",)]
        if size == 0 or self.position >= len(self.connection.rows):
            return []
        batch = self.connection.rows[self.position:self.position + size]
        self.position += len(batch)
        return batch


class _Connection(psycopg2.extensions.connection):
    def __init__(self):
        self.rows = [(index,) for index in range(600)]
        self.error = None
        self.opened = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self, *args, **kwargs):
        cursor = _Cursor(self, kwargs.get("name"))
        self.opened.append((cursor, kwargs))
        return cursor

    def commit(self):
        if any(not cursor.closed for cursor, _options in self.opened):
            raise RuntimeError("cursor must close before commit")
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class PostgreSQLStreamingTests(unittest.TestCase):
    def setUp(self):
        self.connection = _Connection()
        self.config = ConnectionConfig(id="pg-stream", db_type="postgresql")

    def _execute(self, sql="SELECT * FROM users", **kwargs):
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=self.connection,
        ), patch("core.connection_manager._select_database"):
            return ConnectionManager.execute_query(self.config, "public", sql, **kwargs)

    def test_select_streams_all_rows_and_initializes_description_without_losing_first_row(self):
        rows = []
        ok, result = self._execute(row_callback=rows.extend)
        self.assertTrue(ok, result)
        self.assertEqual(rows, [[index] for index in range(600)])
        self.assertEqual(result.columns, ["id"])
        self.assertEqual(result.total_count, 600)
        cursor, options = self.connection.opened[0]
        self.assertTrue(cursor.name.startswith("dbqt_"))
        self.assertEqual(options["withhold"], False)
        self.assertEqual(options["scrollable"], False)
        self.assertEqual(cursor.fetch_sizes, [256, 256, 256, 256])
        self.assertEqual(self.connection.commits, 1)

    def test_empty_select_still_has_columns_and_result_set(self):
        self.connection.rows = []
        ok, result = self._execute(row_callback=lambda _rows: None)
        self.assertTrue(ok, result)
        self.assertEqual(result.columns, ["id"])
        self.assertTrue(result.has_result_set)
        self.assertEqual(result.total_count, 0)

    def test_non_select_and_script_queries_use_ordinary_cursor(self):
        for sql in (
            "UPDATE users SET active=1 WHERE id=7",
            "SELECT * INTO users_backup FROM users",
            "SELECT 1; SELECT 2",
            "WITH selected AS (SELECT * FROM users) SELECT * FROM selected",
        ):
            with self.subTest(sql=sql):
                self.connection.opened.clear()
                ok, result = self._execute(sql, row_callback=lambda _rows: None)
                self.assertTrue(ok, result)
                self.assertIsNone(self.connection.opened[0][0].name)

    def test_cancel_closes_cursor_and_rolls_back(self):
        cancel = threading.Event()
        ok, message = self._execute(row_callback=lambda _rows: cancel.set(), cancel_event=cancel)
        self.assertFalse(ok)
        self.assertEqual(message, "查询已取消")
        self.assertTrue(self.connection.opened[0][0].closed)
        self.assertEqual(self.connection.rollbacks, 1)
        self.assertEqual(self.connection.commits, 0)

    def test_declare_failure_rolls_back_without_retrying_statement(self):
        self.connection.error = "permission denied"
        ok, message = self._execute(row_callback=lambda _rows: None)
        self.assertFalse(ok)
        self.assertIn("permission denied", message)
        self.assertEqual(len(self.connection.opened), 1)
        self.assertEqual(self.connection.rollbacks, 1)

    def test_result_sink_failure_closes_cursor_and_preserves_error(self):
        def fail(_rows):
            raise OSError("result storage full")

        ok, message = self._execute(row_callback=fail)
        self.assertFalse(ok)
        self.assertIn("result storage full", message)
        self.assertTrue(self.connection.opened[0][0].closed)
        self.assertEqual(self.connection.rollbacks, 1)
        self.assertEqual(self.connection.commits, 0)

    def test_fetch_failure_in_first_batch_is_reported_and_rolled_back(self):
        with patch.object(_Cursor, "fetchmany", side_effect=RuntimeError("fetch failed")):
            ok, message = self._execute(row_callback=lambda _rows: None)
        self.assertFalse(ok)
        self.assertIn("fetch failed", message)
        self.assertTrue(self.connection.opened[0][0].closed)
        self.assertEqual(self.connection.rollbacks, 1)

    def test_collection_without_streaming_callback_keeps_ordinary_cursor(self):
        ok, result = self._execute()
        self.assertTrue(ok, result)
        self.assertIsNone(self.connection.opened[0][0].name)
        self.assertEqual(len(result.rows), 600)


if __name__ == "__main__":
    unittest.main()
