"""
Event Manager: EventRecord and the per-process event queue.

The GUI thread posts input; the guest thread blocks in WaitNextEvent.
Event priority follows Inside Macintosh: activate events, then queued
input, then update events, then a null event once the sleep time runs out.

InputGlobals keeps the Event Manager's low-memory record of the mouse
and keyboard, for programs that read it themselves.
"""

from __future__ import annotations

import calendar
import datetime
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from . import lowmem
from .constants import (activateEvt, activeFlag, alphaLock, cmdKey, controlKey, everyEvent,
                        event_mask, kHighLevelEvent, mouseMovedMessage, nullEvent, optionKey,
                        osEvt, shiftKey, updateEvt)
from .types import Point, Rect

_T0 = time.monotonic()
# Where the tick clock starts: a minute in, macrt's own choice, not at 0.
# TickCount counts from startup, and a program launched as macrt starts
# would otherwise find it has only just begun: Castles Demo, while it was
# under 180, ran past the end of a list of its own into its own records.
STARTUP_TICKS = 60 * 60
MAC_1904 = 2082844800       # seconds from 1904-01-01 to 1970-01-01
# How often, in seconds, WaitNextEvent looks at where the mouse is while
# it sleeps with a mouse region
MOUSE_LOOK = 2 / 60

# The guest clock's fixed epoch, when one is set (see set_start_time):
# Mac seconds (since 1904) at the moment the clock was set, or None for
# the host's wall clock, as macrt runs by default.  One clock serves the
# process, so a Display with a start time sets it before anything runs
# on it; a survey run is a process of its own, and gets exactly that.
_START_TIME: int | None = None


def _elapsed() -> float:
    """Seconds since the guest clock's origin: whole steps of a tick
    are what the guest reads (tick_count, mac_seconds), never this
    in-between."""
    return time.monotonic() - _T0


def set_start_time(mac_secs: int) -> None:
    """Fix the guest clock at mac_secs (Mac seconds since 1904) and
    restart its ticks at STARTUP_TICKS: from now on TickCount, the Time
    global and file dates count up from there in whole ticks, instead
    of from the host's clock and whenever this module was imported.
    Two runs given the same start time then see the same dates and,
    for the same host waits, the same ticks."""
    global _T0, _START_TIME
    _T0 = time.monotonic()
    _START_TIME = mac_secs & 0xFFFFFFFF


def clear_start_time() -> None:
    """Back to the host's wall clock (the tick origin stays where
    set_start_time put it, so ticks never go backwards)."""
    global _START_TIME
    _START_TIME = None


def start_time() -> int | None:
    """The guest clock's fixed epoch in Mac seconds, or None."""
    return _START_TIME


def tick_count() -> int:
    """Ticks (1/60 s) since startup, like the TickCount trap."""
    return STARTUP_TICKS + int(_elapsed() * 60)


def to_next_tick() -> float:
    """How long, in ticks, until the next tick."""
    now = _elapsed() * 60
    return int(now) + 1 - now


def mac_seconds() -> int:
    """Seconds since 1904, as the Time global and file dates keep them:
    the fixed epoch plus whole elapsed seconds, or the host's local
    wall clock when none is set."""
    if _START_TIME is not None:
        return (_START_TIME + int(_elapsed())) & 0xFFFFFFFF
    return (calendar.timegm(time.localtime()) + MAC_1904) & 0xFFFFFFFF


def microseconds() -> int:
    """Microseconds since the guest clock's origin, for the
    Microseconds trap: in step with tick_count, not the host's."""
    return int(_elapsed() * 1_000_000)


