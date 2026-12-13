import unittest
from unittest.mock import patch

from core.connection_manager import (
    ConnectionManager,
    TableDdlResult,
    _build_generated_table_ddl,
    _qualified_table_name,
    _select_database,
    _sql_select_star,
)
from models.connection_config import ConnectionConfig


class FakeCursor:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []
        self.executions = []

    def execute(self, sql, params=None):
        self.executions.append((sql, params))

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor


class DdlTests(unittest.TestCase):
    def test_generated_ddl_includes_default_nullability_and_composite_primary_key(self):
        ddl = _build_generated_table_ddl("postgresql", "app", "orders", [
            {"name": "id", "type": "integer", "default": "nextval('orders_id_seq')",
             "nullable": False, "ordinal": 1, "primary_key": True},
            {"name": "revision", "type": "integer", "default": "0",
             "nullable": False, "ordinal": 2, "primary_key": True},
            {"name": "note", "type": "text", "default": None,
             "nullable": True, "ordinal": 3, "primary_key": False},
        ])

        self.assertIn('CREATE TABLE "app"."orders" (', ddl)
        self.assertIn('"id" integer DEFAULT nextval(\'orders_id_seq\') NOT NULL', ddl)
        self.assertIn('"revision" integer DEFAULT 0 NOT NULL', ddl)
        self.assertIn('"note" text', ddl)
        self.assertIn('PRIMARY KEY ("id", "revision")', ddl)
        self.assertTrue(ddl.endswith(");"))

    def test_qualified_sqlserver_table_uses_database_and_dbo_schema(self):
        self.assertEqual(
            _qualified_table_name("sqlserver", "Sales", "Order"),
            "[Sales].dbo.[Order]",
        )

    def test_select_star_escapes_special_database_identifier_characters(self):
        self.assertEqual(
            _sql_select_star("sqlserver", "Odd]Db", "Orders", None),
            "SELECT * FROM [Odd]]Db].dbo.[Orders]",
        )
        self.assertEqual(
            _sql_select_star("oracle", 'Odd"Owner', "Orders", None),
            'SELECT * FROM "Odd""Owner"."Orders"',
        )

    def test_select_database_escapes_mysql_identifier_delimiter(self):
        cursor = FakeCursor()
        connection = FakeConnection(cursor)
        config = ConnectionConfig(db_type="mysql")

        _select_database(connection, config, "Odd`Db")

        self.assertEqual(cursor.executions, [("USE `Odd``Db`", None)])

    def test_mysql_ddl_returns_native_source_and_single_terminator(self):
        cursor = FakeCursor(row=("orders", "CREATE TABLE `orders` (`id` int)"))
        config = ConnectionConfig(db_type="mysql")
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=FakeConnection(cursor)
        ):
            ok, result = ConnectionManager.get_table_ddl(config, "app", "orders")

        self.assertTrue(ok)
        self.assertIsInstance(result, TableDdlResult)
        self.assertEqual(result.source, "MySQL SHOW CREATE TABLE")
        self.assertEqual(result.status, "原生 DDL")
        self.assertEqual(result.ddl, "CREATE TABLE `orders` (`id` int);")
        self.assertEqual("SHOW CREATE TABLE `app`.`orders`", cursor.executions[-1][0])

    def test_oracle_metadata_failure_returns_explicit_generated_fallback(self):
        cursor = FakeCursor(rows=[("ID", "NUMBER(10,0)", None, "N", 1, 1)])
        config = ConnectionConfig(db_type="oracle")
        original_execute = cursor.execute

        def execute(sql, params=None):
            if "DBMS_METADATA" in sql:
                raise RuntimeError("ORA-31603")
            return original_execute(sql, params)

        cursor.execute = execute
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=FakeConnection(cursor)
        ):
            ok, result = ConnectionManager.get_table_ddl(config, "APP", "ORDERS")

        self.assertTrue(ok)
        self.assertEqual(result.source, "Oracle 数据字典")
        self.assertTrue(result.status.startswith("DBMS_METADATA 不可用，已生成回退 DDL"))
        self.assertIn('"ID" NUMBER(10,0) NOT NULL', result.ddl)
        self.assertIn('PRIMARY KEY ("ID")', result.ddl)


if __name__ == "__main__":
    unittest.main()
