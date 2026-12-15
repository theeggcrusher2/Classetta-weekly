"""
PowerPC trap dispatch: what happens when PowerPC code makes a system call.

Unlike the 68k side, PowerPC Macs don't use A-line traps.  A PowerPC
application makes a system call with the ``sc`` instruction, which
Unicorn reports as exception 8.  The trap number (which Toolbox or OS
routine is being called) is determined from the instruction stream or
from a register, and the call is dispatched to the same Python Toolbox
handlers the 68k side uses.

Mixed Mode routine descriptors carry an ISA field (68k or PowerPC) that
tells the caller which engine to run; see macrt.mixed_mode for the
transition logic.
"""

from __future__ import annotations

import logging
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from .cpu import CPU

log = logging.getLogger("macrt.traps.ppc")

# Trap numbers that PowerPC applications commonly use: the full trap
# word (0xA800 | toolbox_trap or 0xA000 | os_trap), passed in r0 by the
# caller before the sc instruction.
unimpErr = -4


class TrapDispatcher:
    """Dispatches PowerPC system calls (sc instructions) to Python
    Toolbox handlers.

    When the CPU stops on an sc instruction, the runner calls
    ``dispatch`` with the trap word.  The dispatcher looks up the
    handler and calls it with the trap context and arguments.
    """

    def __init__(self):
        self._handlers: dict[int, Callable] = {}
        self._unimplemented: set[int] = set()

    def register(self, trap: int, handler: Callable) -> None:
        """Register ``handler`` for ``trap`` (the full trap word, e.g.
        0xA860 for WaitNextEvent, 0xA03B for Delay)."""
        self._handlers[trap] = handler

    def dispatch(self, cpu: "CPU", trap_word: int) -> int | None:
        """Dispatch trap ``trap_word`` on ``cpu``.  On PowerPC, the trap
        number is passed in r0 (set by the caller before the sc
        instruction), not encoded in the instruction word itself.
        Returns the result to place in r3, or None if the trap should
        stop the application."""
        trap = cpu.r(0)  # trap number is in r0, full trap word
        handler = self._handlers.get(trap)
        if handler is None:
            if trap not in self._unimplemented:
                self._unimplemented.add(trap)
                log.warning("unimplemented PPC trap: 0x%08X (selector 0x%03X)",
                            trap_word, trap & 0x3FF)
            return unimpErr
        try:
            return handler(cpu, trap_word)
        except Exception as e:  # noqa: BLE001 - a trap handler must not kill the app
            log.exception("trap handler for 0x%08X raised", trap_word)
            return unimpErr


# The global dispatcher: one per machine, shared by all PowerPC
# applications the way the 68k side's dispatch is shared.
dispatcher = TrapDispatcher()


def trap(trap_word: int):
    """Decorator: register a Python function as the handler for a
    PowerPC trap word, e.g.:

        @trap(0xA970)
        def WaitNextEvent(cpu, trap_word):
            ...

    The function receives the CPU and the trap word, and returns the
    result to place in r3 (or None to stop the application).
    """

    def decorator(handler: Callable) -> Callable:
        dispatcher.register(trap_word, handler)
        return handler

    return decorator


def trap_word_from_instruction(cpu: "CPU", pc: int) -> int | None:
    """Read the instruction at ``pc`` and, if it looks like a trap
    selector placed right after an sc, return its trap word.  Some
    PowerPC code puts the trap number or a routine descriptor pointer
    in the instruction stream after sc; this is a best-effort read.

    Returns None when the instruction doesn't look like a trap
    reference, so the caller can fall back to other conventions
    (e.g. the trap number in r3).
    """
    try:
        op = cpu.read32(pc & 0xFFFFFFFF)
    except Exception:
        return None
    # A trap word placed inline would have the A-line bit set:
    # 0xA000-0xAFFF for OS traps, 0xA800-0xAFFF for toolbox traps.
    if 0xA000 <= (op & 0xFFFF) <= 0xAFFF:
        return op
    # A routine descriptor pointer: a valid address in low memory.
    if op != 0 and op < 0x80000000:
        return op
    return None


# =========================================================================
# PowerPC Toolbox trap handlers (Inside Macintosh)
#
# PowerPC calling convention: parameters in r3-r10, result in r3.
# The trap number (full trap word, e.g. 0xA860) is in r0.
# Handlers receive (cpu, trap_word) and reach the Toolbox via cpu.toolbox,
# which is the Runner: it has .tb (Toolbox API), .mem (RAM), .process
# (Process), .system (System), .write_event(), .set_point().
# =========================================================================

from ..toolbox import lowmem  # noqa: E402  (imported low to avoid circularity)
from ..m68k.glue_common import _port  # noqa: E402


def _write_event_record(mem, p: int, what: int, message: int, when: int,
                        where_v: int, where_h: int, modifiers: int) -> None:
    """Write a 16-byte EventRecord at ``p``: what, message, when,
    where (Point), modifiers.  No-op if ``p`` is 0."""
    if not p:
        return
    mem.w16(p, what)
    msg = message.addr if hasattr(message, "addr") else int(message or 0)
    mem.w32(p + 2, msg)
    mem.w32(p + 6, when)
    mem.w16(p + 10, where_v)
    mem.w16(p + 12, where_h)
    mem.w16(p + 14, modifiers)


