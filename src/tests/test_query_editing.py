import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from core.query_editing import parse_single_table_select
from core.connection_manager import ConnectionManager, QueryExecutionResult
from models.connection_config import ConnectionConfig
from ui.query_tab import QueryTab, _QueryWorker


class _FakeSignal:
    def connect(self, callback, *_args):
        self._callback = callback

    def emit(self, *args):
        self._callback(*args)


class SingleTableSelectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_postgresql_single_table_edit_uses_selected_schema_not_database_name(self):
        config = ConnectionConfig(
            id="pg",
            db_type="postgresql",
            database="orders_db",
        )
        worker = _QueryWorker(config, "sales", "SELECT * FROM customers")

        self.assertTrue(worker._can_resolve_edit_target())

    def test_new_query_waits_for_cell_update_completion_callback(self):
        class _FinishedWorker:
            @staticmethod
            def isRunning():
                return False

        tab = QueryTab()
        tab._cell_update_worker = _FinishedWorker()
        tab.sql_edit.setPlainText("SELECT 1")
        try:
            with patch("ui.query_tab.QMessageBox.information") as information:
                tab.run_sql()

            information.assert_not_called()
            self.assertIsNone(tab._query_worker)
        finally:
            tab._cell_update_worker = None
            tab.close()

    def test_repeated_cell_edits_use_latest_result_row_value(self):
        workers = []

        class _CellWorker:
            def __init__(
                self, config, database, table, column, value, primary_keys,
                key_values, expected_old_value=None, table_is_quoted=False,
                table_schema=None,
                parent=None,
            ):
                self.expected_old_value = expected_old_value
                self.finished_signal = _FakeSignal()
                self.finished = _FakeSignal()
                workers.append(self)

            def start(self):
                pass

        tab = QueryTab()
        tab._result_rows = [[1, "original"]]
        tab._result_columns = ["id", "name"]
        tab._result_edit_context = {
            "config": None,
            "database": "db",
            "table": "users",
            "table_is_quoted": False,
            "primary_keys": ["id"],
            "key_indexes": [0],
            "editable_indexes": {1},
        }
        tab.data_model.set_result(["id", "name"], [[1, "original"]], {1})

        try:
            with patch("ui.query_tab._CellUpdateWorker", _CellWorker), patch(
                "ui.query_tab.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ):
                tab._on_result_cell_edit_requested(0, 1, "first edit")
                workers[0].finished_signal.emit(True, 1)

                self.assertEqual(tab._result_rows[0][1], "first edit")
                self.assertEqual(tab.data_model.data(
                    tab.data_model.index(0, 1),
                    Qt.ItemDataRole.UserRole,
                ), "first edit")

                tab._on_result_cell_edit_requested(0, 1, "second edit")

            self.assertEqual(workers[0].expected_old_value, "original")
            self.assertEqual(workers[1].expected_old_value, "first edit")
        finally:
            tab._cell_update_worker = None
            tab.close()

    def test_cancelled_cell_edit_does_not_start_database_update(self):
        tab = QueryTab()
        tab._result_rows = [[1, "original"]]
        tab._result_columns = ["id", "name"]
        tab._result_edit_context = {
            "config": None,
            "database": "db",
            "table": "users",
            "table_is_quoted": False,
            "primary_keys": ["id"],
            "key_indexes": [0],
            "editable_indexes": {1},
        }
        tab.data_model.set_result(["id", "name"], [[1, "original"]], {1})

        try:
            with patch("ui.query_tab._CellUpdateWorker") as worker, patch(
                "ui.query_tab.QMessageBox.question",
                return_value=QMessageBox.StandardButton.No,
            ) as confirmation:
                tab._on_result_cell_edit_requested(0, 1, "new value")

            worker.assert_not_called()
            self.assertEqual(tab._result_rows[0][1], "original")
            self.assertEqual(
                tab.data_model.data(
                    tab.data_model.index(0, 1), Qt.ItemDataRole.UserRole
                ),
                "original",
            )
            message = confirmation.call_args.args[2]
            self.assertIn("字段：name", message)
            self.assertIn("原值：original", message)
            self.assertIn("新值：new value", message)
        finally:
            tab.close()

    def test_accepts_case_insensitive_projection_and_filter(self):
        result = parse_single_table_select(
            "select user_id, name from users where active = 1 order by name"
        )
        self.assertEqual(
            result,
            {
                "table": "users",
                "table_quoted": False,
                "columns": ["user_id", "name"],
            },
        )

    def test_accepts_wildcard_and_quoted_table(self):
        self.assertEqual(
            parse_single_table_select('SELECT * FROM [user data] WHERE id = 1;'),
            {"table": "user data", "table_quoted": True, "columns": None},
        )

    def test_preserves_quoted_identifier_case_and_keyword_names(self):
        self.assertEqual(
            parse_single_table_select(
                'SELECT "from" FROM "users" WHERE "select" = 1'
            ),
            {
                "table": "users",
                "table_quoted": True,
                "columns": ["from"],
            },
        )

    def test_rejects_queries_that_cannot_be_safely_mapped(self):
        unsafe_queries = (
            "SELECT DISTINCT name FROM users",
            "SELECT name AS display_name FROM users",
            "SELECT users.name FROM users JOIN teams ON users.team_id = teams.id",
            "SELECT name FROM app.users",
            "SELECT COUNT(*) FROM users",
            "SELECT name FROM users; SELECT 1",
            "WITH active_users AS (SELECT id FROM users) SELECT id FROM active_users",
        )
        for sql in unsafe_queries:
            with self.subTest(sql=sql):
                self.assertIsNone(parse_single_table_select(sql))

    def test_rejects_duplicate_projected_columns(self):
        self.assertIsNone(
            parse_single_table_select("SELECT id, ID FROM users")
        )

    def test_mysql_arithmetic_double_minus_cannot_hide_union(self):
        sql = "SELECT * FROM users WHERE id = 3--2 UNION SELECT * FROM archive"
        self.assertIsNone(parse_single_table_select(sql, "mysql"))

    def test_mysql_executable_comments_cannot_hide_other_tables(self):
        for comment in ("/*!80000 UNION SELECT * FROM archive */",
                        "/*M! UNION SELECT * FROM archive */"):
            self.assertIsNone(parse_single_table_select(
                f"SELECT * FROM users {comment}", "mysql"
            ))

    def test_mysql_quoted_string_projection_is_not_an_editable_column(self):
        self.assertIsNone(parse_single_table_select(
            'SELECT "id", name FROM users', "mysql"
        ))
        self.assertEqual(parse_single_table_select(
            'SELECT `id`, name FROM users WHERE name="UNION SELECT"', "mysql"
        )["columns"], ["id", "name"])

    def test_table_aliases_preserve_base_table_for_editing(self):
        for db_type in ("mysql", "postgresql", "sqlserver", "oracle", "dm"):
            for sql, columns in (
                ("SELECT u.id, u.name FROM users u WHERE u.id=1", ["id", "name"]),
                ("SELECT u.* FROM users u", None),
                ("SELECT u.id, u.name FROM users AS u ORDER BY u.id", ["id", "name"]),
            ):
                with self.subTest(db_type=db_type, sql=sql):
                    self.assertEqual(parse_single_table_select(sql, db_type), {
                        "table": "users", "table_quoted": False, "columns": columns,
                    })

    def test_aliases_do_not_allow_multi_table_or_derived_results(self):
        for sql in (
            "SELECT u.* FROM users u, teams t",
            "SELECT u.* FROM users u JOIN teams t ON u.id=t.id",
            "SELECT u.* FROM users AS u UNION SELECT * FROM archive",
            "SELECT u.* FROM (SELECT * FROM users) u",
            "SELECT u.id AS other_id, u.name FROM users u",
            'SELECT "U".* FROM users "u"',
            "SELECT other.* FROM users u",
            "SELECT * FROM users AS",
        ):
            with self.subTest(sql=sql):
                self.assertIsNone(parse_single_table_select(sql, "postgresql"))

    def test_comments_and_dialect_strings_do_not_supply_fake_table_clauses(self):
        queries = (
            ("mysql", "SELECT * FROM users # UNION SELECT * FROM archive\rWHERE id=1"),
            ("postgresql", "SELECT * FROM users WHERE name=$tag$UNION SELECT$tag$"),
            ("postgresql", "SELECT * FROM users /* outer /* nested */ UNION */ WHERE id=1"),
            ("sqlserver", "SELECT * FROM users /* outer /* nested */ UNION */ WHERE id=1"),
            ("oracle", "SELECT * FROM users WHERE name=q'[it's UNION SELECT]'"),
            ("dm", "SELECT * FROM users WHERE name=q'[it's UNION SELECT]'"),
        )
        for db_type, sql in queries:
            with self.subTest(db_type=db_type, sql=sql):
                self.assertEqual(
                    parse_single_table_select(sql, db_type)["table"], "users"
                )

    def test_case_distinct_result_columns_use_exact_primary_key_position(self):
        result = QueryExecutionResult(
            ["id", "ID", "name"], [], 0, None, "SELECT", True,
            edit_table="users", edit_primary_keys=["ID"],
        )
        context = QueryTab._make_result_edit_context(result, None, "public")
        self.assertEqual(context["key_indexes"], [1])
        self.assertEqual(context["editable_indexes"], {0, 2})
        result.columns = ["id", "name"]
        self.assertIsNone(QueryTab._make_result_edit_context(result, None, "public"))

    def test_worker_does_not_enable_editing_when_exact_primary_key_is_missing(self):
        result = QueryExecutionResult(["id", "name"], [], 0, None, "SELECT", True)
        config = ConnectionConfig(id="case-sensitive", db_type="postgresql")
        worker = _QueryWorker(config, "public", "SELECT id, name FROM users")
        with patch.object(
            ConnectionManager, "execute_query", return_value=(True, result),
        ), patch.object(
            ConnectionManager, "get_table_primary_keys", return_value=(True, ["ID"]),
        ), patch.object(ConnectionManager, "retain_current_thread_connection_owner"), patch.object(
            worker, "_finish"
        ), patch("ui.query_tab.parse_single_table_select", wraps=parse_single_table_select) as parse:
            try:
                worker.run()
                parse.assert_called_once_with("SELECT id, name FROM users", "postgresql")
                self.assertEqual(result.edit_table, "")
            finally:
                if result.row_source:
                    result.row_source.close()

    def test_worker_resolves_alias_query_to_base_table_primary_key(self):
        result = QueryExecutionResult(["id", "name"], [], 0, None, "SELECT", True)
        config = ConnectionConfig(id="alias", db_type="postgresql")
        worker = _QueryWorker(config, "public", "SELECT u.* FROM users u")
        with patch.object(
            ConnectionManager, "execute_query", return_value=(True, result),
        ), patch.object(
            ConnectionManager, "get_table_primary_keys", return_value=(True, ["id"]),
        ) as keys, patch.object(
            ConnectionManager, "retain_current_thread_connection_owner"
        ), patch.object(worker, "_finish"):
            try:
                worker.run()
                keys.assert_called_once_with(
                    config, "public", "users", table_is_quoted=False
                )
                self.assertEqual(result.edit_table, "users")
                context = QueryTab._make_result_edit_context(result, config, "public")
                self.assertEqual(context["key_indexes"], [0])
                self.assertEqual(context["editable_indexes"], {1})
            finally:
                if result.row_source:
                    result.row_source.close()

    def test_qualified_table_parser_preserves_identifier_quoting(self):
        for db_type, sql in (
            ("mysql", "SELECT u.* FROM `Sales DB`.`User Data` u"),
            ("postgresql", 'SELECT u.id, u.name FROM "Sales DB"."User Data" u'),
            ("sqlserver", "SELECT u.* FROM [Sales DB].[User Data] u"),
            ("oracle", 'SELECT * FROM "Sales DB"."User Data"'),
            ("dm", 'SELECT * FROM "Sales DB"."User Data"'),
        ):
            with self.subTest(db_type=db_type):
                result = parse_single_table_select(sql, db_type)
                self.assertEqual(result["table"], "User Data")
                self.assertEqual(result["schema"], "Sales DB")
                self.assertTrue(result["table_quoted"])
                self.assertTrue(result["schema_quoted"])

    def test_qualified_tables_do_not_allow_extra_objects(self):
        for sql in (
            "SELECT * FROM app.users, app.teams",
            "SELECT * FROM app.users u JOIN app.teams t ON u.id=t.id",
            "SELECT * FROM app.users UNION SELECT * FROM app.archive",
            "SELECT * FROM server.db.dbo.users",
            "SELECT * FROM app.users@remote",
            "SELECT * FROM app.",
        ):
            with self.subTest(sql=sql):
                self.assertIsNone(parse_single_table_select(sql, "postgresql"))

    def test_qualified_queries_keep_metadata_and_update_target_in_same_schema(self):
        for db_type, query, schema, table in (
            ("mysql", "SELECT u.* FROM Sales.Users u", "Sales", "Users"),
            ("postgresql", "SELECT u.* FROM Sales.Users u", "sales", "users"),
            ("sqlserver", "SELECT u.* FROM Sales.Users u", "Sales", "Users"),
            ("oracle", "SELECT u.* FROM Sales.Users u", "SALES", "USERS"),
            ("dm", "SELECT u.* FROM Sales.Users u", "SALES", "USERS"),
            ("postgresql", 'SELECT * FROM "Sales"."Users"', "Sales", "Users"),
            ("oracle", 'SELECT * FROM "Sales"."Users"', "Sales", "Users"),
            ("postgresql", "SELECT * FROM Users", None, "users"),
        ):
            with self.subTest(db_type=db_type, query=query):
                config = ConnectionConfig(id="qualified", db_type=db_type, user="other")
                result = QueryExecutionResult(["id", "name"], [], 0, None, "SELECT", True)
                worker = _QueryWorker(config, "selected_database", query)
                with patch.object(
                    ConnectionManager, "execute_query", return_value=(True, result),
                ), patch.object(
                    ConnectionManager, "get_table_primary_keys", return_value=(True, ["id"]),
                ) as keys, patch.object(
                    ConnectionManager, "retain_current_thread_connection_owner"
                ), patch.object(worker, "_finish"):
                    try:
                        worker.run()
                        self.assertEqual(keys.call_args.args[2], table)
                        self.assertEqual(keys.call_args.kwargs.get("table_schema"), schema)
                        context = QueryTab._make_result_edit_context(
                            result, config, "selected_database"
                        )
                        self.assertEqual(context["table"], table)
                        self.assertEqual(context["table_schema"], schema)
                    finally:
                        if result.row_source:
                            result.row_source.close()


if __name__ == "__main__":
    unittest.main()
