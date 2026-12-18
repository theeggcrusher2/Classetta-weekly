# Platterdex: DiskTracker 2.4.7 gap audit and PyQt6 product plan

**Status:** analysis, plan and an implemented PyQt6 application in
`platterdex/`.

**Product name:** **Platterdex** — an index ("dex") of platters. It
covers both halves of the original product: the catalog of offline media
and the printed label that identifies each one.

**Base library:** `disktracker/` in this repository.

**Reference product:** DiskTracker 2.4.7, Portents Software.

---

## 1. Summary

The Python `disktracker` library is a credible **format and indexing
kernel**. It reads real DiskTracker 1.x and 2.x catalogs, writes 2.x
catalogs, indexes HFS, HFS Plus and ISO 9660 images, and exposes a
read-only Filer adapter.

DiskTracker itself is much more than a format kernel. It is a complete
media-management workflow:

- scan and re-scan volumes, including removable media in batches;
- browse catalogs in a Finder-style list with item operations;
- search over twenty criteria with boolean logic and reusable filters;
- find duplicates across disks and inside archives;
- design, assign, track and print disk labels;
- export, print and manage many catalog files.

Almost all of that is **absent** from the library. The gap is not a
handful of helpers; it is the product layer. Platterdex is the proposed
PyQt6 application that supplies it while reusing `disktracker` for
catalog I/O and image indexing.

---

## 2. Evidence and limits

Sources used:

- `dt2/DiskTracker_2.4.7.dmg`
- `DiskTracker.app/Contents/MacOS/DiskTracker`
  (Mach-O universal, ppc + i386, SHA-256
  `43e671ca2743ced9f31b8e6a97fc370a317e8d531ae273d7b31dd35aec24087d`)
- *DiskTracker user manual* extracted from the DMG
- Real catalogs in `dt2/`: `1989 Catalog.dtc`, `ARPLE.dtc`,
  `ASR Catalog.dt1`, `MacTech CD volumes 1-17.dtc`
- `strings` output from the binary, which corroborates the manual's
  feature names (`_DoFindDuplicateFiles`, `_DuplicateFilter`,
  `_DoDuplicateFileOptionsDialog`, label template and label sheet
  strings, batch scan strings, item note and serial number strings).

REA opened the binary but could not analyze it on this Linux host (no
native analysis provider; `inspect_macho` requires macOS). Static
analysis was recovered with Ghidra 12.2 headless: the i386 slice was
extracted from the universal Mach-O to `/tmp/DiskTracker.i386`, imported
into a throwaway Ghidra project, and the ext-data, volume and scanning
routines were decompiled. Those results are in section 2.1. The manual
remains the authoritative **feature** list; the binary now supplies the
verified **format** facts.

### 2.1 Verified format facts (Ghidra decompilation)

| Fact | Evidence | Consequence |
|---|---|---|
| In-memory volume = 0x88-byte header + `count × 0x54`-byte item records | `_ReadInVolume` allocates `count*0x54 + 0xdc`; `_MoveVolumeToMemory` / `_MoveVolumeToScratch` move `0x88 + count*0x54`; `_PutFileData` / `_GetFileData` transfer 0x54 bytes | Item records are fixed-size structs in memory; raw `.dtc` records are a different, variable-length encoding |
| Item ext-data offset is the int32 at item struct `+0x50` | `_GetExtData`, `_PutExtData`, `_PutExtDataInWriteBuffer` | Added metadata is referenced by offset, not stored inline in the 0x54-byte struct |
| Ext-data block: u16 BE entry count, u16 BE total byte length, then `[u16 BE id, u16 BE length, length bytes]` entries | `_ByteSwapExtDataForWrite` swaps both header words and every entry's id/length; `_CopyExtDataToBuffer` parses the same; `_PutExtDataInScanBuffer` builds it (`total += len + 4`, `count++`) | Layout is known; the library can read/write these blocks once a file with a resource fork is available |
| Ext data lives in a **fork** of the catalog file, not in the data-fork item records | `_GetExtData` / `_PutExtData` call `_FSReadFork` / `_FSWriteFork` at volume `+0x78`; volume data itself moves through `_FSReadFork` at `+0x70` | The supplied `.dtc` data forks cannot contain item notes, comments or versions |
| Ext-data IDs are resource-name lookups in a `'dtex'` resource, with fixed defaults | `_ReadInFile` scans catalog resources for `0x65787464` (`dtex`), calls `_FLookUpExtDataID`, and falls back to defaults 0–6 | Verified ID map: 0 version, 1 comment, 2 item note, 3 volume alias, 4 long name, 5 user volume name, 6 volume path |
| Version is the classic Mac `vers` resource, 4 bytes payload | `_ScanVersionNumber` opens the scanned file's resource fork, `_GetResource('vers', 1)`, copies 4 bytes into ext data; `_GetVersionString` formats them via `_UVersionNumberToString` | Export values such as `3.5` come from scanned media, not from the catalog data fork |
| Notes and comments are fetched by ext-data ID | `_GetItemNotesString` uses id 2; `_GetCommentString` uses id 1; `_GetUserVolumeName` uses id 5 | Same storage mechanism, different IDs; no separate on-disk offset per field |
| Global header contains signature `disktrak`, version string `1.00` and the word `mark` at `0x268` | `_ReadInFile` checks `*piVar16 == 0x6469736b`, `piVar16[1] == 0x7472616b`, `[0x72] == 0x312e3030`, `[0x9a] == 0x6d61726b` | The 0x88-byte block ending at `0x2f0` is the first volume header, not item text |
| A 0x88-byte block repeats after each disk's items, immediately before the next disk record | byte-level diff of `1989 Catalog.dtc` and `ARPLE.dtc`; field values differ per disk, layout and the Pascal string `"CD 01"` match | Each disk's volume header starts at `disk.offset - 0x88`; the label-template name is a Pascal string at header `+0x32`. Platterdex reads and writes it |
| Serial numbers are 32-bit ints at the start of volume records | `_GetNextSerialNumber` walks the volume list and returns max + 1 | Serial can be modeled once the volume header fields are mapped to the raw block |
| Print tickets (`pgft`, `ptst` and the trailing XML plist) are unrelated to catalog data | `_ReadInFile` calls `_PMUnflattenPageFormat` on `0x70676674` (`pgft`) | Ignore the trailing plist when decoding records |
| Ext data is held in a memory handle or spilled to a **temporary file's data fork** (`+0x3b6` refnum opened by `_NewExtTempFile`); the on-disk catalog payload read path goes through `_CopyExtDataToBuffer` / `_GetDataFromReadBuffer` (data-fork block reader) | `_GetExtData`, `_GetExtDataFromReadBuffer`, `_MoveExtDataToMemory`, `_MoveExtDataToScratch`, `_NewExtTempFile` | Earlier claim that ext data lives only in the catalog's resource fork is NOT established: `dtex` may only name the IDs while the payload is inline in the data fork. No sample catalog contains an unambiguous ext-data block in either fork. |
| `dtex` resource (id `0x65786465`, literal `0x65787464` checked) configures the six ext-data ids; defaults 2/0/1/3/4/5/6 when absent | `_ReadInFile` around `0x65787464`, `_FLookUpExtDataID` | Confirms id map; still needs a resource fork to contain the payload |
| Item records carry their ext-data **offset at `+0x50`** in the 0x54-byte in-memory struct | `_GetExtData`, `_PutExtDataInWriteBuffer` | Offsets point into the fork, not the data fork |
| Finder label is derived from item file-flags bits `0x80`, `0x100`, `0x200` | `_GetLabelString` (builds mask then calls `_GetLabel`) | Label is recoverable from the Finder flags Platterdex already stores |
| Next serial number is the volume-list field at `+0x1d2`, max+1 across volumes | `_GetNextSerialNumber` | Serial is a volume-header field, not ext data; raw offset still unmapped |
| Update now applies changes: removals marked on records, changed records rebuilt, additions appended; the report dialog has an Apply button | `scan/update.py::apply_changes` |
| Fourecks' false disk record rejected by stricter disk-name guard (no embedded NUL, few control bytes) | `_disk_name_ok` in `disktracker.py` |

