import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from core.connection_manager import ConnectionManager
from models.connection_config import ConnectionConfig
from ui.query_tab import QueryTab, _CellUpdateWorker, _TablePreviewWorker


class TablePreviewEditingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tab = QueryTab()
        self.tab._refresh_sql_completions = lambda: None
        self.tab._load_completion_objects = lambda database: None
        self.tab._schedule_column_completions = lambda: None
        self.config = ConnectionConfig(id="preview", db_type="postgresql")
        self.tab.env_conn_combo.addItem("Preview", self.config.id)
        self.tab.env_db_combo.addItem("MixedSchema", "MixedSchema")
        self.tab.env_db_combo.addItem("public", "public")
        self.tab.set_config_getter({self.config.id: self.config}.get)

    def tearDown(self):
        self.tab.cleanup()
        self.tab.deleteLater()
        self.app.processEvents()

    def _load_preview(self, keys_result=(True, ["id"]), rows=None):
        with patch.object(
            ConnectionManager, "query_table_preview",
            return_value=(True, (["id", "name", "payload"], rows or [[7, "old", b"data"]])),
        ), patch.object(
            ConnectionManager, "get_table_primary_keys", return_value=keys_result,
        ) as get_keys, patch.object(
            _TablePreviewWorker, "start", _TablePreviewWorker.run,
        ):
            self.tab.load_table_preview(self.config, "MixedSchema", "MixedTable")
        return get_keys

    def test_preview_editing_uses_exact_table_and_schema_for_all_databases(self):
        for db_type in ("mysql", "postgresql", "sqlserver", "oracle", "dm"):
            with self.subTest(db_type=db_type):
                self.config.db_type = db_type
                get_keys = self._load_preview()
                schema = "dbo" if db_type == "sqlserver" else "MixedSchema"
                get_keys.assert_called_once_with(
                    self.config, "MixedSchema", "MixedTable",
                    table_is_quoted=True, table_schema=schema,
                )
                context = self.tab._result_edit_context
                self.assertEqual(context["table"], "MixedTable")
                self.assertEqual(context["table_schema"], schema)
                self.assertTrue(context["table_is_quoted"])
                self.assertTrue(self.tab.data_model.flags(
                    self.tab.data_model.index(0, 1)
                ) & Qt.ItemFlag.ItemIsEditable)
                for column in (0, 2):
                    self.assertFalse(self.tab.data_model.flags(
                        self.tab.data_model.index(0, column)
                    ) & Qt.ItemFlag.ItemIsEditable)

    def test_preview_without_complete_primary_key_stays_read_only(self):
        for keys in ((True, []), (False, "permission denied"), (True, ["missing"])):
            with self.subTest(keys=keys):
                self._load_preview(keys)
                self.assertIsNone(self.tab._result_edit_context)
                self.assertEqual(self.tab.data_model.rowCount(), 1)

    def test_editing_preview_commits_update_and_keeps_copy_values_in_sync(self):
        self._load_preview()
        index = self.tab.data_model.index(0, 1)
        with patch.object(
            ConnectionManager, "update_table_cell", return_value=(True, 1),
        ) as update, patch.object(_CellUpdateWorker, "start", _CellUpdateWorker.run), patch(
            "ui.query_tab.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.assertTrue(self.tab.data_model.setData(index, "new"))
            self.assertTrue(self.tab.data_model.setData(index, "latest"))
        self.assertEqual(update.call_count, 2)
        self.assertEqual(update.call_args.kwargs["expected_old_value"], "new")
        self.assertEqual(update.call_args.kwargs["table_schema"], "MixedSchema")
        self.assertEqual(self.tab._result_rows[0][1], "latest")
        self.assertEqual(self.tab.data_model.data(index, Qt.ItemDataRole.UserRole), "latest")

    def test_failed_preview_update_restores_original_value(self):
        self._load_preview()
        index = self.tab.data_model.index(0, 1)
        with patch.object(
            ConnectionManager, "update_table_cell", return_value=(False, "conflict"),
        ), patch.object(_CellUpdateWorker, "start", _CellUpdateWorker.run), patch(
            "ui.query_tab.QMessageBox.warning"
        ) as warning, patch(
            "ui.query_tab.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.tab.data_model.setData(index, "new")
        warning.assert_called_once()
        self.assertEqual(self.tab._result_rows[0][1], "old")
        self.assertEqual(self.tab.data_model.data(index), "old")

    def test_switching_schema_invalidates_preview_even_after_switching_back(self):
        self._load_preview()
        self.assertIn("确认后提交", self.tab.edit_notice.text())
        self.tab.env_db_combo.setCurrentIndex(1)
        self.tab.env_db_combo.setCurrentIndex(0)
        index = self.tab.data_model.index(0, 1)
        self.assertFalse(self.tab.data_model.setData(index, "wrong"))
        self.assertIsNone(self.tab._result_edit_context)
        self.assertIn("只读", self.tab.edit_notice.text())
        self.assertEqual(self.tab.data_model.data(index), "old")

    def test_edit_rechecks_connection_config_before_starting_update(self):
        self._load_preview()
        self.config.host = "changed.example"
        index = self.tab.data_model.index(0, 1)
        with patch.object(_CellUpdateWorker, "start") as start:
            self.tab.data_model.setData(index, "wrong")
        start.assert_not_called()
        self.assertEqual(self.tab.data_model.data(index), "old")
        self.assertIsNone(self.tab._result_edit_context)

    def test_delayed_preview_after_disconnect_cannot_enable_writes(self):
        with patch.object(_TablePreviewWorker, "start"):
            self.tab.load_table_preview(self.config, "MixedSchema", "MixedTable")
        self.tab.populate_connections([])
        with patch.object(
            ConnectionManager, "query_table_preview", return_value=(True, (["id", "name"], [[7, "old"]])),
        ), patch.object(ConnectionManager, "get_table_primary_keys", return_value=(True, ["id"])):
            self.tab._preview_worker.run()
        self.assertIsNone(self.tab._result_edit_context)
        self.assertFalse(self.tab.data_model.setData(self.tab.data_model.index(0, 1), "wrong"))

    def test_export_after_schema_switch_uses_original_result_identity(self):
        self._load_preview()
        self.tab.env_db_combo.setCurrentIndex(1)
        with patch("ui.query_tab.ExportDialog") as dialog, patch("ui.query_tab.audit_event") as audit:
            self.tab._open_export_dialog()
            self.assertEqual(dialog.call_args.kwargs["database"], "MixedSchema")
            dialog.return_value.exported.connect.call_args.args[0]("test.csv", 1)
            self.assertEqual(audit.call_args.kwargs["database"], "MixedSchema")
            self.assertEqual(audit.call_args.kwargs["connection_id"], self.config.id)

    def test_real_preview_thread_publishes_editable_result(self):
        self.tab.env_db_combo.setCurrentIndex(1)
        with patch.object(
            ConnectionManager, "query_table_preview",
            return_value=(True, (["id", "name"], [[7, "old"]])),
        ), patch.object(
            ConnectionManager, "get_table_primary_keys", return_value=(True, ["id"]),
        ):
            self.tab.load_table_preview(self.config, "public", "users")
            worker = self.tab._preview_worker
            self.assertTrue(worker.wait(2000))
            self.app.processEvents()

        self.assertIsNone(self.tab._preview_worker)
        self.assertEqual(self.tab._result_edit_context["table_schema"], "public")
        self.assertTrue(self.tab.data_model.flags(
            self.tab.data_model.index(0, 1)
        ) & Qt.ItemFlag.ItemIsEditable)

    def test_failed_preview_does_not_load_keys_or_enable_editing(self):
        with patch.object(
            ConnectionManager, "query_table_preview", return_value=(False, "unavailable"),
        ), patch.object(
            ConnectionManager, "get_table_primary_keys",
        ) as get_keys, patch.object(_TablePreviewWorker, "start", _TablePreviewWorker.run):
            self.tab.load_table_preview(self.config, "public", "users")

        get_keys.assert_not_called()
        self.assertIsNone(self.tab._result_edit_context)
        self.assertIn("unavailable", self.tab.data_title_label.text())

    def test_primary_key_metadata_targets_exact_preview_object(self):
        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def execute(self, sql, params):
                self.params = params

            def fetchall(self):
                return []

        class Connection:
            def __init__(self):
                self.current_cursor = Cursor()

            def cursor(self):
                return self.current_cursor

            def rollback(self):
                pass

        for db_type, schema, expected_params in (
            ("mysql", "TargetDatabase", ("TargetDatabase", "MixedTable")),
            ("postgresql", "MixedSchema", ('"MixedSchema"."MixedTable"',)),
            ("sqlserver", "dbo", ("[dbo].[MixedTable]",)),
            ("oracle", "MixedSchema", ("MixedSchema", "MixedTable")),
            ("dm", "MixedSchema", ("MixedSchema", "MixedTable")),
        ):
            with self.subTest(db_type=db_type):
                connection = Connection()
                self.config.db_type = db_type
                with patch.object(
                    ConnectionManager, "get_or_open_connection", return_value=connection,
                ), patch("core.connection_manager._select_database"):
                    ok, result = ConnectionManager.get_table_primary_keys(
                        self.config, "MixedSchema", "MixedTable",
                        table_is_quoted=True, table_schema=schema,
                    )
                self.assertTrue(ok, result)
                self.assertEqual(connection.current_cursor.params, expected_params)


if __name__ == "__main__":
    unittest.main()
