"""Report from a scan-versus-catalog reconciliation."""

from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QPlainTextEdit,
    QVBoxLayout,
)

from ..scan.update import Change


class UpdateReportDialog(QDialog):
    def __init__(self, changes, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Update Report")
        counts = {}
        for change in changes:
            counts[change.kind] = counts.get(change.kind, 0) + 1
        lines = [f"{kind}: {count}" for kind, count in sorted(counts.items())]
        if not lines:
            lines = ["No changes"]
        lines.append("")
        for change in changes:
            lines.append(f"{change.kind}: {change.path}")
        text = QPlainTextEdit("\n".join(lines), self)
        text.setReadOnly(True)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply
            | QDialogButtonBox.StandardButton.Close, self)
        self._apply = buttons.button(QDialogButtonBox.StandardButton.Apply)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(text, 1)
        layout.addWidget(buttons)
