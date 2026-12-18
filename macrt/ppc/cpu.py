"""
The processor: unicorn's ppc core (QEMU's) running on the guest RAM.

It is a PowerPC 603e-class CPU, in 32-bit big-endian mode: unicorn's
virtual memory model maps the guest's RAM flat at address 0, so Python
and PPC code see the same memory with no copying.  (Real PowerPC Macs
use BAT registers and a hashed page table; macrt's guests don't need
them — the Toolbox traps are handled in Python, not by an MMU.)

There is one CPU per System, shared by the PowerPC applications the way
a Mac's one processor is (see runtime).  run() returns at every sc
(system call) instruction and exception, which are handled in Python
between runs; a trap costs a few microseconds that way, and the core is
free to translate straight-line code at full speed.

A clock thread keeps the low-memory Ticks and Time current, as the
vertical retrace interrupt does, so code that polls them sees them move.
While VBL tasks are queued, or the application has its own handler for
the VIA's interrupts in their vector, run() returns every SLICE
instructions, so the runner can run the tasks a tick has made due, or
interrupt the application, between two instructions.

The core runs code as fast as the host lets it, far faster than any Mac
did.  Most programs keep time by the clock, but some early games just
run, and are over in a moment, and some time what they do by the clock:
Downhill Racer divides by the ticks its first frame took to draw.  With
rate set, the core is held to that many of a PowerPC's cycles a second:
before each block of code it runs, the cycles its instructions take are
counted, and once a millisecond's worth have run, it waits until the
clock has caught up; and run() goes in slices of about a tick's worth of
instructions, for the runner to look at the clock.  Only the code
between traps is counted: the traps take whatever they take in Python.

A program may write an instruction and then run it: the core sees to
that for the blocks of code it has translated, but not for the one it's
in the middle of, which runs on as it was translated.  So a page is let
be run from or written to, not both at once, and the first store to a
page code is translated from comes to _tlb_fill; if it's from that same
page, and may be to the block of code the core's in, the core starts
again at the store, in a block translated afresh.  _tlb_fill drops the
page's blocks, too: on a page mapped to be written to, the core drops a
block a store changes for the first store only.
"""

from __future__ import annotations

import ctypes
import struct
import threading
import time
import weakref
from collections import namedtuple
from typing import Callable

from unicorn import (Uc, UcError, UC_PROT_ALL, UC_HOOK_BLOCK,
                     UC_ARCH_PPC, UC_MODE_32, UC_MODE_BIG_ENDIAN,
                     UC_HOOK_TLB_FILL, UC_HOOK_EDGE_GENERATED, UC_HOOK_INTR,
                     UC_HOOK_CODE)
from unicorn.ppc_const import (
    UC_PPC_REG_0,
    UC_PPC_REG_FPR0,
    UC_PPC_REG_PC,
    UC_PPC_REG_LR,
    UC_PPC_REG_CTR,
    UC_PPC_REG_XER,
    UC_PPC_REG_MSR,
    UC_PPC_REG_CR0,
)

from ..memory import RAM
from ..toolbox import lowmem

PAGE_BITS = 12          # the core's pages are 4K
PAGE_SIZE = 1 << PAGE_BITS

SLICE = 100_000         # instructions between looks at the clock, while VBL tasks wait
LINGER = 0.5

# PowerPC system call (sc) instruction.
SC_INSTRUCTION = 0x44000002   # sc (system call), level 0

# Unicorn's PPC exception number for the sc instruction.
PPC_EXC_SYSCALL = 8

VBL_COUNT, VBL_TASK_END = 10, 14    # in a VBLTask record, as the 68k core has them
MAX_VBL_TASKS = 64

