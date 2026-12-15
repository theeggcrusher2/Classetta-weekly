"""
Two small guest apps that drive the chrome through the Toolbox, written
the way a classic Mac program is: set up menus, open a window, then sit in
a WaitNextEvent loop handling FindWindow part codes.  Nothing on screen
reacts to a click unless the guest asks it to.

    python -m macrt                          # host windows, global menu bar
    python -m macrt --menubar window         # menu bar under each title bar
    python -m macrt --host screen            # everything inside one Mac screen

Or run a real 68k application instead (see docs/running-apps.md):

    python -m macrt App.bin                  # MacBinary, BinHex, AppleDouble…
    python -m macrt Disk.dsk                 # a Filer window; double-click to run
    python -m macrt Disk.dsk --tree          # the PlatterDex tree/column window instead
    python -m macrt "System 6.0.8.dsk" --app TeachText
    python -m macrt One.bin Two.hqx          # several, side by side
    python -m macrt App.hqx --list           # just list its resources
    python -m macrt App.bin --view           # show its resources; don't run its code
    python -m macrt App.bin --filer          # show it in a Filer window instead
    python -m macrt App.bin --trace-traps    # log every trap it calls
    python -m macrt App.bin --system System  # with a real System file
    python -m macrt App.bin --inject doc.txt:Note.txt --dump-volume out.dsk
                                              # put a file on Macintosh HD and
                                              # save that disk when the app quits
    python -m macrt App.bin --save-dir        # print where App's saves live, and exit
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import re
import signal
import sys
import time
from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from .m68k.segload import has_code, has_powerpc_code, why_no_code
from .macfile import (ArchiveFolder, ContainerFolder, HostFolder, MacFile, alias_open,
                      archive_entries, archive_file, container_kind, is_alias,
                      is_control_panel, launch_target, open_application, open_disks)
from .prefs import (MOUNT_RO, MOUNT_RW, default_prefs_path, parse_os_version, read_mounts,
                    write_mounts)
from .pef import find_pef_container
from .resfork import is_fork
from .toolbox import constants as k
from .toolbox.api import Toolbox
from .toolbox.system import MODELS
from .toolbox.events import parse_start_time
from .toolbox.types import Rect
from .ui.display import ROW_BYTES, Display, DisplayConfig, row_bytes_ok
from .ui.filer import FilerOptions
from .viewer import describe, viewer_main

# No "(" in these: AppendMenu reads it as "disable this item", as on a Mac.
WINDOW_KINDS = [
    ("Document", k.zoomDocProc, True),
    ("No-Grow Document", k.zoomNoGrow, True),
    ("Plain Document", k.documentProc, True),
    None,
    ("Modal Dialog — dBoxProc", k.dBoxProc, False),
    ("Plain Box — plainDBox", k.plainDBox, False),
    ("Shadow Box — altDBoxProc", k.altDBoxProc, False),
    ("Movable Modal", k.movableDBoxProc, False),
    None,
    ("Desk Accessory — rDocProc", k.rDocProc, True),
]


def lo_word(x: int) -> int:
    return x & 0xFFFF


def hi_word(x: int) -> int:
    v = (x >> 16) & 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


class Sampler:
    """Opens one of every window kind and reports what it's sent."""

    APPLE, FILE, EDIT, WINDOWS = 128, 129, 130, 131

    def __init__(self, tb: Toolbox):
        self.tb = tb
        self.info: dict = {}      # window -> lines it displays
        self.count = 0
        self.last_key = "(none yet)"
        self.quit = False

    def run(self):
        tb = self.tb
        apple = tb.NewMenu(self.APPLE, k.APPLE_MENU_TITLE)
        tb.AppendMenu(apple, "About Sampler…;(-")
        file = tb.NewMenu(self.FILE, "File")
        tb.AppendMenu(file, "New/N;Close/W;(-;Quit/Q")
        edit = tb.NewMenu(self.EDIT, "Edit")
        tb.AppendMenu(edit, "(Undo/Z;(-;(Cut/X;(Copy/C;(Paste/V;(Clear")
        kinds = tb.NewMenu(self.WINDOWS, "Windows")
        tb.AppendMenu(kinds, ";".join(kind[0] if kind else "(-" for kind in WINDOW_KINDS))
        for m in (apple, file, edit, kinds):
            tb.InsertMenu(m, 0)
        tb.DrawMenuBar()
        self.open_window(0)
        while not self.quit:
            got, ev = tb.WaitNextEvent(k.everyEvent, 30)
            if got:
                self.handle(ev)

    def open_window(self, index: int):
        name, proc_id, go_away = WINDOW_KINDS[index]
        self.count += 1
        off = 22 * (self.count % 8)
        boxed = proc_id in (k.dBoxProc, k.plainDBox, k.altDBoxProc, k.movableDBoxProc)
        w, h = (300, 120) if boxed else (340, 200)
        bounds = Rect.from_xywh(40 + off, 70 + off, w, h)
        title = "" if proc_id in (k.dBoxProc, k.plainDBox, k.altDBoxProc) else (
            f"Untitled {self.count}" if index == 0 else name)
        win = self.tb.NewWindow(bounds, title, True, proc_id, go_away=go_away)
        lines = [f"{name}", f"procID {proc_id}"]
        if not go_away:
            lines.append("Click inside to close.")
        self.info[win] = lines

    def draw(self, win):
        tb = self.tb
        tb.SetPort(win)
        r = win.content
        tb.EraseRect(Rect(0, 0, r.height, r.width))
        v = 22
        for line in self.info.get(win, []) + [f"Last key: {self.last_key}",
                                              f"Size: {r.width} x {r.height}"]:
            tb.MoveTo(12, v)
            tb.DrawString(line)
            v += 16
        tb.DrawGrowIcon(win)

    def handle(self, ev):
        tb = self.tb
        if ev.what == k.mouseDown:
            part, win = tb.FindWindow(ev.where)
            if part == k.inMenuBar:
                self.do_menu(tb.MenuSelect(ev.where))
            elif part == k.inDrag:
                tb.DragWindow(win, ev.where, None)
            elif part == k.inGoAway:
                if tb.TrackGoAway(win, ev.where):
                    self.close(win)
            elif part in (k.inZoomIn, k.inZoomOut):
                if tb.TrackBox(win, ev.where, part):
                    tb.ZoomWindow(win, part, False)
            elif part == k.inGrow:
                size = tb.GrowWindow(win, ev.where, Rect(80, 120, 2000, 2000))
                if size:
                    tb.SizeWindow(win, lo_word(size), hi_word(size), True)
            elif part == k.inContent:
                if win is not tb.FrontWindow():
                    tb.SelectWindow(win)
                elif not win.go_away:
                    self.close(win)
        elif ev.what in (k.keyDown, k.autoKey):
            ch = chr(ev.message & 0xFF)
            if ev.modifiers & k.cmdKey:
                self.do_menu(tb.MenuKey(ch))
            else:
                self.last_key = f"{ch!r} (key code 0x{(ev.message >> 8) & 0xFF:02X})"
                front = tb.FrontWindow()
                if front is not None:
                    self.draw(front)
        elif ev.what == k.updateEvt:
            tb.BeginUpdate(ev.message)
            self.draw(ev.message)
            tb.EndUpdate(ev.message)
        elif ev.what == k.activateEvt:
            tb.SetPort(ev.message)
            tb.DrawGrowIcon(ev.message)

    def close(self, win):
        self.info.pop(win, None)
        self.tb.DisposeWindow(win)

    def do_menu(self, result: int):
        tb = self.tb
        menu, item = hi_word(result), lo_word(result)
        if menu == self.APPLE and item == 1:
            self.about()
        elif menu == self.FILE:
            if item == 1:
                self.open_window(0)
            elif item == 2:
                front = tb.FrontWindow()
                if front is not None:
                    self.close(front)
            elif item == 4:
                self.quit = True
        elif menu == self.WINDOWS:
            self.open_window(item - 1)
        tb.HiliteMenu(0)

    def about(self):
        win = self.tb.NewWindow(Rect.from_xywh(120, 120, 280, 90), "", True, k.dBoxProc,
                                go_away=False)
        self.info[win] = ["Sampler", "A macrt chrome demo.", "Click inside to close."]


