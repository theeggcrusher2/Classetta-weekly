"""M5 scanning, update and serial tests."""

from pathlib import Path

import pytest

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.model.catalog import CatalogDocument
from platterdex.scan.directory import scan_directory
from platterdex.scan.serials import assign_serials, next_serial
from platterdex.scan.update import reconcile


def test_scan_directory(tmp_path: Path):
    (tmp_path / "Docs").mkdir()
    (tmp_path / "Docs" / "a.txt").write_text("hello")
    (tmp_path / "b.txt").write_text("world")
    (tmp_path / ".hidden").write_text("skip")
    items = scan_directory(tmp_path, volume_name="Test")
    assert items[0].kind == "disk" and items[0].name == "Test"
    assert items[0].items == 2
    assert items[0].descendants == 3
    assert [(i.name, i.depth) for i in items[1:]] == [
        ("Docs", 1), ("a.txt", 2), ("b.txt", 1)]
    assert all(i.created > 0 and i.modified > 0 for i in items[1:])
    assert all("hidden" not in i.name for i in items)


def test_reconcile(tmp_path: Path):
    items = [
        Item(kind="disk", name="Old", offset=HEADER_SIZE, items=3),
        Item(kind="file", name="keep.txt", depth=1, size=10),
        Item(kind="file", name="gone.txt", depth=1, size=20),
        Item(kind="file", name="same.txt", depth=1, size=30,
             created=1000000),
    ]
    catalog = tmp_path / "old.dtc"
    catalog.write_bytes(write_dtc(items))
    doc = CatalogDocument.load(catalog)

    scanned_dir = tmp_path / "volume"
    scanned_dir.mkdir()
    (scanned_dir / "keep.txt").write_text("x" * 12)
    (scanned_dir / "same.txt").write_text("x" * 30)
    (scanned_dir / "new.txt").write_text("x")
    scanned = scan_directory(scanned_dir, volume_name="Old")

    changes = reconcile(doc, scanned)
    by_kind = {}
    for change in changes:
        by_kind.setdefault(change.kind, []).append(change.path)
    assert "gone.txt" in by_kind["removed"]
    assert "new.txt" in by_kind["added"]
    # Size is compared, not identity: keep.txt changed size in place,
    # so it is "changed" (its record, notes and labels survive).
    assert "keep.txt" in by_kind["changed"]
    # Same name and size but a different date is a change.
    assert "same.txt" in by_kind["changed"]


def test_scan_images_progress_and_cancel(tmp_path, monkeypatch):
    from disktracker import Item

    import platterdex.scan.image as image_scan

    calls = []

    def fake_index(path):
        calls.append(path)
        return [Item(kind="disk", name=Path(path).name, items=0)]

    monkeypatch.setattr(image_scan, "index_image", fake_index)
    one = tmp_path / "a.img"
    two = tmp_path / "b.img"
    one.write_bytes(b"")
    two.write_bytes(b"")
    seen = []
    items = image_scan.scan_images([one, two],
                                   progress=lambda d, t, p: seen.append((d, t)),
                                   cancelled=lambda: len(calls) >= 1)
    assert len(items) == 1
    assert seen == [(0, 2)]


def test_archive_and_batch(tmp_path, monkeypatch):
    from platterdex.scan.archive import ArchiveUnavailable, scan_archive
    from platterdex.scan.batch import batch_scan

    unknown = tmp_path / "mystery.bin"
    unknown.write_bytes(b"not an archive")
    with pytest.raises(ArchiveUnavailable):
        scan_archive(unknown)

    folder = tmp_path / "vol"
    folder.mkdir()
    (folder / "x.txt").write_text("x")
    events = []
    items = batch_scan(folders=[folder], archives=[unknown],
                       progress=lambda d, t, p, k: events.append((d, t, k)))
    assert any(i.name == "x.txt" for i in items)
    assert [e[2] for e in events] == ["folder", "archive"]


def test_locate_disk(tmp_path):
    from platterdex.scan.locate import locate_disk

    items = [
        Item(kind="disk", name="A", offset=HEADER_SIZE, created=100),
        Item(kind="disk", name="A", offset=HEADER_SIZE, created=200),
        Item(kind="disk", name="B", offset=HEADER_SIZE, created=100),
    ]
    doc = CatalogDocument(items)
    assert len(locate_disk(doc, "A")) == 2
    assert len(locate_disk(doc, "A", created=100, match_date=True)) == 1
    assert locate_disk(doc, "A", match_name=False) == doc.disks


def test_id_files_and_prefs(tmp_path):
    from platterdex.scan.idfiles import (
        read_id_file, strip_id_file, write_id_file)
    from platterdex.scan.prefs import ScanPrefs

    assert read_id_file(tmp_path) is None
    path = write_id_file(tmp_path, 42)
    assert path.name.startswith(".")
    assert read_id_file(tmp_path) == 42
    assert strip_id_file(tmp_path)
    assert not strip_id_file(tmp_path)

    prefs = ScanPrefs(auto_scan_enabled=True, create_id_files=True,
                      watched_paths=[str(tmp_path)])
    path = prefs.save(tmp_path / "prefs.json")
    assert ScanPrefs.load(path).to_dict() == prefs.to_dict()


def test_serials(tmp_path: Path):
    items = [
        Item(kind="disk", name="A", offset=HEADER_SIZE, items=0),
        Item(kind="disk", name="B", offset=HEADER_SIZE, items=0),
    ]
    doc = CatalogDocument(items)
    assert next_serial(doc) == 1
    serials = assign_serials(doc)
    assert len(set(serials.values())) == 2
    assert sorted(serials.values()) == [1, 2]