# Critical interrupt bits in MSR
MSR_EE = 0x8000   # External interrupt enable
MSR_RI = 0x4000   # Recoverable interrupt
MSR_PR = 0x2000   # Problem state (user mode)
MSR_FP = 0x1000   # Floating point available
MSR_ME = 0x0200   # Machine check enable
MSR_FE0 = 0x0100  # FP exception mode 0
MSR_FE1 = 0x0002  # FP exception mode 1
MSR_IR = 0x0010   # Instruction address translation
MSR_DR = 0x0008   # Data address translation

# Condition Register bits (CR0)
CR0_LT = 0x80000000
CR0_GT = 0x40000000
CR0_EQ = 0x20000000
CR0_SO = 0x10000000





class Event(namedtuple("Event", ["kind", "at", "detail"])):
    """Why run() stopped: kind is "until", "interrupted", "trap",
    "exception" or "fault"; at is the PC; detail is the trap word or
    exception vector, or a unicorn errno for a fault."""


def _core_calls(uc: Uc):
    """The low-level unicorn calls this core uses, as direct attribute
    access for speed: reg_read, reg_write, emu_stop, context_save,
    context_restore, mem_map_ptr."""
    return (
        uc.reg_read,
        uc.reg_write,
        uc.emu_stop,
        uc.context_save,
        uc.context_restore,
    )


def _clock(cpu, closed: threading.Event) -> None:
    """The clock thread: advances the low-memory Ticks and Time, and
    pokes the core at each tick so a program polling them sees them
    move.  A core that has no tick work to do is left alone."""
    from ..toolbox.events import tick_count

    last = tick_count()
    while not closed.is_set():
        closed.wait(1 / 60)      # 60 Hz, a Mac's tick rate
        if closed.is_set():
            break
        tick_count()             # advance one tick