def parse_start_time(text: str | int) -> int:
    """A start time as Mac seconds: a decimal count of Mac seconds, or
    a date and time, 1990-01-01 or 1990-01-01T12:30:15, read as the
    Mac's wall clock reads it (the fields as they stand, no zone)."""
    if isinstance(text, int) and not isinstance(text, bool):
        value = text
    else:
        text = str(text).strip()
        if text.lstrip("-").isdigit():
            value = int(text)
        else:
            fields = text.removesuffix("Z").replace("T", " ").split(" ")
            try:
                if len(fields) == 1:
                    fields.append("0:0:0")
                day, clock = fields
                y, mo, d = (int(p) for p in day.split("-"))
                h, mi, *rest = (int(p) for p in clock.split(":"))
                moment = datetime.datetime(y, mo, d, h, mi, rest[0] if rest else 0)
            except ValueError:
                raise ValueError(f"{text!r} isn't a start time: a date like "
                                 "1990-01-01T12:00:00, or Mac seconds") from None
            value = calendar.timegm(moment.timetuple()) + MAC_1904
    if not 0 <= value <= 0xFFFFFFFF:
        raise ValueError(f"{text!r} isn't a start time macrt can keep")
    return value


class ProcessKilled(Exception):
    """Raised inside a guest thread to unwind it when its process is killed."""


@dataclass
class EventRecord:
    what: int = nullEvent
    message: Any = 0          # WindowPtr for activate/update events
    when: int = 0
    where: Point = field(default_factory=lambda: Point(0, 0))
    modifiers: int = 0
    # The event queue entry (EvQEl) PPostEvent gave the program for it, in
    # the 68k's memory: what it puts there is what it gets
    qel: int = 0


# Key codes of the modifier keys, for the KeyMap.
MODIFIER_KEYS = ((cmdKey, 0x37), (shiftKey, 0x38), (alphaLock, 0x39),
                 (optionKey, 0x3A), (controlKey, 0x3B))
# The arrow keys' codes on a Mac Plus keyboard and on an ADB one, each to
# the other.  An arrow key down is in the KeyMap by both: games look for
# the one keyboard's or the other's, The Duel for the Plus's and Prince of
# Persia for ADB's.
ARROW_TWINS = {0x46: 0x7B, 0x42: 0x7C, 0x4D: 0x7E, 0x48: 0x7D}
ARROW_TWINS.update({adb: plus for plus, adb in ARROW_TWINS.items()})


def _short(n: int) -> int:
    return (n + 0x8000) % 0x10000 - 0x8000