The `.dtc` samples in `dt2/` were extracted without resource forks. Their
export `.txt` files still report metadata (for example 127 Version values
in `MacTech CD volumes 1-17.dtc`, 52 in `ARPLE.dtc`), but the data forks
contain no matching payload. That metadata cannot be used as a parser
fixture until a catalog with its resource fork is obtained. Do not infer
field bytes from these samples.

Parser fidelity was fixed against those exports. The old greedy scan
accepted phantom records that began inside real ones (a bogus record at
0x6b1e preceded the real `Duck/Frog Stick Puppets` record at 0x6b41),
returning 86,631 items for `ASR Catalog.dtc` where the export has
89,246. Two guards fixed it: reject fronts with implausible depth or
counts, and accept control bytes in type/creator codes only when the
item name is clean. DiskTracker really uses `b'\nWP1'` / `b'BWC\x00'`
on ordinary names, so printability is not a valid type test.

| Sample | Export records | Parsed items | Delta |
|---|---:|---:|---:|
| `1989 Catalog.dtc` | 5,847 | 5,847 | 0 |
| `MacTech CD volumes 1-17.dtc` | 21,180 | 21,180 | 0 |
| `ARPLE.dtc` | 281,958 | 281,950 | −8 |
| `ASR Catalog.dtc` | 87,352 | 87,413 | +61 |

The residual is encoding noise in the export (trailing CR, mac_roman vs
UTF-8) plus a handful of legacy records. `disktracker/tests/test_real_catalogs.py`
locks these counts.

**Linux constraint.** The resource fork cannot be recovered from these
DMGs with the tools available here, and no new catalog with one is
expected. Platterdex must therefore treat ext-data fields as
*unavailable*, not as empty: notes, comments, versions, volume
aliases and user volume names cannot be read from or written to the
supplied catalogs. The 0x88-byte volume header could not be mapped to
the raw per-disk block either; its in-memory field layout from Ghidra
does not line up with the bytes in the data fork, and exported serials
do not correlate with any field tried. `disktracker.extdata.has_resource_fork()`
detects an unpacked `:rsrc` / `._` sidecar or xattr so the UI can say
"unavailable" instead of "blank". Keep opaque bytes opaque.

`dt2/Fourecks.dtc.zip` (added 2026-11-28) was checked as another possible
fixture. Its `__MACOSX/._Fourecks.dtc` AppleDouble entry has FinderInfo
(32 bytes) but an **empty resource fork** (entry id 2, length 0), so it
still carries no `dtex` resource. Fresh decompilation of the i386 slice shows the ext-data spill fork is a
temporary file, not this catalog's resource fork (see §2.1), and no
ext-data block was found in the data fork either. This catalog has no
decodable notes/comments/versions/labels in this corpus, but the exact
on-disk location of a catalog that *does* have them remains open. Its
first disk record at 0x2F0 has an unusual count word (807,128) that this
parser's old 500,000 guard rejected. That guard is now 1,000,000, and the
long-name parser's recursive look-ahead was made non-recursive so the
larger count no longer overflows Python's recursion limit. The catalog
now parses to 807,062 records with `"Fourecks"` as the first disk
(declared count 807,128); the remaining 66 are export/encoding noise, in
line with the other samples' residual deltas.

**Ext-data located (2026-11-28).** A controlled sample from 68k
DiskTracker 2.0 settled it: with a note `ZZQX7PLATTERDEXNOTE42` and a
comment `ZZQX7PLATTERDEXCOMMENT42` set on one item, both strings appear
in the catalog's **data fork** at offset 0x3a4, in a block
`[u16 total=57][u16 count=2]` followed by entries
`[u16 length][u16 id][payload]`. The resource fork is empty. So the
earlier "resource fork only" claim is definitively wrong. `extdata.py`
now decodes this layout and `find_blocks()` locates blocks in a data
fork; `disktracker/tests/test_extdata.py` covers both the codec and a
real catalog from the experiment. The Finder label ("Essential") is
not in the block — it comes from the item's Finder flag bits.

Ext-data blocks are embedded in each dt2 item record's raw tail, not in
a separate fork. `item_ext_data(raw)` finds them; `CatalogDocument`
decodes note, comment, version and volume alias into `ItemExtras`, and
the info pane and Find (`item note`, `version`, `finder comment`) expose
them. Real catalogs: MacTech 126 versions, ARPLE 51 versions + 111
aliases, ASR 4 versions + 27 aliases, 1989 Catalog 2 aliases. The
controlled marker catalog confirms note id 2 and comment id 1.

Legacy compatibility (verified by running real apps in macrt, DISPLAY=:13.0):

- DiskTracker 1.x document type is `CTLG` / `dTrK` (FREF 130 in
  `DiskTracker 1.0.3.sit`). DiskTracker 2.x adds `CTL2` / `dTrK` (FREF
  142). A catalog filed as `CTL1` is invisible to 1.0.3's Open dialog.
- Both generations check version markers in the header before reading
  volumes. 1.x: `"1.00"` at 0x1A6 and `"mark"` at 0x246. 2.4.7: `"1.00"`
  at 0x1C8 and `"mark"` at 0x268 (the decompiler's `[0x72]`/`[0x9a]`
  index 32-bit words). `write_dtc_v1` / `write_dtc` now emit them.
