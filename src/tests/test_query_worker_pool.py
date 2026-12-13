import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThread, Qt
from PySide6.QtWidgets import QApplication

from core.connection_manager import ConnectionManager, QueryExecutionResult
from models.connection_config import ConnectionConfig
from ui.query_tab import _QUERY_THREAD_POOL, _QueryWorker


class _Cursor:
    rowcount = -1

    def __init__(self):
        self.description = None
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        if sql.startswith("SELECT"):
            self.description = [("value",)]
            self._rows = [(1,)]

    def fetchmany(self, size):
        rows, self._rows = self._rows, []
        return rows


class _Connection:
    def cursor(self):
        return _Cursor()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


class QueryWorkerPoolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _run_query(self, config):
        parent = QObject()
        worker = _QueryWorker(config, "db", "SELECT 1", parent)
        signals = worker._signals
        finished = threading.Event()
        results = []

        def on_finished(ok, payload):
            results.append((ok, payload))
            if isinstance(payload, QueryExecutionResult) and payload.row_source:
                payload.row_source.close()
            finished.set()

        worker.finished_signal.connect(on_finished, Qt.ConnectionType.QueuedConnection)
        worker.start()
        deadline = time.monotonic() + 5
        while not finished.is_set() and time.monotonic() < deadline:
            self.app.processEvents()
            QThread.msleep(1)
        self.assertTrue(finished.is_set(), "query worker did not finish in time")
        self.assertTrue(worker.wait(5000))
        while _QUERY_THREAD_POOL.activeThreadCount():
            QThread.msleep(1)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertNotIn(signals, parent.children())
        self.assertTrue(results[0][0], results[0][1])

    def test_sequential_queries_reuse_thread_local_connection(self):
        config = ConnectionConfig(id="query-worker-pool-test", db_type="mysql")
        opened = []

        def open_connection(_config):
            opened.append(threading.get_ident())
            return _Connection()

        try:
            with patch(
                "core.connection_manager._open_connection",
                side_effect=open_connection,
            ), patch("core.connection_manager._ping"):
                self._run_query(config)
                self._run_query(config)

            self.assertEqual(len(opened), 1, opened)
        finally:
            ConnectionManager.close_connection(config.id)

    def test_cancel_queued_query_finishes_and_releases_signals(self):
        parent = QObject()
        worker = _QueryWorker(
            ConnectionConfig(id="queued-cancel-test", db_type="mysql"),
            "db",
            "SELECT 1",
            parent,
        )
        signals = worker._signals
        results = []
        worker.finished_signal.connect(lambda ok, payload: results.append((ok, payload)))
        worker._state = "queued"

        class Pool:
            def tryTake(self, _worker):
                return True

        with patch("ui.query_tab._QUERY_THREAD_POOL", Pool()):
            worker.request_cancel()

        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertTrue(worker.wait(0))
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0][0])
        self.assertNotIn(signals, parent.children())


if __name__ == "__main__":
    unittest.main()
