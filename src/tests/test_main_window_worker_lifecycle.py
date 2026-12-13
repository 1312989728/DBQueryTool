import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QThread, Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QPlainTextEdit

from ui.main_window import MainWindow, _ColumnsWorker


class _Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, *args):
        for callback in tuple(self.callbacks):
            callback(*args)


class _MetadataWorker:
    instances = []

    def __init__(self, *args):
        self.running = False
        self.finished_signal = _Signal()
        self.finished = _Signal()
        self.wait_calls = []
        self.interruption_requested = False
        self.quit_called = False
        self.__class__.instances.append(self)

    def isRunning(self):
        return self.running

    def start(self):
        self.running = True

    def finish(self, ok, payload):
        self.running = False
        self.finished_signal.emit(ok, payload)
        self.finished.emit()

    def requestInterruption(self):
        self.interruption_requested = True

    def quit(self):
        self.quit_called = True

    def wait(self, timeout):
        self.wait_calls.append(timeout)
        return True

    def deleteLater(self):
        pass


class MainWindowWorkerLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        _MetadataWorker.instances = []
        self.window = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(self.window)
        self.window._cols_worker = None
        self.window._ddl_worker = None
        self.window._background_workers = set()
        self.window._background_worker_finished.connect(
            self.window._forget_background_worker,
            Qt.ConnectionType.QueuedConnection,
        )
        self.window.info_model = QStandardItemModel(self.window)
        self.window.info_title_label = QLabel(self.window)
        self.window.ddl_text_edit = QPlainTextEdit(self.window)
        self.window.ddl_status_label = QLabel(self.window)

    def tearDown(self):
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()

    def test_stale_column_result_cannot_replace_newer_selection(self):
        with patch("ui.main_window._ColumnsWorker", _MetadataWorker):
            self.window._load_table_columns(None, "db", "old_table")
            old_worker = _MetadataWorker.instances[-1]
            old_worker.running = False

            self.window._load_table_columns(None, "db", "new_table")
            new_worker = _MetadataWorker.instances[-1]
            self.window.info_title_label.setText("db.new_table")

            old_worker.finish(True, [{"name": "old_column"}])
            self.assertIs(self.window._cols_worker, new_worker)
            self.assertEqual(self.window.info_title_label.text(), "db.new_table")
            self.assertEqual(self.window.info_model.rowCount(), 0)

            new_worker.finish(True, [{"name": "new_column"}])

        self.assertEqual(self.window.info_model.item(0, 0).text(), "new_column")
        self.assertIn("new_table", self.window.info_title_label.text())

    def test_stale_ddl_result_cannot_replace_newer_selection(self):
        self.window._current_conn_id = "connection"
        self.window._current_database = "db"
        self.window._current_table = "old_table"
        self.window.tree_panel = SimpleNamespace(
            get_connection_config=lambda _connection_id: object()
        )
        self.window._current_ddl_text = ""
        self.window._current_ddl_source = ""
        self.window._current_ddl_status = ""
        self.window.set_status = lambda *_args: None

        with patch("ui.main_window._DdlWorker", _MetadataWorker):
            self.window._load_ddl()
            old_worker = _MetadataWorker.instances[-1]
            old_worker.running = False

            self.window._current_table = "new_table"
            self.window._load_ddl()
            new_worker = _MetadataWorker.instances[-1]

            old_worker.finish(
                True,
                SimpleNamespace(ddl="OLD", source="old", status="old"),
            )
            self.assertIs(self.window._ddl_worker, new_worker)
            self.assertEqual(self.window._current_ddl_text, "")

            new_worker.finish(
                True,
                SimpleNamespace(ddl="NEW", source="new", status="new"),
            )

        self.assertEqual(self.window._current_ddl_text, "NEW")

    def test_shutdown_waits_for_every_tracked_metadata_worker(self):
        first = _MetadataWorker()
        second = _MetadataWorker()
        first.running = True
        second.running = True
        self.window._background_workers.update((first, second))

        self.assertTrue(self.window._wait_for_background_workers())

        for worker in (first, second):
            self.assertTrue(worker.interruption_requested)
            self.assertTrue(worker.quit_called)
            self.assertEqual(len(worker.wait_calls), 1)

    def test_selecting_table_in_columns_mode_invalidates_previous_ddl(self):
        self.window._current_conn_id = "connection"
        self.window._current_database = "db"
        self.window._current_table = "old_table"
        self.window._current_info_mode = "table"
        self.window.tree_panel = SimpleNamespace(
            get_connection_config=lambda _connection_id: object()
        )
        self.window.set_status = lambda *_args: None

        with patch("ui.main_window._DdlWorker", _MetadataWorker), patch.object(
            self.window, "_load_table_columns"
        ):
            self.window._load_ddl()
            old_worker = _MetadataWorker.instances[-1]
            self.window._on_view_table_info("connection", "db", "new_table")
            old_worker.finish(
                True,
                SimpleNamespace(ddl="OLD TABLE DDL", source="old", status="old"),
            )

        self.assertEqual(self.window._current_ddl_text, "")
        self.assertEqual(self.window.ddl_text_edit.toPlainText(), "")
        self.assertEqual(self.window.ddl_status_label.text(), "等待加载 DDL")

    def test_real_thread_is_untracked_before_its_qobject_is_deleted(self):
        started = threading.Event()
        release = threading.Event()
        callback_threads = []
        deleted = []

        def get_columns(*_args):
            started.set()
            release.wait(2)
            return True, [{"name": "id"}]

        with patch(
            "ui.main_window.ConnectionManager.get_table_columns",
            side_effect=get_columns,
        ):
            worker = _ColumnsWorker(None, "db", "users", self.window)
            worker.destroyed.connect(lambda: deleted.append(True))
            self.window._background_worker_finished.connect(
                lambda _worker: callback_threads.append(QThread.currentThread())
            )
            self.window._track_background_worker(worker)
            worker.start()
            try:
                self.assertTrue(started.wait(1))
                self.assertIn(worker, self.window._background_workers)
                self.assertFalse(self.window._wait_for_background_workers(0))
            finally:
                release.set()
                self.assertTrue(worker.wait(2000))

        deadline = time.monotonic() + 2
        while worker in self.window._background_workers and time.monotonic() < deadline:
            self.app.processEvents()
        self.assertNotIn(worker, self.window._background_workers)
        self.assertEqual(callback_threads, [self.app.thread()])
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertTrue(deleted)
        self.assertTrue(self.window._wait_for_background_workers(0))


if __name__ == "__main__":
    unittest.main()