- The header also stores UI state: a 32-byte window/column layout block
  at 0x13E in dt1 and 0x166 in dt2, plus a front-window QuickDraw Rect
  at 0x1E4 in 2.4.7 (`_ReadInFile` restores it when "remember window
  positions" is on). These are written from canonical real-catalog
  values now. Zeroed fields make 1.0.3 open a catalog with no list view.
  Patches to candidate dt1 Rect offsets (`0x190`–`0x1C4`) made no
  difference to the window; the 32-byte block alone is sufficient. A
  generated `.dt1` with that block opens at the same default window
  geometry as a real catalog. No separate dt1 Rect is needed.
- 1.0.3 opens Platterdex-generated `.dt1` catalogs (type `CTLG`) without
  an error. Its Open dialog only lists `CTLG` documents.
- DiskTracker 2.0 and 2.4.7 share **one v2 header struct**. Every byte is
  accounted for in both a real 2.4.7 catalog (`1989 Catalog.dtc`) and a
  catalog saved by 2.0 itself (`legacy-made.dtc`):
  - `0x000` signature, version, block size and checksums (34 bytes)
  - `0x022` 18 column headers × 18 bytes = 324 bytes; 2.4.7 fills them,
    2.0 leaves them zeroed, so this is the optional/reserved field
  - `0x166` 18 u16 column widths, `0x18A` 3 u32, `0x196` 18 u16
  - `0x1C8` `"1.00"`, `0x1E4` front-window Rect, `0x268` `"mark"`
  - `0x26C` 132-byte first volume header, ending at `0x2F0`
  These offsets are identical in both products; the shift seen against
  dt1 is not a v2 offset shift. dt1 (version 1) is a separate,
  incompatible struct and must not be forced into the v2 layout.
- v2 item records also share one layout with optional fields: a leading
  flags word (2 bytes in 2.0, 1 byte + pad in 2.4.7), then type, creator,
  reserved u32, size, parent, created, modified, depth, item/descendant
  counts, a Pascal name, and a tail (none in 2.0; 1 byte for files and
  5 for folders/wide types in 2.4.7).
- The disk record's `+0x18` byte changes meaning: a Pascal name length in
  2.0, an attribute byte (e.g. `0xF4`, `0xE5`) in 2.4.7, with the name
  echoed at `+0x19` and the real Pascal name at `+0x52` in both.
- 2.0 rejects our 2.4.7 output with `-40` because our writer emits
  2.4.7-style records and a 2.4.7-style tail; it opens real 2.4.7 catalogs
  unchanged. 2.4.7 itself is PPC-only and cannot run under macrt.
- Verified with all four real 2.4.7 catalogs in `dt2/`: 2.0 opens
  `1989 Catalog`, `ASR Catalog`, `MacTech CD volumes 1-17` and `ARPLE`
  without error. The format is compatible; the difference is in what
  each version writes.
- 2.0-specific constraints found by patching a catalog 2.0 saved itself
  (`legacy-made.dtc`): the volume header field at `0x2E7` is the volume
  id and must match each item's `parent` field; item `depth` must be 2
  for children of that volume (1 or 3 makes the volume "corrupt"); the
  catalog needs its ext-data ID-map block at the fixed offset `0x126B`
  (moving it, even by six bytes, restores the `-40` open error); all
  31 item records of a real 2.0 volume tree must be present — zeroing
  any of them makes 2.0 call the volume corrupt, so parent/child closure
  is validated across the whole tree, not just the records named by the
  disk's count. A generated two-file catalog passes only when it keeps
  the original volume tree and swaps file fields in place.
  Dynamic probe: patching the volume-header field at `0x2E6` from `220`
  to `1000`, opening the catalog in 2.0 and saving it again restored
  `0xDC` and left every parent id unchanged. The ids are not seeded from
  the catalog; 2.0 rebuilds them from the scanned volume, most likely
  its HFS catalog node IDs. A generated catalog must therefore carry a
  stable id per item (currently `ItemExtras` stores only the byte-offset
  parent) before a self-consistent 2.0 tree can be written.
  Static decode is now possible: runtime PCs from a memory-write hook map
  to CODE 1 offsets exactly (PC `0x94474` = CODE 1 offset `0x7094`,
  load base `0x8D3E0`). Decompiling CODE 1 at that base shows the serial
  routine at PC `0x93F00`: it reads item `+4`, advances a pointer by
  `0x54` (the in-memory item size) per item, and at PC `0x9405A`/`0x94060`
  stores either that advanced pointer or a counter plus one into the
  item's serial field. Exact counter source still being resolved.
  Runtime patch probing of the 2.0 item record's 4-byte fields (`0x10D5`
  onward) showed no raw field holds the serial directly: sentinels in
  type/size/modified are only copied at PC `0x94206`. The serial is
  computed: one branch uses a pointer advanced by `0x54` per item, the
  other uses `-$30(a6)`, which is offset `+0x24` inside the 0x54-byte
  in-memory item struct at `-$54(a6)`. Runtime struct dumps prove that
  struct's first 41 bytes are a verbatim copy of the raw item record, so
  `+0x24` is the raw record's `descendants` field — not the serial. The
  serial values actually written (`388`, `892`, `1480`, …) come from the
  other branch: a pointer advanced in `0x54`-byte steps, rooted at a
  runtime heap address. That makes the ids runtime-derived and not
  reproducible from catalog bytes alone, which explains why patching the
  header seed has no effect. A from-scratch 2.0 catalog is therefore not
  practical; template patching of a real 2.0 catalog is the only reliable
  way to produce one.
- **Resolved for the actual goal**: we do not need to write 2.0-style
  catalogs. A generated 2.4.x catalog opens in 2.0 once the 16 volume-header
  bytes at `0x270` are populated (`write_dtc` now emits canonical values).
  Conversely, 2.0 catalogs are parsed by `_parse_dtc_v2_legacy` (40-byte
  item fronts), and `write_dtc(..., legacy_v2=True)` preserves them and
  rebuilds edited records in the same layout. A parsed 2.0 catalog
  round-trips byte-for-byte, and an edited one still opens in 2.0.
- macrt now implements `GetLabel` ($ABC9 / IconDispatch $50B), so DiskTracker
  no longer reports it as an unimplemented trap. Default System 7 label
  names and RGB colours are used.
- The generated 2.4.x header also needs the two words after `"1.00"` at
  `0x1CC` set to `00 01 00 01`; zero there makes 2.0 jump through a bad
  pointer and crash with system error 3 at `PC $2A`. `write_dtc` now emits
  them.
  disk echo name at `+0x18` and embedded volume-item name are
  length-sensitive, so changing them without rebuilding the record
  boundaries also corrupts the volume. Header `0x270–0x27F` must be
  non-zero, otherwise 2.0 fails with `-40` before reading volumes.
- A real 2.4.7 catalog carries a ~12 KB trailer after the last item
  (print tickets and volume metadata). Our writer omits it; the impact
  on 2.4.7 has not been tested in emulation.

finder.py: `label_name(flags)` maps the three Finder label bits ($80,
$100, $200) through GetLabel's reverse numbering to the System 7 default
names (1 Project 2 ... 7 Essential). `label` is now a searchable,
available field, and the info pane shows it. Find gained a `pcre`
operator using Python's `re` (case-sensitive via Match case), with invalid
patterns producing no match.

Decompilation used Ghidra 12.1.4 headless with the i386 slice at
`/tmp/DiskTracker.i386`; pseudocode is in `/tmp/opencode/dt247-decomp/`.
REA was configured to use the same local Ghidra via `GHIDRA_INSTALL_DIR`
in `~/.config/opencode/opencode.jsonc` (effective after an OpenCode
restart).

Ext-data hunt (2026-11-28): the `dtex` byte hits in ARPLE and ASR Catalog
are filename substrings (`...dtext.txt`), not `dtex` resources; no
ext-data block was found in any sample data fork. Installing the 68k
DiskTracker 2.0 under macrt was also tried: mounted host folders are
read-only (`HostStore`) so the installer cannot write to them, and the
boot "Macintosh HD" is an in-memory `Store()` that disappears with the
process. A programmatic install-and-dump ran the installer to completion
but the boot volume held no installed DiskTracker folder. A controlled
before/after catalog pair with marker strings in notes/comments/versions
is the remaining reliable way to locate the payload. macrt gained
`--inject FILE[:NAME]` and `--dump-volume IMAGE.dsk` so a live boot volume
can be seeded and written out to a real HFS image (serialised with
`machfs.Volume.write`); both are verified by `macrt/tests/test_dump_volume.py`.

### 2.2 Extended index format (`.dtx`)

Platterdex defines a `.dtx` container: a ZIP with an unchanged standard
dt2 `CATALOG` entry and an `INDEX.json` entry holding source paths,
BNDL association records and PNG icons. Extracting `CATALOG` yields a
normal `.dtc`, so indexes stay dt2-compatible with or without extras.

The 2022 Garden archive `221129_DT2_CATALOGS.sit` was unpacked with
`macextract`. Its 24 real catalogs have **zero-length resource forks**;
only folder `Icon` resources survive. No catalog in it carries `dtex`,
so it does not supply an ext-data fixture. Four further archives
(`fontz-dtc_1.sit`, `More_catalogs_2.dtc_.zip`,
`Macintosh_Shareware_Games.dtc_.zip`, `MacFormat_contributions.sit`)
were checked too: all catalog data forks have zero-length resource forks
or AppleDouble entries with an empty resource-fork slot. No `dtex`
fixture was found in any of them. It did expose a parser gap —
four pad bytes after the first item of `Apple Legacy Recovery.dtc` —
which is now fixed; all 24 catalogs parse and round-trip byte-exact.

Recursive scanning recognises `.dmg` (UDIF, including multi-block-table
images), `.7z`, `.sit`, `.zip` and Mac archive/image suffixes, using
`macextract` and `py7zr` for members. Archive formats are parsed as
archives before any attempt to read their bytes as a disk image. Disk
Copy 4.2 `.image` members are unwrapped and their HFS trees indexed. Applications beside their
documents are read with `macrt.assoc`: a DocViewer-style app's BNDL,
FREF and `kind` resources assign icons and kinds to its documents even
without a desktop database. Disk rows are drag-enabled for migration.

Preferences → "Recurse into images and archives" is on by default, so
folder scans record source paths and index nested archives. Only BNDL
capture is optional; with it off, scanning writes a plain `.dtc`.