class Ticker:
    """A second app, so there is something to switch to."""

    APPLE, FILE, OPTIONS = 128, 129, 130

    def __init__(self, tb: Toolbox):
        self.tb = tb
        self.seconds = True

    def run(self):
        tb = self.tb
        apple = tb.NewMenu(self.APPLE, k.APPLE_MENU_TITLE)
        tb.AppendMenu(apple, "About Ticker…;(-")
        file = tb.NewMenu(self.FILE, "File")
        tb.AppendMenu(file, "Quit/Q")
        self.options = tb.NewMenu(self.OPTIONS, "Options")
        tb.AppendMenu(self.options, "Show Seconds!\x12")
        for m in (apple, file, self.options):
            tb.InsertMenu(m, 0)
        tb.DrawMenuBar()
        sw = tb.ScreenBounds().right
        win = tb.NewWindow(Rect.from_xywh(max(sw - 230, 420), 90, 180, 60), "Ticker", True,
                           k.noGrowDocProc)
        shown = ""
        while True:
            got, ev = tb.WaitNextEvent(k.everyEvent, 20)
            now = time.strftime("%H:%M:%S" if self.seconds else "%H:%M")
            if ev.what == k.updateEvt:
                tb.BeginUpdate(ev.message)
                shown = ""
                tb.EndUpdate(ev.message)
            elif ev.what == k.mouseDown:
                part, w = tb.FindWindow(ev.where)
                if part == k.inMenuBar:
                    if self.do_menu(tb.MenuSelect(ev.where)):
                        return
                elif part == k.inDrag:
                    tb.DragWindow(w, ev.where, None)
                elif part == k.inGoAway and tb.TrackGoAway(w, ev.where):
                    return
                elif part == k.inContent and w is not tb.FrontWindow():
                    tb.SelectWindow(w)
            elif ev.what == k.keyDown and ev.modifiers & k.cmdKey:
                if self.do_menu(tb.MenuKey(chr(ev.message & 0xFF))):
                    return
            if now != shown:
                shown = now
                tb.SetPort(win)
                tb.EraseRect(Rect(0, 0, 60, 180))
                tb.MoveTo(56 if self.seconds else 70, 34)
                tb.DrawString(now)

    def do_menu(self, result: int) -> bool:
        menu, item = hi_word(result), lo_word(result)
        quit_ = menu == self.FILE and item == 1
        if menu == self.OPTIONS and item == 1:
            self.seconds = not self.seconds
            self.tb.CheckItem(self.options, 1, self.seconds)
        self.tb.HiliteMenu(0)
        return quit_


