"""Auto-persisting index files and disk-backed undo."""

import json
import zipfile
from pathlib import Path

import pytest

from disktracker import Item, parse_dtc, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.indexfmt import ExtendedIndex, ItemExtras
from platterdex.model.catalog import CatalogDocument
from platterdex.ui.main_window import MainWindow

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def index_path(tmp_path):
    items = [
        Item(kind="disk", name="vol", offset=HEADER_SIZE, items=1),
        Item(kind="file", name="a.txt", depth=1, size=3,
             type=b"TEXT", creator=b"ttxt"),
    ]
    dtc = write_dtc(items)
    parsed = parse_dtc(dtc)
    doc = ExtendedIndex(
        dtc, {}, {parsed[1].offset: ItemExtras(source_path="orig.txt")})
    return doc.save(tmp_path / "test.dtx")


def test_opening_dtx_enables_auto_save(index_path):
    window = MainWindow(index_path)
    assert window._auto_save
    assert not window._save_action.isEnabled()
    assert not window._undo_action.isEnabled()
    window.close()


def test_persist_writes_and_undo_restores(index_path):
    window = MainWindow(index_path)
    original = index_path.read_bytes()

    extra = window._document.extras[1]
    extra.kind_override = "Changed Kind"
    window._document.dirty_extended = True
    assert window._persist()
    assert index_path.read_bytes() != original
    assert window._backup_path(index_path, 1).exists()
    assert window._undo_action.isEnabled()

    window.undo_change()
    assert index_path.read_bytes() == original
    assert window._document.extras[1].kind_override == ""
    window.close()


def test_model_edit_triggers_auto_save(index_path):
    window = MainWindow(index_path)
    index = window._model.index(0, 0)
    child = window._model.index(0, 7, index)
    assert child.isValid()
    before = index_path.read_bytes()

    assert window._model.setData(child, "new/path.txt")
    assert index_path.read_bytes() != before
    assert window._document.extras[1].source_path == "new/path.txt"
    window.close()


def test_backups_rotate_to_limit(index_path, monkeypatch):
    monkeypatch.setattr("platterdex.ui.main_window.BACKUP_LIMIT", 3)
    window = MainWindow(index_path)
    original = index_path.read_bytes()
    for number in range(5):
        window._document.extras[1].kind_override = f"Kind {number}"
        window._document.dirty_extended = True
        assert window._persist()
    for number in (1, 2, 3):
        assert window._backup_path(index_path, number).exists()
    assert not window._backup_path(index_path, 4).exists()
    window.undo_change()
    assert window._document.extras[1].kind_override == "Kind 3"
    window.close()


def test_new_window_creates_index_through_save_as(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication, QFileDialog

    target = tmp_path / "fresh.dtx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *a, **k: (str(target), ""))
    parent = MainWindow()
    parent.new_window()
    window = parent._windows[-1]

    assert target.exists()
    assert window._document.path == target
    assert window._auto_save
    assert window._document.item_count == 0
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
    window.close()
    parent.close()


def test_scan_progress_is_inline_and_cancel_stops_queue(tmp_path, monkeypatch):
    from PyQt6.QtCore import QThread, pyqtSignal

    class FakeWorker(QThread):
        finished_items = pyqtSignal(object)
        failed = pyqtSignal(str)

        def __init__(self, source, include_bndl=False, recursive=False,
                     parent=None, known_icons=None, max_depth=None):
            super().__init__(parent)
            self.cancelled = False

        def run(self):
            if self.cancelled:
                return
            self.finished_items.emit(([], {}, {}))

        def cancel(self):
            self.cancelled = True

    from PyQt6.QtWidgets import QFileDialog

    monkeypatch.setattr("platterdex.ui.main_window.ScanWorker", FakeWorker)
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *a, **k: (str(tmp_path / "progress.dtx"), ""))
    window = MainWindow()
    window._adopt_scan(str(tmp_path), "scan")
    assert not window._scan_progress.isVisible()
    assert not window._cancel_scans.isVisible()
    window.cancel_all_scans()
    assert window._cancel_requested is True
    window.close()


def test_scan_writes_layers_and_adds_nested_contents(tmp_path, monkeypatch):
    import py7zr
    from PyQt6.QtWidgets import QFileDialog

    root = tmp_path / "vol"
    (root / "a" / "b").mkdir(parents=True)
    source = tmp_path / "inner.txt"
    source.write_text("hello")
    archive = root / "a" / "b" / "inner.7z"
    with py7zr.SevenZipFile(archive, "w") as z:
        z.write(source, "inner.txt")
    target = tmp_path / "layered.dtx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *a, **k: (str(target), ""))

    window = MainWindow()
    window._adopt_scan(str(root), "scan")
    names = [item.name for item in window._document.items]
    assert "inner.7z" in names
    assert "inner.txt" in names  # nested layer was indexed
    # The archive's contents are children of the archive file, not roots.
    assert [node.item.name for node in window._document.roots] == ["vol"]
    archive_index = names.index("inner.7z")
    child_index = names.index("inner.txt")
    assert window._document._parents[child_index] == archive_index
    # The base layer and the nested layer were each written separately.
    assert window._backup_path(target, 1).exists()
    assert window._backup_path(target, 2).exists()
    window.close()


def test_scan_appends_into_existing_index(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication, QFileDialog

    source = tmp_path / "src"
    source.mkdir()
    (source / "a.txt").write_text("hello")
    target = tmp_path / "target.dtx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *a, **k: (str(target), ""))

    parent = MainWindow()
    # Create the empty index in a separate window, then make it active.
    parent.new_window()
    target_window = parent._windows[-1]
    QApplication.setActiveWindow(target_window)

    target_window._adopt_scan(str(source), "scan")
    assert target_window._document.item_count == 2  # disk + one file
    assert target_window._document.disk_count == 1
    assert target_window._backup_path(target, 1).exists()
    with zipfile.ZipFile(target) as archive:
        index = json.loads(archive.read("INDEX.json"))
    assert len(index["items"]) == 2
    target_window.close()
    parent.close()


def test_plain_dtc_keeps_manual_save(tmp_path):
    items = [Item(kind="disk", name="plain", offset=HEADER_SIZE)]
    path = tmp_path / "plain.dtc"
    path.write_bytes(write_dtc(items))
    window = MainWindow(path)
    assert not window._auto_save
    assert window._save_action.isEnabled()
    window.close()


def test_backups_are_session_local_and_stale_ones_removed(index_path):
    window = MainWindow(index_path)
    stale = Path(f"{index_path}.bak1")
    stale.write_bytes(b"old session backup")
    window.open(index_path)
    assert not stale.exists()
    extra = window._document.extras[1]
    extra.kind_override = "Changed"
    window._document.dirty_extended = True
    assert window._persist()
    backup = window._backup_path(index_path, 1)
    assert backup.exists()
    assert backup.parent != index_path.parent
    directory = backup.parent
    window._cleanup_backups()
    assert not directory.exists()
    window.close()
