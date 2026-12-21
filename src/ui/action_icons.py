from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap


def action_icon(name):
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.scale(2, 2)
    painter.setRenderHint(QPainter.Antialiasing)
    color = {"done": "#179656", "globe": "#1878cd"}.get(name, "#43566b")
    painter.setPen(QPen(QColor(color), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if name == "copy":
        painter.drawRoundedRect(QRectF(8, 8, 12, 13), 2, 2)
        painter.drawLine(4, 15, 4, 4)
        painter.drawLine(4, 4, 15, 4)
    elif name == "done":
        painter.drawLine(4, 12, 10, 18)
        painter.drawLine(10, 18, 20, 6)
    elif name == "close":
        painter.drawLine(6, 6, 18, 18)
        painter.drawLine(6, 18, 18, 6)
    elif name == "globe":
        painter.drawEllipse(QRectF(2, 2, 20, 20))
        painter.drawEllipse(QRectF(8, 2, 8, 20))
        painter.drawLine(2, 12, 22, 12)
    painter.end()
    return QIcon(pixmap)
