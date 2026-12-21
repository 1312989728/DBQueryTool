import os
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QThread
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from core.connection_manager import ConnectionManager
from models.connection_config import ConnectionConfig
from ui.query_tab import QueryTab


class QueryTabWorkerLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tab = QueryTab()

    def tearDown(self):
        self.assertTrue(self.tab.cleanup())
        self.app.processEvents()
        self.tab.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _drain_finished_workers(self):
        deadline = time.monotonic() + 2
        while self.tab._background_workers and time.monotonic() < deadline:
            QTest.qWait(5)
        self.assertFalse(self.tab._background_workers)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_repeated_preview_releases_finished_qthreads(self):
        config = ConnectionConfig(id="preview", db_type="mysql")
        self.tab._refresh_sql_completions = lambda: None
        with patch.object(
            ConnectionManager, "query_table_preview", return_value=(True, (["id", "name"], [[1, "a"]])),
        ), patch.object(ConnectionManager, "get_table_primary_keys", return_value=(True, ["id"])):
            for _iteration in range(10):
                self.tab.load_table_preview(config, "db", "users")
                worker = self.tab._preview_worker
                self.assertTrue(worker.wait(2000))
                self._drain_finished_workers()
        self.assertEqual(self.tab.findChildren(QThread), [])

    def test_replaced_database_request_is_retained_until_finished_and_cannot_overwrite(self):
        started = threading.Event()
        release = threading.Event()
        configs = {name: ConnectionConfig(id=name) for name in ("old", "new")}
        self.tab.set_config_getter(configs.get)

        def databases(config):
            if config.id == "old":
                started.set()
                release.wait(2)
            return True, [config.id + "_database"]

        with patch.object(ConnectionManager, "list_databases", side_effect=databases):
            self.tab._load_databases_for_conn("old")
            old_worker = self.tab._databases_worker
            try:
                self.assertTrue(started.wait(1))
                self.tab._load_databases_for_conn("new")
                new_worker = self.tab._databases_worker
                self.assertIn(old_worker, self.tab._background_workers)
                self.assertIn(new_worker, self.tab._background_workers)
                self.assertTrue(new_worker.wait(2000))
                self.app.processEvents()
                self.assertEqual(self.tab.env_db_combo.itemData(1), "new_database")
            finally:
                release.set()
                self.assertTrue(old_worker.wait(2000))
            self._drain_finished_workers()
        self.assertEqual(self.tab.env_db_combo.itemData(1), "new_database")
        self.assertEqual(self.tab.findChildren(QThread), [])

    def test_cleanup_checks_replaced_worker_even_when_current_pointer_is_empty(self):
        class Worker:
            def isRunning(self):
                return True

            def requestInterruption(self):
                pass

            def quit(self):
                pass

            def wait(self, timeout):
                return False

        worker = Worker()
        self.tab._background_workers.add(worker)
        try:
            self.assertFalse(self.tab.cleanup())
        finally:
            self.tab._background_workers.discard(worker)

    def test_close_does_not_discard_queued_sql_result(self):
        from unittest.mock import Mock
        worker = Mock()
        worker.isRunning.return_value = False
        self.tab._query_worker = worker
        generation = self.tab._query_generation
        try:
            self.assertFalse(self.tab.cleanup())
            self.assertIs(self.tab._query_worker, worker)
            self.assertEqual(self.tab._query_generation, generation)
            worker.request_cancel.assert_not_called()
        finally:
            self.tab._query_worker = None

    def test_repeated_cell_edits_release_finished_threads(self):
        self.tab._refresh_sql_completions = lambda: None
        context = {
            "config": ConnectionConfig(id="editing"), "database": "db", "table": "users",
            "table_is_quoted": False, "primary_keys": ["id"],
            "key_indexes": [0], "editable_indexes": {1},
        }
        self.tab._fill_data_table(["id", "name"], [[1, "original"]], edit_context=context)
        with patch.object(ConnectionManager, "update_table_cell", return_value=(True, 1)), patch(
            "ui.query_tab.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            for iteration in range(10):
                self.tab._on_result_cell_edit_requested(0, 1, f"edited-{iteration}")
                worker = self.tab._cell_update_worker
                self.assertTrue(worker.wait(2000))
                self._drain_finished_workers()
        self.assertEqual(self.tab._result_rows, [[1, "edited-9"]])
        self.assertEqual(self.tab.findChildren(QThread), [])

    def test_completion_workers_release_after_success(self):
        self.tab.set_config_getter(lambda _conn_id: ConnectionConfig(id="completion"))
        self.tab._current_conn_id = "completion"
        with patch.object(ConnectionManager, "list_tables", return_value=(True, ["users"])), patch.object(
            ConnectionManager, "list_views", return_value=(True, ["report"])
        ):
            for _iteration in range(5):
                self.tab._load_completion_objects("db")
                worker = self.tab._completion_worker
                self.assertTrue(worker.wait(2000))
                self._drain_finished_workers()
        self.assertEqual(self.tab._completion_tables, ["users", "report"])
        self.assertEqual(self.tab.findChildren(QThread), [])


if __name__ == "__main__":
    unittest.main()
