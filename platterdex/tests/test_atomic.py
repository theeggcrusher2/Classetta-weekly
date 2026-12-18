"""Interrupted writes must never leave a corrupted index."""

import zipfile
from pathlib import Path

import pytest

from disktracker import Item, parse_dtc, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.indexfmt import ExtendedIndex, ItemExtras
from platterdex.model import catalog as catalog_module
from platterdex.model.catalog import CatalogDocument
from platterdex.ui import main_window as mw_module
from platterdex.ui.main_window import MainWindow


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _dtx(path):
    items = [Item(kind="disk", name="v", offset=HEADER_SIZE, items=1),
             Item(kind="file", name="a", depth=1, size=1)]
    dtc = write_dtc(items)
    index = ExtendedIndex(
        dtc, {}, {parse_dtc(dtc)[1].offset: ItemExtras(source_path="x")})
    return index.save(path)


def test_atomic_dtx_save_keeps_old_file_on_failure(tmp_path, monkeypatch):
    path = _dtx(tmp_path / "index.dtx")
    original = path.read_bytes()

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr("platterdex.indexfmt.os.replace", fail)
    with pytest.raises(OSError):
        ExtendedIndex.load(path).save(path, atomic=True)
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))
    assert not list(tmp_path.glob(".*.tmp"))


def test_atomic_dtc_save_keeps_old_file_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "plain.dtc"
    path.write_bytes(write_dtc([Item(kind="disk", name="v",
                                     offset=HEADER_SIZE)]))
    original = path.read_bytes()
    document = CatalogDocument.load(path)

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(catalog_module.os, "replace", fail)
    with pytest.raises(OSError):
        document.save(path, atomic=True)
    assert path.read_bytes() == original
    assert not list(tmp_path.glob(".*.tmp"))


def test_auto_save_keeps_valid_index_on_write_failure(tmp_path, monkeypatch):
    path = _dtx(tmp_path / "index.dtx")
    original = path.read_bytes()
    monkeypatch.setattr(mw_module.QMessageBox, "warning",
                        lambda *args: None)

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(CatalogDocument, "save", fail)
    window = MainWindow(path)
    assert window._auto_save
    window._document.extras[1].kind_override = "Changed"
    assert not window._persist()
    assert path.read_bytes() == original
    # The failed save never advances the backup chain.
    assert not window._backup_path(path, 1).exists()
    window.close()


def test_cancelled_scan_creates_no_index(tmp_path, monkeypatch):
    from PyQt6.QtCore import QThread, pyqtSignal

    class CancellingWorker(QThread):
        finished_items = pyqtSignal(object)
        failed = pyqtSignal(str)

        def __init__(self, source, include_bndl=False, recursive=False,
                     parent=None, known_icons=None, max_depth=None):
            super().__init__(parent)

        def run(self):
            # A cancelled scan emits no items and is never saved.
            return

        def cancel(self):
            return

    monkeypatch.setattr(mw_module, "ScanWorker", CancellingWorker)

    def unexpected(*args, **kwargs):
        raise AssertionError("save dialog must not open for a cancelled scan")

    monkeypatch.setattr(mw_module.QFileDialog, "getSaveFileName", unexpected)
    window = MainWindow()
    window._adopt_scan(str(tmp_path), "test")
    assert not list(tmp_path.glob("*.dtx"))
    assert window._document is None
    window.close()


def test_completed_index_is_a_valid_zip(tmp_path):
    path = _dtx(tmp_path / "index.dtx")
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {"CATALOG", "INDEX.json"}
