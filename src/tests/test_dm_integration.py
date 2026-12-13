"""用模拟的 dmPython 驱动跑通达梦全链路。

没有真实 DM8 实例时，这组用例守住的是「驱动契约 + 方言逻辑」：
参数占位符必须是 qmark、字典 SQL 必须按 OWNER 过滤、DDL 三级回退、
CLOB 必须摊平成文本、脚本必须走单事务并给出隐式提交提示。
"""

import unittest
from unittest.mock import patch

import core.connection_manager as connection_manager
from core.connection_manager import (
    ConnectionManager,
    _binary_lob_columns,
    _coerce_row_values,
    _dm_connect,
    _format_connection_error,
)
from config.app_settings import CONNECTION_TIMEOUT
from models.connection_config import ConnectionConfig

SCHEMA = "DJTEST"
TABLE = "UNIT_OF_MEASURE_DEFINITION"


class FakeError(Exception):
    pass


class FakeLob:
    """模拟 dmPython.Lob：只能读一次，离开游标即失效。"""

    def __init__(self, text):
        self._text = text
        self._consumed = False

    def read(self):
        if self._consumed:
            return None
        self._consumed = True
        return self._text


class FakeCursor:
    def __init__(self, connection):
        self._connection = connection
        self.description = None
        self.rowcount = -1
        self._rows = []
        self._index = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass

    def execute(self, sql, params=None):
        self._connection.executed.append((sql, params))
        rows, description, rowcount = self._connection.route(sql)
        self._rows = list(rows)
        self._index = 0
        self.description = description
        self.rowcount = rowcount

    def fetchone(self):
        if self._index >= len(self._rows):
            return None
        row = self._rows[self._index]
        self._index += 1
        return row

    def fetchall(self):
        rest = self._rows[self._index:]
        self._index = len(self._rows)
        return rest

    def fetchmany(self, size=1):
        chunk = self._rows[self._index:self._index + size]
        self._index += len(chunk)
        return chunk


class FakeConnection:
    """按 SQL 特征返回达梦风格的元数据，并记录实际下发的语句。"""

    def __init__(self, ddl_mode="native", fail_on=None, current_schema="SYSDBA"):
        self.executed = []
        self.commits = 0
        self.rollbacks = 0
        self.ddl_mode = ddl_mode
        self.fail_on = fail_on
        # dmPython.Connection 暴露 current_schema，用于“默认模式留空”回退
        self.current_schema = current_schema
        self._statement_no = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass

    def route(self, sql):
        upper = sql.upper()
        if self.fail_on and self.fail_on.upper() in upper:
            self._statement_no += 1
            raise FakeError("[CODE:-2007] 第 %d 条语法分析出错" % self._statement_no)

        if "SYSOBJECTS" in upper:
            return ([("SYSDBA",), (SCHEMA,)], [("NAME",)], -1)
        if "DBMS_METADATA.GET_DDL" in upper:
            if self.ddl_mode == "native":
                ddl = 'CREATE TABLE "{0}"."{1}" (\n  "ID" BIGINT NOT NULL\n)'.format(
                    SCHEMA, TABLE
                )
                return ([(FakeLob(ddl),)], [("DDL",)], -1)
            raise FakeError("[CODE:-2007] 语法分析出错")
        if "SP_TABLEDEF" in upper:
            if self.ddl_mode == "sp":
                ddl = 'CREATE TABLE "{0}"."{1}" ("ID" BIGINT)'.format(SCHEMA, TABLE)
                return ([(FakeLob(ddl),)], [("DDL",)], -1)
            raise FakeError("[CODE:-2106] 无效的表或视图名")
        if "FROM ALL_TABLES" in upper:
            return ([(TABLE,)], [("TABLE_NAME",)], -1)
        if "FROM ALL_VIEWS" in upper:
            return ([("V_UNIT",)], [("VIEW_NAME",)], -1)
        if "SYSCOLUMNCOMMENTS" in upper:
            return (
                [("ID", "BIGINT", "主键id"), ("UNIT_NAME", "VARCHAR", "单位名称")],
                [("COLUMN_NAME",), ("DATA_TYPE",), ("COMMENT$",)],
                -1,
            )
        if "ALL_TAB_COLUMNS C LEFT JOIN (SELECT ACC.OWNER" in upper:
            return (
                [
                    ("ID", "BIGINT", None, "N", 1, 1),
                    ("UNIT_NAME", "VARCHAR(50)", None, "N", 2, 0),
                ],
                [
                    ("COLUMN_NAME",), ("DATA_TYPE",), ("DATA_DEFAULT",),
                    ("NULLABLE",), ("COLUMN_ID",), ("IS_PK",),
                ],
                -1,
            )
        if "FROM ALL_TAB_COLUMNS WHERE OWNER" in upper:
            # 无注释的降级查询
            return (
                [("ID", "BIGINT", ""), ("UNIT_NAME", "VARCHAR", "")],
                [("COLUMN_NAME",), ("DATA_TYPE",), ("C",)],
                -1,
            )
        if "ROWNUM" in upper:
            return (
                [(1, FakeLob("计量单位定义表")), (2, None)],
                [("ID",), ("REMARK",)],
                -1,
            )
        return ([(1,)], [("1",)], -1)


class DmIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.config = ConnectionConfig(id="dm-it", db_type="dm")

    def _run(self, connection, method, *args, **kwargs):
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=connection
        ), patch("core.connection_manager._select_database"):
            return getattr(ConnectionManager, method)(self.config, *args, **kwargs)

    # ---------- 元数据 ----------
    def test_list_databases_reads_schema_objects(self):
        connection = FakeConnection()
        ok, names = self._run(connection, "list_databases")
        self.assertTrue(ok, names)
        self.assertEqual(names, ["DJTEST", "SYSDBA"])
        self.assertIn("SYSOBJECTS", connection.executed[0][0])
        self.assertIn("TYPE$='SCH'", connection.executed[0][0])

    def test_list_tables_uses_qmark_and_uppercase_owner(self):
        connection = FakeConnection()
        ok, names = self._run(connection, "list_tables", "djtest")
        self.assertTrue(ok, names)
        self.assertEqual(names, [TABLE])
        sql, params = connection.executed[0]
        self.assertIn("?", sql)
        self.assertNotIn(":1", sql)
        self.assertEqual(params, ("DJTEST",))

    def test_list_views_uses_qmark(self):
        connection = FakeConnection()
        ok, names = self._run(connection, "list_views", SCHEMA)
        self.assertTrue(ok, names)
        sql, params = connection.executed[0]
        self.assertIn("ALL_VIEWS", sql)
        self.assertEqual(params, (SCHEMA,))

    def test_table_columns_include_comment(self):
        connection = FakeConnection()
        ok, columns = self._run(connection, "get_table_columns", SCHEMA, TABLE)
        self.assertTrue(ok, columns)
        self.assertEqual(columns[0], {"name": "ID", "type": "BIGINT", "comment": "主键id"})

    def test_table_columns_fall_back_when_comment_table_unreadable(self):
        """注释系统表不可读时，至少要把字段名和类型带出来。"""
        connection = FakeConnection(fail_on="SYSCOLUMNCOMMENTS")
        ok, columns = self._run(connection, "get_table_columns", SCHEMA, TABLE)
        self.assertTrue(ok, columns)
        self.assertEqual([c["name"] for c in columns], ["ID", "UNIT_NAME"])
        # 降级后可读性不受影响，只是没有注释
        self.assertEqual([c["comment"] for c in columns], ["", ""])

    # ---------- 默认模式留空 ----------
    def test_empty_schema_falls_back_to_current_schema(self):
        connection = FakeConnection(current_schema="SYSDBA")
        ok, names = self._run(connection, "list_tables", "")
        self.assertTrue(ok, names)
        sql, params = connection.executed[0]
        self.assertEqual(params, ("SYSDBA",))
        self.assertEqual(names, [TABLE])

    def test_empty_schema_falls_back_for_views_too(self):
        connection = FakeConnection(current_schema="sysdba")
        ok, _names = self._run(connection, "list_views", "  ")
        self.assertTrue(ok)
        self.assertEqual(connection.executed[0][1], ("SYSDBA",))

    def test_missing_current_schema_keeps_empty_owner(self):
        connection = FakeConnection(current_schema="")
        ok, names = self._run(connection, "list_tables", "")
        self.assertTrue(ok)
        self.assertEqual(connection.executed[0][1], ("",))
        self.assertEqual(names, [TABLE])
    def test_explicit_schema_is_never_overridden(self):
        connection = FakeConnection(current_schema="SYSDBA")
        self._run(connection, "list_tables", SCHEMA)
        self.assertEqual(connection.executed[0][1], (SCHEMA,))

    # ---------- DDL 三级回退 ----------
    def test_native_dbms_metadata_is_preferred(self):
        connection = FakeConnection(ddl_mode="native")
        ok, result = self._run(connection, "get_table_ddl", SCHEMA, TABLE)
        self.assertTrue(ok, result)
        self.assertEqual(result.status, "原生 DDL")
        self.assertIn("DBMS_METADATA", result.source)
        self.assertTrue(result.ddl.rstrip().endswith(";"))
        self.assertEqual(connection.executed[0][1], (TABLE, SCHEMA))

    def test_sp_tabledef_used_when_metadata_fails(self):
        connection = FakeConnection(ddl_mode="sp")
        ok, result = self._run(connection, "get_table_ddl", SCHEMA, TABLE)
        self.assertTrue(ok, result)
        self.assertIn("SP_TABLEDEF", result.source)
        self.assertTrue(result.ddl.rstrip().endswith(";"))

    def test_generated_ddl_is_last_resort(self):
        connection = FakeConnection(ddl_mode="none")
        ok, result = self._run(connection, "get_table_ddl", SCHEMA, TABLE)
        self.assertTrue(ok, result)
        self.assertEqual(result.source, "达梦数据字典")
        self.assertIn("回退", result.status)
        self.assertIn("CREATE TABLE", result.ddl)
        self.assertIn("NOT NULL", result.ddl)
        self.assertIn("PRIMARY KEY (", result.ddl)
        self.assertIn("BIGINT", result.ddl)

    def test_generated_ddl_keeps_default_and_nullability(self):
        connection = FakeConnection(ddl_mode="none")
        ok, result = self._run(connection, "get_table_ddl", SCHEMA, TABLE)
        self.assertTrue(ok, result)
        self.assertIn('"ID" BIGINT', result.ddl)
        self.assertIn('"UNIT_NAME" VARCHAR(50)', result.ddl)

    # ---------- 预览与 CLOB ----------
    def test_preview_uses_rownum_and_quoted_schema(self):
        connection = FakeConnection()
        ok, (columns, rows) = self._run(
            connection, "query_table_preview", SCHEMA, TABLE, 10
        )
        self.assertTrue(ok)
        self.assertEqual(columns, ["ID", "REMARK"])
        sql = connection.executed[0][0]
        self.assertIn("ROWNUM <= 10", sql)
        self.assertIn('"%s"' % SCHEMA, sql)
        self.assertNotIn("LIMIT", sql)

    def test_preview_flattens_lob_values(self):
        connection = FakeConnection()
        ok, (_, rows) = self._run(
            connection, "query_table_preview", SCHEMA, TABLE, 10
        )
        self.assertTrue(ok)
        self.assertEqual(rows[0], [1, "计量单位定义表"])
        self.assertIsNone(rows[1][1])

    def test_preview_preserves_blob_bytes_using_column_type(self):
        class BinaryPreviewConnection(FakeConnection):
            def route(self, sql):
                if "ROWNUM" in sql.upper():
                    return (
                        [(1, FakeLob(b"\x00\xff\x80"))],
                        [("ID", "NUMBER"), ("PAYLOAD", "DB_TYPE_BLOB")],
                        -1,
                    )
                return super().route(sql)

        ok, (_, rows) = self._run(
            BinaryPreviewConnection(), "query_table_preview", SCHEMA, TABLE, 10
        )

        self.assertTrue(ok)
        self.assertEqual(rows, [[1, b"\x00\xff\x80"]])

    def test_streamed_query_preserves_blob_bytes_using_column_type(self):
        class BinaryQueryConnection(FakeConnection):
            def route(self, sql):
                if sql.strip().upper().startswith("SELECT"):
                    return (
                        [(1, FakeLob(b"\x00\xff\x80"))],
                        [("ID", "NUMBER"), ("PAYLOAD", "DB_TYPE_BLOB")],
                        -1,
                    )
                return super().route(sql)

        captured = []
        ok, result = self._run(
            BinaryQueryConnection(),
            "execute_query",
            SCHEMA,
            "SELECT ID, PAYLOAD FROM T",
            row_callback=captured.extend,
        )

        self.assertTrue(ok, result)
        self.assertEqual(captured, [[1, b"\x00\xff\x80"]])
        self.assertEqual(result.total_count, 1)

    def test_coerce_row_values_keeps_scalars_and_bytes(self):
        self.assertEqual(_coerce_row_values((1, "a", None, b"x")), [1, "a", None, b"x"])

    def test_coerce_row_values_decodes_byte_lob(self):
        class ByteLob:
            def read(self):
                return "中文".encode("utf-8")

        self.assertEqual(_coerce_row_values((ByteLob(),)), ["中文"])

    def test_coerce_row_values_preserves_binary_lob_bytes(self):
        class ByteLob:
            def read(self):
                return b"\x00\xff\x80"

        binary_columns = _binary_lob_columns([("PAYLOAD", "DB_TYPE_BLOB")])

        self.assertEqual(
            _coerce_row_values((ByteLob(),), binary_columns),
            [b"\x00\xff\x80"],
        )

    def test_coerce_row_values_decodes_byte_clob_when_type_is_known(self):
        class ByteLob:
            def read(self):
                return "中文".encode("utf-8")

        text_columns = _binary_lob_columns([("REMARK", "DB_TYPE_CLOB")])

        self.assertEqual(_coerce_row_values((ByteLob(),), text_columns), ["中文"])

    # ---------- 事务与脚本 ----------
    def test_script_runs_in_single_transaction(self):
        connection = FakeConnection()
        ok, result = self._run(
            connection,
            "execute_query",
            SCHEMA,
            'CREATE TABLE "DJTEST"."T" ("ID" BIGINT);\n'
            'COMMENT ON TABLE "DJTEST"."T" IS \'表\';',
        )
        self.assertTrue(ok, result)
        self.assertEqual(result.statement_count, 2)
        self.assertTrue(result.committed)
        self.assertEqual((connection.commits, connection.rollbacks), (1, 0))
        self.assertEqual(len(connection.executed), 2)

    def test_script_failure_on_dm_warns_implicit_commit(self):
        connection = FakeConnection(fail_on="COMMENT ON TABLE")
        ok, message = self._run(
            connection,
            "execute_query",
            SCHEMA,
            'CREATE TABLE "DJTEST"."T" ("ID" BIGINT);\n'
            'COMMENT ON TABLE "DJTEST"."T" IS \'表\';\n'
            "SELECT 1",
        )
        self.assertFalse(ok)
        self.assertIn("第 2/3 条语句", message)
        self.assertIn("隐式提交", message)
        self.assertIn("达梦", message)
        self.assertEqual((connection.commits, connection.rollbacks), (0, 1))
        # 失败后的第三条不应执行
        self.assertEqual(len(connection.executed), 2)

    # ---------- 错误提示 ----------
    def test_network_error_mentions_port_and_firewall(self):
        message = _format_connection_error(
            self.config, FakeError("[CODE:-70028]创建SOCKET连接失败")
        )
        self.assertIn("5236", message)
        self.assertIn("防火墙", message)

    def test_encryption_module_error_mentions_driver_files(self):
        message = _format_connection_error(
            self.config, FakeError("[CODE:-70089]加密模块加载失败")
        )
        self.assertIn("dmssl", message)


