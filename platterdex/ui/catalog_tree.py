"""Tree view that accepts dropped disk records from another catalog."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QTreeView

from ..model.item_model import DISK_MIME


class CatalogTreeView(QTreeView):
    disks_dropped = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QTreeView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(DISK_MIME):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasFormat(DISK_MIME):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        data = event.mimeData().data(DISK_MIME)
        if data:
            self.disks_dropped.emit(bytes(data).decode("utf-8"))
            event.acceptProposedAction()
            return
        super().dropEvent(event)
