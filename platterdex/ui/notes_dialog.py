"""Edit item notes as Markdown and preview them rendered."""

from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from ..notes import html_to_markdown, markdown_to_html
from ..model.catalog import CatalogDocument


class NotesDialog(QDialog):
    """Full-window note editor with rich-text paste and Markdown preview."""

    def __init__(self, document: CatalogDocument, index: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Item notes")
        self.resize(760, 620)
        self.document = document
        self.index = index
        extra = document.extras.get(index)
        self._original = extra.note if extra is not None else ""

        self.editor = QPlainTextEdit(self)
        self.editor.setPlainText(self._original)
        self.preview = QTextBrowser(self)
        self.preview.setOpenExternalLinks(True)

        tools = QHBoxLayout()
        self._paste = QPushButton("Paste rich text", self)
        self._paste.clicked.connect(self.paste_rich_text)
        self._import = QPushButton("Import HTML…", self)
        self._import.clicked.connect(self.import_html)
        self._render = QPushButton("Refresh preview", self)
        self._render.clicked.connect(self.render)
        tools.addWidget(self._paste)
        tools.addWidget(self._import)
        tools.addWidget(self._render)
        tools.addStretch(1)

        buttons = QDialogButtonBox(self)
        buttons.addButton(QDialogButtonBox.StandardButton.Ok)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Markdown (links and URLs are preserved)"))
        layout.addLayout(tools)
        layout.addWidget(self.editor, 1)
        layout.addWidget(QLabel("Rendered"))
        layout.addWidget(self.preview, 1)
        layout.addWidget(buttons)
        self.render()

    def markdown(self) -> str:
        return self.editor.toPlainText()

    def render(self) -> None:
        self.preview.setHtml(markdown_to_html(self.markdown()))

    def paste_rich_text(self) -> None:
        data = QApplication.clipboard().mimeData()
        html = data.html()
        if not html:
            QMessageBox.information(self, "Notes", "No rich text on the clipboard")
            return
        self.editor.insertPlainText(html_to_markdown(html))
        self.render()

    def import_html(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import rich text", "", "HTML (*.html *.htm);;All files (*)")
        if not path:
            return
        from pathlib import Path
        html = Path(path).read_text(encoding="utf-8", errors="replace")
        self.editor.setPlainText(html_to_markdown(html))
        self.render()

    def accept(self) -> None:
        from ..indexfmt import ItemExtras

        extra = self.document.extras.get(self.index)
        if extra is None:
            extra = ItemExtras()
            self.document.extras[self.index] = extra
        extra.note = self.markdown()
        self.document.dirty = True
        super().accept()
