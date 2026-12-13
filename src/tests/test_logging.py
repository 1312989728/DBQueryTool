import unittest

from core.logging_utils import redact_text, sql_fingerprint


class LoggingSafetyTests(unittest.TestCase):
    def test_passwords_and_connection_urls_are_redacted(self):
        source = "password=Secret123;PWD={OtherSecret}; mysql://user:UrlSecret@host/db"
        redacted = redact_text(source)
        for secret in ("Secret123", "OtherSecret", "UrlSecret"):
            self.assertNotIn(secret, redacted)
        self.assertIn("<redacted>", redacted)

    def test_sql_fingerprint_is_stable_without_returning_sql(self):
        sql = "SELECT *\nFROM users WHERE phone = '13800000000'"
        fingerprint = sql_fingerprint(sql)
        self.assertEqual(len(fingerprint), 64)
        self.assertNotIn("13800000000", fingerprint)
        self.assertEqual(
            fingerprint,
            sql_fingerprint("SELECT   * FROM users WHERE phone = '13800000000'"),
        )


if __name__ == "__main__":
    unittest.main()