class CPU:
    def __init__(self, mem: RAM):
        self.mem = mem
        self.uc = uc = Uc(UC_ARCH_PPC, UC_MODE_32 | UC_MODE_BIG_ENDIAN)

        # Unicorn frees the core as the interpreter exits, and an
        # application's thread still running in it then crashes the
        # interpreter.  The memory goes back with the process anyway.
        finalizer = getattr(uc, "_Uc__finalizer", None)
        if finalizer is not None:
            finalizer.atexit = False

        (self._reg_read, self._reg_write, self._emu_stop,
         self._save, self._put_back) = _core_calls(uc)

        # Map the guest RAM flat at address 0, read-write-execute, as
        # PowerPC Macs see it.  No MMU translation: addresses are real.
        self._backing = (ctypes.c_char * mem.size).from_buffer(mem._b)
        uc.mem_map_ptr(0, mem.size, UC_PROT_ALL, ctypes.addressof(self._backing))

        # What an address means here: a full 32-bit address, as a PPC
        # sees it.  The page tables cover the pages RAM's mapped to.
        self.mask = 0xFFFFFFFF
        pages = (self.mask + 1) >> PAGE_BITS
        self._pages = bytearray(pages)          # CODE, WRITTEN, MIXED
        self._tops = bytearray(pages)           # the top byte it's mapped by
        self._ran = bytearray(pages)            # may have code translated from it
        self._turns = bytearray(pages)          # up to BOTH_AFTER, or NEAR
        self._both: dict[int, bytes] = {}       # pages mapped for both
        self._rerun: int | None = None      # a store the core stopped at, to run again
        self._let_by: int | None = None     # the one it's running again
        self._fetched = b""                 # the words of the store as it was run
        self._trapcc: int | None = None     # unused on PPC; kept for API parity
        self._watched: set[int] = set()     # where stores are watched for
        self._seen: set[int] = set()        # the words found on pages mapped for both
        self._edged = False                 # the core has looked at a block it's translated
        self._retranslate: tuple[int, int] | None = None    # a block to translate afresh
        self._until = 0                     # where the core's running to
        self._step: int | None = None       # a store to run alone, stopped at
        self._stepping = False              # running one instruction

        uc.hook_add(UC_HOOK_INTR, self._intr)
        uc.hook_add(UC_HOOK_BLOCK, self._code_hook)

        # The PowerPC instruction cycles executed, counted per block while
        # a rate is set: the instruction-budget counter, zero until the
        # core runs paced.  The block hook itself is only added with a
        # rate, so unthrottled runs keep their timing.
        self.cycles = 0

        # The registers, as a copy of the core's state in _ctx, between
        # runs: a trap reads and writes a few, and each call to the core
        # for one is as long as copying it all (see _load).
        self._regs = [0] * 34         # r0-r31, PC, LR, CTR, XER, MSR, CR0-CR7
        self._fresh = False           # _ctx is the core's state, and the registers' changes
        self._changed = False         # those, which the core hasn't yet written back
        self._live = False            # the core's running: no copy's kept
        self._ctx = uc.context_save()
        uc.reg_write(UC_PPC_REG_MSR, MSR_EE | MSR_RI | MSR_PR)   # interrupts on, user mode
        for n in range(32):
            self.set_r(n, 0)
        self.set_lr(0)
        self.set_ctr(0)
        self.set_xer(0)
        self.set_cr(0)

        self._event: Event | None = None
        self.interrupt_requested = False
        self.retrace_pending = False    # a tick has gone by with VBL tasks queued
        self.timers_waiting: Callable[[], bool] = lambda: False    # Time Manager tasks
        self.sound_waiting: Callable[[], bool] = lambda: False     # the Sound Driver, the speaker

        self.toolbox: object | None = None     # the Toolbox this CPU's traps run against
        self.short_frames = False       # unused on PPC; kept for API parity
        self._counting = False          # whether the last run was in slices
        self._ticked = float("-inf")    # when a run last had a reason to be
        self._unsliced = False          # a run without slices is going on

        self.watching: Callable[[], list[int]] = lambda: []
        self._held: dict[int, tuple[tuple[int, int], ...] | None] = {}  # page: its words, or all
        self._opened: set[int] = set()  # pages mapped to be written to since the core forgot
        self._alone = False             # running a store held alone
        self._holding = False           # the core's stopped at one

        self.on_tick: Callable[[], None] | None = None     # called by the clock, each tick

        self._rate: int | None = None   # PowerPC cycles a second at most, or as fast as it goes
        self._pacer: int | None = None  # the hook that counts them
        self._paced_from, self._paced = 0.0, 0                 # since when, how many
        self._owed = 0                  # run since the last wait for the clock
        self._blocks: dict[int, int] = {}   # each block's cycles, by its address and length
        self._woken = threading.Event()     # at each tick, and by interrupt()
        self._slice_end: int | None = None  # where the last slice ended
        self._unlooked, self._let_go = 0, 1     # slices to let by unlooked at, and next time

        self._closed = threading.Event()
        self._set_clock()           # now, not a tick on: a program may read Ticks first thing
        threading.Thread(target=_clock, args=(weakref.ref(self), self._closed),
                         name="ppc clock", daemon=True).start()

    def close(self) -> None:
        """Stop the clock."""
        self._closed.set()

    @property
    def rate(self) -> int | None:
        """The PowerPC cycles a second the core is held to, or None for as
        fast as it goes."""
        return self._rate

    @rate.setter
    def rate(self, rate: int | None) -> None:
        if self._pacer is not None:
            self.uc.hook_del(self._pacer)
            self._pacer = None
        self._rate = rate or None
        if rate:
            self._paced_from, self._paced, self._owed = time.monotonic(), 0, 0
            self._pacer = self.uc.hook_add(UC_HOOK_BLOCK, self._paced_block)
        self.uc.ctl_flush_tb()          # blocks translated before would or wouldn't call it

    # =====================================================================
    # Registers
    # =====================================================================

    def _index(self, reg: int) -> int:
        """A unicorn PPC register index (0-33) from a register number or
        special-register name."""
        if 0 <= reg <= 31:
            return UC_PPC_REG_0 + reg
        return reg

    def r(self, n: int) -> int:
        """GPR n (0-31)."""
        if self._fresh:
            return self._regs[n]
        return self._reg_read(UC_PPC_REG_0 + n)

    def set_r(self, n: int, value: int) -> None:
        if self._fresh:
            self._regs[n] = value & 0xFFFFFFFF
            self._changed = True
        else:
            self._reg_write(UC_PPC_REG_0 + n, value & 0xFFFFFFFF)

    def f(self, n: int) -> float:
        """Floating-point register FPR n (0-31), as a double."""
        raw = self._reg_read(UC_PPC_REG_FPR0 + n)
        return struct.unpack(">d", struct.pack(">Q", raw))[0]

    def set_f(self, n: int, value: float) -> None:
        """Write a double to FPR n (0-31)."""
        raw = struct.unpack(">Q", struct.pack(">d", value))[0]
        self._reg_write(UC_PPC_REG_FPR0 + n, raw)

    @property
    def pc(self) -> int:
        if self._fresh:
            return self._regs[32]
        return self._reg_read(UC_PPC_REG_PC)

    @pc.setter
    def pc(self, value: int) -> None:
        if self._fresh:
            self._regs[32] = value & 0xFFFFFFFF
            self._changed = True
        else:
            self._reg_write(UC_PPC_REG_PC, value & 0xFFFFFFFF)

    def set_pc(self, value: int) -> None:
        """Set the program counter, marking registers as changed."""
        self.pc = value

    @property
    def lr(self) -> int:
        if self._fresh:
            return self._regs[33]
        return self._reg_read(UC_PPC_REG_LR)

    def set_lr(self, value: int) -> None:
        if self._fresh:
            self._regs[33] = value & 0xFFFFFFFF
            self._changed = True
        else:
            self._reg_write(UC_PPC_REG_LR, value & 0xFFFFFFFF)

    @property
    def ctr(self) -> int:
        if self._fresh:
            return self._regs[34]
        return self._reg_read(UC_PPC_REG_CTR)

    def set_ctr(self, value: int) -> None:
        if self._fresh:
            self._regs[34] = value & 0xFFFFFFFF
            self._changed = True
        else:
            self._reg_write(UC_PPC_REG_CTR, value & 0xFFFFFFFF)

    @property
    def xer(self) -> int:
        if self._fresh:
            return self._regs[35]
        return self._reg_read(UC_PPC_REG_XER)

    def set_xer(self, value: int) -> None:
        if self._fresh:
            self._regs[35] = value & 0xFFFFFFFF
            self._changed = True
        else:
            self._reg_write(UC_PPC_REG_XER, value & 0xFFFFFFFF)

    @property
    def msr(self) -> int:
        if self._fresh:
            return self._regs[36]
        return self._reg_read(UC_PPC_REG_MSR)

    def set_msr(self, value: int) -> None:
        if self._fresh:
            self._regs[36] = value & 0xFFFFFFFF
            self._changed = True
        else:
            self._reg_write(UC_PPC_REG_MSR, value & 0xFFFFFFFF)

    def cr(self, n: int = 0) -> int:
        """Condition Register field n (0-7), or the whole CR if n is None."""
        if self._fresh:
            return self._regs[37 + n] if n is not None else self._regs[37:44]
        return self._reg_read(UC_PPC_REG_CR0 + n)

    def set_cr(self, value: int, n: int = 0) -> None:
        if self._fresh:
            self._regs[37 + n] = value & 0xFFFFFFFF
            self._changed = True
        else:
            self._reg_write(UC_PPC_REG_CR0 + n, value & 0xFFFFFFFF)

    # =====================================================================
    # Mixed-mode context save/restore (PPC calling 68k code)
    # =====================================================================

    def context(self):
        """Save the full PPC CPU state, for calling 68k code in mixed mode."""
        self._sync()
        return self.uc.context_save(), list(self._regs)

    def restore(self, ctx) -> None:
        """Restore PPC CPU state after a mixed-mode 68k call."""
        ctx_save, regs = ctx
        self.uc.context_restore(ctx_save)
        self._regs = list(regs)
        self._fresh = False
        self._changed = False

    # =====================================================================
    # Memory
    # =====================================================================

    def read8(self, addr: int) -> int:
        return self.mem.r8(addr)

    def read16(self, addr: int) -> int:
        return self.mem.r16(addr)

    def read32(self, addr: int) -> int:
        return self.mem.r32(addr)

    def write8(self, addr: int, value: int) -> None:
        self.mem.w8(addr, value)

    def write16(self, addr: int, value: int) -> None:
        self.mem.w16(addr, value)

    def write32(self, addr: int, value: int) -> None:
        self.mem.w32(addr, value)

    def vbl_counting(self) -> bool:
        """Whether a task in the VBL queue is counting down to run.  One
        that isn't, as the System's own never is, waits for nothing.  The
        queue is the same low-memory one the 68k core walks: one RAM, one
        System, whichever processor the application runs on."""
        b = self.mem._b
        task = struct.unpack_from(">I", b, lowmem.VBLQueue + 2)[0] & self.mask
        last = len(b) - VBL_TASK_END
        for _ in range(MAX_VBL_TASKS):
            if not task:
                return False
            if task > last or struct.unpack_from(">h", b, task + VBL_COUNT)[0] > 0:
                return True
            task = struct.unpack_from(">I", b, task)[0] & self.mask
        return True                     # a queue that goes round: look at each tick

    def deferred_waiting(self) -> bool:
        """Whether there's a task in the deferred task queue."""
        return bool(struct.unpack_from(">I", self.mem._b, lowmem.DTQueue + 2)[0]
                    & self.mask)

    # =====================================================================
    # Running
    # =====================================================================

    def run(self, until: int) -> Event:
        """Run from PC until PC reaches until, an sc (system call) or
        exception comes up, or interrupt() is called; and, while VBL
        tasks are queued, for SLICE instructions at most, or with rate
        set, about a tick's worth."""
        pc = first = self.pc
        if pc == until:
            return Event("until", pc, None)
        if self.interrupt_requested or (self.retrace_pending and not self.msr & MSR_EE):
            return Event("interrupted", pc, None)
        self._event = None
        rate = self._rate
        slicing = self._interrupted_at_ticks()
        if slicing:
            self._ticked = time.monotonic()
        elif self._counting and time.monotonic() - self._ticked < LINGER:
            slicing = True
        count = SLICE if slicing else 0
        if rate:
            slicing, count = True, min(count or SLICE, max(1, rate // 60 // 6))
        self._stepping = stepping = self._step is not None
        if stepping:                    # one instruction, alone
            slicing, count = True, 1
        if slicing and not self._counting:
            self.uc.ctl_flush_tb()      # blocks translated before wouldn't count
        self._counting = slicing
        stop, alone = until, False
        while True:
            self._unsliced = not slicing
            solo, alone = alone, False
            if not slicing and not solo:
                self._hold()
            self._alone = solo
            self._until = stop
            held = False
            self._sync()
            self._fresh, self._live = False, True
            # Run until PC reaches until, an sc trap, an exception, or
            # interrupt() is called.  sc is detected by _intr via
            # UC_HOOK_INTR with intno==PPC_EXC_SYSCALL (8); PC is already
            # past sc when _intr fires.  We don't pre-check for sc here
            # because sc may share a translation block with the preceding
            # instruction.
            try:
                self.uc.emu_start(pc, stop, count=count)
            except UcError as e:
                self._live = False
                if self._event is not None:
                    event = self._event
                    self._event = None
                    return event
                if not self._holding:
                    return Event("fault", self.pc, e.errno)
                held = True
            finally:
                self._live = self._unsliced = self._alone = self._holding = False
            if self._event is not None:
                event = self._event
                self._event = None
                return event
            pc = self.pc
            if self.interrupt_requested:
                return Event("interrupted", self.pc)
            if pc == until:
                return Event("until", pc, None)
        if stepping:
            self._step = None
        if self.pc != until and count == SLICE and not rate and self._waits_for_tick(until):
            self._wait_for_tick()
        pc = self.pc                    # where the look for a wait left it, if it didn't wait
        if pc == until:
            return Event("until", pc)
        return Event("interrupted", pc)

    def _step_instruction(self, pc: int) -> int | None:
        """The length in bytes of the instruction at pc, or None if it
        can't be told (e.g. it's an sc, which stops the core)."""
        try:
            op = self.mem.r32(pc & self.mask)
        except Exception:
            return None
        if op == SC_INSTRUCTION:
            return None         # sc stops the core: a system call
        return 4                # every PPC instruction is 4 bytes

    def _interrupted_at_ticks(self) -> bool:
        """Whether there's something to do at each tick: a VBL task
        counting down, a Time Manager task or a deferred task waiting,
        the application's own interrupt handler, or a sound to make or
        play."""
        return (self.vbl_counting() or self.timers_waiting()
                or self.deferred_waiting() or self.sound_waiting())

    def _waits_for_tick(self, until: int) -> bool:
        """At the end of a slice: whether the core is in a loop that waits
        for a tick.  Its instructions are run one at a time to see, as far
        as they go."""
        pc = self.pc & self.mask
        last, self._slice_end = self._slice_end, pc
        if last is None or abs(pc - last) > 16:
            return False
        if (self.interrupt_requested or self.retrace_pending
                or self.sound_waiting()):
            return False
        if self._comes_round(until):
            self._let_go = 1
            return True
        self._unlooked, self._let_go = self._let_go, min(2 * self._let_go, 4)
        return False

    def _comes_round(self, until: int) -> bool:
        """Whether the instructions from PC on, each one 4 bytes and not
        an sc, come back to where they began with every register as it
        was."""
        b = self.mem._b
        began = self._registers_now()
        for _ in range(16):
            pc = self.pc
            if pc == until:
                return False
            op = struct.unpack_from(">I", b, pc & self.mask)[0]
            if op == SC_INSTRUCTION:
                return False
            self._sync()
            self._fresh, self._live = False, True
            self._until = until
            try:
                self.uc.emu_start(pc, until, count=1)
            except UcError:
                return False        # for run() to come to again
            finally:
                self._live = False
        return tuple(self._registers_now()) == began

    def _registers_now(self) -> tuple[int, ...]:
        return (self.r(0), self.r(1), self.r(2), self.r(3), self.r(4), self.r(5),
                self.r(6), self.r(7), self.r(8), self.r(9), self.r(10), self.r(11),
                self.r(12), self.r(13), self.r(14), self.r(15), self.r(16),
                self.r(17), self.r(18), self.r(19), self.r(20), self.r(21),
                self.r(22), self.r(23), self.r(24), self.r(25), self.r(26),
                self.r(27), self.r(28), self.r(29), self.r(30), self.r(31),
                self.pc, self.lr, self.ctr, self.xer, self.msr,
                self.cr(0), self.cr(1), self.cr(2), self.cr(3),
                self.cr(4), self.cr(5), self.cr(6), self.cr(7))

    def _sync(self) -> None:
        """Write the registers back to the core if they've changed."""
        if self._changed:
            for n in range(32):
                self.set_r(n, self._regs[n])
            self.set_pc(self._regs[32])
            self.set_lr(self._regs[33])
            self.set_ctr(self._regs[34])
            self.set_xer(self._regs[35])
            self.set_msr(self._regs[36])
            for n in range(8):
                self.set_cr(self._regs[37 + n], n)
            self._changed = False

    def _hold(self) -> None:
        """Hold stores to pages that may matter at a tick: the sound
        buffer, VBL task counts, Time Manager queues.  The core stops at
        such a store, and run() comes back to it once per tick."""
        for addr in self.watching():
            page = addr >> PAGE_BITS
            self._opened.add(page)

    # =====================================================================
    # Rate limiting
    # =====================================================================

    def _paced_block(self, uc, addr: int, size: int, _data) -> None:
        """A block of code is about to run, with rate set: count the
        cycles it takes a PowerPC, and once a millisecond's worth have
        run, wait until they're due."""
        self.cycles += size        # each 4-byte instruction: 1 cycle (near enough)
        rate = self._rate
        if rate and self._owed * 1000 >= rate:
            self._pace(rate)

    def _pace(self, rate: int) -> None:
        """The cycles owed have run: wait until they're due.  Time lost
        to traps, or to another application's turn, is let go."""
        now = time.monotonic()
        self._paced += self._owed
        self._owed = 0
        due = self._paced_from + self._paced / rate
        if due < now - 0.1:
            self._paced_from, self._paced = now, 0
        elif due > now:
            time.sleep(due - now)

    # =====================================================================
    # Trap and exception handling (called from the hooks)
    # =====================================================================

    def _intr(self, uc, intno, _data) -> None:
        """An exception or interrupt: stop the core so the runner can
        handle it.  sc on PPC delivers intno==8 with PC already advanced
        past the sc instruction (per Unicorn PPC semantics).  Other
        exceptions are bus errors, alignment faults, etc."""
        if intno == PPC_EXC_SYSCALL:
            # sc: PC already points past the instruction.  The trap
            # number is in r0 (PowerPC convention for system calls).
            trap_word = self.r(0)
            self._event = Event("trap", self.pc - 4, trap_word)
        else:
            self._event = Event("exception", self.pc, intno)
        self._emu_stop()

    def _code_hook(self, uc, address: int, size: int, _data) -> None:
        """Unused for PPC trap detection; sc is handled by UC_HOOK_INTR
        (intno==PPC_EXC_SYSCALL).  Kept for API parity with the 68k core."""
        pass

    def _tlb_fill(self, uc, vaddr: int, access: int, entry, _data) -> bool:
        """A page fault: map the page in, as PowerPC Macs see it.  The
        guest RAM is already mapped flat, so this just records the page
        for dirty-tracking."""
        page = vaddr >> PAGE_BITS
        self._pages[page] = 1   # CODE
        return True

    def _translated(self, uc, tb: int, _prev: int, _data) -> None:
        """A block of code has been translated: remember its address
        range, so a store to it can drop the translation."""
        page = tb >> PAGE_BITS
        self._ran[page] = 1

    # =====================================================================
    # Clock
    # =====================================================================

    def _set_clock(self) -> None:
        """Initialise the low-memory Ticks and Time to now, as the
        vertical retrace interrupt would on a real Mac."""
        from ..toolbox.events import tick_count
        tick_count()   # force the epoch to be set

    # =====================================================================
    # Interrupt and watch control
    # =====================================================================

    def interrupt(self) -> None:
        """Ask the core to stop at the next instruction boundary."""
        self.interrupt_requested = True

    def watch_stores(self, start: int, end: int,
                     store: Callable[[int, int], None]) -> int:
        """Call store(address, size) for each store the core makes from
        start to end, until unwatch_stores(what this returns)."""
        self.watching = lambda: list(range(start, end, 4))
        return id(store)

    def unwatch_stores(self, what: int) -> None:
        self.watching = lambda: []

    # =====================================================================
    # Properties the runner reads
    # =====================================================================

    @property
    def sp(self) -> int:
        """The stack pointer: r1."""
        return self.r(1)

    @sp.setter
    def sp(self, value: int) -> None:
        self.set_r(1, value)