def sampler_main(tb: Toolbox):
    Sampler(tb).run()


def ticker_main(tb: Toolbox):
    Ticker(tb).run()


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="macrt", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", choices=["desktop", "screen"], default="desktop",
                    help="Mac windows as host windows, or inside one emulated screen")
    ap.add_argument("--menubar", choices=["global", "window"], default="global",
                    help="one bar for the front app, or one under each window's title bar")
    ap.add_argument("--size", default=None, help="Mac screen size, e.g. 640x480")
    ap.add_argument("--speed", type=float, default=None, metavar="N",
                    help="run 68k code at about N times a Mac Plus's speed, for games that "
                         "run as fast as the processor goes (default: as fast as it goes)")
    ap.add_argument("--model", choices=list(MODELS), default="plus",
                    help="the Mac it says it is: a Mac Plus's 68000, a Mac II's 68020 and "
                         "68881, a Mac IIx's 68030 and 68882, or a Mac IIci's 68030 with "
                         "32-bit addressing, for programs that need one (default: plus)")
    ap.add_argument("--os-version", type=parse_os_version, metavar="VERSION", default=None,
                    help="the System version to report, e.g. 9.2.2 on a PPC Mac or 7.5.5 "
                         "on a 68k one (default: the model's)")
    ap.add_argument("--depth", type=int, choices=[1, 2, 4, 8, 16, 32], default=None,
                    help="with --model ii or iix, the screen's bits a pixel: 1 for black and "
                         "white, 2 to 8 for colours by a colour table, 16 and 32 for direct "
                         "colour (default: 8)")
    ap.add_argument("--row-bytes", type=int, metavar="N", default=None,
                    help="how many bytes apart the screen's rows are at the depth it starts "
                         "at (and at another, as many pixels apart), for a program that writes "
                         "to the screen taking them to be so many rather than asking QuickDraw "
                         "(default: as few as a row needs)")
    ap.add_argument("--no-sound", action="store_true",
                    help="don't play the Mac's sound on the host's sound output")
    ap.add_argument("--record-sound", metavar="FILE.wav",
                    help="write the Mac's sound to a WAV file as it plays")
    ap.add_argument("--classic-menus", action="store_true",
                    help="press-drag-release only (no sticky menus)")
    ap.add_argument("--rainbow", action="store_true", help="System 7 color apple")
    ap.add_argument("--single", action="store_true", help="launch only the Sampler")
    ap.add_argument("file", nargs="*",
                    help="Mac applications to run instead of the demo, side by side: "
                         "MacBinary, BinHex, AppleSingle/Double, emulator side files, or "
                         "disk images (HFS or MFS; raw, DiskCopy 4.2 or MOOF); an image "
                         "with no --app opens in a Filer window to pick from, and is "
                         "in a drive as well")
    ap.add_argument("--app", metavar="NAME", action="append", default=[],
                    help="which application on a disk image (its name or Mac path), or "
                         "a document, to launch the application that made it with it; "
                         "repeat it to run several")
    ap.add_argument("--memory", type=int, default=None, metavar="K",
                    help="give the application K kilobytes of memory, in place of what its "
                         "SIZE resource asks for, as the memory size in the Finder's Get "
                         "Info does; a control panel's is for the application it launches "
                         "from its own file")
    ap.add_argument("--list", action="store_true", help="list the file's resources and exit")
    ap.add_argument("--view", action="store_true",
                    help="show the application's menus, windows and dialogs from its "
                         "resources instead of running its code")
    ap.add_argument("--filer", action="store_true",
                    help="show a file in a Filer window instead of running it")
    ap.add_argument("--tree", action="store_true",
                    help="browse disks and folders in the PlatterDex tree/column "
                         "window (with its sidebar docks) instead of classic Filer "
                         "windows; opening an item still runs it in the guest")
    ap.add_argument("--trace-traps", action="store_true",
                    help="log every Toolbox and OS trap the application calls")
    ap.add_argument("--record-traps", metavar="FILE.jsonl",
                    help="record every trap the application calls to a JSONL "
                         "file (word, program counter, kind), for replay "
                         "comparison with TraceSink")
    ap.add_argument("--system", metavar="FILE",
                    help="a real System file, or a disk image holding one, in place of the "
                         "built-in empty one")
    ap.add_argument("--inject", metavar="FILE[:NAME]", action="append", default=[],
                    help="copy a host file onto the boot volume (Macintosh HD) before "
                         "launching; repeat it to add several")
    ap.add_argument("--dump-volume", metavar="IMAGE.dsk",
                    help="write the boot volume to a raw HFS disk image when the app exits")
    ap.add_argument("--dump-all-volumes", metavar="DIR",
                    help="write every mounted volume to a raw HFS image in DIR when the app exits")
    ap.add_argument("--boot-image", metavar="IMAGE.dsk",
                    help="load a disk image into memory as the boot drive (Macintosh HD) "
                         "instead of the empty startup disk; its contents are the system "
                         "and everything the application sees on the boot volume")
    ap.add_argument("--start-time", metavar="TIME",
                    help="start the Mac's clock at TIME instead of the host's: a date "
                         "like 1990-01-01T12:00:00, or Mac seconds since 1904; its ticks "
                         "then count up from there in whole ticks")
    ap.add_argument("--prefs", metavar="FILE",
                    help="per-application preferences to read (macrt.prefs): SystemVersion "
                         "and Gestalt overrides by [APPL.type.creator] section, applied at "
                         "each launch; an alert requiring a newer system saves that version "
                         "here and restarts (default: macrt.prefs in macrt's data folder)")
    ap.add_argument("--mount", action="append", default=[], metavar="IMAGE.dsk",
                    help="mount a disk image read-write (repeatable; ROMAW-style mount "
                         "discipline: never launch an executable from a mounted volume)")
    ap.add_argument("--mount-ro", action="append", default=[], metavar="IMAGE.dsk",
                    help="mount a disk image read-only and locked (repeatable)")
    ap.add_argument("--mount-rw", action="append", default=[], metavar="IMAGE.dsk",
                    help="mount a disk image read-write (repeatable)")
    ap.add_argument("--sidecar-style", metavar="STYLE",
                    help="where a host-folder volume writes a plain file's resource fork back: "
                         "._ (AppleDouble beside the file, the default), .AppleDouble, .rsrc or "
                         "% (Executor).  Only host-folder volumes use it; disk images keep their "
                         "forks in memory.")
    save_modes = ap.add_mutually_exclusive_group()
    save_modes.add_argument("--save-dir", action="store_true",
                            help="print the title's save folder — saves/<SHA-256 of the "
                                 "archive file> in macrt's data folder — and exit, without "
                                 "launching anything")
    save_modes.add_argument("--import-saves", metavar="DIR",
                            help="copy the saved files in DIR into the title's save "
                                 "folder, refusing any that would overwrite one already "
                                 "there; print the folder and exit (DIR is only read)")
    save_modes.add_argument("--reset-preferences", action="store_true",
                            help="delete the title's saved System Folder Preferences, "
                                 "then exit; its other saves stay")
    args = ap.parse_args(argv)
    if args.memory is not None and args.memory <= 0:
        ap.error("--memory is a size in K, more than 0")
    if args.depth not in (None, 1) and not MODELS[args.model].color:
        ap.error("a Mac Plus's screen is black and white: --depth needs a model with a colour screen")
    if args.row_bytes is not None and not row_bytes_ok(args.row_bytes):
        ap.error(f"--{ROW_BYTES}")
    if args.size is not None:
        args.size = _screen_size(args.size)
        if args.size is None:
            ap.error("--size is a width and height in pixels, e.g. 640x480, each 1 to 32767")
    if args.speed is not None and not 0 < args.speed < math.inf:
        ap.error("--speed is a number of times a Mac Plus's speed, more than 0")
    if args.start_time is not None:
        try:
            args.start_time = parse_start_time(args.start_time)
        except ValueError as e:
            ap.error(f"--start-time {e}")
    return args


