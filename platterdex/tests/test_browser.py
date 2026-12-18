"""M1 smoke tests for the catalog document and browser."""

from pathlib import Path

import pytest

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QItemSelectionModel, Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from platterdex.model.catalog import CatalogDocument  # noqa: E402
from platterdex.model.item_model import CatalogItemModel  # noqa: E402
from platterdex.ui.main_window import MainWindow  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


def _catalog_path(tmp_path: Path) -> Path:
    items = [
        Item(kind="disk", name="Test Disk", offset=HEADER_SIZE, items=3),
        Item(kind="folder", name="Docs", depth=1, items=1, descendants=1),
        Item(kind="file", name="a.txt", depth=2, size=12,
             type=b"TEXT", creator=b"ttxt"),
        Item(kind="file", name="b.txt", depth=1, size=4),
    ]
    path = tmp_path / "test.dtc"
    path.write_bytes(write_dtc(items))
    return path


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    return _catalog_path(tmp_path)


def test_document_tree(catalog):
    doc = CatalogDocument.load(catalog)
    assert doc.disk_count == 1
    assert doc.item_count == 4
    disk = doc.roots[0]
    assert [child.item.name for child in disk.children] == ["Docs", "b.txt"]
    assert [child.item.name for child in disk.children[0].children] == ["a.txt"]
    assert disk.children[0].children[0].parent is disk.children[0]
    assert "1 disk, 3 items" in doc.summary()


def test_item_model(catalog):
    doc = CatalogDocument.load(catalog)
    model = CatalogItemModel(doc)
    root = model.index(0, 0)
    assert model.rowCount() == 1
    assert model.data(root) == "Test Disk"
    assert model.data(model.index(0, 2)) == "16 B"  # 12 + 4 indexed bytes
    assert model.rowCount(root) == 2
    docs = model.index(0, 0, root)
    assert model.data(docs) == "Docs"
    assert model.data(model.index(0, 0, docs)) == "a.txt"
    assert model.parent(docs).internalPointer() is root.internalPointer()
    assert model.headerData(2, Qt.Orientation.Horizontal) == "Size"
    # Folders have no type or creator code.
    assert model.data(docs) == "Docs"
    assert model.data(model.index(0, 3, root)) == ""
    assert model.data(model.index(0, 4, root)) == ""


def test_real_catalog_loads_into_browser():
    path = Path(__file__).resolve().parents[2] / "dt2" / "1989 Catalog.dtc"
    if not path.exists():
        pytest.skip("sample catalog is not present")
    doc = CatalogDocument.load(path)
    model = CatalogItemModel(doc)
    assert doc.disk_count == 2
    assert doc.item_count == 5847
    assert model.rowCount() == 2
    assert model.data(model.index(0, 0)) == "Developer CD"


