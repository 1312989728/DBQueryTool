import unittest
import os
import pickle
import subprocess
import sys
import tempfile
import threading
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from core.query_result_store import (
    QueryResultStore,
    cleanup_stale_query_result_files,
)


class QueryResultStoreTests(unittest.TestCase):
    def test_small_result_stays_in_memory_without_creating_a_temp_file(self):
        store = QueryResultStore(preview_limit=3)
        try:
            store.append_batch([[1, "first"]])
            store.append_batch([[2, "second"]])
            store.finalize(["id", "value"])

            self.assertEqual(store._path, "")
            self.assertIsNone(store._writer)
            self.assertIsNone(store._cipher)
            self.assertEqual(
                list(store.iter_rows()), [[1, "first"], [2, "second"]]
            )
        finally:
            store.close()

    def test_crossing_preview_limit_spills_memory_rows_and_preserves_edits(self):
        store = QueryResultStore(preview_limit=2)
        try:
            store.append_batch([[1, "first"], [2, "second"]])
            self.assertEqual(store._path, "")

            store.append_batch([[3, "third"], [4, "fourth"]])
            path = Path(store._path)
            self.assertTrue(path.exists())
            self.assertEqual(store.preview_rows, [[1, "first"], [2, "second"]])

            store.finalize(["id", "value"])
            store.update_value(0, 1, "edited")
            store.update_value(3, 1, "also edited")
            self.assertEqual(
                list(store.iter_rows()),
                [[1, "edited"], [2, "second"], [3, "third"], [4, "also edited"]],
            )
        finally:
            store.close()

    def test_serializes_a_normal_batch_once(self):
        store = QueryResultStore(preview_limit=0)
        original_dumps = pickle.dumps
        try:
            with patch(
                "core.query_result_store.pickle.dumps", wraps=original_dumps
            ) as dumps:
                store.append_batch([[index, f"row-{index}"] for index in range(250)])
            self.assertEqual(dumps.call_count, 1)
        finally:
            store.close()

    def test_unpickleable_driver_values_are_stabilized_on_fallback(self):
        class DriverLob:
            def __reduce__(self):
                raise TypeError("not pickleable")

            def __str__(self):
                return "LOB content"

        store = QueryResultStore(preview_limit=1)
        try:
            store.append_batch([[Decimal("1.25"), DriverLob()]])
            store.finalize(["amount", "lob"])
            self.assertEqual(list(store.iter_rows()), [["1.25", "LOB content"]])
        finally:
            store.close()

    def test_binary_memoryview_is_preserved_as_bytes(self):
        store = QueryResultStore(preview_limit=1)
        try:
            store.append_batch([[memoryview(b"\x00\xff\x80")]])
            store.finalize(["payload"])

            self.assertEqual(list(store.iter_rows()), [[b"\x00\xff\x80"]])
        finally:
            store.close()

    def test_mutable_binary_values_are_stabilized_when_appended(self):
        store = QueryResultStore(preview_limit=1)
        source = bytearray(b"\x00\xff\x80")
        try:
            store.append_batch([[source]])
            source[0] = 1
            store.finalize(["payload"])

            self.assertEqual(list(store.iter_rows()), [[b"\x00\xff\x80"]])
        finally:
            store.close()

    def test_stale_cleanup_removes_abandoned_result_files(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "core.query_result_store.tempfile.gettempdir",
                return_value=directory,
            ):
                descriptor, path = tempfile.mkstemp(
                    prefix="db_query_tool_", suffix=".rows"
                )
                os.close(descriptor)
                os.utime(path, (1, 1))

                self.assertEqual(cleanup_stale_query_result_files(0), 1)
                self.assertFalse(Path(path).exists())

    def test_stale_cleanup_preserves_active_result_files(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "core.query_result_store.tempfile.gettempdir",
                return_value=directory,
            ):
                store = QueryResultStore(preview_limit=0)
                try:
                    store.append_batch([["active"]])
                    path = Path(store._path)
                    lock_path = Path(store._lock_path)
                    os.utime(path, (1, 1))

                    self.assertEqual(cleanup_stale_query_result_files(0), 0)
                    self.assertTrue(path.exists())
                    self.assertTrue(lock_path.exists())
                finally:
                    store.close()

                self.assertFalse(path.exists())
                self.assertFalse(lock_path.exists())

    def test_stale_cleanup_preserves_files_locked_by_another_process(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "core.query_result_store.tempfile.gettempdir",
                return_value=directory,
            ):
                store = QueryResultStore(preview_limit=0)
                try:
                    store.append_batch([["active in another process"]])
                    path = Path(store._path)
                    os.utime(path, (1, 1))
                    cleanup_script = (
                        "import sys; "
                        "import core.query_result_store as store; "
                        "store.tempfile.gettempdir = lambda: sys.argv[1]; "
                        "print(store.cleanup_stale_query_result_files(0))"
                    )
                    completed = subprocess.run(
                        [sys.executable, "-c", cleanup_script, directory],
                        check=True,
                        capture_output=True,
                        text=True,
                        cwd=Path(__file__).resolve().parents[1],
                    )

                    self.assertEqual(completed.stdout.strip(), "0")
                    self.assertTrue(path.exists())
                finally:
                    store.close()

    def test_preview_full_iteration_encryption_and_cleanup(self):
        rows = [["中文秘密", 1], [None, 2], ["第三行", 3]]
        store = QueryResultStore(preview_limit=2)
        try:
            store.append_batch(rows[:2])
            self.assertEqual(store._path, "")
            store.append_batch(rows[2:])
            path = Path(store._path)
            store.finalize(["名称", "序号"])
            self.assertEqual(store.preview_rows, rows[:2])
            self.assertEqual(store.total_count, 3)
            self.assertEqual(list(store.iter_rows()), rows)
            self.assertNotIn("中文秘密".encode("utf-8"), path.read_bytes())
        finally:
            store.close()
        self.assertFalse(path.exists())

    def test_truncated_complete_batch_is_reported(self):
        store = QueryResultStore(preview_limit=0)
        try:
            store.append_batch([[1]])
            path = Path(store._path)
            store.append_batch([[2]])
            store.finalize(["value"])
            payload_length = int.from_bytes(path.read_bytes()[:8], "big")
            path.write_bytes(path.read_bytes()[:8 + payload_length])

            with self.assertRaisesRegex(RuntimeError, "不完整"):
                list(store.iter_rows())
        finally:
            store.close()

    def test_missing_result_file_is_reported_instead_of_returning_empty(self):
        store = QueryResultStore(preview_limit=0)
        try:
            store.append_batch([[1]])
            path = Path(store._path)
            store.finalize(["value"])
            path.unlink()

            with self.assertRaisesRegex(RuntimeError, "临时文件不可用"):
                list(store.iter_rows())
        finally:
            store.close()

    def test_reordered_batches_fail_authenticated_order_check(self):
        store = QueryResultStore(preview_limit=0)
        try:
            store.append_batch([[1]])
            store.append_batch([[2]])
            path = Path(store._path)
            store.finalize(["value"])
            payload = path.read_bytes()
            first_end = 8 + int.from_bytes(payload[:8], "big")
            path.write_bytes(payload[first_end:] + payload[:first_end])

            with self.assertRaisesRegex(RuntimeError, "完整性校验失败"):
                list(store.iter_rows())
        finally:
            store.close()

    def test_large_result_keeps_only_preview_in_memory(self):
        total = 5000
        store = QueryResultStore(preview_limit=1000)
        try:
            for start in range(0, total, 250):
                store.append_batch(
                    [[index, f"记录{index}"] for index in range(start, start + 250)]
                )
            store.finalize(["序号", "名称"])
            self.assertEqual(store.total_count, total)
            self.assertEqual(len(store.preview_rows), 1000)
            self.assertEqual(sum(1 for _ in store.iter_rows()), total)
        finally:
            store.close()

    def test_cell_update_overlay_updates_export_iteration(self):
        store = QueryResultStore(preview_limit=1)
        try:
            store.append_batch([[1, "old"], [2, "unchanged"]])
            store.finalize(["id", "value"])
            store.update_value(0, 1, "new")
            self.assertEqual(
                list(store.iter_rows()), [[1, "new"], [2, "unchanged"]]
            )
        finally:
            store.close()

    def test_cell_update_overlay_rejects_invalid_indexes(self):
        store = QueryResultStore(preview_limit=1)
        try:
            store.append_batch([[1]])
            store.finalize(["id"])
            with self.assertRaises(IndexError):
                store.update_value(1, 0, 2)
            with self.assertRaises(IndexError):
                store.update_value(0, 1, 2)
        finally:
            store.close()

    def test_closed_store_cannot_be_mistaken_for_empty_result(self):
        for preview_limit in (0, 10):
            with self.subTest(preview_limit=preview_limit):
                store = QueryResultStore(preview_limit)
                store.append_batch([[1]])
                store.finalize(["id"])
                store.close()
                with self.assertRaisesRegex(RuntimeError, "已关闭"):
                    list(store.iter_rows())

    def test_active_readers_finish_after_store_close_then_release_files(self):
        store = QueryResultStore(0)
        store.append_batch([[1]])
        store.append_batch([[2]])
        store.finalize(["id"])
        path = Path(store._path)
        lock_path = Path(store._lock_path)
        first = store.iter_rows()
        second = store.iter_rows()
        try:
            self.assertEqual(next(first), [1])
            self.assertEqual(next(second), [1])
            store.close()
            self.assertTrue(path.exists())
            self.assertTrue(lock_path.exists())
            self.assertEqual(list(first), [[2]])
            self.assertTrue(path.exists())
            self.assertEqual(list(second), [[2]])
            self.assertFalse(path.exists())
            self.assertFalse(lock_path.exists())
            self.assertIsNone(store._cipher)
        finally:
            first.close()
            second.close()
            store.close()

    def test_abandoned_reader_releases_closed_store_on_iterator_close(self):
        store = QueryResultStore(0)
        store.append_batch([[1], [2]])
        store.finalize(["id"])
        path = Path(store._path)
        reader = store.iter_rows()
        try:
            self.assertEqual(next(reader), [1])
            store.close()
        finally:
            reader.close()
            store.close()
        self.assertFalse(path.exists())
        self.assertEqual(store._active_readers, 0)

    def test_memory_snapshot_survives_close_and_releases_preview(self):
        store = QueryResultStore(10)
        store.append_batch([[1], [2]])
        store.finalize(["id"])
        reader = store.iter_rows()
        try:
            self.assertEqual(next(reader), [1])
            store.close()
            self.assertEqual(list(reader), [[2]])
            self.assertEqual(store.preview_rows, [])
        finally:
            reader.close()
            store.close()

    def test_corrupt_huge_batch_length_fails_before_allocation(self):
        store = QueryResultStore(0)
        try:
            store.append_batch([[1]])
            store.finalize(["id"])
            path = Path(store._path)
            payload = path.read_bytes()
            path.write_bytes((2**64 - 1).to_bytes(8, "big") + payload[8:])
            with self.assertRaisesRegex(RuntimeError, "不完整"):
                list(store.iter_rows())
            self.assertEqual(store._active_readers, 0)
        finally:
            store.close()

    def test_background_reader_completes_while_main_thread_closes_store(self):
        store = QueryResultStore(0)
        store.append_batch([[1]])
        store.append_batch([[2]])
        store.finalize(["id"])
        path = Path(store._path)
        started = threading.Event()
        release = threading.Event()
        rows = []
        errors = []

        def read():
            try:
                for row in store.iter_rows():
                    rows.append(row)
                    if len(rows) == 1:
                        started.set()
                        release.wait(2)
            except Exception as exc:
                errors.append(exc)

        reader = threading.Thread(target=read)
        reader.start()
        try:
            self.assertTrue(started.wait(1))
            store.close()
            self.assertTrue(path.exists())
        finally:
            release.set()
            reader.join(2)
            store.close()
        self.assertFalse(reader.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(rows, [[1], [2]])
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
