"""Duplicates and searches can see inside indexed archives."""

from pathlib import Path

from disktracker import Item
from disktracker.disktracker import HEADER_SIZE
from platterdex.model.catalog import CatalogDocument
from platterdex.model.duplicates import export_duplicates, find_duplicates
from platterdex.model.search import Criterion, search


def _document():
    items = [
        Item(kind='disk', name='D', offset=HEADER_SIZE, items=4),
        Item(kind='file', name='stuff.zip', depth=1, size=100,
             type=b'ZIP ', creator=b'dTrK'),
        Item(kind='file', name='readme.txt', depth=2, size=10,
             type=b'TEXT', creator=b'ttxt'),
        Item(kind='file', name='readme.txt', depth=2, size=10,
             type=b'TEXT', creator=b'ttxt'),
        Item(kind='file', name='readme.txt', depth=1, size=10,
             type=b'TEXT', creator=b'ttxt'),
    ]
    return CatalogDocument.from_scan(items)


def test_archive_field():
    doc = _document()
    hits, _ = search(doc, Criterion('archive', 'contains', 'stuff.zip'))
    assert len(hits) == 2
    assert all(h.item.name == 'readme.txt' and h.item.depth == 2 for h in hits)


def test_duplicates_inside_archives(tmp_path):
    doc = _document()
    groups = find_duplicates(doc, ('name', 'size', 'archive'))
    assert len(groups) == 1  # the single top-level readme is not a duplicate
    nested = next(g for g in groups if g.key[-1] == 'stuff.zip')
    assert len(nested.nodes) == 2
    assert all('stuff.zip:' in loc for loc in nested.locations)
    out = tmp_path / 'dups.csv'
    export_duplicates(groups, out)
    text = out.read_text(encoding='utf-8')
    assert 'stuff.zip: readme.txt' in text
    data_path = tmp_path / 'dups.json'
    export_duplicates(groups, data_path, fmt='json')
    import json
    data = json.loads(data_path.read_text(encoding='utf-8'))
    assert data[0]['criteria'][-1] == 'stuff.zip'
    assert 'stuff.zip: readme.txt' in data[0]['locations']
