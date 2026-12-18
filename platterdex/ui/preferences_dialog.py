"""Preferences editor."""

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QVBoxLayout,
)

from ..prefs import Preferences


class PreferencesDialog(QDialog):
    def __init__(self, preferences: Preferences, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Preferences")
        self.preferences = preferences

        self.delimiter = QComboBox(self)
        self.delimiter.addItem("Tab", "\t")
        self.delimiter.addItem("Comma", ",")
        index = self.delimiter.findData(preferences.export_delimiter)
        if index >= 0:
            self.delimiter.setCurrentIndex(index)
        self.header = QCheckBox("Include column headers", self)
        self.header.setChecked(preferences.export_header)
        self.read_only = QCheckBox("Open catalogs read-only", self)
        self.read_only.setChecked(preferences.read_only_open)
        self.hidden = QCheckBox("Show hidden items", self)
        self.hidden.setChecked(preferences.show_hidden)
        self.auto_scan = QCheckBox("Enable auto-scanner", self)
        self.auto_scan.setChecked(preferences.scan.auto_scan_enabled)
        self.watched_paths = QLineEdit(
            ", ".join(preferences.scan.watched_paths), self)
        self.watched_paths.setPlaceholderText("Comma-separated folders to watch")
        self.id_files = QCheckBox("Create ID files when scanning", self)
        self.id_files.setChecked(preferences.scan.create_id_files)
        self.recursive = QCheckBox("Recurse into images and archives", self)
        self.recursive.setChecked(preferences.scan.recursive_scanning)
        self.capture_bndl = QCheckBox("Capture BNDL icons and associations", self)
        self.capture_bndl.setChecked(preferences.scan.capture_bndl)

        layout = QFormLayout()
        layout.addRow("Export delimiter", self.delimiter)
        layout.addRow(self.header)
        layout.addRow(self.read_only)
        layout.addRow(self.hidden)
        layout.addRow(self.auto_scan)
        layout.addRow("Watched paths", self.watched_paths)
        layout.addRow(self.id_files)
        layout.addRow(self.recursive)
        layout.addRow(self.capture_bndl)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer = QVBoxLayout(self)
        outer.addLayout(layout)
        outer.addWidget(buttons)

    def accept(self) -> None:
        self.preferences.export_delimiter = self.delimiter.currentData()
        self.preferences.export_header = self.header.isChecked()
        self.preferences.read_only_open = self.read_only.isChecked()
        self.preferences.show_hidden = self.hidden.isChecked()
        self.preferences.scan.auto_scan_enabled = self.auto_scan.isChecked()
        self.preferences.scan.watched_paths = [
            path.strip() for path in self.watched_paths.text().split(",")
            if path.strip()
        ]
        self.preferences.scan.create_id_files = self.id_files.isChecked()
        self.preferences.scan.recursive_scanning = self.recursive.isChecked()
        self.preferences.scan.capture_bndl = self.capture_bndl.isChecked()
        self.preferences.save()
        super().accept()
