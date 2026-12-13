import unittest

from core.connection_manager import _select_database, _sql_list_databases
from models.connection_config import ConnectionConfig


class _Cursor:
    def __init__(self):
        self.executed = []

    def execute(self, sql):
        self.executed.append(sql)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _Connection:
    def __init__(self):
        self.cursor_instance = _Cursor()

    def cursor(self):
        return self.cursor_instance


class PostgreSQLMetadataTests(unittest.TestCase):
    def test_database_list_is_schemas_from_current_connection_database(self):
        sql = _sql_list_databases("postgresql")

        self.assertIn("information_schema.schemata", sql)
        self.assertIn("schema_name !~ '^pg_'", sql)
        self.assertNotIn("pg_database", sql)

    def test_empty_schema_selection_resets_search_path(self):
        connection = _Connection()
        config = ConnectionConfig(db_type="postgresql", database="orders_db")

        _select_database(connection, config, "")

        self.assertEqual(connection.cursor_instance.executed, ["RESET search_path"])

    def test_schema_identifier_is_quoted(self):
        connection = _Connection()
        config = ConnectionConfig(db_type="postgresql", database="orders_db")

        _select_database(connection, config, 'sales"archive')

        self.assertEqual(
            connection.cursor_instance.executed,
            ['SET search_path TO "sales""archive"'],
        )


if __name__ == "__main__":
    unittest.main()
