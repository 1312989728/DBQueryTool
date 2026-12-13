import gc
import os
import threading
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication, QWidget

from ui.garbage_collection import install_gui_garbage_collector


class GuiGarbageCollectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_background_allocations_do_not_collect_gui_cycles(self):
        collector = install_gui_garbage_collector()
        self.assertIs(collector, install_gui_garbage_collector())
        self.assertFalse(gc.isenabled())
        deleted_on = []

        def create_cycle():
            widget = QWidget()
            widget.cycle = widget
            widget.destroyed.connect(lambda: deleted_on.append(QThread.currentThread()))

        create_cycle()

        def allocate():
            retained = [[index] for index in range(10000)]
            self.assertEqual(len(retained), 10000)

        worker = threading.Thread(target=allocate)
        worker.start()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(deleted_on, [])
        thresholds = gc.get_threshold()
        try:
            gc.set_threshold(0)
            collector.collect_if_needed()
        finally:
            gc.set_threshold(*thresholds)
        self.assertEqual(deleted_on, [self.app.thread()])


if __name__ == "__main__":
    unittest.main()
