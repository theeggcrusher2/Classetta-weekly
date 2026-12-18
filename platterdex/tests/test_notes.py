"""Rich-text notes are stored as Markdown and rendered for display."""

import pytest

from platterdex.notes import html_to_markdown, markdown_to_html, note_summary


def test_rich_text_preserves_links_and_urls():
    html = ('<p>Read <a href="https://example.com/a">the manual</a>.</p>'
            '<p>See https://example.org/b for details.</p>')
    md = html_to_markdown(html)
    assert '[the manual](https://example.com/a)' in md
    assert 'https://example.org/b' in md
    rendered = markdown_to_html(md)
    assert 'href="https://example.com/a"' in rendered
    assert 'https://example.org/b' in rendered


def test_notes_dialog_saves_markdown():
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication
    from disktracker import Item
    from disktracker.disktracker import HEADER_SIZE
    from platterdex.model.catalog import CatalogDocument
    from platterdex.ui.notes_dialog import NotesDialog

    app = QApplication.instance() or QApplication([])
    doc = CatalogDocument.from_scan(
        [Item(kind='disk', name='D', offset=HEADER_SIZE, items=0)])
    dialog = NotesDialog(doc, 0)
    dialog.editor.setPlainText("**bold** [link](https://example.com)")
    dialog.accept()
    assert doc.extras[0].note == "**bold** [link](https://example.com)"
    assert doc.dirty


def test_markdown_round_trip():
    md = "**bold** and [link](https://example.com)\n\n- one\n- two"
    rendered = markdown_to_html(md)
    assert '<strong>bold</strong>' in rendered
    assert '<a href="https://example.com">link</a>' in rendered
    assert note_summary(md, 20).endswith('…')