def _screen_size(text: str) -> tuple[int, int] | None:
    """WxH as a size, or None: QuickDraw's coordinates are INTEGERs."""
    m = re.fullmatch(r"\s*(\d{1,5})\s*[xX]\s*(\d{1,5})\s*", text)
    if m is None:
        return None
    w, h = int(m[1]), int(m[2])
    return (w, h) if 0 < w <= 0x7FFF and 0 < h <= 0x7FFF else None


def _target_error(f: MacFile) -> str | None:
    """Why f can't be launched here, or None."""
    if f.cut_short("rsrc"):
        return (f"{f.name}'s resource fork goes past the end of the disk image: "
                "the image holds only part of its disk.")
    if not f.rsrc and is_fork(f.data):
        return (f"{f.name}'s resource fork is in its data fork: it was copied "
                "by something that didn't keep its two forks apart.")
    if not f.rsrc:
        # A PEF (PowerPC executable) has its code in the data fork and may
        # not have a resource fork at all.  Allow it for PPC launches.
        if f.data[:8] == b"Joy!peff":
            return None
        return (f"{f.name} has no resource fork. A Mac file has to travel in a "
                "form that keeps it: MacBinary, BinHex, AppleDouble or a disk image.")
    if not is_fork(f.rsrc):
        return f"{f.name}'s resource fork is damaged"
    return None


