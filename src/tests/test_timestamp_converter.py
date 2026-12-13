import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.timestamp_sql import get_timestamp_query_options, transform_sql_timestamps
from ui.timestamp_converter_dialog import (
    local_time_to_timestamp,
    timestamp_to_local_time,
    TimestampConverterDialog,
)
from PySide6.QtWidgets import QApplication

class TimestampConverterTests(unittest.TestCase):
    def test_automatic_conversion_defaults_to_disabled(self):
        class EmptySettings:
            def value(self, key, default):
                return default

        options = get_timestamp_query_options(EmptySettings())
        self.assertFalse(options["enabled"])
        self.assertEqual(options["direction"], "datetime_to_timestamp")
        self.assertEqual(options["precision"], "seconds")
        self.assertEqual(options["timezone"], "local")

    def test_seconds_and_milliseconds(self):
        expected = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc).timestamp()
        expected_text = datetime.fromtimestamp(expected).astimezone().isoformat(
            sep=" ", timespec="seconds"
        )
        self.assertEqual(timestamp_to_local_time(str(int(expected))), expected_text)
        self.assertEqual(timestamp_to_local_time(str(int(expected * 1000))), expected_text)

    def test_local_time_returns_seconds_and_milliseconds(self):
        seconds, milliseconds = local_time_to_timestamp("2026-12-12 12:00:00")
        self.assertEqual(milliseconds, seconds * 1000)

    def test_timezone_offset_is_honored(self):
        seconds, milliseconds = local_time_to_timestamp(
            "2026-12-12T12:00:00+02:00"
        )
        self.assertEqual(milliseconds, seconds * 1000)
        self.assertEqual(datetime.fromtimestamp(seconds, timezone.utc).hour, 10)

    def test_configured_timezone_is_used(self):
        seconds, milliseconds = local_time_to_timestamp(
            "2026-12-12 12:00:00", "Asia/Shanghai"
        )
        self.assertEqual(milliseconds, seconds * 1000)
        self.assertEqual(datetime.fromtimestamp(seconds, timezone.utc).hour, 4)
        self.assertEqual(
            timestamp_to_local_time(str(seconds), "Asia/Shanghai"),
            "2026-12-12 12:00:00+08:00",
        )

    def test_invalid_inputs_have_user_facing_errors(self):
        inputs = (
            (timestamp_to_local_time, ""),
            (timestamp_to_local_time, "not-a-number"),
            (local_time_to_timestamp, ""),
            (local_time_to_timestamp, "2026/12/12 12:00"),
        )
        for operation, value in inputs:
            with self.assertRaises(ValueError):
                operation(value)

    def test_datetime_sql_literals_convert_to_configured_timestamp(self):
        sql = "SELECT * FROM events WHERE created_at = '2026-12-12 12:00:00'"
        converted = transform_sql_timestamps(
            sql, "datetime_to_timestamp", "UTC", "milliseconds"
        )
        expected = int(
            datetime(2026, 12, 12, 12, tzinfo=timezone.utc).timestamp() * 1000
        )
        self.assertEqual(
            converted,
            f"SELECT * FROM events WHERE created_at = {expected}",
        )

    def test_timestamp_sql_literals_convert_without_touching_comments(self):
        sql = (
            "SELECT '1700000000', \"1700000000\", value FROM events "
            "WHERE created_at = 1700000000 -- 1700000000\n"
            "/* 1700000000 */"
        )
        converted = transform_sql_timestamps(
            sql, "timestamp_to_datetime", "UTC"
        )
        expected = datetime.fromtimestamp(1700000000, timezone.utc).isoformat(
            sep=" ", timespec="seconds"
        )
        self.assertEqual(
            converted,
            "SELECT '1700000000', \"1700000000\", value FROM events "
            f"WHERE created_at = '{expected}' -- 1700000000\n"
            "/* 1700000000 */",
        )

    def test_postgresql_dollar_quoted_text_is_not_rewritten(self):
        sql = "SELECT $$1700000000$$, created_at FROM events WHERE id = 1700000000"
        converted = transform_sql_timestamps(
            sql, "timestamp_to_datetime", "UTC", db_type="postgresql"
        )
        self.assertTrue(converted.startswith("SELECT $$1700000000$$"))
        self.assertIn("id = '2023-11-14 22:13:20+00:00'", converted)

    def test_escaped_and_alternative_quoted_strings_are_not_rewritten(self):
        pg_sql = "SELECT E'escaped \\' 1700000000', id FROM events WHERE id = 1700000000"
        pg_result = transform_sql_timestamps(
            pg_sql, "timestamp_to_datetime", "UTC", db_type="postgresql"
        )
        self.assertIn("E'escaped \\' 1700000000'", pg_result)
        self.assertTrue(pg_result.endswith("id = '2023-11-14 22:13:20+00:00'"))

        oracle_sql = "SELECT q'[1700000000]' FROM events WHERE id = 1700000000"
        oracle_result = transform_sql_timestamps(
            oracle_sql, "timestamp_to_datetime", "UTC", db_type="oracle"
        )
        self.assertIn("q'[1700000000]'", oracle_result)
        self.assertTrue(oracle_result.endswith("id = '2023-11-14 22:13:20+00:00'"))

    def test_invalid_configured_timezone_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "时区"):
            transform_sql_timestamps(
                "SELECT * FROM events WHERE created_at = '2026-12-12 12:00:00'",
                "datetime_to_timestamp",
                "Invalid/Zone",
            )

    def test_sqlserver_unicode_string_prefix_is_removed_only_on_conversion(self):
        self.assertEqual(
            transform_sql_timestamps(
                "SELECT N'2026-12-12 12:00:00', N'ordinary text'",
                "datetime_to_timestamp", "UTC", db_type="sqlserver",
            ),
            "SELECT 1797076800, N'ordinary text'",
        )

    def test_mysql_hash_comments_are_preserved(self):
        sql = (
            "SELECT 1700000000 # '2026-12-12 12:00:00' 1700000000\n"
            "FROM events"
        )
        for direction in ("timestamp_to_datetime", "datetime_to_timestamp"):
            with self.subTest(direction=direction):
                converted = transform_sql_timestamps(
                    sql, direction, "UTC", db_type="mysql"
                )
                self.assertIn(
                    "# '2026-12-12 12:00:00' 1700000000\nFROM events",
                    converted,
                )

    def test_mysql_double_minus_without_space_is_not_a_comment(self):
        sql = "SELECT 3--2, created_at = '2026-12-12 12:00:00'"
        self.assertEqual(
            transform_sql_timestamps(
                sql, "datetime_to_timestamp", "UTC", db_type="mysql"
            ),
            "SELECT 3--2, created_at = 1797076800",
        )

    def test_signed_timestamp_expressions_are_not_partially_rewritten(self):
        sql = "SELECT -1700000000, +1700000000, value-1700000000"
        self.assertEqual(
            transform_sql_timestamps(sql, "timestamp_to_datetime", "UTC"),
            sql,
        )

    def test_dst_gap_and_overlap_require_unambiguous_inputs_in_both_paths(self):
        for value, message in (
            ("2026-03-08 02:30:00", "不存在"),
            ("2026-11-01 01:30:00", "重复"),
        ):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, message):
                    local_time_to_timestamp(value, "America/New_York")
                with self.assertRaisesRegex(ValueError, message):
                    transform_sql_timestamps(
                        f"SELECT * FROM events WHERE created_at='{value}'",
                        "datetime_to_timestamp", "America/New_York",
                    )
        earlier = local_time_to_timestamp("2026-11-01 01:30:00-04:00")[0]
        later = local_time_to_timestamp("2026-11-01 01:30:00-05:00")[0]
        self.assertEqual(later - earlier, 3600)

    def test_exact_millisecond_ties_do_not_depend_on_floating_point_rounding(self):
        for value, expected in (
            ("2026-12-12T12:00:00.000500+00:00", 1797076800000),
            ("2026-12-12T12:00:00.001500+00:00", 1797076800002),
            ("1969-12-31T23:59:59.999500+00:00", 0),
            ("1969-12-31T23:59:59.998500+00:00", -2),
        ):
            with self.subTest(value=value):
                self.assertEqual(local_time_to_timestamp(value, "UTC")[1], expected)
                self.assertEqual(transform_sql_timestamps(
                    f"SELECT '{value}'", "datetime_to_timestamp", "UTC", "milliseconds"
                ), f"SELECT {expected}")

    def test_timestamp_rejects_nonfinite_and_huge_values(self):
        for value in ("nan", "NaN", "inf", "-Infinity", "1e9999999"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    timestamp_to_local_time(value, "UTC")

    def test_explicit_millisecond_unit_supports_dates_near_epoch(self):
        self.assertEqual(timestamp_to_local_time("1000", "UTC", "milliseconds"),
                         "1970-01-01 00:00:01+00:00")
        self.assertEqual(timestamp_to_local_time("-1", "UTC", "milliseconds"),
                         "1969-12-31 23:59:59.999+00:00")

    def test_blank_timezone_uses_local_timezone(self):
        self.assertEqual(timestamp_to_local_time("1700000000", "  "),
                         timestamp_to_local_time("1700000000", "local"))

    def test_dialog_uses_selected_input_unit(self):
        app = QApplication.instance() or QApplication([])
        with patch("ui.timestamp_converter_dialog.get_timestamp_query_options", return_value={
            "enabled": False, "direction": "datetime_to_timestamp",
            "precision": "seconds", "timezone": "UTC",
        }):
            dialog = TimestampConverterDialog()
        try:
            dialog.timestamp_input.setText("1000")
            dialog.timestamp_unit_combo.setCurrentIndex(
                dialog.timestamp_unit_combo.findData("milliseconds")
            )
            dialog._convert_timestamp()
            self.assertEqual(dialog.time_output.text(), "1970-01-01 00:00:01+00:00")
        finally:
            dialog.deleteLater()
            app.processEvents()
