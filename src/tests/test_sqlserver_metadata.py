import unittest

from core.connection_manager import (
    _params_ddl_columns,
    _params_list_tables,
    _params_list_views,
    _params_table_columns,
    _sql_list_tables,
    _sql_list_views,
)


class SqlServerMetadataTests(unittest.TestCase):
    def test_table_and_view_lists_filter_the_default_schema(self):
        self.assertIn("table_schema = ?", _sql_list_tables("sqlserver"))
        self.assertIn("table_schema = ?", _sql_list_views("sqlserver"))
        self.assertEqual(_params_list_tables("sqlserver", "Sales"), ("dbo",))
        self.assertEqual(_params_list_views("sqlserver", "Sales"), ("dbo",))

    def test_browsed_table_metadata_uses_quoted_dbo_qualified_name(self):
        self.assertEqual(
            _params_table_columns("sqlserver", "Sales", "Odd]Table"),
            ("[dbo].[Odd]]Table]",),
        )
        self.assertEqual(
            _params_ddl_columns(
                "sqlserver", "Sales", "Odd]Table", table_schema="dbo"
            ),
            ("[dbo].[Odd]]Table]",),
        )


if __name__ == "__main__":
    unittest.main()
