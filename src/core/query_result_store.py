"""Disk-backed storage for large query results."""

from __future__ import annotations

import os
import pickle
import struct
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


_LENGTH = struct.Struct(">Q")
_BATCH_INDEX = struct.Struct(">Q")
_NONCE_SIZE = 12
_TEMP_PREFIX = "db_query_tool_"
_TEMP_SUFFIX = ".rows"


def _acquire_result_file_lock(handle, nonblocking: bool = False) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            mode = msvcrt.LK_NBLCK if nonblocking else msvcrt.LK_LOCK
            msvcrt.locking(handle.fileno(), mode, 1)
        else:
            import fcntl

            flags = fcntl.LOCK_EX
            if nonblocking:
                flags |= fcntl.LOCK_NB
            fcntl.flock(handle.fileno(), flags)
        return True
    except OSError:
        if nonblocking:
            return False
        raise


def _release_result_file_lock(handle) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def cleanup_stale_query_result_files(max_age_seconds: int = 24 * 60 * 60) -> int:
    """Delete abandoned encrypted result files without touching active sessions."""
    removed = 0
    cutoff = time.time() - max(0, int(max_age_seconds))
    try:
        names = os.listdir(tempfile.gettempdir())
    except OSError:
        return 0
    for name in names:
        if not (name.startswith(_TEMP_PREFIX) and name.endswith(_TEMP_SUFFIX)):
            continue
        path = os.path.join(tempfile.gettempdir(), name)
        lock_path = path + ".lock"
        lock_file = None
        lock_acquired = False
        remove_lock_file = False
        try:
            if os.path.getmtime(path) > cutoff:
                continue
            if os.path.exists(lock_path):
                lock_file = open(lock_path, "r+b")
                if not _acquire_result_file_lock(lock_file, nonblocking=True):
                    continue
                lock_acquired = True
            if os.path.getmtime(path) <= cutoff:
                os.unlink(path)
                removed += 1
                remove_lock_file = lock_file is not None
        except OSError:
            continue
        finally:
            if lock_file is not None:
                if lock_acquired:
                    _release_result_file_lock(lock_file)
                lock_file.close()
            if remove_lock_file:
                try:
                    os.unlink(lock_path)
                except OSError:
                    pass
    return removed