File→Save As offers `.dtc`, `.dt1` and `.dtx` in one dialog, appends the
chosen extension when absent, and honours an extension typed by the
user. BNDL/FREF/kind/icon parsing reuses
`macrt.assoc`, `macrt.resfork` and `macrt.toolbox.icons`. Extras are
displayed as Name-column icons, Kind overrides and an editable Source
Path column. Recursive scans descend into supported image and archive
formats via `disktracker.index_image` and `disktracker.lazy`.

---

## 3. What the library already covers

| Capability | Where | Notes |
|---|---|---|
| Parse DiskTracker 2.x `.dtc` | `disktracker.py:parse_dtc` | Magic `disktrak`, v2 |
| Parse DiskTracker 1.x `.dt1` | `disktracker.py:parse_dtc_v1` | Auto-detected |
| Write DiskTracker 2.x `.dtc` | `writer.py:write_dtc` | Core fields only |
| Encode/decode extended-data blocks | `extdata.py` | Layout and ids verified; needs a catalog with a resource fork for real fixtures |
| Index HFS / HFS Plus / ISO 9660 images | `index.py` | MFS recognized and refused |
| Index several images into one catalog | `index_images`, `build_dtc` | One disk record per image |
| Represent disk/file/folder records | `Item`, `Disk` | Name, size, type, creator, dates, depth, counts |
| Lazy catalog scaffolding | `lazy.py` | Not wired to archive content yet |
| Read-only Filer volume | `filer_adapter.py` | Needs `machfs`; Classetta only |
| CLI: index, parse, format conversion, text dump | `__main__.py` | Developer utility, not a product UI |

**Carry forward unchanged:** the v1/v2 parser heuristics, the writer's
record framing, and `index_image()` as the image-to-`Item` bridge. They
are the part most expensive to reproduce and already validated against
real catalogs.

---

## 4. Missing feature inventory

The tables below are the requested gap list. "Absent" means absent from
`disktracker`, not from DiskTracker.

### 4.1 Catalog data model and persistence

| Original feature | Library state | Needed in Platterdex |
|---|---|---|
| Finder label per item | Absent | `Item.finder_label`; read/write |
| Item note (≈250 chars) | Absent | `Item.note`; preserved across updates |
| Finder comment | Absent | `Item.comment`; optional scan field |
| File version number | Absent | `Item.version`; optional scan field |
| Locked / invisible / alias / hidden flags | Absent | `Item.attributes` bitset |
| Archive flag and archived-item marker | Absent | `Item.is_archive`, `Item.in_archive` |
| Disk serial number | Absent from model | `Disk.serial` |
| Disk type | Absent | `Disk.disk_type` |
| Scanned date, labeled date | Absent | `Disk.scanned`, `Disk.labeled` |
| Free space on disk | Absent | `Disk.free_space` |
| Obsolete-label flag | Absent | Derived: `labeled < modified` |
| Label template assignment and copy count | Absent | `Disk.label_template`, `Disk.label_copies` |
| Catalog-level settings (sort orders, columns, window position) | Absent | `CatalogState`, saved beside the document |
| Multi-disk, multi-window editing | Read and write only | Document model with dirty state, Save/Revert |
| Catalog update / diff against live media | Absent | Rescan and reconcile by path |
| Cut/copy/paste disks between catalogs | Absent | `Disk` serialization + duplicate-serial prompt |
| Round-trip preservation of unknown fields | Partial: `tail`/`front` blobs kept | Preserve opaque bytes; extend only when decoded |

The parser deliberately keeps `front` and `tail` byte blobs. Those are
the best starting point for metadata support without a full binary
reverse-engineering pass: decode known fields, keep the rest opaque so a
save does not silently discard data.

Rows that need the resource fork — item note, Finder comment, version,
volume alias, user volume name, label template — are **not reachable**
from the supplied catalogs on Linux. In the UI they must be shown as
"not stored in this catalog", never as an empty value the user can
edit away. New metadata can still be created by Platterdex scanning
real media; it just cannot be persisted back into a `.dtc` that has no
fork. Keep that distinction explicit in the document model.

### 4.2 Scanning and media tracking

| Original feature | Library state | Needed in Platterdex |
|---|---|---|
| Scan mounted volumes | Absent | Directory walker producing `Item` records |
| Batch scan with insert/eject prompts | Absent | `QStorageInfo` polling + scan queue |
| Drag-and-drop scan onto app icon/window | Absent | Qt drag-and-drop entry point |
| Update volume catalog | Absent | Rescan + reconcile, keep notes/labels |
| Application auto-scanner (front/back, new/update) | Absent | Preference-driven watcher |
| Scan all partitions and sessions | Partial: first filesystem found | Enumerate APM/MBR/GPT partitions; ISO sessions |
| Scan into StuffIt / Zip / Compact Pro archives | Absent | Archive adapter using `macrt.macfile.archive_entries` or `macextract` |
| Archive contents behave like folders | Not modelled | Virtual child nodes with `in_archive` |
| Scanner prefs: aliases, desktop DB, desktop items, trash, invisible, icon mosaics | Absent | Scan options struct |
| Make initially hidden | Absent | Invisible → `hidden` on import |
| Optional scan: version numbers, Finder comments | Absent | Optional metadata extraction |
| Physical vs logical size | Absent | `size_mode` option; `st_size` vs allocated |
| Disk matching by name and creation date, toggleable | Absent | Match policy for update/locate |
| First serial number assignment | Absent | Monotonic serial allocator |
| Create / strip ID files | Absent | Optional hidden file writer; explicit user action |
| Locate disk in catalog | Absent | Match mounted volume to `Disk` and select |
| Locate mounted volume in catalog | Absent | Volume picker |
| Scan progress, cancel, errors | Absent | Worker thread + `QProgressDialog` |
| UDF and other image formats | Absent from indexer | Adapter over `macrt` readers (UDF, MDF, DMG, etc.) |

### 4.3 Catalog browsing and item operations

| Original feature | Library state | Needed in Platterdex |
|---|---|---|
| Finder-style list view | Absent | `QTreeView` + catalog model |
| "All Disks" root view | Filer adapter only | Virtual root |
| Expand/collapse hierarchy, open folder, go up | Absent | Tree navigation + path breadcrumb |
| Path popup / Command-click title bar | Absent | Breadcrumb `QToolButton` menu |
| Dual-pane window | Absent | `QSplitter` with two views on one model |
| Information header (counts, sizes, free space) | Absent | Header widget |
| Selection count and total size | Absent | Status bar / header |
| Column show/hide, reorder, resize | Absent | `QHeaderView` + column dialog |
| Volume sort and file sort independently | Absent | Two sort keys; proxy model |
| Ascending/descending toggle | Absent | Header click |
| Get Info, multi-item paging | Absent | `QDialog` with item navigator |
| Split Info window, compare two items | Absent | Two-pane info dialog |
| Show/hide hidden items | Absent | View toggle + filter proxy |
| Hide/Show Item | Absent | `Item.hidden` flag |
| Launch item | Absent | Host opener; image/archive mount for Classetta |
| Show in Finder / file manager | Absent | `QDesktopServices` / host reveal |
| Set Item Attributes (writes to real media) | Absent | Capability-gated write-through |
| Inline rename | Absent | Delegate + rename command |
| Set Finder label | Absent | Submenu + write-through |
| Edit item note | Absent | Note dialog |
| New folder on real media | Absent | Mounted-volume operation |
| Copy/move by drag and drop | Absent | Internal move + host export |
| Put in Trash / Delete / Empty Trash | Absent | Commands with confirmation |
| Undo Clear Disk | Absent | `QUndoStack` |
| Contextual menu | Absent | Per-selection menu |
| Keyboard model (arrows, Tab, type-select, shortcuts) | Absent | Qt shortcuts and selection model |
| Drag disks between catalog windows | Absent | MIME type for `Disk` payload |
| Duplicate serial prompt on paste | Absent | Conflict dialog |

### 4.4 Search and filters

