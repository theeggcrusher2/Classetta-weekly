"""M3 duplicate detection tests."""

from pathlib import Path

import pytest

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.model.catalog import CatalogDocument
from platterdex.model.duplicates import find_duplicates
from platterdex.model.search import Criterion


@pytest.fixture
def document(tmp_path: Path) -> CatalogDocument:
    items = [
        Item(kind="disk", name="Disk A", offset=HEADER_SIZE, items=3),
        Item(kind="file", name="same.txt", depth=1, size=100),
        Item(kind="file", name="other.txt", depth=1, size=100),
        Item(kind="disk", name="Disk B", offset=HEADER_SIZE, items=3),
        Item(kind="file", name="same.txt", depth=1, size=100),
        Item(kind="file", name="same.txt", depth=1, size=200),
    ]
    path = tmp_path / "dupes.dtc"
    path.write_bytes(write_dtc(items))
    return CatalogDocument.load(path)


def test_default_grouping(document):
    groups = find_duplicates(document)
    assert len(groups) == 1
    group = groups[0]
    assert group.key == ("same.txt", 100)
    assert len(group.nodes) == 2
    assert all(n.item.name == "same.txt" and n.item.size == 100
               for n in group.nodes)


def test_pre_filter_and_criteria(document):
    groups = find_duplicates(document, criteria=("size",),
                              expression=Criterion("name", "equals", "same.txt"))
    keys = [g.key for g in groups]
    assert (100,) in keys
    assert (200,) not in keys
    assert sum(len(g.nodes) for g in groups) == 2

    groups = find_duplicates(document, criteria=("name", "size", "kind"))
    assert len(groups) == 1  # same.txt / 100 / file


def test_real_catalog_duplicates():
    path = Path(__file__).resolve().parents[2] / "dt2" / "MacTech CD volumes 1-17.dtc"
    if not path.exists():
        pytest.skip("sample catalog is not present")
    doc = CatalogDocument.load(path)
    groups = find_duplicates(doc)
    assert groups
    assert all(len(group.nodes) > 1 for group in groups)
    assert sum(len(g.nodes) for g in groups) < doc.item_count


def test_duplicate_dialog(document):
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    from platterdex.ui.duplicate_dialog import DuplicateDialog

    app = QApplication.instance() or QApplication([])
    dialog = DuplicateDialog(document, [])
    dialog.run()
    assert len(dialog.groups) == 1
    assert dialog.tree.topLevelItemCount() == 1
    assert dialog.tree.topLevelItem(0).childCount() == 2
    dialog.close()
