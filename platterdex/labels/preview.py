"""In-app preview of the first imposed label sheet."""

from typing import Dict, Iterable, Optional

from PyQt6.QtGui import QColor, QImage, QPainter

from .print import render_sheet
from .sheet import SheetLayout
from .template import LabelTemplate

MM_PER_INCH = 25.4


def first_page_image(layout: SheetLayout, template: LabelTemplate,
                     values: Iterable[Dict[str, str]], nodes=None,
                     dpi: float = 96.0) -> QImage:
    """Render the first sheet page to an image."""
    image = QImage(int(layout.page_width_mm * dpi / MM_PER_INCH),
                   int(layout.page_height_mm * dpi / MM_PER_INCH),
                   QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    per_page = max(1, layout.cells - layout.start_cell)
    page = list(values)[:per_page]
    render_sheet(painter, layout, template, page, dpi, None, nodes)
    painter.end()
    return image
