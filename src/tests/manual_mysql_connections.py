"""Run python -m tests.manual_mysql_connections PATH_TO_MYSQL_HOME on Windows."""

import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pymysql

from core.connection_manager import ConnectionManager, LOCK_WAIT_SECONDS
from core.crypto_utils import encrypt_password
from models.connection_config import ConnectionConfig


@contextmanager
def temporary_mysql(home):
    with tempfile.TemporaryDirectory(prefix="dbqt-mysql-check-") as directory:
        root = Path(directory)
        admin = secrets.token_hex(24)
        password = secrets.token_hex(16)
        unicode_password = "测试é" + secrets.token_hex(16)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        command = [home / 'bin' / 'mysqld.exe', '--no-defaults', f'--basedir={home}',
                   f'--datadir={root / "cluster"}', '--console', '--mysqlx=OFF',
                   '--bind-address=127.0.0.1', f'--port={port}', '--innodb-buffer-pool-size=32M',
                   '--lock-wait-timeout=2']
        init = root / 'bootstrap.sql'
        init.write_text(
            f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{admin}';\n"
            "CREATE DATABASE demo;\n"
            "CREATE TABLE demo.sample (id INT PRIMARY KEY);\n"
            "INSERT INTO demo.sample VALUES (7);\n"
            "CREATE VIEW demo.sample_view AS SELECT * FROM demo.sample;\n"
            f"CREATE USER 'reader'@'127.0.0.1' IDENTIFIED BY '{password}' REQUIRE SSL;\n"
            f"CREATE USER 'reader_utf8'@'127.0.0.1' IDENTIFIED BY '{unicode_password}' REQUIRE SSL;\n"
            "GRANT SELECT, SHOW VIEW ON demo.* TO 'reader'@'127.0.0.1', 'reader_utf8'@'127.0.0.1';\n",
            encoding='utf-8',
        )
        with (root / 'server.log').open('wb') as log:
            options = dict(cwd=root, stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            subprocess.run(command + ['--initialize-insecure'], check=True, timeout=60, **options)
            server = subprocess.Popen(command + [f'--init-file={init}'], **options)
            observer = None
            try:
                for attempt in range(150):
                    if server.poll() is not None:
                        raise RuntimeError('Temporary MySQL exited during startup')
                    try:
                        observer = pymysql.connect(host='127.0.0.1', port=port, user='root',
                                                   password=admin, connect_timeout=1, read_timeout=5)
                        break
                    except pymysql.OperationalError as error:
                        if error.args[0] != 2003 or attempt == 149:
                            raise
                        time.sleep(0.1)
                init.unlink()
                config = ConnectionConfig(id='mysql-local', host='127.0.0.1', port=port,
                                          user='reader', encrypted_password=encrypt_password(password))
                yield config, replace(config, user='reader_utf8', encrypted_password=encrypt_password(unicode_password))
            finally:
                ConnectionManager.close_connection('mysql-local')
                try:
                    if observer is not None:
                        with observer, observer.cursor() as cursor:
                            cursor.execute('SHUTDOWN')
                finally:
                    try:
                        server.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        server.terminate()
                        server.wait(timeout=10)


class MySQLChecks(unittest.TestCase):
    def tearDown(self):
        ConnectionManager.close_connection(self.config.id)

    def test_connection(self):
        success, message = ConnectionManager.test_connection(self.config)
        self.assertTrue(success, message)

    def test_metadata(self):
        success, databases = ConnectionManager.list_databases(self.config)
        self.assertTrue(success, databases)
        self.assertIn('demo', databases)
        self.assertEqual(ConnectionManager.list_tables(self.config, 'demo'), (True, ['sample']))
        self.assertEqual(ConnectionManager.list_views(self.config, 'demo'), (True, ['sample_view']))

    def test_query_and_timeouts(self):
        success, result = ConnectionManager.execute_query(
            self.config, 'demo', 'SELECT id, @@session.innodb_lock_wait_timeout, @@session.lock_wait_timeout, '
            '@@global.innodb_lock_wait_timeout, @@global.lock_wait_timeout FROM sample',
        )
        self.assertTrue(success, result)
        self.assertEqual(result.rows, [[7, LOCK_WAIT_SECONDS, 2, 50, 2]])

    def test_unicode_password(self):
        config = replace(self.unicode_config, database='demo')
        success, message = ConnectionManager.test_connection(config)
        self.assertTrue(success, message)
        self.assertEqual(ConnectionManager.list_tables(config, 'demo'), (True, ['sample']))


if __name__ == '__main__':
    with temporary_mysql(Path(sys.argv[1]).resolve()) as configs:
        MySQLChecks.config, MySQLChecks.unicode_config = configs
        unittest.main(argv=[sys.argv[0]], verbosity=2)
