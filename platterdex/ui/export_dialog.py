"""Text export and catalog printing dialog."""

from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QVBoxLayout,
)

from ..export.print import to_pdf
from ..export.text import COLUMNS, export_text, to_csv, to_json, to_xml
from ..model.catalog import CatalogDocument, Node
from ..model.search import scope_nodes
from ..prefs import Preferences
from .find_dialog import SCOPES
from PyQt6.QtCore import Qt


class ExportDialog(QDialog):
    def __init__(self, document: CatalogDocument, selected,
                 preferences: Preferences, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Export")
        self.document = document
        self.selected = selected
        self.preferences = preferences

        self.scope = QComboBox(self)
        for key, label in SCOPES:
            self.scope.addItem(label, key)
        self.format = QComboBox(self)
        self.format.addItems(("Text", "CSV", "XML", "JSON"))
        self.delimiter = QComboBox(self)
        self.delimiter.addItem("Tab", "\t")
        self.delimiter.addItem("Comma", ",")
        index = self.delimiter.findData(preferences.export_delimiter)
        if index >= 0:
            self.delimiter.setCurrentIndex(index)
        self.header = QCheckBox("Include column headers", self)
        self.header.setChecked(preferences.export_header)
        self.indent = QLineEdit(preferences.export_indent.replace("\t", "\\t"), self)
        self.columns = QListWidget(self)
        for name in COLUMNS:
            item = QListWidgetItem(name, self.columns)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            checked = name in preferences.export_columns
            item.setCheckState(Qt.CheckState.Checked if checked
                               else Qt.CheckState.Unchecked)
        self.preview = QPlainTextEdit(self)
        self.preview.setReadOnly(True)

        buttons = QDialogButtonBox(self)
        for label, handler in (("Refresh", self.refresh),
                               ("Save As…", self.save_as),
                               ("Copy", self.copy),
                               ("Print PDF…", self.print_pdf)):
            buttons.addButton(label, QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(handler)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        form = QFormLayout()
        form.addRow("Scope", self.scope)
        form.addRow("Format", self.format)
        form.addRow("Delimiter", self.delimiter)
        form.addRow(self.header)
        form.addRow("Indent", self.indent)
        form.addRow("Columns", self.columns)
        outer = QVBoxLayout(self)
        outer.addLayout(form)
        outer.addWidget(buttons)
        outer.addWidget(QLabel("Preview"))
        outer.addWidget(self.preview, 1)
        self.refresh()

    def chosen_columns(self):
        return [self.columns.item(i).text()
                for i in range(self.columns.count())
                if self.columns.item(i).checkState() == Qt.CheckState.Checked]

    def nodes(self):
        return scope_nodes(self.document, self.scope.currentData(),
                           self.selected)

    def render(self) -> str:
        nodes = self.nodes()
        columns = self.chosen_columns()
        fmt = self.format.currentText()
        if fmt == "CSV":
            return to_csv(nodes, columns, self.delimiter.currentData(),
                          self.header.isChecked())
        if fmt == "XML":
            return to_xml(nodes, columns)
        if fmt == "JSON":
            return to_json(nodes, columns)
        indent = self.indent.text().replace("\\t", "\t")
        return export_text(nodes, columns, self.delimiter.currentData(),
                           self.header.isChecked(), indent)

    def refresh(self) -> None:
        self.preview.setPlainText(self.render())

    def save_as(self) -> None:
        suffix = {"Text": ".txt", "CSV": ".csv", "XML": ".xml",
                  "JSON": ".json"}[self.format.currentText()]
        path, _ = QFileDialog.getSaveFileName(
            self, "Export catalog", "catalog" + suffix,
            f"{self.format.currentText()} (*{suffix})")
        if path:
            from pathlib import Path
            Path(path).write_text(self.render(), encoding="utf-8")

    def copy(self) -> None:
        QApplication.clipboard().setText(self.render())

    def print_pdf(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Print catalog", "catalog.pdf", "PDF (*.pdf)")
        if path:
            to_pdf(path, self.nodes(), self.chosen_columns())
