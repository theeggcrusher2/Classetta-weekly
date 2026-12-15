"""
Run Mac applications headless, many at a time, and report what they did:
whether each is still running, quit, or stopped with a system error;
which traps it called that macrt doesn't implement; and screenshots
along the way.  Comparing two surveys' reports and screenshots shows what
a change to macrt changed (see docs/survey.md).

    python -m macrt.survey run titles.json --out OUT [--jobs N] [--resume]
    python -m macrt.survey one Disk.dsk --app NAME --steps "w 5;c 100,200;s a" --out OUT/x
    python -m macrt.survey report OUT
    python -m macrt.survey compare OLD NEW

run takes a list of titles as JSON: a list of runs, or an object with a
"runs" list and "defaults" for each run's fields.  A run's fields are

    name     what to call it: its folder in OUT (default: from app or file)
    file     the application, or a disk image, or a list of disk images
    app      which application on the disk image, or a document of one
    model    "plus" (the default), "ii" or "iix"
    depth    the screen's bits a pixel, with model "ii" or "iix"
    size     the screen's size, "640x480" (the default)
    row_bytes
             how many bytes apart the screen's rows are, as macrt's
             --row-bytes
    memory   the application's memory, in K, in place of its SIZE's
    system   a System file, or a disk image holding one
    speed    run 68k code at about this many times a Mac Plus's speed
    start_time
             the Mac clock's start, a date like 1990-01-01T12:00:00 or
             Mac seconds since 1904, instead of the host's clock: its
             ticks then count up from STARTUP_TICKS in whole ticks, and
             file dates from there, so runs come out the same each time
    version  1, required of a strict run (below)
    clock    "frontend_ticks", required of a strict run (below)
    reference
             a folder of reference screenshots, NAME.png for each named
             screenshot (and end.png, if it holds one), compared exactly
             within reference_tolerance a channel; never written to
    reference_tolerance
             0 to 255, how far apart a channel may be and still match
             (default 0); needs a reference
    wait     seconds to wait after launching, before the steps (default 6)
    settle   true to end that wait sooner, once the screen has settled (W)
    steps    what to do then (below)
    timeout  seconds the run may take in all (default: its wait and steps
             take, and two minutes more)
    trace    log every trap the application calls
    saves    true to run against the title's content-addressed saves
             (macrt.saves): restore them at launch and harvest what the
             run changed at its end, keyed to the first file's SHA-256
    prefs    a per-application preferences file (macrt.prefs); its
             SystemVersion and Gestalt overrides apply at launch, and an
             alert requiring a newer system bumps it and restarts the run
    outside_port_rect
             true to note drawing that lands outside a port's portRect,
             which macrt doesn't clip to (result.json's outside_port_rect)

Paths are relative to the list's folder.  Each run is a process of its own,
so that one that crashes Python can't stop the others.  Steps, separated
by ";", are

    w SECS          wait
    W SECS          wait until the screen has settled, or SECS have gone
                    by: until every process has been asking for an event
                    for 1.5 seconds with no more than a caret's blink on
                    the screen
    c H,V           click at (h, v), in the Mac's global coordinates
    d H,V H,V ...   press at the first point, drag through the others,
                    let go at the last
    k TEXT          type TEXT a key at a time: \\n is Return, \\t Tab,
                    \\; a semicolon and \\\\ a backslash
    K NAME[,SECS]   press a key by its name (Return, Enter, Escape, Tab,
                    Space, Backspace, Left, Up, F1...), holding it SECS
    C X             Command-X
    A cls,id keyword:type=data ...
                    send an Apple event (class,id four-char codes) to the
                    front process; each keyword:type=data is a parameter,
                    type and data being four-char codes, #hex bytes, or
                    $number.  Example: A aevt,odoc ----:fss 000001000200
    M menu_id,item_id
                    choose menu item item_id (1-based) of menu menu_id
                    in the front process, as MenuChoice would return it.
    L               list every visible dialog's items (index, type, rect,
                    text) so you can pick one for @.
    @ item_index    click dialog item item_index (1-based), or item_text
                    to match any item whose text contains it.
    s NAME          a screenshot, NAME.png
    O               OK every host alert that's up (a system error's)
    assert_pixel H,V #RRGGBB[,TOL]
                    fail unless the screen's pixel at h,v is that colour,
                    each channel within TOL (default 0); "not" after the op
                    inverts it.  Asserts don't advance the run.
    run_until_pixel H,V #RRGGBB[,TOL][,TIMEOUT]
                    poll the pixel, advancing, until it matches, TIMEOUT
                    seconds at most (default 10); fail then.
    assert_memory_word ADDR,VALUE
                    fail unless the guest word at ADDR (decimal, 0x.. or
                    $..; even) is VALUE (16 bits).
    assert_audio_during SECS,MIN
                    advance SECS collecting sound; fail unless at least MIN
                    samples differ from silence (128).

A run that asserts, or compares against a reference, is strict: it must
say version 1 and clock "frontend_ticks" (in the run, or in defaults),
unknown fields are errors as everywhere, a failed assertion or reference
shot stops the steps, leaves failure.png and that step's zero-based index
as failed_step in result.json, makes the outcome "failed", and makes the
command exit nonzero.  References are never regenerated or written.

Each run's folder has result.json, log.txt with what macrt printed, and
its screenshots, ending with end.png, the screen when the steps are done.
result.json lists each process's windows, and the text of any dialog or
alert left up, so that one waiting at its own alert shows what it asked;
with outside_port_rect, the ports drawn in outside their portRects;
and first_window, how many seconds after launching the first window came;
with settle, settled, how many seconds after launching the wait settled
(null if it didn't); and busy, the share of one of the host's processors
the run took in the last BUSY_WINDOW seconds of that wait, all its
threads': near 1 for a title that keeps asking or drawing while it waits.
A run that takes too long has its threads' stacks written to log.txt
before it's stopped.
OUT/report.json sums up the runs: how many had each outcome, the
unimplemented traps by how many titles call them, the traps titles asked
GetTrapAddress for and the Gestalt selectors they asked about that macrt
hasn't, by how many titles ask (missing_asked: one that looks first takes
another way, or stops, without calling them), and of the titles still
running, those with no window to show and those waiting at a dialog or
alert, the application's or macrt's own (Standard File's), with what it
says; the runs slowest to show a window; the runs still running that
kept the host busiest at the end of their wait; and, of the runs with
outside_port_rect, those that drew outside a portRect.  --resume keeps the
runs already finished in OUT, those with a result.json, and runs the rest,
so that a long survey that was stopped can carry on.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import faulthandler
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import struct
import threading
import time
import traceback
from array import array
from pathlib import Path
from types import SimpleNamespace

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

from .demo import _screen_size, open_targets
from .m68k import glue_aevents as ae
from .m68k.dispatch import trap_name
from .m68k.sound import SILENCE
from .macfile import open_application
from .prefs import parse_os_version
from .toolbox import dialogs, lowmem
from .toolbox.constants import dialogKind
from .toolbox.events import parse_start_time
from .toolbox.menus import MenuItem
from .toolbox.system import MODELS
from .toolbox.templates import statText
from .toolbox.types import Point, Rect
from .ui.display import ROW_BYTES, Display, DisplayConfig, row_bytes_ok

OUTCOMES = ("running", "quit", "failed", "system error", "internal error", "faulted",
            "no code", "can't open", "timeout", "crashed")
FIELDS = {"name", "file", "app", "model", "depth", "size", "row_bytes", "memory", "system",
          "speed", "wait", "settle", "steps", "timeout", "trace", "outside_port_rect",
          "boot_image", "dump_volume", "start_time", "version", "clock", "reference",
          "reference_tolerance", "saves", "prefs", "record_traps", "os_version"}
# A strict run (assertions, or a reference to compare against) declares its
# version and clock, as systemless's play scripts do: version 1, advanced
# in waits and polls measured in frontend ticks of 1/60 s.
STRICT_VERSION = 1
STRICT_CLOCK = "frontend_ticks"
ASSERT_OPS = ("assert_pixel", "run_until_pixel", "assert_memory_word", "assert_audio_during")
FAILURE_SHOT = "failure"
DEFAULT_PIXEL_TIMEOUT = 10.0     # seconds run_until_pixel polls, unsaid
PIXEL_POLL = 0.05                # seconds between run_until_pixel polls
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")
DEFAULT_WAIT = 6.0
DIALOG_TEXT = 100           # characters of a dialog's text a report shows
SLOWEST = 10                # runs a report names as slowest to a first window
BUSY_WINDOW = 1.0           # seconds at a wait's end it measures the processor taken over
BUSY = 0.5                  # a run's busy share, from which a report names it as busy
SPARE_TIME = 120.0          # seconds a run may take beyond its wait and steps
TYPING_PACE = 0.06          # seconds between keys typed
CLICK_HOLD = 0.06           # seconds a click holds the button down
DRAG_PACE = 0.08            # seconds between a drag's points
END_SHOT = "end"
# A settled wait (W) looks at the screen every SETTLE_LOOK seconds: it's
# settled once every process has been asking for input all along, and
# what's shown in the last SETTLE_QUIET seconds is all that was in the
# SETTLE_QUIET before, two pictures at most, for a caret that blinks.
SETTLE_LOOK = 0.1
SETTLE_QUIET = 0.75
ASKED = 0.25                # how lately a process asked (or waited), to be asking still


# =========================================================================
# Steps
# =========================================================================
class StepError(ValueError):
    pass


class StepFailure(Exception):
    """An assertion or reference comparison failed: the run stops, with
    failure.png and the step's index in its result (see Run._fail)."""


