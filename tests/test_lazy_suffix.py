"""Tests for LazyDtcCatalog with disk-record suffixes larger than 308 bytes.

Image-sourced DT2 catalogs carry disk-record suffixes of 724-1755 bytes.
The lazy offset walk used to hardcode 308, mis-locating everything after
the disk record.  These tests build catalogs inline (see
disktracker/writer.py and disktracker/tests/test_dtc.py for the on-disk
shape) and check the variable-suffix handling.  No external files are read.
"""

import struct

from disktracker.disktracker import HEADER_SIZE, _find_first_item, _parse_item_at
from disktracker.lazy import LazyDtcCatalog


def _header() -> bytes:
    h = bytearray(HEADER_SIZE)
    h[:8] = b'disktrak'
    struct.pack_into('>I', h, 0x0C, 2)
    return bytes(h)


def _front(typ: bytes = b'TEXT', creator: bytes = b'MACS', depth: int = 1,
           items: int = 0, descendants: int = 0) -> bytes:
    f = bytearray(39)
    f[1:5] = typ
    f[5:9] = creator
    struct.pack_into('>I', f, 13, 0)        # size
    struct.pack_into('>I', f, 17, 0)        # parent
    struct.pack_into('>I', f, 21, 1000000)  # created
    struct.pack_into('>I', f, 25, 2000000)  # modified
    struct.pack_into('>H', f, 29, depth)
    struct.pack_into('>I', f, 31, items)
    struct.pack_into('>I', f, 35, descendants)
    return bytes(f)


def _item(name: str, depth: int = 1, typ: bytes = b'TEXT',
          creator: bytes = b'MACS', tail: bytes = b'\x00') -> bytes:
    nb = name.encode('mac_roman')
    return _front(typ, creator, depth) + bytes([len(nb)]) + nb + tail


def _disk_record(name: str, count: int, suffix: bytes) -> bytes:
    nb = name.encode('mac_roman')
    rec = bytearray(0x52 + 1 + len(nb) + len(suffix))
    struct.pack_into('>I', rec, 6, 1000000)
    struct.pack_into('>I', rec, 10, 2000000)
    struct.pack_into('>I', rec, 0x14, count)
    rec[0x19:0x19 + len(nb)] = nb  # name echo, required by disk-record detection
    rec[0x52] = len(nb)
    rec[0x53:0x53 + len(nb)] = nb
    rec[0x53 + len(nb):] = suffix
    return bytes(rec)


# 724-byte suffix: name tag + twelve 12 00 / 13 00 tags + NUL filler.
# The filler carries no byte 0x01 in a depth position, so the first-item
# scan cannot mistake it for an item record.
BIG_SUFFIX = (b'\x13BigVol' + b'\x12\x00' * 6 + b'\x13\x00' * 6)
BIG_SUFFIX = BIG_SUFFIX + b'\x00' * (724 - len(BIG_SUFFIX))
assert len(BIG_SUFFIX) == 724


def test_large_suffix_is_not_truncated():
    disk = _disk_record('Big Disk', 1, BIG_SUFFIX)
    data = _header() + disk + _item('hello.txt')
    cat = LazyDtcCatalog(data)
    d = cat.load_item(0)
    assert d.suffix == BIG_SUFFIX
    assert len(d.suffix) == 724


def test_items_after_large_suffix_parse():
    disk = _disk_record('Big Disk', 2, BIG_SUFFIX)
    data = _header() + disk + _item('hello.txt') + _item('world.txt')
    after = HEADER_SIZE + 0x53 + len('Big Disk')
    first = _find_first_item(data, after)
    assert first == HEADER_SIZE + len(disk)
    parsed, nxt = _parse_item_at(data, first)
    assert parsed.name == 'hello.txt'
    parsed2, _ = _parse_item_at(data, nxt)
    assert parsed2.name == 'world.txt'
    # The offset index holds every record (disk and items) and no
    # phantom records picked up inside the suffix.
    cat = LazyDtcCatalog(data)
    assert cat._item_offsets == [HEADER_SIZE,
                                 HEADER_SIZE + len(disk),
                                 HEADER_SIZE + len(disk) + len(_item('hello.txt'))]
    assert [i.name for i in cat.load_all()] == ['Big Disk', 'hello.txt', 'world.txt']


def test_second_disk_found_after_large_suffix():
    disk1 = _disk_record('First Disk', 1, BIG_SUFFIX)
    items1 = _item('hello.txt')
    disk2_off = HEADER_SIZE + len(disk1) + len(items1)
    disk2 = _disk_record('Second Disk', 1, b'\x13Small' + b'\x00' * 302)
    data = _header() + disk1 + items1 + disk2 + _item('world.txt')
    cat = LazyDtcCatalog(data)
    assert cat._item_offsets == [HEADER_SIZE, HEADER_SIZE + len(disk1),
                                 disk2_off, disk2_off + len(disk2)]
    # Every index loads as its real record, not a placeholder.
    assert cat.load_item(1).name == 'hello.txt'
    d2 = cat.load_item(2)
    assert d2.offset == disk2_off
    assert d2.kind == 'disk' and d2.name == 'Second Disk' and d2.items == 1
    assert cat.load_item(3).name == 'world.txt'


