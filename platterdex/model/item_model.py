"""Qt model over a :class:`CatalogDocument` tree."""

import base64
import dataclasses
import json
from collections import OrderedDict
from datetime import datetime
from typing import Any, List

from PyQt6.QtCore import QAbstractItemModel, QMimeData, QModelIndex, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QImage, QPixmap

from ..format import format_size
from ..icons import icon_path
from ..indexfmt import ItemExtras
from ..kinds import kind_for
from .catalog import CatalogDocument, Node, subtree_nodes, subtree_size

COLUMNS = ("Name", "Kind", "Size", "Type", "Creator", "Created",
           "Modified", "Source Path")
DISK_MIME = "application/x-platterdex-disks"
ICON_CACHE_LIMIT = 64


def _pack(item) -> dict:
    data = {}
    for field in dataclasses.fields(item):
        value = getattr(item, field.name)
        if isinstance(value, bytes):
            data[field.name] = base64.b64encode(value).decode("ascii")
        else:
            data[field.name] = value
    return data


def _unpack(data: dict):
    from disktracker import Item

    values = {}
    for field in dataclasses.fields(Item):
        value = data.get(field.name)
        if field.name in ("raw", "front", "tail", "suffix", "type", "creator") and isinstance(value, str):
            value = base64.b64decode(value)
        values[field.name] = value
    return Item(**values)


def _date(value: int) -> str:
    if not value:
        return ""
    # HFS dates are seconds since 1904-01-01; the library keeps raw ints.
    try:
        return datetime.fromtimestamp(value - 2082844800).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return str(value)


