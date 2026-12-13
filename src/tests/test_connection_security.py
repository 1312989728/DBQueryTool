import unittest

from core.connection_manager import _build_sqlserver_connection_string
from models.connection_config import ConnectionConfig


class FakePyodbc:
    def __init__(self, drivers):
        self._drivers = drivers

    def drivers(self):
        return list(self._drivers)


class ConnectionSecurityTests(unittest.TestCase):
    def test_new_sqlserver_config_defaults_to_certificate_validation(self):
        config = ConnectionConfig(db_type="sqlserver")

        self.assertFalse(config.trust_server_certificate)

    def test_legacy_sqlserver_config_preserves_explicit_trust_behavior(self):
        config = ConnectionConfig.from_dict({"db_type": "sqlserver"})

        self.assertTrue(config.trust_server_certificate)
        self.assertTrue(
            ConnectionConfig.from_dict(config.to_dict()).trust_server_certificate
        )

    def test_legacy_non_sqlserver_config_does_not_enable_trust_option(self):
        config = ConnectionConfig.from_dict({"db_type": "mysql"})

        self.assertFalse(config.trust_server_certificate)

    def test_sqlserver_connection_requires_encryption_and_validates_certificate(self):
        config = ConnectionConfig(db_type="sqlserver", host="db.example.com")

        connection_string, driver = _build_sqlserver_connection_string(
            config,
            "secret",
            FakePyodbc(["ODBC Driver 18 for SQL Server"]),
        )

        self.assertEqual(driver, "ODBC Driver 18 for SQL Server")
        self.assertIn("Encrypt=yes;", connection_string)
        self.assertIn("TrustServerCertificate=no;", connection_string)

    def test_self_signed_certificate_requires_explicit_opt_in(self):
        config = ConnectionConfig(
            db_type="sqlserver",
            trust_server_certificate=True,
        )

        connection_string, _driver = _build_sqlserver_connection_string(
            config,
            "secret",
            FakePyodbc(["ODBC Driver 17 for SQL Server"]),
        )

        self.assertIn("Encrypt=yes;", connection_string)
        self.assertIn("TrustServerCertificate=yes;", connection_string)

    def test_legacy_sqlserver_driver_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "ODBC Driver 17 或 18"):
            _build_sqlserver_connection_string(
                ConnectionConfig(db_type="sqlserver"),
                "secret",
                FakePyodbc(["SQL Server"]),
            )


if __name__ == "__main__":
    unittest.main()