def test_suffix_of_exactly_308_still_parses():
    suffix = b'\x13Phys' + b'\x00' * (308 - 5)
    disk1 = _disk_record('First Disk', 1, suffix)
    items1 = _item('hello.txt')
    disk2_off = HEADER_SIZE + len(disk1) + len(items1)
    disk2 = _disk_record('Second Disk', 1, suffix)
    data = _header() + disk1 + items1 + disk2 + _item('world.txt')
    cat = LazyDtcCatalog(data)
    assert cat._item_offsets == [HEADER_SIZE, HEADER_SIZE + len(disk1),
                                 disk2_off, disk2_off + len(disk2)]
    d0 = cat.load_item(0)
    assert d0.suffix == suffix
    assert len(d0.suffix) == 308


def test_suffix_smaller_than_308_still_parses():
    suffix = b'\x13Tiny' + b'\x00' * (100 - 5)  # 100 bytes
    disk1 = _disk_record('First Disk', 1, suffix)
    items1 = _item('hello.txt')
    disk2_off = HEADER_SIZE + len(disk1) + len(items1)
    disk2 = _disk_record('Second Disk', 1, suffix)
    data = _header() + disk1 + items1 + disk2 + _item('world.txt')
    cat = LazyDtcCatalog(data)
    assert cat._item_offsets == [HEADER_SIZE, HEADER_SIZE + len(disk1),
                                 disk2_off, disk2_off + len(disk2)]
    d0 = cat.load_item(0)
    assert d0.suffix == suffix
    assert len(d0.suffix) == 100


def test_an_empty_disk_is_a_record():
    # count 0 used to be undetectable (_is_disk_record wanted >= 1) and
    # the walkers skipped the record entirely, so an empty disk
    # vanished from the catalog.
    from disktracker.disktracker import parse_dtc, scan_records

    suffix = b'\x13Phys' + b'\x00' * (308 - 5)
    disk1 = _disk_record('First Disk', 1, suffix)
    empty_off = HEADER_SIZE + len(disk1) + len(_item('hello.txt'))
    empty = _disk_record('Empty Disk', 0, suffix)
    disk2_off = empty_off + len(empty)
    disk2 = _disk_record('Second Disk', 1, suffix)
    data = (_header() + disk1 + _item('hello.txt') + empty + disk2
            + _item('world.txt'))

    parsed = parse_dtc(data)
    disks = [(i.name, i.items) for i in parsed if i.kind == 'disk']
    assert disks == [('First Disk', 1), ('Empty Disk', 0), ('Second Disk', 1)]
    empty_item = next(i for i in parsed if i.name == 'Empty Disk')
    assert empty_item.offset == empty_off and empty_item.end == disk2_off
    assert empty_item.suffix == suffix

    refs = [r for r in scan_records(data) if r.kind == 'disk']
    assert [(r.name, r.items, r.offset, r.end) for r in refs] == [
        ('First Disk', 1, HEADER_SIZE, HEADER_SIZE + len(disk1)),
        ('Empty Disk', 0, empty_off, disk2_off),
        ('Second Disk', 1, disk2_off, disk2_off + len(disk2))]

    cat = LazyDtcCatalog(data)
    assert cat._item_offsets == [HEADER_SIZE, HEADER_SIZE + len(disk1),
                                 empty_off, disk2_off, disk2_off + len(disk2)]
    d = cat.load_item(2)
    assert d.kind == 'disk' and d.name == 'Empty Disk' and d.items == 0
    assert d.suffix == suffix


def test_an_empty_disk_at_the_end_of_the_catalog_is_a_record():
    from disktracker.disktracker import parse_dtc

    suffix = b'\x13Phys' + b'\x00' * (308 - 5)
    data = _header() + _disk_record('Only Disk', 1, suffix) + _item('x.txt') \
        + _disk_record('Empty Disk', 0, suffix)
    disks = [i.name for i in parse_dtc(data) if i.kind == 'disk']
    assert disks == ['Only Disk', 'Empty Disk']
    cat = LazyDtcCatalog(data)
    assert cat.load_item(2).suffix == suffix


def test_damaged_catalog_keeps_its_disk_record_without_crashing():
    # count claims one item but the record is followed by 724 bytes of
    # 0xFF with no parseable item.  The disk record still counts, its
    # suffix running to the end of the data (the eager parser's
    # reading), instead of the old lazy-only 308-byte fallback
    # mis-locating whatever followed.
    from disktracker.disktracker import parse_dtc

    disk = _disk_record('Broken Disk', 1, b'\xff' * 724)
    data = _header() + disk
    cat = LazyDtcCatalog(data)  # must not raise
    d = cat.load_item(0)
    after = HEADER_SIZE + 0x53 + len('Broken Disk')
    assert d.suffix == data[after:]
    assert len(d.suffix) == 724
    assert cat.load_all() == parse_dtc(data)
