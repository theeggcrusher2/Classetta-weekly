"""Archive loader registry returns callables, not classes, and the
lazy catalog indexes every record, not just disk records."""

from pathlib import Path

import pytest

from disktracker import Item, parse_dtc, write_dtc
from disktracker.disktracker import HEADER_SIZE
from disktracker.lazy import (
    DTCArchiveLoader, HFSArchiveLoader, MFSArchiveLoader, LazyDtcCatalog,
    _detect_format, _get_archive_loader, parse_dtc_lazy,
)
from disktracker.writer import write_dtc_v1


def test_builtin_loaders_are_callable(tmp_path):
    for fmt in ("hfs", "iso9660", "dtc", "machfs", "mfs"):
        loader = _get_archive_loader(fmt)
        assert callable(loader)
        # A class would also be callable, but none of these accept
        # (path, offset) as constructor arguments.
        assert not isinstance(loader, type), fmt


def test_dtc_loader_loads_a_real_catalog(tmp_path):
    path = tmp_path / "inside.dtc"
    path.write_bytes(write_dtc([
        Item(kind="disk", name="inner", offset=HEADER_SIZE, items=1),
        Item(kind="file", name="x.txt", depth=1, size=1, type=b"TEXT"),
    ]))
    loader = _get_archive_loader(_detect_format(path))
    assert loader is DTCArchiveLoader.load
    assert [item.name for item in loader(path, 0)] == ["inner", "x.txt"]


def _catalog() -> bytes:
    return write_dtc([
        Item(kind="disk", name="outer", offset=HEADER_SIZE, items=3,
             created=111, modified=222),
        Item(kind="folder", name="Docs", depth=1, items=1, descendants=1,
             created=333, modified=444),
        Item(kind="file", name="a.txt", depth=2, size=5, type=b"TEXT",
             creator=b"ttxt", created=555, modified=666),
        Item(kind="file", name="disk.iso", depth=1, size=9),
        Item(kind="disk", name="second", offset=0, items=0),
    ])


def test_lazy_catalog_indexes_every_record():
    # Used to index only disk offsets: len was the disk count and
    # load_all never produced a file or folder record.
    data = _catalog()
    catalog = LazyDtcCatalog(data)
    eager = parse_dtc(data)
    assert len(catalog) == len(eager) == 5
    assert catalog.load_all() == eager
    assert [i.name for i in catalog] == [i.name for i in eager]
    assert catalog[-1].name == "second"
    assert [i.name for i in catalog[1:3]] == ["Docs", "a.txt"]
    # One record parses on its own, field for field.
    folder = catalog.load_item(1)
    assert (folder.kind, folder.depth, folder.items,
            folder.created, folder.modified) == ("folder", 1, 1, 333, 444)
    text = catalog[2]
    assert (text.type, text.creator, text.size, text.depth) == (
        b"TEXT", b"ttxt", 5, 2)
    with pytest.raises(IndexError):
        catalog.load_item(5)
    with pytest.raises(IndexError):
        catalog.load_item(-6)


def test_lazy_archive_candidates_are_archive_named_files_only():
    catalog = LazyDtcCatalog(_catalog())
    # disk.iso is the only file whose name ends in an archive suffix;
    # a TEXT type code alone does not make a.txt a candidate, and
    # the second disk record is an empty disk, still indexed.
    assert [i.name for i in catalog.get_lazy_items()] == ["disk.iso"]
    assert not catalog._is_archive_item("notes.iso.txt")
    assert catalog._is_archive_item("IMAGE.DMG")


def test_lazy_catalog_over_a_v1_catalog():
    # scan_records covers v2 only; v1 falls back to the eager
    # parser's offsets and still serves every record.
    data = write_dtc_v1([
        Item(kind="disk", name="v1disk", items=1),
        Item(kind="file", name="x.txt", depth=1, size=2, type=b"TEXT"),
    ])
    catalog = parse_dtc_lazy(data)
    assert catalog.load_all() == parse_dtc(data)
    assert [i.name for i in catalog] == ["v1disk", "x.txt"]


def test_lazy_parse_dtc_is_the_eager_parser():
    # lazy.parse_dtc used to route through LazyDtcCatalog.load_all,
    # which held only disk records.
    data = _catalog()
    from disktracker.lazy import parse_dtc as lazy_parse_dtc
    assert lazy_parse_dtc(data) == parse_dtc(data)