def _launch_view(f: MacFile, view: bool) -> bool:
    """Whether launching f shows its menus and windows from its resources:
    asked for, or because f has no 68k code of its own."""
    if view:
        print("Showing its menus and windows from its resources, without running its code.")
        return True
    if has_code(f) or is_control_panel(f) or has_powerpc_code(f)             or find_pef_container(f.data or b"") >= 0:
        return False
    print(f"{f.name} has no 68k code ({why_no_code(f)}), so macrt shows its menus "
          "and windows from its resources.")
    return True


def open_targets(args, mounted: set[Path] | None = None):
    """The applications named on the command line, each with whether to
    show it from its resources rather than run its code, the disk images
    for the drives, and those among them to show in Filer windows (those
    no --app picks from, and with --filer a loose file's folder); or an
    error message.

    mounted: resolved paths of volumes mounted with --mount; macrt never
    launches an executable from a mounted volume."""
    browse = bool(args.file) and not args.app and not args.list
    folders: list[HostFolder] = []
    archives: list[ArchiveFolder] = []
    files = []
    for path in args.file or ():
        p = Path(path)
        if p.is_dir():                        # a host folder: browse it
            folders.append(HostFolder(p))
            continue
        if not p.is_file():
            files.append(path)                # let open_disks say it's missing
            continue
        try:
            archive = archive_file(p)
        except ValueError as e:          # a recognised archive, damaged
            return None, None, None, str(e)
        if archive is not None:               # an archive macextract reads: browse it
            archives.append(archive)
            continue
        files.append(path)
    try:
        apps, disks = open_disks(files, args.app, browse=browse, mounted=mounted)
    except (OSError, ValueError) as e:
        return None, None, None, str(e)
    targets = []
    filers = list(disks) if browse else []
    filers += folders + archives
    for f in apps:
        if is_alias(f):
            # A loose alias file: the original it points at is what's
            # opened, as from the Filer.  The volumes it points through are
            # mounted only when the Display is made, so main resolves it
            # before launch.
            print(describe(f, full=args.list))
            targets.append((f, bool(args.view)))
            continue
        print(describe(f, full=args.list))
        for doc in f.documents:
            print(f"Opening {doc.name} with it.")
        if args.list:
            continue
        if getattr(args, "filer", False) and isinstance(f.folder, HostFolder):
            # A loose file asked for in Filer view: an encoding shows the
            # file it decodes to; anything else shows its folder.
            if container_kind(f.key) is not None:
                filers.append(ContainerFolder(f, Path(f.key).name))
            else:
                try:
                    entries = archive_entries(f.data, f.name) if f.data else None
                except ValueError as e:
                    return None, None, None, str(e)
                if entries is not None:
                    filers.append(ArchiveFolder(entries, Path(f.key).name, f.data))
                elif not any(isinstance(v, HostFolder) and v.path == f.folder.path
                             for v in filers):
                    filers.append(f.folder)
            continue
        err = _target_error(f)
        if err is not None:
            return None, None, None, err
        targets.append((f, _launch_view(f, args.view)))
    return targets, disks, filers, None


