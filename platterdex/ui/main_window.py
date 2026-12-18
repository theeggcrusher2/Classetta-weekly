"""Main catalog browser window."""

import os
import shutil
from pathlib import Path

from ..labels.designer import LabelDesigner
from ..labels.store import TemplateStore

from disktracker import Item, write_dtc

from PyQt6.QtCore import QEventLoop, QModelIndex, Qt
import hashlib
import sys
import tempfile

from PyQt6.QtGui import QAction, QFontMetrics, QIcon, QKeySequence, QPixmap
from PyQt6.QtPrintSupport import QPrinter
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDockWidget,
    QFileDialog,
    QProgressDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
    QLabel,
    QPlainTextEdit,
    QTextBrowser,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from disktracker.extdata import has_resource_fork

from ..format import format_size
from ..icons import qt_icon
from ..kinds import kind_for
from ..indexfmt import ExtendedIndex, ItemExtras
from ..model.catalog import CatalogDocument, subtree_size
from ..model.item_model import _unpack
from ..model.item_model import CatalogItemModel
from ..prefs import Preferences
from ..scan.batch import batch_scan
from ..scan.directory import scan_directory
from ..scan.files import scan_files
from ..scan.image import scan_images
from ..scan.identity import nested_candidates
from ..scan.locate import locate_disk
from ..scan.recursive import expand_archives, scan_recursive
from ..scan.worker import ScanWorker
from ..scan.serials import assign_serials
from ..scan.update import apply_changes, reconcile
from ..scan.watch import PathWatcher
from .batch_dialog import BatchScanDialog
from .compare_dialog import CompareDialog
from .duplicate_dialog import DuplicateDialog
from .about_dialog import AboutDialog
from .catalog_tree import CatalogTreeView
from .column_browser import ColumnBrowser
from .disk_map import DiskMapWidget
from .export_dialog import ExportDialog
from .notes_dialog import NotesDialog
from .find_dialog import FindDialog
from .label_dialog import AssignLabelDialog
from .preferences_dialog import PreferencesDialog
from .sheet_dialog import SheetDialog
from .update_dialog import UpdateReportDialog

UNAVAILABLE = ("Disk label", "Label template")

# Shortcuts for every command that can be triggered from the UI. Keeping
# them in one table makes the keyboard model auditable and discoverable.
SHORTCUTS = {
    "open_item_action": "Primary+Return",
    "up_action": "Alt+Up",
    "cut_action": "Primary+X",
    "copy_action": "Primary+C",
    "paste_action": "Primary+V",
    "clear_action": "Delete",
    "select_all_action": "Primary+A",
    "hide_action": "Primary+Alt+H",
    "attributes_action": "Primary+Shift+A",
    "label_action": "Primary+Shift+Y",
    "new_folder_action": "Primary+Shift+N",
    "trash_action": "Primary+Backspace",
    "launch_action": "Primary+Alt+Return",
    "show_in_manager_action": "Primary+Shift+M",
    "page_setup_action": "Primary+Alt+P",
    "print_action": "Primary+P",
    "open_action": "Primary+O",
    "new_window_action": "Primary+N",
    "close_action": "Primary+W",
    "save_action": "Primary+S",
    "save_as_action": "Primary+Shift+S",
    "revert_action": "Primary+Shift+R",
    "undo_action": "Primary+Z",
    "find_action": "Primary+F",
    "find_using_filter_action": "Primary+F",
    "auto_filter_options_action": "Primary+O",
    "make_filter_from_item_action": "Primary+Shift+M",
    "label_list_add_action": "Primary+Shift+L",
    "label_list_remove_action": "Primary+Shift+R",
    "show_label_list_action": "Primary+Y",
    "select_unlabeled_action": "Primary+U",
    "select_obsolete_action": "Primary+W",
    "start_printing_from_action": "Primary+P",
    "tweak_position_action": "Primary+Alt+P",
    "duplicates_action": "Primary+Shift+D",
    "export_action": "Primary+E",
    "preferences_action": "Primary+,",
    "design_action": "Primary+Shift+T",
    "assign_action": "Primary+Shift+L",
    "sheet_action": "Primary+Shift+P",
    "scan_folder_action": "Primary+Shift+F",
    "update_action": "Primary+U",
    "serial_action": "Primary+Alt+S",
    "scan_image_action": "Primary+Shift+I",
    "batch_action": "Primary+Shift+B",
    "expand_action": "Primary+Shift+E",
    "locate_action": "Primary+L",
    "compare_action": "Primary+Shift+C",
    "tree_view_action": "Primary+1",
    "column_view_action": "Primary+2",
    "disk_map_action": "Primary+3",
    "hidden_action": "Primary+Shift+H",
    "info_action": "Primary+I",
    "notes_action": "Primary+Alt+N",
    "edit_note_action": "Primary+Alt+E",
    "notes_window_action": "Primary+Alt+Shift+N",
    "help_action": "F1",
    "quit_action": "Primary+Q",
}


# Apple HIG: the command (⌘) key is the primary modifier on macOS. Every
# other platform (Windows, Linux, ...) uses Control by default. Add new
# exceptions here as they are needed.
PLATFORM_PRIMARY = {
    "darwin": "Meta",
}


def resolve_shortcut(shortcut: str) -> str:
    primary = PLATFORM_PRIMARY.get(sys.platform, "Ctrl")
    return shortcut.replace("Primary", primary)
BACKUP_LIMIT = 20  # on-disk snapshots kept for the Undo command


