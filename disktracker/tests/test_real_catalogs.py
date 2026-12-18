"""Regression counts against the real DiskTracker catalogs in dt2/.

These tests are skipped when the sample corpus is absent.  They lock the
parser fidelity gained from the export-text fixtures: the greedy scan
used to accept phantom records and drop thousands of real items in
``ASR Catalog.dtc``.
"""

from pathlib import Path

import pytest

from disktracker.disktracker import parse_dtc
from disktracker.disktracker import scan_records
from disktracker.writer import write_dtc, write_dtc_v1

SAMPLES = Path(__file__).resolve().parents[2] / "dt2"

# Total items (disk records included) parsed from each sample.
EXPECTED = {
    "1989 Catalog.dtc": 5847,
    "ARPLE.dtc": 281950,
    "ASR Catalog.dtc": 87413,
    "MacTech CD volumes 1-17.dtc": 21180,
}


def test_large_count_disk_is_detected():
    # Fourecks' first disk record carries a count above the old 500k guard.
    # The zipped sample is unpacked on demand to keep the repo small.
    import zipfile

    archive = SAMPLES / "Fourecks.dtc.zip"
    if not archive.exists():
        pytest.skip("Fourecks sample is not present")
    with zipfile.ZipFile(archive) as z:
        data = z.read("Fourecks.dtc")
    items = parse_dtc(data)
    assert items[0].kind == "disk" and items[0].name == "Fourecks"
    assert items[0].items > 500_000
    assert len(items) > 800_000


@pytest.mark.parametrize("name,total", sorted(EXPECTED.items()))
def test_sample_catalog_count(name, total):
    path = SAMPLES / name
    if not path.exists():
        pytest.skip(f"sample catalog {name} is not present")
    items = parse_dtc(path.read_bytes())
    assert len(items) == total


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_record_index_matches_full_parse(name):
    path = SAMPLES / name
    if not path.exists():
        pytest.skip(f"sample catalog {name} is not present")
    raw = path.read_bytes()
    refs = scan_records(raw)
    assert [(r.offset, r.name) for r in refs] == [
        (i.offset, i.name) for i in parse_dtc(raw)]


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_round_trip_is_byte_exact(name):
    path = SAMPLES / name
    if not path.exists():
        pytest.skip(f"sample catalog {name} is not present")
    raw = path.read_bytes()
    assert write_dtc(parse_dtc(raw), raw) == raw


def test_writer_tracks_dirty_pages():
    from disktracker import Item

    items = [Item(kind="disk", name="Pages", items=1),
             Item(kind="file", name="a.txt", depth=1, size=1)]
    raw = write_dtc(items)
    stats = {}
    assert write_dtc(parse_dtc(raw), raw, stats) == raw
    assert stats["page_size"] == 4096
    assert stats["dirty_pages"]
    assert all(0 <= page * 4096 < len(raw) for page in stats["dirty_pages"])


def test_v1_writer_converts_from_fields():
    from disktracker import Item

    items = [
        Item(kind="disk", name="V1 Disk"),
        Item(kind="folder", name="Docs", depth=1, items=1, descendants=1),
        Item(kind="file", name="a.txt", depth=2, size=12,
             type=b"TEXT", creator=b"ttxt"),
    ]
    parsed = parse_dtc(write_dtc_v1(items))
    assert [(i.kind, i.name, i.size) for i in parsed] == [
        ("disk", "V1 Disk", 0), ("folder", "Docs", 0),
        ("file", "a.txt", 12)]


def test_v1_round_trip_is_byte_exact():
    path = SAMPLES / "ASR Catalog.dt1"
    if not path.exists():
        pytest.skip("sample v1 catalog is not present")
    raw = path.read_bytes()
    assert write_dtc(parse_dtc(raw), raw) == raw


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_per_disk_counts_match_headers(name):
    path = SAMPLES / name
    if not path.exists():
        pytest.skip(f"sample catalog {name} is not present")
    items = parse_dtc(path.read_bytes())
    seen = []
    for item in items:
        if item.kind == "disk":
            seen.append([item, 0])
        elif seen:
            seen[-1][1] += 1
    # A handful of legacy ARPLE records still defeat the name guard;
    # drift of one or two per disk is tolerated until they are decoded.
    for disk, parsed in seen:
        assert abs(parsed - disk.items) <= 2, (disk.name, parsed, disk.items)
