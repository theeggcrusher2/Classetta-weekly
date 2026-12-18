"""Notes: rich text in, Markdown stored, rendered Markdown out."""

import html2text
import markdown


def html_to_markdown(source: str) -> str:
    """Convert pasted rich text (HTML) to Markdown, keeping links."""
    converter = html2text.HTML2Text()
    converter.body_width = 0          # keep long URLs intact
    converter.ignore_images = False
    converter.ignore_links = False
    return converter.handle(source or "").strip()


def markdown_to_html(source: str) -> str:
    """Render stored Markdown to HTML for display."""
    return markdown.markdown(source or "", extensions=["extra", "sane_lists"])


def note_summary(source: str, limit: int = 120) -> str:
    """One-line plain-ish summary of a note for compact panes."""
    text = source.replace("\n", " ").strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"
