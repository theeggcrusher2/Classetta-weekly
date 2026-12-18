"""Cancellable background scanning using a Qt worker thread."""

import threading

from PyQt6.QtCore import QThread, pyqtSignal

from .directory import scan_directory
from .image import scan_images
from .recursive import scan_recursive


class ScanWorker(QThread):
    """Run one recursive scan off the UI thread."""

    progress = pyqtSignal(int, int, str, str)
    finished_items = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, source, include_bndl: bool = False,
                 recursive: bool = False, parent=None, known_icons=None,
                 max_depth: int | None = None):
        super().__init__(parent)
        self.source = source
        self.include_bndl = include_bndl
        self.recursive = recursive
        self.max_depth = max_depth
        self.known_icons = known_icons or set()
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            if self.cancel_event.is_set():
                return
            if self.recursive or self.include_bndl:
                depth = (self.max_depth if self.max_depth is not None
                         else 3 if self.recursive else 0)
                result = scan_recursive(
                    self.source, include_bndl=self.include_bndl,
                    max_depth=depth, known_icons=self.known_icons)
            else:
                from pathlib import Path
                source = Path(self.source)
                items = (scan_directory(source) if source.is_dir()
                         else scan_images([source]))
                result = (items, {}, {})
            if not self.cancel_event.is_set():
                self.finished_items.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))