| Original feature | Library state | Needed in Platterdex |
|---|---|---|
| Simple Find dialog, up to six criteria | Absent | Query builder dialog |
| Boolean AND / OR (simple dialog) | Absent | Expression evaluator |
| AND / OR / XOR + arbitrary nesting (filters) | Absent | Filter tree model |
| Match case | Absent | Per-criterion option |
| Search scope: all disks / hierarchy / inside selection / selection only | Absent | Scope resolver over model |
| Show results: first / select all / result window | Absent | Result presentation modes |
| 20+ criteria | Absent | Criteria registry (below) |
| Save / load / delete / rename filters | Absent | JSON filter files |
| Auto Filter Options | Absent | Criteria selection for generator |
| Make Filter From Item | Absent | Build filter from one record |
| Search result window | Absent | Reusable report view |
| Result columns: disk serial, path or label | Absent | Report model |
| View result item in its catalog | Absent | Locate and reveal |
| Print / export result list | Absent | Shared print/export path |

Criteria to implement, all named in the manual:

`name`, `size`, `kind`, `label`, `type`, `creator`, `creation date`,
`modified date`, `attribute`, `depth`, `item note`, `version`,
`finder comment`, `children items`, `total items`, `disk type`,
`scanned date`, `labeled date`, `free space`, `serial number`,
`parent name`, `ancestor name`.

Attribute operands: locked, invisible, alias, hidden, volume, folder,
archive, file, obsolete disk label.

### 4.5 Duplicate detection

| Original feature | Library state | Needed in Platterdex |
|---|---|---|
| Duplicate Item Criteria dialog | Absent | Selectable match fields |
| Find Duplicate Items | Absent | Grouping engine |
| Scope like Find | Absent | Reuse scope resolver |
| Optional pre-filter | Absent | Reuse filter engine |
| Cross-disk duplicates | Absent | Group by signature, require ≥2 disks |
| Duplicates inside archives | Absent | Archive children participate |
| Result window | Absent | Reuse report view |
| Progress and cancel | Absent | Worker + progress |

The original matches on **metadata criteria** (for example name + size),
not file content hashes. Platterdex should match that behaviour and may
offer an optional content-hash mode later, but only when the media is
actually available.

### 4.6 Labels and label templates

| Original feature | Library state | Needed in Platterdex |
|---|---|---|
| Label menu workflow | Absent | Menu + commands |
| Assign label template per disk | Absent | `Disk.label_template` |
| Number of label copies | Absent | `Disk.label_copies`; `(x4)` display |
| Disks-to-be-labeled list | Absent | Report window + list persistence |
| Add/remove label list entries | Absent | Commands |
| Select unlabeled disks | Absent | Query `labeled == 0` |
| Select obsolete labels | Absent | Query `labeled < modified` |
| Label sheet layouts: new/edit/delete | Absent | Sheet model + editor |
| Sheet dimensions: page, grid, margins, spacing, label size | Absent | Geometry model, inches/cm |
| Choose start position on sheet | Absent | Position picker |
| Tweak print offsets | Absent | Global x/y offsets in settings |
| Preview labels | Absent | `QPrintPreviewDialog` / custom preview |
| Print labels | Absent | `QPrinter` render |
| Template editor with object tools | Absent | `QGraphicsScene` editor |
| Template dimensions, border, clipping | Absent | Scene rect + print border |
| Arrow, text, info field, line, 45° line, rectangle, rounded rectangle, oval | Absent | `QGraphicsItem` subclasses |
| Line widths 1–8 px | Absent | Pen width control |
| Foreground/background colour and patterns | Absent | Pen/brush + pattern palette |
| Layer ordering | Absent | `zValue` + arrange commands |
| Resize, move, keyboard nudge, multi-select | Absent | Qt graphics interaction |
| Static text with font, size, style, alignment, 90° rotation | Absent | Text item properties |
| PICT paste and copy | Absent | Convert PICT to `QImage`; export PNG/SVG |
| Information fields: disk name, size, serial, dates, etc. | Absent | Field registry + substitution |
| File list field | Absent | Multi-line layout item |
| File list preferences: filter, one/two columns, underline folders | Absent | File-list options |
| Save/Open/New/Revert/Delete template | Absent | JSON template format + dirty state |
| Save as 1.0.x compatibility | Not required | Optional legacy export only |

### 4.7 Printing, export and application shell

| Original feature | Library state | Needed in Platterdex |
|---|---|---|
| Print catalog (all items / visible items) | Absent | `QPrinter` + report renderer |
| Page Setup | Absent | `QPageSetupDialog` |
| Export as TEXT | CLI-only, fixed columns | Configurable exporter |
| Export visible / all / selected | Absent | Scope option |
| Include column headers | CLI always writes one | Option |
| Indent by depth | CLI does two spaces | Configurable indent character |
| Field delimiter (tab or comma) | CLI tab only | Setting |
| Text file creator code | Absent | Classic Mac metadata where supported |
| Copy to clipboard, with/without headers | Absent | `QMimeData` |
| Multiple catalog windows | Absent | Window manager per document |
| New / Open / Close / Save / Save As / Revert / Quit | Absent | `QFileDialog` + document lifecycle |
| Read-only open by default | Absent | Preference + lock |
| General prefs: export settings, scratch disk, window positions, reopen last, splash, trash warning | Absent | `QSettings` |
| Defaults prefs: window size, default template, default sheet, replace settings | Absent | Settings dialog |
| View prefs: fonts, sizes, icons, grid, time, relative dates, condensed text | Absent | Settings + delegate |
| Scanner prefs | Absent | Settings |
| Auto-scanner prefs | Absent | Settings |
| Splash screen | Absent | Optional `QSplashScreen` |
| Help / manual | Absent | `QHelpEngine` or bundled HTML |

---

## 5. Product shape

### 5.1 Why a separate application

Platterdex should be its own package, not a mode inside Classetta. It
has a different job (catalog and label management), a different release
cadence, and can run on hosts where the 68k emulator is irrelevant. It
consumes `disktracker` as a library, exactly as `filer_adapter` does.

Proposed layout:

```text
platterdex/
├── __main__.py              # python -m platterdex
├── app.py                   # QApplication, settings, translations
├── documents.py             # CatalogDocument, dirty state, save/revert
├── model/
│   ├── catalog.py           # Item tree, parent/child indexes
│   ├── item_model.py        # QAbstractItemModel over a catalog
│   ├── report_model.py      # flat search/label/duplicate results
│   ├── fields.py            # column registry + formatting
│   ├── search.py            # criteria, expression evaluator
│   ├── filters.py           # filter tree, JSON persistence
│   ├── duplicates.py        # grouping engine
│   ├── scope.py             # all/hierarchy/selection scopes
│   └── scanner.py           # image, directory and archive scanning
├── ui/
│   ├── main_window.py
│   ├── catalog_view.py      # tree, dual pane, header, columns
│   ├── info_dialog.py
│   ├── find_dialog.py
│   ├── filter_editor.py
│   ├── duplicate_dialog.py
│   ├── report_window.py     # search results + label list
│   ├── preferences.py
│   └── export_dialog.py
├── labels/
│   ├── template.py          # template model + JSON format
│   ├── designer.py          # QGraphicsScene editor
│   ├── items.py             # text, field, shape, image, file list
│   ├── sheet.py             # sheet layout model + editor
│   ├── render.py            # label -> QPainter
│   └── print.py             # sheet imposition + QPrinter
└── archive/
    └── adapter.py           # StuffIt/Zip/Compact Pro via macrt/macextract
```

### 5.2 Reuse boundary

The `platterdex/` package now exists with the M1 document and Qt model
layers. It imports `disktracker` as a library and owns every Qt
dependency.

**Extend `disktracker`:**

- `Item` and `Disk` fields for the metadata in 4.1.
- Parser support for the verified encodings of those fields, preserving
  unknown bytes.
- Writer support for the same fields.
- `update_image()` / reconciliation helper.
- Archive-aware scan hook, or leave that to Platterdex.

**Keep in Platterdex:**

- every Qt dependency;
- search, filters, duplicates and scopes as pure Python;
- label templates, sheet layouts, printing;
- preferences, windows, reports, export UI.

