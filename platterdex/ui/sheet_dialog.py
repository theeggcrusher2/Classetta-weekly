"""Sheet layout editor, PDF and JSON export dialog."""

import json
from pathlib import Path
from typing import List

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QSpinBox,
    QScrollArea,
    QVBoxLayout,
)

from ..labels.fields import values_for
from ..labels.print import to_pdf
from ..labels.sheet import SheetLayout
from ..labels.store import TemplateStore
from ..model.catalog import Node


class _Number(QSpinBox):
    def __init__(self, value: float, maximum: int = 1000, parent=None,
                 minimum: int = 0):
        super().__init__(parent)
        self.setRange(minimum, maximum)
        self.setValue(int(value))


class SheetDialog(QDialog):
    def __init__(self, disks: List[Node], store: TemplateStore, parent=None,
                 *, start_cell: int = 0, x_offset_mm: float = 0.0,
                 y_offset_mm: float = 0.0):
        super().__init__(parent)
        self.setWindowTitle("Label Sheet")
        self.disks = disks
        self.store = store

        self.template = QComboBox(self)
        self.template.addItems(store.names() or ["Untitled"])
        self._spins = {}
        layout = QFormLayout()
        layout.addRow("Template", self.template)
        fields = (
            ("columns", 3, 20, 0), ("rows", 7, 50, 0),
            ("start_cell", start_cell, 1000, 0),
            ("margin_x_mm", 10, 200, 0), ("margin_y_mm", 10, 300, 0),
            ("gap_x_mm", 0, 100, 0), ("gap_y_mm", 0, 100, 0),
            ("x_offset_mm", x_offset_mm, 100, -100),
            ("y_offset_mm", y_offset_mm, 100, -100),
        )
        for name, value, maximum, minimum in fields:
            spin = _Number(value, maximum, self, minimum)
            self._spins[name] = spin
            layout.addRow(name, spin)

        self._message = QLabel(self)
        buttons = QDialogButtonBox(self)
        export = buttons.addButton("Export PDF…", QDialogButtonBox.ButtonRole.ActionRole)
        export.clicked.connect(self.export_pdf)
        self._export_json = buttons.addButton(
            "Export JSON…", QDialogButtonBox.ButtonRole.ActionRole)
        self._export_json.clicked.connect(self.export_json)
        self._preview = buttons.addButton(
            "Preview…", QDialogButtonBox.ButtonRole.ActionRole)
        self._preview.clicked.connect(self.show_preview)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        outer = QVBoxLayout(self)
        outer.addLayout(layout)
        outer.addWidget(buttons)
        outer.addWidget(self._message)

    def _unique_disks(self):
        """Copy counts repeat labels; file lists should not repeat rows."""
        return list({id(node): node for node in self.disks}.values())

    def sheet_layout(self) -> SheetLayout:
        return SheetLayout(**{name: spin.value()
                              for name, spin in self._spins.items()})

    def show_preview(self) -> None:
        from PyQt6.QtGui import QPixmap
        from ..labels.preview import first_page_image
        from ..labels.template import LabelTemplate

        template_path = next((p for p in self.store.paths()
                              if LabelTemplate.load(p).name == self.template.currentText()),
                             None)
        template = (LabelTemplate.load(template_path) if template_path
                    else LabelTemplate(self.template.currentText()))
        values = [values_for(node) for node in self.disks]
        image = first_page_image(self.sheet_layout(), template, values, self._unique_disks())
        dialog = QDialog(self)
        dialog.setWindowTitle("Label sheet preview")
        label = QLabel(dialog)
        label.setPixmap(QPixmap.fromImage(image))
        area = QScrollArea(dialog)
        area.setWidget(label)
        area.setWidgetResizable(True)
        dialog.resize(700, 900)
        dialog.exec()

    def export_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export label sheet JSON", "labels.json", "JSON (*.json)")
        if not path:
            return
        data = {
            "template": self.template.currentText(),
            "layout": {name: spin.value() for name, spin in self._spins.items()},
            "disks": [
                {"name": node.item.name, "fields": values_for(node)}
                for node in self.disks
            ],
        }
        Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                              encoding="utf-8")
        self._message.setText(f"Wrote {path}")

    def export_pdf(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export label sheet PDF", "labels.pdf", "PDF (*.pdf)")
        if not path:
            return
        from ..labels.template import LabelTemplate

        layout = self.sheet_layout()
        # A template name with no saved file falls back to an empty one
        # so the dialog still produces a usable sheet.
        template_path = next((p for p in self.store.paths()
                              if LabelTemplate.load(p).name == self.template.currentText()),
                             None)
        template = (LabelTemplate.load(template_path) if template_path
                    else LabelTemplate(self.template.currentText()))
        values = [values_for(node) for node in self.disks]
        to_pdf(path, layout, template, values, self._unique_disks())
        self._message.setText(f"Wrote {path}")
