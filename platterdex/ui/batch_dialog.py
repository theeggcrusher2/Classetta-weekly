"""Batch-scan window: watch host mounts, scan new disks, eject them."""

import subprocess
from pathlib import Path

from PyQt6.QtCore import QStorageInfo, QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from PyQt6.QtWidgets import QApplication

from ..model.catalog import CatalogDocument
from ..scan.worker import ScanWorker

POLL_MS = 1000


def _eject(device: str) -> bool:
    """Eject a mounted device by path. Returns True on success."""
    if not device:
        return False
    for command in (["udisksctl", "eject", "-b", device],
                    ["eject", device]):
        try:
            result = subprocess.run(command, capture_output=True,
                                    timeout=15)
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0:
            return True
    return False


class BatchScanDialog(QDialog):
    """Non-modal window that scans each newly mounted volume into an index.

    A snapshot of the host's mounts is taken when scanning starts. Any
    mount that appears afterwards is treated as newly inserted media,
    queued, scanned into the target window's index, and optionally ejected.
    """

    def __init__(self, target, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Platterdex — Batch Scan")
        self.resize(520, 420)
        self._target = target
        self._known = set()
        self._queue = []
        self._workers = []
        self._busy = False
        self._running = False

        self._status = QLabel("Press Start, then insert a disk.")
        self._list = QListWidget()
        self._eject = QCheckBox("Eject disk after scanning")
        self._eject.setChecked(True)
        self._start = QPushButton("Start")
        self._stop = QPushButton("Stop")
        self._stop.setEnabled(False)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        controls = QHBoxLayout()
        controls.addWidget(self._start)
        controls.addWidget(self._stop)
        controls.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addWidget(self._status)
        layout.addWidget(self._list, 1)
        layout.addWidget(self._eject)
        layout.addLayout(controls)
        layout.addWidget(buttons)

        self._start.clicked.connect(self.start)
        self._stop.clicked.connect(self.stop)
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)

    # -- public -----------------------------------------------------------
    def start(self) -> None:
        if self._running:
            return
        self._known = self._mounts()
        self._running = True
        self._timer.start()
        self._start.setEnabled(False)
        self._stop.setEnabled(True)
        self._log("Watching for newly mounted disks…")
        self._poll()

    def stop(self) -> None:
        self._running = False
        self._timer.stop()
        self._queue.clear()
        for worker in list(self._workers):
            worker.cancel()
        self._start.setEnabled(True)
        self._stop.setEnabled(False)
        self._log("Stopped watching.")

    def closeEvent(self, event):
        self.stop()
        for worker in list(self._workers):
            worker.wait(2000)
            try:
                worker.finished_items.disconnect()
                worker.failed.disconnect()
                worker.finished.disconnect()
            except (TypeError, RuntimeError):
                pass
        self._workers.clear()
        super().closeEvent(event)

    # -- mount polling ----------------------------------------------------
    @staticmethod
    def _mounts():
        volumes = set()
        for info in QStorageInfo.mountedVolumes():
            device = bytes(info.device()).decode("utf-8", "replace")
            volumes.add((device, info.rootPath()))
        return volumes

    def _poll(self) -> None:
        if not self._running:
            return
        current = self._mounts()
        for volume in sorted(current - self._known):
            device, root = volume
            label = device or root
            self._queue.append(volume)
            self._log(f"Detected {label}; queued for scanning")
        self._known = current
        if not self._busy and self._queue:
            self._scan_next()

    def _log(self, message: str) -> None:
        item = QListWidgetItem(message)
        item.setFont(QFont(self.font().family(), 9))
        self._list.addItem(item)
        self._list.scrollToBottom()
        self._status.setText(message)

    # -- scanning ---------------------------------------------------------
    def _scan_next(self) -> None:
        if not self._queue:
            return
        device, root = self._queue.pop(0)
        self._busy = True
        preference = self._target._preferences.scan
        worker = ScanWorker(root, include_bndl=preference.capture_bndl,
                            recursive=preference.recursive_scanning,
                            known_icons=self._target._known_icons())
        self._workers.append(worker)
        worker.finished_items.connect(
            lambda result, d=device, r=root: self._scanned(d, r, result))
        worker.failed.connect(
            lambda message, d=device: self._failed(d, message))
        worker.finished.connect(lambda: self._worker_done(worker))
        worker.start()
        self._log(f"Scanning {device or root}…")

    def _scanned(self, device, root, result) -> None:
        if not result or self._target._document is None:
            self._log(f"No items from {device or root}")
            return
        scanned = CatalogDocument.from_scan(*result)
        count = self._target._append_scanned(scanned)
        self._target._model.set_document(self._target._document)
        self._target.columns.set_document(self._target._document)
        if self._target._persist():
            self._log(f"Indexed {count:,} item(s) from {device or root}")
        if self._eject.isChecked():
            self._maybe_eject(device, attempt=1)

    def _maybe_eject(self, device, attempt: int) -> None:
        from PyQt6.QtCore import QTimer

        ok = _eject(device)
        if ok:
            self._log(f"Eject {device}: done")
        elif attempt < 2:
            self._log(f"Eject {device}: failed, retrying")
            QTimer.singleShot(2000, lambda: self._maybe_eject(device,
                                                               attempt + 1))
        else:
            self._log(f"Eject {device}: failed after retry")

    def _failed(self, device, message: str) -> None:
        self._log(f"Scan failed for {device}: {message}")

    def _worker_done(self, worker) -> None:
        if worker in self._workers:
            self._workers.remove(worker)
        worker.deleteLater()
        self._busy = False
        if self._running and self._queue:
            self._scan_next()