def split_steps(text: str) -> list[str]:
    """text's steps: separated by ";", except a "\\;"."""
    steps, cur, i = [], [], 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            cur.append(text[i:i + 2])
            i += 2
            continue
        if ch == ";":
            steps.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    steps.append("".join(cur))
    return [s.strip() for s in steps if s.strip()]


_ESCAPES = {"n": "\n", "t": "\t", ";": ";", "\\": "\\"}


def unescape(text: str) -> str:
    out, i = [], 0
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            if i + 1 >= len(text) or text[i + 1] not in _ESCAPES:
                raise StepError(f"{text!r}: \\ starts \\n, \\t, \\; or \\\\")
            out.append(_ESCAPES[text[i + 1]])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _point(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(-?\d+)\s*,\s*(-?\d+)\s*", text)
    if m is None:
        raise StepError(f"{text!r} isn't a point h,v")
    return int(m[1]), int(m[2])


def _secs(text: str) -> float:
    try:
        secs = float(text)
    except ValueError:
        raise StepError(f"{text!r} isn't a number of seconds") from None
    if not 0 <= secs < 3600:
        raise StepError(f"{text!r}: seconds are from 0 to 3600")
    return secs


def _rgb(text: str) -> tuple[int, int, int]:
    """#RRGGBB as (r, g, b)."""
    digits = text[1:] if text.startswith("#") else text
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", digits):
        raise StepError(f"{text!r} isn't a colour, #RRGGBB")
    return tuple(int(digits[i:i + 2], 16) for i in (0, 2, 4))


def _byte(text: str, what: str) -> int:
    if not re.fullmatch(r"\d+", text) or int(text) > 255:
        raise StepError(f"{text!r} isn't a {what}, 0 to 255")
    return int(text)


def _number(text: str) -> int:
    """A guest address or value: decimal, 0x.. or $..."""
    try:
        return int(text[1:], 16) if text.startswith("$") else int(text, 0)
    except ValueError:
        raise StepError(f"{text!r} isn't a number (decimal, 0x.. or $..)") from None


def _code(text: str) -> int:
    """A four-character code as a 32-bit big-endian integer.
    Pads short codes with spaces (Mac convention: 'fss ' for FSS)."""
    if len(text) < 4:
        text = text.ljust(4)
    if len(text) != 4:
        raise StepError(f"{text!r} isn't a four-character code")
    return int.from_bytes(text.encode("mac_roman"), "big")


def _ae_data(text: str) -> bytes:
    """Apple event parameter data: text, #hex bytes, or $number."""
    if text.startswith("#"):
        try:
            return bytes.fromhex(text[1:])
        except ValueError:
            raise StepError(f"{text!r} isn't hex data") from None
    if text.startswith("$"):
        try:
            return int(text[1:], 0).to_bytes(4, "big")
        except ValueError:
            raise StepError(f"{text!r} isn't a number") from None
    return text.encode("mac_roman")


def _pixel_args(arg: str) -> tuple[tuple[int, int], tuple[int, int, int], list[str], bool]:
    """H,V #RRGGBB[,TOL...] (with an optional "not" first): the point, the
    colour, what follows the colour split on commas, and whether the
    match is inverted."""
    negated = arg.startswith("not ")
    if negated:
        arg = arg[4:].strip()
    point, _, rest = arg.partition(" ")
    h, v = _point(point) if point else (-1, -1)
    if h < 0 or v < 0:
        raise StepError(f"{arg!r}: a pixel is h,v, both 0 or more")
    fields = [f.strip() for f in rest.strip().split(",")]
    return (h, v), _rgb(fields[0]), fields[1:], negated


def pixel_matches(actual: tuple[int, int, int], expected: tuple[int, int, int],
                  tolerance: int = 0) -> bool:
    """Whether actual is expected, each channel within tolerance apart."""
    return all(abs(a - e) <= tolerance for a, e in zip(actual, expected))


class _AudioCounter:
    """A sound output that only counts samples that aren't silence: what
    assert_audio_during compares against (unsigned 8-bit, 128 silence).
    An AudioBackend: frames, stereo samples, stop."""

    def __init__(self):
        self._lock = threading.Lock()
        self.non_silent = 0
        self.samples = 0

    def frame(self, samples: bytes) -> None:
        with self._lock:
            self.non_silent += len(samples) - samples.count(bytes([SILENCE]))
            self.samples += len(samples)

    def queue_stereo_samples(self, samples: bytes) -> None:
        """Interleaved unsigned 8-bit stereo samples (left, right) at
        RATE.  Downmixes to mono and counts through frame()."""
        if samples:
            mono = bytes((samples[i] + samples[i + 1]) // 2
                         for i in range(0, len(samples), 2))
            self.frame(mono)

    def close(self) -> None:
        pass

    def stop(self) -> None:
        """Stop output and release resources (close()'s alias)."""
        self.close()

    def snapshot(self) -> int:
        with self._lock:
            return self.non_silent


def key_named(name: str):
    key = getattr(Qt.Key, f"Key_{name}", None)
    if key is None:
        raise StepError(f"{name!r} isn't a key's name")
    return key


def parse_steps(text: str) -> list[tuple]:
    """text's steps as (op, args...), checked."""
    steps = []
    for step in split_steps(text):
        op, _, arg = step.partition(" ")
        arg = arg.strip()
        if op in ("w", "W"):
            steps.append((op, _secs(arg)))
        elif op == "c":
            steps.append(("c", _point(arg)))
        elif op == "d":
            points = [_point(p) for p in arg.split()]
            if len(points) < 2:
                raise StepError(f"{step!r}: a drag goes through two points or more")
            steps.append(("d", points))
        elif op == "k":
            if not arg:
                raise StepError(f"{step!r}: type what?")
            steps.append(("k", unescape(arg)))
        elif op == "K":
            name, _, secs = arg.partition(",")
            key_named(name.strip())
            steps.append(("K", name.strip(), _secs(secs) if secs else None))
        elif op == "C":
            if len(arg) != 1 or arg.isspace():
                raise StepError(f"{step!r}: Command and one key")
            steps.append(("C", arg))
        elif op == "A":
            # Apple event: A class,id keyword:type:data ...
            cls_eid, _, rest = arg.partition(" ")
            cls, _, eid = cls_eid.partition(",")
            cls_code = _code(cls.strip())
            eid_code = _code(eid.strip())
            params = {}
            for kv in rest.split():
                key, sep, rest_kv = kv.partition(":")
                if not sep:
                    raise StepError(f"{step!r}: keyword:type:data triples")
                type_code, sep2, data = rest_kv.partition(":")
                if not sep2:
                    raise StepError(f"{step!r}: keyword:type:data triples")
                params[key.strip()] = (_code(key.strip()), _code(type_code.strip()),
                                       _ae_data(data.strip()))
            steps.append(("A", cls_code, eid_code, params))
        elif op == "M":
            # Menu selection: M menu_id,item_id
            menu_id, _, item_id = arg.partition(",")
            steps.append(("M", int(menu_id.strip()), int(item_id.strip())))
        elif op == "L":
            # List dialog items: L
            if arg:
                raise StepError(f"{step!r}: L takes no arguments")
            steps.append(("L",))
        elif op == "@":
            # Click dialog item: @ item_index or @ item_text
            try:
                steps.append(("@", int(arg.strip())))
            except ValueError:
                steps.append(("@", arg.strip()))
        elif op == "s":
            if not NAME_RE.fullmatch(arg) or arg == END_SHOT or arg.lower() == FAILURE_SHOT:
                raise StepError(f"{step!r}: a screenshot's name is letters, digits, "
                                f"_ . + -, and not {END_SHOT!r} or {FAILURE_SHOT!r}")
            steps.append(("s", arg))
        elif op == "assert_pixel":
            point, rgb, tail, negated = _pixel_args(arg)
            if len(tail) > 1:
                raise StepError(f"{step!r}: assert_pixel H,V #RRGGBB[,TOL]")
            steps.append(("assert_pixel", point, rgb,
                          _byte(tail[0], "tolerance") if tail else 0, negated))
        elif op == "run_until_pixel":
            point, rgb, tail, negated = _pixel_args(arg)
            if len(tail) > 2:
                raise StepError(f"{step!r}: run_until_pixel H,V #RRGGBB[,TOL][,TIMEOUT]")
            timeout = _secs(tail[1]) if len(tail) > 1 else DEFAULT_PIXEL_TIMEOUT
            if timeout == 0:
                raise StepError(f"{step!r}: a timeout is more than 0 seconds")
            steps.append(("run_until_pixel", point, rgb,
                          _byte(tail[0], "tolerance") if tail else 0, timeout, negated))
        elif op == "assert_memory_word":
            parts = [p.strip() for p in arg.split(",")]
            if len(parts) != 2:
                raise StepError(f"{step!r}: assert_memory_word ADDR,VALUE")
            addr, value = _number(parts[0]), _number(parts[1])
            if addr % 2 or not 0 <= addr <= 0xFFFFFFFE:
                raise StepError(f"{step!r}: an address is even, $0 to $FFFFFFFE")
            if not 0 <= value <= 0xFFFF:
                raise StepError(f"{step!r}: a word's value is 0 to $FFFF")
            steps.append(("assert_memory_word", addr, value))
        elif op == "assert_audio_during":
            parts = [p.strip() for p in arg.split(",")]
            if len(parts) != 2:
                raise StepError(f"{step!r}: assert_audio_during SECS,MIN_NON_SILENT")
            secs = _secs(parts[0])
            if secs == 0 or not re.fullmatch(r"\d+", parts[1]):
                raise StepError(f"{step!r}: assert_audio_during SECS,MIN_NON_SILENT, "
                                "SECS more than 0, MIN 0 or more samples")
            steps.append(("assert_audio_during", secs, int(parts[1])))
        elif op == "O" and not arg:
            steps.append(("O",))
        else:
            raise StepError(f"{step!r} isn't a step")
    return steps


def steps_time(steps: list[tuple]) -> float:
    """About how long steps take."""
    total = 0.0
    for step in steps:
        op = step[0]
        if op in ("w", "W"):
            total += step[1]
        elif op == "k":
            total += TYPING_PACE * len(step[1])
        elif op == "d":
            total += DRAG_PACE * len(step[1])
        elif op == "K":
            total += step[2] or 0
        elif op == "run_until_pixel":
            total += step[4]                # its timeout, the longest it can poll
        elif op == "assert_audio_during":
            total += step[1]
        elif op in ("A", "M", "L", "@"):
            total += 0.5                    # one GUI automation step
        total += 0.1
    return total


# =========================================================================
# Lists of runs
# =========================================================================
def default_name(entry: dict) -> str:
    base = entry.get("app") or Path(_files(entry)[0]).stem
    base = base.rsplit(":", 1)[-1]
    name = re.sub(r"[^A-Za-z0-9_.+-]+", "_", base).strip("_.") or "run"
    return name if NAME_RE.fullmatch(name) else "run_" + name


def _files(entry: dict) -> list[str]:
    files = entry.get("file")
    return [files] if isinstance(files, str) else list(files or [])


def load_list(path: str | Path) -> list[dict]:
    """The runs a list file names, each with every field filled in and its
    paths made absolute; a ValueError says what's wrong with it."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{path}: {e}") from None
    return check_runs(data, path.parent)


def check_runs(data, base: Path) -> list[dict]:
    defaults = {}
    if isinstance(data, dict):
        defaults = data.get("defaults", {})
        unknown = set(data) - {"defaults", "runs"}
        if unknown:
            raise ValueError(f"unknown keys {sorted(unknown)}: a list has runs and defaults")
        data = data.get("runs")
    if not isinstance(data, list) or not isinstance(defaults, dict):
        raise ValueError("a list of runs is a JSON list, or an object with a \"runs\" list")
    runs, names = [], set()
    for i, raw in enumerate(data):
        if not isinstance(raw, dict):
            raise ValueError(f"run {i + 1} isn't an object")
        entry = {**defaults, **raw}
        where = f"run {i + 1} ({entry.get('name') or entry.get('app') or entry.get('file')})"
        unknown = set(entry) - FIELDS
        if unknown:
            raise ValueError(f"{where}: unknown fields {sorted(unknown)}")
        for key in ("name", "app", "model", "size", "system", "steps", "prefs"):
            if entry.get(key) is not None and not isinstance(entry[key], str):
                raise ValueError(f"{where}: {key} is a string")
        for key in ("trace", "settle", "outside_port_rect", "saves", "record_traps"):
            if not isinstance(entry.get(key, False), bool):
                raise ValueError(f"{where}: {key} is true or false")
        if entry.get("size") is not None:
            try:
                _size(entry["size"])
            except ValueError as e:
                raise ValueError(f"{where}: {e}") from None
        files = _files(entry)
        if not files or not all(isinstance(f, str) and f for f in files):
            raise ValueError(f"{where}: no file")
        entry["file"] = [str(base / f) for f in files]
        if entry.get("system"):
            entry["system"] = str(base / entry["system"])
        if entry.get("boot_image"):
            entry["boot_image"] = str(base / entry["boot_image"])
        if entry.get("dump_volume"):
            entry["dump_volume"] = str(base / entry["dump_volume"])
        if entry.get("prefs"):
            entry["prefs"] = str(base / entry["prefs"])
        if entry.get("reference") is not None:
            if not isinstance(entry["reference"], str) or not entry["reference"]:
                raise ValueError(f"{where}: reference is a folder of reference screenshots")
            entry["reference"] = str(base / entry["reference"])
        entry.setdefault("name", default_name(entry))
        if not NAME_RE.fullmatch(entry["name"]):
            raise ValueError(f"{where}: a name is letters, digits, _ . + -")
        if entry["name"] in names:
            raise ValueError(f"{where}: there's another run named {entry['name']!r}")
        names.add(entry["name"])
        if entry.get("model") is None:
            entry["model"] = "plus"
        if entry["model"] not in MODELS:
            raise ValueError(f"{where}: model is one of {', '.join(repr(m) for m in MODELS)}")
        for key, kind in (("wait", (int, float)), ("timeout", (int, float)),
                          ("memory", int), ("depth", int), ("row_bytes", int),
                          ("speed", (int, float))):
            value = entry.get(key)
            zero = key == "wait"
            if value is not None and (not isinstance(value, kind) or isinstance(value, bool)
                                      or value < 0 or (value == 0 and not zero)):
                raise ValueError(f"{where}: {key} is a number, "
                                 + ("0 or more" if zero else "more than 0"))
        if entry.get("os_version") is not None:
            v = entry["os_version"]
            if isinstance(v, bool) or not isinstance(v, int) or not 0x600 <= v <= 0x922:
                raise ValueError(f"{where}: os_version is a packed version, 0x600 to 0x922")
        if entry.get("depth") not in (None, 1, 2, 4, 8, 16, 32):
            raise ValueError(f"{where}: depth is 1, 2, 4, 8, 16 or 32")
        if entry.get("depth") not in (None, 1) and not MODELS[entry["model"]].color:
            raise ValueError(f"{where}: a Mac Plus's screen is black and white: "
                             "depth needs a model with a colour screen")
        if entry.get("row_bytes") is not None and not row_bytes_ok(entry["row_bytes"]):
            raise ValueError(f"{where}: {ROW_BYTES}")
        if entry.get("start_time") is not None:
            if isinstance(entry["start_time"], bool) or not isinstance(
                    entry["start_time"], (str, int)):
                raise ValueError(f"{where}: start_time is a date or Mac seconds")
            try:
                entry["start_time"] = parse_start_time(entry["start_time"])
            except ValueError as e:
                raise ValueError(f"{where}: start_time: {e}") from None
        try:
            parsed = parse_steps(entry.get("steps") or "")
        except StepError as e:
            raise ValueError(f"{where}: {e}") from None
        tolerance = entry.get("reference_tolerance")
        if tolerance is not None and (not isinstance(tolerance, int)
                                      or isinstance(tolerance, bool)
                                      or not 0 <= tolerance <= 255):
            raise ValueError(f"{where}: reference_tolerance is 0 to 255")
        if tolerance is not None and entry.get("reference") is None:
            raise ValueError(f"{where}: reference_tolerance needs a reference")
        version, clock = entry.get("version"), entry.get("clock")
        if version is not None and (not isinstance(version, int)
                                    or isinstance(version, bool) or version != STRICT_VERSION):
            raise ValueError(f"{where}: version is {STRICT_VERSION}")
        if clock is not None and clock != STRICT_CLOCK:
            raise ValueError(f"{where}: clock is {STRICT_CLOCK!r}")
        strict = (entry.get("reference") is not None
                  or any(s[0] in ASSERT_OPS for s in parsed))
        if strict and (version is None or clock is None):
            raise ValueError(f"{where}: a strict run (assertions or a reference) needs "
                             f"version {STRICT_VERSION} and clock {STRICT_CLOCK!r}")
        runs.append(entry)
    return runs


def one_argv(entry: dict, out: Path) -> list[str]:
    """The command line of `one` for entry, writing to out."""
    argv = [*entry["file"], "--out", str(out), "--model", entry["model"]]
    for key in ("app", "depth", "size", "row_bytes", "memory", "system", "speed", "wait",
                "steps", "boot_image", "dump_volume", "start_time", "version", "clock",
                "reference", "reference_tolerance", "prefs", "os_version"):
        if entry.get(key) not in (None, ""):
            argv += [f"--{key.replace('_', '-')}", str(entry[key])]
    if entry.get("settle"):
        argv.append("--settle")
    if entry.get("trace"):
        argv.append("--trace-traps")
    if entry.get("outside_port_rect"):
        argv.append("--outside-port-rect")
    if entry.get("saves"):
        argv.append("--saves")
    if entry.get("record_traps"):
        argv.append("--record-traps")
    return argv


# =========================================================================
# One run, in this process
# =========================================================================
class Run:
    """One run of an application, on a Display of its own."""

    def __init__(self, args):
        self.args = args
        self.out = Path(args.out)
        self.steps = parse_steps(args.steps or "")
        self.started = time.monotonic()
        self.seen = []                  # every process launched, in order
        self.launched = None            # when the first was
        self.gui_errors: list[str] = []
        self.step_errors: list[str] = []
        self.shots: dict[str, str] = {}
        self._held = None               # the widget the mouse button went down in
        self.assertions = 0             # assert_* steps and reference comparisons made
        self.failed_step: int | None = None
        self.failure: str | None = None
        # A counter for the speaker, only when a step will listen to it:
        # having an output at all is what turns the speaker on.
        self.audio = (_AudioCounter() if any(s[0] == "assert_audio_during"
                                             for s in self.steps) else None)
        self.result = {
            "name": self.out.name, "file": args.file, "app": args.app, "model": args.model,
            "os_version": getattr(args, "os_version", None),
            "start_time": getattr(args, "start_time", None),
            "version": getattr(args, "version", None), "clock": getattr(args, "clock", None),
            "reference": getattr(args, "reference", None),
            "reference_tolerance": getattr(args, "reference_tolerance", None),
            "saves": bool(getattr(args, "saves", False)), "save_root": None,
            "prefs": getattr(args, "prefs", None),
            "record_traps": getattr(args, "record_traps", None),
            "assertions": 0, "failed_step": None,
            "outcome": None, "elapsed": None, "first_window": None, "settled": None,
            "busy": None, "processes": [],
            "system_errors": [],
            "internal_errors": [], "gui_errors": self.gui_errors,
            "step_errors": self.step_errors, "steps_done": 0, "screenshots": self.shots,
        }
        self.d = None
        self.busy = None                # the last wait's busy share

    # -- the record ------------------------------------------------------
    def finish(self, outcome: str | None = None, error: str | None = None) -> dict:
        r = self.result
        if error:
            r["error"] = error
        r["assertions"] = self.assertions
        r["failed_step"] = self.failed_step
        if self.failure is not None:
            r["failure"] = self.failure
        if self.d is not None:
            r["processes"] = [self._process(p) for p in self.seen]
            r["system_errors"] = [{"app": a, "id": i, "message": m}
                                  for a, i, m in self.d.system_errors]
            r["internal_errors"] = [{"app": p["name"], "error": p["internal_error"]}
                                    for p in r["processes"] if p["internal_error"]]
            r["host_dialogs"] = self._host_dialogs()
            seen = self.d.system.outside_port_rect
            if seen is not None:
                r["outside_port_rect"] = sorted(
                    list(seen.values()), key=lambda n: (-n["times"], n["port"], n["via"]))
        r["outcome"] = outcome or self._outcome()
        r["elapsed"] = round(time.monotonic() - self.started, 2)
        return r

    def _outcome(self) -> str:
        r = self.result
        if self.failure is not None:
            return "failed"
        if r["internal_errors"]:
            return "internal error"
        if r["system_errors"]:
            return "system error"
        if any(p["faulted"] for p in r["processes"]):
            return "faulted"
        return "running" if any(p["running"] for p in r["processes"]) else "quit"

    def _process(self, proc) -> dict:
        running = proc in self.d.processes
        runner = proc.runner
        rec = {"name": proc.name, "running": running, "faulted": proc.faulted,
               "windows": self._windows(proc) if running else [],
               "unimplemented": dict(runner.unimplemented_calls) if runner else {},
               "missing_asked": dict(runner.missing_asked) if runner else {},
               "internal_error": runner.internal_error if runner else None,
               "trap_patches": {trap_name(key): {"addr": patch.addr, "owner": patch.owner,
                                                  "prev": patch.prev, "permanent": patch.permanent}
                                for key, patch in (runner.patches.items() if runner else {})},
               "cycles": runner.cycles if runner else 0,
               "frame_phase": runner.frame_phase if runner else {}}
        return rec

    def _windows(self, proc) -> list[dict]:
        out = []
        try:
            with self.d.system.lock:
                for rec in proc.windows:
                    w = {"title": rec.title, "visible": bool(rec.visible)}
                    if proc.runner and rec.window_kind == dialogKind:
                        w["text"] = self._dialog_text(proc, rec)
                    out.append(w)
        except Exception as e:  # noqa: BLE001 - records an application damaged
            out.append({"error": repr(e)})
        return out

    @staticmethod
    def _host_dialogs() -> list[dict]:
        """macrt's own dialogs that are up (Standard File's, alerts), which
        aren't the Mac's windows: each one's title and what it says."""
        return [{"title": w.windowTitle(),
                 "text": [label.text() for label in w.findChildren(QLabel)
                          if label.isVisible() and label.text()]}
                for w in QApplication.topLevelWidgets()
                if w.isVisible() and w.windowType() == Qt.WindowType.Dialog]

    @staticmethod
    def _dialog_text(proc, rec) -> list[str]:
        """A dialog's static text, with ParamText's strings put in: an
        alert's message, such as what the application needs to run."""
        mem = proc.system.mem
        params = []
        for i in range(4):
            h = proc.world.r32(lowmem.DAStrings + 4 * i) & mem.system.addr_mask
            params.append(mem.r_pstr(mem.r32(h) & mem.system.addr_mask) if h and mem.r32(h) else b"")
        out = []
        for item in dialogs.items(mem, dialogs.Dialog(mem, rec.addr).items):
            h = item.handle & mem.system.addr_mask
            if item.type == statText and not item.hidden and h and mem.r32(h) & mem.system.addr_mask:
                text = dialogs.substitute(proc.runner.tb.contents(h), params)
                out.append(text.decode("mac_roman").replace("\r", "\n"))
        return out

    # -- running ---------------------------------------------------------
    def go(self) -> dict:
        args = self.args
        targets, disks, _filers, error = open_targets(SimpleNamespace(file=args.file, app=args.app,
                                                                      list=False, view=False))
        if error:
            return self.finish("can't open", error)
        if not targets:
            return self.finish("can't open", "no application to run")
        if all(view for _, view in targets):
            return self.finish("no code")
        system_file = None
        if args.system:
            try:
                system_file = open_application(args.system, "System")
            except (OSError, ValueError) as e:
                return self.finish("can't open", str(e))
        self.app = QApplication.instance() or QApplication(["macrt-survey"])
        sys.excepthook = self._gui_error        # before the Display, which keeps it
        size = _size(args.size) if args.size else (640, 480)
        save_root = None
        if getattr(args, "saves", False):
            # The title's saves, keyed to its first file's bytes: readied
            # here so a store that can't be opened is this run's error,
            # restored by the Display, harvested at its shutdown.
            from .saves import prepare_store
            archive = next((Path(f) for f in args.file if Path(f).is_file()), None)
            if archive is None:
                return self.finish("can't open", "saves: no file to key the save folder to")
            try:
                save_root = str(prepare_store(archive))
            except (OSError, ValueError) as e:
                return self.finish("can't open", f"saves: {e}")
            self.result["save_root"] = save_root
        try:
            self.d = d = SurveyDisplay(self.seen, DisplayConfig(
                host="screen", screen_size=size, system_file=system_file, speed=args.speed,
                model=args.model, depth=args.depth, row_bytes=args.row_bytes, disks=disks,
                sound=False, boot_image=getattr(args, "boot_image", None),
                start_time=getattr(args, "start_time", None), save_root=save_root,
                prefs=getattr(args, "prefs", None),
                os_version=getattr(args, "os_version", None),
                record=getattr(args, "record_traps", None)), audio=self.audio)
        except (OSError, ValueError) as e:
            return self.finish("can't open", str(e))
        if args.outside_port_rect:
            d.system.outside_port_rect = {}
        d.show()
        logging.basicConfig(format="macrt: %(message)s")
        logging.getLogger("macrt").setLevel(logging.DEBUG if args.trace_traps else logging.INFO)
        self.launched = time.monotonic()
        try:
            for f, view in targets:
                if not view:
                    d.launch(f.name, None, app=f, trace=args.trace_traps,
                             record=args.record_traps,
                             memory=args.memory * 1024 if args.memory else None)
        except (MemoryError, ValueError) as e:
            d.shutdown(quit_app=False)
            return self.finish("can't open", str(e))
        if self.wait(args.wait, args.settle):
            self.result["settled"] = round(time.monotonic() - self.launched, 2)
        self.result["busy"] = self.busy
        self.run_steps()
        self.wait(0.3)
        if getattr(args, "dump_volume", None):
            try:
                from .dump_volume import write_volume
                write_volume(d.system.files.boot, args.dump_volume)
            except Exception as e:  # noqa: BLE001 - record, do not lose the run
                self.step_errors.append(f"dump-volume: {e!r}")
        if not d.shutting_down:
            try:
                self.shoot(END_SHOT)
            except StepFailure as e:      # end.png against its reference, if it has one
                if self.failure is None:
                    self._fail(len(self.steps), (END_SHOT,), e)
        result = self.finish()
        d.shutdown(quit_app=False)
        d.join()
        d.flush_saves()             # again, after the threads: nothing writes now
        return result

    def run_steps(self) -> None:
        """The steps, in order.  A failed assertion stops them (see _fail);
        any other step that can't be done is noted and the rest still run,
        as before."""
        for i, step in enumerate(self.steps):
            if not self.d.processes:
                break
            try:
                self.do(step)
            except StepFailure as e:
                self._fail(i, step, e)
                break
            except Exception as e:  # noqa: BLE001 - a step that can't be done here
                self.step_errors.append(f"{step}: {e!r}")
            self.result["steps_done"] += 1

    def _fail(self, index: int, step: tuple, error: StepFailure) -> None:
        """An assertion or reference failed at step index (zero-based;
        len(steps) for the end shot's reference): record it, shoot
        failure.png, and stop.  steps_done stays at the steps before it."""
        self.failed_step = index
        self.failure = str(error)
        self.step_errors.append(f"{step}: {error}")
        try:
            self.shoot_failure()
        except Exception:             # the screen may be gone with the guest
            pass

    def shoot_failure(self) -> None:
        """failure.png: the screen as it was when a step failed.  Not a
        named screenshot: not in screenshots, never compared."""
        self.picture().save(str(self.out / f"{FAILURE_SHOT}.png"))

    def _gui_error(self, etype, value, tb) -> None:
        text = "".join(traceback.format_exception(etype, value, tb))
        self.gui_errors.append(text)
        print("macrt: error on the GUI thread\n" + text, file=sys.stderr, end="")

    def wait(self, secs: float, settle: bool = False) -> bool:
        """Wait secs; with settle, only until the screen has settled, if
        that's sooner (see SETTLE_QUIET).  Whether it had.  self.busy is
        the share of a processor taken in its last BUSY_WINDOW."""
        deadline = time.monotonic() + secs
        looks: collections.deque = collections.deque()
        look = 0.0
        load = collections.deque([(time.monotonic(), time.process_time())])
        try:
            while self.d.processes and time.monotonic() < deadline:
                QTest.qWait(20)
                if not self.d.processes:        # the last has quit: its screen may be gone
                    break
                if self.result["first_window"] is None and any(
                        rec.visible for p in list(self.d.processes) for rec in list(p.windows)):
                    self.result["first_window"] = round(time.monotonic() - self.launched, 2)
                now = time.monotonic()
                load.append((now, time.process_time()))
                while now - load[1][0] >= BUSY_WINDOW:
                    load.popleft()
                if settle and now >= look:
                    look = now + SETTLE_LOOK
                    picture = hash(self._picture_bytes()) if self._asking(now) else None
                    if settled(looks, now, picture):
                        return True
            return False
        finally:
            (t0, p0), (t1, p1) = load[0], load[-1]
            self.busy = round((p1 - p0) / (t1 - t0), 2) if t1 > t0 else None

    def _asking(self, now: float) -> bool:
        """Whether every process is asking for input: or macrt's own dialog
        is up, waiting for the user."""
        if self._host_dialogs():
            return True
        return all(asking(p.events, now) for p in list(self.d.processes))

    def _picture_bytes(self) -> bytes:
        image = self.picture().toImage()
        return image.constBits().asstring(image.sizeInBytes())

    def do(self, step: tuple) -> None:
        op, d = step[0], self.d
        screen = self._key_target() if op in "kKC" else d.screen_widget
        if op in ("w", "W"):
            self.wait(step[1], op == "W")
        elif op == "c":
            self.press(*step[1])
            self.wait(CLICK_HOLD)
            self.release(*step[1])
        elif op == "d":
            first, *rest = step[1]
            self.press(*first)
            for pt in rest:
                self.wait(DRAG_PACE)
                self.move(*pt)
            self.wait(DRAG_PACE)
            self.release(*rest[-1])
        elif op == "k":
            for ch in step[1]:
                if ch == "\n":
                    QTest.keyClick(screen, Qt.Key.Key_Return)
                elif ch == "\t":
                    QTest.keyClick(screen, Qt.Key.Key_Tab)
                else:
                    QTest.keyClicks(screen, ch)
                self.wait(TYPING_PACE)
        elif op == "K":
            key = key_named(step[1])
            if step[2] is None:
                QTest.keyClick(screen, key)
            else:
                QTest.keyPress(screen, key)
                self.wait(step[2])
                QTest.keyRelease(screen, key)
        elif op == "C":
            ch = step[1]
            key = key_named(ch.upper()) if ch.isascii() and ch.isalnum() else ch
            QTest.keyClick(screen, key, Qt.KeyboardModifier.ControlModifier)
        elif op == "s":
            self.shoot(step[1])
        elif op == "assert_pixel":
            self.assertions += 1
            actual = self._pixel_at(step[1])
            if pixel_matches(actual, step[2], step[3]) == step[4]:
                raise StepFailure(f"pixel {step[1]} is {actual}, "
                                  f"{'not ' if step[4] else ''}expected {step[2]}"
                                  f"{f' within {step[3]}' if step[3] else ''}")
        elif op == "run_until_pixel":
            _, point, rgb, tolerance, timeout, negated = step
            deadline = time.monotonic() + timeout
            while True:
                actual = self._pixel_at(point)
                if pixel_matches(actual, rgb, tolerance) != negated:
                    break
                if not d.processes:
                    raise StepFailure(f"pixel {point} never became "
                                      f"{'not ' if negated else ''}{rgb}: the guest quit")
                if time.monotonic() >= deadline:
                    raise StepFailure(f"pixel {point} is {actual} after {timeout:g}s, "
                                      f"expected {'not ' if negated else ''}{rgb}"
                                      f"{f' within {tolerance}' if tolerance else ''}")
                self.wait(PIXEL_POLL)
        elif op == "assert_memory_word":
            self.assertions += 1
            try:
                actual = d.system.mem.r16(step[1])
            except Exception as e:    # noqa: BLE001 - outside RAM is a failed read
                raise StepFailure(f"memory ${step[1]:X} can't be read: {e}") from None
            if actual != step[2]:
                raise StepFailure(f"memory ${step[1]:X} is ${actual:04X}, "
                                  f"expected ${step[2]:04X}")
        elif op == "assert_audio_during":
            self.assertions += 1
            heard = self.audio.snapshot() if self.audio else 0
            self.wait(step[1])
            heard = (self.audio.snapshot() if self.audio else 0) - heard
            if heard < step[2]:
                raise StepFailure(f"audio: {heard} non-silent samples in {step[1]:g}s, "
                                  f"expected at least {step[2]}")
        elif op == "O":
            d.dismiss_alerts()
        elif op == "A":
            _, cls_code, eid_code, params = step
            self._apple_event(cls_code, eid_code, params)
        elif op == "M":
            _, menu_id, item_id = step
            self._menu_select(menu_id, item_id)
        elif op == "L":
            self._list_dialog_items()
        elif op == "@":
            _, item_ref = step
            self._click_dialog_item(item_ref)

    def _pixel_at(self, point: tuple[int, int]) -> tuple[int, int, int]:
        """The rendered pixel at h,v (x,y), as (r, g, b)."""
        h, v = point
        image = self.picture().toImage()
        if not (0 <= h < image.width() and 0 <= v < image.height()):
            raise StepFailure(f"pixel {point} is outside the {image.width()}x{image.height()} screen")
        colour = image.pixelColor(h, v)
        return colour.red(), colour.green(), colour.blue()

    def _key_target(self):
        """Where typing goes: into macrt's own dialog (Standard File's, an
        alert) while one is up, as the host's keyboard would; else to the
        Mac's screen."""
        for w in reversed(QApplication.topLevelWidgets()):
            if w.isVisible() and w.windowType() == Qt.WindowType.Dialog:
                return w.focusWidget() or w
        return self.d.screen_widget

    # -- Apple events -------------------------------------------------------
    def _apple_event(self, cls_code: int, eid_code: int,
                     params: dict[int, tuple[int, int, bytes]]) -> None:
        """Send an Apple event to each running process that takes
        high-level events, by AECreateDesc + AECreateAppleEvent + AESend."""
        from .m68k import glue_aevents as ae
        from .m68k.trapdefs import TRAP_NAMES  # keep trap names loaded

        cls = cls_code.to_bytes(4, "big")
        eid = eid_code.to_bytes(4, "big")

        for proc in list(self.d.processes):
            if not ae.aware(proc):
                continue
            t = proc.runner
            # Build target descriptor: current process (self)
            psn = struct.pack(">II", 0, ae.kCurrentProcess)
            target = t.ptr(psn)
            target_desc = t.ptr(bytes(4))
            err = t("AECreateDesc", ae._code("psn "), psn, len(psn), target_desc)
            if err != ae.noErr:
                continue
            event = t.ptr(bytes(4))
            err = t("AECreateAppleEvent", cls_code, eid_code, target_desc,
                    0, 0, event)
            if err != ae.noErr:
                continue
            for keyword, (dtype, data) in params.items():
                data_ptr = t.ptr(data)
                err = t("AEPutParamPtr", event, keyword, dtype,
                        data_ptr, len(data))
                if err != ae.noErr:
                    break
            else:
                reply = t.ptr(bytes(4))
                err = t("AESend", event, reply, ae.kAEWaitReply, 0, 0, 0, 0)
                if err != ae.noErr:
                    continue

    # -- Menu selection ------------------------------------------------------
    def _menu_select(self, menu_id: int, item_id: int) -> None:
        """Select menu_id/item_id in the front process's menu bar, as if
        the user had chosen it.  Sets the process's menu_choice so its
        next MenuChoice trap returns (menu_id << 16) | item_id, exactly
        as MenuSelect would."""
        front = self.d.front_process
        if front is None:
            front = self.d.processes[0] if self.d.processes else None
        if front is None:
            raise StepFailure("no running process for menu select")
        # item_id is 1-based, like the Menu Manager
        front.menu_choice = (menu_id << 16) | item_id

    # -- List dialog items ---------------------------------------------------
    def _list_dialog_items(self) -> None:
        """Print every visible dialog's items (index, type, rect, text)
        so the user can pick one for the @ step."""
        from .toolbox.dialogs import Dialog, items as dialog_items, statText, editText, ctrlItem

        any_dialog = False
        for proc in list(self.d.processes):
            for rec in proc.windows:
                if rec.window_kind != dialogKind:
                    continue
                any_dialog = True
                print(f"Dialog '{rec.title}' items:")
                for item in dialog_items(proc.system.mem, Dialog(proc.system.mem, rec.addr).items):
                    kind_name = {statText: "statText", editText: "editText",
                                 ctrlItem: "ctrlItem"}.get(item.type, f"type{item.type}")
                    state = "" if item.enabled else " (disabled)"
                    print(f"  [{item.number}] {kind_name}{state} {item.rect}")
                    try:
                        txt = item.data.decode("mac_roman", errors="replace")
                        print(f"      text: {txt!r}")
                    except Exception:
                        pass
        if not any_dialog:
            print("No dialogs currently visible")

    # -- Click dialog item ---------------------------------------------------
    def _click_dialog_item(self, item_ref: int | str) -> None:
        """Click a dialog item by index (@ 3) or by text (@ "OK")."""
        from .toolbox.dialogs import Dialog, items as dialog_items

        for proc in list(self.d.processes):
            for rec in proc.windows:
                if rec.window_kind != dialogKind:
                    continue
                for item in dialog_items(proc.system.mem, Dialog(proc.system.mem, rec.addr).items):
                    match = False
                    if isinstance(item_ref, int):
                        match = item.number == item_ref
                    else:
                        try:
                            txt = item.data.decode("mac_roman", errors="replace")
                            match = item_ref.lower() in txt.lower()
                        except Exception:
                            match = False
                    if match and item.enabled and not item.hidden:
                        # Click at the center of the item's rect.  The rect
                        # is in the dialog's local coordinates: put it in
                        # Mac global coordinates first (press takes those
                        # and converts to host ones itself).  Passing the
                        # local center as if global landed the click at
                        # the dialog's top-left offset from where the item
                        # is -- BSNG's Random/Calculate buttons never
                        # fired, only Return (the default button) did.
                        r = item.rect
                        g = rec.local_to_global(Point((r.top + r.bottom) // 2,
                                                      (r.left + r.right) // 2))
                        self.press(g.h, g.v)
                        self.wait(CLICK_HOLD)
                        self.release(g.h, g.v)
                        return
        raise StepFailure(f"dialog item {item_ref!r} not found or disabled")

    # -- the mouse, at Mac global coordinates ----------------------------
    def _target(self, h: int, v: int):
        g = self.d.global_from_mac(Point(v, h))
        w = QApplication.activePopupWidget() or self._held or QApplication.widgetAt(g)
        if w is None:
            w = self.d.screen_widget
        return w, g

    def press(self, h: int, v: int) -> None:
        w, g = self._target(h, v)
        self._held = w
        QTest.mousePress(w, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         w.mapFromGlobal(g))

    def move(self, h: int, v: int) -> None:
        w, g = self._target(h, v)
        QTest.mouseMove(w, w.mapFromGlobal(g))

    def release(self, h: int, v: int) -> None:
        w, g = self._target(h, v)
        self._held = None
        try:
            QTest.mouseRelease(w, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                               w.mapFromGlobal(g))
        except RuntimeError:            # the press closed the window it was in
            screen = self.d.screen_widget
            QTest.mouseRelease(screen, Qt.MouseButton.LeftButton,
                               Qt.KeyboardModifier.NoModifier, screen.mapFromGlobal(g))

    def shoot(self, name: str) -> None:
        """A screenshot, name.png, of the picture.  With a reference, it is
        compared against [<reference>/]name.png: every named screenshot
        must have one, the end shot only if it has one.  A mismatch (or a
        missing or different-sized reference) fails the step; the reference
        folder is only ever read, never regenerated."""
        image = self.picture().toImage()
        image.save(str(self.out / f"{name}.png"))
        self.shots[name] = f"{name}.png"
        reference = getattr(self.args, "reference", None)
        if reference and name != FAILURE_SHOT:
            path = Path(reference) / f"{name}.png"
            if name == END_SHOT and not path.exists():
                return
            self.assertions += 1
            tolerance = getattr(self.args, "reference_tolerance", None) or 0
            differing = count_differing(image, path, tolerance)
            if differing:
                raise StepFailure(f"{name}.png: {differing} pixels differ from {path}"
                                  + (f" beyond a tolerance of {tolerance}" if tolerance else ""))

    def picture(self):
        """The Mac's screen as it looks, with macrt's own dialogs over it
        (Standard File's, alerts), kept on it, and the menu pulled down if
        one is."""
        screen = self.d.screen_widget
        pixmap = screen.grab()
        painter = QPainter(pixmap)
        shown = [w for w in QApplication.topLevelWidgets() if w.isVisible()]
        for kind in (Qt.WindowType.Dialog, Qt.WindowType.Popup):
            for w in shown:
                if w.windowType() != kind:
                    continue
                at = screen.mapFromGlobal(w.mapToGlobal(w.rect().topLeft()))
                if kind == Qt.WindowType.Dialog:
                    at.setX(max(0, min(at.x(), pixmap.width() - w.width())))
                    at.setY(max(0, min(at.y(), pixmap.height() - w.height())))
                painter.drawPixmap(at, w.grab())
        painter.end()
        return pixmap


def asking(events, now: float) -> bool:
    """Whether a process is asking for input, by its event queue: waiting
    for an event, or asking over and over whether there's one (or whether
    the button or a key is down), but not reading the clock (TickCount or
    Delay) as it does, as a splash screen that goes on by itself after a
    while does, whether it waits for events between or not."""
    if now - events.timed_at < ASKED:
        return False
    return (events.waiting or now - events.waited_at < ASKED
            or now - events.asked_at < ASKED)


def settled(looks: collections.deque, now: float, picture) -> bool:
    """Whether the screen has settled, at a look at it now: picture is
    what it shows (a hash of it), or None if not every process is asking
    for an event.  looks has the looks before, since they all were."""
    if picture is None:
        looks.clear()
        return False
    looks.append((now, picture))
    while now - looks[0][0] > 2 * SETTLE_QUIET:
        looks.popleft()
    if now - looks[0][0] < 2 * SETTLE_QUIET - SETTLE_LOOK:
        return False
    before = {p for t, p in looks if now - t > SETTLE_QUIET}
    since = {p for t, p in looks if now - t <= SETTLE_QUIET}
    return len(since) <= 2 and since == before


def _size(text: str) -> tuple[int, int]:
    size = _screen_size(text)
    if size is None:
        raise ValueError(f"{text!r} isn't a screen size, e.g. 640x480")
    return size


class SurveyDisplay(Display):
    """A Display that remembers every process launched on it, the ones
    that have quit too.  With an audio counter, it also listens: the
    counter is one of the speaker's outputs, so assert_audio_during can
    count what was played.  Set before super().__init__, which asks for
    the outputs."""

    def __init__(self, seen: list, config: DisplayConfig, audio=None):
        self._audio = audio
        super().__init__(config)
        self.seen = seen

    def _sound_outputs(self) -> list:
        outputs = super()._sound_outputs()
        if self._audio is not None:
            outputs.append(self._audio)
        return outputs

    def launch(self, *args, **kwargs):
        proc = super().launch(*args, **kwargs)
        self.seen.append(proc)
        return proc


def run_one(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    faulthandler.enable()               # a crash's Python stack, into the log
    if hasattr(signal, "SIGUSR1"):      # and every thread's, when it takes too long
        faulthandler.register(signal.SIGUSR1, all_threads=True)
    run = Run(args)
    try:
        result = run.go()
    except Exception as e:  # noqa: BLE001 - macrt itself failed; say so in the result
        traceback.print_exc()
        result = run.finish("internal error", f"{type(e).__name__}: {e}")
    (out / "result.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(f"{result['name']}: {result['outcome']}")
    sys.stdout.flush()
    sys.stderr.flush()
    if run.d is not None and run.d.restarting:
        # A bumped SystemVersion (macrt.prefs): relaunch with these very
        # operands; the restarted run overwrites result.json.
        os.execvp(sys.orig_argv[0], sys.orig_argv)
    # An application's thread can still be in its CPU's native code: leave
    # without the interpreter's tidying up, which could crash with it.
    os._exit(0 if result["outcome"] in ("running", "quit") else 1)


# =========================================================================
# Many runs, each in a process of its own
# =========================================================================
def _child_env() -> dict:
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    root = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join([root, *filter(None, [env.get("PYTHONPATH")])])
    return env


def time_limit(entry: dict, timeout: float | None = None) -> float:
    """How long entry may take in all: its own timeout, or timeout, or
    as long as its wait and steps take and SPARE_TIME more."""
    if entry.get("timeout"):
        return entry["timeout"]
    if timeout:
        return timeout
    wait = entry.get("wait")
    return (DEFAULT_WAIT if wait is None else wait) \
        + steps_time(parse_steps(entry.get("steps") or "")) + SPARE_TIME


def run_entry(entry: dict, out: Path, timeout: float | None = None) -> dict:
    """Run entry in a process of its own, into out/its name; its result."""
    folder = out / entry["name"]
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    argv = [sys.executable, "-m", "macrt.survey", "one", *one_argv(entry, folder)]
    started = time.monotonic()
    with open(folder / "log.txt", "wb") as log:
        child = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, env=_child_env())
        try:
            status = child.wait(timeout=time_limit(entry, timeout))
        except subprocess.TimeoutExpired:
            status = None
            if hasattr(signal, "SIGUSR1"):
                child.send_signal(signal.SIGUSR1)       # its stacks, into the log
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            child.kill()
            child.wait()
    elapsed = round(time.monotonic() - started, 2)
    path = folder / "result.json"
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = {"name": entry["name"], "file": entry["file"],
                  "app": [entry["app"]] if entry.get("app") else [],
                  "model": entry["model"], "processes": [], "system_errors": [],
                  "internal_errors": [], "screenshots": {
                      p.stem: p.name for p in sorted(folder.glob("*.png"))},
                  "outcome": "timeout" if status is None else "crashed",
                  "exit_status": status}
        if status is not None and status < 0:
            try:
                result["signal"] = signal.Signals(-status).name
            except ValueError:
                pass
    result["elapsed"] = elapsed
    path.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return result


def run_list(entries: list[dict], out: Path, jobs: int, timeout: float | None = None,
             echo=print, resume: bool = False) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    order = {e["name"]: i for i, e in enumerate(entries)}
    results = []
    if resume:
        results = [r for r in read_results(out) if r.get("name") in order]
        done = {r["name"] for r in results}
        entries = [e for e in entries if e["name"] not in done]
        echo(f"{len(done)} runs done before, {len(entries)} to run")
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(run_entry, e, out, timeout): e for e in entries}
        for n, future in enumerate(concurrent.futures.as_completed(futures), 1):
            result = future.result()
            results.append(result)
            echo(f"[{n}/{len(entries)}] {result['name']}: {result['outcome']} "
                 f"({result['elapsed']:.0f}s)")
    results.sort(key=lambda r: order.get(r["name"], len(order)))
    report = summarize(results)
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


# =========================================================================
# Reports
# =========================================================================
def read_results(out: Path) -> list[dict]:
    results = []
    for path in sorted(out.glob("*/result.json")):
        try:
            results.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return results


def _ranked(results: list[dict], key: str) -> list[dict]:
    """The names in each process's key counts, by how many runs have
    them, then how many times in all."""
    calls: dict[str, dict] = {}
    for r in results:
        made = collections.Counter()
        for p in r.get("processes", []):
            made.update(p.get(key, {}))
        for name, n in made.items():
            c = calls.setdefault(name, {"name": name, "runs": 0, "calls": 0, "examples": []})
            c["runs"] += 1
            c["calls"] += n
            if len(c["examples"]) < 5:
                c["examples"].append(r["name"])
    return sorted(calls.values(), key=lambda c: (-c["runs"], -c["calls"], c["name"]))


def summarize(results: list[dict]) -> dict:
    """What the runs did, in all: how many had each outcome, the
    unimplemented calls by how many runs made them, and the traps and
    Gestalt selectors asked for that macrt hasn't by how many runs asked."""
    outcomes = collections.Counter(r.get("outcome") for r in results)
    errors = collections.Counter(e["id"] for r in results for e in r.get("system_errors", [])
                                 if r.get("outcome") == "system error")
    no_window, at_a_dialog = [], {}
    for r in results:
        if r.get("outcome") != "running":
            continue
        shown = [[w for w in p.get("windows", []) if w.get("visible")]
                 for p in r.get("processes", [])]
        fronts = [windows[0] for windows in shown if windows]
        host = r.get("host_dialogs")
        if host:                                        # in front of every window
            at_a_dialog[r["name"]] = [host[-1]["title"], *host[-1]["text"]]
        elif not fronts:
            no_window.append(r["name"])
        elif fronts and fronts[0].get("text"):
            at_a_dialog[r["name"]] = fronts[0]["text"]
    timed = sorted((r for r in results if r.get("first_window") is not None),
                   key=lambda r: (-r["first_window"], r["name"]))
    busy = sorted((r for r in results
                   if r.get("outcome") == "running" and (r.get("busy") or 0) >= BUSY),
                  key=lambda r: (-r["busy"], r["name"]))
    outside = [[r["name"], len(r["outside_port_rect"])] for r in results
               if r.get("outside_port_rect")]
    return {
        "runs": len(results),
        "outcomes": {k: outcomes[k] for k in OUTCOMES if outcomes[k]},
        "by_outcome": {k: [r["name"] for r in results if r.get("outcome") == k]
                       for k in OUTCOMES if outcomes[k] and k not in ("running", "quit")},
        "unimplemented": _ranked(results, "unimplemented"),
        "missing_asked": _ranked(results, "missing_asked"),
        "system_error_ids": {str(k): n for k, n in sorted(errors.items())},
        "no_window": no_window,
        "at_a_dialog": at_a_dialog,
        "slowest_to_a_window": [[r["name"], r["first_window"]] for r in timed[:SLOWEST]],
        "busy": [[r["name"], r["busy"]] for r in busy],
        "outside_port_rect": outside,
    }


def format_report(report: dict, top: int = 20) -> str:
    lines = [f"{report['runs']} runs: " + ", ".join(
        f"{n} {k}" for k, n in report["outcomes"].items())]
    for outcome, names in report["by_outcome"].items():
        lines.append(f"  {outcome}: {', '.join(names)}")
    if report["system_error_ids"]:
        lines.append("system error IDs: " + ", ".join(
            f"{k} ({n})" for k, n in report["system_error_ids"].items()))
    for key, heading in (("unimplemented", "unimplemented, by how many runs call it:"),
                         ("missing_asked", "asked for but missing, by how many runs ask:")):
        if report.get(key):
            lines.append(heading)
            for c in report[key][:top]:
                lines.append(f"  {c['runs']:4} runs {c['calls']:8} calls  {c['name']}"
                             f"  ({', '.join(c['examples'])})")
    if report.get("no_window"):
        lines.append(f"running with no window: {', '.join(report['no_window'])}")
    if report.get("at_a_dialog"):
        lines.append("running at a dialog or alert:")
        for name, text in report["at_a_dialog"].items():
            said = " / ".join(text).replace("\n", " ")
            if len(said) > DIALOG_TEXT:
                said = said[:DIALOG_TEXT] + "…"
            lines.append(f"  {name}: {said}")
    if report.get("slowest_to_a_window"):
        lines.append("slowest to show a window: " + ", ".join(
            f"{name} ({secs:.1f} s)" for name, secs in report["slowest_to_a_window"]))
    if report.get("busy"):
        lines.append(f"busy at the end of their wait ({len(report['busy'])}): " + ", ".join(
            f"{name} ({share:.0%})" for name, share in report["busy"][:top]))
    if report.get("outside_port_rect"):
        lines.append(f"drew outside a portRect ({len(report['outside_port_rect'])}): "
                     + ", ".join(f"{name} ({n})" for name, n in report["outside_port_rect"]))
    return "\n".join(lines)


# =========================================================================
# Comparing two surveys
# =========================================================================
def image_difference(a, b) -> tuple[tuple[int, int, int, int], int] | str | None:
    """Where two QImages differ: the box (left, top, right, bottom) round
    the pixels that differ and how many do; a description if their sizes
    do; None if they're the same."""
    if a.size() != b.size():
        return f"size {a.width()}x{a.height()} -> {b.width()}x{b.height()}"
    a = a.convertToFormat(QImage.Format.Format_RGB32)
    b = b.convertToFormat(QImage.Format.Format_RGB32)
    w, h = a.width(), a.height()
    left, right, top, bottom, count = w, -1, h, -1, 0
    for y in range(h):
        ra, rb = _row(a, y, w), _row(b, y, w)
        if ra == rb:
            continue
        x = int.from_bytes(ra, "big") ^ int.from_bytes(rb, "big")
        n = 4 * w
        first = n - (x.bit_length() + 7) // 8           # the first byte that differs
        last = n - 1 - ((x & -x).bit_length() - 1) // 8  # and the last
        left, right = min(left, first // 4), max(right, last // 4)
        top, bottom = min(top, y), y
        pixels = array("I", x.to_bytes(n, "big"))
        count += len(pixels) - pixels.count(0)
    if bottom < 0:
        return None
    return (left, top, right + 1, bottom + 1), count


def count_differing(actual, path: Path, tolerance: int = 0) -> int:
    """How many pixels of QImage actual differ from the PNG at path, a
    pixel differing when any channel is more than tolerance apart.  The
    reference must exist, be readable and be the same size: anything else
    fails the shot (StepFailure), never quietly passes or rewrites it."""
    expected = QImage(str(path))
    if expected.isNull():
        raise StepFailure(f"reference {path}: no readable PNG there")
    if actual.size() != expected.size():
        raise StepFailure(f"reference {path} is {expected.width()}x{expected.height()}, "
                          f"the shot is {actual.width()}x{actual.height()}")
    a = actual.convertToFormat(QImage.Format.Format_RGB888)
    b = expected.convertToFormat(QImage.Format.Format_RGB888)
    differing = 0
    for y in range(a.height()):
        ra = _rgb_row(a, y, a.width())
        rb = _rgb_row(b, y, b.width())
        differing += sum(1 for i in range(0, len(ra), 3)
                         if abs(ra[i] - rb[i]) > tolerance
                         or abs(ra[i + 1] - rb[i + 1]) > tolerance
                         or abs(ra[i + 2] - rb[i + 2]) > tolerance)
    return differing


def _rgb_row(img, y: int, w: int) -> bytes:
    ptr = img.constScanLine(y)
    ptr.setsize(3 * w)
    return bytes(ptr)


def _row(img, y: int, w: int) -> bytes:
    ptr = img.constScanLine(y)
    ptr.setsize(4 * w)
    return bytes(ptr)


def compare(old: Path, new: Path) -> list[str]:
    """How the runs in new differ from those of the same name in old."""
    a = {r["name"]: r for r in read_results(old)}
    b = {r["name"]: r for r in read_results(new)}
    lines = []
    for name in sorted(set(a) | set(b)):
        if name not in b:
            lines.append(f"{name}: only in {old}")
            continue
        if name not in a:
            lines.append(f"{name}: only in {new}")
            continue
        ra, rb = a[name], b[name]
        if ra.get("outcome") != rb.get("outcome"):
            lines.append(f"{name}: {ra.get('outcome')} -> {rb.get('outcome')}")
        ua, ub = _calls(ra), _calls(rb)
        if ua != ub:
            gone, added = sorted(ua - ub), sorted(ub - ua)
            lines.append(f"{name}: unimplemented" + (f" -{', -'.join(gone)}" if gone else "")
                         + (f" +{', +'.join(added)}" if added else ""))
        sa, sb = ra.get("screenshots", {}), rb.get("screenshots", {})
        for shot in sorted(set(sa) | set(sb)):
            if shot not in sb or shot not in sa:
                lines.append(f"{name}/{shot}.png: only in {old if shot in sa else new}")
                continue
            ia, ib = QImage(str(old / name / sa[shot])), QImage(str(new / name / sb[shot]))
            if ia.isNull() or ib.isNull():
                lines.append(f"{name}/{shot}.png: can't be read")
                continue
            diff = image_difference(ia, ib)
            if isinstance(diff, str):
                lines.append(f"{name}/{shot}.png: {diff}")
            elif diff is not None:
                box, count = diff
                lines.append(f"{name}/{shot}.png: {count} pixels differ in {box}")
    return lines


def _calls(result: dict) -> set[str]:
    return {n for p in result.get("processes", []) for n in p.get("unimplemented", {})}


# =========================================================================
# The command line
# =========================================================================
def _start_time_arg(text: str) -> int:
    try:
        return parse_start_time(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


_START_TIME_HELP = ("start the Mac's clock at TIME instead of the host's: a date like "
                    "1990-01-01T12:00:00, or Mac seconds since 1904; its ticks then "
                    "count up from there in whole ticks")


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="python -m macrt.survey",
                                 description="Run Mac applications headless and report "
                                             "what they did.")
    sub = ap.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run each title a list names, several at a time")
    run.add_argument("list", help="the list of runs, JSON")
    run.add_argument("--out", required=True, help="the folder for the runs' results")
    run.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2),
                     help="how many to run at a time (default: half the processors)")
    run.add_argument("--timeout", type=float, metavar="SECS",
                     help="seconds each run may take in all, unless it says (default: "
                          f"its wait and steps take, and {SPARE_TIME:.0f} more)")
    run.add_argument("--only", action="append", default=[], metavar="NAME",
                     help="run only the runs of this name; repeat it for several")
    run.add_argument("--resume", action="store_true",
                     help="keep the runs already finished in OUT and run the rest")
    run.add_argument("--start-time", type=_start_time_arg, metavar="TIME",
                     help=_START_TIME_HELP + " (for runs that don't say)")
    one = sub.add_parser("one", help="run one application, in this process")
    one.add_argument("file", nargs="+", help="the application, or disk images")
    one.add_argument("--out", required=True, help="the folder for its results")
    one.add_argument("--app", action="append", default=[],
                     help="which application on the disk image, or a document of one")
    one.add_argument("--model", choices=list(MODELS), default="plus")
    one.add_argument("--depth", type=int, choices=[1, 2, 4, 8, 16, 32])
    one.add_argument("--size", help="the screen's size, e.g. 640x480")
    one.add_argument("--row-bytes", type=int, metavar="N",
                     help="how many bytes apart the screen's rows are, as macrt's --row-bytes")
    one.add_argument("--memory", type=int, metavar="K")
    one.add_argument("--system", metavar="FILE")
    one.add_argument("--os-version", type=parse_os_version, metavar="VERSION",
                     help="the System version to report, e.g. 9.2.2 (PPC default) "
                          "or 7.5.5 (other models)")
    one.add_argument("--speed", type=float)
    one.add_argument("--wait", type=float, default=DEFAULT_WAIT,
                     help=f"seconds to wait before the steps (default {DEFAULT_WAIT:.0f})")
    one.add_argument("--settle", action="store_true",
                     help="end that wait sooner, once the screen has settled (W)")
    one.add_argument("--steps", default="", help="what to do then, as in a list")
    one.add_argument("--trace-traps", action="store_true")
    one.add_argument("--outside-port-rect", action="store_true",
                     help="note drawing that lands outside a port's portRect")
    one.add_argument("--prefs", metavar="FILE",
                     help="per-application preferences (macrt.prefs) for this run")
    one.add_argument("--record-traps", metavar="FILE.jsonl",
                     help="record every trap the application calls to a JSONL "
                          "file (word, program counter, kind), for replay "
                          "comparison with TraceSink")
    one.add_argument("--saves", action="store_true",
                     help="run against the title's content-addressed saves (macrt.saves): "
                          "restore them at launch, harvest what changed at the end")
    one.add_argument("--boot-image", metavar="IMAGE.dsk",
                     help="load a disk image as the boot drive (Macintosh HD) instead "
                          "of the empty startup disk, as macrt's --boot-image")
    one.add_argument("--dump-volume", metavar="IMAGE.dsk",
                     help="write the boot volume to a raw HFS disk image after the "
                          "steps, as macrt's --dump-volume")
    one.add_argument("--start-time", type=_start_time_arg, metavar="TIME",
                     help=_START_TIME_HELP)
    one.add_argument("--version", type=int, metavar="N",
                     help=f"strict runs only: the play-script version, {STRICT_VERSION}")
    one.add_argument("--clock", metavar="CLOCK",
                     help=f"strict runs only: the clock, {STRICT_CLOCK!r}")
    one.add_argument("--reference", metavar="DIR",
                     help="compare each named screenshot exactly (within "
                          "--reference-tolerance) against DIR/NAME.png; DIR is "
                          "only read, never written")
    one.add_argument("--reference-tolerance", type=int, metavar="N",
                     help="how far apart a channel may be and still match, 0 to 255 "
                          "(default 0); needs --reference")
    report = sub.add_parser("report", help="sum up the runs in a folder again")
    report.add_argument("out")
    report.add_argument("--top", type=int, default=20,
                        help="how many unimplemented calls to show (default 20)")
    cmp = sub.add_parser("compare", help="what differs between two surveys' runs")
    cmp.add_argument("old")
    cmp.add_argument("new")
    args = ap.parse_args(argv)
    if args.command == "one":
        try:
            parsed = parse_steps(args.steps)
            if args.size:
                _size(args.size)
        except ValueError as e:
            ap.error(str(e))
        if args.version is not None and args.version != STRICT_VERSION:
            ap.error(f"--version is {STRICT_VERSION}")
        if args.clock is not None and args.clock != STRICT_CLOCK:
            ap.error(f"--clock is {STRICT_CLOCK!r}")
        if args.reference_tolerance is not None and not 0 <= args.reference_tolerance <= 255:
            ap.error("--reference-tolerance is 0 to 255")
        if args.reference_tolerance is not None and not args.reference:
            ap.error("--reference-tolerance needs --reference")
        strict = args.reference is not None or any(s[0] in ASSERT_OPS for s in parsed)
        if strict and (args.version is None or args.clock is None):
            ap.error(f"a strict run (assertions or a reference) needs --version "
                     f"{STRICT_VERSION} and --clock {STRICT_CLOCK}")
        if args.depth not in (None, 1) and not MODELS[args.model].color:
            ap.error("a Mac Plus's screen is black and white: --depth needs a model with a colour screen")
        if args.row_bytes is not None and not row_bytes_ok(args.row_bytes):
            ap.error(f"--{ROW_BYTES}")
    if args.command == "run" and args.jobs < 1:
        ap.error("--jobs is 1 or more")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.command == "one":
        return run_one(args)
    if args.command == "run":
        try:
            entries = load_list(args.list)
        except ValueError as e:
            print(f"macrt.survey: {e}", file=sys.stderr)
            return 2
        if getattr(args, "start_time", None) is not None:
            for e in entries:
                e.setdefault("start_time", args.start_time)
        if args.only:
            missing = set(args.only) - {e["name"] for e in entries}
            if missing:
                print(f"macrt.survey: no runs named {', '.join(sorted(missing))}",
                      file=sys.stderr)
                return 2
            entries = [e for e in entries if e["name"] in args.only]
        report = run_list(entries, Path(args.out), args.jobs, args.timeout,
                          resume=args.resume)
        print(format_report(report))
        return 1 if report["outcomes"].get("failed") else 0
    if args.command == "report":
        report = summarize(read_results(Path(args.out)))
        print(format_report(report, args.top))
        return 0
    lines = compare(Path(args.old), Path(args.new))
    print("\n".join(lines) if lines else "no differences")
    return 1 if lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