@trap(0xA89F)
def MinusOne(cpu, trap_word):
    """Returns -1 (0xFFFFFFFF).  The simplest Toolbox trap."""
    return 0xFFFFFFFF


@trap(0xA850)
def InitCursor(cpu, trap_word):
    """Initialise the cursor to the arrow.  No parameters, no result."""
    return 0  # noErr


@trap(0xA86E)
def InitGraf(cpu, trap_word):
    """Initialise QuickDraw.  No parameters, no result."""
    return 0  # noErr


@trap(0xA8FF)
def InitFonts(cpu, trap_word):
    """Initialise the Font Manager.  No parameters, no result."""
    return 0  # noErr


@trap(0xA914)
def InitWindows(cpu, trap_word):
    """Initialise the Window Manager.  No parameters, no result."""
    return 0  # noErr


@trap(0xA930)
def InitMenus(cpu, trap_word):
    """Initialise the Menu Manager.  No parameters, no result."""
    return 0  # noErr


@trap(0xA962)
def InitDialogs(cpu, trap_word):
    """Initialise the Dialog Manager.  No parameters, no result."""
    return 0  # noErr


@trap(0xA9D4)
def InitTE(cpu, trap_word):
    """Initialise TextEdit.  No parameters, no result."""
    return 0  # noErr


@trap(0xA975)
def TickCount(cpu, trap_word):
    """Return the tick count (low memory global Ticks at 0x16A)."""
    t = cpu.toolbox
    t.process.events.timed()
    return t.mem.r32(lowmem.Ticks) & 0xFFFFFFFF


@trap(0xA972)
def GetMouse(cpu, trap_word):
    """Return the mouse location (global coordinates) at the Point
    addressed by r3.  Convert to local coordinates if a port exists."""
    t = cpu.toolbox
    p = cpu.r(3)
    if not p:
        return 0
    pt = t.mem.r_point(lowmem.Mouse)
    port = _port(t)
    if port is not None:
        pt = port.global_to_local(pt)
    t.set_point(p, pt)
    return 0  # noErr


@trap(0xA970)
def GetNextEvent(cpu, trap_word):
    """Get the next event matching the mask in r3, write it to the
    EventRecord at the address in r4.  Returns non-zero if an event
    was found, zero if none."""
    t = cpu.toolbox
    mask = cpu.r(3)
    event_p = cpu.r(4)
    got, ev = t.tb.GetNextEvent(mask & 0xFFFF)
    t.write_event(event_p, ev)
    return 1 if got else 0


@trap(0xA971)
def EventAvail(cpu, trap_word):
    """Check for an event matching the mask in r3 without removing it,
    write it to the EventRecord at the address in r4.  Returns Boolean."""
    t = cpu.toolbox
    mask = cpu.r(3)
    event_p = cpu.r(4)
    got, ev = t.process.events.peek(mask & 0xFFFF, t.tb._next_update)
    t.write_event(event_p, ev)
    return 1 if got else 0


@trap(0xA860)
def WaitNextEvent(cpu, trap_word):
    """Wait for the next event matching the mask in r3, with sleep
    ticks in r5 and mouse region at r6.  Write the event to the
    EventRecord at r4.  Returns Boolean."""
    t = cpu.toolbox
    mask = cpu.r(3)
    event_p = cpu.r(4)
    sleep = cpu.r(5)
    # mouse_rgn (r6) is ignored for now: no mouse-moved events
    got, ev = t.tb.WaitNextEvent(mask & 0xFFFF, sleep, None)
    t.write_event(event_p, ev)
    return 1 if got else 0


@trap(0xAAFE)
def MixedModeMagic(cpu, trap_word):
    """Mixed Mode Manager private trap ($AAFE).  On 68k, $AAFE is an
    inline A-line trap followed by a routine descriptor; the emulator
    traps here to switch between 68k and PowerPC modes.  On PowerPC,
    some PPC-era applications call through routine descriptors whose
    first word is $AAFE.  macrt reads the descriptor at PC (right after
    the sc) and, for a PowerPC target routine (ISA=1), jumps to its
    procDescriptor so the call proceeds.  For a 68k target (ISA=0) from
    PPC code there's no mode switch yet -- just acknowledge and return 0.
    Full 68k<->PowerPC mode switching is a future extension."""
    t = cpu.toolbox
    mem = t.mem
    pc = cpu.pc
    try:
        isa = mem.r8(pc + 15)
    except Exception:
        cpu.set_r(3, 0)
        return 0
    if isa == 1:        # kPowerPCISA: call the PPC routine directly
        try:
            proc_desc = mem.r32(pc + 17)
            if proc_desc:
                cpu.pc = proc_desc & cpu.mask
                cpu.set_r(3, 0)
                return 0
        except Exception:
            pass
    cpu.set_r(3, 0)
    return 0


__all__ = [
    "TrapDispatcher",
    "dispatcher",
    "trap",
    "trap_word_from_instruction",
    "unimpErr",
    "MinusOne",
    "InitCursor",
    "InitGraf",
    "InitFonts",
    "InitWindows",
    "InitMenus",
    "InitDialogs",
    "InitTE",
    "TickCount",
    "GetMouse",
    "GetNextEvent",
    "EventAvail",
    "WaitNextEvent",
]
