"""Disk usage map tests."""

import pytest

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.model.catalog import CatalogDocument
from platterdex.visual.treemap import find_at, treemap

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def document(tmp_path):
    items = [
        Item(kind="disk", name="Map", offset=HEADER_SIZE, items=3),
        Item(kind="folder", name="Docs", depth=1, items=1, descendants=1),
        Item(kind="file", name="big.bin", depth=2, size=900),
        Item(kind="file", name="small.txt", depth=1, size=100),
    ]
    path = tmp_path / "map.dtc"
    path.write_bytes(write_dtc(items))
    return CatalogDocument.load(path)


def test_treemap_covers_disk(document):
    rects = treemap(document.roots[0], 200, 100)
    assert len(rects) == 2
    area = sum(r.w * r.h for r in rects)
    assert 19000 <= area <= 20100
    assert find_at(rects, 1, 1) is not None


def test_map_widget_click_and_image(document):
    from platterdex.ui.disk_map import DiskMapWidget

    widget = DiskMapWidget()
    widget.resize(200, 100)
    widget.set_disk(document.roots[0])
    assert widget._rects
    received = []
    widget.node_selected.connect(received.append)
    rect = widget._rects[0]
    widget.mousePressEvent(type("Event", (), {
        "position": lambda self: type("Point", (), {"x": lambda s: rect.x + 1,
                                                      "y": lambda s: rect.y + 1})()
    })())
    assert received and received[0].item.kind == "file"
    image = widget.to_image(64, 32)
    assert not image.isNull()


def test_watermark_in_template(tmp_path):
    from platterdex.labels.template import LabelTemplate

    template = LabelTemplate("Watermarked")
    template.watermark_path = str(tmp_path / "map.png")
    template.watermark_opacity = 0.3
    path = template.save(tmp_path / "wm.json")
    loaded = LabelTemplate.load(path)
    assert loaded.watermark_path == template.watermark_path
    assert loaded.watermark_opacity == 0.3
