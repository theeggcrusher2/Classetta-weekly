"""M6 export, print and preference tests."""

from pathlib import Path

import pytest

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.export.text import export_text
from platterdex.model.catalog import CatalogDocument
from platterdex.model.search import flatten
from platterdex.prefs import Preferences


@pytest.fixture
def document(tmp_path: Path) -> CatalogDocument:
    items = [
        Item(kind="disk", name="Exp", offset=HEADER_SIZE, items=2),
        Item(kind="folder", name="Docs", depth=1, items=1, descendants=1),
        Item(kind="file", name="a.txt", depth=2, size=12,
             type=b"TEXT", creator=b"ttxt", created=2082844800 + 86400),
    ]
    path = tmp_path / "export.dtc"
    path.write_bytes(write_dtc(items))
    return CatalogDocument.load(path)


def test_export_text_options(document):
    nodes = flatten(document)
    text = export_text(nodes, columns=("Name", "Size", "Kind"),
                       delimiter=",", header=True, indent=">")
    lines = text.splitlines()
    assert lines[0] == "Name,Size,Kind"
    assert lines[1] == "Exp,12 B,Disk"  # total size of indexed data
    assert lines[2] == ">Docs,,Folder"
    assert lines[3] == ">>a.txt,12 B,SimpleText Document"
    plain = export_text(nodes, columns=("Name", "Path"), header=False,
                        indent="")
    assert "Docs:a.txt" in plain


def test_other_export_formats(document):
    from platterdex.export.text import to_csv, to_json, to_xml

    nodes = flatten(document)
    columns = ("Name", "Kind", "Size")
    assert to_csv(nodes, columns).splitlines()[0] == "Name,Kind,Size"
    assert '"Exp"' not in to_csv(nodes, columns)  # no quoting needed
    data = to_json(nodes, columns)
    assert '"Name": "Exp"' in data
    assert "<?xml" not in to_xml(nodes, columns)
    assert "<catalog>" in to_xml(nodes, columns)
    assert "<name>Docs</name>" in to_xml(nodes, columns)


def test_folder_type_creator_are_blank(document):
    from platterdex.export.text import field_text

    folder = document.roots[0].children[0]
    assert field_text(folder, "Type") == ""
    assert field_text(folder, "Creator") == ""
    text = export_text([folder], columns=("Name", "Type", "Creator"),
                       header=False, indent="")
    assert text == "Docs\t\t\n"


def test_pdf_export(document, tmp_path):
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    from platterdex.export.print import to_pdf

    app = QApplication.instance() or QApplication([])
    path = to_pdf(tmp_path / "catalog.pdf", flatten(document),
                  ("Name", "Size", "Kind"))
    assert path.exists() and path.stat().st_size > 0


def test_preferences_round_trip(tmp_path):
    prefs = Preferences(export_delimiter=",", export_header=False,
                        export_indent="\t", read_only_open=True,
                        show_hidden=True)
    prefs.scan.auto_scan_enabled = True
    path = prefs.save(tmp_path / "prefs.json")
    loaded = Preferences.load(path)
    assert loaded.to_dict() == prefs.to_dict()


def test_export_dialog(document, tmp_path):
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    from platterdex.ui.export_dialog import ExportDialog

    app = QApplication.instance() or QApplication([])
    dialog = ExportDialog(document, [], Preferences())
    text = dialog.render()
    assert "Name\tSize\tKind" in text
    assert "a.txt" in text
    dialog.close()
