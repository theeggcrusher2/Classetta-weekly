"""
macrt.ui.tree_filer - The PlatterDex file manager as a Filer window.

With ``--tree`` the Display opens this instead of the classic Filer
window: the whole Platterdex main window — tree view, column view, and
the sidebar docks (Item information, Notes, Disk Usage) — over the same
live volume, host folder or archive the Filer window would browse.

Platterdex normally browses a Disk Tracker catalog file. Here the
catalog is built in memory from the live volume (one disk record, its
files and folders beneath in pre-order, as ``macrt.save_dtc`` saves
them), and every node keeps the ``MacFile`` it came from. Opening an
item therefore still goes through the classic Filer's opening logic —
aliases, containers, disk images, archives, launching in the guest —
by way of a hidden delegate FilerWindow over the same folder, never
through the host's own file association. Catalog commands that would
write the synthetic catalog back (Save, Revert, scan/update, trash)
are disabled: there is no catalog file to write, and the volume is
view-only, as in the Filer window.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox, QWidget

from platterdex.ui.main_window import MainWindow

from ..macfile import ArchiveFolder, HostFolder, MacFile, archive_kind, list_folder
from ..toolbox.types import Point
from ..util import member_segments
from .busy import run_busy
from .filer import FOLDER, FilerOptions, FilerWindow

if TYPE_CHECKING:
    from .display import Display

__all__ = ["TreeFilerWindow", "volume_items"]


def _size(f: MacFile) -> int:
    try:
        data, rsrc = f.sizes()
        return data + rsrc
    except Exception:
        return 0


def _item(kind: str, f: MacFile | None, name: str, depth: int, size: int,
          items: int = 0, descendants: int = 0):
    from disktracker.disktracker import Item

    return Item(kind=kind, name=name, depth=depth, size=size,
                type=f.type if f else b"fldr",
                creator=f.creator if f else b"MACS",
                items=items, descendants=descendants,
                created=f.crdate if f else 0,
                modified=f.mddate if f else 0,
                finder_flags=f.flags if f else 0)


def _walk(volume, path: tuple[str, ...], depth: int):
    """One folder as (rows, file bytes below, direct children), rows in
    pre-order: a folder's row, then its contents beneath it."""
    rows, total, direct = [], 0, 0
    entries = list_folder(volume, path)
    entries.sort(key=lambda f: (f.type != FOLDER, f.name.lower()))
    for f in entries:
        direct += 1
        if f.type == FOLDER:
            kids, subtotal, subdirect = _walk(volume, path + (f.name,), depth + 1)
            rows.append((_item("folder", f, f.name, depth, subtotal,
                               items=subdirect, descendants=len(kids)), f))
            rows.extend(kids)
            total += subtotal
        else:
            size = _size(f)
            rows.append((_item("file", f, f.name, depth, size), f))
            total += size
    return rows, total, direct


def _walk_archive(volume: ArchiveFolder):
    """An archive's flat member list as a folder tree, the way the
    Filer window groups members by the folders in their names.
    Folder rows are synthetic (no MacFile of their own)."""
    root: dict = {}
    for f in volume.files():
        parts = member_segments(f.name)
        if not parts:
            continue
        node = root
        for part in parts[:-1]:
            child = node.get(part)
            if child is None:
                child = node[part] = {}
            elif not isinstance(child, dict):
                child = node[part] = {part: child}
            node = child
        node[parts[-1]] = f

    rows: list[tuple] = []

    def emit(node: dict, depth: int):
        total, direct = 0, 0
        out: list[tuple] = []
        for key in sorted(node, key=lambda k: (not isinstance(node[k], dict), k.lower())):
            direct += 1
            value = node[key]
            if isinstance(value, dict):
                kids, subtotal, subdirect = emit(value, depth + 1)
                out.append((_item("folder", None, key, depth, subtotal,
                                  items=subdirect, descendants=len(kids)), None))
                out.extend(kids)
                total += subtotal
            else:
                size = _size(value)
                out.append((_item("file", value, key, depth, size), value))
                total += size
        return out, total, direct

    rows, _, _ = emit(root, 1)
    return rows


