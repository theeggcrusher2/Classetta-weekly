"""M2 search evaluator tests, independent of Qt."""

from pathlib import Path

import pytest

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.model.catalog import CatalogDocument
from platterdex.model.search import And, Criterion, Or, Xor, search


@pytest.fixture
def document(tmp_path: Path) -> CatalogDocument:
    items = [
        Item(kind="disk", name="Test Disk", offset=HEADER_SIZE, items=4),
        Item(kind="folder", name="Docs", depth=1, items=3, descendants=3),
        Item(kind="file", name="notes.TXT", depth=2, size=1200,
             type=b"TEXT", creator=b"ttxt"),
        Item(kind="file", name="image.gif", depth=2, size=40,
             type=b"GIFf", creator=b"ttxt"),
        Item(kind="file", name="README", depth=1, size=80,
             type=b"TEXT", creator=b"ttxt"),
    ]
    path = tmp_path / "search.dtc"
    path.write_bytes(write_dtc(items))
    return CatalogDocument.load(path)


def test_name_and_case(document):
    hits, missing = search(document, Criterion("name", "contains", "doc"))
    assert [h.item.name for h in hits] == ["Docs"]
    assert not missing
    hits, _ = search(document, Criterion("name", "contains", "doc", case_sensitive=True))
    assert hits == []
    hits, _ = search(document, Criterion("name", "ends_with", ".txt"))
    assert [h.item.name for h in hits] == ["notes.TXT"]


def test_boolean_expressions(document):
    expr = And([
        Criterion("kind", "equals", "SimpleText Document"),
        Or([
            Criterion("name", "equals", "notes.TXT"),
            Criterion("name", "equals", "README"),
        ]),
    ])
    hits, _ = search(document, expr)
    assert {h.item.name for h in hits} == {"notes.TXT", "README"}

    expr = Xor([
        Criterion("size", "gt", 100),
        Criterion("kind", "equals", "Folder"),
    ])
    hits, _ = search(document, expr)
    # Disk size is now total indexed data, so the disk also matches.
    assert {h.item.name for h in hits} == {"notes.TXT", "Docs", "Test Disk"}


def test_hierarchy_criteria(document):
    hits, _ = search(document, Criterion("parent name", "equals", "Docs"))
    assert {h.item.name for h in hits} == {"notes.TXT", "image.gif"}
    hits, _ = search(document, Criterion("ancestor name", "equals", "Test Disk"))
    assert len(hits) == 4  # every non-disk node


def test_scopes(document):
    folder = document.roots[0].children[0]
    hits, _ = search(document, Criterion("kind", "equals", "SimpleText Document"),
                     mode="selection_only", selected=[folder])
    assert hits == []
    hits, _ = search(document, Criterion("kind", "equals", "SimpleText Document"),
                     mode="inside_selection", selected=[folder])
    assert {h.item.name for h in hits} == {"notes.TXT"}
    hits, _ = search(document, Criterion("kind", "equals", "GIF Image"),
                     mode="inside_selection", selected=[folder])
    assert {h.item.name for h in hits} == {"image.gif"}


def test_type_and_creator_never_match_folders(document):
    folder = document.roots[0].children[0]
    hits, _ = search(document, Criterion("type", "contains", "FNDR"),
                     mode="selection_only", selected=[folder])
    assert hits == []
    hits, _ = search(document, Criterion("type", "equals", ""),
                     mode="selection_only", selected=[folder])
    assert hits == []


def test_unavailable_field_is_reported(document):
    hits, missing = search(document, Criterion("disk type", "contains", "x"))
    assert hits == []
    assert missing == {"disk type"}


def test_find_dialog(document):
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    from platterdex.ui.find_dialog import FindDialog

    app = QApplication.instance() or QApplication([])
    dialog = FindDialog(document, [])
    row = dialog._rows[0]
    row.field.setCurrentText("name")
    row.op.setCurrentText("contains")
    row.value.setText("notes")
    dialog.run()
    assert [node.item.name for node in dialog.results] == ["notes.TXT"]
    assert dialog._list.count() == 1
    dialog.close()


def test_real_catalog_search():
    path = Path(__file__).resolve().parents[2] / "dt2" / "1989 Catalog.dtc"
    if not path.exists():
        pytest.skip("sample catalog is not present")
    doc = CatalogDocument.load(path)
    hits, missing = search(doc, Criterion("name", "contains", "Virus Rx"))
    assert not missing
    assert len(hits) >= 1
    assert all("Virus Rx" in h.item.name for h in hits)
