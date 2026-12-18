"""Assign a template to selected disks (in-memory only)."""

from typing import List

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QSpinBox,
    QVBoxLayout,
)

from ..labels.store import TemplateStore
from ..model.catalog import CatalogDocument, Node


class AssignLabelDialog(QDialog):
    def __init__(self, document: CatalogDocument, disks: List[Node],
                 store: TemplateStore, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Assign Label Template")
        self.document = document
        self.disks = disks

        self.template = QComboBox(self)
        self.template.addItems(store.names() or ["Untitled"])
        self.copies = QSpinBox(self)
        self.copies.setRange(1, 1000)
        self.copies.setValue(1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Template"))
        layout.addWidget(self.template)
        layout.addWidget(QLabel("Number of copies"))
        layout.addWidget(self.copies)
        layout.addWidget(QLabel("Assignments live in the application; "
                                "this catalog cannot store them."))
        layout.addWidget(buttons)

    def accept(self) -> None:
        name = self.template.currentText()
        for disk in self.disks:
            self.document.assign_label(disk, name, self.copies.value())
        super().accept()
