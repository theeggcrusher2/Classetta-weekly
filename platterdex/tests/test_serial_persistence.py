"""Disk serial numbers are Platterdex state, persisted in .dtx."""

from pathlib import Path

from disktracker import Item
from disktracker.disktracker import HEADER_SIZE
from platterdex.model.catalog import CatalogDocument
from platterdex.scan.serials import assign_serials


def _document():
    items = [Item(kind='disk', name='Test', offset=HEADER_SIZE, items=1),
             Item(kind='file', name='a.txt', depth=1, size=1,
                  type=b'TEXT', creator=b'ttxt')]
    return CatalogDocument.from_scan(items)


def test_serials_persist_in_dtx(tmp_path):
    doc = _document()
    assign_serials(doc, start=3)
    path = doc.save(tmp_path / 'serials.dtx')
    again = CatalogDocument.load(path)
    assert again.serials == doc.serials


def test_dtc_save_keeps_original_header(tmp_path):
    doc = _document()
    original = bytes(doc.raw)
    assign_serials(doc, start=7)
    path = doc.save(tmp_path / 'serials.dtc')
    assert path.read_bytes() == original
