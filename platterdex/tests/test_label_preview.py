"""The first label sheet can be previewed without writing a PDF."""

import pytest

from platterdex.labels.preview import first_page_image
from platterdex.labels.sheet import SheetLayout
from platterdex.labels.template import LabelTemplate


def test_first_page_image():
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    template = LabelTemplate("Preview")
    template.add_text("Hello", 2, 2)
    image = first_page_image(SheetLayout(), template,
                             [{"name": "one"}, {"name": "two"}])
    assert not image.isNull()
    assert image.width() > 100 and image.height() > 100