def volume_items(volume, path: tuple[str, ...] = ()):
    """``(items, files)`` for a whole browsed volume: disktracker Items
    in pre-order (one disk record, then its contents), and the MacFile
    each item index came from (None for a synthetic archive folder and
    for the disk record itself). ``path`` names the folder a Filer
    window would have listed; the tree always holds the whole volume,
    so the caller selects that folder in it instead."""
    from disktracker.disktracker import Item

    if isinstance(volume, HostFolder):
        root = volume.root
        name = root.path.name or "Volume"
    elif isinstance(volume, ArchiveFolder):
        name = volume.name
    else:
        name = getattr(volume, "name", None) or "Volume"
    try:
        rows = run_busy(None, f"Opening {name}",
                        f"“{name}” is being listed now; the Filer stays "
                        "usable while it runs.",
                        lambda: (_walk_archive(volume)
                                 if isinstance(volume, ArchiveFolder)
                                 else _walk(volume, (), 1)[0])) or []
    except Exception:
        rows = []
    created = modified = 0
    if isinstance(volume, HostFolder):
        try:
            st = volume.root.path.stat()
            created = int(st.st_ctime) + 2082844800
            modified = int(st.st_mtime) + 2082844800
        except OSError:
            pass
    else:
        created = getattr(volume, "crdate", 0)
        modified = getattr(volume, "mddate", 0)
    items = [Item(kind="disk", name=name, depth=0, items=len(rows),
                  descendants=len(rows), created=created, modified=modified)]
    files: dict[int, MacFile | None] = {0: None}
    for index, (item, f) in enumerate(rows, start=1):
        item.offset = index * 0x1000
        item.end = item.offset + 1
        items.append(item)
        files[index] = f
    return items, files


