"""Platterdex keeps DiskTracker 2.0 catalog layout on save."""

from pathlib import Path

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE
from platterdex.model.catalog import CatalogDocument
from disktracker.writer import VOLUME_HEADER_DEFAULTS, VOLUME_HEADER_DEFAULTS_OFF


def test_legacy_catalog_round_trip(tmp_path):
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
    disk[0x18] = 8
    disk[0x19:0x21] = b'Untitled'
    rec = bytearray(40)
    rec[2:6] = b'TEXT'
    rec[6:10] = b'ttxt'
    rec[14:18] = (13).to_bytes(4, 'big')
    rec[18:22] = (220).to_bytes(4, 'big')
    rec[30:32] = (2).to_bytes(2, 'big')
    catalog = bytes(data) + bytes(disk) + bytes(rec) + bytes([9]) + \
        b'alpha.txt' + bytes(0x100)
    path = tmp_path / 'legacy.dtc'
    path.write_bytes(catalog)

    doc = CatalogDocument.load(path)
    assert doc.format == 2
    assert doc.legacy_v2
    saved = doc.save(tmp_path / 'out.dtc')
    assert saved.read_bytes() == catalog


def test_generated_document_has_volume_defaults(tmp_path):
    items = [Item(kind='disk', name='Test', offset=HEADER_SIZE, items=0)]
    doc = CatalogDocument.from_scan(items)
    saved = doc.save(tmp_path / 'new.dtc')
    data = saved.read_bytes()
    assert data[VOLUME_HEADER_DEFAULTS_OFF:VOLUME_HEADER_DEFAULTS_OFF + 16] == \
        VOLUME_HEADER_DEFAULTS
