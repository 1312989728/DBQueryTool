import unittest

from core.connection_manager import _top_level_sql_keywords, split_sql_statements
from core.query_editing import parse_single_table_select
from core.sql_scanner import block_comment_end, dollar_quote_tag, quoted_value
from core.timestamp_sql import transform_sql_timestamps


class SqlScannerTests(unittest.TestCase):
    def test_escaped_literal_semicolons_are_consistent_across_consumers(self):
        for db_type, literal in (
            ("mysql", "'escaped \\' ; UNION SELECT 1700000000'"),
            ("postgresql", "E'escaped \\' ; UNION SELECT 1700000000'"),
            ("oracle", "q'[it's ; UNION SELECT 1700000000]'"),
            ("dm", "q'[it's ; UNION SELECT 1700000000]'"),
        ):
            with self.subTest(db_type=db_type):
                sql = f"SELECT * FROM users WHERE name={literal}"
                self.assertEqual(split_sql_statements(sql + "; SELECT 2", db_type=db_type),
                                 [sql, "SELECT 2"])
                self.assertEqual(parse_single_table_select(sql, db_type)["table"], "users")
                self.assertEqual(transform_sql_timestamps(
                    sql, "timestamp_to_datetime", "UTC", db_type=db_type,
                ), sql)
                self.assertNotIn("UNION", _top_level_sql_keywords(sql, db_type))

    def test_nested_comments_hide_semicolons_for_postgresql_and_sqlserver(self):
        sql = "SELECT * FROM users /* outer /* inner */ ; UNION SELECT 1700000000 */ WHERE id=1"
        for db_type in ("postgresql", "sqlserver"):
            with self.subTest(db_type=db_type):
                self.assertEqual(split_sql_statements(sql + "; SELECT 2", db_type=db_type),
                                 [sql, "SELECT 2"])
                self.assertIsNotNone(parse_single_table_select(sql, db_type))
                self.assertEqual(transform_sql_timestamps(
                    sql, "timestamp_to_datetime", "UTC", db_type=db_type,
                ), sql)
                self.assertNotIn("UNION", _top_level_sql_keywords(sql, db_type))

    def test_non_nested_comments_end_at_first_closing_marker(self):
        sql = "/* first /* inner */ 1700000000"
        first_end = sql.index("*/") + 2
        self.assertEqual(block_comment_end(sql, 0, "mysql"), first_end)
        self.assertIsNone(block_comment_end(sql, 0, "postgresql"))
        self.assertEqual(transform_sql_timestamps(
            sql, "timestamp_to_datetime", "UTC", db_type="mysql",
        ), "/* first /* inner */ '2023-11-14 22:13:20+00:00'")

    def test_dollar_quotes_do_not_supply_false_keywords_or_statement_boundaries(self):
        sql = "SELECT * FROM users WHERE name=$body$INTO ; UNION SELECT 1700000000$body$"
        self.assertEqual(split_sql_statements(sql, db_type="postgresql"), [sql])
        self.assertIsNotNone(parse_single_table_select(sql, "postgresql"))
        self.assertNotIn("INTO", _top_level_sql_keywords(sql, "postgresql"))
        self.assertEqual(transform_sql_timestamps(
            sql, "timestamp_to_datetime", "UTC", db_type="postgresql",
        ), sql)

    def test_dollar_tags_must_start_at_token_boundary_and_use_valid_tag(self):
        self.assertEqual(dollar_quote_tag("$tag$", 0), "$tag$")
        self.assertEqual(dollar_quote_tag("$1$", 0), "")
        self.assertEqual(dollar_quote_tag("name$tag$", 4), "")

    def test_quoted_values_report_unclosed_and_unescape_doubled_delimiters(self):
        self.assertEqual(quoted_value("[a]]b]", 0), (6, "a]b"))
        self.assertEqual(quoted_value("'it''s'", 0), (7, "it's"))
        self.assertEqual(quoted_value("'unclosed", 0), (9, None))


if __name__ == "__main__":
    unittest.main()
