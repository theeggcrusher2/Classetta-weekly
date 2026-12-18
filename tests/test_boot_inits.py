"""Startup INITs and 'FKEY's: what a Mac runs as it starts up (IM IV,
"Initialization Resources") and on Command-Shift-number (TN OS 01)."""

import struct
from pathlib import Path

import machfs

from macrt.m68k import glue_events
from macrt.macfile import MacFile, load_volume, open_application
from macrt.resfork import Resource, build_fork, resCompressed
from macrt.toolbox import constants as k
from macrt.toolbox import files as fm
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


# A version 9 'dcmp' that copies its data unchanged (source and length
# below dest and header on the stack, as decompressors._run calls it).
IDENTITY_9 = bytes.fromhex(
    "0000 0008 0000 0000"
    "206F000C 226F0008 202F0010"        # A0=source, A1=dest, D0=length
    "12D8 5380 66FA"                    # copy a byte, count down, loop
    "205F 4FEF000C 4ED0")               # pop and return, as DOUBLE_9 does


def compressed9(data: bytes) -> bytes:
    """data compressed with IDENTITY_9 (dcmp 200): its version 9 header
    and the data after it."""
    return (b"\xa8\x9f\x65\x72" + struct.pack(">HBBI", 18, 9, 1, len(data))
            + struct.pack(">hHxx", 200, 0) + data)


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


def test_a_compressed_system_init_is_expanded_at_startup(harness):
    """A System file 'INIT' compressed with a 'dcmp' is expanded by it
    as the Mac expands it at startup."""
    h = harness()
    h.d.system._add_system_resources([("dcmp", 200, IDENTITY_9),
                                      ("INIT", 0, compressed9(marker(0xC0DE)))])
    proc = launch_hello(h)
    assert proc.system.mem.r32(SCRATCH) == 0xC0DE
    assert not h.d.system_errors


def test_a_compressed_extension_init_is_expanded_at_startup(harness):
    """An extension file's compressed 'INIT' is expanded by the 'dcmp'
    in its own file."""
    h = harness()
    files = h.d.system.file_manager
    sf = h.d.system.files.system_folder
    ext = sf.child("Extensions") or files.create(0, sf.cnid, "Extensions", directory=True)
    node = files.create(0, ext.cnid, "Packed")
    node.type = b"INIT"
    node.fork(True)[:] = build_fork([
        Resource(b"dcmp", 200, IDENTITY_9),
        Resource(b"INIT", 0, compressed9(marker(0xFEED, SCRATCH + 4)), None, resCompressed)])
    proc = launch_hello(h)
    assert proc.system.mem.r32(SCRATCH + 4) == 0xFEED
    assert not h.d.system_errors


def test_a_compressed_fkey_is_expanded_before_it_runs(harness):
    """Command-Shift-number for a compressed 'FKEY' expands it by its
    'dcmp' and runs the expansion."""
    h = harness()
    proc = launch_hello(h)
    h.d.system._add_system_resources([("dcmp", 200, IDENTITY_9),
                                      ("FKEY", 5, compressed9(marker(0xF17E)))])
    ev = EventRecord(k.keyDown, (0x17 << 8) | ord("%"), 0, Point(0, 0),
                     k.cmdKey | k.shiftKey)
    assert proc.events.post(ev)
    h.wait_until(lambda: proc.system.mem.r32(SCRATCH) == 0xF17E, timeout=10,
                 what="the compressed FKEY")
    assert not proc.events.queued(ev)
    assert not h.d.system_errors


def test_command_shift_1_ejects_the_floppy_in_drive_1(harness):
    """Command-Shift-1 is the OS's disk eject, not an 'FKEY' 1: it ejects
    drive 1's floppy however the System file has one, and the keyDown is
    captured."""
    h = harness()
    v = machfs.Volume()
    v.name = "Floppy"
    f = machfs.File()
    f.data = b"on it"
    v["File"] = f
    vol = h.d.system.files.mount(
        "Floppy", fm.ImageStore(load_volume(v.write(800 * 1024, desktopdb=False,
                                                    bootable=False))))
    assert vol.floppy and vol.drive == 1
    h.d.system._add_system_resources([("FKEY", 1, marker(0xF17E))])
    proc = launch_hello(h)
    ev = EventRecord(k.keyDown, (0x12 << 8) | ord("!"), 0, Point(0, 0),
                     k.cmdKey | k.shiftKey)
    assert proc.events.post(ev)
    h.wait_until(lambda: 1 in proc.runner.machine.ejected
                 or 1 in proc.runner.machine.put_back, timeout=10, what="the eject")
    assert not proc.events.queued(ev)
    assert proc.system.mem.r32(SCRATCH) == 0        # no 'FKEY' 1 ran
    assert not h.d.system_errors


def test_the_disks_system_brings_its_fkeys_and_inits():
    """The 'FKEY's and startup 'INIT's of a disk's System file are the
    System's, as its alert sounds are."""
    disk = MacFile("System", type=b"zsys", rsrc=build_fork([
        Resource(b"FKEY", 5, marker(1)), Resource(b"INIT", 31, marker(2))]))
    m = System(disk_system=disk).sys_map
    assert [(e.type, e.id) for e in m.entries(b"FKEY")] == [(b"FKEY", 5)]
    assert [(e.type, e.id) for e in m.entries(b"INIT")] == [(b"INIT", 31)]


def test_the_disks_system_brings_its_compressed_fkeys_and_inits():
    """Compressed ones too: the System's 'INIT's and 'FKEY's run expanded
    (run_boot_inits, _run_fkey), so the disk's are the System's as they
    stand."""
    disk = MacFile("System", type=b"zsys", rsrc=build_fork([
        Resource(b"FKEY", 5, compressed9(marker(1)), None, resCompressed),
        Resource(b"INIT", 31, compressed9(marker(2)), None, resCompressed)]))
    m = System(disk_system=disk).sys_map
    assert [(e.type, e.id) for e in m.entries(b"FKEY")] == [(b"FKEY", 5)]
    assert [(e.type, e.id) for e in m.entries(b"INIT")] == [(b"INIT", 31)]