class InputGlobals:
    """The mouse and keyboard, in low memory, as the Event Manager keeps
    them there.  Games from the Mac's first years read them rather than
    ask for events: MBState for the button; Mouse, and its copies MTemp
    and RawMouse, for where the mouse is; the KeyMap for which keys are
    down; and KeyLast and KeyTime for the last key to go down, and when.
    KeyLast goes back to 0 when that key comes up, and games wait for it
    to, so that holding a key down counts once.

    MTemp is where the mouse's interrupt handler counts its movement up,
    so it goes on by as far as the mouse moves even after a program has
    written to it: Flight Simulator clears it each frame and takes what
    it's grown by for how far to move its own cursor.

    A program moves the mouse itself by writing RawMouse (and MTemp, and
    Mouse) and setting CrsrNew for the cursor's task to see to at the next
    tick; Pirates! waits for the task to clear it.  The cursor is the
    host's pointer, which can't be moved as a Mac's can, so while the
    program has hidden the cursor the mouse goes on from where it put it,
    `moved` from the pointer: Crystal Quest puts it back in the middle of
    the screen each frame and steers by how far it's got from there.
    With the cursor to be seen, the mouse is back under the pointer when
    that moves.  The events posted while it's away from the pointer are
    where it is, not where the pointer is: Labyrinth of Crete draws its
    own cursor there and takes its clicks by where they say they are.
    And a mouse away from the pointer stays on the screen (when there's
    one to keep it on): it stops at the edge, and what the pointer moves
    past that is lost, so the mouse comes back from the edge as soon as
    the pointer does, and the pointer can bring it anywhere.

    The Display tells it about input as it comes, on the GUI thread."""

    def __init__(self, mem, screen: Rect | None = None):
        self._b = mem._b        # straight into the bytes: no code lives in these pages
        self._lock = threading.Lock()
        self._keys: set[int] = set()
        self._mods = 0
        self._where = Point(0, 0)
        self._raw = Point(*struct.unpack_from(">hh", self._b, lowmem.RawMouse))
        self.moved = Point(0, 0)
        self._screen = screen
        self._hidden = 0        # the cursor level, below 0 while it's hidden
        self.mouse(Point(0, 0), False)
        self._keymap()

    def mouse(self, where: Point, down: bool) -> None:
        with self._lock:
            v, h = struct.unpack_from(">hh", self._b, lowmem.MTemp)
            struct.pack_into(">hh", self._b, lowmem.MTemp, _short(v + where.v - self._where.v),
                             _short(h + where.h - self._where.h))
            self._took()
            self._where = where
            self._put_mouse()
            self._b[lowmem.MBState] = 0 if down else 0x80

    def tick(self) -> None:
        """The cursor's task, at each tick, from the clock."""
        if self._b[lowmem.CrsrNew]:
            with self._lock:
                if self._b[lowmem.CrsrCouple] and self._took():
                    struct.pack_into(">hh", self._b, lowmem.Mouse, *self._raw)
                self._b[lowmem.CrsrNew] = 0

    def _took(self) -> bool:
        """Whether the program has moved the mouse, by RawMouse, since it
        was last put there."""
        raw = Point(*struct.unpack_from(">hh", self._b, lowmem.RawMouse))
        if raw == self._raw:
            return False
        self._raw = raw
        if self._hidden < 0:
            self.moved = Point(raw.v - self._where.v, raw.h - self._where.h)
        return True

    def _put_mouse(self) -> None:
        s = self._screen
        if s is not None and self.moved != (0, 0):
            v = min(max(self._where.v + self.moved.v, s.top), s.bottom - 1)
            h = min(max(self._where.h + self.moved.h, s.left), s.right - 1)
            self.moved = Point(v - self._where.v, h - self._where.h)
        self._raw = Point(_short(self._where.v + self.moved.v),
                          _short(self._where.h + self.moved.h))
        for addr in (lowmem.RawMouse, lowmem.Mouse):
            struct.pack_into(">hh", self._b, addr, *self._raw)

    @property
    def position(self) -> Point:
        """Where the mouse is, for the events it's in: under the pointer,
        or as far from it as the program has moved it with the cursor hidden."""
        with self._lock:
            return Point(_short(self._where.v + self.moved.v),
                         _short(self._where.h + self.moved.h))

    @property
    def hidden(self) -> bool:
        return self._hidden < 0

    def cursor(self, level: int | None) -> None:
        """The cursor has been hidden (-1) or shown (+1), or InitCursor has
        shown it (None)."""
        with self._lock:
            was, self._hidden = self._hidden, 0 if level is None else min(self._hidden + level, 0)
            if self._hidden == 0 and (was or level is None) and self.moved != (0, 0):
                self.moved = Point(0, 0)
                self._put_mouse()

    def modifiers(self, mods: int) -> None:
        if mods != self._mods:
            self._mods = mods
            self._keymap()

    def key(self, message: int, down: bool) -> None:
        """A key went down or came up: message is its (key code << 8) |
        character, as in a keyDown event."""
        code = message >> 8 & 0x7F
        codes = {code}
        if 0x1C <= message & 0xFF <= 0x1F and code in ARROW_TWINS:
            codes.add(ARROW_TWINS[code])        # (not a Plus keypad's +, *, / or =)
        if down:
            self._keys |= codes
            struct.pack_into(">HI", self._b, lowmem.KeyLast, message & 0xFFFF,
                             tick_count() & 0xFFFFFFFF)
        else:
            self._keys -= codes
            if struct.unpack_from(">H", self._b, lowmem.KeyLast)[0] >> 8 == code:
                struct.pack_into(">H", self._b, lowmem.KeyLast, 0)
        self._keymap()

    def release(self) -> None:
        """Every key is up: the host has taken the keyboard away."""
        self._keys.clear()
        struct.pack_into(">H", self._b, lowmem.KeyLast, 0)
        self._keymap()

    def _keymap(self) -> None:
        keys = bytearray(16)
        for code in self._keys:
            keys[code >> 3] |= 1 << (code & 7)
        for bit, code in MODIFIER_KEYS:
            if self._mods & bit:
                keys[code >> 3] |= 1 << (code & 7)
        self._b[lowmem.KeyMap:lowmem.KeyMap + 16] = keys