class MainWindow(QMainWindow):
    _all_windows: list["MainWindow"] = []

    def __init__(self, path: str | Path | None = None):
        super().__init__()
        self.setWindowTitle("Platterdex")
        self.setWindowIcon(qt_icon("app"))
        self.resize(1100, 700)
        self._document: CatalogDocument | None = None
        self._model = CatalogItemModel(CatalogDocument([]))
        self._model.document_modified.connect(self._on_document_modified)
        self._fork_available = False
        self._auto_save = False
        self._batch_dialog = None
        self._windows: list[MainWindow] = []
        MainWindow._all_windows.append(self)

        self.tree = CatalogTreeView(self)
        self.tree.setModel(self._model)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSortingEnabled(True)
        self.tree.setSelectionBehavior(CatalogTreeView.SelectionBehavior.SelectRows)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tree.header().resizeSection(0, self.name_column_width())
        self.tree.selectionModel().currentChanged.connect(self._show_selection)
        self.tree.selectionModel().selectionChanged.connect(self._selection_totals)
        self.tree.disks_dropped.connect(self.import_disks)

        self.columns = ColumnBrowser(self)
        self.columns.node_selected.connect(self._reveal_node)
        self.view_stack = QStackedWidget(self)
        self.view_stack.addWidget(self.tree)
        self.view_stack.addWidget(self.columns)
        self.setCentralWidget(self.view_stack)

        self._open_item_action = QAction("Open", self)
        self._open_item_action.triggered.connect(self.open_current)
        self._up_action = QAction("Up", self)
        self._up_action.triggered.connect(self.go_up)
        self._cut_action = QAction("Cu&t", self)
        self._cut_action.triggered.connect(self.cut_selected)
        self._copy_action = QAction("&Copy", self)
        self._copy_action.triggered.connect(self.copy_selected)
        self._paste_action = QAction("&Paste", self)
        self._paste_action.triggered.connect(self.paste_items)
        self._clear_action = QAction("C&lear", self)
        self._clear_action.triggered.connect(self.clear_selected)
        self._select_all_action = QAction("Select &All", self)
        self._select_all_action.triggered.connect(self.tree.selectAll)
        self._clipboard = []
        self._hide_action = QAction("&Hide/Show Item", self)
        self._hide_action.triggered.connect(self.toggle_hidden_items)
        self._attributes_action = QAction("Set &Attributes…", self)
        self._attributes_action.triggered.connect(self.set_attributes)
        self._label_action = QAction("Finder &Label…", self)
        self._label_action.triggered.connect(self.set_finder_label)
        self._new_folder_action = QAction("&New Folder…", self)
        self._new_folder_action.triggered.connect(self.new_folder)
        self._trash_action = QAction("Put in &Trash", self)
        self._trash_action.triggered.connect(self.clear_selected)
        self._delete_action = QAction("&Delete", self)
        self._delete_action.triggered.connect(self.clear_selected)
        self._empty_trash_action = QAction("&Empty Trash", self)
        self._empty_trash_action.triggered.connect(self.empty_trash)
        self._launch_action = QAction("&Launch", self)
        self._launch_action.triggered.connect(self.launch_selected)
        self._show_in_manager_action = QAction("Show in &File Manager", self)
        self._show_in_manager_action.triggered.connect(self.show_selected_in_manager)
        self._printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        # Label-print position for this window: the first sheet cell to
        # print on and the horizontal/vertical nudge, as set by Start
        # Printing From… and Tweak Position….  The sheet dialog opens
        # with these and its edits come back here.
        self._print_start_cell = 0
        self._print_x_offset_mm = 0.0
        self._print_y_offset_mm = 0.0
        self._page_setup_action = QAction("Page &Setup…", self)
        self._page_setup_action.triggered.connect(self.page_setup)
        self._print_action = QAction("&Print…", self)
        self._print_action.triggered.connect(self.print_catalog)
        self._breadcrumb = QToolButton(self)
        self._breadcrumb.setText("All Disks")
        self._breadcrumb.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        toolbar = QToolBar("Navigation", self)
        toolbar.addAction(self._open_item_action)
        toolbar.addAction(self._up_action)
        toolbar.addWidget(self._breadcrumb)
        self.addToolBar(toolbar)

        self.info = QPlainTextEdit(self)
        self.info.setReadOnly(True)
        self.info_icon = QLabel(self)
        self.info_icon.setFixedSize(32, 32)
        info_widget = QWidget(self)
        info_layout = QHBoxLayout(info_widget)
        info_layout.setContentsMargins(2, 2, 2, 2)
        info_layout.addWidget(self.info_icon, 0, Qt.AlignmentFlag.AlignTop)
        info_layout.addWidget(self.info)
        self.info_dock = QDockWidget("Item information", self)
        self.info_dock.setWidget(info_widget)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.info_dock)

        self.notes_browser = QTextBrowser(self)
        self.notes_browser.setOpenExternalLinks(True)
        self.notes_dock = QDockWidget("Notes (Markdown)", self)
        self.notes_dock.setWidget(self.notes_browser)
        self.notes_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.notes_dock)
        self._notes_windows = []

        self.disk_map = DiskMapWidget(self)
        self.disk_map.node_selected.connect(self._reveal_node)
        self.disk_dock = QDockWidget("Disk Usage", self)
        self.disk_dock.setWidget(self.disk_map)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.disk_dock)
        self.disk_dock.hide()

        self._open_action = QAction("&Open in New Window…", self)
        self._open_action.triggered.connect(self.open_dialog)
        self._new_window_action = QAction("&New Window", self)
        self._new_window_action.triggered.connect(self.new_window)
        self._close_action = QAction("&Close", self)
        self._close_action.triggered.connect(self.close)
        self._save_action = QAction("&Save", self)
        self._save_action.setEnabled(False)
        self._save_action.triggered.connect(self.save)
        self._save_as_action = QAction("Save &As…", self)
        self._save_as_action.setEnabled(False)
        self._save_as_action.triggered.connect(self.save_as)
        self._revert_action = QAction("&Revert", self)
        self._revert_action.setEnabled(False)
        self._revert_action.triggered.connect(self.revert)
        self._undo_action = QAction("&Undo Change", self)
        self._undo_action.setShortcut("Ctrl+Z")
        self._undo_action.setEnabled(False)
        self._undo_action.triggered.connect(self.undo_change)
        self._find_action = QAction("&Find…", self)
        self._find_action.setEnabled(False)
        self._find_action.triggered.connect(self.find)
        self._find_using_filter_action = QAction("Find Using &Filter…", self)
        self._find_using_filter_action.triggered.connect(self.find_using_filter)
        self._auto_filter_options_action = QAction("Auto-Filter Options…", self)
        self._auto_filter_options_action.triggered.connect(self.auto_filter_options)
        self._make_filter_from_item_action = QAction("Make Filter From Item…", self)
        self._make_filter_from_item_action.triggered.connect(self.make_filter_from_item)
        self._label_list_add_action = QAction("Add Label List…", self)
        self._label_list_add_action.triggered.connect(self.add_label_list)
        self._label_list_remove_action = QAction("Remove Label List…", self)
        self._label_list_remove_action.triggered.connect(self.remove_label_list)
        self._show_label_list_action = QAction("Show Label List", self, checkable=True)
        self._show_label_list_action.triggered.connect(self.show_label_list)
        self._select_unlabeled_action = QAction("Select Unlabeled", self)
        self._select_unlabeled_action.triggered.connect(self.select_unlabeled)
        self._select_obsolete_action = QAction("Select Obsolete", self)
        self._select_obsolete_action.triggered.connect(self.select_obsolete)
        self._start_printing_from_action = QAction("Start Printing From…", self)
        self._start_printing_from_action.triggered.connect(self.start_printing_from)
        self._tweak_position_action = QAction("Tweak Position…", self)
        self._tweak_position_action.triggered.connect(self.tweak_position)
        self._duplicates_action = QAction("Find &Duplicates…", self)
        self._duplicates_action.setEnabled(False)
        self._duplicates_action.triggered.connect(self.find_duplicates)
        self._preferences = Preferences.load()
        # Undo snapshots live in a session temp directory and are removed
        # when the application quits; they never linger beside an index.
        self._backup_dir = Path(tempfile.mkdtemp(prefix="platterdex-backups-"))
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._cleanup_backups)
        self._template_store = TemplateStore(
            Path.home() / ".local" / "share" / "platterdex" / "labels")
        self._export_action = QAction("&Export…", self)
        self._export_action.setEnabled(False)
        self._export_action.triggered.connect(self.export_catalog)
        self._preferences_action = QAction("&Preferences…", self)
        self._preferences_action.triggered.connect(self.edit_preferences)
        self._design_action = QAction("Label &Template Editor…", self)
        self._design_action.triggered.connect(self.design_template)
        self._assign_action = QAction("&Assign Template…", self)
        self._assign_action.setEnabled(False)
        self._assign_action.triggered.connect(self.assign_label)
        self._sheet_action = QAction("&Sheet Layout…", self)
        self._sheet_action.setEnabled(False)
        self._sheet_action.triggered.connect(self.sheet_layout)
        self._scan_folder_action = QAction("Scan &Folder…", self)
        self._scan_folder_action.triggered.connect(self.scan_folder)
        self._update_action = QAction("&Update From Folder…", self)
        self._update_action.setEnabled(False)
        self._update_action.triggered.connect(self.update_from_folder)
        self._serial_action = QAction("Assign &Serial Numbers", self)
        self._serial_action.setEnabled(False)
        self._serial_action.triggered.connect(self.assign_serials)
        self._scan_image_action = QAction("Scan &Image…", self)
        self._scan_image_action.triggered.connect(self.scan_image)
        self._batch_action = QAction("Batch &Scan…", self)
        self._batch_action.triggered.connect(self.batch_scan_dialog)
        self._expand_action = QAction("&Expand Archive Items…", self)
        self._expand_action.setEnabled(False)
        self._expand_action.triggered.connect(self.expand_archives)
        self._locate_action = QAction("&Locate Disk…", self)
        self._locate_action.setEnabled(False)
        self._locate_action.triggered.connect(self.locate_disk_dialog)
        self._compare_action = QAction("&Compare Index to Source…", self)
        self._compare_action.setEnabled(False)
        self._compare_action.triggered.connect(self.compare_to_source)
        self._about_action = QAction("&About Platterdex", self)
        self._about_action.triggered.connect(self.show_about)
        self._tree_view_action = QAction("&Tree View", self, checkable=True)
        self._tree_view_action.setChecked(True)
        self._tree_view_action.triggered.connect(self.show_tree_view)
        self._column_view_action = QAction("&Column Browser", self, checkable=True)
        self._column_view_action.triggered.connect(self.show_column_view)
        self._disk_map_action = QAction("&Disk Usage", self, checkable=True)
        self._disk_map_action.triggered.connect(self.toggle_disk_map)
        self._hidden_action = QAction("Show &Hidden Items", self, checkable=True)
        self._hidden_action.triggered.connect(self._model.set_show_hidden)
        self._info_action = QAction("Item &Information", self, checkable=True)
        self._info_action.setChecked(True)
        self._info_action.triggered.connect(self.info_dock.setVisible)
        self.info_dock.visibilityChanged.connect(self._info_action.setChecked)
        self._notes_action = QAction("&Notes", self, checkable=True)
        self._notes_action.setChecked(True)
        self._notes_action.triggered.connect(self.notes_dock.setVisible)
        self.notes_dock.visibilityChanged.connect(self._notes_action.setChecked)
        self._edit_note_action = QAction("Edit &Note…", self)
        self._edit_note_action.triggered.connect(self.edit_note)
        self._notes_window_action = QAction("Notes in &New Window", self)
        self._notes_window_action.triggered.connect(self.open_notes_window)
        self.disk_dock.visibilityChanged.connect(self._disk_map_action.setChecked)
        self._help_action = QAction("&Help", self)
        self._help_action.triggered.connect(self.show_help)
        self._quit_action = QAction("&Quit", self)
        self._quit_action.triggered.connect(self.close)
        menubar = self.menuBar()
        file_menu = menubar.addMenu("&File")
        file_menu.addAction(self._new_window_action)
        file_menu.addAction(self._open_action)
        file_menu.addAction(self._close_action)
        file_menu.addAction(self._save_action)
        file_menu.addAction(self._save_as_action)
        file_menu.addAction(self._revert_action)
        file_menu.addAction(self._export_action)
        file_menu.addAction(self._page_setup_action)
        file_menu.addAction(self._print_action)
        file_menu.addSeparator()
        file_menu.addAction(self._quit_action)
        edit_menu = menubar.addMenu("&Edit")
        edit_menu.addAction(self._undo_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self._cut_action)
        edit_menu.addAction(self._copy_action)
        edit_menu.addAction(self._paste_action)
        edit_menu.addAction(self._clear_action)
        edit_menu.addAction(self._select_all_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self._find_action)
        edit_menu.addAction(self._duplicates_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self._preferences_action)
        search_menu = menubar.addMenu("&Search")
        search_menu.addAction(self._find_using_filter_action)
        search_menu.addAction(self._auto_filter_options_action)
        search_menu.addAction(self._make_filter_from_item_action)
        label_menu = menubar.addMenu("&Label")
        label_menu.addAction(self._assign_action)
        label_menu.addAction(self._design_action)
        label_menu.addAction(self._sheet_action)
        label_menu.addSeparator()
        label_menu.addAction(self._label_list_add_action)
        label_menu.addAction(self._label_list_remove_action)
        label_menu.addAction(self._show_label_list_action)
        label_menu.addSeparator()
        label_menu.addAction(self._select_unlabeled_action)
        label_menu.addAction(self._select_obsolete_action)
        label_menu.addSeparator()
        label_menu.addAction(self._start_printing_from_action)
        label_menu.addAction(self._tweak_position_action)
        item_menu = menubar.addMenu("&Item")
        item_menu.addAction(self._open_item_action)
        item_menu.addAction(self._launch_action)
        item_menu.addAction(self._show_in_manager_action)
        item_menu.addAction(self._edit_note_action)
        item_menu.addSeparator()
        item_menu.addAction(self._hide_action)
        item_menu.addAction(self._attributes_action)
        item_menu.addAction(self._label_action)
        item_menu.addAction(self._new_folder_action)
        item_menu.addAction(self._trash_action)
        item_menu.addAction(self._delete_action)
        item_menu.addAction(self._empty_trash_action)
        view_menu = menubar.addMenu("&View")
        view_menu.addAction(self._tree_view_action)
        view_menu.addAction(self._column_view_action)
        view_menu.addSeparator()
        view_menu.addAction(self._hidden_action)
        view_menu.addAction(self._info_action)
        view_menu.addAction(self._notes_action)
        view_menu.addAction(self._edit_note_action)
        view_menu.addAction(self._notes_window_action)
        view_menu.addAction(self._disk_map_action)
        scan_menu = menubar.addMenu("&Scan")
        scan_menu.addAction(self._scan_folder_action)
        scan_menu.addAction(self._update_action)
        scan_menu.addAction(self._serial_action)
        scan_menu.addSeparator()
        scan_menu.addAction(self._scan_image_action)
        scan_menu.addAction(self._batch_action)
        scan_menu.addAction(self._expand_action)
        scan_menu.addAction(self._locate_action)
        scan_menu.addAction(self._compare_action)
        help_menu = menubar.addMenu("&Help")
        help_menu.addAction(self._help_action)
        help_menu.addAction(self._about_action)

        self._scan_progress = QProgressBar(self)
        self._scan_progress.setRange(0, 0)
        self._scan_progress.setFixedWidth(120)
        self._scan_progress.setVisible(False)
        self._cancel_scans = QPushButton("Cancel Scans", self)
        self._cancel_scans.setVisible(False)
        self._cancel_scans.clicked.connect(self.cancel_all_scans)
        self.statusBar().addPermanentWidget(self._scan_progress)
        self.statusBar().addPermanentWidget(self._cancel_scans)
        self._cancel_requested = False
        self._active_workers = []

        self._name_actions()
        self._describe_widgets()
        self._watcher = None
        self._setup_watcher()
        self.statusBar().showMessage("No catalog open")
        if path is not None:
            self.open(path)

    def _name_actions(self) -> None:
        """Give every QAction a stable objectName for automation.

        Agents can then call ``findChild(QAction, name).trigger()`` without
        locating menus or coordinates.
        """
        for name, value in vars(self).items():
            if isinstance(value, QAction):
                key = name.lstrip('_')
                if not value.objectName():
                    value.setObjectName(key)
                if not value.shortcut() and key in SHORTCUTS:
                    value.setShortcut(QKeySequence(resolve_shortcut(SHORTCUTS[key])))

    def name_column_width(self) -> int:
        """Default Name width: 32 'n' characters plus cell padding."""
        return QFontMetrics(self.font()).horizontalAdvance("n" * 32) + 8

    def open_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open DiskTracker catalog", "",
            "DiskTracker catalogs (*.dtc *.dt1 *.dtx);;All files (*)")
        if path:
            window = MainWindow()
            window.open(path)
            window.show()
            self._windows.append(window)

    def _create_new_index(self, document=None) -> Path | None:
        """Save a new index through Save As and return its path.

        With no document, an empty index is created for a new window.
        Callers with a scan result pass it so only one atomic write is
        needed.
        """
        default = Path.cwd() / "Untitled Index.dtx"
        path, _ = QFileDialog.getSaveFileName(
            self, "Save new index", str(default),
            "Platterdex index (*.dtx);;All files (*)")
        if not path:
            return None
        target = Path(path)
        if target.suffix.lower() != ".dtx":
            target = target.with_suffix(".dtx")
        try:
            (document if document is not None
             else CatalogDocument([])).save(target, atomic=True)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Index not created", str(exc))
            return None
        return target

    def new_window(self) -> None:
        target = self._create_new_index()
        if target is None:
            return
        window = MainWindow()
        window.open(target)
        window.show()
        self._windows.append(window)
        self.statusBar().showMessage(f"Created index {target.name}")

    def closeEvent(self, event) -> None:
        MainWindow._all_windows = [w for w in MainWindow._all_windows
                                   if w is not self]
        for parent in list(MainWindow._all_windows):
            if self in parent._windows:
                parent._windows.remove(self)
        if self._batch_dialog is not None:
            self._batch_dialog.close()
        if self._document is not None:
            self._document.close()
        super().closeEvent(event)

    # -- auto-persisting indexes -------------------------------------------
    def _index_path(self):
        if self._document is None or self._document.path is None:
            return None
        return Path(self._document.path)

    def _backup_path(self, path, number: int) -> Path:
        key = hashlib.sha1(str(Path(path).resolve()).encode("utf-8")).hexdigest()[:16]
        return self._backup_dir / f"{key}.bak{number}"

    def _cleanup_backups(self) -> None:
        if self._backup_dir.exists():
            shutil.rmtree(self._backup_dir, ignore_errors=True)

    def _discard_stale_backups(self, path) -> None:
        """Remove backups left beside an index by older versions."""
        for number in range(1, BACKUP_LIMIT + 1):
            stale = Path(f"{path}.bak{number}")
            if stale.exists():
                stale.unlink()

    def _rotate_backups(self, path) -> None:
        """Keep the last BACKUP_LIMIT versions of an index on disk."""
        for number in range(BACKUP_LIMIT, 1, -1):
            source = self._backup_path(path, number - 1)
            target = self._backup_path(path, number)
            if source.exists():
                if target.exists():
                    target.unlink()
                source.replace(target)
        first = self._backup_path(path, 1)
        if first.exists():
            first.unlink()
        if path.exists():
            # Copy, not rename: the live index must exist until the new
            # one is atomically swapped in.
            shutil.copy2(path, first)

    def _update_undo_action(self) -> None:
        path = self._index_path()
        available = (self._auto_save and path is not None
                     and self._backup_path(path, 1).exists())
        self._undo_action.setEnabled(available)

    def _persist(self, reload: bool = False) -> bool:
        """Write the current document straight to its index file.

        The previous file is rotated into a numbered backup so Undo can
        restore it without holding a second copy of the catalog in memory.
        """
        if not self._auto_save:
            return False
        path = self._index_path()
        if path is None:
            return False
        staging = path.with_name(f".{path.stem}.{os.getpid()}.save{path.suffix}")
        try:
            # Build the new index completely before touching the live file
            # or its backup chain.
            self._document.save(staging, atomic=True)
            self._document.path = path
            self._rotate_backups(path)
            os.replace(staging, path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Index not saved", str(exc))
            return False
        finally:
            if staging.exists():
                staging.unlink()
        self._update_undo_action()
        if reload:
            document = CatalogDocument.load(path)
            title = self.windowTitle()
            self._adopt(document, title, auto_save=True)
        return True

    def _on_document_modified(self) -> None:
        if self._auto_save:
            self._persist()

    def undo_change(self) -> None:
        """Swap the index with its newest backup, then reload from disk."""
        path = self._index_path()
        if path is None:
            return
        first = self._backup_path(path, 1)
        if not first.exists():
            return
        temporary = Path(f"{path}.undo-tmp-{os.getpid()}")
        try:
            # Keep the current state for redo, then swap the backup in
            # atomically. The live index never disappears.
            shutil.copy2(path, temporary)
            os.replace(first, path)
            os.replace(temporary, first)
            document = CatalogDocument.load(path)
            self._adopt(document, self.windowTitle(), auto_save=True)
            self.statusBar().showMessage(f"Undid last change to {path.name}")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Undo failed", str(exc))
        finally:
            if temporary.exists():
                temporary.unlink()

    def revert(self) -> None:
        if self._document is None:
            return
        from disktracker import parse_dtc
        from disktracker.disktracker import scan_records

        if self._revert_path and Path(self._revert_path).exists():
            document = CatalogDocument.load(self._revert_path)
        else:
            raw = self._revert_raw
            records = scan_records(raw)
            document = CatalogDocument(
                None if records else parse_dtc(raw), raw,
                records=records or None)
        self._adopt(document, self.windowTitle())

    def save_as(self) -> None:
        if self._document is None:
            return
        choice, ok = QInputDialog.getItem(
            self, "Save As", "Format:",
            ["Platterdex Extended (.dtx)", "DiskTracker 2 (.dtc)",
             "DiskTracker 1 (.dt1)"], 0, False)
        if not ok:
            return
        version = 1 if choice.startswith("DiskTracker 1") else 2
        suffix = (".dt1" if version == 1 else
                  ".dtx" if choice.startswith("Platterdex") else ".dtc")
        filters = (
            "All index formats (*.dtc *.dt1 *.dtx);;"
            "DiskTracker 2 (*.dtc);;DiskTracker 1 (*.dt1);;"
            "Platterdex extended (*.dtx);;All files (*)")
        path, _ = QFileDialog.getSaveFileName(
            self, "Save catalog", "", filters)
        if not path:
            return
        lowered = path.lower()
        if lowered.endswith(".dt1"):
            version, suffix = 1, ".dt1"
        elif lowered.endswith(".dtx"):
            version, suffix = 2, ".dtx"
        elif lowered.endswith(".dtc"):
            version, suffix = 2, ".dtc"
        elif not lowered.endswith(suffix):
            path += suffix
        target = self._document.save(path, fmt=version)
        doc = self._document
        flavor = ("1.x" if version == 1 else
                  "2.0" if getattr(doc, "legacy_v2", False) else "2.4.7")
        self.statusBar().showMessage(
            f"Saved {target.name} as format {version} ({flavor})")
        self._auto_save = target.suffix.lower() == ".dtx"
        self._save_action.setEnabled(not self._auto_save)
        self._update_undo_action()

    def find(self) -> None:
        if self._document is None:
            return
        selected = [self._model.node_at(i)
                    for i in self.tree.selectionModel().selectedRows()]
        dialog = FindDialog(self._document, [n for n in selected if n], self)
        dialog.node_selected.connect(self._reveal_node)
        dialog.exec()

    def find_duplicates(self) -> None:
        if self._document is None:
            return
        selected = [self._model.node_at(i)
                    for i in self.tree.selectionModel().selectedRows()]
        dialog = DuplicateDialog(self._document, [n for n in selected if n], self)
        dialog.node_selected.connect(self._reveal_node)
        dialog.exec()

    def show_tree_view(self) -> None:
        node = self.columns.current_node()
        self._tree_view_action.setChecked(True)
        self._column_view_action.setChecked(False)
        self.view_stack.setCurrentWidget(self.tree)
        if node is not None:
            self._reveal_node(node)

    def show_column_view(self) -> None:
        node = self._model.node_at(self.tree.currentIndex())
        self._column_view_action.setChecked(True)
        self._tree_view_action.setChecked(False)
        self.view_stack.setCurrentWidget(self.columns)
        if node is not None:
            self.columns.select_node(node)

    def toggle_disk_map(self, checked: bool) -> None:
        self.disk_dock.setVisible(checked)
        if checked:
            half = max(120, self.height() // 2)
            self.resizeDocks([self.info_dock, self.disk_dock],
                             [half, half], Qt.Orientation.Vertical)
            node = self._model.node_at(self.tree.currentIndex())
            self._set_map_disk(node)

    def _set_map_disk(self, node) -> None:
        if node is None:
            return
        while node.parent is not None:
            node = node.parent
        if node.item.kind == "disk":
            self.disk_map.set_disk(node)

    def show_about(self) -> None:
        AboutDialog(self).exec()

    def show_help(self) -> None:
        text = (Path(__file__).resolve().parents[1] / "help" / "index.html")
        QMessageBox.information(
            self, "Platterdex help",
            text.read_text(encoding="utf-8") if text.exists()
            else "See platterdex/help/index.html")

    def export_catalog(self) -> None:
        if self._document is None:
            return
        selected = [self._model.node_at(i)
                    for i in self.tree.selectionModel().selectedRows()]
        ExportDialog(self._document, [n for n in selected if n],
                     self._preferences, self).exec()

    def edit_preferences(self) -> None:
        PreferencesDialog(self._preferences, self).exec()
        self.refresh_preferences()

    def design_template(self) -> None:
        designer = LabelDesigner(store=self._template_store, parent=self)
        designer.setWindowTitle("Platterdex — Label Template Editor")
        designer.show()

    def assign_label(self) -> None:
        if self._document is None:
            return
        nodes = [self._model.node_at(i)
                 for i in self.tree.selectionModel().selectedRows()]
        disks = []
        for node in nodes:
            if node is None:
                continue
            while node.parent is not None:
                node = node.parent
            if node not in disks:
                disks.append(node)
        dialog = AssignLabelDialog(self._document, disks,
                                   self._template_store, self)
        dialog.exec()
        self._persist()

    def sheet_layout(self) -> None:
        if self._document is None:
            return
        dialog = SheetDialog(self._document.label_nodes(),
                             self._template_store, self,
                             start_cell=self._print_start_cell,
                             x_offset_mm=self._print_x_offset_mm,
                             y_offset_mm=self._print_y_offset_mm)
        dialog.exec()
        layout = dialog.sheet_layout()
        self._print_start_cell = layout.start_cell
        self._print_x_offset_mm = layout.x_offset_mm
        self._print_y_offset_mm = layout.y_offset_mm

    def _append_scanned(self, scanned: CatalogDocument,
                        parent_index: int | None = None) -> int:
        """Append a scanned layer to this window's index.

        With ``parent_index``, a nested archive/image layer loses its
        synthetic disk record and its contents become children of that
        file record instead of new roots. Virtual parents are rebuilt
        from the scanned tree so nesting survives every later save.
        """
        document = self._document
        end = max([len(document.raw)]
                  + [i.end for i in document.items if getattr(i, "end", 0)])
        index_map: dict[int, int] = {}       # scanned index -> dest index
        offset_map: dict[int, int] = {}      # scanned offset -> dest index
        for source_index, item in enumerate(scanned.items):
            if parent_index is not None and item.kind == "disk":
                continue                     # the synthetic volume wrapper
            previous = item.offset
            item.offset = end
            item.end = end + len(item.raw)
            end = item.end
            destination = len(document.items)
            index_map[source_index] = destination
            offset_map[previous] = destination
            document.items.extend([item])

        for source_index, value in scanned.extras.items():
            if source_index not in index_map:
                continue
            destination = index_map[source_index]
            if value.parent_offset in offset_map:
                value.parent_offset = document.items[
                    offset_map[value.parent_offset]].offset
            if not value.finder_flags and source_index < len(scanned.items):
                value.finder_flags = getattr(scanned.items[source_index],
                                              "finder_flags", 0)
            document.extras[destination] = value

        scanned_parents = getattr(scanned, "_parents", [])
        for source_index, destination in index_map.items():
            parent = -1
            if source_index < len(scanned_parents):
                scanned_parent = scanned_parents[source_index]
                if scanned_parent in index_map:
                    parent = index_map[scanned_parent]
            if parent < 0 and parent_index is not None:
                parent = parent_index
            if parent >= 0:
                document._virtual_parents[destination] = parent
                document.extras.setdefault(destination, ItemExtras())
                document.extras[destination].parent_offset = (
                    document.items[parent].offset)

        document.volumes.update(scanned.volumes)
        document.rebuild_tree()
        document.dirty = True
        document.dirty_extended = True
        document.structure_changed = True
        return len(index_map)

    def _known_icons(self):
        """(vers, TYPE/CREATOR) pairs already stored in this index."""
        if (self._document is None or self._document.extended is None):
            return set()
        return {(record.vers, pair)
                for pair, record in self._document.extended.icons.items()}

    def cancel_all_scans(self) -> None:
        """Cancel this layer and every queued nested layer."""
        self._cancel_requested = True
        for worker in list(self._active_workers):
            worker.cancel()
        self.statusBar().showMessage("Cancelling queued scans…")

    def _run_scan_layer(self, source, max_depth: int = 0):
        """Run one scan layer, showing progress inline in the status bar."""
        if self._cancel_requested:
            return None
        scan = self._preferences.scan
        worker = ScanWorker(source, include_bndl=scan.capture_bndl,
                            recursive=True, parent=self,
                            known_icons=self._known_icons(),
                            max_depth=max_depth)
        self._active_workers.append(worker)
        result = []
        loop = QEventLoop(self)

        def on_done(value):
            result.append(value)
            loop.quit()

        def on_error(message):
            QMessageBox.warning(self, "Scan failed", message)
            loop.quit()

        def on_finished():
            if worker in self._active_workers:
                self._active_workers.remove(worker)
            loop.quit()

        worker.finished_items.connect(on_done)
        worker.failed.connect(on_error)
        worker.finished.connect(on_finished)
        self._scan_progress.setVisible(True)
        self._cancel_scans.setVisible(True)
        worker.start()
        loop.exec()
        worker.wait()
        if worker in self._active_workers:
            self._active_workers.remove(worker)
        return result[0] if result else None

    @staticmethod
    def _with_disk(items, name: str):
        """Archive layers have no disk record; give them one."""
        if any(item.kind == "disk" for item in items):
            return items
        disk = Item(kind="disk", name=name, offset=0, depth=0,
                    items=len(items))
        return [disk, *items]

    def _apply_scan_layer(self, result, name: str = "",
                          parent_index: int | None = None) -> int:
        """Append one scanned layer to the index and write it to disk."""
        items, volumes, extras = result
        result = (self._with_disk(items, name or "Archive"), volumes, extras)
        scanned = CatalogDocument.from_scan(*result, mark_expanded=False)
        count = self._append_scanned(scanned, parent_index=parent_index)
        self._model.set_document(self._document)
        self.columns.set_document(self._document)
        self._persist()
        return count

    def _index_nested_layers(self) -> int:
        """Scan archives/images one layer at a time, saving each layer.

        Every filesystem layer is written before the next is read, so a
        cancelled scan leaves a complete index of what was read so far.
        """
        seen: set[str] = set()
        total = 0
        while not self._cancel_requested:
            candidates = nested_candidates(self._document, expanded=seen)
            if not candidates:
                return total
            index, path = candidates[0]
            result = self._run_scan_layer(str(path))
            if not result:
                # Cancelled or failed: leave it eligible for the next run.
                seen.add(str(path.resolve()))
                continue
            total += self._apply_scan_layer(result, path.name,
                                            parent_index=index)
            extra = self._document.extras.setdefault(index, ItemExtras())
            extra.expanded = True
            seen.add(str(path.resolve()))
            self._persist()
            self.statusBar().showMessage(
                f"Indexed nested layer {path.name}; saved automatically")

    def _adopt_scan(self, source, caption: str) -> None:
        self._cancel_requested = False
        try:
            result = self._run_scan_layer(source)
            if not result:
                # Cancel before the first layer: no index file is created.
                self.statusBar().showMessage(
                    "Scan cancelled; no index file was created")
                return
            if self._document is None:
                items, volumes, extras = result
                result = (self._with_disk(items, Path(source).name),
                          volumes, extras)
                scanned = CatalogDocument.from_scan(
                    *result, mark_expanded=False)
                target = self._create_new_index(scanned)
                if target is None:
                    return
                document = CatalogDocument.load(target)
                self._adopt(document, caption, auto_save=True, expand=False)
                count = len(result[0])
            else:
                count = self._apply_scan_layer(result)
            self.statusBar().showMessage(
                f"Indexed {count:,} item(s) into "
                f"{Path(self._document.path).name}; saved automatically")
            self._index_nested_layers()
        finally:
            self._scan_progress.setVisible(False)
            self._cancel_scans.setVisible(False)
            self._cancel_requested = False

    def _scan_target(self) -> "MainWindow":
        active = QApplication.activeWindow()
        if isinstance(active, MainWindow) and active._document is not None:
            return active
        for window in reversed(MainWindow._all_windows):
            if window._document is not None:
                return window
        return self

    def scan_folder(self) -> None:
        choice, ok = QInputDialog.getItem(
            self, "Scan", "Scan a folder or selected files?",
            ["Folder", "Selected files"], 0, False)
        if not ok:
            return
        target = self._scan_target()
        if choice == "Folder":
            folder = QFileDialog.getExistingDirectory(self, "Scan a folder")
            if folder:
                target._adopt_scan(
                    folder, f"Platterdex — {Path(folder).name}")
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Scan selected files", "", "All files (*)")
        if not paths:
            return
        if target._document is None:
            index_path = target._create_new_index()
            if index_path is None:
                return
            target.open(index_path)
        items, extras = scan_files(paths)
        scanned = CatalogDocument.from_scan(items, {}, extras)
        count = target._append_scanned(scanned)
        target._model.set_document(target._document)
        target.columns.set_document(target._document)
        if target._persist():
            target.statusBar().showMessage(
                f"Indexed {count:,} selected file(s); saved automatically")

    def update_from_folder(self) -> None:
        if self._document is None:
            return
        folder = QFileDialog.getExistingDirectory(self, "Update from folder")
        if not folder:
            return
        scanned = scan_directory(folder)
        changes = reconcile(self._document, scanned)
        dialog = UpdateReportDialog(changes, self)
        if dialog.exec() == dialog.Accepted:
            apply_changes(self._document, changes)
            self._model.set_document(self._document)
            self.columns.set_document(self._document)
            self._persist()
            self.statusBar().showMessage(
                f"Applied {len(changes)} update change(s); saved automatically")
        count = self._index_nested_layers()
        if count:
            self.statusBar().showMessage(
                f"Indexed {count:,} missing nested item(s); saved automatically")

    def scan_image(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Scan disk images", "",
            "Disk images (*.img *.dsk *.iso *.cdr *.hfs *.dtc)")
        if not paths:
            return
        try:
            for source in paths:
                self._scan_target()._adopt_scan(
                    source, f"Platterdex — {Path(source).name}")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Scan failed", str(exc))

    def batch_scan_dialog(self) -> None:
        target = self._scan_target()
        if target._document is None:
            path = target._create_new_index()
            if path is None:
                return
            target.open(path)
        if self._batch_dialog is None:
            self._batch_dialog = BatchScanDialog(target, self)
        self._batch_dialog.show()
        self._batch_dialog.raise_()
        self._batch_dialog.activateWindow()

    def expand_archives(self) -> None:
        if self._document is None:
            return
        if self._document.path and self._document.path.is_file():
            folder = self._document.path.parent
        else:
            folder = Path(QFileDialog.getExistingDirectory(
                self, "Folder holding the catalog's archives") or "")
        if not folder.is_dir():
            return
        count = expand_archives(self._document, folder)
        self._model.set_document(self._document)
        self.columns.set_document(self._document)
        self.statusBar().showMessage(f"Indexed {count} nested item(s)")
        self._persist()

    def locate_disk_dialog(self) -> None:
        if self._document is None:
            return
        name, ok = QInputDialog.getText(self, "Locate Disk", "Disk name:")
        if not ok or not name:
            return
        found = locate_disk(self._document, name)
        QMessageBox.information(
            self, "Locate Disk",
            f"{len(found)} disk(s) named {name}:\n"
            + "\n".join(d.item.name for d in found))

    def compare_to_source(self) -> None:
        if self._document is None:
            return
        source = QFileDialog.getExistingDirectory(
            self, "Folder holding the index's originals")
        if not source:
            return

        def reveal(index):
            if 0 <= index < len(self._document.items):
                for node in self._document.iter_nodes():
                    if node.index == index:
                        self._reveal_node(node)
                        return

        dialog = CompareDialog(self._document, self, source_root=source,
                               reveal=reveal)
        dialog.exec()
        self._persist()

    def assign_serials(self) -> None:
        if self._document is None:
            return
        serials = assign_serials(self._document)
        self.statusBar().showMessage(
            f"Assigned serials: {', '.join(str(v) for v in serials.values())}")
        self._persist()

    def _enable_document_actions(self) -> None:
        """Every document command is live once a catalog is loaded."""
        self._save_action.setEnabled(not self._auto_save)
        for action in (self._save_as_action, self._revert_action,
                       self._export_action, self._find_action,
                       self._duplicates_action, self._assign_action,
                       self._sheet_action, self._update_action,
                       self._serial_action, self._locate_action,
                       self._edit_note_action, self._notes_window_action,
                       self._cut_action, self._copy_action,
                       self._paste_action, self._clear_action,
                       self._select_all_action,
                       self._hide_action, self._attributes_action,
                       self._label_action, self._new_folder_action,
                       self._trash_action, self._delete_action,
                       self._empty_trash_action,
                       self._launch_action, self._show_in_manager_action,
                       self._page_setup_action, self._print_action,
                       self._compare_action, self._expand_action):
            action.setEnabled(True)
        self._update_undo_action()

    def _adopt(self, document: CatalogDocument, title: str,
               auto_save: bool = False, expand: bool = True) -> None:
        self._document = document
        self._auto_save = auto_save
        self._revert_path = document.path
        self._revert_raw = b"" if document.path else bytes(document.raw)
        self._model.set_document(document)
        self.columns.set_document(document)
        self.setWindowTitle(title)
        self._fork_available = False
        suffix = ("   auto-saves to disk" if auto_save
                  else "   no resource fork")
        self.statusBar().showMessage(document.summary() + suffix)
        self._enable_document_actions()
        if document.roots:
            self.tree.expand(self._model.index(0, 0))
        self.info.setPlainText(self._description(document))
        if expand:
            self._maybe_expand_archives(document)
        # Enable search/filter and label list actions
        self._find_using_filter_action.setEnabled(True)
        self._auto_filter_options_action.setEnabled(True)
        self._make_filter_from_item_action.setEnabled(True)
        self._label_list_add_action.setEnabled(True)
        self._label_list_remove_action.setEnabled(True)
        self._show_label_list_action.setEnabled(True)
        self._select_unlabeled_action.setEnabled(True)
        self._select_obsolete_action.setEnabled(True)
        self._start_printing_from_action.setEnabled(True)
        self._tweak_position_action.setEnabled(True)

    def _maybe_expand_archives(self, document: CatalogDocument) -> None:
        if document.path is None or not document.path.is_file():
            return
        count = expand_archives(document, document.path.parent)
        if count:
            self._model.set_document(document)
            self.columns.set_document(document)
            self.statusBar().showMessage(
                f"Indexed {count} nested archive item(s)")
            self._persist()

    def import_disks(self, payload: str) -> None:
        """Append disks dropped from another Platterdex window."""
        if self._document is None:
            return
        import json

        incoming = json.loads(payload)["disks"]
        end = max([len(self._document.raw)]
                  + [i.end for i in self._document.items if i.end])
        added = 0
        for records in incoming:
            items = [_unpack(record) for record in records]
            for item in items:
                item.offset = end
                item.end = end + len(item.raw)
                end = item.end
            self._document.items.extend(items)
            added += 1
        self._document.rebuild_tree()
        self._document.dirty = True
        self._document.structure_changed = True
        self._model.set_document(self._document)
        self.columns.set_document(self._document)
        self.statusBar().showMessage(f"Copied {added} disk(s) into this catalog")
        self._persist()

    def _reveal_node(self, node) -> None:
        index = self._model.index_for_node(node)
        self.tree.setCurrentIndex(index)
        self.tree.scrollTo(index)

    def save(self) -> None:
        if self._document is None:
            return
        if self._document.path is not None:
            count = expand_archives(self._document,
                                    self._document.path.parent)
            if count:
                self._model.set_document(self._document)
                self.columns.set_document(self._document)
        target = self._document.save()
        doc = self._document
        flavor = ("1.x" if doc.format == 1 else
                  "2.0" if getattr(doc, "legacy_v2", False) else "2.4.7")
        self.statusBar().showMessage(
            f"Saved {target.name} ({flavor})" +
            (f" with {count} indexed archive item(s)" if count else ""))

    def open(self, path: str | Path) -> None:
        self._discard_stale_backups(path)
        document = CatalogDocument.load(path)
        self._document = document
        auto_save = Path(path).suffix.lower() == ".dtx"
        self._auto_save = auto_save
        self._revert_path = document.path
        self._revert_raw = b"" if document.path else bytes(document.raw)
        self._enable_document_actions()
        self._fork_available = has_resource_fork(path)
        self._model.set_document(document)
        self.columns.set_document(document)
        self.setWindowTitle(f"Platterdex — {Path(path).name}")
        self.statusBar().showMessage(
            f"{document.summary()}   "
            + ("extended metadata available" if self._fork_available
               else "extended metadata not in this catalog"))
        if document.roots:
            self.tree.expand(self._model.index(0, 0))
        self.info.setPlainText(self._description(document))
        self._maybe_expand_archives(document)

    def _description(self, document: CatalogDocument) -> str:
        lines = [document.summary(), ""]
        if not self._fork_available:
            lines += ["Extended metadata lives in the catalog resource fork.",
                      "This file has none, so the following fields are unavailable:",
                      *[f"  {name}: not stored in this catalog" for name in UNAVAILABLE],
                      ""]
        return "\n".join(lines)

    def open_current(self) -> None:
        self.tree.expand(self.tree.currentIndex())

    def go_up(self) -> None:
        index = self.tree.currentIndex()
        if index.isValid():
            parent = index.parent()
            if parent.isValid():
                self.tree.setCurrentIndex(parent)
            else:
                self.tree.setCurrentIndex(QModelIndex())

    def _update_breadcrumb(self, node) -> None:
        menu = QMenu(self._breadcrumb)
        chain = []
        current = node
        while current is not None:
            chain.append(current)
            current = current.parent
        chain.reverse()
        for ancestor in chain:
            action = menu.addAction(ancestor.item.name or "All Disks")
            captured = ancestor
            action.triggered.connect(
                lambda _checked=False, n=captured: self.tree.setCurrentIndex(
                    self._model.index_for_node(n)))
        self._breadcrumb.setMenu(menu)
        self._breadcrumb.setText(
            " › ".join(n.item.name for n in chain) or "All Disks")

    def _selection_totals(self, _selected, _deselected) -> None:
        nodes = {}
        for index in self.tree.selectionModel().selectedRows():
            node = self._model.node_at(index)
            if node is not None:
                nodes[node.index] = node
        total = sum(subtree_size(node) for node in nodes.values())
        self.statusBar().showMessage(
            f"{len(nodes)} selected, {format_size(total)}")

    def _show_selection(self, current, _previous) -> None:
        node = self._model.node_at(current)
        self._update_breadcrumb(node)
        if node is not None and self.disk_dock.isVisible():
            self._set_map_disk(node)
        if node is None:
            self.info.setPlainText(self._description(self._model.document))
            return
        item = node.item
        extras = self._document.extras.get(node.index)
        lines = [
            f"Name: {item.name}",
            "Kind: " + (extras.kind_override if extras and extras.kind_override
                        else kind_for(item)),
        ]
        if item.kind == "file":
            lines += [
                f"Type: {item.type.decode('mac_roman', 'replace')!r}",
                f"Creator: {item.creator.decode('mac_roman', 'replace')!r}",
            ]
        lines += [
            f"Size: {format_size(subtree_size(node))}" if item.kind == "disk"
            else f"Size: {format_size(item.size)}",
            f"Depth: {item.depth}",
            f"Children: {item.items}",
            f"Descendants: {item.descendants}",
            "",
        ]
        doc = self._document
        fmt = "1.x" if doc.format == 1 else (
            "2.0" if getattr(doc, "legacy_v2", False) else "2.4.7")
        lines.append(f"Catalog format: {fmt}")
        serial = doc.serials.get(node.index)
        if serial:
            lines.append(f"Serial: {serial}")
        from ..finder import describe

        flags = (getattr(item, "finder_flags", 0)
                 or (extras.finder_flags if extras else 0))
        lines.append(f"Finder flags: 0x{flags:04X}")
        from ..finder import label_name

        label = label_name(flags)
        lines.append(f"Finder label: {label or '-'}")
        lines.extend(f"  {text}" for text in describe(flags))

        icon = self._model.data(current, Qt.ItemDataRole.DecorationRole)
        self.info_icon.setPixmap(icon.pixmap(32, 32) if isinstance(icon, QIcon)
                                 else QPixmap())
        if extras is not None:
            if extras.version:
                lines.append(f"Version: {extras.version}")
            if extras.note:
                lines.append(f"Item note: {extras.note}")
            if extras.comment:
                lines.append(f"Finder comment: {extras.comment}")
            if extras.alias:
                lines.append(f"Volume alias: {extras.alias}")
            for version in extras.versions:
                lines.append(f"Version: {version}")
            if extras.association:
                lines.append(f"Association: {extras.association}")
            if extras.source_path:
                lines.append(f"Source path: {extras.source_path}")
        if not self._fork_available:
            lines += [f"{name}: not stored in this catalog" for name in UNAVAILABLE]
        self.info.setPlainText("\n".join(lines))
        self._show_note(node)

    def _show_note(self, node) -> None:
        from ..notes import markdown_to_html
        extra = self._document.extras.get(node.index) if self._document else None
        note = extra.note if extra is not None else ""
        self.notes_browser.setHtml(markdown_to_html(note) if note else "")

    def edit_note(self) -> None:
        if self._document is None:
            return
        indexes = self.tree.selectionModel().selectedRows()
        if not indexes:
            self.statusBar().showMessage("Select an item to edit its notes")
            return
        node = self._model.node_at(indexes[0])
        if node is None:
            return
        dialog = NotesDialog(self._document, node.index, self)
        if dialog.exec():
            self._show_note(node)
            self._on_document_modified()
            self.statusBar().showMessage("Note saved as Markdown")

    def open_notes_window(self) -> None:
        """Open the selected item's note in a standalone full window."""
        if self._document is None:
            return
        indexes = self.tree.selectionModel().selectedRows()
        if not indexes:
            self.statusBar().showMessage("Select an item to open its notes")
            return
        node = self._model.node_at(indexes[0])
        if node is None:
            return
        dialog = NotesDialog(self._document, node.index, self)
        self._notes_windows.append(dialog)
        dialog.finished.connect(lambda: self._notes_windows.remove(dialog))
        dialog.showMaximized()

    def _describe_widgets(self) -> None:
        """Give assistive technology names and hover hints for key panes."""
        descriptions = {
            self.tree: ("Catalog tree", "Items in the open catalog"),
            self.columns: ("Column browser", "Browse items by column"),
            self.info: ("Item information", "Details of the selected item"),
            self.notes_browser: ("Notes", "Rendered Markdown notes"),
            self.disk_map: ("Disk usage map", "Disk space by item"),
            self._breadcrumb: ("Path", "Current hierarchy"),
        }
        for widget, (name, tip) in descriptions.items():
            widget.setAccessibleName(name)
            widget.setToolTip(tip)

    def _setup_watcher(self) -> None:
        prefs = self._preferences.scan
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None
        if not prefs.auto_scan_enabled or not prefs.watched_paths:
            return
        self._watcher = PathWatcher(prefs.watched_paths, parent=self)
        self._watcher.changed.connect(self._auto_update_from)

    def _auto_update_from(self, path: str) -> None:
        if self._document is None or not Path(path).is_dir():
            return
        scanned = scan_directory(path)
        changes = reconcile(self._document, scanned)
        if not changes:
            return
        apply_changes(self._document, changes)
        self._model.set_document(self._document)
        self.columns.set_document(self._document)
        self._persist()
        self.statusBar().showMessage(
            f"Auto-updated {len(changes)} change(s) from {path}")

    def refresh_preferences(self) -> None:
        self._preferences = Preferences.load()
        self._setup_watcher()

    def _selected_node(self):
        indexes = self.tree.selectionModel().selectedRows()
        return self._model.node_at(indexes[0]) if indexes else None

    def launch_selected(self) -> None:
        from ..host import launch
        from ..scan.identity import source_path

        node = self._selected_node()
        if node is None or self._document is None:
            return
        path = source_path(self._document, node.index)
        if path is None or not launch(path):
            self.statusBar().showMessage("Cannot launch this item")

    def show_selected_in_manager(self) -> None:
        from ..host import show_in_file_manager
        from ..scan.identity import source_path

        node = self._selected_node()
        if node is None or self._document is None:
            return
        path = source_path(self._document, node.index)
        if path is None or not show_in_file_manager(path):
            self.statusBar().showMessage("No source path to reveal")

    def page_setup(self) -> None:
        from .print_support import page_setup

        if page_setup(self._printer, self):
            self.statusBar().showMessage("Page setup updated")

    def print_catalog(self) -> None:
        from .print_support import print_catalog
        from ..export.text import COLUMNS

        nodes = [self._model.node_at(i)
                 for i in self.tree.selectionModel().selectedRows()]
        nodes = [n for n in nodes if n is not None]
        if not nodes and self._document is not None:
            nodes = list(self._document.iter_nodes())
        if print_catalog(self._printer, nodes, COLUMNS, self.windowTitle()):
            self.statusBar().showMessage(f"Printed {len(nodes)} item(s)")

    def _selected_items(self):
        nodes = [self._model.node_at(i)
                 for i in self.tree.selectionModel().selectedRows()]
        return [node for node in nodes if node is not None]

    def copy_selected(self) -> None:
        import dataclasses
        self._clipboard = [
            (dataclasses.replace(node.item, raw=b"", offset=0, end=0),
             dict(vars(self._document.extras[node.index]))
             if node.index in self._document.extras else None)
            for node in self._selected_items()
        ]
        self._paste_action.setEnabled(bool(self._clipboard))
        self.statusBar().showMessage(f"Copied {len(self._clipboard)} item(s)")

    def cut_selected(self) -> None:
        self.copy_selected()
        for node in self._selected_items():
            self._document.items[node.index].deleted = True
        self._model.set_document(self._document)
        self._on_document_modified()

    def clear_selected(self) -> None:
        for node in self._selected_items():
            self._document.items[node.index].deleted = True
        self._model.set_document(self._document)
        self._on_document_modified()

    def paste_items(self) -> None:
        if not self._clipboard or self._document is None:
            return
        from ..indexfmt import ItemExtras
        from ..model.catalog import CatalogDocument
        items = list(self._document.items) + [item for item, _ in self._clipboard]
        extras = {index: value for index, value in self._document.extras.items()}
        offset = len(self._document.items)
        for _, saved in self._clipboard:
            if saved is not None:
                extras[offset] = ItemExtras(**{
                    key: value for key, value in saved.items()
                    if key in ItemExtras.__dataclass_fields__
                })
            offset += 1
        document = CatalogDocument.from_scan(items, extras=extras,
                                             path=self._document.path)
        self._adopt(document, self.windowTitle(), auto_save=self._auto_save)
        self._on_document_modified()
        self.statusBar().showMessage(f"Pasted {len(self._clipboard)} item(s)")

    def _apply_to_selected(self, change) -> None:
        nodes = self._selected_items()
        if not nodes:
            self.statusBar().showMessage("Select items first")
            return
        for node in nodes:
            change(node)
        self._model.set_document(self._document)
        self._on_document_modified()

    def toggle_hidden_items(self) -> None:
        def toggle(node):
            item = node.item
            item.finder_flags ^= 0x4000
        self._apply_to_selected(toggle)
        self.statusBar().showMessage("Toggled hidden flag")

    def set_finder_label(self) -> None:
        from ..finder import LABEL_NAMES
        choices = ["(none)"] + list(LABEL_NAMES[1:])
        choice, ok = QInputDialog.getItem(
            self, "Finder label", "Label:", choices, 0, False)
        if not ok:
            return
        number = choices.index(choice)
        bits = ((0x80 if number & 1 else 0)
                | (0x100 if number & 2 else 0)
                | (0x200 if number & 4 else 0))
        mask = 0x80 | 0x100 | 0x200

        def apply(node):
            item = node.item
            item.finder_flags = (item.finder_flags & ~mask) | bits
        self._apply_to_selected(apply)
        self.statusBar().showMessage(f"Set Finder label to {choice}")

    def set_attributes(self) -> None:
        from ..finder import FLAG_DESCRIPTORS
        nodes = self._selected_items()
        if not nodes:
            self.statusBar().showMessage("Select items first")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Set attributes")
        boxes = []
        for bit, text in FLAG_DESCRIPTORS:
            box = QCheckBox(text, dialog)
            box.setChecked(bool(nodes[0].item.finder_flags & bit))
            boxes.append((bit, box))
        layout = QVBoxLayout(dialog)
        for _, box in boxes:
            layout.addWidget(box)
        buttons = QDialogButtonBox(dialog)
        buttons.addButton(QDialogButtonBox.StandardButton.Ok)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        flags = 0
        for bit, box in boxes:
            if box.isChecked():
                flags |= bit

        def apply(node):
            node.item.finder_flags = flags
        self._apply_to_selected(apply)
        self.statusBar().showMessage("Attributes updated")

    def new_folder(self) -> None:
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        if not ok or not name.strip():
            return
        from disktracker import Item
        from ..model.catalog import CatalogDocument

        folder = Item(kind='folder', name=name.strip(), depth=1,
                      type=b'\x00\x00\xff\xff', creator=b'MACS')
        items = list(self._document.items) + [folder]
        document = CatalogDocument.from_scan(items, path=self._document.path)
        self._adopt(document, self.windowTitle(), auto_save=self._auto_save)
        self._on_document_modified()
        self.statusBar().showMessage(f"Created folder {folder.name}")

    def empty_trash(self) -> None:
        if self._document is None:
            return
        removed = sum(1 for item in self._document.items if getattr(item, 'deleted', False))
        if not removed:
            self.statusBar().showMessage("Trash is empty")
            return
        from ..model.catalog import CatalogDocument

        items = [item for item in self._document.items
                 if not getattr(item, 'deleted', False)]
        document = CatalogDocument.from_scan(items, path=self._document.path)
        self._adopt(document, self.windowTitle(), auto_save=self._auto_save)
        self._on_document_modified()
        self.statusBar().showMessage(f"Removed {removed} trashed item(s)")

    def find_using_filter(self) -> None:
        if self._document is None:
            return
        self.find()

    def auto_filter_options(self) -> None:
        if self._document is None:
            return
        from ..prefs import Preferences
        from PyQt6.QtWidgets import QMessageBox
        prefs = Preferences.load()
        msg = "Auto-filter options are controlled via Preferences → Scan tab.\n"
        msg += f"Auto-scan: {'on' if prefs.scan.auto_scan_enabled else 'off'}\n"
        msg += f"Watched paths: {len(prefs.scan.watched_paths)}"
        QMessageBox.information(self, "Auto-Filter Options", msg)

    def make_filter_from_item(self) -> None:
        if self._document is None:
            return
        nodes = self._selected_items()
        if not nodes:
            self.statusBar().showMessage("Select an item first")
            return
        node = nodes[0]
        item = node.item
        from ..model.search import Criterion, expression_to_dict
        from ..prefs import Preferences
        criterion = Criterion("name", "contains", item.name, False)
        prefs = Preferences.load()
        name = f"Filter from {item.name[:20]}"
        prefs.saved_filters[name] = expression_to_dict(criterion)
        prefs.save()
        self.statusBar().showMessage(f"Created filter {name}")

    def add_label_list(self) -> None:
        from ..labels.store import TemplateStore
        store = TemplateStore(Path.home() / ".local" / "share" / "platterdex" / "labels")
        name, ok = QInputDialog.getText(self, "Add Label List", "List name:")
        if ok and name.strip():
            store.save(name.strip(), [], {})
            self.statusBar().showMessage(f"Created label list {name}")

    def remove_label_list(self) -> None:
        from ..labels.store import TemplateStore
        store = TemplateStore(Path.home() / ".local" / "share" / "platterdex" / "labels")
        names = store.names()
        if not names:
            self.statusBar().showMessage("No label lists to remove")
            return
        name, ok = QInputDialog.getItem(self, "Remove Label List", "List:", names, 0, False)
        if ok and name:
            store.delete(name)
            self.statusBar().showMessage(f"Removed label list {name}")

    def show_label_list(self, checked: bool) -> None:
        from ..labels.store import TemplateStore
        store = TemplateStore(Path.home() / ".local" / "share" / "platterdex" / "labels")
        if checked:
            names = store.names()
            self.statusBar().showMessage(f"Label lists: {', '.join(names) or 'none'}")
        else:
            self.statusBar().showMessage("Label list hidden")

    def select_unlabeled(self) -> None:
        if self._document is None:
            return
        from ..finder import LABEL_NAMES
        mask = 0x80 | 0x100 | 0x200
        nodes = [n for n in self._document.iter_nodes()
                 if not (n.item.finder_flags & mask)]
        self.tree.selectionModel().clear()
        for node in nodes:
            idx = self._model.index_for_node(node)
            self.tree.selectionModel().select(idx,
                self.tree.selectionModel().SelectionFlag.Rows |
                self.tree.selectionModel().SelectionFlag.Select)
        self.statusBar().showMessage(f"Selected {len(nodes)} unlabeled item(s)")

    def select_obsolete(self) -> None:
        if self._document is None:
            return
        from ..finder import LABEL_NAMES
        mask = 0x80 | 0x100 | 0x200
        nodes = [n for n in self._document.iter_nodes()
                 if n.item.finder_flags & mask]
        self.tree.selectionModel().clear()
        for node in nodes:
            idx = self._model.index_for_node(node)
            self.tree.selectionModel().select(idx,
                self.tree.selectionModel().SelectionFlag.Rows |
                self.tree.selectionModel().SelectionFlag.Select)
        self.statusBar().showMessage(f"Selected {len(nodes)} labeled item(s)")

    def start_printing_from(self) -> None:
        """Choose the first sheet cell the next label print starts on,
        for reprinting onto a partly-used sheet."""
        value, ok = QInputDialog.getInt(
            self, "Start Printing From…",
            "First cell to print on (0 is the top-left cell):",
            self._print_start_cell, 0, 1000)
        if ok:
            self._print_start_cell = value
            self.statusBar().showMessage(
                f"Label printing starts at cell {value}")

    def tweak_position(self) -> None:
        """Nudge the next label print by millimetres, to suit how the
        sheet sits in the printer."""
        from PyQt6.QtWidgets import QDialogButtonBox, QDoubleSpinBox, QFormLayout

        dialog = QDialog(self)
        dialog.setWindowTitle("Tweak Position…")
        form = QFormLayout(dialog)
        spins = {}
        for label, current in (("Horizontal offset", self._print_x_offset_mm),
                               ("Vertical offset", self._print_y_offset_mm)):
            spin = QDoubleSpinBox(dialog)
            spin.setRange(-100.0, 100.0)
            spin.setDecimals(1)
            spin.setSuffix(" mm")
            spin.setValue(current)
            spins[label] = spin
            form.addRow(label, spin)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel, dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            self._print_x_offset_mm = spins["Horizontal offset"].value()
            self._print_y_offset_mm = spins["Vertical offset"].value()
            self.statusBar().showMessage(
                "Label print offset "
                f"{self._print_x_offset_mm:g} mm horizontally, "
                f"{self._print_y_offset_mm:g} mm vertically")
