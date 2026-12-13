"""连接缓存的线程生命周期回收。"""

import threading
import unittest
from unittest.mock import patch

from PySide6.QtCore import QThread

from core.connection_manager import ConnectionManager
from models.connection_config import ConnectionConfig


class FakeConn:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class ConnectionCachePruneTests(unittest.TestCase):
    def setUp(self):
        self._saved_connections = dict(ConnectionManager._active_connections)
        self._saved_locks = dict(ConnectionManager._connection_locks)
        self._saved_generations = dict(ConnectionManager._connection_generations)
        ConnectionManager._active_connections.clear()
        ConnectionManager._connection_locks.clear()
        ConnectionManager._connection_generations.clear()

    def tearDown(self):
        ConnectionManager._active_connections.clear()
        ConnectionManager._active_connections.update(self._saved_connections)
        ConnectionManager._connection_locks.clear()
        ConnectionManager._connection_locks.update(self._saved_locks)
        ConnectionManager._connection_generations.clear()
        ConnectionManager._connection_generations.update(self._saved_generations)

    def test_current_thread_reuses_a_live_owner_ref(self):
        owner_ref = ConnectionManager._current_thread_cache_owner_ref()

        self.assertIsNotNone(owner_ref())
        self.assertIs(owner_ref, ConnectionManager._current_thread_cache_owner_ref())

    def test_thread_exit_closes_its_cached_connection(self):
        result = {}

        def run():
            owner_ref = ConnectionManager._current_thread_cache_owner_ref()
            conn = FakeConn()
            key = ("thread-exit", owner_ref)
            ConnectionManager._active_connections[key] = conn
            result.update(owner_ref=owner_ref, conn=conn, key=key)

        thread = threading.Thread(target=run)
        thread.start()
        thread.join()

        self.assertIsNone(result["owner_ref"]())
        self.assertTrue(result["conn"].closed)
        self.assertNotIn(result["key"], ConnectionManager._active_connections)

    def test_qthread_exit_closes_its_cached_connection(self):
        result = {}

        class Worker(QThread):
            def run(self):
                owner_ref = ConnectionManager._current_thread_cache_owner_ref()
                conn = FakeConn()
                key = ("qthread-exit", owner_ref)
                ConnectionManager._active_connections[key] = conn
                result.update(owner_ref=owner_ref, conn=conn, key=key)

        worker = Worker()
        worker.start()
        self.assertTrue(worker.wait(2000))

        self.assertIsNone(result["owner_ref"]())
        self.assertTrue(result["conn"].closed)
        self.assertNotIn(result["key"], ConnectionManager._active_connections)

    def test_prune_keeps_connections_owned_by_running_threads(self):
        ready = threading.Event()
        release = threading.Event()
        keep = {}

        def hold():
            owner_ref = ConnectionManager._current_thread_cache_owner_ref()
            conn = FakeConn()
            key = ("running-thread", owner_ref)
            ConnectionManager._active_connections[key] = conn
            keep.update(owner_ref=owner_ref, conn=conn, key=key)
            ready.set()
            release.wait(timeout=2)

        for index in range(8):
            ConnectionManager._active_connections[("stale", index)] = FakeConn()

        thread = threading.Thread(target=hold)
        thread.start()
        self.assertTrue(ready.wait(timeout=2))
        try:
            removed = ConnectionManager._prune_dead_thread_connections()
            self.assertEqual(removed, 8)
            self.assertFalse(keep["conn"].closed)
            self.assertIn(keep["key"], ConnectionManager._active_connections)
            self.assertIsNotNone(keep["owner_ref"]())
        finally:
            release.set()
            thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertTrue(keep["conn"].closed)

    def test_prune_is_noop_below_threshold(self):
        conn = FakeConn()
        ConnectionManager._active_connections[("stale", 700001)] = conn

        self.assertEqual(ConnectionManager._prune_dead_thread_connections(), 0)
        self.assertFalse(conn.closed)

    def test_prune_tolerates_close_errors(self):
        class BadConn(FakeConn):
            def close(self):
                raise RuntimeError("socket already gone")

        for index in range(8):
            ConnectionManager._active_connections[("stale", index)] = BadConn()

        removed = ConnectionManager._prune_dead_thread_connections()

        self.assertEqual(removed, 8)
        self.assertEqual(len(ConnectionManager._active_connections), 0)

    def test_close_connection_removes_thread_scoped_entries(self):
        key = ("c5", 111)
        ConnectionManager._active_connections[key] = FakeConn()
        ConnectionManager._active_connections[("c5", 222)] = FakeConn()
        ConnectionManager._active_connections[("other", 333)] = FakeConn()
        lock = ConnectionManager._get_connection_lock(key)

        ConnectionManager.close_connection("c5")

        remaining = list(ConnectionManager._active_connections)
        self.assertEqual(remaining, [("other", 333)])
        self.assertIs(ConnectionManager._get_connection_lock(key), lock)

    def test_close_all_connections_closes_every_cached_connection(self):
        connections = [FakeConn(), FakeConn(), FakeConn()]
        ConnectionManager._active_connections.update({
            ("first", 1): connections[0],
            ("first", 2): connections[1],
            ("second", 3): connections[2],
        })

        ConnectionManager.close_all_connections()

        self.assertTrue(all(connection.closed for connection in connections))
        self.assertEqual(ConnectionManager._active_connections, {})

    def test_same_id_with_changed_endpoint_does_not_reuse_old_session(self):
        config = ConnectionConfig(id="reconfigured", host="before.example")
        first, second = FakeConn(), FakeConn()
        with patch("core.connection_manager._open_connection", side_effect=[first, second]), patch(
            "core.connection_manager._ping", return_value=None
        ) as ping:
            self.assertIs(ConnectionManager.get_or_open_connection(config), first)
            config.host = "after.example"
            self.assertIs(ConnectionManager.get_or_open_connection(config), second)
            self.assertTrue(first.closed)
            self.assertIs(ConnectionManager.get_or_open_connection(config), second)
            ping.assert_called_once_with(second, config)
        ConnectionManager.close_connection(config.id)
        self.assertTrue(second.closed)

    def test_concurrent_open_and_close_keeps_cache_mapping_safe(self):
        config = ConnectionConfig(id="concurrent-cache")
        start = threading.Event()
        workers_done = threading.Event()
        errors = []

        def worker():
            try:
                start.wait(timeout=2)
                for _ in range(40):
                    ConnectionManager.get_or_open_connection(config)
            except Exception as exc:
                errors.append(exc)

        def close_repeatedly():
            try:
                start.wait(timeout=2)
                while not workers_done.is_set():
                    ConnectionManager.close_connection(config.id)
                ConnectionManager.close_connection(config.id)
            except Exception as exc:
                errors.append(exc)
            ConnectionManager.close_connection(config.id)

        with patch("core.connection_manager._open_connection", side_effect=lambda _config: FakeConn()), patch(
            "core.connection_manager._ping", return_value=None
        ):
            workers = [threading.Thread(target=worker) for _ in range(8)]
            closer = threading.Thread(target=close_repeatedly)
            for thread in workers:
                thread.start()
            closer.start()
            start.set()
            for thread in workers:
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
            workers_done.set()
            closer.join(timeout=5)
            self.assertFalse(closer.is_alive())

        self.assertTrue(
            all(
                isinstance(error, RuntimeError)
                and "已断开" in str(error)
                for error in errors
            ),
            errors,
        )
        self.assertFalse(
            any(
                isinstance(key, tuple) and key[0] == config.id
                for key in ConnectionManager._active_connections
            )
        )

    def test_disconnect_during_open_does_not_recache_connection(self):
        config = ConnectionConfig(id="disconnect-during-open")
        open_started = threading.Event()
        continue_open = threading.Event()
        result = {}

        class Worker(QThread):
            def run(self):
                ConnectionManager.retain_current_thread_connection_owner(self)
                result["thread_ident"] = threading.get_ident()
                result["owner_ref"] = (
                    ConnectionManager._current_thread_cache_owner_ref()
                )
                try:
                    result["connection"] = ConnectionManager.get_or_open_connection(
                        config
                    )
                except Exception as exc:
                    result["error"] = exc

        connection = FakeConn()

        def open_connection(_config):
            open_started.set()
            self.assertTrue(continue_open.wait(timeout=2))
            return connection

        worker = Worker()
        with patch(
            "core.connection_manager._open_connection",
            side_effect=open_connection,
        ), patch("core.connection_manager._ping", return_value=None):
            worker.start()
            self.assertTrue(open_started.wait(timeout=2))
            ConnectionManager.close_connection(config.id)
            continue_open.set()
            self.assertTrue(worker.wait(2000))

        try:
            self.assertIsInstance(result.get("error"), RuntimeError)
            self.assertTrue(connection.closed)
            self.assertFalse(
                any(
                    isinstance(key, tuple) and key[0] == config.id
                    for key in ConnectionManager._active_connections
                )
            )
        finally:
            ConnectionManager._release_persistent_thread_owner(
                result["thread_ident"], result["owner_ref"]
            )


if __name__ == "__main__":
    unittest.main()