def _primary_archive(args):
    """The file the title's saves are keyed to: the first named file that
    is one (a disk image keys its applications' saves, a loose file its
    own).  None when there's no file, or only folders."""
    for path in args.file or ():
        if Path(path).is_file():
            return Path(path)
    return None


def _save_mode(args) -> int | None:
    """--save-dir / --import-saves / --reset-preferences: ready (or prune)
    the title's save store and print where it is, launching nothing.
    None when no such flag was given."""
    if not (args.save_dir or args.import_saves or args.reset_preferences):
        return None
    from .saves import prepare_store, reset_preferences
    archive = _primary_archive(args)
    if archive is None:
        print("macrt: --save-dir, --import-saves and --reset-preferences need "
              "the application or disk image file they are about", file=sys.stderr)
        return 2
    try:
        if args.reset_preferences:
            removed, root = reset_preferences(archive)
            print(f"Removed {removed} Preferences folder(s) from {root}")
        else:
            root = prepare_store(archive,
                                 import_from=Path(args.import_saves)
                                 if args.import_saves else None)
            print(root)
    except (OSError, ValueError) as e:
        print(f"macrt: {e}", file=sys.stderr)
        return 2
    return 0


def _save_root(args) -> str | None:
    """The title's save folder, readied for a launch: the first file's
    store.  A store that can't be readied is noted and the launch goes on
    without saves, rather than not at all."""
    archive = _primary_archive(args)
    if archive is None:
        return None
    from .saves import prepare_store
    try:
        return str(prepare_store(archive))
    except (OSError, ValueError) as e:
        print(f"macrt: saves unavailable for {archive}: {e}", file=sys.stderr)
        return None


