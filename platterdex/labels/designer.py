"""Minimal label template designer."""

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QGraphicsItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QFileDialog,
    QGraphicsView,
    QInputDialog,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..prefs import Preferences
from .fields import FIELDS
from .store import TemplateStore
from .template import LabelTemplate

SCALE = 96.0 / 25.4


class LabelDesigner(QWidget):
    """Draw text, fields and rectangles; save the template as JSON."""

    def __init__(self, template=None, store=None, parent=None):
        super().__init__(parent)
        self.template = template or LabelTemplate()
        self.store = store or TemplateStore(
            Path.home() / ".local" / "share" / "platterdex" / "labels")
        self._pairs = []

        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene, self)
        self.field = QComboBox(self)
        self.field.addItems(FIELDS)
        self.add_text = QPushButton("Add text", self)
        self.add_field = QPushButton("Add field", self)
        self.add_rect = QPushButton("Add rectangle", self)
        self.add_filelist = QPushButton("Add file list", self)
        self.watermark_button = QPushButton("Set watermark…", self)
        self.save_button = QPushButton("Save template", self)
        self.add_text.clicked.connect(self._new_text)
        self.add_field.clicked.connect(self._new_field)
        self.add_rect.clicked.connect(self._new_rect)
        self.add_filelist.clicked.connect(self._new_filelist)
        self.watermark_button.clicked.connect(self._set_watermark)
        self.save_button.clicked.connect(self.save)

        row = QVBoxLayout()
        for widget in (self.add_text, self.field, self.add_field,
                       self.add_rect, self.add_filelist,
                       self.watermark_button,
                       self.save_button, self.view):
            row.addWidget(widget)
        self.setLayout(row)
        self.rebuild()

    def rebuild(self) -> None:
        self.scene.clear()
        self._pairs = []
        w = self.template.width_mm * SCALE
        h = self.template.height_mm * SCALE
        self.scene.setSceneRect(0, 0, w, h)
        for element in self.template.elements:
            if element.kind == "text":
                item = QGraphicsTextItem(element.text)
                item.setDefaultTextColor(Qt.GlobalColor.black)
            elif element.kind == "field":
                item = QGraphicsTextItem(f"<{element.field}>")
                item.setDefaultTextColor(Qt.GlobalColor.darkBlue)
            elif element.kind == "filelist":
                item = QGraphicsTextItem("<file list>")
                item.setDefaultTextColor(Qt.GlobalColor.darkGreen)
            elif element.kind == "rect":
                item = QGraphicsRectItem(0, 0, element.w * SCALE,
                                         element.h * SCALE)
            else:
                continue
            item.setPos(element.x * SCALE, element.y * SCALE)
            item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
            if isinstance(item, QGraphicsTextItem):
                font = item.font()
                font.setPointSizeF(element.font_size)
                item.setFont(font)
            self.scene.addItem(item)
            self._pairs.append((item, element))

    def sync(self) -> None:
        for item, element in self._pairs:
            element.x = item.pos().x() / SCALE
            element.y = item.pos().y() / SCALE

    def _new_text(self) -> None:
        text, ok = QInputDialog.getText(self, "Text", "Text:")
        if ok and text:
            self.sync()
            self.template.add_text(text)
            self.rebuild()

    def _new_field(self) -> None:
        self.sync()
        self.template.add_field(self.field.currentText())
        self.rebuild()

    def _new_rect(self) -> None:
        self.sync()
        self.template.add_rect(2, 2, 20, 5)
        self.rebuild()

    def _new_filelist(self) -> None:
        text, ok = QInputDialog.getText(
            self, "File list", "Columns (comma separated)", "name,size")
        if not ok:
            return
        columns = [part.strip() for part in text.split(",") if part.strip()]
        if not columns:
            return
        names = sorted(Preferences.load().saved_filters)
        choices = ["(none)"] + names
        choice, ok = QInputDialog.getItem(
            self, "File list", "Filter", choices, 0, False)
        if not ok:
            return
        expression = Preferences.load().saved_filters.get(choice, {})
        self.sync()
        self.template.add_filelist(expression, columns)
        self.rebuild()

    def _set_watermark(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Disk usage watermark", "", "Images (*.png *.jpg *.webp)")
        if path:
            self.template.watermark_path = path

    def save(self) -> Path:
        self.sync()
        return self.store.save(self.template)
