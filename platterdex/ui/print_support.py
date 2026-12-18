"""Host page setup and printing for catalog reports."""

from __future__ import annotations

from typing import Iterable, Sequence

from PyQt6.QtGui import QPainter
from PyQt6.QtPrintSupport import QPageSetupDialog, QPrintDialog, QPrinter

from ..model.catalog import Node
from ..model.search import field_value


def page_setup(printer: QPrinter, parent=None) -> bool:
    dialog = QPageSetupDialog(printer, parent)
    return dialog.exec() == dialog.DialogCode.Accepted


def print_catalog(printer: QPrinter, nodes: Iterable[Node],
                  columns: Sequence[str], title: str = "Platterdex catalog") -> bool:
    """Print a simple text report to the host's selected printer."""
    dialog = QPrintDialog(printer)
    if dialog.exec() != dialog.DialogCode.Accepted:
        return False
    painter = QPainter(printer)
    font = painter.font()
    font.setPointSizeF(9)
    painter.setFont(font)
    lines = [title, ""]
    lines.append("  ".join(columns))
    lines.append("-" * 60)
    for node in nodes:
        cells = []
        for column in columns:
            value = field_value(node, column)
            cells.append("" if value is None else str(value))
        lines.append("  ".join(cells))
    rect = printer.pageLayout().paintRectPixels(printer.resolution())
    y = rect.top()
    step = painter.fontMetrics().height() + 2
    for line in lines:
        if y + step > rect.bottom():
            printer.newPage()
            y = rect.top()
        painter.drawText(int(rect.left()), int(y), line)
        y += step
    painter.end()
    return True
