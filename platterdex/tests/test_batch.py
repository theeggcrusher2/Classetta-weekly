"""Batch-scan window and selected-file scanning."""

import json
import zipfile
from pathlib import Path

import pytest

from PyQt6.QtCore import QThread, QTimer, pyqtSignal

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication, QFileDialog, QInputDialog  # noqa: E402

from disktracker import Item  # noqa: E402
from platterdex.scan.files import scan_files  # noqa: E402
from platterdex.ui import batch_dialog as bd  # noqa: E402
from platterdex.ui import main_window as mw  # noqa: E402
from platterdex.ui.batch_dialog import BatchScanDialog  # noqa: E402
from platterdex.ui.main_window import MainWindow  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


def test_scan_files_builds_disk_group(tmp_path):
    first = tmp_path / "one.txt"
    first.write_text("one")
    second = tmp_path / "two.txt"
    second.write_text("two")
    items, extras = scan_files([second, first])
    assert [i.name for i in items] == ["Selected Files", "one.txt", "two.txt"]
    assert items[0].kind == "disk" and items[0].items == 2
    assert [e.source_path for e in extras.values()] == [str(first),
                                                        str(second)]


def test_scan_folder_can_scan_selected_files(tmp_path, monkeypatch):
    source = tmp_path / "a.txt"
    source.write_text("hello")
    target = tmp_path / "index.dtx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *a, **k: (str(target), ""))
    monkeypatch.setattr(QInputDialog, "getItem",
                        lambda *a, **k: ("Selected files", True))
    monkeypatch.setattr(QFileDialog, "getOpenFileNames",
                        lambda *a, **k: ([str(source)], ""))

    parent = MainWindow()
    parent.new_window()
    window = parent._windows[-1]
    window.scan_folder()

    assert window._document.item_count == 2
    names = [i.name for i in window._document.items]
    assert "a.txt" in names
    with zipfile.ZipFile(target) as archive:
        index = json.loads(archive.read("INDEX.json"))
    assert any(e["source_path"] == str(source)
               for e in index["items"].values())
    window.close()
    parent.close()


def test_batch_dialog_scans_new_mount_and_ejects(tmp_path, monkeypatch):
    target = tmp_path / "index.dtx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *a, **k: (str(target), ""))
    parent = MainWindow()
    parent.new_window()
    window = parent._windows[-1]

    mount = ("/dev/sdb1", str(tmp_path / "usb"))
    Path(mount[1]).mkdir()
    (Path(mount[1]) / "disk.txt").write_text("data")

    class FakeWorker(QThread):
        finished_items = pyqtSignal(object)
        failed = pyqtSignal(str)

        def __init__(self, source, include_bndl=False, recursive=False,
                     parent=None, known_icons=None, max_depth=None):
            super().__init__(parent)
            self.source = source

        def run(self):
            items = [Item(kind="disk", name="USB", offset=0, items=1),
                     Item(kind="file", name="disk.txt", depth=1, size=4)]
            self.finished_items.emit((items, {}, {}))

        def cancel(self):
            return

    monkeypatch.setattr(bd, "ScanWorker", FakeWorker)
    monkeypatch.setattr(BatchScanDialog, "_mounts",
                        lambda self: set())
    ejected = []
    monkeypatch.setattr(bd, "_eject", lambda device: ejected.append(device)
                        or True)

    dialog = BatchScanDialog(window)
    dialog.start()
    # Simulate the new mount arriving after the snapshot.
    monkeypatch.setattr(BatchScanDialog, "_mounts", lambda self: {mount})
    dialog._poll()
    for _ in range(20):
        QApplication.processEvents()
        if not dialog._busy and not dialog._queue:
            break

    assert ejected == ["/dev/sdb1"]
    assert window._document.disk_count == 1
    assert "USB" in [i.name for i in window._document.items]
    dialog.close()
    window.close()
    parent.close()


def test_a_failed_eject_is_retried_once(monkeypatch):
    """A failed eject is retried once after a delay, then given up
    on: docs/platterdex-plan §10.1 once recorded it as logged-but-
    never-retried."""
    dialog = BatchScanDialog(None)
    monkeypatch.setattr(QTimer, "singleShot",
                        staticmethod(lambda _ms, fn: fn()))

    attempts = []

    def flaky(device):
        attempts.append(device)
        return len(attempts) > 1                 # fail, then succeed

    monkeypatch.setattr(bd, "_eject", flaky)
    dialog._maybe_eject("/dev/sdb1", attempt=1)
    assert attempts == ["/dev/sdb1", "/dev/sdb1"]
    assert dialog._status.text() == "Eject /dev/sdb1: done"

    attempts.clear()
    monkeypatch.setattr(bd, "_eject", lambda device: attempts.append(device)
                        or False)
    dialog._maybe_eject("/dev/sdb1", attempt=1)
    assert attempts == ["/dev/sdb1", "/dev/sdb1"]  # one retry, no loop
    assert dialog._status.text() == "Eject /dev/sdb1: failed after retry"
    dialog.close()
