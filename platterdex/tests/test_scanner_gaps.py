"""Nested archive, image and application-association regressions."""

import shutil
import struct
from pathlib import Path

import pytest

from disktracker import Item
from disktracker.disktracker import HEADER_SIZE

from platterdex.indexfmt import ExtendedIndex
from platterdex.scan.bndl import apply_application_associations
from platterdex.scan.recursive import scan_embedded, scan_recursive
from platterdex.model.catalog import CatalogDocument

pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


def test_sevenzip_kind_and_catalog_expansion(tmp_path):
    from disktracker import write_dtc
    from platterdex.kinds import kind_for
    from platterdex.scan.recursive import expand_archives

    py7zr = pytest.importorskip("py7zr")
    assert kind_for(Item(kind="file", name="x.7z")) == "7-Zip Archive"

    source = tmp_path / "inner.txt"
    source.write_text("hello")
    archive = tmp_path / "volume.7z"
    with py7zr.SevenZipFile(archive, "w") as z:
        z.write(source, "inner.txt")

    doc = CatalogDocument([Item(kind="disk", name="D", offset=HEADER_SIZE,
                                items=1),
                           Item(kind="file", name="volume.7z", depth=1,
                                size=100)], write_dtc([
                                   Item(kind="disk", name="D",
                                        offset=HEADER_SIZE, items=1),
                                   Item(kind="file", name="volume.7z",
                                        depth=1, size=100)]))
    assert kind_for(next(i for i in doc.items
                         if i.name == "volume.7z")) == "7-Zip Archive"
    count = expand_archives(doc, tmp_path)
    assert count == 1
    assert any(i.name == "inner.txt" for i in doc.items)
    assert doc.dirty


def test_folder_scan_defaults_to_source_paths_and_recursion(tmp_path):
    from platterdex.scan.prefs import ScanPrefs
    from platterdex.scan.worker import ScanWorker

    py7zr = pytest.importorskip("py7zr")
    assert ScanPrefs().recursive_scanning

    nested = tmp_path / "images"
    nested.mkdir()
    source = tmp_path / "inner.txt"
    source.write_text("hello")
    with py7zr.SevenZipFile(nested / "volume.7z", "w") as z:
        z.write(source, "inner.txt")

    worker = ScanWorker(str(tmp_path), recursive=True)
    received = []
    worker.finished_items.connect(received.append)
    worker.run()
    items, _, extras = received[0]
    assert any(i.name == "volume.7z" for i in items)
    assert any(i.name == "inner.txt" for i in items)
    assert any(e.source_path for e in extras.values())


def test_archive_child_order_and_saved_records(tmp_path):
    from disktracker import parse_dtc, write_dtc
    from platterdex.indexfmt import ItemExtras
    from platterdex.scan.recursive import expand_archives

    source = Path(
        "/media/ludgates/Emulation/Apple/1983-Present Mac OS/"
        "1988-92 System Software 6.x/"
        "1992.02 System Software 6.0.8L (Classic) (1.44M).7z")
    if not source.exists():
        pytest.skip("System 6 archive fixture not present")
    items = [Item(kind="disk", name="D", offset=HEADER_SIZE, items=1),
             Item(kind="file", name=source.name, depth=1,
                  size=source.stat().st_size)]
    raw = write_dtc(items)
    catalog = tmp_path / "c.dtc"
    catalog.write_bytes(raw)
    doc = CatalogDocument.load(catalog)
    doc.extras[1] = ItemExtras(source_path=str(source))
    assert expand_archives(doc, tmp_path) > 50

    archive = doc.roots[0].children[0]
    assert len(archive.children) == 2
    for image in archive.children:
        assert image.item.name.endswith(".image")
        assert image.children and image.children[0].item.kind == "disk"
        assert image.children[0].children

    out = doc.save(tmp_path / "saved.dtc")
    assert len(parse_dtc(out.read_bytes())) == len(doc.items)