class CatalogItemModel(QAbstractItemModel):
    """Read-only tree model. Editing comes after metadata round-trip works."""

    document_modified = pyqtSignal()

    def __init__(self, document: CatalogDocument, parent=None):
        super().__init__(parent)
        self.document = document
        self._icons: OrderedDict[str, QIcon] = OrderedDict()
        self.show_hidden = False
        self._type_icons: dict[str, QIcon] = {}

    def set_document(self, document: CatalogDocument) -> None:
        self.beginResetModel()
        self.document = document
        self.endResetModel()

    def _visible_children(self, node=None) -> List[Node]:
        children = node.children if node is not None else self.document.roots
        if not self.show_hidden:
            children = [child for child in children
                        if not child.item.name.startswith(".")]
        for row, child in enumerate(children):
            child.row = row
        return children

    def set_show_hidden(self, value: bool) -> None:
        self.beginResetModel()
        self.show_hidden = bool(value)
        self.endResetModel()

    def index(self, row: int, column: int, parent=QModelIndex()) -> QModelIndex:
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        parent_node = parent.internalPointer() if parent.isValid() else None
        children: List[Node] = self._visible_children(parent_node)
        if row < 0 or row >= len(children):
            return QModelIndex()
        return self.createIndex(row, column, children[row])

    def parent(self, child: QModelIndex) -> QModelIndex:
        if not child.isValid():
            return QModelIndex()
        node: Node = child.internalPointer()
        if node.parent is None:
            return QModelIndex()
        return self.createIndex(node.parent.row, 0, node.parent)

    def rowCount(self, parent=QModelIndex()) -> int:
        if parent.column() > 0:
            return 0
        node = parent.internalPointer() if parent.isValid() else None
        return len(self._visible_children(node))

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(COLUMNS)

    def hasChildren(self, parent=QModelIndex()) -> bool:
        node = self.node_at(parent)
        if node is not None and not node.loaded:
            return True
        return super().hasChildren(parent)

    def canFetchMore(self, parent=QModelIndex()) -> bool:
        node = self.node_at(parent)
        return node is not None and not node.loaded

    def fetchMore(self, parent=QModelIndex()) -> None:
        node = self.node_at(parent)
        if node is None or node.loaded:
            return
        count = len(self.document.child_indices(node))
        if count:
            self.beginInsertRows(parent, 0, count - 1)
            self.document.load_children(node)
            self.endInsertRows()
        else:
            node.loaded = True

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        node: Node = index.internalPointer()
        item = node.item
        extras = self.document.extras.get(node.index)
        if role == Qt.ItemDataRole.DecorationRole and index.column() == 0:
            return self.icon_for_node(node)
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display(node, item, index.column())
        if role == Qt.ItemDataRole.EditRole and index.column() == 7:
            return self.document.source_path_for(node)
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() == 2:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.UserRole:
            return node
        return None

    def icon_for_node(self, node: Node):
        """Icon shared by the tree and column views."""
        extras = self.document.extras.get(node.index)
        embedded = self._icon(extras.icon) if extras else None
        return embedded or self._pair_icon(node) or self._type_icon(node)

    def _pair_icon(self, node):
        pair = (f"{node.item.type.decode('mac_roman', 'replace')}/"
                f"{node.item.creator.decode('mac_roman', 'replace')}")
        if pair not in self._icons:
            png = self.document.icon_for(node.item)
            if not png:
                return None
            image = QImage.fromData(bytes(png))
            self._icons[pair] = (QIcon(QPixmap.fromImage(image))
                                 if not image.isNull() else None)
        return self._icons[pair]

    def _type_icon(self, node):
        item = node.item
        name = item.name.lower()
        if item.kind == "folder":
            kind = "folder"
        elif item.kind == "disk" and node.parent is None:
            kind = self.document.icon_kind_for(node) or "hd"
        elif (item.kind == "disk" or name.endswith(
                (".img", ".dsk", ".image", ".iso", ".cdr", ".dmg"))):
            size = subtree_size(node)
            if size > 500 * 1024 ** 2 or "cd" in name or "dvd" in name:
                kind = "cd"
            elif size > 64 * 1024 ** 2:
                kind = "hd"
            else:
                kind = "floppy"
        else:
            return None
        if kind not in self._type_icons:
            self._type_icons[kind] = QIcon(str(icon_path(kind)))
        return self._type_icons[kind]

    def _icon(self, reference: str):
        if not reference:
            return None
        if reference not in self._icons:
            png = self.document.extended.icon_png(reference) if self.document.extended else None
            if not png:
                return None
            image = QImage.fromData(bytes(png))
            self._icons[reference] = QIcon(QPixmap.fromImage(image)) if not image.isNull() else None
            while len(self._icons) > ICON_CACHE_LIMIT:
                self._icons.popitem(last=False)
        self._icons.move_to_end(reference)
        return self._icons[reference]

    def _display(self, node, item, column: int) -> str:
        extras = self.document.extras.get(node.index)
        if column == 0:
            return item.name
        if column == 1:
            return (extras.kind_override if extras and extras.kind_override
                    else kind_for(item))
        if column == 2:
            if item.kind == "disk":
                return format_size(subtree_size(node))
            return "" if item.kind == "folder" else format_size(item.size)
        if column in (3, 4) and item.kind != "file":
            return ""
        if column == 3:
            return item.type.decode("mac_roman", "replace").rstrip("\x00")
        if column == 4:
            return item.creator.decode("mac_roman", "replace").rstrip("\x00")
        if column == 5:
            return _date(item.created)
        if column == 6:
            return _date(item.modified)
        if column == 7:
            return self.document.source_path_for(node)
        return ""

    def flags(self, index):
        flags = super().flags(index)
        if not index.isValid():
            return flags
        node = self.node_at(index)
        if node is not None and node.item.kind == "disk":
            flags |= Qt.ItemFlag.ItemIsDragEnabled
        if index.column() == 7:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid() or index.column() != 7:
            return False
        node = self.node_at(index)
        if node is None:
            return False
        extras = self.document.extras.setdefault(node.index, ItemExtras())
        extras.source_path = str(value)
        self.document.dirty_extended = True
        self.dataChanged.emit(index, index)
        self.document_modified.emit()
        return True

    def sort(self, column: int,
             order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        """Sort loaded sibling lists in place; no proxy model needed."""
        self.layoutAboutToBeChanged.emit()
        descending = order == Qt.SortOrder.DescendingOrder

        units = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2,
                 "GiB": 1024 ** 3, "TiB": 1024 ** 4, "PiB": 1024 ** 5}

        def key(node):
            text = self._display(node, node.item, column)
            if column == 2 and text:
                parts = text.split()
                if len(parts) == 2:
                    try:
                        return (0, float(parts[0].replace(",", ""))
                                * units.get(parts[1], 1))
                    except ValueError:
                        pass
                return (-1, 0)
            if column in (5, 6):  # ISO dates sort lexicographically
                return (1, text)
            return (1, text.lower())

        def visit(node):
            node.children.sort(key=key, reverse=descending)
            self._visible_children(node)
            for child in node.children:
                visit(child)

        for root in self.document.roots:
            visit(root)
        self.layoutChanged.emit()

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if (orientation == Qt.Orientation.Horizontal
                and role == Qt.ItemDataRole.DisplayRole):
            return COLUMNS[section]
        return None

    def mimeTypes(self) -> List[str]:
        return [DISK_MIME] + super().mimeTypes()

    def mimeData(self, indexes) -> QMimeData:
        disks = []
        for index in indexes:
            node = self.node_at(index)
            if node is not None and node.item.kind == "disk" and node not in disks:
                disks.append(node)
        data = QMimeData()
        if not disks:
            return super().mimeData(indexes)
        def all_nodes(node):
            out = [node]
            stack = [node]
            while stack:
                current = stack.pop()
                if not current.loaded:
                    self.document.load_children(current)
                for child in current.children:
                    out.append(child)
                    stack.append(child)
            return out

        payload = {"disks": [
            [_pack(self.document.items[n.index])
             for n in all_nodes(disk)] for disk in disks
        ]}
        blob = json.dumps(payload).encode("utf-8")
        data.setData(DISK_MIME, blob)
        data.setText("\n".join(disk.item.name for disk in disks))
        return data

    def node_at(self, index: QModelIndex) -> Node | None:
        return index.internalPointer() if index.isValid() else None

    def index_for_node(self, node: Node) -> QModelIndex:
        """Build a QModelIndex from a node's parent chain."""
        chain = []
        current = node
        while current is not None:
            chain.append(current)
            current = current.parent
        index = QModelIndex()
        for ancestor in reversed(chain):
            index = self.index(ancestor.row, 0, index)
        return index
