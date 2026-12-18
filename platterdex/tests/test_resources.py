"""Resource usage and reader-guard regressions."""

import json
import zipfile

import pytest

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE

import platterdex.indexfmt as indexfmt
import platterdex.model.catalog as catalog_module
from platterdex.indexfmt import ExtendedIndex, INDEX_ENTRY
from platterdex.kinds import _kind_for_codes, kind_for
from platterdex.model.catalog import CatalogDocument
from platterdex.model.item_model import ICON_CACHE_LIMIT, CatalogItemModel


def test_large_catalog_is_mapped(tmp_path, monkeypatch):
    items = [Item(kind="disk", name="Big", offset=HEADER_SIZE, items=1),
             Item(kind="file", name="a.txt", depth=1, size=1)]
    path = tmp_path / "big.dtc"
    path.write_bytes(write_dtc(items))
    monkeypatch.setattr(catalog_module, "MMAP_THRESHOLD", 1)
    doc = CatalogDocument.load(path)
    assert doc._mmap is not None
    assert doc.item_count == 2
    doc.close()
    assert doc._mmap is None


def test_kind_lookup_is_cached():
    _kind_for_codes.cache_clear()
    item = Item(kind="file", name="a.txt", type=b"APPL")
    assert kind_for(item) == "Application"
    assert kind_for(item) == "Application"
    assert _kind_for_codes.cache_info().hits >= 1


def test_icon_cache_is_bounded():
    pytest.importorskip("PyQt6")
    from pathlib import Path

    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    png = (Path(__file__).resolve().parents[1] / "resources" / "icons"
           / "app.png").read_bytes()
    doc = CatalogDocument([])
    doc.extended = type("X", (), {"icon_png": lambda self, ref: png})()
    model = CatalogItemModel(doc)
    for i in range(ICON_CACHE_LIMIT + 10):
        model._icon(f"vol{i}/1")
    assert len(model._icons) == ICON_CACHE_LIMIT


def test_dirty_save_from_mapped_document(tmp_path, monkeypatch):
    from disktracker import parse_dtc

    items = [Item(kind="disk", name="Mapped", offset=HEADER_SIZE, items=1),
             Item(kind="file", name="a.txt", depth=1, size=2)]
    path = tmp_path / "mapped.dtc"
    path.write_bytes(write_dtc(items))
    monkeypatch.setattr(catalog_module, "MMAP_THRESHOLD", 1)
    doc = CatalogDocument.load(path)
    assert doc._mmap is not None
    edited = doc.items[1]
    edited.name = "renamed.txt"
    edited.raw = b""  # force a rebuild of just this record
    doc.dirty = True
    out = doc.save(tmp_path / "mapped-out.dtc")
    assert [i.name for i in parse_dtc(out.read_bytes())] == [
        "Mapped", "renamed.txt"]
    doc.close()


def test_lazy_document_supports_core_features(tmp_path, monkeypatch):
    from platterdex.export.text import export_text
    from platterdex.model.search import Criterion, flatten, search
    from platterdex.model.duplicates import find_duplicates

    items = [
        Item(kind="disk", name="Core", offset=HEADER_SIZE, items=2),
        Item(kind="file", name="same.txt", depth=1, size=10, type=b"TEXT"),
        Item(kind="file", name="same.txt", depth=1, size=10, type=b"TEXT"),
    ]
    path = tmp_path / "core.dtc"
    path.write_bytes(write_dtc(items))
    monkeypatch.setattr(catalog_module, "MMAP_THRESHOLD", 1)
    doc = CatalogDocument.load(path)
    hits, missing = search(doc, Criterion("name", "equals", "same.txt"))
    assert len(hits) == 2 and not missing
    assert len(find_duplicates(doc)) == 1
    assert "same.txt" in export_text(flatten(doc))
    assert doc.roots[0].size_cache == 20
    doc.close()