def test_diskcopy42_images_inside_archive_are_recursed():
    path = Path(
        "/media/ludgates/Emulation/Apple/1983-Present Mac OS/"
        "1988-92 System Software 6.x/"
        "1992.02 System Software 6.0.8L (Classic) (1.44M).7z")
    if not path.exists():
        pytest.skip("System 6 archive fixture not present")
    items = scan_embedded(path)
    names = [i.name for i in items]
    assert "6.0.8L System Additions.image" in names
    assert "6.0.8L System Additions" in names  # unwrapped HFS volume
    assert "CloseView" in names
    assert not any("System/" in name for name in names)


def test_archives_in_nested_folders_are_recursed(tmp_path):
    py7zr = pytest.importorskip("py7zr")
    from platterdex.scan.recursive import scan_recursive

    root = tmp_path / "vol"
    (root / "a" / "b").mkdir(parents=True)
    source = tmp_path / "inner.txt"
    source.write_text("hello")
    archive = root / "a" / "b" / "inner.7z"
    with py7zr.SevenZipFile(archive, "w") as z:
        z.write(source, "inner.txt")

    items, volumes, extras = scan_recursive(root, max_depth=3)
    names = [item.name for item in items]
    assert "inner.7z" in names
    assert "inner.txt" in names  # the archive's contents were indexed
    paths = [extra.source_path for extra in extras.values()]
    assert str(archive) in paths
    assert not any(p.endswith("/vol/inner.7z") for p in paths)


def test_catalog_open_expands_archives_in_subfolders(tmp_path):
    from disktracker import write_dtc
    from platterdex.ui.main_window import MainWindow

    py7zr = pytest.importorskip("py7zr")
    nested = tmp_path / "images"
    nested.mkdir()
    source = tmp_path / "inner.txt"
    source.write_text("hello")
    with py7zr.SevenZipFile(nested / "volume.7z", "w") as z:
        z.write(source, "inner.txt")
    items = [Item(kind="disk", name="D", offset=HEADER_SIZE, items=1),
             Item(kind="file", name="volume.7z", depth=1, size=100)]
    catalog = tmp_path / "catalog.dtc"
    catalog.write_bytes(write_dtc(items))

    window = MainWindow()
    window.open(catalog)
    assert any(i.name == "inner.txt" for i in window._document.items)
    window.close()


def test_disk_mount_path_fallback():
    from disktracker import write_dtc

    disk = Item(kind="disk", name="D", offset=HEADER_SIZE, items=0,
                suffix=b"junk Volumes/Some Disk\x00more")
    doc = CatalogDocument([disk], write_dtc([disk]))
    assert doc.source_path_for(doc.roots[0]) == "Volumes/Some Disk"


def test_stuffit_is_listed_and_explorable_after_save(tmp_path):
    from disktracker import parse_dtc, write_dtc
    from platterdex.kinds import kind_for
    from platterdex.ui.main_window import MainWindow

    source = Path("/tmp/fontz-dtc_1.sit")
    if not source.exists():
        pytest.skip("StuffIt fixture not downloaded")
    shutil.copy(source, tmp_path / "fonts.sit")
    items = [Item(kind="disk", name="D", offset=HEADER_SIZE, items=1),
             Item(kind="file", name="fonts.sit", depth=1, size=source.stat().st_size)]
    catalog = tmp_path / "catalog.dtc"
    catalog.write_bytes(write_dtc(items))

    window = MainWindow(catalog)
    doc = window._document
    archive = next(i for i in doc.items if i.name == "fonts.sit")
    assert archive.kind == "file"
    assert archive.size == source.stat().st_size
    assert kind_for(archive) == "StuffIt Archive"
    archive_node = next(n for n in doc.roots[0].children
                        if n.item.name == "fonts.sit")
    assert archive_node.children
    assert any(n.item.name == "fontz.dtc" for n in archive_node.children)

    window.save()
    saved = parse_dtc(catalog.read_bytes())
    assert any(i.name == "fontz.dtc" for i in saved)
    assert any(i.name == "fonts.sit" and i.kind == "file" for i in saved)
    window.close()