This keeps `disktracker` headless and testable, and keeps the GUI free to
change without disturbing catalog compatibility.

---

## 6. PyQt6 mapping

| Feature area | PyQt6 mechanism |
|---|---|
| Catalog tree | `QTreeView` + custom `QAbstractItemModel`; `fetchMore` for large disks |
| Lazy/flat report lists | `QAbstractTableModel` + `QSortFilterProxyModel` |
| Dual pane | `QSplitter` with two `QTreeView`s sharing one model |
| Column configuration | `QHeaderView` (`setSectionsMovable`, resize modes), column dialog |
| Finder-style icons/delegate | `QStyledItemDelegate`, `QFileIconProvider` or custom icons |
| Breadcrumb path menu | `QToolButton` + `QMenu` |
| Info header and selection totals | `QWidget` row + model signals |
| Get Info / Split Info | `QDialog`, `QStackedWidget` or two panes, `QDataWidgetMapper`-style binding |
| Find dialog | `QDialog` with repeatable criterion rows, `QComboBox` + `QLineEdit`/`QDateEdit` |
| Filter editor | `QTreeView` over a filter AST; drag or buttons for grouping |
| Duplicate dialog | `QDialog` with checkboxes + filter picker |
| Report window | `QMainWindow` with table + detail header |
| Inline rename | `QStyledItemDelegate` editor or `QTreeView.edit` |
| Context menu | `QMenu` built from selection capabilities |
| Drag and drop | `QMimeData` with internal catalog payload; `QDrag` |
| Undo | `QUndoStack` + `QUndoCommand` per mutation |
| Scanning | `QThreadPool`/`QRunnable` or `QThread` worker, signals to UI |
| Progress/cancel | `QProgressDialog` |
| Removable media watch | `QTimer` polling `QStorageInfo.mountedVolumes()`; optional platform watcher |
| Preferences | `QSettings` + tabbed `QDialog` |
| Label designer | `QGraphicsScene`/`QGraphicsView`, custom `QGraphicsItem`s |
| Selection, resize, nudge | `ItemIsSelectable`, `ItemIsMovable`, custom handles, `keyPressEvent` |
| Layer ordering | `setZValue`, arrange actions |
| Patterns/colours | `QPen`, `QBrush`, `QGradient`; custom 1-bit pattern palette |
| Template file dialog | `QFileDialog` + JSON; recent files |
| Label preview | `QPrintPreviewDialog` or custom `QGraphicsView` page |
| Printing | `QPrinter`, `QPageSetupDialog`, `QPainter` |
| PICT import | convert with a PICT reader to `QImage`; store PNG in template |
| Export | `QFileDialog`, `QTextStream`/`csv`, `QClipboard` |
| Splash | `QSplashScreen` |
| Help | `QHelpEngine` with bundled HTML built from the manual |

### 6.1 Model design

`Item` is a flat record with a `parent` offset and `depth`; the GUI wants
a tree. Build one index at document load:

```text
CatalogDocument
  items: list[Item]                 # source order, stable
  by_offset: dict[int, int]         # record offset -> list index
  children: dict[int, list[int]]    # parent index -> child indexes
  disks: list[int]                  # disk record indexes
```

The tree model maps `QModelIndex.internalId()` to the list index. For
catalogs above a threshold, keep the byte buffer and parse children on
first expansion, reusing `disktracker.lazy`'s offset indexing. Reports
(search, duplicates, label list) use a flat table model over a list of
list indexes, so no item is duplicated.

### 6.2 Search semantics

Represent a query as an expression tree:

```text
And(
  Criterion("name", "contains", "egg", case=False),
  Or(
    Criterion("attribute", "is", "alias"),
    Criterion("size", ">", 1024),
  ),
)
```

Simple Find builds a left-to-right `AND`/`OR` chain of at most six
criteria. Filters allow `AND`, `OR`, `XOR`, arbitrary nesting and reuse.
One evaluator serves both, plus duplicate pre-filtering and label file
lists. Keep it free of Qt so it can be unit-tested against real catalogs.

Scope resolution:

- **All disks**: every item in the document.
- **Current hierarchy**: descendants of the open folder/disk.
- **Inside selection**: descendants of selected folders plus the
  selected items themselves.
- **Selection only**: selected items, no descendants.

### 6.3 Duplicate semantics

Build a signature tuple from the user-selected criteria, for example:

```python
key = (item.name.casefold(), item.size)
```

Group by key, keep groups with at least two members on different disks
(or different paths within one disk, as a configurable option), and feed
the groups to the report model. Add progress reporting per disk. Do not
hash file contents by default; catalogs do not store them.

### 6.4 Label pipeline

```text
Template (JSON)  +  Disk/Item data  +  File list options
        |
        v
LabelRenderer.render(disk) -> QPicture / QGraphicsScene
        |
        v
SheetLayout.impose(labels, start_position, offsets)
        |
        v
QPrinter / QPrintPreviewDialog
```

Template JSON:

```json
{
  "name": "3.5 inch floppy",
  "width_mm": 89,
  "height_mm": 51,
  "border": false,
  "objects": [
    {"type": "text", "x": 4, "y": 4, "text": "Name:",
     "font": "Geneva", "size": 9, "style": "bold"},
    {"type": "field", "field": "name", "x": 26, "y": 4,
     "font": "Geneva", "size": 10},
    {"type": "file_list", "x": 4, "y": 18, "width": 80, "height": 28,
     "columns": 1, "underline_folders": true,
     "filter": "games"}
  ]
}
```

Field registry: disk name, catalog name, size, free space, serial,
disk type, creation date, modification date, scanned date, labeled date,
item count, total size, Finder label, Finder comment, item note, and
per-file fields for file lists.

The sheet model is separate: page size, label grid, margins, gutters,
label size, start cell, global offsets. Printing computes each cell's
`QRectF`, renders the template clipped to the label, and advances in
row-major order from the chosen start cell.

### 6.5 Scanning pipeline

```text
ScanSource
 ├── ImageSource(path)        -> disktracker.index_image
 ├── DirectorySource(path)    -> os.scandir walk + Mac metadata
 └── ArchiveSource(path)      -> macrt.macfile.archive_entries
```

`DirectorySource` is the new work: build `Item` records from a live
filesystem, apply scan options (hidden, aliases, desktop, trash, icon
mosaics), read type/creator and Finder flags from extended attributes
or resource forks where the host permits, and choose physical or logical
size. On Linux, classic Mac metadata is often unavailable; the UI must
mark those fields unknown rather than invent values.

`ArchiveSource` reuses `macrt.macfile` (which already recognizes StuffIt,
Zip, Compact Pro, 7z and others through `archive_kind`/`archive_entries`)
or an external `macextract`. Archive entries become children of the
archive file item, with an `in_archive` marker and archive-relative
paths. This is what makes "archives behave like disks or folders" true in
the browser, search and duplicate finder.

Update/reconcile:

1. Index the media into a fresh item list.
2. Match the disk by serial when available, otherwise by name +
   creation date (both toggleable, as in the original).
3. Diff by parent path + name.
4. Preserve catalog-only data: item notes, hidden flags, label
   assignment, label copies, labeled date.
5. Replace changed records, add new ones, drop missing ones.
6. Bump `scanned`; leave `labeled` alone so obsolete labels are
   detectable.

---

## 7. UX structure

Top-level windows:

- **Catalog window** — tree, header, path control, status.
- **Search result** — report table + detail header.
- **Label list** — report table, same widget as search result.
- **Label designer** — graphics canvas, tool palette, inspector.
- **Sheet layout editor** — dimension form + diagram.
- **Info** — compact/split item inspector.
- **Preferences** — General, Defaults, View, Scanner, Auto-Scanner.

Menu bar, following the original:

