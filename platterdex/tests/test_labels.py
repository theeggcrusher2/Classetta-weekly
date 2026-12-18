"""M4 label template and assignment tests."""

from pathlib import Path

import pytest

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.labels.fields import values_for
from platterdex.labels.render import to_image
from platterdex.labels.store import TemplateStore
from platterdex.labels.template import LabelTemplate
from platterdex.model.catalog import CatalogDocument

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def document(tmp_path: Path) -> CatalogDocument:
    items = [
        Item(kind="disk", name="Label Disk", offset=HEADER_SIZE, items=1),
        Item(kind="file", name="note.txt", depth=1, size=64,
             type=b"TEXT", creator=b"ttxt"),
    ]
    path = tmp_path / "labels.dtc"
    path.write_bytes(write_dtc(items))
    return CatalogDocument.load(path)


def test_template_json_round_trip(tmp_path):
    template = LabelTemplate("Floppy", 70, 15)
    template.add_text("Disk", 2, 2)
    template.add_field("disk name", 2, 8)
    template.add_rect(1, 1, 68, 13)
    path = template.save(tmp_path / "floppy.json")
    loaded = LabelTemplate.load(path)
    assert loaded.to_dict() == template.to_dict()
    assert len(loaded.elements) == 3


def test_field_values(document):
    node = document.roots[0].children[0]
    values = values_for(node)
    assert values["name"] == "note.txt"
    assert values["disk name"] == "Label Disk"
    assert values["serial number"] == "unavailable"
    assert values["version"] == "unavailable"


def test_render_image():
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    template = LabelTemplate("Small", 40, 10)
    template.add_text("Hello", 2, 2)
    image = to_image(template, {"name": "x"})
    assert not image.isNull()
    assert image.width() > 100


def test_assignment_is_in_memory_only(document, tmp_path):
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    from platterdex.ui.label_dialog import AssignLabelDialog

    app = QApplication.instance() or QApplication([])
    store = TemplateStore(tmp_path / "templates")
    LabelTemplate("Floppy").save(store.directory / "floppy.json")
    dialog = AssignLabelDialog(document, [document.roots[0]], store)
    dialog.template.setCurrentText("Floppy")
    dialog.copies.setValue(3)
    dialog.accept()
    disk = document.roots[0]
    assert document.label_template_for(disk) == "Floppy"
    assert document.label_copies[disk.index] == 3
    assert b"Floppy" not in document.raw
    assert len(document.label_nodes()) == 3


def test_copy_counts_are_applied_to_a_sheet(document, tmp_path, monkeypatch):
    """The sheet the user exports carries one label per assigned
    copy: label_nodes() repeats the disk, and SheetDialog lays out
    every entry it is handed (the README once said copy counts were
    not yet applied to a sheet)."""
    import json

    from PyQt6.QtWidgets import QFileDialog

    from platterdex.ui.sheet_dialog import SheetDialog

    disk = document.roots[0]
    document.assign_label(disk, "Floppy", copies=3)
    dialog = SheetDialog(document.label_nodes(),
                         TemplateStore(tmp_path / "templates"))
    assert len(dialog.disks) == 3

    out = tmp_path / "labels.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (str(out), "")))
    dialog.export_json()
    exported = json.loads(out.read_text(encoding="utf-8"))
    assert [d["name"] for d in exported["disks"]] == ["Label Disk"] * 3
    dialog.close()


def test_sheet_layout_json_and_cells(tmp_path):
    from platterdex.labels.sheet import SheetLayout

    layout = SheetLayout(columns=2, rows=3, start_cell=1,
                         margin_x_mm=5, margin_y_mm=7,
                         gap_x_mm=70, gap_y_mm=15)
    path = layout.save(tmp_path / "sheet.json")
    loaded = SheetLayout.load(path)
    assert loaded.to_dict() == layout.to_dict()
    assert layout.cells == 6
    assert layout.cell_position(1) == (75.0, 7.0)
    assert layout.cell_position(3) == (75.0, 22.0)


def test_pdf_export(tmp_path):
    from PyQt6.QtGui import QPdfWriter

    from platterdex.labels.print import render_sheet, to_pdf
    from platterdex.labels.sheet import SheetLayout

    template = LabelTemplate("Tiny", 40, 10)
    template.add_text("Disk", 2, 2)
    template.add_field("disk name", 2, 6)
    layout = SheetLayout(columns=2, rows=2, start_cell=0,
                         margin_x_mm=5, margin_y_mm=5,
                         gap_x_mm=45, gap_y_mm=15)
    pages = []

    writer = QPdfWriter(str(tmp_path / "probe.pdf"))
    from PyQt6.QtGui import QPainter
    painter = QPainter(writer)
    count = render_sheet(painter, layout, template,
                         [{"disk name": f"D{i}"} for i in range(7)],
                         writer.resolution(), lambda: pages.append(1))
    painter.end()
    assert count == 2
    assert len(pages) == 1

    target = to_pdf(tmp_path / "sheet.pdf", layout, template,
                    [{"disk name": f"D{i}"} for i in range(3)])
    assert target.exists() and target.stat().st_size > 0


def test_designer_adds_and_saves(document, tmp_path):
    from platterdex.labels.designer import LabelDesigner

    store = TemplateStore(tmp_path / "designer")
    designer = LabelDesigner(store=store)
    designer._new_field()
    designer._new_rect()
    assert len(designer.template.elements) == 2
    path = designer.save()
    assert path.exists()
    assert len(LabelTemplate.load(path).elements) == 2


def test_label_template_persists_in_catalog_header(tmp_path):
    from platterdex.model.catalog import CatalogDocument
    path = Path(__file__).resolve().parents[2] / "dt2" / "1989 Catalog.dtc"
    if not path.exists():
        pytest.skip("sample catalog is not present")
    doc = CatalogDocument.load(path)
    assert doc.label_templates.get(0) == "CD 01"
    doc.label_templates[0] = "New Sheet"
    out = doc.save(tmp_path / "labelled.dtc")
    raw = out.read_bytes()
    assert raw[0x29A:0x29A + 1 + 9] == b"\x09New Sheet"
    again = CatalogDocument.load(out)
    assert again.label_templates.get(0) == "New Sheet"
