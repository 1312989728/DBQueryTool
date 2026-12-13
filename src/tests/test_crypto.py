import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

from core import crypto_utils


class PasswordProtectionTests(unittest.TestCase):
    def test_round_trip_does_not_expose_plaintext(self):
        plain = "中文-Production-Password-123"
        encrypted = crypto_utils.encrypt_password(plain)
        self.assertNotIn(plain, encrypted)
        self.assertEqual(crypto_utils.decrypt_password(encrypted), plain)
        if crypto_utils._is_windows():
            self.assertTrue(encrypted.startswith("dpapi:v1:"))

    @unittest.skipUnless(crypto_utils._is_windows(), "DPAPI migration is Windows-only")
    def test_legacy_fernet_value_migrates_to_dpapi(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "fernet.key"
            key = Fernet.generate_key()
            key_path.write_bytes(key)
            legacy = Fernet(key).encrypt("旧密码".encode("utf-8")).decode("ascii")
            with patch.object(crypto_utils, "KEY_FILE", str(key_path)):
                migrated, changed = crypto_utils.migrate_encrypted_password(legacy)
                self.assertTrue(changed)
                self.assertTrue(migrated.startswith("dpapi:v1:"))
                self.assertEqual(crypto_utils.decrypt_password(migrated), "旧密码")


if __name__ == "__main__":
    unittest.main()
