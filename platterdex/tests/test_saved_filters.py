"""Named and nested filter expressions."""

import pytest

from platterdex.model.search import (
    And, Criterion, Or, Xor, expression_from_dict, expression_to_dict, search,
)
from platterdex.prefs import Preferences


def _document():
    from disktracker import Item
    from disktracker.disktracker import HEADER_SIZE
    from platterdex.model.catalog import CatalogDocument
    items = [Item(kind='disk', name='D', offset=HEADER_SIZE, items=3),
             Item(kind='file', name='alpha.txt', depth=1, size=10,
                  type=b'TEXT', creator=b'ttxt'),
             Item(kind='file', name='beta.txt', depth=1, size=20,
                  type=b'TEXT', creator=b'ttxt'),
             Item(kind='file', name='gamma.dat', depth=1, size=30,
                  type=b'DATA', creator=b'ttxt')]
    return CatalogDocument.from_scan(items)


def test_expression_round_trip():
    expr = And([Criterion('name', 'contains', 'a'),
                Xor([Or([Criterion('size', 'gt', 5)]),
                     Criterion('type', 'equals', 'TEXT')])])
    data = expression_to_dict(expr)
    assert data['type'] == 'and' and data['terms'][1]['type'] == 'xor'
    rebuilt = expression_from_dict(data)
    assert isinstance(rebuilt, And)
    assert isinstance(rebuilt.terms[1], Xor)
    # alpha/beta make both XOR terms true (false); gamma has DATA type,
    # so only it passes the XOR and the name test.
    hits, _ = search(_document(), rebuilt)
    assert {n.item.name for n in hits} == {'gamma.dat'}
    xor = Xor([Criterion('name', 'contains', 'alpha'),
               Criterion('name', 'contains', 'beta')])
    hits, _ = search(_document(), xor)
    assert {n.item.name for n in hits} == {'alpha.txt', 'beta.txt'}


def test_preferences_store_saved_filters(tmp_path):
    prefs = Preferences()
    prefs.saved_filters['text'] = expression_to_dict(
        Criterion('type', 'equals', 'TEXT'))
    path = prefs.save(tmp_path / 'prefs.json')
    again = Preferences.load(path)
    assert 'text' in again.saved_filters
    expr = expression_from_dict(again.saved_filters['text'])
    hits, _ = search(_document(), expr)
    assert {n.item.name for n in hits} == {'alpha.txt', 'beta.txt'}


def test_unknown_term_is_refused():
    with pytest.raises(ValueError):
        expression_from_dict({'type': 'nand', 'terms': []})
