"""Poll watched paths and signal when their contents change."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal


class PathWatcher(QObject):
    """A lightweight directory-change watcher based on mtime and count.

    Watching full file hashes would be expensive; this is the same trade
    DiskTracker's auto-scanner makes, and changes found here are fed to
    the normal reconcile/update path.
    """

    changed = pyqtSignal(str)

    def __init__(self, paths, interval_ms: int = 5000, parent=None):
        super().__init__(parent)
        self.paths = [str(path) for path in paths]
        self._snapshot = self.snapshot()
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.check)
        self._timer.start()

    @staticmethod
    def _stamp(path: str) -> tuple:
        root = Path(path)
        if not root.exists():
            return ("missing",)
        if root.is_file():
            stat = root.stat()
            return ("file", stat.st_mtime_ns, stat.st_size)
        count = 0
        newest = 0
        try:
            for child in root.rglob("*"):
                if child.is_file():
                    count += 1
                    newest = max(newest, child.stat().st_mtime_ns)
        except OSError:
            pass
        return ("dir", count, newest)

    def snapshot(self) -> dict:
        return {path: self._stamp(path) for path in self.paths}

    def check(self) -> None:
        current = self.snapshot()
        for path, stamp in current.items():
            if self._snapshot.get(path) != stamp:
                self.changed.emit(path)
        self._snapshot = current

    def stop(self) -> None:
        self._timer.stop()