def test_lazy_save_and_disk_migration(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication

    from platterdex.model.item_model import DISK_MIME, _unpack

    app = QApplication.instance() or QApplication([])
    items = [
        Item(kind="disk", name="Lazy", offset=HEADER_SIZE, items=1),
        Item(kind="file", name="a.txt", depth=1, size=2),
    ]
    raw = write_dtc(items)
    path = tmp_path / "migrate.dtc"
    path.write_bytes(raw)
    monkeypatch.setattr(catalog_module, "MMAP_THRESHOLD", 1)
    monkeypatch.setattr(catalog_module, "LAZY_NODE_THRESHOLD", 1)

    doc = CatalogDocument.load(path)
    model = CatalogItemModel(doc)
    data = model.mimeData([model.index(0, 0)])
    payload = json.loads(bytes(data.data(DISK_MIME)).decode())
    disk = _unpack(payload["disks"][0][0])
    assert disk.kind == "disk" and disk.name == "Lazy"
    assert disk.raw == raw[HEADER_SIZE:HEADER_SIZE + len(disk.raw)]
    migrated = _unpack(payload["disks"][0][1])
    assert migrated.name == "a.txt" and migrated.kind == "file"

    from platterdex.ui.main_window import MainWindow
    target = CatalogDocument([Item(kind="disk", name="Target",
                                   offset=HEADER_SIZE)])
    window = MainWindow()
    window._document = target
    window._model.set_document(target)
    window.import_disks(json.dumps(payload))
    assert any(i.name == "a.txt" for i in target.items)
    window.close()
    # Save after an in-memory metadata edit must not rewrite bytes.
    doc.extras[1] = type("E", (), {"source_path": "/x"})()
    doc.dirty = True
    assert doc.save(tmp_path / "out.dtc").read_bytes() == raw
    doc.close()


def test_item_level_lazy_loading(tmp_path, monkeypatch):
    from platterdex.model.catalog import LazyItemList

    items = [
        Item(kind="disk", name="Lazy", offset=HEADER_SIZE, items=2),
        Item(kind="folder", name="Docs", depth=1, items=1, descendants=1),
        Item(kind="file", name="a.txt", depth=2, size=2),
        Item(kind="file", name="b.txt", depth=1, size=4),
    ]
    raw = write_dtc(items)
    path = tmp_path / "lazy.dtc"
    path.write_bytes(raw)
    monkeypatch.setattr(catalog_module, "MMAP_THRESHOLD", 1)

    def no_full_parse(data):
        raise AssertionError("full parse should be skipped in lazy mode")

    monkeypatch.setattr(catalog_module, "parse_dtc", no_full_parse)
    doc = CatalogDocument.load(path)
    assert isinstance(doc.items, LazyItemList)
    assert doc.lazy
    assert len(doc.items) == 4
    assert doc.items[2].name == "a.txt"
    assert doc.roots[0].size_cache == 6
    assert sum(1 for _ in doc.iter_nodes()) == 4
    assert doc.save(tmp_path / "saved.dtc").read_bytes() == raw
    doc.close()


def test_lazy_tree_loads_children_on_demand(monkeypatch):
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    from platterdex.model.search import flatten

    app = QApplication.instance() or QApplication([])
    items = [
        Item(kind="disk", name="Lazy", offset=HEADER_SIZE, items=2),
        Item(kind="folder", name="Docs", depth=1, items=1, descendants=1),
        Item(kind="file", name="a.txt", depth=2, size=2),
        Item(kind="file", name="b.txt", depth=1, size=4),
    ]
    monkeypatch.setattr(catalog_module, "LAZY_NODE_THRESHOLD", 2)
    from disktracker import write_dtc
    doc = CatalogDocument(items, write_dtc(items))
    assert doc.lazy
    assert not doc.roots[0].loaded
    assert doc.roots[0].children == []
    assert len(list(doc.iter_nodes())) == 4
    assert len(flatten(doc)) == 4

    model = CatalogItemModel(doc)
    root = model.index(0, 0)
    assert model.canFetchMore(root)
    model.fetchMore(root)
    assert not model.canFetchMore(root)
    assert model.rowCount(root) == 2
    assert model.data(model.index(0, 0, root)) == "Docs"


def test_scan_worker_cancel_and_result(tmp_path, monkeypatch):
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    import platterdex.scan.worker as worker_module
    from platterdex.scan.worker import ScanWorker

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(
        worker_module, "scan_directory",
        lambda p: [Item(kind="disk", name="Worker", items=0)])

    cancelled = ScanWorker(str(tmp_path))
    received = []
    cancelled.finished_items.connect(received.append)
    cancelled.cancel()
    cancelled.run()
    assert received == []

    worker = ScanWorker(str(tmp_path))
    worker.finished_items.connect(received.append)
    worker.run()
    assert len(received) == 1
    assert received[0][0][0].name == "Worker"


def test_scanner_format_registry(tmp_path, monkeypatch):
    import platterdex.scan.recursive as recursive

    def loader(path, offset):
        return [Item(kind="file", name="from-loader", depth=1)]

    recursive.register_scanner_format("platterdex-test", loader)
    monkeypatch.setattr(recursive, "_detect_format", lambda p: "platterdex-test")
    target = tmp_path / "blob.bin"
    target.write_bytes(b"x")
    assert [i.name for i in recursive.scan_embedded(target)] == ["from-loader"]


def test_dtx_entry_size_guard(tmp_path, monkeypatch):
    index = ExtendedIndex(b"disktrak" + b"\x00" * 16)
    path = index.save(tmp_path / "small.dtx")
    monkeypatch.setattr(indexfmt, "MAX_CATALOG_BYTES", 4)
    try:
        ExtendedIndex.load(path)
        assert False, "oversized catalog entry should be rejected"
    except ValueError as exc:
        assert "too large" in str(exc)

    with zipfile.ZipFile(path) as archive:
        assert INDEX_ENTRY in archive.namelist()
