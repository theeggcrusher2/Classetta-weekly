"""Regression tests for layout/menu findings from the structure audit."""

import struct
import tempfile
import zipfile
from pathlib import Path

import pytest

from disktracker import Item, parse_dtc, write_dtc
from disktracker.disktracker import HEADER_SIZE, scan_records
from disktracker.lazy import LazyDtcCatalog
from platterdex.indexfmt import ExtendedIndex, ItemExtras
from platterdex.kinds import kind_for
from platterdex.model.catalog import CatalogDocument
from platterdex.ui.main_window import MainWindow


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_menu_actions_enabled_after_open():
    window = MainWindow("dt2/system 6 8.dtx")
    for name in ("_serial_action", "_update_action", "_locate_action",
                 "_compare_action", "_expand_action"):
        assert getattr(window, name).isEnabled(), name
    window.close()


def test_record_ref_keeps_dates_and_disk_count(tmp_path):
    items = [Item(kind="disk", name="d", offset=HEADER_SIZE, items=1,
                  created=111, modified=222),
             Item(kind="file", name="f", depth=1, size=4,
                  created=333, modified=444)]
    data = write_dtc(items)
    refs = scan_records(data)
    assert refs[0].items == 1
    assert (refs[1].created, refs[1].modified) == (333, 444)


def test_lazy_catalog_reports_a_size():
    data = write_dtc([Item(kind="disk", name="d", offset=HEADER_SIZE,
                           items=1),
                      Item(kind="file", name="f", depth=1, size=4)])
    catalog = LazyDtcCatalog(data)
    assert len(catalog) > 0  # was always 0 before the fix


def test_pdf_kind_with_and_without_trailing_space():
    assert kind_for(Item(kind="file", name="a", type=b"PDF ")) == (
        "PDF Document")
    assert kind_for(Item(kind="file", name="a", type=b"PDF")) == (
        "PDF Document")


def test_finder_flags_survive_dtx_round_trip(tmp_path):
    items = [Item(kind="disk", name="d", offset=HEADER_SIZE, items=1),
             Item(kind="file", name="f", depth=1, size=4)]
    data = write_dtc(items)
    parsed = parse_dtc(data)
    index = ExtendedIndex(
        data, {}, {parsed[1].offset: ItemExtras(finder_flags=0x8000)})
    path = index.save(tmp_path / "flags.dtx")
    doc = CatalogDocument.load(path)
    assert doc.extras[1].finder_flags == 0x8000


def test_selection_survives_view_switch():
    window = MainWindow("dt2/system 6 8.dtx")
    root = window._model.index(0, 0)
    child = window._model.index(1, 0, root)
    expected = window._model.node_at(child).item.name
    window.tree.setCurrentIndex(child)

    window.show_column_view()
    assert window.columns.current_node().item.name == expected
    window.show_tree_view()
    assert window._model.node_at(window.tree.currentIndex()).item.name == expected
    window.close()


def test_image_flags_survive_scan_to_index(tmp_path):
    from disktracker.index import index_image
    import py7zr

    archive = Path(
        "/media/ludgates/Emulation/Apple/1983-Present Mac OS/"
        "1988-92 System Software 6.x/"
        "1988.04 System Software 6.0.0 (800K).7z")
    if not archive.exists():
        pytest.skip("System 6 fixture not present")
    with py7zr.SevenZipFile(archive) as z:
        names = [n for n in z.getnames() if "System Tools.image" in n]
        if not names:
            pytest.skip("image member not present")
        z.extract(path=tmp_path, targets=[names[0]])
    image = next(tmp_path.rglob("*System Tools.image"))
    items = index_image(image)
    assert any(item.finder_flags for item in items if item.kind != "disk")
    extras = {item.offset: ItemExtras(source_path=item.name)
              for item in items}
    doc = CatalogDocument.from_scan(items, {}, extras)
    assert any(extra.finder_flags for extra in doc.extras.values())
    reloaded = CatalogDocument.load(doc.save(tmp_path / "flags.dtx"))
    assert any(extra.finder_flags for extra in reloaded.extras.values())


def test_damaged_catalog_refuses_to_load_or_save(tmp_path):
    import json
    import zipfile

    path = tmp_path / "damaged.dtx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("CATALOG", b"\x00" * 512)
        z.writestr("INDEX.json", json.dumps(
            {"format": "platterdex-index", "version": 1,
             "volumes": {}, "items": {}, "icons": {}}))
    with pytest.raises(ValueError, match="damaged extended index"):
        CatalogDocument.load(path)
    with pytest.raises(ValueError, match="damaged CATALOG"):
        ExtendedIndex(b"\x00" * 512).save(
            tmp_path / "out.dtx", atomic=True)


def test_index_schema_version_guard(tmp_path):
    import json

    path = tmp_path / "future.dtx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("CATALOG", b"")
        z.writestr("INDEX.json", json.dumps(
            {"format": "platterdex-index", "version": 999,
             "volumes": {}, "items": {}, "icons": {}}))
    import pytest
    with pytest.raises(ValueError, match="newer than"):
        ExtendedIndex.load(path)