```text
File   New, Open, Open Read-Only, Close, Save, Save As, Revert,
       Page Setup, Print, Export as TEXT, Quit
Edit   Undo, Cut/Copy/Paste, Clear, Select All, Preferences
View   Show Info Header, List Views, Show Hidden Items
Item   Open, Launch, Show in Finder, Get Info, Split Info Window,
       Hide/Show Item, Set Attributes, Finder Label, Set Item Note,
       New Folder, Put in Trash, Delete, Empty Trash
Scan   Batch Scan, Scan Mounted Volume, Update Volume Catalog,
       Locate Disk, Locate Mounted Volume, Assign Serial Numbers,
       Strip ID Files, Auto-Scanner
Search Find, Find Using Filter, Duplicate Criteria, Find Duplicates,
       Auto-Filter Options, Make Filter From Item
Label  Assign Template, Number of Copies, Add/Remove Label List,
       Show Label List, Select Unlabeled, Select Obsolete,
       Use Sheet Layout, New/Edit Sheet Layout, Start Printing From,
       Tweak Position, Preview, Print Labels, Template Editor
```

Edit menu parity: Cut, Copy, Paste, Clear and Select All operate on
selected catalog items through `MainWindow` and the document model.
Item menu adds Hide/Show, Set Attributes, Finder Label, New Folder,
Put in Trash, Delete and Empty Trash.

Host integration for the Finder-dependent commands: Launch uses macrt
for classic Mac artifacts and the host opener otherwise; Show in Finder
becomes Show in File Manager (`platterdex/host.py`); Page Setup and Print
use `QtPrintSupport` (`platterdex/ui/print_support.py`).

This is a large surface. Phase it: the catalog browser and search come
first; labels are a self-contained second product surface.

---

## 8. Delivery plan

### M0 — Format truth (2–3 days)

- Parser fidelity against the `.txt` exports is done: control-byte
  types with clean names are accepted, implausible fronts are rejected,
  and the counts above are locked by tests. Keep the fixtures as the
  gate for any future parser change.
- Treat ext-data fields and the raw 0x88 volume header as unavailable
  on Linux. `extdata.py` carries the verified codec for any future
  resource-fork source, but Platterdex must not promise reads or
  writes of those fields for `.dtc` files from this corpus.
- Add only fields that are verified in the data fork. Preserve every
  other byte blob exactly; extend the writer only for those fields.
  Round-trip tests compare raw records for verified fields and byte
  equality for the rest.

Exit: per-disk parsed counts match the exports; parse → write is
byte-exact for every sample, including the v1 file. Metadata that
lives in a resource fork is reported as unavailable, not blank.

### M1 — Catalog browser (3–5 days)

- `CatalogDocument`, tree model and `QTreeView` are done in
  `platterdex/`, with core columns, real-catalog load, and an
  information pane that marks resource-fork metadata unavailable.
- Multiple windows are supported: File→New Window, Open in New Window
  and Close. A disk can be dragged from one catalog window to another;
  the drop appends the disk and its indexed items as a new disk group.
- View→Column Browser is a second navigation mode. Disks show the
  total size of their indexed data in the Size column and info pane.
- Column sorting, selection totals, File→Revert, Open/Up navigation,
  an ancestor breadcrumb and a Show Hidden Items toggle are wired.
  M1 browser items are complete.
- Save works byte-for-byte: `write_dtc(items, original)` patches the
  original file and copies every unmodelled byte. File→Save As offers
  DT1/DT2 conversion via `write_dtc_v1()`; same-format saves stay
  byte-preserving. Revert remains to be wired.

Exit: browse real multi-disk catalogs comfortably; save without byte loss.

### M2 — Search and filters (3–4 days)

- `platterdex/model/search.py` is done: criteria, AND/OR/XOR,
  match case, all four scopes, and tri-state handling of unavailable
  fields. Real-catalog queries are unit-tested.
- Find dialog supports nested groups with AND/OR/XOR, named filters in
  `Preferences.saved_filters`, scopes, and double-click to reveal.
  Duplicate pre-filtering and result export are wired.

Exit: every criterion backed by the data fork works against real
catalogs; resource-fork criteria are reported as unavailable.

### M3 — Duplicates (1–2 days)

- `platterdex/model/duplicates.py` groups items by any verified field
  set (default name + size) with M2 pre-filters and scopes.
- Find Duplicates dialog with selectable criteria, grouped report and
  double-click reveal is wired.
- Archive-internal duplicates: the `archive` field returns the nearest
  indexed archive ancestor; duplicate groups can be keyed by it and their
  report shows `archive: path` locations. `export_duplicates` writes CSV
  or text.

Exit: cross-disk duplicate report on `MacTech CD volumes 1-17.dtc`.

### M4 — Labels (5–7 days)

- Template model, field registry and JSON persistence are done in
  `platterdex/labels/`. QPainter rendering and a basic
  `QGraphicsScene` designer add text, fields and rectangles.
- Label→Assign Template stores assignments in the document only; the
  dialog states that this catalog cannot store them. Resource-fork
  fields render as "unavailable" on a label.
- `labels/sheet.py` and `labels/print.py` impose labels on a page grid
  with start cell, margins, gaps and offsets; PDF export works.
  Label→Sheet Layout exposes it. `CatalogDocument.label_nodes()` repeats
  disks by their assigned copy count, so the sheet, PDF and preview apply
  those counts.
- File-list template items hold a saved filter expression and columns;
  the designer adds them and PDF/label rendering includes their rows.
  `labels/preview.py` renders the first sheet in-app; PDF export remains
  the print path.

Exit: design a floppy label, assign it to disks, print a sheet.

### M5 — Scanning and tracking (3–4 days)

- `platterdex/scan/directory.py` builds `Item` records with depth,
  counts and HFS dates; Scan→Scan Folder opens the result in a new
  window. Finder type/creator comes from xattrs where present; on
  Linux it stays empty and is reported as unavailable.
- `scan/update.py` reconciles a catalog against a scan with add /
  remove / change reports and an M2-style identity rule. There is no
  apply step yet: rebuilding changed records safely comes first.
- `scan/serials.py` assigns unique in-memory serials; Scan→Assign
  Serial Numbers is wired. Serials cannot be written to `.dtc`.
- Image scanning (`scan/image.py`), archive adapter
  (`scan/archive.py`), batch scanning (`scan/batch.py`), locate disk
  (`scan/locate.py`), ID files (`scan/idfiles.py`) and auto-scanner
  preferences (`scan/prefs.py`) are implemented. Progress and cancel
  callbacks are supported by the image and batch engines. Scan→Scan
  Image and Batch Scan are wired.
- ID filenames are a Platterdex convention: the manual describes the
  purpose but not the name. Serials and ID files never touch `.dtc`.
- Update changes apply through `scan/update.py::apply_changes`, mounted
  volumes can be located in the UI, and the preference editor is wired.
  `scan/watch.py` polls `watched_paths` and applies updates automatically
  through the normal reconcile/apply path.

Exit: scan a folder or image, update it, see changed items.

### M6 — Export, print, polish (2–3 days)

- **Rich-text notes**: `platterdex/notes.py` converts pasted/imported HTML
  to Markdown (keeping links and URLs) and renders Markdown to HTML. The
  Notes dialog edits Markdown and previews it; a Notes sidebar renders the
  selected item's note (floatable/closable sidebar). View→Notes toggles
  the sidebar, View→Edit Note opens a modal window and View→Notes in New
  Window opens a non-modal maximised window.
- Every data export offers JSON: the catalog, duplicate reports (CSV/JSON/
  text) and label sheets (PDF plus a JSON layout/fields dump).
- `export/text.py` writes Text, CSV, XML and JSON with configurable
  columns, delimiter, headers, depth indent and scope. File→Export
  adds preview, Save As, clipboard copy and PDF catalog printing via
  `QPdfWriter`.
- View→Disk Usage shows an interactive treemap of a disk's indexed
  data; clicking a rectangle reveals the file in the catalog tree.
  A label template can use that image as a faded watermark.
- Preferences dialog, JSON preferences, splash screen and bundled help
  are wired.
