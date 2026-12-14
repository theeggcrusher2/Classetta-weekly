"""Startup INITs and 'FKEY's: what a Mac runs as it starts up (IM IV,
"Initialization Resources") and on Command-Shift-number (TN OS 01)."""

import struct
from pathlib import Path

from macrt.m68k import glue_events
from macrt.macfile import MacFile, open_application
from macrt.resfork import Resource, build_fork
from macrt.toolbox import constants as k
from macrt.toolbox import lowmem
from macrt.toolbox.events import EventRecord
from macrt.toolbox.system import System
from macrt.toolbox.types import Point

from conftest import Recorder

APPS = Path(__file__).parent / "apps"
SCRATCH = lowmem.ApplScratch


def marker(magic, at=SCRATCH):
    """MOVE.L #magic,at ; RTS: what an INIT or 'FKEY' here measures."""
    return struct.pack(">HLHH", 0x21FC, magic, at, 0x4E75)


def launch_hello(h):
    f = open_application(APPS / "Hello.bin")
    h.launch(Recorder("Other"))
    proc = h.d.launch(f.name, None, app=f)
    h.wait_until(lambda: proc.windows and proc.windows[0].visible, timeout=10,
                 what="Hello's window")
    return proc


def test_the_system_files_inits_run_at_the_first_launch(harness):
    """Each 'INIT' of the System file is called as the Mac starts up, at
    the first application's launch and only then."""
    h = harness()
    h.d.system._add_system_resources([("INIT", 0, marker(0xC0FFEE))])
    proc = launch_hello(h)
    assert proc.system.mem.r32(SCRATCH) == 0xC0FFEE
    assert proc.system.boot_inits_done
    proc.system.mem.w32(SCRATCH, 0)
    launch_hello(h)
    assert proc.system.mem.r32(SCRATCH) == 0
    assert not h.d.system_errors


def test_an_extensions_folder_inits_run_at_startup(harness):
    """An extension file of its own in the Extensions folder has its
    'INIT' resources run as the Mac starts up."""
    h = harness()
    files = h.d.system.file_manager
    sf = h.d.system.files.system_folder
    ext = sf.child("Extensions") or files.create(0, sf.cnid, "Extensions", directory=True)
    node = files.create(0, ext.cnid, "Marker")
    node.type = b"INIT"
    node.fork(True)[:] = build_fork([Resource(b"INIT", 0, marker(0xFEED, SCRATCH + 4))])
    proc = launch_hello(h)
    assert proc.system.mem.r32(SCRATCH + 4) == 0xFEED
    assert not h.d.system_errors


def test_an_init_that_stops_is_left_out_and_the_rest_run(harness, caplog):
    """One that stops with a system error is as if it hadn't been loaded;
    the INITs after it still run."""
    h = harness()
    h.d.system._add_system_resources([("INIT", 0, struct.pack(">H", 0x4AFC)),   # ILLEGAL
                                      ("INIT", 1, marker(0xBADDC0DE))])
    proc = launch_hello(h)
    assert proc.system.mem.r32(SCRATCH) == 0xBADDC0DE
    assert "INIT 0 stopped (system error 3" in caplog.text
    assert not h.d.system_errors


def test_command_shift_number_runs_the_system_files_fkey(harness):
    """Command-Shift-5 is captured by GetNextEvent and runs 'FKEY' 5 of
    the System file; the keyDown is never delivered."""
    h = harness()
    proc = launch_hello(h)
    h.d.system._add_system_resources([("FKEY", 5, marker(0xF17E))])
    ev = EventRecord(k.keyDown, (0x17 << 8) | ord("%"), 0, Point(0, 0),
                     k.cmdKey | k.shiftKey)
    assert proc.events.post(ev)
    h.wait_until(lambda: proc.system.mem.r32(SCRATCH) == 0xF17E, timeout=10,
                 what="the FKEY")
    assert not proc.events.queued(ev)
    assert not h.d.system_errors


def test_command_shift_number_without_an_fkey_stands(harness):
    """With no 'FKEY' of that number in the System file, the keyDown is
    an ordinary one, as is the same key without Command-Shift."""
    h = harness()
    proc = launch_hello(h)
    proc.quit()
    proc.thread.join(10)
    assert not proc.thread.is_alive()
    proc.events._killed = False       # the guest is stopped; ask its queue
    ev = EventRecord(k.keyDown, (0x17 << 8) | ord("%"), 0, Point(0, 0),
                     k.cmdKey | k.shiftKey)
    proc.events.post(ev)
    glue_events._fkey_front(proc.runner)
    assert proc.events.queued(ev)
    assert proc.system.mem.r32(SCRATCH) == 0
    proc.events.discard(ev)
    plain = EventRecord(k.keyDown, (0x17 << 8) | ord("5"), 0, Point(0, 0), 0)
    proc.events.post(plain)
    glue_events._fkey_front(proc.runner)
    assert proc.events.queued(plain)


def test_the_disks_system_brings_its_fkeys_and_inits():
    """The 'FKEY's and startup 'INIT's of a disk's System file are the
    System's, as its alert sounds are."""
    disk = MacFile("System", type=b"zsys", rsrc=build_fork([
        Resource(b"FKEY", 5, marker(1)), Resource(b"INIT", 31, marker(2))]))
    m = System(disk_system=disk).sys_map
    assert [(e.type, e.id) for e in m.entries(b"FKEY")] == [(b"FKEY", 5)]
    assert [(e.type, e.id) for e in m.entries(b"INIT")] == [(b"INIT", 31)]
