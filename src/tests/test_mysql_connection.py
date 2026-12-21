import unittest
from unittest.mock import patch

import pymysql

from core.connection_manager import ConnectionManager, _open_connection
from models.connection_config import ConnectionConfig


class MySQLConnectionTests(unittest.TestCase):
    def setUp(self):
        self.config = ConnectionConfig(db_type='mysql', encrypted_password='protected')

    @patch('core.connection_manager.decrypt_password', return_value='中文é')
    @patch('pymysql.connect')
    def test_probe_and_query_share_session_settings(self, connect, decrypt):
        success, message = ConnectionManager.test_connection(self.config)
        self.assertTrue(success, message)
        connect.return_value.close.assert_called_once()
        _open_connection(self.config)
        probe, query = [call.kwargs for call in connect.call_args_list]
        for option in ('read_timeout', 'write_timeout'):
            self.assertGreater(probe.pop(option), 0)
            self.assertIsNone(query.pop(option))
        self.assertEqual(probe, query)
        self.assertEqual(query['password'], '中文é'.encode('utf-8'))
        self.assertFalse(query['autocommit'])
        for variable in ('innodb_lock_wait_timeout', 'lock_wait_timeout'):
            self.assertIn(f'SESSION {variable} = CAST(LEAST(@@session.{variable}, ', query['init_command'])
        self.assertEqual(query['init_command'].count('AS UNSIGNED)'), 2)

    @patch('core.connection_manager.decrypt_password', return_value='')
    @patch('pymysql.connect')
    def test_unreadable_saved_password_does_not_attempt_login(self, connect, decrypt):
        success, message = ConnectionManager.test_connection(self.config)
        self.assertFalse(success)
        self.assertIn('重新输入密码', message)
        with self.assertRaisesRegex(ValueError, '重新输入密码'):
            _open_connection(self.config)
        connect.assert_not_called()

    @patch('pymysql.connect', side_effect=pymysql.err.OperationalError(1232, 'Incorrect argument type'))
    def test_session_failure_stops_connection_test(self, connect):
        success, message = ConnectionManager.test_connection(ConnectionConfig())
        self.assertFalse(success)
        self.assertIn('1232', message)
        self.assertEqual(connect.call_args.kwargs['password'], b'')

    @patch(
        'core.connection_manager.ConnectionManager.get_or_open_connection',
        side_effect=pymysql.err.OperationalError(
            1045, "Access denied for user 'dbqt_test'@'localhost'"
        ),
    )
    def test_query_connection_failure_uses_actionable_mysql_login_hint(self, open_connection):
        config = ConnectionConfig(db_type='mysql')
        success, message = ConnectionManager.execute_query(
            config, 'test_database', 'SELECT 1',
        )

        self.assertFalse(success)
        self.assertIn('拒绝登录', message)
        self.assertIn('1045', message)
        open_connection.assert_called_once_with(config)
