"""Machine-readable inventory of Platterdex features.

Run ``python -m platterdex.capabilities`` to print JSON. An automation
agent can use the listed action names with ``findChild(QAction, name)``
and ``trigger()``, and the listed model APIs without any UI at all.
"""

from __future__ import annotations

import json

from PyQt6.QtGui import QKeySequence

from .model.search import AVAILABLE_FIELDS, UNAVAILABLE_FIELDS
from .ui.find_dialog import OPS, SCOPES
from .ui.main_window import PLATFORM_PRIMARY, SHORTCUTS, resolve_shortcut


def inventory() -> dict:
    """Return every discoverable feature and its programmatic name."""
    return {
        "ui_actions": {
            "open": "open_action",
            "save": "save_action",
            "save_as": "save_as_action",
            "revert": "revert_action",
            "find": "find_action",
            "duplicates": "duplicates_action",
            "serial": "serial_action",
            "update": "update_action",
            "locate": "locate_action",
            "compare": "compare_action",
            "expand": "expand_action",
            "scan_folder": "scan_folder_action",
            "scan_image": "scan_image_action",
            "batch": "batch_action",
            "export": "export_action",
            "undo": "undo_action",
            "cut": "cut_action",
            "copy": "copy_action",
            "paste": "paste_action",
            "clear": "clear_action",
            "select_all": "select_all_action",
            "hide_item": "hide_action",
            "attributes": "attributes_action",
            "finder_label": "label_action",
            "new_folder": "new_folder_action",
            "put_in_trash": "trash_action",
            "delete": "delete_action",
            "empty_trash": "empty_trash_action",
            "preferences": "preferences_action",
            "new_window": "new_window_action",
            "tree_view": "tree_view_action",
            "column_view": "column_view_action",
            "hidden": "hidden_action",
            "info": "info_action",
            "disk_map": "disk_map_action",
            "launch": "launch_action",
            "show_in_file_manager": "show_in_manager_action",
            "page_setup": "page_setup_action",
            "print": "print_action",
            "notes": "notes_action",
            "edit_note": "edit_note_action",
            "notes_window": "notes_window_action",
            "find_using_filter": "find_using_filter_action",
            "auto_filter_options": "auto_filter_options_action",
            "make_filter_from_item": "make_filter_from_item_action",
            "label_list_add": "label_list_add_action",
            "label_list_remove": "label_list_remove_action",
            "show_label_list": "show_label_list_action",
            "select_unlabeled": "select_unlabeled_action",
            "select_obsolete": "select_obsolete_action",
            "start_printing_from": "start_printing_from_action",
            "tweak_position": "tweak_position_action",
        },
        "platform_primary_modifiers": dict(PLATFORM_PRIMARY),
        "default_primary_modifier": "Ctrl",
        "keyboard_shortcuts": {
            name: QKeySequence(resolve_shortcut(sequence)).toString()
            for name, sequence in SHORTCUTS.items()
        },
        "accessibility": {
            "named_widgets": ["tree", "columns", "info", "notes_browser",
                              "disk_map", "breadcrumb"],
            "hidpi": "fractional device pixel ratios preserved",
        },
        "search_fields": sorted(AVAILABLE_FIELDS),
        "unavailable_fields": sorted(UNAVAILABLE_FIELDS),
        "search_operators": list(OPS),
        "search_scopes": [key for key, _ in SCOPES],
        "export_formats": ["text", "csv", "xml", "json"],
        "duplicate_export_formats": ["csv", "json", "text"],
        "label_export_formats": ["pdf", "json"],
        "catalog_formats": [1, 2],
        "auto_scan": {
            "prefs": "Preferences.scan.auto_scan_enabled / watched_paths",
            "watcher": "platterdex.scan.watch.PathWatcher",
            "update": "MainWindow._auto_update_from(path)",
        },
        "extended_format": ".dtx",
        "model_api": [
            "CatalogDocument.load(path)",
            "CatalogDocument.from_scan(items)",
            "document.save(path=None, fmt=None, atomic=False)",
            "document.rebuild_tree()",
            "document.iter_nodes()",
            "search(document, expression, mode, selected)",
            "expression_to_dict(expr) / expression_from_dict(dict)",
            "assign_serials(document, disks=None, start=1)",
            "apply_changes(document, changes)",
            "compare_content(document, root)",
            "expand_archives(document, root)",
        ],
        "filter_expression": {
            "criterion": {"type": "criterion", "field": "name",
                          "op": "contains", "value": "",
                          "case_sensitive": False},
            "groups": ["and", "or", "xor"],
            "saved_in": "Preferences.saved_filters",
        },
    }


def main() -> None:
    print(json.dumps(inventory(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
