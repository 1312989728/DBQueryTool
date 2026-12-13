"""达梦（DM）方言与连接层的无头测试（不需要真实达梦库）。"""

import sys
import types
import unittest
from unittest.mock import patch

from core import connection_manager as cm
from core.connection_manager import ConnectionManager, TableDdlResult
from models.connection_config import ConnectionConfig


class FakeCursor:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []
        self.executions = []
        self.description = None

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
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True

    def commit(self):
        pass

    def rollback(self):
        pass


def _fake_dm_module(connect_impl):
    module = types.ModuleType("dmPython")
    module.connect = connect_impl
    module.paramstyle = "qmark"
    module.apilevel = "2.0"
    module.__version__ = "2.6.1"
    return module


class DmDialectSqlTests(unittest.TestCase):
    def test_schema_list_comes_from_sysobjects(self):
        sql = cm._sql_list_databases("dm")
        self.assertIn("SYSOBJECTS", sql)
        self.assertIn("TYPE$='SCH'", sql)

    def test_metadata_sql_uses_qmark_placeholders(self):
        for sql in (
            cm._sql_list_tables("dm"),
            cm._sql_list_views("dm"),
            cm._sql_table_columns("dm"),
            cm._sql_ddl_columns("dm"),
        ):
            self.assertIn("?", sql)
            self.assertNotIn(":1", sql)
            self.assertNotIn(":2", sql)

    def test_table_and_view_queries_filter_by_upper_owner(self):
        self.assertIn("ALL_TABLES", cm._sql_list_tables("dm"))
        self.assertIn("ALL_VIEWS", cm._sql_list_views("dm"))
        self.assertEqual(cm._params_list_tables("dm", "dmhr"), ("DMHR",))
        self.assertEqual(cm._params_list_views("dm", "dmhr"), ("DMHR",))

    def test_table_columns_join_comment_table(self):
        sql = cm._sql_table_columns("dm")
        self.assertIn("ALL_TAB_COLUMNS", sql)
        # 现场实测 ALL_COL_COMMENTS 在 DM 8.1.5.60 上是空视图，改用系统表
        self.assertIn("SYSCOLUMNCOMMENTS", sql)
        self.assertNotIn("ALL_COL_COMMENTS", sql)
        self.assertEqual(
            cm._params_table_columns("dm", "dmhr", "employee"),
            ("DMHR", "EMPLOYEE"),
        )

    def test_table_columns_fallback_drops_comment_join(self):
        sql = cm._sql_table_columns_no_comment("dm")
        self.assertIn("ALL_TAB_COLUMNS", sql)
        self.assertNotIn("SYSCOLUMNCOMMENTS", sql)
        self.assertEqual(
            cm._params_table_columns("dm", "dmhr", "employee"),
            ("DMHR", "EMPLOYEE"),
        )

    def test_ddl_columns_parameters_are_uppercased(self):
        self.assertEqual(
            cm._params_ddl_columns("dm", "dmhr", "employee"),
            ("DMHR", "EMPLOYEE"),
        )

    def test_select_star_uses_rownum_and_quoted_schema(self):
        sql = cm._sql_select_star("dm", "DMHR", "EMPLOYEE", 100)
        self.assertEqual(
            sql, 'SELECT * FROM "DMHR"."EMPLOYEE" WHERE ROWNUM <= 100'
        )
        self.assertNotIn("LIMIT", sql)

    def test_select_star_without_limit_has_no_rownum(self):
        sql = cm._sql_select_star("dm", "DMHR", "EMPLOYEE", None)
        self.assertEqual(sql, 'SELECT * FROM "DMHR"."EMPLOYEE"')

    def test_qualified_table_name_matches_oracle_style(self):
        self.assertEqual(
            cm._qualified_table_name("dm", "DMHR", "EMPLOYEE"),
            '"DMHR"."EMPLOYEE"',
        )


