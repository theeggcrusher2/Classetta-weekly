# Programmatic Guide for Agents

Everything in Classetta — macrt and Platterdex — is reachable through code. Agents should not need clicks, pixel coordinates, or screenshots. Drive the emulator headless, inspect catalogs, run searches, or trigger UI commands by name.

---

## macrt: Drive the Emulator

### Guest API — call Toolbox traps directly

```python
from macrt.guest import Guest

g = Guest()
color = g.ptr(bytes(6))
name = g.ptr(bytes(32))
assert g("GetLabel", 1, color, name) == 0
assert g.mem.read(name, 32)[1:10] == b"Project 2"
```

`Guest.__call__(trap_name, *args)` passes arguments through the same signature tables the 68k dispatcher uses. `g.mem` is emulator memory; `g.ptr`/`g.handle` allocate buffers. No video output needed.

### Apple Events — call application handlers remotely

Parse an application's dictionary, list its event handlers, and call them:

```sh
python -m macrt.ae_dictionary App.bin    # suites, events, classes, enums as JSON
```

```python
from macrt.guest import Guest
from macrt.ae_remote import call, installed_handlers

g = Guest()
print(installed_handlers(g))
err, reply = call(g, "misc", "dosc", {"----": ("TEXT", b"hello")})
```

No script editor, GUI, or mouse is involved.

### Dump virtual drives to disk

```sh
--dump-volume IMAGE.dsk   # write the boot volume to a raw HFS image on quit
--dump-all-volumes DIR    # write every mounted volume to a raw HFS image
```

These capture everything created or changed inside the emulated startup disk, so the result can be inspected with `disktracker`, mounted by macrt (`python -m macrt IMAGE.dsk --filer`), or opened in another emulator.

### Launch options for headless runs

```
--no-sound        # suppress audio
--app NAME        # name the launched application
--inject SRC:DST  # copy a host file onto the startup disk
--dump-volume PATH   # write the startup disk image to PATH when the app quits
--dump-all-volumes   # write every volume image
--boot-image PATH    # load a disk image as the boot drive (Macintosh HD) instead of the empty startup disk
--trace-traps     # log every trap call to stderr
```

---

## Platterdex: Browse and Search Catalogs Programmatically

### Discover capabilities

```sh
python -m platterdex.capabilities
```

Prints JSON listing every action name, search field/operator/scope, export format, catalog format, and model API.

### Drive the UI by name

Every `QAction` has a stable `objectName` matching its entry in the `ui_actions` capabilities inventory. Trigger actions without clicking menus:

```python
from PyQt6.QtWidgets import QApplication, QAction
from platterdex.ui.main_window import MainWindow

app = QApplication([])
w = MainWindow("dt2/system 6 8.dtx")
w.findChild(QAction, "find_action").trigger()
w.findChild(QAction, "launch_action").trigger()
w.findChild(QAction, "print_action").trigger()
```

### Clipboard and selection commands (Edit menu)

| Action name | Label | What it does |
|---|---|---|
| `cut_action` | Cu&t | Copies selected items to the clipboard and marks them deleted |
| `copy_action` | &Copy | Copies selected items to the clipboard |
| `paste_action` | &Paste | Appends clipboard items to the catalog |
| `clear_action` | C&lear | Marks selected items deleted |
| `select_all_action` | Select &All | Selects every item in the current view |

### Item menu commands

| Action name | Label | What it does |
|---|---|---|
| `open_item_action` | Open | Expands / opens the selected item |
| `launch_action` | &Launch | Launches the item (macrt for classic artifacts, host opener otherwise) |
| `show_in_manager_action` | Show in &File Manager | Reveals the item's source in the host file manager |
| `edit_note_action` | Edit &Note… | Opens the rich-text (Markdown) note editor |
| `hide_action` | &Hide/Show Item | Toggles the hidden flag bit |
| `attributes_action` | Set &Attributes… | Sets Finder flags via a checkbox dialog |
| `label_action` | Finder &Label… | Sets the Finder label (none, 1–7) |
| `new_folder_action` | &New Folder… | Creates a new folder item |
| `trash_action` | Put in &Trash | Marks selected items deleted |
| `delete_action` | &Delete | Marks selected items deleted |
| `empty_trash_action` | &Empty Trash | Removes all deleted items from the catalog |

### Search menu commands

| Action name | Label | What it does |
|---|---|---|
| `find_using_filter_action` | Find Using &Filter… | Opens the Find dialog (loads saved filters) |
| `auto_filter_options_action` | Auto-Filter Options… | Shows the current scan/auto-filter preference summary |
| `make_filter_from_item_action` | Make Filter From Item… | Saves the selected item's name as a named filter |

### Label menu commands

| Action name | Label | What it does |
|---|---|---|
| `assign_action` | &Assign Template… | Assigns a label template to selected disks |
| `design_action` | Label &Template Editor… | Opens the QGraphicsScene label designer |
| `sheet_action` | &Sheet Layout… | Opens the sheet layout editor |
| `label_list_add_action` | Add Label List… | Creates a new label list |
| `label_list_remove_action` | Remove Label List… | Removes a label list |
| `show_label_list_action` | Show Label List | Toggles label list visibility |
| `select_unlabeled_action` | Select Unlabeled | Selects items without Finder labels |
| `select_obsolete_action` | Select Obsolete | Selects items with Finder labels |
| `start_printing_from_action` | Start Printing From… | Sets the first sheet cell the next label print starts on |
| `tweak_position_action` | Tweak Position… | Sets the millimetre nudge for the next label print |

### Host integration

| Function | Module | What it does |
|---|---|---|
| `launch(path)` | `platterdex.host` | Opens classic Mac artifacts with macrt; everything else with the host's default application |
| `show_in_file_manager(path)` | `platterdex.host` | Reveals a file in the host file manager |
| `page_setup(printer, parent)` | `platterdex.ui.print_support` | Shows Qt's page setup dialog |
| `print_catalog(printer, nodes, columns, title)` | `platterdex.ui.print_support` | Renders a text catalog report to the printer |

### Work without any UI

```python
from platterdex.model.catalog import CatalogDocument
from platterdex.model.search import Criterion, search

doc = CatalogDocument.load("dt2/1989 Catalog.dtc")
hits, unavailable = search(doc, Criterion("name", "contains", "Virus Rx"))
doc.save("copy.dtx")
```

Nested filters use `And`, `Or`, and `Xor`. `expression_to_dict` / `expression_from_dict` persist them in `Preferences.saved_filters`.

Scans, updates, comparisons, archive expansion, serial assignment, and exports are plain Python modules under `platterdex/scan/` and `platterdex/export/`. They take a `CatalogDocument` and return structured results; no widget is required.

---

## Technical Reference

For how macrt works internally (trap dispatcher, memory map, QuickDraw rendering), see [How macrt works](architecture.md). For how to add a Toolbox routine or run the test suite, see [Working on macrt](development.md).
