"""Platterdex application entry point."""

import sys

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPixmap
from PyQt6.QtWidgets import QApplication, QSplashScreen

from .ui.main_window import MainWindow


def main(argv=None) -> int:
    argv = sys.argv if argv is None else argv
    if QApplication.instance() is None:
        # Keep fractional device pixel ratios instead of rounding to 1x,
        # so icons and the disk-map treemap stay sharp on HiDPI screens.
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(argv)
    pixmap = QPixmap(360, 120)
    pixmap.fill(QColor("#20242b"))
    splash = QSplashScreen(pixmap)
    splash.show()
    splash.showMessage(
        "Platterdex — loading catalog…",
        alignment=Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignCenter,
        color=QColor("white"))
    app.processEvents()
    window = MainWindow(argv[1] if len(argv) > 1 else None)
    window.show()
    splash.finish(window)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
