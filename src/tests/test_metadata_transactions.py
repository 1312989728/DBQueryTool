import unittest
from unittest.mock import patch

from core.connection_manager import ConnectionManager
from models.connection_config import ConnectionConfig


class _Cursor:
    description = [("name",)]

    def __init__(self, rows=None, error=None):
        self.rows = list(rows or [])
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        if self.error:
            raise self.error

    def fetchall(self):
        return self.rows


class _Connection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.rollbacks = 0

    def cursor(self):
        return self._cursor

    def rollback(self):
        self.rollbacks += 1


class MetadataTransactionTests(unittest.TestCase):
    def setUp(self):
        self.config = ConnectionConfig(id="metadata", db_type="mysql")

    def test_database_listing_ends_read_transaction(self):
        connection = _Connection(_Cursor(rows=[("db",)]))
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=connection
        ):
            ok, result = ConnectionManager.list_databases(self.config)

        self.assertTrue(ok)
        self.assertEqual(result, ["db"])
        self.assertEqual(connection.rollbacks, 1)

    def test_failed_metadata_read_rolls_back_aborted_transaction(self):
        connection = _Connection(_Cursor(error=RuntimeError("metadata failed")))
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=connection
        ):
            ok, _ = ConnectionManager.list_databases(self.config)

        self.assertFalse(ok)
        self.assertEqual(connection.rollbacks, 1)

    def test_table_preview_ends_read_transaction(self):
        cursor = _Cursor(rows=[(1,)])
        cursor.description = [("id",)]
        connection = _Connection(cursor)
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=connection
        ), patch("core.connection_manager._select_database"):
            ok, result = ConnectionManager.query_table_preview(
                self.config, "db", "users"
            )

        self.assertTrue(ok)
        self.assertEqual(result, (["id"], [[1]]))
        self.assertEqual(connection.rollbacks, 1)


if __name__ == "__main__":
    unittest.main()
