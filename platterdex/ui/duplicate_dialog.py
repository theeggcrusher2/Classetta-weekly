"""Duplicate report dialog with selectable criteria."""

from typing import List

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..model.catalog import CatalogDocument, Node
from ..model.duplicates import AVAILABLE_CRITERIA, export_duplicates, find_duplicates
from .find_dialog import SCOPES


class DuplicateDialog(QDialog):
    node_selected = pyqtSignal(object)

    def __init__(self, document: CatalogDocument, selected: List[Node],
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("Find Duplicates")
        self.document = document
        self.selected = selected
        self.groups = []

        self.criteria_list = QListWidget(self)
        for name in AVAILABLE_CRITERIA:
            item = QListWidgetItem(name, self.criteria_list)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            checked = name in ("name", "size")
            item.setCheckState(Qt.CheckState.Checked if checked
                               else Qt.CheckState.Unchecked)

        self._scope = QComboBox(self)
        for key, label in SCOPES:
            self._scope.addItem(label, key)
        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels(["Item", "Disk", "Size"])
        self.tree.itemDoubleClicked.connect(self._activate)
        self._message = QLabel(self)

        buttons = QDialogButtonBox(self)
        find_button = buttons.addButton("Find", QDialogButtonBox.ButtonRole.ActionRole)
        find_button.clicked.connect(self.run)
        self._export_button = buttons.addButton(
            "Export…", QDialogButtonBox.ButtonRole.ActionRole)
        self._export_button.clicked.connect(self.export)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        self._export_format = QComboBox(self)
        self._export_format.addItems(("CSV", "JSON", "Text"))
        export_row = QHBoxLayout()
        export_row.addWidget(QLabel("Export format"))
        export_row.addWidget(self._export_format)
        export_row.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Match items on"))
        layout.addWidget(self.criteria_list)
        layout.addWidget(QLabel("Search in"))
        layout.addWidget(self._scope)
        layout.addLayout(export_row)
        layout.addWidget(buttons)
        layout.addWidget(self._message)
        layout.addWidget(self.tree, 1)

    def run(self) -> None:
        chosen = [self.criteria_list.item(i).text()
                  for i in range(self.criteria_list.count())
                  if self.criteria_list.item(i).checkState() == Qt.CheckState.Checked]
        if not chosen:
            self._message.setText("Choose at least one criterion")
            return
        self.groups = find_duplicates(
            self.document, chosen, mode=self._scope.currentData(),
            selected=self.selected)
        self.tree.clear()
        for group in self.groups:
            parent = QTreeWidgetItem(self.tree, [group.label, "", ""])
            parent.setData(0, 1, None)
            for node in group.nodes:
                item = node.item
                child = QTreeWidgetItem(parent, [
                    item.name,
                    self._disk_name(node),
                    "" if item.kind == "folder" else f"{item.size:,}",
                ])
                child.setData(0, 1, node)
        self._message.setText(f"{len(self.groups)} duplicate group(s)")

    def export(self) -> None:
        if not self.groups:
            self._message.setText("Run Find before exporting")
            return
        fmt = self._export_format.currentText()
        suffix = {"CSV": ".csv", "JSON": ".json", "Text": ".txt"}[fmt]
        path, _ = QFileDialog.getSaveFileName(
            self, "Export duplicates", "duplicates" + suffix,
            f"{fmt} (*{suffix});;All files (*)")
        if not path:
            return
        export_duplicates(self.groups, path, fmt.lower())
        self._message.setText(f"Exported {len(self.groups)} group(s) to {path}")

    def _disk_name(self, node: Node) -> str:
        parent = node
        while parent.parent is not None:
            parent = parent.parent
        return parent.item.name

    def _activate(self, item: QTreeWidgetItem, _column: int) -> None:
        node = item.data(0, 1)
        if node is not None:
            self.node_selected.emit(node)
