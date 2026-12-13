import json
import tempfile
import unittest
from pathlib import Path

from core.json_storage import atomic_write_json, load_json_with_recovery


def _valid(payload):
    return isinstance(payload, dict) and isinstance(payload.get("items"), list)


class JsonStorageTests(unittest.TestCase):
    def test_atomic_write_creates_matching_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "connections.json"
            payload = {"version": "1.0", "items": [{"id": "1"}]}
            atomic_write_json(str(path), payload)
            self.assertEqual(json.loads(path.read_text("utf-8")), payload)
            self.assertEqual(json.loads((Path(str(path) + ".bak")).read_text("utf-8")), payload)

    def test_corrupt_primary_recovers_from_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "connections.json"
            payload = {"version": "1.0", "items": [{"id": "1"}]}
            atomic_write_json(str(path), payload)
            path.write_text("{broken", encoding="utf-8")
            loaded, source = load_json_with_recovery(str(path), {"items": []}, _valid)
            self.assertEqual(source, "backup")
            self.assertEqual(loaded, payload)
            self.assertEqual(json.loads(path.read_text("utf-8")), payload)

    def test_missing_primary_recovers_from_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "connections.json"
            payload = {"version": "1.0", "items": []}
            atomic_write_json(str(path), payload)
            path.unlink()
            loaded, source = load_json_with_recovery(str(path), {"items": []}, _valid)
            self.assertEqual((loaded, source), (payload, "backup"))
            self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
