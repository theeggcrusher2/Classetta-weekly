"""Interactive disk-usage map widget."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPen
from PyQt6.QtWidgets import QWidget, QToolTip

from ..format import format_size
from ..model.catalog import Node, subtree_size
from ..visual.treemap import MapRect, find_at, treemap


class DiskMapWidget(QWidget):
    node_selected = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.disk: Node | None = None
        self._rects: list[MapRect] = []
        self.setMouseTracking(True)

    def set_disk(self, disk: Node | None) -> None:
        self.disk = disk
        self._rects = treemap(disk, self.width(), self.height()) if disk else []
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.disk is not None:
            self._rects = treemap(self.disk, self.width(), self.height())

    def _color(self, rect: MapRect) -> QColor:
        item = rect.node.item
        if item.kind == "folder":
            return QColor(210, 210, 210)
        seed = sum(item.type) + sum(item.creator)
        return QColor.fromHsl(seed % 360, 90, 175)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("white"))
        pen = QPen(QColor("white"), 1)
        painter.setPen(pen)
        for rect in self._rects:
            box = rect.node.item
            painter.setBrush(self._color(rect))
            painter.drawRect(int(rect.x), int(rect.y),
                             max(1, int(rect.w)), max(1, int(rect.h)))
            if rect.w > 40 and rect.h > 14:
                painter.setPen(QColor("black"))
                painter.drawText(int(rect.x) + 3, int(rect.y) + 12,
                                 box.name[:max(1, int(rect.w // 7))])
                painter.setPen(pen)
        painter.end()

    def mousePressEvent(self, event) -> None:
        node = find_at(self._rects, event.position().x(), event.position().y())
        if node is not None:
            self.node_selected.emit(node)

    def mouseMoveEvent(self, event) -> None:
        node = find_at(self._rects, event.position().x(), event.position().y())
        if node is not None:
            QToolTip.showText(
                event.globalPosition().toPoint(),
                f"{node.item.name} — {format_size(subtree_size(node))}", self)

    def to_image(self, width: int = 512, height: int = 256) -> QImage:
        """Transparent-background image for label watermarks."""
        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(QColor(0, 0, 0, 0))
        if self.disk is not None:
            rects = treemap(self.disk, width, height)
            painter = QPainter(image)
            painter.setPen(QPen(QColor(255, 255, 255, 120), 1))
            for rect in rects:
                color = self._color(rect)
                color.setAlpha(150)
                painter.setBrush(color)
                painter.drawRect(int(rect.x), int(rect.y),
                                 max(1, int(rect.w)), max(1, int(rect.h)))
            painter.end()
        return image