def test_save_as_adds_dtx_extension(tmp_path, monkeypatch):
    from disktracker import write_dtc
    from PyQt6.QtWidgets import QFileDialog, QInputDialog
    from platterdex.ui.main_window import MainWindow

    items = [Item(kind="disk", name="D", offset=HEADER_SIZE, items=0)]
    catalog = tmp_path / "catalog.dtc"
    catalog.write_bytes(write_dtc(items))
    window = MainWindow(catalog)
    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda *a, **k: (
                            "Platterdex Extended (.dtx)", True)))
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (
                            str(tmp_path / "noext"), "")))
    window.save_as()
    assert (tmp_path / "noext.dtx").exists()
    assert ExtendedIndex.load(tmp_path / "noext.dtx").dtc == catalog.read_bytes()

    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda *a, **k: (
                            "DiskTracker 2 (.dtc)", True)))
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (
                            str(tmp_path / "typed.dtc"), "")))
    window.save_as()
    assert (tmp_path / "typed.dtc").exists()
    window.close()


def test_source_path_falls_back_to_catalog_directory(tmp_path):
    from disktracker import write_dtc

    items = [Item(kind="disk", name="D", offset=HEADER_SIZE, items=1),
             Item(kind="file", name="a.7z", depth=1, size=1)]
    path = tmp_path / "catalog.dtc"
    path.write_bytes(write_dtc(items))
    doc = CatalogDocument.load(path)
    assert doc.source_path_for(doc.roots[0]) == str(tmp_path)
    assert doc.source_path_for(doc.roots[0].children[0]) == str(
        tmp_path / "a.7z")


def test_dmg_images_are_indexed():
    from disktracker import index_image

    path = Path(__file__).resolve().parents[2] / "dt2" / "DiskTracker_2.4.7.dmg"
    if not path.exists():
        pytest.skip("DMG fixture not present")
    items = index_image(path)
    assert items and items[0].kind == "disk"
    assert len(items) > 10


def test_disk_rows_are_draggable():
    from platterdex.model.item_model import CatalogItemModel

    doc = CatalogDocument([Item(kind="disk", name="D", offset=HEADER_SIZE,
                                items=0)])
    model = CatalogItemModel(doc)
    assert model.flags(model.index(0, 0)) & Qt.ItemFlag.ItemIsDragEnabled


def test_sevenzip_members_are_indexed(tmp_path):
    py7zr = pytest.importorskip("py7zr")
    path = tmp_path / "test.7z"
    source = tmp_path / "inner.txt"
    source.write_text("hello")
    with py7zr.SevenZipFile(path, "w") as archive:
        archive.write(source, "inner.txt")
    items = scan_embedded(path)
    assert any(i.name == "inner.txt" for i in items)


def test_nested_stuffit_is_recursed(tmp_path):
    source = Path("/tmp/fontz-dtc_1.sit")
    if not source.exists():
        pytest.skip("nested archive fixture not downloaded")
    folder = tmp_path / "nested"
    folder.mkdir()
    shutil.copy(source, folder / "fonts.sit")
    items, _, _ = scan_recursive(folder, max_depth=2)
    names = [i.name for i in items]
    assert "fonts.sit" in names and "fontz.dtc" in names


def test_application_bundle_associates_documents(tmp_path):
    from macrt.resfork import Resource, build_fork

    bndl = (b"dvwr" + struct.pack(">HH", 0, 0) + b"docv"
            + struct.pack(">H", 0) + struct.pack(">hh", 1, 128))
    fref = b"docv" + struct.pack(">h", 1)
    kind = b"kind" + struct.pack(">H", 0) + b"docv" + b"\x12DocViewer Document"
    icon = bytes([0xFF] * 128 + [0x00] * 128)
    fork = build_fork([Resource(b"BNDL", 128, bndl),
                       Resource(b"FREF", 129, fref),
                       Resource(b"kind", 130, kind),
                       Resource(b"ICON", 128, icon)])
    folder = tmp_path / "docviewer"
    folder.mkdir()
    (folder / "DocViewer").write_bytes(b"application")
    (folder / "DocViewer:rsrc").write_bytes(fork)
    (folder / "sample.docv").write_bytes(b"document")

    items, volumes, extras = scan_recursive(folder, include_bndl=True)
    documents = [i for i in items if i.name == "sample.docv"]
    assert documents
    info = extras[documents[0].offset]
    assert info.kind_override == "DocViewer Document"
    assert info.icon == "docv/dvwr"
    assert "docv/dvwr" in volumes[folder.name].icon_map
