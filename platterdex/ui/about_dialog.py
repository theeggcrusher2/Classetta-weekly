"""About window showing the Platterdex logo and document icons."""

from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
)

from .. import __version__
from ..icons import icon_path


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("About Platterdex")
        self.setWindowIcon(self._icon("app"))

        logo = QLabel(self)
        logo.setPixmap(QPixmap(str(icon_path("app"))).scaledToWidth(96))
        logo.setToolTip("Platterdex — an index of disk platters")

        title = QLabel(f"<h2>Platterdex {__version__}</h2>")
        text = QLabel(
            "Inspired by DiskTracker 2.4.7.<br>"
            "Built on this project's <code>disktracker.py</code> library.")
        text.setWordWrap(True)

        formats = QHBoxLayout()
        for name, caption in (("dt1", "DT1 catalog"), ("dt2", "DT2 catalog")):
            cell = QVBoxLayout()
            image = QLabel(self)
            image.setPixmap(QPixmap(str(icon_path(name))).scaledToWidth(48))
            cell.addWidget(image)
            cell.addWidget(QLabel(caption))
            formats.addLayout(cell)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        header.addWidget(logo)
        header.addWidget(text)
        layout.addLayout(header)
        layout.addWidget(title)
        layout.addLayout(formats)
        layout.addWidget(buttons)

    @staticmethod
    def _icon(name):
        from ..icons import qt_icon
        return qt_icon(name)
