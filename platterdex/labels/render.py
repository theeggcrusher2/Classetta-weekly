"""Render a label template with QPainter."""

from pathlib import Path
from typing import Dict

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPen

from .template import LabelTemplate

MM_PER_INCH = 25.4


def render(template: LabelTemplate, values: Dict[str, str],
           painter: QPainter, dpi: float = 96.0, nodes=None) -> None:
    """Draw one label at the given resolution."""
    scale = dpi / MM_PER_INCH
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if template.watermark_path:
        image = QImage(str(Path(template.watermark_path)))
        if not image.isNull():
            painter.save()
            painter.setOpacity(template.watermark_opacity)
            painter.drawImage(QRectF(0, 0, template.width_mm * scale,
                                     template.height_mm * scale), image)
            painter.restore()
    for element in template.elements:
        if element.kind == "rect":
            painter.setPen(QPen(QColor("#333333"), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(element.x * scale, element.y * scale,
                                    element.w * scale, element.h * scale))
    for text, x, y, size in template.text_elements(values, nodes):
        font = painter.font()
        font.setPointSizeF(size)
        painter.setFont(font)
        painter.setPen(QColor("#000000"))
        painter.drawText(int(x * scale), int((y + size * 0.35) * scale), text)


def to_image(template: LabelTemplate, values: Dict[str, str],
             dpi: float = 96.0, nodes=None) -> QImage:
    """Preview a label as an RGB image."""
    scale = dpi / MM_PER_INCH
    image = QImage(int(template.width_mm * scale),
                   int(template.height_mm * scale),
                   QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    render(template, values, painter, dpi, nodes)
    painter.end()
    return image
