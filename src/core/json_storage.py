"""Crash-safe JSON persistence with a validated recovery copy."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from typing import Any


_locks_guard = threading.Lock()
_path_locks: dict[str, threading.RLock] = {}


def _path_lock(path: str) -> threading.RLock:
    normalized = os.path.abspath(path).casefold()
    with _locks_guard:
        return _path_locks.setdefault(normalized, threading.RLock())


def _read_valid_json(path: str, validator: Callable[[Any], bool]):
    with open(path, "r", encoding="utf-8") as source:
        payload = json.load(source)
    if not validator(payload):
        raise ValueError("JSON 数据结构不符合预期")
    return payload


def _write_one(path: str, encoded: str) -> None:
    temp_path = path + ".tmp"
    try:
        with open(temp_path, "w", encoding="utf-8", newline="") as target:
            target.write(encoded)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temp_path, path)
    finally:
        try:
            os.unlink(temp_path)
        except FileNotFoundError:
            pass


def atomic_write_json(path: str, payload: Any) -> None:
    """Atomically update both the primary file and its validated backup."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    with _path_lock(path):
        _write_one(path, encoded)
        _write_one(path + ".bak", encoded)


def load_json_with_recovery(
    path: str,
    default: Any,
    validator: Callable[[Any], bool],
) -> tuple[Any, str]:
    """Load primary JSON, or restore it from the backup when damaged."""
    with _path_lock(path):
        if not os.path.exists(path):
            backup_path = path + ".bak"
            if not os.path.exists(backup_path):
                return default, "missing"
            try:
                recovered = _read_valid_json(backup_path, validator)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                return default, "unrecoverable"
            atomic_write_json(path, recovered)
            return recovered, "backup"
        try:
            return _read_valid_json(path, validator), "primary"
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            backup_path = path + ".bak"
            try:
                recovered = _read_valid_json(backup_path, validator)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                return default, "unrecoverable"
            atomic_write_json(path, recovered)
            return recovered, "backup"
