import os
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTreeWidgetItem

from core.tree_manager import TreeManager
from core.metadata_cache import MetadataCache
from models.connection_config import ConnectionConfig
from ui.tree_panel import (
    ROLE_NODE_TYPE,
    ROLE_META,
    TreePanel,
    _GlobalObjectSearchWorker,
)


class TreeSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_multiword_search_finds_collapsed_view_and_connection_name(self):
        panel = TreePanel(TreeManager())
        try:
            connection = QTreeWidgetItem(panel.tree)
            connection.setText(0, "○ 🐬  ERP Read Only")
            connection.setData(0, ROLE_NODE_TYPE, "connection")

            database = QTreeWidgetItem(connection)
            database.setText(0, "▤ sales_db")
            database.setData(0, ROLE_NODE_TYPE, "database")

            views = QTreeWidgetItem(database)
            views.setText(0, "📁 视图")
            views.setData(0, ROLE_NODE_TYPE, "views_folder")

            view = QTreeWidgetItem(views)
            view.setText(0, "◉  monthly_order_summary")
            view.setData(0, ROLE_NODE_TYPE, "view")
            view.setData(0, ROLE_META, {"view": "monthly_order_summary"})

            connection.setExpanded(False)
            panel._on_search_changed("monthly summary")
            self.assertFalse(view.isHidden())
            self.assertTrue(connection.isExpanded())
            self.assertEqual(panel.search_count_label.text(), "1 项")

            connection.setExpanded(False)
            panel._on_search_changed("read only")
            self.assertFalse(connection.isHidden())
            self.assertTrue(view.isHidden())
            self.assertEqual(panel.search_count_label.text(), "1 项")
        finally:
            panel.close()

    def test_typing_debounces_local_tree_filtering(self):
        panel = TreePanel(TreeManager())
        try:
            with patch.object(
                panel, "_apply_filter", wraps=panel._apply_filter
            ) as apply_filter:
                panel.search_edit.setText("monthly")
                panel.search_edit.setText("monthly summary")
                self.assertTrue(panel._search_filter_timer.isActive())
                QTest.qWait(180)
            self.assertEqual(apply_filter.call_count, 1)
        finally:
            panel.close()

    def test_tree_rebuild_reapplies_active_filter(self):
        tree_manager = TreeManager()
        panel = TreePanel(tree_manager)
        try:
            panel._on_search_changed("analytics")
            with patch.object(tree_manager, "save"):
                tree_manager.add_connection(
                    ConnectionConfig(
                        id="analytics-connection",
                        name="Analytics Read",
                        db_type="mysql",
                    )
                )
                tree_manager.add_connection(
                    ConnectionConfig(
                        id="other-connection",
                        name="Other Database",
                        db_type="mysql",
                    )
                )

            self.assertEqual(panel.search_count_label.text(), "1 项")
            visible_names = {
                panel.tree.topLevelItem(index).text(0)
                for index in range(panel.tree.topLevelItemCount())
                if not panel.tree.topLevelItem(index).isHidden()
            }
            self.assertTrue(any("Analytics Read" in name for name in visible_names))
            self.assertFalse(any("Other Database" in name for name in visible_names))
        finally:
            panel.close()

    def test_global_postgresql_search_scans_schemas_not_database_name(self):
        config = ConnectionConfig(
            id="pg-connection",
            db_type="postgresql",
            database="orders_db",
            databases=["orders_db"],
        )
        worker = _GlobalObjectSearchWorker(
            [("pg-connection", "Orders", config, False)], ["customer"]
        )
        results = []
        worker.finished_signal.connect(lambda result, _errors: results.extend(result))
        with patch(
            "ui.tree_panel.ConnectionManager.list_databases",
            return_value=(True, ["public", "app"]),
        ), patch(
            "ui.tree_panel.ConnectionManager.list_tables",
            return_value=(True, ["customer"]),
        ), patch(
            "ui.tree_panel.ConnectionManager.list_views",
            return_value=(True, []),
        ) as list_views:
            worker.run()

        self.assertEqual(len(results), 1)
        self.assertEqual(
            [call.args[1] for call in list_views.call_args_list], ["public", "app"]
        )
        self.assertEqual(
            [item["database"] for item in results[0]["databases"]], ["public", "app"]
        )

    def test_cleanup_cancels_and_waits_for_global_search_worker(self):
        panel = TreePanel(TreeManager())
        started = threading.Event()
        release = threading.Event()
        config = ConnectionConfig(id="pg", db_type="postgresql", database="db")
        worker = _GlobalObjectSearchWorker([("pg", "PG", config, False)], ["x"], panel)
        panel._global_search_worker = worker

        def list_databases(_config):
            started.set()
            release.wait(2)
            return True, ["public"]

        try:
            with patch("ui.tree_panel.ConnectionManager.list_databases", side_effect=list_databases):
                worker.start()
                self.assertTrue(started.wait(1))
                self.assertFalse(panel.cleanup(timeout_ms=10))
                release.set()
                self.assertTrue(panel.cleanup(timeout_ms=2000))
                self.assertTrue(worker.cancelled)
        finally:
            release.set()
            if worker.isRunning():
                worker.wait(2000)
            panel.close()

    def test_typing_automatically_finds_unexpanded_objects_and_opens_result(self):
        panel = TreePanel(TreeManager())
        panel._global_search_timer.setInterval(10)
        config = ConnectionConfig(id="orders", db_type="mysql")
        with patch.object(
            panel, "get_all_connection_configs",
            return_value=[("orders", "ERP", config, False)],
        ), patch(
            "ui.tree_panel.ConnectionManager.list_databases", return_value=(True, ["sales"]),
        ), patch(
            "ui.tree_panel.ConnectionManager.list_tables", return_value=(True, ["customer"]),
        ), patch(
            "ui.tree_panel.ConnectionManager.list_views", return_value=(True, []),
        ):
            try:
                panel.search_edit.setText("ERP sales customer")
                deadline = time.monotonic() + 2
                while panel._global_search_root is None and time.monotonic() < deadline:
                    QTest.qWait(10)
                root = panel._global_search_root
                self.assertIsNotNone(root)
                table = root.child(0).child(0).child(0).child(0)
                self.assertFalse(table.isHidden())
                self.assertFalse(root.isHidden())
                with patch.object(panel, "_on_view_data") as view_data:
                    panel._on_item_double_clicked(table, 0)
                view_data.assert_called_once_with("orders", "sales", "customer")
            finally:
                self.assertTrue(panel.cleanup())
                panel.deleteLater()
                self.app.processEvents()

    def test_connection_name_remains_searchable_when_connection_is_unavailable(self):
        config = ConnectionConfig(id="offline", db_type="mysql")
        worker = _GlobalObjectSearchWorker(
            [("offline", "ERP offline", config, False)], ["erp"]
        )
        with patch(
            "ui.tree_panel.ConnectionManager.list_databases",
            return_value=(False, "connection refused"),
        ):
            worker.run()
        self.assertEqual(len(worker.results), 1)
        self.assertTrue(worker.results[0]["connection_hit"])
        self.assertEqual(worker.results[0]["databases"], [])
        self.assertEqual(worker.errors, ["ERP offline: connection refused"])

    def test_successive_keywords_reuse_catalog_without_database_roundtrips(self):
        config = ConnectionConfig(id="cache", db_type="mysql")
        cache = MetadataCache()
        with patch(
            "ui.tree_panel.ConnectionManager.list_databases", return_value=(True, ["sales"]),
        ) as databases, patch(
            "ui.tree_panel.ConnectionManager.list_tables", return_value=(True, ["orders", "customers"]),
        ) as tables, patch(
            "ui.tree_panel.ConnectionManager.list_views", return_value=(True, ["monthly_orders"]),
        ) as views:
            for keyword in ("orders", "customers"):
                worker = _GlobalObjectSearchWorker(
                    [("cache", "ERP", config, False)], [keyword], catalog_cache=cache,
                )
                worker.run()
                self.assertEqual(
                    worker.results[0]["databases"][0]["tables"], [keyword]
                )
            for loader in (databases, tables, views):
                self.assertEqual(loader.call_count, 1)

            cache.clear()
            worker.run()
            for loader in (databases, tables, views):
                self.assertEqual(loader.call_count, 2)

    def test_manual_search_and_tree_refresh_invalidate_cached_catalog(self):
        panel = TreePanel(TreeManager())
        try:
            with patch.object(panel._catalog_cache, "clear") as clear, patch.object(
                panel, "_start_global_search"
            ):
                panel._on_global_search()
                clear.assert_called_once()
                clear.reset_mock()
                panel._invalidate_global_search()
                clear.assert_called_once()
        finally:
            panel.cleanup()
            panel.deleteLater()
            self.app.processEvents()

    def test_clearing_search_cancels_automatic_search_timer(self):
        panel = TreePanel(TreeManager())
        try:
            with patch.object(panel, "_on_global_search") as search:
                panel.search_edit.setText("customers")
                self.assertTrue(panel._global_search_timer.isActive())
                panel.search_edit.clear()
                self.assertFalse(panel._global_search_timer.isActive())
                panel._run_pending_global_search()
                search.assert_not_called()
        finally:
            panel.cleanup()
            panel.deleteLater()
            self.app.processEvents()

    def test_new_keyword_restarts_search_after_previous_worker_finishes(self):
        panel = TreePanel(TreeManager())
        started = threading.Event()
        release = threading.Event()
        config = ConnectionConfig(id="orders", db_type="mysql")
        first_call = True

        def list_databases(_config):
            nonlocal first_call
            if first_call:
                first_call = False
                started.set()
                release.wait(2)
            return True, ["sales"]

        with patch.object(
            panel, "get_all_connection_configs",
            return_value=[("orders", "ERP", config, False)],
        ), patch(
            "ui.tree_panel.ConnectionManager.list_databases", side_effect=list_databases,
        ), patch(
            "ui.tree_panel.ConnectionManager.list_tables", return_value=(True, ["latest"]),
        ), patch(
            "ui.tree_panel.ConnectionManager.list_views", return_value=(True, []),
        ):
            try:
                panel.search_edit.setText("old")
                panel._on_global_search()
                self.assertTrue(started.wait(1))
                panel.search_edit.setText("latest")
                panel._global_search_timer.stop()
                panel._run_pending_global_search()
                release.set()
                deadline = time.monotonic() + 2
                while panel._global_search_root is None and time.monotonic() < deadline:
                    QTest.qWait(10)
                self.assertIsNotNone(panel._global_search_root)
                self.assertEqual(panel._global_search_root.text(0), "全局搜索：latest")
            finally:
                release.set()
                self.assertTrue(panel.cleanup())
                panel.deleteLater()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
