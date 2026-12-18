"""The PlatterDex tree window a disk opens in with --tree, instead of
a classic Filer window."""

import sys

import pytest

from macrt.demo import parse_args
from macrt.macfile import ArchiveFolder, MacFile
from macrt.ui.filer import FilerWindow
from macrt.ui.tree_filer import TreeFilerWindow, volume_items
from test_filer import _volume


def _node(win, name):
    stack = list(win._document.roots)
    while stack:
        node = stack.pop(0)
        if node.item.name == name:
            return node
        stack.extend(node.children)
    raise AssertionError(name)


def _select(win, name):
    win.tree.setCurrentIndex(win._model.index_for_node(_node(win, name)))


def test_tree_flag_parses():
    assert parse_args(["Disk.dsk", "--tree"]).tree is True
    assert parse_args(["Disk.dsk"]).tree is False


def test_the_tree_window_replaces_the_filer_window(harness):
    h = harness(disks=[_volume()], tree=True)
    win = h.d.open_filer(h.d.config.disks[0])
    h.settle()
    assert isinstance(win, TreeFilerWindow)
    assert win in h.d.filer_windows
    assert win.isVisible()
    roots = win._document.roots
    assert [n.item.name for n in roots] == ["Browse"]
    assert [c.item.name for c in roots[0].children] == ["Games", "Letter", "Widget"]
    assert [c.item.name for c in _node(win, "Games").children] == ["Game"]
    assert {f.name for f in win._files.values() if f} == {"Games", "Game", "Letter", "Widget"}


def test_tree_and_column_views_and_the_sidebar_docks(harness):
    h = harness(disks=[_volume()], tree=True)
    win = h.d.open_filer(h.d.config.disks[0])
    h.settle()
    assert win.view_stack.currentWidget() is win.tree
    assert win.info_dock.isVisible()
    assert win.notes_dock.isVisible()
    _select(win, "Games")
    win.show_column_view()
    h.settle()
    assert win.view_stack.currentWidget() is win.columns
    assert win.columns.current_node() is _node(win, "Games")
    win.show_tree_view()
    assert win.view_stack.currentWidget() is win.tree
    win.toggle_disk_map(True)
    assert win.disk_dock.isVisible()


def test_opening_an_item_goes_through_the_filer(harness, monkeypatch):
    h = harness(disks=[_volume()], tree=True)
    win = h.d.open_filer(h.d.config.disks[0])
    h.settle()
    opened = []
    monkeypatch.setattr(FilerWindow, "_open_item",
                        lambda self, f, view=None, trace=None:
                        opened.append((f.name, view, trace)))
    _select(win, "Widget")
    win.open_selected()
    assert opened == [("Widget", None, None)]
    assert win.selected_item().name == "Widget"
    assert "open" in win.selected_actions()


def test_opening_a_folder_expands_it_instead(harness, monkeypatch):
    h = harness(disks=[_volume()], tree=True)
    win = h.d.open_filer(h.d.config.disks[0])
    h.settle()
    opened = []
    monkeypatch.setattr(FilerWindow, "_open_item",
                        lambda self, f, view=None, trace=None: opened.append(f.name))
    node = _node(win, "Games")
    win._activate(node)
    assert opened == []
    assert win.tree.isExpanded(win._model.index_for_node(node))


def test_a_folder_window_selects_its_folder_in_the_tree(harness):
    h = harness(disks=[_volume()], tree=True)
    volume = h.d.config.disks[0]
    h.d.open_filer(volume)
    win = h.d.open_filer(volume, ("Games",))
    h.settle()
    assert win.volume is volume and win.path == ("Games",)
    assert win._node().item.name == "Games"


def test_catalog_writing_actions_are_off_but_launching_is_on(harness):
    h = harness(disks=[_volume()], tree=True)
    win = h.d.open_filer(h.d.config.disks[0])
    h.settle()
    assert not win._save_action.isEnabled()
    assert not win._revert_action.isEnabled()
    assert not win._trash_action.isEnabled()
    assert win._launch_action.isEnabled()
    assert win.savable()          # the Filer menu's Save Catalog… still works


def test_the_filer_menus_answer_for_a_tree_window(harness):
    h = harness(disks=[_volume()], tree=True)
    win = h.d.open_filer(h.d.config.disks[0])
    h.settle()
    menus = h.d.filer_menus.bar_menus()          # must not raise
    file_menu = next(m for m in menus if m.title == "File")
    assert file_menu.items[0].enabled is False   # Open: nothing selected yet
    _select(win, "Widget")
    h.settle()
    menus = h.d.filer_menus.bar_menus()
    file_menu = next(m for m in menus if m.title == "File")
    assert file_menu.items[0].enabled is True


def test_closing_a_tree_window_unregisters_it(harness):
    h = harness(disks=[_volume()], tree=True)
    volume = h.d.config.disks[0]
    win = h.d.open_filer(volume)
    child = h.d.open_filer(volume, ("Games",))
    h.settle()
    child.close()
    h.wait_until(lambda: child not in h.d.filer_windows,
                 what="the tree window to close")
    assert win in h.d.filer_windows
    assert not h.d.shutting_down


def test_archive_members_form_a_tree():
    entries = [MacFile("Docs/Letter.txt", data=b"hi", type=b"TEXT", creator=b"ttxt"),
               MacFile("Widget", data=b"", type=b"APPL", creator=b"TEST")]
    items, files = volume_items(ArchiveFolder(entries, "Packed.sit", b""))
    assert [(i.kind, i.name, i.depth) for i in items] == [
        ("disk", "Packed.sit", 0),
        ("folder", "Docs", 1),
        ("file", "Letter.txt", 2),
        ("file", "Widget", 1),
    ]
    assert files[1] is None                    # the synthetic folder
    assert files[2].name == "Docs/Letter.txt"


def test_tree_falls_back_to_a_filer_window_without_platterdex(harness, monkeypatch):
    # The installed `macrt` command runs from any directory: if the
    # platterdex package cannot be imported there, --tree must degrade
    # to a classic Filer window, not crash the Display.
    monkeypatch.setitem(sys.modules, "macrt.ui.tree_filer", None)
    h = harness(disks=[_volume()], tree=True)
    win = h.d.open_filer(h.d.config.disks[0])
    h.settle()
    assert type(win) is FilerWindow


def test_without_tree_the_classic_filer_window_opens(harness):
    h = harness(disks=[_volume()])
    win = h.d.open_filer(h.d.config.disks[0])
    h.settle()
    assert type(win) is FilerWindow
