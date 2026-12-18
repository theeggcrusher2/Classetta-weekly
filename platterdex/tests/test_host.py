"""Host file-manager and launcher integration."""

import sys

import pytest

from platterdex import host


def _stub_popen(monkeypatch):
    calls = []
    monkeypatch.setattr(host.subprocess, "Popen",
                        lambda *a, **k: calls.append((a, k)) or object())
    return calls


def test_show_in_file_manager_uses_platform_command(tmp_path, monkeypatch):
    path = tmp_path / "index.dtx"
    path.write_bytes(b"x")
    calls = _stub_popen(monkeypatch)

    monkeypatch.setattr(sys, "platform", "darwin")
    assert host.show_in_file_manager(path)
    assert calls[-1][0][0] == ["open", "-R", str(path)]

    monkeypatch.setattr(sys, "platform", "win32")
    assert host.show_in_file_manager(path)
    assert calls[-1][0][0][0] == "explorer"

    monkeypatch.setattr(sys, "platform", "linux")
    assert host.show_in_file_manager(path)
    assert calls[-1][0][0][0] == "xdg-open"


def test_launch_classic_artifact_uses_macrt(tmp_path, monkeypatch):
    artifact = tmp_path / "game.bin"
    artifact.write_bytes(b"x")
    calls = _stub_popen(monkeypatch)
    assert host.launch(artifact)
    assert calls[-1][0][0][1:] == ["-m", "macrt", str(artifact)]


def test_launch_missing_file_is_refused(tmp_path):
    assert host.launch(tmp_path / "missing.bin") is False


def test_print_support_is_available():
    pytest.importorskip("PyQt6")
    from PyQt6.QtPrintSupport import QPrinter
    from platterdex.ui.print_support import page_setup, print_catalog

    assert QPrinter is not None
    assert callable(page_setup) and callable(print_catalog)
