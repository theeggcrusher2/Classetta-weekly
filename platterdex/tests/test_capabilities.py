"""Features are discoverable without GUI interaction."""

import pytest

from platterdex.capabilities import inventory


def test_inventory_lists_every_surface():
    data = inventory()
    assert {"ui_actions", "search_fields", "search_operators",
            "search_scopes", "export_formats", "catalog_formats",
            "model_api", "filter_expression"} <= data.keys()
    assert set(data["filter_expression"]["groups"]) == {"and", "or", "xor"}
    assert "contains" in data["search_operators"]
    assert "all" in data["search_scopes"]
    assert "json" in data["export_formats"]
    assert "json" in data["duplicate_export_formats"]
    assert "json" in data["label_export_formats"]


def test_primary_modifier_follows_platform(monkeypatch):
    from platterdex.ui.main_window import resolve_shortcut

    monkeypatch.setattr("sys.platform", "darwin")
    assert resolve_shortcut("Primary+S") == "Meta+S"
    monkeypatch.setattr("sys.platform", "linux")
    assert resolve_shortcut("Primary+S") == "Ctrl+S"
    monkeypatch.setattr("sys.platform", "win32")
    assert resolve_shortcut("Primary+S") == "Ctrl+S"
    data = inventory()
    assert data["default_primary_modifier"] == "Ctrl"
    assert data["platform_primary_modifiers"] == {"darwin": "Meta"}


def test_actions_have_stable_object_names():
    pytest.importorskip("PyQt6")
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QApplication
    from platterdex.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    data = inventory()
    for name in data["ui_actions"].values():
        action = window.findChild(QAction, name)
        assert action is not None, name
    for widget in (window.tree, window.columns, window.info,
                   window.notes_browser, window.disk_map, window._breadcrumb):
        assert widget.accessibleName(), type(widget).__name__
    for name, sequence in data["keyboard_shortcuts"].items():
        action = window.findChild(QAction, name)
        assert action is not None, name
        assert action.shortcut().toString() == sequence, name
    window.close()