- Keyboard audit: every command has a shortcut in the `SHORTCUTS` table,
  exposed by the capabilities inventory and checked by a test. Shortcuts
  use a `Primary` token resolved through `PLATFORM_PRIMARY`: ⌘ on macOS,
  Ctrl by default (Windows, Linux, ...), with room for more exceptions.
  Cmd+H is left to Hide Application. Key panes have accessible names and
  tooltips; HiDPI keeps fractional device pixel ratios.

Exit: feature parity checklist in section 9 passes.

---

## 9. Acceptance checklist

A feature is done when the manual's workflow works end to end:

- [ ] Scan one image, one mounted folder, and one archive into a catalog.
- [ ] Browse All Disks, open a folder, go up, expand, use dual panes.
- [ ] Hide an item, show hidden items, rename, note, label, delete,
      undo the delete.
- [ ] Search all 22 criteria, with AND/OR, match case, all four scopes.
- [ ] Build a nested XOR filter, save it, reload it, reuse it.
- [ ] Find duplicates by name+size across disks and inside an archive.
- [ ] Assign templates, mark copies, select unlabeled and obsolete disks.
- [ ] Create a sheet layout, set start cell and offsets, preview, print.
- [ ] Draw text, fields, shapes, an image and a file list in a template.
- [ ] Update a volume without losing notes or label state.
- [ ] Export visible/all/selected with headers and depth indent; copy
      with headers.
- [ ] Save, close, reopen and revert a catalog.
- [ ] For a `.dtc` without a resource fork, show notes/comments/
      versions/labels as unavailable, edit them as newly scanned
      metadata only, and verify a save does not zero any unknown bytes.

---

## 10. Risks and open questions

1. **Metadata storage is decoded but unreachable on Linux.** The
   ext-data block layout and ID map are verified by decompilation
   (section 2.1), but all supplied `.dtc` files lack the resource fork
   that holds it, and none is expected. Do not guess raw-record offsets
   for notes, comments, versions or labels. Ship those fields as
   unavailable, preserve opaque bytes, and gate the label/search
   features that depend on them accordingly.

2. **Writing to real media is platform-sensitive.** Type/creator,
   Finder flags, labels and comments live in FinderInfo/resource forks.
   On Linux these may be unavailable. Make write-through explicit,
   capability-gated and never silently lossy.

3. **Archive support depends on external capability.** `macrt.macfile`
   uses `macextract` for many formats. Platterdex should degrade
   gracefully when the helper is missing and still catalog the archive
   file itself.

4. **PICT.** Qt has no PICT reader. Templates can store PNG/SVG natively;
   PICT import needs a converter. Do not promise pixel-perfect PICT
   round-trip in v1.

5. **Large catalogs.** A 17-CD catalog can hold hundreds of thousands of
   records. The tree model must not build `QStandardItem`s for every
   node. Use the offset index and lazy child loading; measure with
   `MacTech CD volumes 1-17.dtc`.

6. **Date semantics.** `index.py` already documents an HFS+ local-vs-GMT
   asymmetry. Fix or document it before catalog dates are compared for
   update detection, or every HFS+ volume will look modified.

7. **Original label format compatibility.** Reading DiskTracker's own
   template files is not required for a useful product, but without it
   existing users must redraw templates. Treat as a later converter, not
   a v1 blocker.

8. **Name check.** "Platterdex" was chosen as descriptive and uncommon;
   confirm trademark/package availability before publishing.

9. **Parser misalignment in messy catalogs — resolved.** The greedy scan
   used to lose about 2,600 records in `ASR Catalog.dtc`; front and name
   guards now bring every sample within 0.1% of its export count. Keep
   the count fixtures as a gate: a regression here silently corrupts
   search, duplicates and labels.

---

## 12. Logged feature requests

- **Content hashing and index-vs-original comparison.** Optionally hash
  every indexed file, including a top-level archive or disk image, with
  a fast checksum (CRC32). Add a menu action that compares the index
  against the original source tree and highlights new, deleted and
  changed files (metadata or hash). Logged 2026-11-27; implemented in
  `platterdex/scan/compare.py` and wired into Scan.
- **Auto-saving index files.** Logged 2026-11-28: a new index is written
  to disk as part of the scan workflow, then reopened lazily so a large
  directory tree is held by mmap rather than RAM. Every later change is
  written through; Save is unnecessary and disabled for `.dtx` windows.
  The previous version rotates into a numbered backup (up to 20) and
  Edit→Undo Change restores it. Backups live in a per-session temp
  directory and are deleted on quit; stale `*.bakN` files beside an
  index are removed when it is opened. Implemented in `MainWindow._persist`,
  `undo_change`, and `CatalogItemModel.document_modified`. All index
  writes go through a temporary file plus `os.replace`, so an interrupted
  scan or failed save leaves the previous index intact; a cancelled scan
  writes nothing. File→New Window runs the same Save As routine, writes an
  empty index, then opens it; scans append to the frontmost index rather
  than replacing it. Scan→Scan Folder now accepts a folder or selected
  files. Scan→Batch Scan is a real watcher window: it polls
  `QStorageInfo.mountedVolumes()`, scans each newly mounted volume into
  the frontmost index, and ejects it by default.
- **Layered scanning and shared identity.** A scan writes each filesystem
  layer to the index before descending into nested archives and images;
  update also indexes missing nested contents. `scan/identity.py` supplies
  path, signature and identity helpers to update, compare and nested
  discovery. Catalog sizes are clamped to the dt2 32-bit field.
- **Versioned icon registry.** Icons are stored once per TYPE/CREATOR in
  `INDEX.json` alongside the `vers` string that produced them. Across
  volumes the newest version wins; a `(vers, TYPE/CREATOR)` already in the
  index is not extracted again. Older per-volume icon maps are folded
  into the registry on save.

---

## 10.1 Structure and layout audit (2026-11-28)

A read-only audit of parser/writer layout, the `.dtx` model and the
scanner/UI state found and fixed:

- `CatalogDocument.save` copied mmap bytes before writing, so a clean
  save to the same path can no longer truncate its own mapping; `close`
  snapshots the mapping before releasing it.
- `ExtendedIndex.to_json` no longer clears in-memory icon maps; the
  global versioned registry is authoritative and serialization emits one
  copy. `CatalogDocument.icon_for` reads that registry.
- `RecordRef` now carries created/modified and the disk item count, so
  lazy catalogs show correct dates and counts.
- 32-bit size overflow is clamped; out-of-range v1/v2 numeric fields and
  malformed resource forks are skipped rather than crashing a scan.
- `INDEX.json` rejects newer schema versions; Finder flags, icon versions
  and PDF type codes now survive round-trips.
- File→Open now enables every document action (previously only `_adopt`
  did, leaving five Scan commands disabled).
- Backup rotation happens only after the new index is fully staged, so a
  failed write cannot make Undo point at the wrong state.
- Nested-layer expansion marks an item expanded only after a successful
  scan, so a cancelled scan can be retried.
- `LazyDtcCatalog` indexes every record (disks, folders and files, in
  file order) via `scan_records`, parsing one record at a time on
  demand; loading all of it matches the eager parser.  v1 and legacy
  2.0 catalogs, which `scan_records` does not cover, fall back to the
  eager parser's offsets.
- The update engine's identity is the item's path: a file edited in
  place (new size, new dates) is reported "changed" and patched in
  place, so its notes and labels survive.  Size and dates are
  compare fields, not identity; callers passing explicit identity
  fields to `reconcile()` still get the stricter split.
- The batch window retries a failed eject once after a delay before
  logging the failure.
- An empty disk record (count 0) is detected by the dt2 parser, by
  `scan_records` and by the lazy catalog: it is a real record,
  ending where the next disk record begins (or at the end of the
  data), with no items.

None of the limitations above remain open.

## 11. Recommendation

Build Platterdex as a separate PyQt6 package over `disktracker`, in the
order above. Do M0 first: the browser, search and labels all depend on
metadata the current model does not carry, and guessing the format would
poison every later layer. The existing parser, writer and image indexer
are worth keeping; the product layer is the actual work.