class TreeFilerWindow(MainWindow):
    """A Platterdex main window over a live volume. Duck-types the
    parts of FilerWindow the Display and its menus use: volume,
    path, tree, options, selected_item/actions, open/view/trace,
    get_info, display_contents, extract, save_catalog, close."""

    def __init__(self, display: Display,
                 volume, path: tuple[str, ...] = (),
                 options: FilerOptions | None = None,
                 parent: QWidget | None = None):
        self.display = display
        self.volume = volume
        self.path = path
        self.options = options or FilerOptions()
        self._delegate: FilerWindow | None = None
        items, self._files = volume_items(volume, path)
        from platterdex.indexfmt import ItemExtras
        from platterdex.model.catalog import CatalogDocument

        extras = {index: ItemExtras(source_path=f.key)
                  for index, f in self._files.items() if f is not None}
        document = CatalogDocument(items, b"", extras=extras)
        super().__init__(None)
        if parent is not None:
            self.setParent(parent)
            if parent.width() and parent.height():
                self.resize(min(1100, parent.width()), min(700, parent.height()))
        title = path[-1] if path else items[0].name
        self._adopt(document, f"Platterdex — {title}", expand=False)
        self._fork_available = True
        self.setWindowTitle(f"Platterdex — {title}")
        self._tame_catalog_actions()
        self.tree.doubleClicked.connect(self._activate_index)
        self.columns.node_selected.connect(self._activate_node)
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._focus_changed)
        self._select_path(path)

    # -- placing, as _Hosted does for the classic Filer window -------
    def place(self, mac_pt: Point) -> None:
        self._placed_at = self.display.parent_pos(mac_pt)
        if self.pos() != self._placed_at:
            self.move(self._placed_at)

    def mac_origin(self) -> Point:
        return self.display.mac_from_parent_pos(self.pos())

    def _select_path(self, path: tuple[str, ...]) -> None:
        """Select (and expand to) the folder a Filer window would
        have listed, when one is named."""
        node = self._document.roots[0] if self._document.roots else None
        for part in path:
            if node is None:
                return
            node = next((c for c in node.children
                         if c.item.name == part), None)
        if node is not None:
            index = self._model.index_for_node(node)
            self.tree.setCurrentIndex(index)
            self.tree.scrollTo(index)

    def _tame_catalog_actions(self) -> None:
        """No catalog file backs this document, and the volume is
        view-only: turn off every command that writes, scans or
        deletes, keep the browsing, finding and opening ones."""
        for action in (self._save_action, self._save_as_action,
                       self._revert_action, self._new_window_action,
                       self._open_action, self._undo_action,
                       self._cut_action, self._paste_action,
                       self._clear_action, self._trash_action,
                       self._delete_action, self._empty_trash_action,
                       self._new_folder_action, self._hide_action,
                       self._attributes_action, self._label_action,
                       self._assign_action, self._sheet_action,
                       self._update_action, self._serial_action,
                       self._scan_folder_action, self._scan_image_action,
                       self._batch_action, self._expand_action,
                       self._locate_action, self._compare_action,
                       self._show_in_manager_action):
            action.setEnabled(False)

    # -- focus: the Display's front Filer follows the keyboard -------
    def _inside(self, w: QWidget | None) -> bool:
        while w is not None:
            if w is self:
                return True
            w = w.parentWidget()
        return False

    def _focus_changed(self, old, new) -> None:
        if self._inside(new) and not self._inside(old):
            self.display.filer_front(self)
        elif self._inside(old) and not self._inside(new):
            self.display.filer_blurred(self, new)

    def changeEvent(self, event):  # noqa: N802
        if event.type() == QEvent.Type.ActivationChange and self.isWindow():
            if self.isActiveWindow():
                self.display.filer_front(self)
        super().changeEvent(event)

    def closeEvent(self, event):  # noqa: N802
        super().closeEvent(event)
        if not self.display.shutting_down:
            self.display.close_filer(self)
        event.accept()

    # -- selection ---------------------------------------------------
    def _node(self):
        if self.view_stack.currentWidget() is self.columns:
            node = self.columns.current_node()
            if node is not None:
                return node
        return self._model.node_at(self.tree.currentIndex())

    def selected_item(self) -> MacFile | None:
        node = self._node()
        return self._files.get(node.index) if node is not None else None

    def selected_actions(self) -> set[str]:
        node = self._node()
        if node is None:
            return set()
        item = self._files.get(node.index)
        if item is None:
            return {"open"} if node.item.kind == "folder" else set()
        from disktracker.filer_adapter import DiskTrackerVolume
        if isinstance(self.volume, DiskTrackerVolume):
            return {"open", "info"} if item.type == FOLDER else {"info"}
        actions = {"open", "info"}
        try:
            data_len, rsrc_len = item.sizes()
            has_data = item.type != FOLDER and (data_len > 0 or rsrc_len > 0)
        except Exception:
            has_data = item.type != FOLDER
        if has_data:
            actions.add("display_contents")
        return actions

    @property
    def delegate(self) -> FilerWindow:
        """A hidden classic FilerWindow over the same folder, whose
        opening logic (aliases, containers, images, archives,
        launching) the tree window reuses."""
        if self._delegate is None:
            self._delegate = FilerWindow(self.display, self.volume,
                                         self.path, self.options,
                                         parent=self)
        self._delegate.options = self.options
        return self._delegate

    def _activate(self, node, view: bool | None = None,
                  trace: bool | None = None) -> None:
        if node is None:
            return
        item = self._files.get(node.index)
        if item is None or item.type == FOLDER:
            if node.item.kind in ("disk", "folder"):
                self.tree.expand(self._model.index_for_node(node))
            return
        self.delegate._open_item(item, view=view, trace=trace)

    def _activate_index(self, index) -> None:
        self._activate(self._model.node_at(index))

    def _activate_node(self, node) -> None:
        self._activate(node)

    def open_current(self) -> None:
        self._activate(self._node())

    def launch_selected(self) -> None:
        self._activate(self._selected_node())

    def open_selected(self) -> None:
        self._activate(self._node())

    def view_selected(self) -> None:
        self._activate(self._node(), view=True)

    def trace_selected(self) -> None:
        self._activate(self._node(), trace=True)

    def set_memory(self) -> None:
        current = (self.options.memory or 0) // 1024
        k, ok = QInputDialog.getInt(
            self, "Memory", "Memory size in K, in place of what SIZE asks for\n"
            "(0: what the application asks for)", current, 0, 2 ** 24 - 1, 16)
        if ok:
            self.options = replace(self.options, memory=k * 1024 if k else None)

    def get_info(self) -> None:
        """Open a Get Info window for the currently selected item."""
        from .filer import GetInfoWindow

        item = self.selected_item()
        if item is None:
            return
        item = self.delegate._materialised(item)
        if item is None:
            return
        node = self._node()
        win = GetInfoWindow(self.display, item,
                            name=node.item.name if node else item.name)
        self.display.info_windows.append(win)
        self.display.front_aux_window = win
        self.display.place_aux_window(win, self)
        win.show()
        win.raise_()
        win.activateWindow()

    def display_contents(self) -> None:
        """Open a Resource/Content Viewer window for the selected file."""
        from disktracker.filer_adapter import DiskTrackerVolume
        from .filer import ContentViewerWindow

        if isinstance(self.volume, DiskTrackerVolume):
            return
        item = self.selected_item()
        if item is None:
            return
        item = self.delegate._materialised(item)
        if item is None:
            return
        win = ContentViewerWindow(self.display, item)
        self.display.viewer_windows.append(win)
        self.display.front_aux_window = win
        self.display.place_aux_window(win, self)
        win.show()
        win.raise_()
        win.activateWindow()

    def extractable(self) -> bool:
        if isinstance(self.volume, ArchiveFolder):
            return True
        item = self.selected_item()
        return (item is not None and item.type != FOLDER
                and archive_kind(item) == "archive")

    def extract(self) -> None:
        """Extract the archive being browsed (or the selected one)
        into a folder the user picks, as the Filer window does."""
        from ..macfile import extract_archive

        if isinstance(self.volume, ArchiveFolder):
            raw, stem = self.volume.raw, self.volume.name
            title = (f"Extract all of {stem} (the whole archive, "
                     f"not just the folder in view) to…" if self.path
                     else f"Extract {stem} to…")
        else:
            item = self.selected_item()
            if item is None or item.type == FOLDER or archive_kind(item) != "archive":
                return
            item = self.delegate._materialised(item)
            if item is None:
                return
            raw, stem = item.data, item.name
            title = f"Extract {stem} to…"
        dest = QFileDialog.getExistingDirectory(self, title)
        if not dest:
            return
        try:
            written = run_busy(self, f"Extracting {stem}",
                               f"“{stem}” is extracting now; the Filer stays "
                               "usable while it runs.",
                               lambda: extract_archive(raw, dest))
        except ValueError as e:
            self.statusBar().showMessage(f"macrt: {e}")
            return
        if written is None:
            return
        self.display.show_alert(QMessageBox.Icon.Information, "Extract",
                                f"Extracted {len(written)} file(s) to {dest}")

    def savable(self) -> bool:
        """Save Catalog works on what can be browsed — volumes, host
        folders, encoded containers — as in the Filer window."""
        from ..save_dtc import savable

        return savable(self.volume)

    def save_catalog(self) -> None:
        """Write what the window browses to a Disk Tracker 2 catalog."""
        from ..save_dtc import build_catalog, default_save_name

        path, _ = QFileDialog.getSaveFileName(
            self, "Save Disk Tracker 2 catalog", default_save_name(self.volume),
            "Disk Tracker catalogs (*.dtc)")
        if not path:
            return
        try:
            data = run_busy(self, f"Saving {self.windowTitle()}",
                            f"“{self.windowTitle()}” is being written as a Disk Tracker "
                            "catalog; the Filer stays usable while it runs.",
                            lambda: build_catalog(self.volume))
        except Exception as e:
            self.statusBar().showMessage(f"macrt: couldn't save the catalog: {e}")
            return
        if data is None:
            return
        try:
            Path(path).write_bytes(data)
        except OSError as e:
            self.statusBar().showMessage(f"macrt: couldn't write {path}: {e}")
            return
        self.statusBar().showMessage(f"Saved catalog to {path}")
