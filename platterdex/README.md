# Platterdex

PyQt6 catalog browser inspired by DiskTracker 2.4.7, built on this
project's `disktracker.py` library.

M1 is a working viewer:
open a `.dtc`/`.dt1`, browse the disk/folder tree, inspect core fields,
and see an explicit "unavailable" state for metadata that lives in a
catalog resource fork.

Run:

```
python -m platterdex.app dt2/'1989 Catalog.dtc'
```

Headless smoke test:

```
QT_QPA_PLATFORM=offscreen python3 -m pytest platterdex/tests/
```

The document layer is in `platterdex/model/`; the window is in
`platterdex/ui/`. Edit→Find offers up to six criteria with AND/OR,
match case, scopes, and double-click to reveal a hit. Search is a pure
Python module (`platterdex/model/search.py`) and reports criteria
whose data lives in a missing resource fork rather than treating them
as no matches. Save is byte-preserving. Duplicates and labels are
Edit→Find Duplicates groups items by any verified field (default name
and size), with an M2 pre-filter and reveal in the tree.

Labels: JSON templates, a small `QGraphicsScene` editor, field
substitution and in-memory assignment to disks. DiskTracker stores
assignments in a volume block this corpus lacks, so assignments are not
written back to `.dtc`. Label→Sheet Layout imposes labels on a page
grid and exports PDF via `QPdfWriter`. A disk's assigned copy count
repeats its label on the sheet (once per copy).

Scan→Scan Folder builds a catalog from a directory tree; Scan Image
and Batch Scan handle disk images; Update From Folder reports
added/removed/changed items; Assign Serial Numbers and Locate Disk
work over the document. `platterdex.scan` also provides archive
loading, ID-file helpers, progress/cancel callbacks and JSON scan
preferences. Scan-derived serials and updates are not written back to
`.dtc`.

Save As defaults to `.dtx` at the top of the format list; typed
extensions are honoured.

Index files (`.dtx`) are auto-saving: scanning a folder or image prompts
for the new index's location, writes it immediately, then reopens it from
disk so a large scan is held by mmap and the lazy record index rather than
a full in-memory item list. Every change (edits, archive expansion, disk
copies, labels, hashes) is written straight to disk; Save is unnecessary
and disabled for these windows. The previous version is kept as a numbered
backup (up to 20); Edit→Undo Change (Ctrl+Z) swaps it back and reloads.
Writes are atomic — the new index is built beside the target and renamed
over it, so an interrupted scan or failed write cannot corrupt an existing
index, and a cancelled scan creates no file at all. Scanning shows an indeterminate progress bar and a Cancel Scans button in
the status bar instead of a modal dialog; Cancel stops the current layer
and every queued nested layer without stealing focus. Scan→Scan Folder
asks whether to scan a folder or selected files; both land in the
frontmost index. Scanning is layered: each filesystem level is
appended and saved before its nested archives and images are read, so an
interruption leaves a complete index of what was scanned. Update From
Folder also indexes any archive or image contents that are still missing.
`scan/identity.py` is the shared backend for update, compare and nested
discovery. Scan→Batch Scan opens a watcher window that
snapshots host mounts, queues each newly mounted volume, scans it into the
frontmost index, and (by default) ejects it afterwards via `udisksctl` or
`eject`. Uncheck "Eject disk after scanning" to keep media mounted.

File→New Window now asks for the new index's location first, writes an
empty `.dtx`, and opens it. Scans go into the frontmost window's index:
the scanned disks are appended and written through, so one index can be
built up from many folders or images without manual saves. Plain `.dtc`
and `.dt1` catalogs keep the manual Save/Revert workflow.

File→Export previews Text, CSV, XML or JSON (columns, delimiter,
headers, indent, scope), saves it, copies it to the clipboard or prints
a PDF catalog. File→Save As converts between DT1 and DT2; same-format
saves stay byte-preserving. Edit→Preferences persists export and scan
settings. A splash screen and bundled help ship with the app.

Disks show the total size of their indexed data. Multiple catalog
windows can be open; drag a disk from one window to another to copy its
index. Built-in type/creator and suffix mappings in `kinds.py` give
human Kind labels (Application, System Extension, Font, StuffIt
Archive, GIF Image …) in every view, export and search; BNDL overrides
take precedence. View toggles between the tree, a Finder-style Column Browser,
and an interactive Disk Usage treemap that reveals files on click. The
treemap image can be saved as a faded label watermark in the template
editor.