def _prefs_path(args) -> str | None:
    """The preferences file for this launch: --prefs, else the default in
    macrt's data folder (read if there, created by an auto-bump if not).
    None when no data folder can be had; preferences then simply don't
    apply and no restart is arranged."""
    if getattr(args, "prefs", None):
        return args.prefs
    from .prefs import default_prefs_path
    try:
        return str(default_prefs_path())
    except OSError as e:
        print(f"macrt: no preferences file: {e}", file=sys.stderr)
        return None


def main(argv=None) -> int:
    args = parse_args(argv)
    mode = _save_mode(args)
    if mode is not None:
        return mode
    targets, disks, filers = [], [], []
    prefs_path = _prefs_path(args)
    # Remembered mounts (macrt.prefs [MountedImages]) plus CLI mounts;
    # CLI overrides remembered for the same image.  Persisted back so the
    # set is remembered across launches (ROMAW-style mount memory).
    mounts: dict[str, str] = {}
    if prefs_path is not None:
        for image, mode in read_mounts(prefs_path):
            mounts[str(Path(image))] = mode
    for image in args.mount or ():
        mounts[str(Path(image))] = MOUNT_RW
    for image in args.mount_ro or ():
        mounts[str(Path(image))] = MOUNT_RO
    for image in args.mount_rw or ():
        mounts[str(Path(image))] = MOUNT_RW
    mounted = {Path(p).resolve() for p in mounts}
    if prefs_path is not None:
        try:
            write_mounts(prefs_path, [(p, m) for p, m in mounts.items()])
        except OSError as e:
            print(f"macrt: could not remember mounts in {prefs_path}: {e}", file=sys.stderr)
    if args.file:
        targets, disks, filers, error = open_targets(args, mounted=mounted)
        if error:
            print(f"macrt: {error}", file=sys.stderr)
            return 2
        if args.list:
            return 0
    system_file = None
    if args.system:
        try:
            system_file = open_application(args.system, "System")
        except (OSError, ValueError) as e:
            print(f"macrt: {e}", file=sys.stderr)
            return 2
    app = QApplication.instance() or QApplication(sys.argv[:1])
    from .ui import theme
    theme.RAINBOW_APPLE = args.rainbow
    try:
        display = Display(DisplayConfig(host=args.host, menu_bar=args.menubar,
                                        screen_size=args.size,
                                        sticky_menus=not args.classic_menus,
                                        system_file=system_file, speed=args.speed,
                                        model=args.model, depth=args.depth,
                                        row_bytes=args.row_bytes, disks=disks,
                                        sound=not args.no_sound, record_sound=args.record_sound,
                                        boot_image=args.boot_image, tree=args.tree,
                                        start_time=args.start_time,
                                        save_root=_save_root(args),
                                        prefs=_prefs_path(args),
                                        os_version=args.os_version,
                                        mounts=[(p, m) for p, m in mounts.items()],
                                        sidecar_style=args.sidecar_style))
    except (OSError, ValueError) as e:      # a screen too big, a WAV file that can't be made
        print(f"macrt: {e}", file=sys.stderr)
        return 2
    display.show()
    if args.inject:
        from .dump_volume import inject_files

        names = inject_files(display.system.files.boot, args.inject)
        print(f"Injected into Macintosh HD: {', '.join(names)}")
    if targets or filers:
        logging.basicConfig(format="macrt: %(message)s")
        logging.getLogger("macrt").setLevel(logging.DEBUG if args.trace_traps else logging.INFO)
    if filers:
        options = FilerOptions(view=args.view, trace=args.trace_traps,
                                memory=args.memory * 1024 if args.memory else None)
        for volume in filers:
            display.open_filer(volume, options=options)
    if targets:
        try:
            for f, view in targets:
                if is_alias(f):
                    # A loose alias file: open the original it points at,
                    # as the Filer does — an application, or a Filer window
                    # on the folder it points at.
                    target, volume, path = alias_open(f, display.system.files)
                    if target is None and volume is None:
                        raise ValueError(f"{f.name} is an alias, but its original "
                                         "can't be found.")
                    if target is None:
                        display.open_filer(volume, path)
                        continue
                    print(describe(target, full=args.list))
                    err = _target_error(target)
                    if err is not None:
                        raise ValueError(err)
                    target = launch_target(target)
                    for doc in target.documents:
                        print(f"Opening {doc.name} with it.")
                    f, view = target, _launch_view(target, view)
                display.launch(f.name, viewer_main if view else None, app=f,
                               trace=args.trace_traps,
                               record=args.record_traps,
                               memory=args.memory * 1024 if args.memory else None)
        except (MemoryError, ValueError) as e:
            display.shutdown(quit_app=False)
            print(f"macrt: {e}", file=sys.stderr)
            return 2
    elif not filers:
        display.launch("Sampler", sampler_main)
        if not args.single:
            display.launch("Ticker", ticker_main)
    signal.signal(signal.SIGINT, lambda *_: display.shutdown())
    heartbeat = QTimer(interval=200)      # lets Python see Ctrl+C
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start()
    status = app.exec()
    return finish(display, status, dump_volume=args.dump_volume,
                  dump_all=args.dump_all_volumes)


def finish(display: Display, status: int, dump_volume=None,
           dump_all=None) -> int:
    """After the Qt event loop ends: finish the shutdown, wait for the
    applications' threads, and, when Special > Restart asked for it,
    run the original command again with the same parameters."""
    from .dump_volume import write_volume

    if dump_volume:
        image = write_volume(display.system.files.boot, dump_volume)
        print(f"Dumped Macintosh HD to {image}")
    if dump_all:
        target = Path(dump_all)
        target.mkdir(parents=True, exist_ok=True)
        for number, volume in enumerate(display.system.files.volumes):
            name = volume.name.replace("/", "_")
            image = target / f"{number:02d}-{name}.dsk"
            write_volume(volume, image)
            print(f"Dumped volume {volume.name} to {image}")
    display.shutdown(quit_app=False)
    display.join()
    display.flush_saves()       # again, after the threads: nothing writes now
    if display.restarting:
        os.execvp(sys.orig_argv[0], sys.orig_argv)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
