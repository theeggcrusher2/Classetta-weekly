"""Dialog reporting an index-versus-source comparison."""

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..scan.compare import Comparison, compare, format_report, index_hashes

KIND_LABELS = {
    "new": "New",
    "deleted": "Deleted",
    "content": "Content changed",
    "metadata": "Metadata changed",
    "same": "Unchanged",
}


class _CompareWorker(QThread):
    """Run a compare off the GUI thread so large trees stay responsive."""

    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, document, source_root, parent=None):
        super().__init__(parent)
        self._document = document
        self._source_root = source_root

    def run(self):
        try:
            self.finished.emit(compare(self._document, self._source_root))
        except Exception as exc:
            self.failed.emit(str(exc))


class _HashWorker(QThread):
    """Compute and store CRC32 digests for indexed files."""

    finished = pyqtSignal(int)
    failed = pyqtSignal(str)

    def __init__(self, document, parent=None):
        super().__init__(parent)
        self._document = document

    def run(self):
        try:
            self.finished.emit(index_hashes(self._document))
        except Exception as exc:
            self.failed.emit(str(exc))


class CompareDialog(QDialog):
    """Runs an optional hash pass, then shows the comparison report.

    Double-clicking a changed row selects the matching item in the calling
    window's tree, so differences can be investigated in place.
    """

    def __init__(self, document, parent=None, source_root=None,
                 reveal=None):
        super().__init__(parent)
        self.setWindowTitle("Compare Index to Source")
        self.resize(900, 500)
        self._document = document
        self._reveal = reveal
        self._worker = None

        self._status = QLabel("Hashing indexed files…", self)
        self._progress = QProgressBar(self)
        self._progress.setRange(0, 0)
        self._tree = QTreeWidget(self)
        self._tree.setColumnCount(3)
        self._tree.setHeaderLabels(["Status", "Path", "Detail"])
        self._tree.header().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch)
        self._tree.setRootIsDecorated(False)
        self._tree.setAlternatingRowColors(True)
        self._tree.itemDoubleClicked.connect(self._on_double_click)
        self._report = QPlainTextEdit(self)
        self._report.setReadOnly(True)
        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Close, self)
        self._buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self._status)
        layout.addWidget(self._progress)
        layout.addWidget(self._tree, 2)
        layout.addWidget(self._report, 1)
        layout.addWidget(self._buttons)

        self._document_ref = document
        self._source_root = source_root
        self._start_hash()

    def _start_hash(self):
        self._status.setText("Hashing indexed files…")
        self._worker = _HashWorker(self._document, self)
        self._worker.finished.connect(self._on_hashed)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_hashed(self, count: int):
        self._status.setText(
            f"Hashed {count} file(s); comparing against source…")
        self._worker = _CompareWorker(
            self._document, self._source_root, self)
        self._worker.finished.connect(self._on_compared)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_failed(self, message: str):
        self._status.setText(f"Comparison failed: {message}")
        self._progress.setRange(0, 1)
        self._progress.setValue(1)

    def _on_compared(self, result: Comparison):
        self._progress.setRange(0, 1)
        self._progress.setValue(1)
        counts = result.summary
        self._status.setText(
            f"New {counts['new']}, deleted {counts['deleted']}, "
            f"content {counts['content']}, metadata {counts['metadata']}, "
            f"same {counts['same']}")
        self._tree.clear()
        colors = {
            "new": Qt.GlobalColor.darkGreen,
            "deleted": Qt.GlobalColor.darkRed,
            "content": Qt.GlobalColor.darkRed,
            "metadata": Qt.GlobalColor.darkYellow,
        }
        for change in result.changes:
            row = QTreeWidgetItem([
                KIND_LABELS.get(change.kind, change.kind),
                change.path, change.detail])
            row.setData(0, Qt.ItemDataRole.UserRole, change.index)
            color = colors.get(change.kind)
            if color is not None:
                for column in range(3):
                    row.setForeground(column, color)
            self._tree.addTopLevelItem(row)
        self._report.setPlainText(format_report(result))

    def _on_double_click(self, item: QTreeWidgetItem):
        if self._reveal is None:
            return
        index = item.data(0, Qt.ItemDataRole.UserRole)
        if index is None:
            return
        self._reveal(index)
        self.accept()
