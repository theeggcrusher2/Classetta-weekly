"""Watched paths trigger auto-updates."""

import pytest

from platterdex.scan.watch import PathWatcher


def test_watcher_detects_file_change(tmp_path):
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])

    folder = tmp_path / "watched"
    folder.mkdir()
    watched = PathWatcher([folder], interval_ms=10)
    seen = []
    watched.changed.connect(seen.append)

    (folder / "new.txt").write_text("hello", encoding="utf-8")
    watched.check()
    assert seen == [str(folder)]
    watched.check()
    assert len(seen) == 1  # no repeat without a change
    watched.stop()