Extended indexes (`.dtx`) wrap a complete standard dt2 catalog plus
Platterdex extras: source paths, BNDL associations and icon images.
Enable "Capture BNDL icons and associations" and "Recurse into images
and archives" in Preferences to collect them; with both off, scanning
writes an ordinary `.dtc`. The embedded catalog is unchanged, so it is
dt2-compatible either way. Icons appear in the Name column, BNDL kind
strings in Kind and the information pane, and Source Path is an editable
column (falling back to the dt2 disk mount path when no extra is present).
The Scan→Expand Archive Items action indexes archives already listed in
a catalog; `.7z`, `.sit`, `.zip`, `.dmg` and other supported suffixes get
specific Kind labels. It searches subfolders of the catalog's directory,
and runs automatically on open. Save also indexes any unexpanded
archives found under the catalog's folder before writing, so their
contents are real records in the saved index. Archive rows stay file
records with their size and Kind; their indexed members are shown as
expandable children, with disk images nesting their HFS trees below
them. Archive→image→volume→files displays in that order. Built-in Kind mappings cover common System 6/7 types and
creators (APPL, INIT, cdev, FONT, osax, FFIL, StuffIt and disk-image
types, plus frequent document pairs from the sample exports).

The browser sorts by column, shows selection totals, has Open/Up
navigation with an ancestor breadcrumb, hides dot-files by default with
a View toggle, and supports File→Revert.

Performance patterns borrowed from the parent project:

- catalogs over 16 MiB are mmap'd instead of fully copied;
- catalogs over 50,000 items use lazy tree nodes (`canFetchMore` /
  `fetchMore`) instead of a Node per record;
- icon, kind and BNDL results are bounded LRU caches;
- `.dtx` entries have size ceilings before being read;
- scans run in a cancellable `QThread` (`ScanWorker`);
- archive/image loaders use the `disktracker.lazy` format registry;
- the byte-preserving writer patches through a memoryview and records
  4 KiB dirty pages (`write_dtc(..., stats={})`).

Item-level lazy parsing is in place: opening a catalog over 16 MiB
builds a `RecordRef` index instead of `Item` objects, and individual
items are parsed on first access. On the 711,165-item `MacFormat
024-177.dtc` this cut open time from ~111 s to ~46 s and traced peak
memory from ~568 MB to ~331 MB. The remaining cost is the offset scan;
it still visits every record once. Lazy documents keep a bounded 256-item
cache; edits to an evicted item are not persisted, so catalog-field
editing must be wired through an explicit command before it is exposed.

Lazy-safe paths verified by tests: byte-preserving save (including from
an mmap), disk drag/drop between windows (payload packs full `Item`
records), search, duplicates, text export, and `.dtx` loading. Metadata-only
Source Path edits set `dirty_extended`, not `dirty`, so they do not
trigger a catalog rewrite.

New scans and batch scans land in the frontmost index window. Name
columns show item icons: embedded BNDL icons first, then icons mapped by
type/creator from the `.dtx` `icon_map` (colour `icl8`/`icl4` suites are
preferred over 1-bit `ICON`/`ICN#`), then built-in CD, floppy, hard disk
and folder icons. System and Finder files are treated as honorary
applications for BNDL/FREF/vers/icon extraction only; their Kind remains
"System File" or "Finder File". The information pane shows the 32-pixel
icon, Finder flag names and any `vers` messages.

Icons are stored once per TYPE/CREATOR in a global, versioned registry in
`INDEX.json`: the record keeps the `vers` message that produced it. When
several volumes carry the same pair, the icon with the newest `vers` wins.
A pair whose `(vers, TYPE/CREATOR)` is already indexed is not extracted
again. Older per-volume copies are folded into the registry on save. Folder scans store an explicit `icon_kind` and display
their top record as "Indexed Folder"; CD/floppy/HD come from the scanned
source, not a size guess.

Icons live in `platterdex/resources/icons/`: `app`, `dt1`, `dt2`,
`floppy`, `cd`, `hd` and `folder` as
PNG and `.icns`. They are 1-bit System 6/7-style pixel art: a platter
stack with a rolodex index tab, and folded-corner DT1/DT2 document icons.
The app icon is used as the window icon and in Help→About; the document
icons are shown there too. No host file-type association is installed.
Regenerate with `python3 platterdex/resources/icons/make_icons.py`.
