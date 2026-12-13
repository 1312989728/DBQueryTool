"""解析主机地址 URL 的纯函数测试（连接录入支持粘贴 http://IP:端口/）。"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ui.connection_dialog import _parse_host_port


class ParseHostPortTests(unittest.TestCase):
    def test_http_url_with_port(self):
        self.assertEqual(
            _parse_host_port("http://193.169.203.10:59640/"),
            ("193.169.203.10", 59640),
        )

    def test_https_url_with_port_path_and_query(self):
        self.assertEqual(
            _parse_host_port("https://db.example.com:1433/path?x=1"),
            ("db.example.com", 1433),
        )

    def test_bare_host_colon_port(self):
        self.assertEqual(
            _parse_host_port("193.169.203.10:59640"),
            ("193.169.203.10", 59640),
        )

    def test_plain_hostname_keeps_original(self):
        self.assertEqual(_parse_host_port("localhost"), ("localhost", None))
        self.assertEqual(_parse_host_port("db.internal"), ("db.internal", None))

    def test_invalid_or_out_of_range_port(self):
        self.assertEqual(_parse_host_port("host:abc"), (None, None))
        self.assertEqual(_parse_host_port("host:99999"), (None, None))

    def test_empty_input(self):
        self.assertEqual(_parse_host_port(""), (None, None))
        self.assertEqual(_parse_host_port("   "), (None, None))

    def test_jdbc_style_url_ignores_credentials(self):
        self.assertEqual(
            _parse_host_port("mysql://user:pw@10.0.0.8:3306/mydb"),
            ("10.0.0.8", 3306),
        )

    def test_ipv6_bracket_port(self):
        self.assertEqual(_parse_host_port("[::1]:5432"), ("::1", 5432))


if __name__ == "__main__":
    unittest.main()
