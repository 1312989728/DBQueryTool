import unittest
import threading
from unittest.mock import Mock, patch

from core.connection_manager import ConnectionManager, QueryExecutionResult
from models.connection_config import ConnectionConfig


class _Cursor:
    def __init__(self, description=None, batches=None, rowcount=-1, error=None):
        self.description = description
        self._batches = list(batches or [])
        self.rowcount = rowcount
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql):
        if self.error:
            raise self.error

    def fetchmany(self, size):
        return self._batches.pop(0) if self._batches else []


class _Connection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self._cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class _RecordingCursor(_Cursor):
    """记录每次 execute 收到的语句，便于校验脚本逐条执行。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.statements = []

    def execute(self, sql):
        if self.error:
            raise self.error
        self.statements.append(sql)


class _UpdateCursor(_Cursor):
    def __init__(self, rowcount=1, error=None):
        super().__init__(rowcount=rowcount, error=error)
        self.statements = []

    def execute(self, sql, params=()):
        self.statements.append((sql, params))
        if self.error:
            raise self.error


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.config = ConnectionConfig(id="test", db_type="mysql")

    def _execute_with(self, connection, sql, config=None, **kwargs):
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=connection
        ), patch("core.connection_manager._select_database"):
            return ConnectionManager.execute_query(
                config or self.config, "db", sql, **kwargs
            )

    def test_select_streams_every_row_and_commits(self):
        cursor = _Cursor(
            description=[("id",), ("name",)],
            batches=[[(1, "甲"), (2, "乙")], [(3, "丙")]],
        )
        connection = _Connection(cursor)
        received = []
        ok, result = self._execute_with(
            connection,
            "SELECT * FROM users",
            row_callback=lambda rows: received.extend(rows),
        )
        self.assertTrue(ok)
        self.assertIsInstance(result, QueryExecutionResult)
        self.assertEqual(result.total_count, 3)
        self.assertEqual(len(received), 3)
        self.assertEqual((connection.commits, connection.rollbacks), (1, 0))

    def test_dml_commits_and_returns_affected_rows(self):
        connection = _Connection(_Cursor(description=None, rowcount=4))
        ok, result = self._execute_with(
            connection, "UPDATE users SET enabled=1 WHERE team_id=7"
        )
        self.assertTrue(ok)
        self.assertEqual(result.affected_rows, 4)
        self.assertTrue(result.committed)
        self.assertEqual((connection.commits, connection.rollbacks), (1, 0))

    def test_driver_error_rolls_back(self):
        connection = _Connection(_Cursor(error=RuntimeError("driver failed")))
        ok, message = self._execute_with(connection, "SELECT * FROM users")
        self.assertFalse(ok)
        self.assertIn("事务已回滚", message)
        self.assertEqual((connection.commits, connection.rollbacks), (0, 1))

    def test_unsafe_sql_never_opens_connection(self):
        with patch.object(ConnectionManager, "get_or_open_connection") as opener:
            ok, _ = ConnectionManager.execute_query(
                self.config, "db", "DELETE FROM users"
            )
        self.assertFalse(ok)
        opener.assert_not_called()

    def test_pre_cancelled_query_rolls_back(self):
        connection = _Connection(_Cursor(description=[("id",)]))
        cancel_event = threading.Event()
        cancel_event.set()
        ok, message = self._execute_with(
            connection,
            "SELECT * FROM users",
            cancel_event=cancel_event,
        )
        self.assertFalse(ok)
        self.assertEqual(message, "查询已取消")
        self.assertEqual(connection.rollbacks, 1)

    def test_cancel_during_last_write_prevents_commit(self):
        cancel = threading.Event()
        cursor = _Cursor(rowcount=1)
        cursor.execute = Mock(side_effect=lambda sql: cancel.set())
        connection = _Connection(cursor)
        ok, message = self._execute_with(
            connection, "UPDATE users SET enabled=1 WHERE id=7", cancel_event=cancel
        )
        self.assertFalse(ok)
        self.assertEqual(message, "查询已取消")
        self.assertEqual((connection.commits, connection.rollbacks), (0, 1))

    def test_commit_acknowledgement_loss_does_not_claim_rollback_or_cancel(self):
        for cell_edit in (False, True):
            with self.subTest(cell_edit=cell_edit):
                cancel = threading.Event()
                connection = _Connection(_UpdateCursor())
                connection.close = Mock()

                def lost_acknowledgement():
                    cancel.set()
                    raise OSError("connection lost")

                connection.commit = lost_acknowledgement
                if cell_edit:
                    ok, message = self._update_cell(connection)
                else:
                    ok, message = self._execute_with(
                        connection, "UPDATE users SET enabled=1 WHERE id=7", cancel_event=cancel
                    )
                self.assertFalse(ok)
                self.assertIn("提交结果未知", message)
                self.assertNotIn("已回滚", message)
                self.assertEqual(connection.rollbacks, 0)
                connection.close.assert_called_once()

    def test_failed_rollback_evicts_only_affected_session(self):
        for rowcount in (0, 2, -1):
            with self.subTest(rowcount=rowcount):
                connection = _Connection(_UpdateCursor(rowcount=rowcount))
                connection.rollback = Mock(side_effect=OSError("connection lost"))
                connection.close = Mock()
                other = _Connection(_Cursor())
                cache = {"broken": connection, "healthy": other}
                with patch.object(ConnectionManager, "_active_connections", cache):
                    ok, message = self._update_cell(connection)
                self.assertFalse(ok)
                self.assertIn("无法确认回滚", message)
                self.assertEqual(cache, {"healthy": other})
                connection.close.assert_called_once()

    def test_cancellation_reports_rollback_failure(self):
        connection = _Connection(_Cursor())
        connection.rollback = Mock(side_effect=OSError("connection lost"))
        cancel = threading.Event()
        cancel.set()
        ok, message = self._execute_with(connection, "SELECT 1", cancel_event=cancel)
        self.assertFalse(ok)
        self.assertIn("无法确认回滚", message)
        self.assertNotIn("已回滚", message)

    def test_script_runs_every_statement_in_one_transaction(self):
        cursor = _RecordingCursor(description=None, rowcount=0)
        connection = _Connection(cursor)
        ok, result = self._execute_with(
            connection,
            'CREATE TABLE t (id INT);\n'
            "COMMENT ON TABLE t IS '说明';\n"
            "COMMENT ON COLUMN t.id IS '主键';",
        )
        self.assertTrue(ok, result)
        self.assertEqual(result.statement_count, 3)
        self.assertTrue(result.committed)
        self.assertFalse(result.has_result_set)
        self.assertEqual(len(cursor.statements), 3)
        self.assertEqual((connection.commits, connection.rollbacks), (1, 0))

    def test_script_failure_reports_position_and_rolls_back(self):
        class _FailSecond(_RecordingCursor):
            def execute(self, sql):
                self.statements.append(sql)
                if len(self.statements) == 2:
                    raise RuntimeError("syntax error near COMMENT")

        cursor = _FailSecond(description=None, rowcount=0)
        connection = _Connection(cursor)
        ok, message = self._execute_with(
            connection, "CREATE TABLE t (id INT); COMMENT ON TABLE t IS 'x'; SELECT 1"
        )
        self.assertFalse(ok)
        self.assertIn("第 2/3 条语句", message)
        self.assertIn("事务已回滚", message)
        self.assertEqual(connection.commits, 0)
        self.assertEqual(connection.rollbacks, 1)
        # 第三条语句不应被执行
        self.assertEqual(len(cursor.statements), 2)

    def test_trailing_semicolon_single_statement_still_runs(self):
        cursor = _RecordingCursor(description=None, rowcount=2)
        connection = _Connection(cursor)
        ok, result = self._execute_with(
            connection, "UPDATE users SET enabled=1 WHERE team_id=7;"
        )
        self.assertTrue(ok, result)
        self.assertEqual(result.statement_count, 1)
        self.assertEqual(result.affected_rows, 2)
        self.assertEqual(cursor.statements, ["UPDATE users SET enabled=1 WHERE team_id=7"])

    def test_ddl_script_failure_warns_implicit_commit(self):
        """MySQL/Oracle/达梦 的 DDL 会隐式提交，必须提示已执行的 DDL 撤不掉。"""

        class _FailThird(_RecordingCursor):
            def execute(self, sql):
                self.statements.append(sql)
                if len(self.statements) == 3:
                    raise RuntimeError("syntax error")

        cursor = _FailThird(description=None, rowcount=0)
        connection = _Connection(cursor)
        ok, message = self._execute_with(
            connection,
            "CREATE TABLE t (id INT); COMMENT ON TABLE t IS 'x'; SELECT 1; SELECT 2",
        )
        self.assertFalse(ok)
        self.assertIn("第 3/4 条语句", message)
        self.assertIn("隐式提交", message)
        self.assertIn("已执行的 2 条 DDL", message)

    def test_dml_script_failure_has_no_implicit_commit_warning(self):
        class _FailSecond(_RecordingCursor):
            def execute(self, sql):
                self.statements.append(sql)
                if len(self.statements) == 2:
                    raise RuntimeError("boom")

        connection = _Connection(_FailSecond(description=None, rowcount=3))
        ok, message = self._execute_with(
            connection,
            "UPDATE users SET enabled=1 WHERE team_id=7; UPDATE users SET enabled=0 WHERE team_id=8",
        )
        self.assertFalse(ok)
        self.assertIn("事务已回滚", message)
        self.assertNotIn("隐式提交", message)

    def test_postgresql_ddl_script_failure_has_no_warning(self):
        """PostgreSQL 支持事务内 DDL，回滚是真实有效的，不该误报。"""

        class _FailSecond(_RecordingCursor):
            def execute(self, sql):
                self.statements.append(sql)
                if len(self.statements) == 2:
                    raise RuntimeError("syntax error")

        pg_config = ConnectionConfig(id="pg", db_type="postgresql")
        connection = _Connection(_FailSecond(description=None, rowcount=0))
        ok, message = self._execute_with(
            connection,
            "CREATE TABLE t (id INT); SELECT * FROM missing",
            config=pg_config,
        )
        self.assertFalse(ok)
        self.assertIn("事务已回滚", message)
        self.assertNotIn("隐式提交", message)

    def _update_cell(self, connection, config=None):
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=connection
        ), patch("core.connection_manager._select_database"):
            return ConnectionManager.update_table_cell(
                config or self.config,
                "db",
                "users",
                "name",
                "新名称",
                ["id"],
                [7],
            )

    def test_single_cell_update_is_parameterized_and_committed(self):
        cursor = _UpdateCursor(rowcount=1)
        connection = _Connection(cursor)
        ok, affected = self._update_cell(connection)
        self.assertTrue(ok)
        self.assertEqual(affected, 1)
        self.assertEqual(connection.commits, 1)
        self.assertEqual(connection.rollbacks, 0)
        sql, params = cursor.statements[0]
        self.assertIn("SET `name` = %s", sql)
        self.assertIn("WHERE `id` = %s", sql)
        self.assertEqual(params, ("新名称", 7))

    def test_preview_cell_update_preserves_explicit_schema_and_table_names(self):
        for db_type, target in (
            ("mysql", "`MixedSchema`.`MixedTable`"),
            ("postgresql", '"MixedSchema"."MixedTable"'),
            ("sqlserver", "[dbo].[MixedTable]"),
            ("oracle", '"MixedSchema"."MixedTable"'),
            ("dm", '"MixedSchema"."MixedTable"'),
        ):
            with self.subTest(db_type=db_type):
                cursor = _UpdateCursor(rowcount=1)
                connection = _Connection(cursor)
                config = ConnectionConfig(id=db_type, db_type=db_type)
                schema = "dbo" if db_type == "sqlserver" else "MixedSchema"
                with patch.object(
                    ConnectionManager, "get_or_open_connection", return_value=connection,
                ), patch("core.connection_manager._select_database"):
                    ok, result = ConnectionManager.update_table_cell(
                        config, "db", "MixedTable", "name", "new", ["id"], [7],
                        expected_old_value="old", table_is_quoted=True,
                        table_schema=schema,
                    )
                self.assertTrue(ok, result)
                self.assertTrue(cursor.statements[0][0].startswith(f"UPDATE {target} SET "))
                self.assertEqual(connection.commits, 1)

    def test_cell_update_checks_the_original_value_for_concurrent_changes(self):
        cursor = _UpdateCursor(rowcount=1)
        connection = _Connection(cursor)
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=connection
        ), patch("core.connection_manager._select_database"):
            ok, affected = ConnectionManager.update_table_cell(
                self.config,
                "db",
                "users",
                "name",
                "新名称",
                ["id"],
                [7],
                expected_old_value="原名称",
            )
        self.assertTrue(ok)
        self.assertEqual(affected, 1)
        sql, params = cursor.statements[0]
        self.assertEqual(
            sql,
            "UPDATE `db`.`users` SET `name` = %s "
            "WHERE `id` = %s AND `name` = %s",
        )
        self.assertEqual(params, ("新名称", 7, "原名称"))

    def test_cell_update_matches_null_original_value_with_is_null(self):
        cursor = _UpdateCursor(rowcount=1)
        connection = _Connection(cursor)
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=connection
        ), patch("core.connection_manager._select_database"):
            ok, _ = ConnectionManager.update_table_cell(
                self.config,
                "db",
                "users",
                "name",
                "新名称",
                ["id"],
                [7],
                expected_old_value=None,
            )
        self.assertTrue(ok)
        sql, params = cursor.statements[0]
        self.assertIn("WHERE `id` = %s AND `name` IS NULL", sql)
        self.assertEqual(params, ("新名称", 7))

    def test_cell_update_unchanged_value_is_a_noop(self):
        with patch.object(ConnectionManager, "get_or_open_connection") as opener:
            ok, affected = ConnectionManager.update_table_cell(
                self.config,
                "db",
                "users",
                "name",
                "原名称",
                ["id"],
                [7],
                expected_old_value="原名称",
            )

        self.assertTrue(ok)
        self.assertEqual(affected, 0)
        opener.assert_not_called()

    def test_cell_update_rolls_back_unexpected_row_counts(self):
        for rowcount in (0, 2, -1):
            with self.subTest(rowcount=rowcount):
                connection = _Connection(_UpdateCursor(rowcount=rowcount))
                ok, message = self._update_cell(connection)
                self.assertFalse(ok)
                self.assertIn("已回滚", message)
                self.assertEqual(connection.commits, 0)
                self.assertEqual(connection.rollbacks, 1)

    def test_cell_update_failure_rolls_back(self):
        connection = _Connection(
            _UpdateCursor(error=RuntimeError("driver failed"))
        )
        ok, message = self._update_cell(connection)
        self.assertFalse(ok)
        self.assertIn("事务已回滚", message)
        self.assertEqual(connection.commits, 0)
        self.assertEqual(connection.rollbacks, 1)

    def test_cell_update_requires_complete_primary_key(self):
        with patch.object(ConnectionManager, "get_or_open_connection") as opener:
            ok, message = ConnectionManager.update_table_cell(
                self.config, "db", "users", "name", "x", [], []
            )
        self.assertFalse(ok)
        self.assertIn("主键", message)
        opener.assert_not_called()

    def test_sqlserver_cell_update_uses_qmark_and_resolved_table_name(self):
        config = ConnectionConfig(id="sqlserver", db_type="sqlserver")
        cursor = _UpdateCursor(rowcount=1)
        connection = _Connection(cursor)
        ok, _ = self._update_cell(connection, config)
        self.assertTrue(ok)
        sql, params = cursor.statements[0]
        self.assertEqual(sql, "UPDATE [users] SET [name] = ? WHERE [id] = ?")
        self.assertEqual(params, ("新名称", 7))

    def test_oracle_and_dm_fold_unquoted_table_names_before_quoting(self):
        for db_type, expected_sql, expected_params in (
            (
                "oracle",
                'UPDATE "DB"."USERS" SET "NAME" = :1 WHERE "ID" = :2',
                ("新名称", 7),
            ),
            (
                "dm",
                'UPDATE "DB"."USERS" SET "NAME" = ? WHERE "ID" = ?',
                ("新名称", 7),
            ),
        ):
            with self.subTest(db_type=db_type):
                config = ConnectionConfig(id=db_type, db_type=db_type)
                cursor = _UpdateCursor(rowcount=1)
                connection = _Connection(cursor)
                with patch.object(
                    ConnectionManager,
                    "get_or_open_connection",
                    return_value=connection,
                ), patch("core.connection_manager._select_database"):
                    ok, _ = ConnectionManager.update_table_cell(
                        config,
                        "db",
                        "users",
                        "NAME",
                        "新名称",
                        ["ID"],
                        [7],
                    )
                self.assertTrue(ok)
                self.assertEqual(cursor.statements[0], (expected_sql, expected_params))

    def test_quoted_oracle_table_case_is_preserved(self):
        config = ConnectionConfig(id="oracle", db_type="oracle")
        cursor = _UpdateCursor(rowcount=1)
        connection = _Connection(cursor)
        with patch.object(
            ConnectionManager, "get_or_open_connection", return_value=connection
        ), patch("core.connection_manager._select_database"):
            ok, _ = ConnectionManager.update_table_cell(
                config,
                "db",
                "MixedCase",
                "VALUE",
                "x",
                ["ID"],
                [7],
                table_is_quoted=True,
            )
        self.assertTrue(ok)
        self.assertEqual(
            cursor.statements[0][0],
            'UPDATE "DB"."MixedCase" SET "VALUE" = :1 WHERE "ID" = :2',
        )


if __name__ == "__main__":
    unittest.main()
