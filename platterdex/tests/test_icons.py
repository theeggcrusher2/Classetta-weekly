"""Bundled icon assets and About window."""

import struct
from pathlib import Path

import pytest

from platterdex.icons import ICONS, icon_path, qt_icon

pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


def test_icon_assets_exist():
    for name in ("app", "dt1", "dt2"):
        png = icon_path(name)
        assert png.is_file() and png.stat().st_size > 0
        icns = ICONS / f"{name}.icns"
        data = icns.read_bytes()
        assert data[:4] == b"icns"
        assert struct.unpack(">I", data[4:8])[0] == len(data)
    with pytest.raises(ValueError):
        icon_path("nope")


def test_qicon_loads():
    icon = qt_icon("app")
    assert not icon.isNull()


def test_help_and_about_credit_disktracker_py():
    from pathlib import Path

    from PyQt6.QtWidgets import QLabel

    from platterdex.ui.about_dialog import AboutDialog

    help_text = (Path(__file__).resolve().parents[1] / "help" / "index.html")
    help_text = help_text.read_text(encoding="utf-8")
    assert "disktracker.py" in help_text
    assert "Inspired by DiskTracker 2.4.7" in help_text

    dialog = AboutDialog()
    labels = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "disktracker.py" in labels
    assert "Inspired by DiskTracker 2.4.7" in labels
    dialog.close()


def test_item_type_icons():
    from disktracker import Item
    from disktracker.disktracker import HEADER_SIZE

    from platterdex.model.catalog import CatalogDocument
    from platterdex.model.item_model import CatalogItemModel

    for name in ("floppy", "cd", "hd", "folder"):
        assert icon_path(name).is_file()

    items = [Item(kind="disk", name="Volume", offset=HEADER_SIZE, items=2,
                  size=700 * 1024 * 1024),
             Item(kind="folder", name="Docs", depth=1),
             Item(kind="file", name="a.txt", depth=1)]
    model = CatalogItemModel(CatalogDocument(items))
    root = model.index(0, 0)
    assert model.data(root, Qt.ItemDataRole.DecorationRole) is not None
    assert model.data(model.index(0, 0, root),
                      Qt.ItemDataRole.DecorationRole) is not None


def test_icon_map_from_type_creator(tmp_path):
    from disktracker import Item

    from platterdex.indexfmt import ExtendedIndex, VolumeExtras

    png = (ICONS / "app.png").read_bytes()
    index = ExtendedIndex(b"", {"vol": VolumeExtras(icon_map={"TEXT/ttxt": png})})
    path = index.save(tmp_path / "icons.dtx")
    loaded = ExtendedIndex.load(path)
    assert loaded.icon_png("TEXT/ttxt") == png


def test_about_window():
    from PyQt6.QtWidgets import QLabel

    from platterdex.ui.about_dialog import AboutDialog

    dialog = AboutDialog()
    assert "Platterdex" in dialog.windowTitle()
    assert any(label.pixmap() and not label.pixmap().isNull()
               for label in dialog.findChildren(QLabel))
    dialog.close()
