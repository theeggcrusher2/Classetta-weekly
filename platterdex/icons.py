"""Paths to the bundled launch and document icons."""

from pathlib import Path

from PIL import Image

ICONS = Path(__file__).resolve().parent / "resources" / "icons"


def icon_path(name: str) -> Path:
    """PNG path for 'app', 'dt1' or 'dt2'."""
    if name not in ("app", "dt1", "dt2", "floppy", "cd", "hd", "folder"):
        raise ValueError(f"unknown icon {name!r}")
    path = ICONS / f"{name}.png"
    if not path.exists():
        raise FileNotFoundError(path)
    return path


def qt_icon(name: str):
    """QIcon for a bundled icon; callers need a QApplication."""
    img = Image.open(ICONS / f"{name}.png").convert("RGBA")
    img = img.resize((32, 32), Image.Resampling.LANCZOS)
    from PyQt6.QtGui import QIcon, QImage, QPixmap

    qimg = QImage(img.tobytes(), img.size[0], img.size[1], QImage.Format.Format_RGBA8888)
    pixmap = QPixmap.fromImage(qimg)
    return QIcon(pixmap)