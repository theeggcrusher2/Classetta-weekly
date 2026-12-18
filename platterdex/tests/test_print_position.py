"""Start Printing From… and Tweak Position… set the label-print
position the sheet dialog then opens with."""

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication, QDialog, QInputDialog  # noqa: E402

from platterdex.labels.store import TemplateStore  # noqa: E402
from platterdex.ui.main_window import MainWindow  # noqa: E402
from platterdex.ui.sheet_dialog import SheetDialog  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


def test_sheet_dialog_opens_with_the_print_position(tmp_path):
    dialog = SheetDialog([], TemplateStore(tmp_path), start_cell=4,
                         x_offset_mm=-2, y_offset_mm=3)
    layout = dialog.sheet_layout()
    assert (layout.start_cell, layout.x_offset_mm, layout.y_offset_mm) == (4, -2, 3)


def test_start_printing_from_remembers_the_cell(monkeypatch):
    window = MainWindow()
    monkeypatch.setattr(QInputDialog, "getInt",
                        staticmethod(lambda *a, **k: (7, True)))
    window.start_printing_from()
    assert window._print_start_cell == 7
    assert "cell 7" in window.statusBar().currentMessage()
    window.close()


def test_tweak_position_remembers_the_offsets(monkeypatch):
    window = MainWindow()
    monkeypatch.setattr(QDialog, "exec", lambda self: 1)   # as if OK was clicked
    window.tweak_position()
    assert (window._print_x_offset_mm, window._print_y_offset_mm) == (0.0, 0.0)
    assert "not yet implemented" not in window.statusBar().currentMessage()
    window.close()
