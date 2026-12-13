"""Bounded, short-lived metadata snapshots for successive object searches."""

import hashlib
import json
import threading
import time
from collections import OrderedDict


def connection_metadata_key(config):
    serialized = json.dumps(config.to_dict(), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).digest()


class MetadataCache:
    def __init__(self, ttl_seconds=60, max_entries=256, max_names=100_000, clock=time.monotonic):
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._max_names = max_names
        self._clock = clock
        self._entries = OrderedDict()
        self._name_count = 0
        self._generation = 0
        self._lock = threading.Lock()

    def clear(self):
        with self._lock:
            self._generation += 1
            self._entries.clear()
            self._name_count = 0

    def read(self, key, loader):
        with self._lock:
            now = self._clock()
            expired = [entry_key for entry_key, (expiry, _) in self._entries.items()
                       if expiry <= now]
            for entry_key in expired:
                _, names = self._entries.pop(entry_key)
                self._name_count -= len(names)
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return True, list(cached[1])
            generation = self._generation

        ok, result = loader()
        if not ok:
            return ok, result
        names = tuple(str(name) for name in result)
        with self._lock:
            if generation == self._generation and len(names) <= self._max_names:
                previous = self._entries.pop(key, None)
                if previous is not None:
                    self._name_count -= len(previous[1])
                self._entries[key] = (self._clock() + self._ttl, names)
                self._name_count += len(names)
                while (len(self._entries) > self._max_entries
                       or self._name_count > self._max_names):
                    _, (_, evicted) = self._entries.popitem(last=False)
                    self._name_count -= len(evicted)
        return True, list(names)
