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
from ui.object_search import SearchHit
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

    def test_connect_expands_and_fetches_databases_once(self):
        manager = TreeManager()
        config = ConnectionConfig(id='mysql-local', name='Local MySQL')
        with patch.object(manager, 'save'):
            manager.add_connection(config)
        panel = TreePanel(manager)
        self.addCleanup(panel.close)
        item = panel._find_tree_item_by_conn_id(config.id)
        with patch('ui.tree_panel._ConnectWorker.start'), patch.object(
            panel, '_start_metadata_worker'
        ) as load:
            panel._on_item_clicked(item, 0)
            panel._workers[-1].finished_signal.emit(True, 'connected')
            self.assertTrue(item.isExpanded())
            load.assert_called_once()
            self.assertEqual(load.call_args.args[:2], ('databases', (config,)))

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
        worker.progress.connect(lambda batch, index, total: results.extend(batch))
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

        self.assertEqual(len(results), 2)
        self.assertEqual(
            [call.args[1] for call in list_views.call_args_list], ["public", "app"]
        )
        self.assertEqual(
            [item.database for item in results], ["public", "app"]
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

    def test_connection_name_remains_searchable_when_connection_is_unavailable(self):
        config = ConnectionConfig(id="offline", db_type="mysql")
        worker = _GlobalObjectSearchWorker(
            [("offline", "ERP offline", config, False)], ["erp"]
        )
        results = []
        worker.progress.connect(lambda batch, index, total: results.extend(batch))
        with patch(
            "ui.tree_panel.ConnectionManager.list_databases",
            return_value=(False, "connection refused"),
        ):
            worker.run()
        self.assertEqual([item.kind for item in results], ["connection"])
        self.assertIn("connection refused", worker.errors[0])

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
                results = []
                worker.progress.connect(lambda batch, index, total: results.extend(batch))
                worker.run()
                self.assertEqual([item.name for item in results if item.kind == "table"], [keyword])
            for loader in (databases, tables, views):
                self.assertEqual(loader.call_count, 1)

            cache.clear()
            worker.run()
            for loader in (databases, tables, views):
                self.assertEqual(loader.call_count, 2)

    def make_panel(self):
        manager = TreeManager()
        with patch.object(manager, "save"):
            for key in ("ERP", "ERP-test", "offline"):
                manager.add_connection(ConnectionConfig(id=key, name=key, db_type="mysql"))
        panel = TreePanel(manager)
        self.addCleanup(panel.close)
        self.addCleanup(panel.cleanup)
        panel._connected_ids.add("ERP")
        panel.resize(320, 540)
        panel.show()
        self.app.processEvents()
        return panel

    def wait_for_search(self, panel):
        deadline = time.monotonic() + 3
        while panel._global_search_worker and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertIsNone(panel._global_search_worker)

    def test_click_stays_on_connection_even_if_catalog_finishes_late(self):
        panel = self.make_panel()
        root = panel._find_tree_item_by_conn_id("ERP")
        root.setExpanded(False)
        panel._loaded_items.add(root)
        started = threading.Event()
        release = threading.Event()

        def databases(config):
            started.set()
            release.wait(2)
            return True, ["erp"]

        with patch("ui.tree_panel.ConnectionManager.list_databases", side_effect=databases) as load:
            panel.search_edit.setText("erp")
            QTest.qWait(160)
            panel._search_local_catalog()
            self.assertTrue(started.wait(1))
            QTest.mouseClick(panel.tree.viewport(), Qt.LeftButton, pos=panel.tree.visualItemRect(root).center())
            release.set()
            self.wait_for_search(panel)
            self.assertEqual(load.call_count, 1)
        self.assertEqual(panel.search_edit.text(), "")
        self.assertFalse(panel._catalog_timer.isActive())
        self.assertIs(panel.tree.currentItem(), root)
        self.assertTrue(root.isExpanded())
        self.assertTrue(root.isSelected())
        self.assertFalse(panel._find_tree_item_by_conn_id("offline").isHidden())
        self.assertEqual(panel.tree.topLevelItemCount(), 3)

    def test_unexpanded_objects_search_only_reads_connected_servers_and_restores_tree(self):
        panel = self.make_panel()
        root = panel._find_tree_item_by_conn_id("ERP")
        with patch("ui.tree_panel.ConnectionManager.list_databases", return_value=(True, ["sales"])) as databases, patch(
            "ui.tree_panel.ConnectionManager.list_tables", return_value=(True, ["customer"])
        ), patch("ui.tree_panel.ConnectionManager.list_views", return_value=(True, [])):
            panel.search_edit.setText("ERP sales customer")
            QTest.qWait(650)
            self.wait_for_search(panel)
            self.assertEqual([call.args[0].id for call in databases.call_args_list], ["ERP"])
            self.assertEqual(panel._filter_hits[0].text(0), "customer")
            self.assertTrue(root.isExpanded())
            panel.search_edit.clear()
            self.assertFalse(root.isExpanded())
            self.assertEqual(root.childCount(), 0)
            with patch.object(panel._catalog_cache, "clear") as clear:
                panel._invalidate_global_search()
                clear.assert_called_once()

    def test_global_search_scope_ranking_enter_and_real_tree_location(self):
        panel = self.make_panel()
        root = panel._find_tree_item_by_conn_id("ERP")
        for index in range(3):
            filler = QTreeWidgetItem(panel.tree, [f"Other {index}"])
            filler.setData(0, ROLE_NODE_TYPE, "connection")
        panel.tree.setCurrentItem(root)
        panel._on_global_search()
        dialog = panel._search_dialog
        dialog.keyword.setText("ERP order")
        dialog.kind.setCurrentIndex(dialog.kind.findData("table"))
        with patch("ui.tree_panel.ConnectionManager.list_databases", return_value=(True, ["sales"])) as databases, patch(
            "ui.tree_panel.ConnectionManager.list_tables", return_value=(True, ["my_order", "order_log", "order"])
        ), patch("ui.tree_panel.ConnectionManager.list_views") as views:
            dialog.start()
            self.wait_for_search(panel)
            self.assertEqual([hit.name for hit in dialog.model.rows], ["order", "order_log", "my_order"])
            self.assertEqual(databases.call_count, 1)
            views.assert_not_called()
            with patch.object(panel, "_on_view_info") as info:
                QTest.keyClick(dialog.table, Qt.Key_Return)
                for attempt in range(100):
                    if info.called:
                        break
                    QTest.qWait(10)
                info.assert_called_once_with("ERP", "sales", "order")
            self.assertIsNone(panel._search_dialog)
            self.assertEqual(panel.tree.currentItem().text(0), "order")
            self.assertIs(panel.tree.currentItem().parent().parent().parent(), root)
            self.assertEqual(panel.tree.topLevelItemCount(), 6)
            self.assertEqual(panel.tree.topLevelItem(0), root)
            database = root.child(0)
            self.assertEqual(database.text(0), "sales")
            folder = database.child(0)
            self.assertEqual(folder.text(0).strip(), "表")
            self.assertEqual(folder.child(0).text(0).strip(), "order")

    def test_next_click_overrides_earlier_preview(self):
        panel = self.make_panel()
        with patch.object(panel, "_start_metadata_worker") as load, patch.object(panel, "_on_view_data") as preview:
            panel._locate_hit(SearchHit("ERP", "ERP", "table", "orders", "sales"), True)
            callback = load.call_args.args[2]
            with patch.object(panel, "_connect"):
                panel._on_item_clicked(panel._find_tree_item_by_conn_id("offline"), 0)
            callback(["sales"])
            preview.assert_not_called()
            self.assertEqual(panel.get_selected_connection_id(), "offline")

    def test_second_connection_keeps_focus_after_first_finishes(self):
        panel = self.make_panel()
        with patch('ui.tree_panel._ConnectWorker.start'), patch.object(panel, '_start_metadata_worker') as load:
            for key in ('ERP-test', 'offline'):
                panel._on_item_clicked(panel._find_tree_item_by_conn_id(key), 0)
            first, second = panel._workers
            second.finished_signal.emit(True, 'ok')
            first.finished_signal.emit(True, 'ok')
            self.assertEqual(panel.get_selected_connection_id(), 'offline')
            self.assertFalse(panel._find_tree_item_by_conn_id('ERP-test').isExpanded())
            load.assert_called_once()

    def test_retry_after_failed_location_and_ignore_old_callbacks(self):
        panel = self.make_panel()
        hit = SearchHit('ERP', 'ERP', 'connection', 'ERP')
        with patch.object(panel, '_start_metadata_worker') as load, patch('ui.tree_panel.QMessageBox.warning') as warning:
            panel._locate_hit(hit, False)
            load.call_args.args[3]('temporarily unavailable')
            self.assertIsNone(panel._target)
            panel._locate_hit(hit, False)
            self.assertEqual(load.call_count, 2)
            success, failure = load.call_args.args[2:]
            panel._rebuild_tree()
            failure('obsolete')
            success(['stale'])
            warning.assert_called_once()

    def test_global_shortcut_escape_and_double_click_preview(self):
        panel = self.make_panel()
        panel.search_edit.setFocus()
        panel.search_edit.setText('sample')
        QTest.keyClick(panel.search_edit, Qt.Key_F, Qt.ControlModifier | Qt.ShiftModifier)
        self.app.processEvents()
        dialog = panel._search_dialog
        self.assertEqual(dialog.keyword.text(), 'sample')
        QTest.keyClick(dialog.keyword, Qt.Key_Escape)
        self.assertIsNone(panel._search_dialog)
        panel._on_global_search()
        dialog = panel._search_dialog
        dialog.kind.setCurrentIndex(dialog.kind.findData('view'))
        with patch('ui.tree_panel.ConnectionManager.list_databases', return_value=(True, ['demo'])), patch(
            'ui.tree_panel.ConnectionManager.list_views', return_value=(True, ['sample_view'])
        ), patch.object(panel, '_on_view_data') as preview:
            dialog.start()
            self.wait_for_search(panel)
            position = dialog.table.visualRect(dialog.model.index(0, 0)).center()
            QTest.mouseClick(dialog.table.viewport(), Qt.LeftButton, pos=position)
            QTest.mouseDClick(dialog.table.viewport(), Qt.LeftButton, pos=position)
            for attempt in range(100):
                if preview.called:
                    break
                QTest.qWait(10)
            preview.assert_called_once_with('ERP', 'demo', 'sample_view')
            self.assertEqual(panel.search_edit.text(), '')

    def test_saved_query_open_without_connection(self):
        panel = self.make_panel()
        selection = []
        panel.open_saved_query_requested.connect(selection.append)
        with patch('ui.tree_panel.ConnectionManager.list_databases') as load, patch.object(panel, '_saved_query_mgr') as manager:
            manager.search_index.return_value = [('offline', 'demo', 'test query', 'q1')]
            panel._on_global_search()
            dialog = panel._search_dialog
            dialog.scope.setCurrentIndex(dialog.scope.findData('all'))
            dialog.kind.setCurrentIndex(dialog.kind.findData('saved_query'))
            dialog.keyword.setText('test')
            dialog.start()
            self.wait_for_search(panel)
            dialog.choose(True)
            self.assertEqual(selection, ['q1'])
            load.assert_not_called()

    def test_global_scope_offline_connections_and_saved_queries_need_no_network(self):
        panel = self.make_panel()
        panel._on_global_search()
        dialog = panel._search_dialog
        dialog.scope.setCurrentIndex(dialog.scope.findData("all"))
        dialog.kind.setCurrentIndex(dialog.kind.findData("connection"))
        dialog.keyword.setText("off")
        with patch("ui.tree_panel.ConnectionManager.list_databases") as load:
            dialog.start()
            self.wait_for_search(panel)
            self.assertEqual([hit.name for hit in dialog.model.rows], ["offline"])
            dialog.reject()
            self.assertIsNone(panel._search_dialog)
            load.assert_not_called()

    def test_new_keyword_drops_delayed_results(self):
        panel = self.make_panel()
        started = threading.Event()
        release = threading.Event()

        def list_databases(config):
            started.set()
            release.wait(2)
            return True, ["old", "latest"]

        panel._on_global_search()
        dialog = panel._search_dialog
        dialog.kind.setCurrentIndex(dialog.kind.findData("database"))
        with patch("ui.tree_panel.ConnectionManager.list_databases", side_effect=list_databases):
            dialog.keyword.setText("old")
            dialog.start()
            self.assertTrue(started.wait(1))
            dialog.keyword.setText("latest")
            dialog.start()
            release.set()
            self.wait_for_search(panel)
            self.assertEqual([hit.name for hit in dialog.model.rows], ["latest"])
            dialog.reject()


if __name__ == "__main__":
    unittest.main()
