"""从 SVG 导出窗口图标和 Windows 多分辨率应用图标。"""

from pathlib import Path
from struct import pack

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def render(renderer, size):
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        renderer.render(painter)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, 'PNG'):
        raise RuntimeError(f'PNG export failed at {size}px')
    return bytes(buffer.data())


def main():
    assets = Path(__file__).resolve().parents[1] / 'assets'
    renderer = QSvgRenderer(str(assets / 'dbquerytool.svg'))
    if not renderer.isValid():
        raise ValueError('Invalid application icon')
    sizes = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
    directory = bytearray(pack('<HHH', 0, 1, len(sizes)))
    offset = 6 + 16 * len(sizes)
    pixels = bytearray()
    for size in sizes:
        png = render(renderer, size)
        dimension = size % 256
        directory.extend(pack('<BBBBHHII', dimension, dimension, 0, 0, 1, 32,
                              len(png), offset + len(pixels)))
        pixels.extend(png)
    (assets / 'dbquerytool.ico').write_bytes(directory + pixels)
    (assets / 'dbquerytool.png').write_bytes(render(renderer, 256))


if __name__ == '__main__':
    main()