class EventQueue:
    def __init__(self, input_state: Callable[[], tuple[Point, int]]):
        # input_state() -> (mouse position, modifier bits), for null events
        self._input_state = input_state
        self._cond = threading.Condition()
        self._input: deque[EventRecord] = deque()
        self._activates: deque[EventRecord] = deque()
        # The window the last activate event was posted for, until one
        # deactivates it or it's disposed of
        self.active = None
        self._killed = False
        # The system event mask, for a 68k program's queue: the event types
        # it leaves out aren't posted, as keyUp isn't unless a program asks
        self.enabled: Callable[[], int] | None = None
        # When, by the host's clock, the program last asked for an event
        # (or whether the button or a key is down), last read the clock and
        # last waited for an event, and whether it's waiting for one now:
        # so a survey can tell it's waiting for input
        self.asked_at = float("-inf")
        self.timed_at = float("-inf")
        self.waited_at = float("-inf")
        self.waiting = False
        # The tick and the mouse's place of the last mouse-moved event a
        # mouse region gave, and whether a null event has followed it
        self._moved = (-1, None)
        self._idled = True

    def input_state(self) -> tuple[Point, int]:
        """Where the mouse is and which modifier keys are down, now."""
        return self._input_state()

    def asked(self) -> None:
        """The program asked whether the button or a key is down, as one
        that waits for a click or a key by asking over and over does."""
        self.asked_at = time.monotonic()

    def timed(self) -> None:
        """The program read the clock, as one waiting for a time does."""
        self.timed_at = time.monotonic()

    def post(self, ev: EventRecord) -> bool:
        """Queue ev; False if the system event mask leaves its type out."""
        if self.enabled is not None and not self.enabled() & event_mask(ev.what):
            return False
        with self._cond:
            if not ev.when:
                ev.when = tick_count()
            self._input.append(ev)
            self._cond.notify_all()
        return True

    def post_activate(self, window, active: bool) -> None:
        where, mods = self._input_state()
        mods = (mods | activeFlag) if active else (mods & ~activeFlag)
        ev = EventRecord(activateEvt, window, tick_count(), where, mods)
        with self._cond:
            if active:
                self.active = window
            elif self.active is window:
                self.active = None
            # A deactivate/activate pair for a window that has not been read
            # yet cancels out, like the Window Manager's CurDeactive/CurActivate;
            # a second one the same way is already pending.
            for queued in list(self._activates):
                if queued.message is window:
                    if bool(queued.modifiers & activeFlag) != active:
                        self._activates.remove(queued)
                    break
            else:
                self._activates.append(ev)
            self._cond.notify_all()

    def wake(self) -> None:
        """Re-check for update events (called when a window needs redrawing)."""
        with self._cond:
            self._cond.notify_all()

    def nap(self, seconds: float) -> None:
        """Wait seconds, or until an event comes or the queue's woken."""
        with self._cond:
            if not self._killed:
                self._cond.wait(seconds)
        if self._killed:
            raise ProcessKilled()

    def kill(self) -> None:
        with self._cond:
            self._killed = True
            self._cond.notify_all()

    @property
    def killed(self) -> bool:
        return self._killed

    def flush(self, mask: int = everyEvent, stop_mask: int = 0) -> None:
        """FlushEvents: drop the queued events whose types are in mask, up
        to the first event whose type is in stop_mask.  High-level events
        are in a queue of their own on a Mac, which this leaves alone."""
        with self._cond:
            kept: deque[EventRecord] = deque()
            stopped = False
            for ev in self._input:
                if ev.what == kHighLevelEvent:
                    kept.append(ev)
                    continue
                stopped = stopped or bool(stop_mask & event_mask(ev.what))
                if stopped or not mask & event_mask(ev.what):
                    kept.append(ev)
            self._input = kept

    def queued(self, ev: EventRecord) -> bool:
        """Whether ev is still waiting to be got."""
        with self._cond:
            return any(queued is ev for queued in self._input)

    def discard(self, ev: EventRecord) -> None:
        """Drop an event, if it's still queued."""
        with self._cond:
            for i, queued in enumerate(self._input):
                if queued is ev:
                    del self._input[i]
                    break

    def forget(self, window) -> None:
        """Drop pending activate events for a window being disposed."""
        with self._cond:
            if self.active is window:
                self.active = None
            for queued in list(self._activates):
                if queued.message is window:
                    self._activates.remove(queued)

    def get(self, mask: int, timeout_ticks: int, next_update: Callable[[], Any],
            remove: bool = True, mouse_rgn=None) -> tuple[bool, EventRecord]:
        """GetNextEvent (timeout 0) / WaitNextEvent (timeout = sleep).  Not
        removing it, the wait for an event to get, which stays queued.
        With mouse_rgn, WaitNextEvent's mouse region, a mouse-moved event
        when there's nothing else and the mouse is out of it, and a null
        event between two: asked again after one, it's a null event when
        the sleep runs out, by the next tick at the latest.  While the
        mouse stays where it is, that's one a tick, so that asked again in
        the null event's tick it waits for the next, or for input, first.
        SimpleText and Darkwood pass an empty region, and ask again as
        soon as they have the event; The Secret Island of Dr. Quandary
        passes one it never changes, starts only on a null event, and
        takes more than a tick to ask again."""
        deadline = time.monotonic() + max(timeout_ticks, 0) / 60
        with self._cond:
            while True:
                if self._killed:
                    raise ProcessKilled()
                self.asked_at = time.monotonic()
                ev = self._take(mask, next_update, remove)
                if ev is not None:
                    return True, ev
                if mouse_rgn is not None:
                    where, mods = self._input_state()
                    if not mouse_rgn.contains(where):
                        now = tick_count()
                        if not self._idled:
                            deadline = min(deadline, time.monotonic() + to_next_tick() / 60)
                        elif self._moved != (now, where):
                            self._moved, self._idled = (now, where), False
                            return True, EventRecord(osEvt, mouseMovedMessage << 24, now,
                                                     where, mods)
                        else:
                            deadline = max(deadline, time.monotonic() + to_next_tick() / 60)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    where, mods = self._input_state()
                    self._idled = True
                    return False, EventRecord(nullEvent, 0, tick_count(), where, mods)
                # Moving the mouse posts nothing: look again now and then.
                self.waiting = True
                try:
                    self._cond.wait(remaining if mouse_rgn is None
                                    else min(remaining, MOUSE_LOOK))
                finally:
                    self.waiting = False
                    self.waited_at = time.monotonic()

    def peek(self, mask: int, next_update: Callable[[], Any]) -> tuple[bool, EventRecord]:
        """EventAvail: the event get would return, left in the queue."""
        with self._cond:
            if self._killed:
                raise ProcessKilled()
            self.asked_at = time.monotonic()
            ev = self._take(mask, next_update, remove=False)
            if ev is not None:
                return True, ev
            where, mods = self._input_state()
            return False, EventRecord(nullEvent, 0, tick_count(), where, mods)

    def _take(self, mask, next_update, remove: bool = True) -> EventRecord | None:
        if mask & event_mask(activateEvt) and self._activates:
            return self._activates.popleft() if remove else self._activates[0]
        for ev in self._input:
            if mask & event_mask(ev.what):
                if remove:
                    self._input.remove(ev)
                return ev
        if mask & event_mask(updateEvt):
            window = next_update()
            if window is not None:
                where, mods = self._input_state()
                return EventRecord(updateEvt, window, tick_count(), where, mods)
        return None
