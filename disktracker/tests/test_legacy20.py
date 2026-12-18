"""DiskTracker 2.0 catalog read/write compatibility."""

from pathlib import Path

from disktracker import Item, is_legacy_v2, parse_dtc, write_dtc
from disktracker.disktracker import HEADER_SIZE
from disktracker.writer import VOLUME_HEADER_DEFAULTS, VOLUME_HEADER_DEFAULTS_OFF

FIXTURE = Path(__file__).parent / 'fixtures' / 'legacy20.dtc'


def test_247_catalogs_are_not_legacy():
    for path in Path(__file__).parents[2].glob('dt2/*.dtc'):
        assert not is_legacy_v2(path.read_bytes()), path.name


def test_real_legacy_catalog_detected_and_round_tripped():
    data = FIXTURE.read_bytes()
    assert is_legacy_v2(data)
    items = parse_dtc(data)
    assert len(items) > 20
    assert any(i.kind == 'disk' and i.name == 'Untitled' for i in items)
    assert any(i.name == 'alpha.txt' and i.parent == 5596 for i in items)
    assert write_dtc(items, original=data, legacy_v2=True) == data


def test_generated_catalog_has_volume_header_defaults():
    items = [Item(kind='disk', name='Test', offset=HEADER_SIZE, items=0)]
    data = write_dtc(items)
    assert data[VOLUME_HEADER_DEFAULTS_OFF:VOLUME_HEADER_DEFAULTS_OFF + 16] == \
        VOLUME_HEADER_DEFAULTS


def test_legacy_v2_round_trip(tmp_path):
    # A small hand-built 2.0-style catalog: header with the required
    # volume fields, a disk record, one item and a zero trailer.
    data = bytearray(HEADER_SIZE)
    data[0:8] = b'disktrak'
    data[0x0C:0x10] = (2).to_bytes(4, 'big')
    data[0x10:0x14] = (638).to_bytes(4, 'big')
    data[0x1C8:0x1CC] = b'1.00'
    data[0x268:0x26C] = b'mark'
    data[VOLUME_HEADER_DEFAULTS_OFF:VOLUME_HEADER_DEFAULTS_OFF + 16] = \
        VOLUME_HEADER_DEFAULTS
    disk = bytearray(0x7C)
    disk[0x14:0x18] = (1).to_bytes(4, 'big')
    name = b'Untitled'
    disk[0x18] = len(name)
    disk[0x19:0x19 + len(name)] = name
    rec = bytearray(40)
    rec[2:6] = b'TEXT'
    rec[6:10] = b'ttxt'
    rec[14:18] = (13).to_bytes(4, 'big')
    rec[18:22] = (220).to_bytes(4, 'big')
    rec[30:32] = (2).to_bytes(2, 'big')
    item = bytes(rec) + bytes([9]) + b'alpha.txt'
    catalog = bytes(data) + bytes(disk) + item + bytes(0x100)

    parsed = parse_dtc(catalog)
    assert len(parsed) == 2
    assert parsed[0].name == 'Untitled'
    assert parsed[1].name == 'alpha.txt'
    assert parsed[1].parent == 220

    out = write_dtc(parsed, original=catalog, legacy_v2=True)
    assert out == catalog
