"""Catalog printing to PDF via QPainter."""

from pathlib import Path
from typing import Iterable, Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QFontMetrics, QPainter, QPageSize, QPdfWriter

from ..model.catalog import Node
from .text import COLUMNS, field_text

LINE_HEIGHT = 14
MARGIN = 36


def to_pdf(path, nodes: Iterable[Node], columns: Sequence[str] = COLUMNS,
           title: str = "Platterdex catalog") -> Path:
    """Write a multi-page PDF table of the given nodes."""
    target = Path(path)
    writer = QPdfWriter(str(target))
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setResolution(96)
    painter = QPainter(writer)
    font = QFont("Helvetica", 8)
    painter.setFont(font)
    metrics = QFontMetrics(font)
    height = writer.height()
    width = writer.width()
    top = MARGIN
    y = top

    def heading(row: Sequence[str]) -> None:
        painter.setFont(QFont("Helvetica", 8, QFont.Weight.Bold))
        painter.drawText(MARGIN, y, "  ".join(row))
        painter.setFont(font)

    heading([title])
    y += LINE_HEIGHT * 2
    heading(list(columns))
    y += LINE_HEIGHT
    for node in nodes:
        if y + LINE_HEIGHT > height - MARGIN:
            writer.newPage()
            y = top
            heading(list(columns))
            y += LINE_HEIGHT
        row = [field_text(node, column) for column in columns]
        text = "  ".join(value for value in row if value)
        painter.drawText(MARGIN, y, metrics.elidedText(text, Qt.TextElideMode.ElideRight, width - 2 * MARGIN))
        y += LINE_HEIGHT
    painter.end()
    return target
