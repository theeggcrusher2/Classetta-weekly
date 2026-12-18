"""One versioned icon per TYPE/CREATOR across all volumes."""

import json
import zipfile

from platterdex.indexfmt import (
    ExtendedIndex, ItemExtras, newest_vers, version_key,
)


def test_version_key_and_newest():
    assert version_key("6.0, Copyright Apple 1988") > version_key(
        "2.7, Copyright Apple 1983-1988")
    assert version_key("no number") == (0,)
    assert newest_vers(["1.2 build", "6.0, Copyright", "bogus"]) == (
        "6.0, Copyright")


def test_add_icon_keeps_newest_vers():
    index = ExtendedIndex(b"")
    assert index.add_icon("APPL/test", "1.0", b"old")
    assert not index.add_icon("APPL/test", "1.0", b"other")
    assert not index.add_icon("APPL/test", "0.9", b"older")
    assert index.add_icon("APPL/test", "2.0", b"new")
    assert index.icons["APPL/test"].vers == "2.0"
    assert index.icons["APPL/test"].png == b"new"


def test_has_icon_detects_existing_pair_and_vers():
    index = ExtendedIndex(b"")
    index.add_icon("APPL/test", "3.5", b"png")
    assert index.has_icon("APPL/test", "3.5")
    assert not index.has_icon("APPL/test", "4.0")
    assert not index.has_icon("TEXT/ttxt")


def test_consolidate_keeps_one_copy_with_newest_vers():
    from platterdex.indexfmt import VolumeExtras

    index = ExtendedIndex(
        b"",
        volumes={
            "v1": VolumeExtras(icon_map={"APPL/test": b"old"},
                               icon_versions={"APPL/test": "1.0"}),
            "v2": VolumeExtras(icon_map={"APPL/test": b"new"},
                               icon_versions={"APPL/test": "6.0"}),
        })
    index.consolidate_icons()
    assert list(index.icons) == ["APPL/test"]
    assert index.icons["APPL/test"].vers == "6.0"
    assert index.icons["APPL/test"].png == b"new"
    # In-memory maps stay intact; serialization omits the duplicates.
    assert index.volumes["v1"].icon_map == {"APPL/test": b"old"}


def test_dtc_scan_embedded_returns_four_values(tmp_path):
    from disktracker import Item, write_dtc
    from disktracker.disktracker import HEADER_SIZE
    from platterdex.scan.recursive import scan_embedded

    path = tmp_path / "nested.dtc"
    path.write_bytes(write_dtc([
        Item(kind="disk", name="inner", offset=HEADER_SIZE, items=1),
        Item(kind="file", name="x.txt", depth=1, size=1, type=b"TEXT"),
    ]))
    items, extras, icons, versions = scan_embedded(path, with_extras=True)
    assert [item.name for item in items] == ["inner", "x.txt"]
    assert (extras, icons, versions) == ({}, {}, {})


def test_icon_for_uses_global_registry_after_save(tmp_path):
    from disktracker import Item, parse_dtc, write_dtc
    from disktracker.disktracker import HEADER_SIZE
    from platterdex.model.catalog import CatalogDocument

    items = [Item(kind="disk", name="v", offset=HEADER_SIZE, items=1),
             Item(kind="file", name="a", depth=1, size=1,
                  type=b"APPL", creator=b"test")]
    dtc = write_dtc(items)
    index = ExtendedIndex(dtc, {}, {})
    index.add_icon("APPL/test", "6.0", b"PNG")
    path = index.save(tmp_path / "icons.dtx")
    document = CatalogDocument.load(path)
    assert document.icon_for(document.items[1]) == b"PNG"
    document.save(tmp_path / "again.dtx")
    assert document.icon_for(document.items[1]) == b"PNG"


def test_icon_round_trip_has_single_versioned_entry(tmp_path):
    from disktracker import Item, write_dtc
    from disktracker.disktracker import HEADER_SIZE

    dtc = write_dtc([Item(kind="disk", name="d", offset=HEADER_SIZE)])
    index = ExtendedIndex(
        dtc, volumes={}, items={1: ItemExtras(icon="APPL/test")})
    index.add_icon("APPL/test", "6.0", b"png-bytes")
    path = index.save(tmp_path / "icons.dtx")
    with zipfile.ZipFile(path) as archive:
        parsed = json.loads(archive.read("INDEX.json"))
    assert list(parsed["icons"]) == ["APPL/test"]
    assert parsed["icons"]["APPL/test"]["vers"] == "6.0"
    loaded = ExtendedIndex.load(path)
    assert loaded.icon_png("APPL/test") == b"png-bytes"