def test_column_browser(catalog):
    from platterdex.ui.column_browser import ColumnBrowser

    doc = CatalogDocument.load(catalog)
    browser = ColumnBrowser()
    browser.set_document(doc)
    assert len(browser._columns) == 1  # root only, not two open columns
    assert (browser._area.horizontalScrollBarPolicy()
            == Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    assert browser._columns[0].count() == 1
    clicked = browser._columns[0].item(0)
    browser._drill(browser._columns[0], clicked)
    assert browser._columns[1].count() == 2
    browser.close()


def test_conversion_save(tmp_path):
    from disktracker import catalog_version, parse_dtc

    doc = CatalogDocument.load(_catalog_path(tmp_path))
    v1 = doc.save(tmp_path / "converted.dt1", fmt=1)
    assert catalog_version(v1.read_bytes()) == 1
    assert [i.name for i in parse_dtc(v1.read_bytes())] == [
        "Test Disk", "Docs", "a.txt", "b.txt"]
    v2 = doc.save(tmp_path / "back.dtc", fmt=2)
    assert catalog_version(v2.read_bytes()) == 2


def test_drag_mime_has_disks(tmp_path):
    from PyQt6.QtCore import QMimeData

    from platterdex.model.item_model import DISK_MIME

    doc = CatalogDocument.load(_catalog_path(tmp_path))
    model = CatalogItemModel(doc)
    data = model.mimeData([model.index(0, 0)])
    assert data.hasFormat(DISK_MIME)
    assert b'"disks"' in data.data(DISK_MIME)


def test_hidden_items_toggle(tmp_path):
    items = [
        Item(kind="disk", name="Hidden", offset=HEADER_SIZE, items=2),
        Item(kind="file", name="visible.txt", depth=1, size=1),
        Item(kind="file", name=".secret", depth=1, size=2),
    ]
    path = tmp_path / "hidden.dtc"
    path.write_bytes(write_dtc(items))
    doc = CatalogDocument.load(path)
    model = CatalogItemModel(doc)
    root = model.index(0, 0)
    assert model.rowCount(root) == 1
    model.set_show_hidden(True)
    assert model.rowCount(root) == 2
    names = [model.data(model.index(i, 0, root)) for i in range(2)]
    assert ".secret" in names


def test_open_up_and_breadcrumb(catalog):
    window = MainWindow(catalog)
    model = window._model
    root = model.index(0, 0)
    docs = model.index(0, 0, root)
    window.tree.setCurrentIndex(model.index(0, 0, docs))
    assert "Docs" in window._breadcrumb.text()
    window.go_up()
    assert window.tree.currentIndex().internalPointer() is docs.internalPointer()
    window.open_current()
    assert window.tree.isExpanded(window.tree.currentIndex())
    window.close()


def test_model_sorting(catalog):
    from PyQt6.QtCore import Qt

    doc = CatalogDocument.load(catalog)
    model = CatalogItemModel(doc)
    root = model.index(0, 0)
    assert model.data(model.index(0, 0, root)) == "Docs"
    model.sort(0, Qt.SortOrder.DescendingOrder)
    assert model.data(model.index(0, 0, root)) == "Docs"
    model.sort(0, Qt.SortOrder.AscendingOrder)
    assert model.data(model.index(0, 0, root)) == "b.txt"
    model.sort(2, Qt.SortOrder.AscendingOrder)
    assert model.data(model.index(0, 0, root)) == "b.txt"  # 4 B before 12 B


def test_selection_totals_and_revert(catalog):
    window = MainWindow(catalog)
    model = window._model
    root = model.index(0, 0)
    window.tree.selectionModel().select(
        model.index(0, 0, root),
        QItemSelectionModel.SelectionFlag.Select)
    message = window.statusBar().currentMessage()
    assert "selected" in message and "B" in message
    window._document.dirty = True
    window.revert()
    assert not window._document.dirty
    assert window._document.item_count == 4
    window.close()


def test_scans_go_to_frontmost_window(catalog):
    first = MainWindow(catalog)
    second = MainWindow(catalog)
    QApplication.setActiveWindow(second)
    assert first._scan_target() is second
    first.close()
    second.close()


def test_view_menu_and_dock_sizes(catalog):
    window = MainWindow(catalog)
    view = next(a for a in window.menuBar().actions() if a.text() == "&View")
    assert any("Information" in a.text() for a in view.menu().actions())
    window.show()
    window._disk_map_action.trigger()
    app = QApplication.instance()
    app.processEvents()
    assert window.disk_dock.height() > 100
    assert abs(window.info_dock.height() - window.disk_dock.height()) < 40
    window.close()


def test_window_reports_unavailable_metadata(catalog):
    from PyQt6.QtGui import QFontMetrics

    window = MainWindow(catalog)
    expected = QFontMetrics(window.font()).horizontalAdvance("n" * 32) + 8
    assert window.tree.header().sectionSize(0) == expected
    assert "test.dtc" in window.windowTitle()
    assert "not stored in this catalog" in window.info.toPlainText()
    assert "extended metadata not in this catalog" in window.statusBar().currentMessage()
    window.close()