class _RecordingDmModule:
    """记录 dmPython.connect 收到的关键字参数。"""

    def __init__(self, reject_extra_kwargs=False):
        self.calls = []
        self.reject_extra_kwargs = reject_extra_kwargs

    def connect(self, **kwargs):
        self.calls.append(kwargs)
        if self.reject_extra_kwargs and (
            "connection_timeout" in kwargs or "login_timeout" in kwargs
        ):
            raise TypeError(
                "'connection_timeout' is an invalid keyword argument for connect()"
            )
        return object()


class DmConnectTimeoutTests(unittest.TestCase):
    """达梦建链必须带登录超时，且单位是毫秒。"""

    def setUp(self):
        self.config = ConnectionConfig(id="dm-to", db_type="dm")
        self.config.host = "10.0.0.9"
        self.config.port = 5236

    def test_login_timeout_is_passed_in_milliseconds(self):
        module = _RecordingDmModule()
        _dm_connect(module, self.config, "secret")
        kwargs = module.calls[0]
        # 单位是毫秒：传 5 会掐断正常握手（实测 6 次挂 3 次）
        self.assertEqual(kwargs["login_timeout"], CONNECTION_TIMEOUT * 1000)
        self.assertGreater(kwargs["login_timeout"], 1000)
        # connection_timeout 实测是空操作，不应传入
        self.assertNotIn("connection_timeout", kwargs)
        self.assertEqual(kwargs["server"], "10.0.0.9")
        self.assertEqual(kwargs["port"], 5236)
        self.assertFalse(kwargs["autoCommit"])

    def test_old_driver_falls_back_without_timeout_kwargs(self):
        module = _RecordingDmModule(reject_extra_kwargs=True)
        conn = _dm_connect(module, self.config, "secret")
        self.assertIsNotNone(conn)
        self.assertEqual(len(module.calls), 2)
        fallback = module.calls[1]
        self.assertNotIn("login_timeout", fallback)
        self.assertNotIn("connection_timeout", fallback)
        # 回退时仍要保证基本参数正确
        self.assertEqual(fallback["server"], "10.0.0.9")
        self.assertEqual(fallback["user"], self.config.user)

    def test_unexpected_type_error_is_not_swallowed(self):
        class _BrokenModule:
            def connect(self, **kwargs):
                if "login_timeout" in kwargs:
                    raise TypeError("first")
                raise TypeError("二次失败也应抛出")

        with self.assertRaises(TypeError) as ctx:
            _dm_connect(_BrokenModule(), self.config, "secret")
        self.assertIn("二次失败", str(ctx.exception))


class DmSslDllDirTests(unittest.TestCase):
    """dmssl 目录的 DLL 搜索路径注册必须是幂等且不抛异常的。"""

    def setUp(self):
        self._saved = connection_manager._DM_SSL_DLL_HANDLE
        connection_manager._DM_SSL_DLL_HANDLE = None

    def tearDown(self):
        connection_manager._DM_SSL_DLL_HANDLE = self._saved

    def test_registration_is_idempotent(self):
        connection_manager._register_dm_ssl_dll_dir()
        first = connection_manager._DM_SSL_DLL_HANDLE
        connection_manager._register_dm_ssl_dll_dir()
        self.assertIs(connection_manager._DM_SSL_DLL_HANDLE, first)


if __name__ == "__main__":
    unittest.main()
