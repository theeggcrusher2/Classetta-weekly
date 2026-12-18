"""Extended index format, BNDL capture and recursive scanning."""

import struct
from pathlib import Path

import pytest

from disktracker import Item, parse_dtc, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.indexfmt import ExtendedIndex, ItemExtras, VolumeExtras
from platterdex.model.catalog import CatalogDocument
from platterdex.scan.bndl import apply_associations, capture_extras
from platterdex.scan.recursive import scan_recursive


@pytest.fixture
def items():
    return [
        Item(kind="disk", name="Extended", offset=HEADER_SIZE, items=1),
        Item(kind="file", name="doc.txt", depth=1, size=10,
             type=b"TEXT", creator=b"ttxt"),
    ]


def test_dtx_round_trip_and_dt2_compatibility(items, tmp_path):
    dtc = write_dtc(items)
    index = ExtendedIndex(dtc, {"vol": VolumeExtras(path="/vol")},
                          {items[1].offset: ItemExtras(source_path="/vol/doc.txt")})
    path = index.save(tmp_path / "extended.dtx")
    loaded = ExtendedIndex.load(path)
    assert loaded.dtc == dtc
    assert loaded.items[items[1].offset].source_path == "/vol/doc.txt"
    # The embedded catalog is a normal dt2 file.
    assert [i.name for i in parse_dtc(loaded.dtc)] == ["Extended", "doc.txt"]
    doc = CatalogDocument.load(path)
    assert doc.extras[items[1].offset].source_path == "/vol/doc.txt"


def test_bndl_capture_and_association(items, tmp_path):
    from macrt.resfork import Resource, build_fork

    bndl = (b"BNDL" + struct.pack(">HH", 0, 0) + b"TEXT"
            + struct.pack(">H", 0) + struct.pack(">hh", 1, 128))
    fref = b"TEXT" + struct.pack(">h", 1)
    kind = b"kind" + struct.pack(">H", 0) + b"TEXT" + b"\x04Text"
    bitmap = bytes([0xFF] * 128 + [0x00] * 128)
    fork = build_fork([Resource(b"BNDL", 128, bndl),
                       Resource(b"FREF", 129, fref),
                       Resource(b"kind", 130, kind),
                       Resource(b"ICON", 128, bitmap)])
    volume = tmp_path / "vol"
    volume.mkdir()
    (volume / "vol:rsrc").write_bytes(fork)
    (volume / "doc.txt").write_bytes(b"x" * 10)

    scanned = [
        Item(kind="disk", name="vol", offset=0, items=1),
        Item(kind="file", name="doc.txt", depth=1, size=10, type=b"TEXT"),
    ]
    extras = capture_extras(volume, "vol", scanned)
    assert extras.bndl
    assert 128 in extras.icons
    result = {}
    apply_associations(scanned[1:], extras, "vol", result,
                       {b"TEXT": "Text document"})
    info = result[0]
    assert info.icon == "vol/128"
    assert info.association == "TEXT → icon 128"
    assert info.kind_override == "Text document"


def test_recursive_scan_records_source_paths(tmp_path):
    folder = tmp_path / "root"
    folder.mkdir()
    (folder / "hello.txt").write_text("hello")
    items, volumes, extras = scan_recursive(folder)
    assert any(i.name == "hello.txt" for i in items)
    assert volumes
    assert all(info.source_path for info in extras.values())


def test_tree_shows_icon_kind_and_editable_path(items, tmp_path):
    pytest.importorskip("PyQt6")
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication

    from platterdex.model.item_model import CatalogItemModel

    app = QApplication.instance() or QApplication([])
    dtc = write_dtc(items)
    doc = CatalogDocument(items, dtc)
    file_index = next(i for i, item in enumerate(doc.items)
                      if item.name == "doc.txt")
    doc.extras = {file_index: ItemExtras(
        source_path="/vol/doc.txt", icon="vol/128",
        association="TEXT → icon 128", kind_override="Text document")}
    doc.volumes = {"vol": VolumeExtras(icons={128: b"\x89PNG\r\n\x1a\n"})}
    model = CatalogItemModel(doc)
    root = model.index(0, 0)
    child = model.index(0, 0, root)
    assert model.data(model.index(0, 1, root)) == "Text document"
    assert model.data(model.index(0, 7, root)) == "/vol/doc.txt"
    assert model.flags(model.index(0, 7, root)) & Qt.ItemFlag.ItemIsEditable
    assert model.setData(model.index(0, 7, root), "/other/doc.txt")
    assert doc.extras[file_index].source_path == "/other/doc.txt"