class DmDdlTests(unittest.TestCase):
    def test_native_dbms_metadata_is_used_first(self):
        cursor = FakeCursor(row=("CREATE TABLE EMPLOYEE (ID INT)",))
        config = ConnectionConfig(db_type="dm")
        with patch.object(
            ConnectionManager,
            "get_or_open_connection",
            return_value=FakeConnection(cursor),
        ):
            ok, result = ConnectionManager.get_table_ddl(
                config, "dmhr", "employee"
            )

        self.assertTrue(ok)
        self.assertIsInstance(result, TableDdlResult)
        self.assertEqual(result.source, "达梦 DBMS_METADATA.GET_DDL")
        self.assertEqual(result.status, "原生 DDL")
        self.assertTrue(result.ddl.endswith(";"))
        sql, params = cursor.executions[0]
        self.assertIn("DBMS_METADATA", sql)
        self.assertEqual(params, ("EMPLOYEE", "DMHR"))

    def test_falls_back_to_sp_tabledef_when_metadata_fails(self):
        cursor = FakeCursor(row=("CREATE TABLE EMPLOYEE (ID INT)",))
        config = ConnectionConfig(db_type="dm")
        original_execute = cursor.execute

        def execute(sql, params=None):
            if "DBMS_METADATA" in sql:
                raise RuntimeError("权限不足")
            return original_execute(sql, params)

        cursor.execute = execute
        with patch.object(
            ConnectionManager,
            "get_or_open_connection",
            return_value=FakeConnection(cursor),
        ):
            ok, result = ConnectionManager.get_table_ddl(
                config, "dmhr", "employee"
            )

        self.assertTrue(ok)
        self.assertEqual(result.source, "达梦 SP_TABLEDEF")
        self.assertEqual(result.status, "原生 DDL")

    def test_generates_fallback_ddl_when_native_paths_fail(self):
        cursor = FakeCursor(rows=[("ID", "NUMBER(10,0)", None, "N", 1, 1)])
        config = ConnectionConfig(db_type="dm")
        original_execute = cursor.execute

        def execute(sql, params=None):
            if "DBMS_METADATA" in sql or "SP_TABLEDEF" in sql:
                raise RuntimeError("no privilege")
            return original_execute(sql, params)

        cursor.execute = execute
        with patch.object(
            ConnectionManager,
            "get_or_open_connection",
            return_value=FakeConnection(cursor),
        ):
            ok, result = ConnectionManager.get_table_ddl(
                config, "dmhr", "employee"
            )

        self.assertTrue(ok)
        self.assertEqual(result.source, "达梦数据字典")
        self.assertTrue(result.status.startswith("原生 DDL 不可用"))
        self.assertIn('"ID" NUMBER(10,0) NOT NULL', result.ddl)
        self.assertIn('PRIMARY KEY ("ID")', result.ddl)


class DmConnectionTests(unittest.TestCase):
    def test_open_connection_passes_dm_parameters(self):
        captured = {}

        def connect(**kwargs):
            captured.update(kwargs)
            return "connection-sentinel"

        module = _fake_dm_module(connect)
        config = ConnectionConfig(
            db_type="dm", host="10.0.0.9", port=5236, user="SYSDBA"
        )
        with patch.dict(sys.modules, {"dmPython": module}):
            conn = cm._open_connection(config)

        self.assertEqual(conn, "connection-sentinel")
        self.assertEqual(captured["server"], "10.0.0.9")
        self.assertEqual(captured["port"], 5236)
        self.assertEqual(captured["user"], "SYSDBA")
        self.assertFalse(captured["autoCommit"])

    def test_test_connection_reports_version(self):
        cursor = FakeCursor(row=("DM Database Server 64 V8",))
        connect_calls = []

        def connect(**kwargs):
            connect_calls.append(kwargs)
            return FakeConnection(cursor)

        module = _fake_dm_module(connect)
        config = ConnectionConfig(db_type="dm", host="127.0.0.1", port=5236)
        with patch.dict(sys.modules, {"dmPython": module}):
            ok, message = ConnectionManager.test_connection(config)

        self.assertTrue(ok)
        self.assertIn("达梦 DM 连接成功", message)
        self.assertIn("V8", message)

    def test_driver_status_reports_missing_module(self):
        with patch.object(cm, "_import_dm_python", side_effect=RuntimeError("未安装")):
            available, info = ConnectionManager.get_dm_driver_status()
        self.assertFalse(available)
        self.assertIn("未安装", info)

    def test_driver_status_reports_ready(self):
        module = _fake_dm_module(lambda **_: None)
        with patch.dict(sys.modules, {"dmPython": module}):
            available, info = ConnectionManager.get_dm_driver_status()
        self.assertTrue(available)
        self.assertIn("2.6.1", info)

    def test_error_hints_for_dm_network_failure(self):
        config = ConnectionConfig(db_type="dm", host="10.1.1.1", port=5236)
        message = cm._format_connection_error(
            config, Exception("[CODE:-70028]创建SOCKET连接失败")
        )
        self.assertIn("网络连接", message)
        self.assertIn("5236", message)

    def test_error_hints_for_dm_encryption_module(self):
        config = ConnectionConfig(db_type="dm")
        message = cm._format_connection_error(
            config, Exception("[CODE:-70089]加密模块加载失败")
        )
        self.assertIn("加密模块", message)
        self.assertIn("dmssl", message)


if __name__ == "__main__":
    unittest.main()