class QueryResultStore:
    """Keep small results in memory and spool larger ones to an encrypted file."""

    def __init__(self, preview_limit: int):
        self._path = ""
        self._writer = None
        self._lock_path = ""
        self._lock_file = None
        self._lock = threading.RLock()
        self._cipher = None
        self.preview_limit = max(0, int(preview_limit))
        self.preview_rows: list[list] = []
        self.columns: list[str] = []
        self.total_count = 0
        self._updates: dict[tuple[int, int], object] = {}
        self._batch_count = 0
        self._closed = False
        self._finalized = False
        self._active_readers = 0

    @staticmethod
    def _normalize_row(row) -> list:
        return [
            bytes(value)
            if isinstance(value, (bytearray, memoryview))
            else value
            for value in row
        ]

    @staticmethod
    def _make_row_pickle_safe(row: list) -> list:
        return [
            bytes(value)
            if isinstance(value, (bytearray, memoryview))
            else
            value
            if value is None or isinstance(value, (bool, int, float, str, bytes))
            else str(value)
            for value in row
        ]

    def append_batch(self, rows: Iterable) -> None:
        with self._lock:
            if self._closed or self._finalized:
                raise RuntimeError("查询结果存储已关闭")
            normalized_batch = []
            for row in rows:
                normalized_batch.append(self._normalize_row(row))
            if not normalized_batch:
                return

            spills_to_disk = (
                self._writer is not None
                or self.total_count + len(normalized_batch) > self.preview_limit
            )
            if spills_to_disk:
                if self._writer is None:
                    self._start_spooling()
                    if self.preview_rows:
                        self._write_batch(self.preview_rows)
                self._write_batch(normalized_batch)
            else:
                self._stabilize_unpickleable_rows(normalized_batch)

            preview_capacity = self.preview_limit - len(self.preview_rows)
            if preview_capacity > 0:
                self.preview_rows.extend(normalized_batch[:preview_capacity])
            self.total_count += len(normalized_batch)

    def _start_spooling(self) -> None:
        descriptor, path = tempfile.mkstemp(
            prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX
        )
        writer = None
        lock_descriptor = None
        lock_file = None
        lock_path = path + ".lock"
        lock_acquired = False
        try:
            writer = os.fdopen(descriptor, "wb")
            descriptor = None
            cipher = AESGCM(AESGCM.generate_key(bit_length=256))
            lock_descriptor = os.open(
                lock_path,
                os.O_CREAT | os.O_EXCL | os.O_RDWR,
                0o600,
            )
            lock_file = os.fdopen(lock_descriptor, "r+b")
            lock_descriptor = None
            lock_file.write(b"\0")
            lock_file.flush()
            lock_file.seek(0)
            if not _acquire_result_file_lock(lock_file):
                raise OSError("无法锁定查询结果临时文件")
            lock_acquired = True
        except Exception:
            if writer is not None:
                writer.close()
            elif descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            if lock_file is not None:
                if lock_acquired:
                    _release_result_file_lock(lock_file)
                lock_file.close()
            if lock_descriptor is not None:
                try:
                    os.close(lock_descriptor)
                except OSError:
                    pass
            try:
                os.unlink(path)
            except OSError:
                pass
            try:
                os.unlink(lock_path)
            except OSError:
                pass
            raise
        self._path = path
        self._writer = writer
        self._lock_path = lock_path
        self._lock_file = lock_file
        self._cipher = cipher

    def _stabilize_unpickleable_rows(self, rows: list[list]) -> None:
        try:
            pickle.dumps(rows, pickle.HIGHEST_PROTOCOL)
        except Exception:
            for index, row in enumerate(rows):
                try:
                    pickle.dumps(row, pickle.HIGHEST_PROTOCOL)
                except Exception:
                    rows[index] = self._make_row_pickle_safe(row)

    def _write_batch(self, rows: list[list]) -> None:
        try:
            serialized = pickle.dumps(rows, pickle.HIGHEST_PROTOCOL)
        except Exception:
            self._stabilize_unpickleable_rows(rows)
            serialized = pickle.dumps(rows, pickle.HIGHEST_PROTOCOL)
        nonce = os.urandom(_NONCE_SIZE)
        encrypted = self._cipher.encrypt(
            nonce,
            serialized,
            _BATCH_INDEX.pack(self._batch_count),
        )
        payload = nonce + encrypted
        self._writer.write(_LENGTH.pack(len(payload)) + payload)
        self._batch_count += 1

    def finalize(self, columns: Iterable[str], total_count: int | None = None):
        with self._lock:
            if self._closed or self._finalized:
                return
            self.columns = [str(column) for column in columns]
            if total_count is not None:
                self.total_count = int(total_count)
            if self._writer is not None:
                self._writer.flush()
                self._writer.close()
                self._writer = None
            self._finalized = True

    def update_value(self, row_index: int, column_index: int, value) -> None:
        """Overlay an edited cell without rewriting the disk-backed result."""
        if row_index < 0 or column_index < 0:
            raise IndexError("查询结果单元格索引无效")
        with self._lock:
            if self._closed:
                raise RuntimeError("查询结果存储已关闭")
            if row_index >= self.total_count or column_index >= len(self.columns):
                raise IndexError("查询结果单元格索引超出范围")
            self._updates[(row_index, column_index)] = value

    def iter_rows(self) -> Iterator[list]:
        with self._lock:
            if self._closed:
                raise RuntimeError("查询结果存储已关闭，请重新查询")
            self._active_readers += 1
        try:
            yield from self._iter_rows_snapshot()
        finally:
            with self._lock:
                self._active_readers -= 1
                if self._closed and self._active_readers == 0:
                    self._dispose()

    def _iter_rows_snapshot(self) -> Iterator[list]:
        with self._lock:
            if self._writer is not None:
                self._writer.flush()
            path = self._path
            expected_count = self.total_count
            expected_batches = self._batch_count
            memory_rows = (
                [list(row) for row in self.preview_rows]
                if not path
                else None
            )
            updates_by_row = {}
            for (row_index, column_index), value in self._updates.items():
                updates_by_row.setdefault(row_index, {})[column_index] = value
        if memory_rows is not None:
            if len(memory_rows) != expected_count:
                raise RuntimeError("查询结果临时文件不完整")
            for row_index, row in enumerate(memory_rows):
                for column_index, value in updates_by_row.get(row_index, {}).items():
                    if column_index < len(row):
                        row[column_index] = value
                yield row
            return
        try:
            with open(path, "rb") as source:
                file_size = os.fstat(source.fileno()).st_size
                row_index = 0
                batch_index = 0
                while True:
                    length_data = source.read(_LENGTH.size)
                    if not length_data:
                        break
                    if len(length_data) != _LENGTH.size:
                        raise RuntimeError("查询结果临时文件不完整")
                    payload_length = _LENGTH.unpack(length_data)[0]
                    if payload_length > file_size - source.tell():
                        raise RuntimeError("查询结果临时文件不完整")
                    payload = source.read(payload_length)
                    if len(payload) != payload_length:
                        raise RuntimeError("查询结果临时文件不完整")
                    if len(payload) <= _NONCE_SIZE:
                        raise RuntimeError("查询结果临时文件不完整")
                    nonce = payload[:_NONCE_SIZE]
                    try:
                        serialized = self._cipher.decrypt(
                            nonce,
                            payload[_NONCE_SIZE:],
                            _BATCH_INDEX.pack(batch_index),
                        )
                    except InvalidTag as exc:
                        raise RuntimeError(
                            "查询结果临时文件完整性校验失败"
                        ) from exc
                    for row in pickle.loads(serialized):
                        for column_index, value in updates_by_row.get(
                            row_index, {}
                        ).items():
                            if column_index < len(row):
                                row[column_index] = value
                        yield row
                        row_index += 1
                    batch_index += 1
                if (
                    row_index != expected_count
                    or batch_index != expected_batches
                ):
                    raise RuntimeError("查询结果临时文件不完整")
        except FileNotFoundError as exc:
            raise RuntimeError("查询结果临时文件不可用") from exc

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._active_readers == 0:
                self._dispose()

    def _dispose(self):
        with self._lock:
            writer = self._writer
            self._writer = None
            path = self._path
            self._path = ""
            lock_file = self._lock_file
            self._lock_file = None
            lock_path = self._lock_path
            self._lock_path = ""
            self._cipher = None
            self.preview_rows.clear()
            self._updates.clear()
        if writer is not None:
            try:
                writer.close()
            except Exception:
                pass
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
        if lock_file is not None:
            _release_result_file_lock(lock_file)
            try:
                lock_file.close()
            except OSError:
                pass
        if lock_path:
            try:
                os.unlink(lock_path)
            except OSError:
                pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
