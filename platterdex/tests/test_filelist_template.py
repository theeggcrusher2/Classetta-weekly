"""File-list label template items."""

from disktracker import Item
from disktracker.disktracker import HEADER_SIZE
from platterdex.labels.template import LabelTemplate
from platterdex.model.catalog import CatalogDocument
from platterdex.model.search import Criterion, expression_to_dict


def _nodes():
    items = [Item(kind='disk', name='D', offset=HEADER_SIZE, items=2),
             Item(kind='file', name='alpha.txt', depth=1, size=10,
                  type=b'TEXT', creator=b'ttxt'),
             Item(kind='file', name='beta.dat', depth=1, size=20,
                  type=b'DATA', creator=b'ttxt')]
    doc = CatalogDocument.from_scan(items)
    return list(doc.iter_nodes())


def test_filelist_template_round_trip(tmp_path):
    template = LabelTemplate("List")
    expr = expression_to_dict(Criterion('name', 'contains', 'alpha'))
    template.add_filelist(expr, ['name', 'size'])
    path = template.save(tmp_path / 'list.json')
    again = LabelTemplate.load(path)
    assert again.elements[0].kind == 'filelist'
    assert again.elements[0].columns == ['name', 'size']
    assert again.elements[0].filter == expr
    lines = [text for text, _, _, _ in again.text_elements({}, _nodes())]
    assert len(lines) == 1
    assert 'alpha.txt' in lines[0]


def test_filelist_unknown_column_refused():
    template = LabelTemplate()
    try:
        template.add_filelist({}, ['not a field'])
    except ValueError:
        pass
    else:
        raise AssertionError('unknown column accepted')
