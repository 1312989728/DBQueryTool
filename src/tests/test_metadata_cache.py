import unittest
from unittest.mock import Mock

from core.metadata_cache import MetadataCache, connection_metadata_key
from models.connection_config import ConnectionConfig


class MetadataCacheTests(unittest.TestCase):
    def test_success_is_cached_until_expiry_and_returned_as_independent_lists(self):
        now = [10]
        cache = MetadataCache(ttl_seconds=5, clock=lambda: now[0])
        loader = Mock(return_value=(True, ["users"]))
        ok, names = cache.read("key", loader)
        self.assertTrue(ok)
        names.append("mutated")
        self.assertEqual(cache.read("key", loader), (True, ["users"]))
        self.assertEqual(loader.call_count, 1)
        now[0] = 15
        cache.read("key", loader)
        self.assertEqual(loader.call_count, 2)

    def test_failed_reads_are_retried(self):
        cache = MetadataCache()
        loader = Mock(side_effect=[(False, "offline"), (True, ["users"])])
        self.assertEqual(cache.read("key", loader), (False, "offline"))
        self.assertEqual(cache.read("key", loader), (True, ["users"]))
        self.assertEqual(loader.call_count, 2)

    def test_clear_during_load_prevents_stale_snapshot_from_being_cached(self):
        cache = MetadataCache()

        def load_then_invalidate():
            cache.clear()
            return True, ["old"]

        cache.read("key", load_then_invalidate)
        loader = Mock(return_value=(True, ["new"]))
        self.assertEqual(cache.read("key", loader), (True, ["new"]))
        loader.assert_called_once()

    def test_name_budget_evicts_least_recently_used_entries(self):
        cache = MetadataCache(max_names=3)
        loader = Mock(return_value=(True, ["a", "b"]))
        cache.read("first", loader)
        cache.read("second", loader)
        cache.read("second", loader)
        self.assertEqual(loader.call_count, 2)
        cache.read("first", loader)
        self.assertEqual(loader.call_count, 3)

    def test_entry_budget_applies_even_to_empty_results(self):
        cache = MetadataCache(max_entries=1)
        loader = Mock(return_value=(True, []))
        cache.read("first", loader)
        cache.read("second", loader)
        cache.read("first", loader)
        self.assertEqual(loader.call_count, 3)

    def test_oversized_snapshot_is_returned_without_retaining_it(self):
        cache = MetadataCache(max_names=1)
        loader = Mock(return_value=(True, ["a", "b"]))
        self.assertEqual(cache.read("key", loader), (True, ["a", "b"]))
        cache.read("key", loader)
        self.assertEqual(loader.call_count, 2)

    def test_connection_identity_changes_when_server_or_credentials_change(self):
        config = ConnectionConfig(id="db", host="first", encrypted_password="secret")
        first = connection_metadata_key(config)
        config.host = "second"
        second = connection_metadata_key(config)
        config.encrypted_password = "new secret"
        third = connection_metadata_key(config)
        self.assertNotEqual(first, second)
        self.assertNotEqual(second, third)
        self.assertEqual(len(first), 32)


if __name__ == "__main__":
    unittest.main()
