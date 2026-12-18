"""Impose labels on sheets and write PDFs."""

from pathlib import Path
from typing import Callable, Dict, Iterable, Optional

from PyQt6.QtCore import QMarginsF
from PyQt6.QtGui import QPageLayout, QPageSize, QPainter, QPdfWriter

from .render import render
from .sheet import SheetLayout
from .template import LabelTemplate

MM_PER_INCH = 25.4


def render_sheet(painter: QPainter, layout: SheetLayout,
                 template: LabelTemplate, values: Iterable[Dict[str, str]],
                 dpi: float = 96.0,
                 new_page: Optional[Callable[[], None]] = None,
                 nodes=None) -> int:
    """Draw all labels; return the number of pages used."""
    scale = dpi / MM_PER_INCH
    per_page = layout.cells - layout.start_cell
    if per_page < 1:
        raise ValueError("start cell is past the last cell")
    labels = list(values)
    pages = 0
    for offset in range(0, len(labels), per_page):
        if pages and new_page is not None:
            new_page()
        page = labels[offset:offset + per_page]
        for index, item_values in enumerate(page):
            cell = layout.start_cell + index
            x, y = layout.cell_position(cell)
            painter.save()
            painter.translate(int(x * scale), int(y * scale))
            render(template, item_values, painter, dpi, nodes)
            painter.restore()
        pages += 1
    return max(pages, 1)


def to_pdf(path, layout: SheetLayout, template: LabelTemplate,
           values: Iterable[Dict[str, str]], nodes=None) -> Path:
    """Write a PDF with one page per sheet of labels."""
    target = Path(path)
    writer = QPdfWriter(str(target))
    size = QPageSize(QPageSize.PageSizeId.A4)
    if abs(layout.page_width_mm - 215.9) < 1 and abs(layout.page_height_mm - 279.4) < 1:
        size = QPageSize(QPageSize.PageSizeId.Letter)
    writer.setPageSize(size)
    writer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Millimeter)
    dpi = writer.resolution()
    painter = QPainter(writer)
    render_sheet(painter, layout, template, values, dpi, writer.newPage, nodes)
    painter.end()
    return target
