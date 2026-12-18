# Classetta

Classetta is a runtime for classic Mac OS (System 1–7) applications that brings them to modern desktops as native windows. It runs an application's original 68k code on an emulated CPU, intercepts its system calls, and handles them using a Python-based Toolbox while Qt renders the windows, menus, and controls.

No disassembly or manual translation is needed: programs run as they did on a Macintosh, allowing classic apps, disk images, and offline catalogs to sit comfortably alongside your regular desktop apps.

---

## What it does

- **Run classic Mac applications:** TeachText, Microsoft Excel, MacWrite, MacPaint and Word 1.0 from 1984, games such as Creepy Castle and Glider+, and many more from the 1984–1992 era. Each one gets its own window on your desktop next to your other programs.
- **Browse disk images and archives:** Mount `.dsk`, `.img`, `.iso`, `.dmg`, `.moof`, `.sit`, `.hqx` and dozens of other formats as disks or folders. Double-click through archives-within-archives, extract files, or launch applications directly.
- **Keep offline media catalogs:** Platterdex, the built-in DiskTracker-compatible catalog browser, opens `.dtc`, `.dt1` and `.dtx` indexes of disks you no longer have mounted. Search by name, size, type, creator, label, note or version, with boolean filters and saved searches.
- **Print and export catalogs:** Page Setup and Print render catalogs to your host's printer or to PDF. Export lists as Text, CSV, XML or JSON.
- **Save virtual drives to disk:** `--dump-volume` writes the emulated startup disk's complete contents to a raw HFS image when an application quits, so anything created or changed inside can be inspected later.

---

## Quick Start

```sh
# Install dependencies and package in editable mode
python -m pip install -e .

# Run a test application to verify your setup
python -m macrt tests/apps/Hello.bin
```

To run your own classic Mac software or disk images:

```sh
python -m macrt App.bin             # Run a MacBinary or BinHex application
python -m macrt "System 6.0.8.dsk"  # Mount a disk image in a Filer window
python -m macrt Catalog.dtc         # Open an offline DiskTracker catalog
python -m macrt App.bin --dump-volume out.dsk   # Save the virtual drive to an HFS image on quit
python -m macrt App.bin --boot-image Boot.dsk   # Load a disk image as the boot drive (Macintosh HD)
```

---

## Key applications bundled with Classetta

- **macrt** — the classic Mac runtime. Runs 68k applications, mounts disk images, opens archives.
- **Platterdex** — the DiskTracker catalog browser (`python -m platterdex.app`). Browse offline media catalogs, search, label, print and export.
- **disktracker** — the standalone DiskTracker catalog library (`python -m disktracker`). Read, write and build `.dtc`/`.dt1` catalogs from disk images.

---

## Documentation

For comprehensive guides, see the [documentation index](docs/README.md):

- **[Running Mac Applications](docs/running-apps.md):** Installation, disk preparation, command-line options, and troubleshooting.
- **[Titles Tried So Far](docs/titles.md):** Compatibility list of classic software tested with Classetta.
- **[Disk Images & Archives](docs/disk-images.md):** Supported file formats and filesystem handling.
- **[What Works](docs/toolbox.md):** Overview of implemented Toolbox and Operating System managers.
- **[Agent & Programmatic Guide](docs/agent-api.md):** Headless and programmatic operation for automated agents.
- **[Technical Architecture & Dev Log](docs/architecture.md):** Deep dive into the emulator, trap dispatcher, and internal design.
