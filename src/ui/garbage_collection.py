"""Run Python cyclic collection on the Qt GUI thread."""

import gc

from PySide6.QtCore import QObject, QThread, QTimer, Slot
from PySide6.QtWidgets import QApplication


class GuiGarbageCollector(QObject):
    def __init__(self, app):
        super().__init__(app)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.collect_if_needed)
        gc.disable()
        self._timer.start()

    @Slot()
    def collect_if_needed(self):
        if gc.get_count()[0] >= gc.get_threshold()[0]:
            gc.collect()


def install_gui_garbage_collector():
    app = QApplication.instance()
    if app is None or QThread.currentThread() != app.thread():
        raise RuntimeError("界面垃圾回收调度器必须在 Qt 主线程初始化")
    collector = getattr(app, "_gui_garbage_collector", None)
    if collector is None:
        collector = GuiGarbageCollector(app)
        app._gui_garbage_collector = collector
    return collector
