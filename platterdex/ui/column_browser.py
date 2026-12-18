"""Finder-style column browser view over a catalog."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..model.catalog import CatalogDocument, Node
from ..model.item_model import CatalogItemModel

NODE_ROLE = Qt.ItemDataRole.UserRole + 1


class ColumnBrowser(QWidget):
    node_selected = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.document: CatalogDocument | None = None
        self._icons: CatalogItemModel | None = None
        self._area = QScrollArea(self)
        self._area.setWidgetResizable(True)
        self._area.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self._canvas = QWidget(self._area)
        self._layout = QHBoxLayout(self._canvas)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._area.setWidget(self._canvas)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._area)
        self._columns: list[QListWidget] = []

    def set_document(self, document: CatalogDocument) -> None:
        self.document = document
        self._icons = CatalogItemModel(document, self)
        for column in self._columns:
            self._layout.removeWidget(column)
            column.deleteLater()
        self._columns = []
        self._add_column(document.roots)
        self._area.horizontalScrollBar().setValue(0)

    def _add_column(self, nodes: list[Node]) -> None:
        column = QListWidget(self)
        column.setAlternatingRowColors(True)
        column.setFixedWidth(QFontMetrics(self.font())
                             .horizontalAdvance("n" * 32) + 12)
        for node in nodes:
            item = QListWidgetItem(node.item.name, column)
            if node.item.kind == "folder":
                item.setText(item.text() + " ›")
            if self._icons is not None:
                icon = self._icons.icon_for_node(node)
                if icon is not None:
                    item.setIcon(icon)
            item.setData(NODE_ROLE, node)
        column.itemClicked.connect(
            lambda clicked, c=column: self._drill(c, clicked))
        column.itemDoubleClicked.connect(
            lambda clicked: self.node_selected.emit(clicked.data(NODE_ROLE)))
        self._columns.append(column)
        self._layout.addWidget(column)
        self._area.horizontalScrollBar().setValue(
            self._area.horizontalScrollBar().maximum())

    def _drill(self, column: QListWidget, clicked: QListWidgetItem) -> None:
        position = self._columns.index(column)
        for stale in self._columns[position + 1:]:
            self._layout.removeWidget(stale)
            stale.deleteLater()
        del self._columns[position + 1:]
        node = clicked.data(NODE_ROLE)
        if node is not None and node.children:
            self._add_column(node.children)

    def current_node(self) -> Node | None:
        """Selected node, searched from the rightmost column leftwards."""
        for column in reversed(self._columns):
            for item in column.selectedItems():
                node = item.data(NODE_ROLE)
                if node is not None:
                    return node
        return None

    def select_node(self, node: Node) -> None:
        """Navigate to a node and select it in its column."""
        self.reveal(node)
        if node is None:
            return
        for column in self._columns:
            for row in range(column.count()):
                item = column.item(row)
                if item.data(NODE_ROLE) is node:
                    column.setCurrentItem(item)
                    return

    def reveal(self, node: Node) -> None:
        """Navigate the columns to a node (best effort by name)."""
        for column in list(self._columns):
            self._layout.removeWidget(column)
            column.deleteLater()
        self._columns = []
        chain = []
        current = node
        while current is not None:
            chain.append(current)
            current = current.parent
        chain.reverse()
        nodes = self.document.roots if chain else []
        self._add_column(nodes)
        for link in chain:
            matches = [n for n in nodes if n is link]
            if not matches:
                break
            nodes = link.children
            if nodes:
                self._add_column(nodes)
