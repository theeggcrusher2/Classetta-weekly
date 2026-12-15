"""
Mixed Mode Manager: 68k/PowerPC transitions.

Inside Macintosh: PowerPC System Software (1994), pp. 2-4--2-12.

A routine descriptor tells the caller which ISA (instruction set
architecture) the routine uses: 68k or PowerPC.  When the caller's ISA
differs from the callee's, a mode switch occurs: the caller's CPU state
is saved, the other CPU is activated, arguments are marshaled according
to the ProcInfo calling convention, the routine runs, and the caller's
state is restored.

Routine descriptor (16 bytes):

    Offset 0:   ProcInfo (4 bytes)  - calling convention, parameter sizes
    Offset 4:   ISA (1 byte)        - 0x00 = 68k, 0xFF = PowerPC
    Offset 5:   reserved (3 bytes)
    Offset 8:   Address (4 bytes)   - entry point or trap word

Fat routine descriptor (multiple entries):

    Offset 0:   count - 1 (2 bytes)
    Offset 2:   version (2 bytes)
    Offset 4:   first routine descriptor (16 bytes)
    ... more entries ...

ProcInfo (Inside Macintosh: PowerPC System Software, pp. 2-14--2-20):

    Bits 0-3:   Calling convention (0=Pascal stack, 1=C stack, 2=register)
    Bits 4-7:   Result size (0=None, 1=Byte, 2=Word, 4=Long)
    Bits 8-13:  Stack parameter sizes (2 bits each, up to 6 params)
    Bits 14-15: Reserved
    Bits 16-21: Register parameter sizes (2 bits each, up to 3 params)
    Bits 22-31: Reserved
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .m68k.cpu import CPU as CPU68K
    from .ppc.cpu import CPU as CPUPPC

from . import m68k

log = logging.getLogger("macrt.mixed_mode")

# ISA values in routine descriptors
ISA_68K = 0x00
ISA_POWERPC = 0xFF

# ProcInfo calling conventions
CONV_PASCAL_STACK = 0
CONV_C_STACK = 1
CONV_REGISTER = 2

# ProcInfo result sizes
RESULT_NONE = 0
RESULT_BYTE = 1
RESULT_WORD = 2
RESULT_LONG = 4


@dataclass
class RoutineDescriptor:
    """A parsed routine descriptor.

    proc_info:    the raw ProcInfo word
    isa:          ISA_68K or ISA_POWERPC
    address:      the routine's entry point (68k address or PPC address)
    fat:          whether this is a fat descriptor (multiple entries)
    """

    proc_info: int
    isa: int
    address: int
    fat: bool = False


def parse_routine_descriptor(mem_read32, address: int) -> RoutineDescriptor | None:
    """Parse a routine descriptor at ``address`` in guest memory.

    ``mem_read32`` is a callable that reads a 32-bit big-endian value
    from a guest address.  Returns None if the descriptor is invalid
    (e.g. an unknown ISA).
    """
    try:
        proc_info = mem_read32(address)
        isa = mem_read32(address + 4) & 0xFF
        routine_addr = mem_read32(address + 8)
    except Exception:
        return None

    # Check for a fat descriptor: first word is count-1, second is version
    count_minus_1 = mem_read32(address) >> 16  # high word of proc_info
    version = mem_read32(address + 2) >> 16    # high word at +2

    # A fat descriptor has count-1 in the high word of proc_info and
    # version 1 in the high word of the next field
    is_fat = False
    if count_minus_1 > 0 and version == 1:
        is_fat = True
        # Use the first entry
        proc_info = mem_read32(address + 4)
        isa = mem_read32(address + 8) & 0xFF
        routine_addr = mem_read32(address + 12)

    if isa not in (ISA_68K, ISA_POWERPC):
        return None

    return RoutineDescriptor(
        proc_info=proc_info,
        isa=isa,
        address=routine_addr,
        fat=is_fat,
    )


def proc_info_calling_convention(proc_info: int) -> int:
    """The calling convention from a ProcInfo word."""
    return proc_info & 0xF


def proc_info_result_size(proc_info: int) -> int:
    """The result size code from a ProcInfo word."""
    return (proc_info >> 4) & 0xF


def proc_info_stack_param_count(proc_info: int) -> int:
    """The number of stack parameters (each 2 bits, up to 6)."""
    count = 0
    for i in range(6):
        size = (proc_info >> (8 + i * 2)) & 0x3
        if size == 0:
            break
        count += 1
    return count


def proc_info_calling_convention(proc_info: int) -> int:
    """The calling convention from a ProcInfo word."""
    return proc_info & 0xF


def proc_info_result_size(proc_info: int) -> int:
    """The result size code from a ProcInfo word."""
    return (proc_info >> 4) & 0xF


def proc_info_stack_param_count(proc_info: int) -> int:
    """The number of stack parameters (each 2 bits, up to 6)."""
    count = 0
    for i in range(6):
        size = (proc_info >> (8 + i * 2)) & 0x3
        if size == 0:
            break
        count += 1
    return count


class MixedModeManager:
    """Manages 68k/PowerPC mode transitions.

    ``cpu_68k`` and ``cpu_ppc`` are the two CPU cores.  ``dispatch`` is
    the trap dispatcher for handling system calls made from either CPU.
    ``runner`` is the Runner, for calling back into trap dispatch when
    the other CPU makes a system call.
    """

    def __init__(self, cpu_68k: "CPU68K", cpu_ppc: "CPUPPC", runner):
        self.cpu_68k = cpu_68k
        self.cpu_ppc = cpu_ppc
        self.runner = runner
        self.dispatch = runner.ppc_dispatcher if hasattr(runner, "ppc_dispatcher") else None

    def enter_routine(self, cpu, descriptor_address: int) -> int | None:
        """Enter a routine via its routine descriptor.

        ``cpu`` is the CPU currently running.  ``descriptor_address`` is
        the guest address of the routine descriptor.  Returns the
        routine's result, or None to stop the application.

        If the descriptor's ISA matches ``cpu``'s architecture, the
        routine is called directly.  If it differs, a mode switch
        occurs: ``cpu``'s state is saved, the other CPU runs the
        routine, and ``cpu``'s state is restored.
        """
        def mem_read32(addr: int) -> int:
            return cpu.mem.r32(addr)
        desc = parse_routine_descriptor(mem_read32, descriptor_address)
        if desc is None:
            log.warning("invalid routine descriptor at $%08X", descriptor_address)
            return -4  # paramErr

        current_isa = ISA_POWERPC if hasattr(cpu, "r") else ISA_68K

        if desc.isa == current_isa:
            # Same ISA: call directly.  Set PC to the entry point and
            # let the CPU run until the next trap or return.
            cpu.pc = desc.address
            return None  # caller will resume the CPU

        # Different ISA: mode switch
        log.info(
            "mixed mode switch: %s -> %s at $%08X, routine at $%08X",
            "PowerPC" if current_isa == ISA_POWERPC else "68k",
            "PowerPC" if desc.isa == ISA_POWERPC else "68k",
            descriptor_address,
            desc.address,
        )
        return self._switch_isa(cpu, desc)

    def _switch_isa(self, from_cpu, desc) -> int | None:
        """Switch ISA from ``from_cpu`` to the other CPU and run the
        routine at ``desc.address``.  Returns the routine's result in
        D0 (68k) or r3 (PPC), or None to stop the application."""
        if desc.isa == ISA_POWERPC:
            to_cpu = self.cpu_ppc
            from_isa = ISA_68K
        else:
            to_cpu = self.cpu_68k
            from_isa = ISA_POWERPC

        # Save from_cpu state
        saved_state = self._save_cpu_state(from_cpu)

        # Marshal arguments from ProcInfo onto the other CPU
        args = self._marshal_args(from_cpu, desc)

        # Set up to_cpu: PC = entry, LR/exit stub for return
        if desc.isa == ISA_POWERPC:
            # PPC target: set r2 = TOC, r3.. = args, LR = exit stub
            toc = self._get_toc(desc)
            to_cpu.set_r(2, toc)
            for i, v in enumerate(args):
                to_cpu.set_r(3 + i, v & 0xFFFFFFFF)
            # Use the process's PPC exit stub as the return address
            exit_stub = getattr(self.runner.process, "ppc_exit_stub", 0)
            if exit_stub:
                to_cpu.set_lr(exit_stub)
            else:
                # No exit stub: set LR to 0 so a branch to LR will stop
                to_cpu.set_lr(0)
            to_cpu.pc = desc.address & to_cpu.mask
            # Run PPC until it returns (LR) or traps
            result = self._run_ppc_until_return(to_cpu, exit_stub)
        else:
            # 68k target: push return address on stack, set PC = entry
            # Push a return address that we'll catch
            return_addr = 0xFF000000  # sentinel: catch when PC hits this
            sp = to_cpu.sp - 4
            to_cpu.mem.w32(sp, return_addr)
            to_cpu.sp = sp
            # Set A0-A3 and D0-D3 from args (68k register convention)
            regs = ["d0", "d1", "d2", "d3", "a0", "a1"]
            for i, v in enumerate(args[:6]):
                reg = regs[i]
                if reg[0] == "d":
                    to_cpu.set_d(int(reg[1]), v & 0xFFFFFFFF)
                else:
                    to_cpu.set_a(int(reg[1]), v & 0xFFFFFFFF)
            to_cpu.pc = desc.address & to_cpu.mask
            # Run 68k until it hits the return sentinel (RTS pops it)
            result = self._run_68k_until_return(to_cpu, return_addr)

        # Restore from_cpu state
        self._restore_cpu_state(from_cpu, saved_state)
        return result

    def _marshal_args(self, cpu, desc) -> list:
        """Extract arguments for the routine from the caller's registers
        per the ProcInfo calling convention.  For now, just read D0-D3
        and A0-A3 as the argument registers."""
        args = []
        if hasattr(cpu, "r"):
            # PPC: args in r3-r10
            for n in range(3, 10):
                args.append(cpu.r(n))
        else:
            # 68k: args in D0-D7, A0-A7
            for n in range(8):
                args.append(cpu.d(n))
            for n in range(8):
                args.append(cpu.a(n))
        return args

    def _get_toc(self, desc) -> int:
        """Get the TOC base for a PowerPC routine descriptor."""
        mem = self.cpu_ppc.mem
        # TOC is at descriptor + 12 for simple, +16 for fat
        if desc.fat:
            toc_at = desc.address  # descriptor_address was the start
            # Actually desc.address is the routine entry, not descriptor
            # We need the descriptor address.  Re-parse to get it.
            return 0  # TOC will be set by caller if known
        return 0

    def _run_ppc_until_return(self, cpu, exit_stub: int) -> int:
        """Run PPC CPU until it reaches exit_stub (LR).  Handles PPC
        traps via the dispatcher.  Returns r3."""
        from ..ppc.imports import dispatch_import
        result = 0
        while True:
            event = cpu.run(exit_stub)
            if event.kind == "until":
                result = cpu.r(3)
                break
            elif event.kind == "trap":
                info = getattr(self.runner.process, "ppc_stub_map", {}).get(event.at)
                if info is not None:
                    got = dispatch_import(self.runner, cpu, info)
                    if got is None:
                        break  # ExitToShell inside the callback
                    cpu.set_r(3, got & 0xFFFFFFFF)
                    if not cpu.lr:
                        break
                    cpu.pc = cpu.lr
                    continue
                got = self.dispatch.dispatch(cpu, event.detail)
                if got is not None:
                    cpu.set_r(3, got & 0xFFFFFFFF)
            elif event.kind == "exception":
                log.error("PPC exception 0x%02X at PC 0x%06X",
                          event.detail, event.at)
                break
            elif event.kind == "fault":
                if event.detail == 6:
                    if event.at == getattr(self, "_ppc_fault_pc", None):
                        log.error("PPC fault at PC 0x%06X: errno %d",
                                  event.at, event.detail)
                        break
                    self._ppc_fault_pc = event.at
                    cpu.set_r(12, 0)
                    cpu.set_r(0, 0)
                    cpu.pc = event.at
                    continue
                elif event.detail == 8:
                    log.error("PPC fetch fault at PC 0x%06X: unresolved import return",
                              event.at)
                    break
                log.error("PPC fault at PC 0x%06X: errno %d",
                          event.at, event.detail)
                break
            elif event.kind == "interrupted":
                break
        return result & 0xFFFFFFFF

    def _run_68k_until_return(self, cpu, return_addr: int) -> int:
        """Run 68k CPU until PC reaches return_addr.  Handles 68k traps
        via the Runner's trap dispatch.  Returns D0."""
        result = 0
        while True:
            event = cpu.run(return_addr)
            if event.kind == "until":
                result = cpu.d(0)
                break
            elif event.kind == "trap":
                if self.runner._own_a_line(event.pc):
                    cpu.take_exception(m68k.LINE_A, event.pc)
                else:
                    self.runner._trap(event.code, event.pc)
            elif event.kind == "interrupted":
                cpu.interrupt_requested = False
                break
            elif event.kind == "exception":
                self.runner._exception(event.code, event.pc)
                break
            else:
                break
        return result & 0xFFFFFFFF

    def _save_cpu_state(self, cpu) -> dict:
        """Save enough CPU state to restore later.  Handles both PPC and
        68k CPUs, which have different register layouts."""
        state: dict = {"pc": cpu.pc}
        if hasattr(cpu, "r"):
            # PPC CPU: r0-r31, LR, CTR, XER, MSR, CR0-CR7
            state["r"] = [cpu.r(n) for n in range(32)]
            state["lr"] = cpu.lr
            state["ctr"] = cpu.ctr
            state["xer"] = cpu.xer
            state["msr"] = cpu.msr
            state["cr"] = [cpu.cr(n) for n in range(8)]
        else:
            # 68k CPU: D0-D7, A0-A7, PC, SR
            state["d"] = [cpu.d(n) for n in range(8)]
            state["a"] = [cpu.a(n) for n in range(8)]
            state["sr"] = cpu.sr
            state["sp"] = cpu.sp
        return state

    def _restore_cpu_state(self, cpu, state: dict) -> None:
        """Restore CPU state previously saved with _save_cpu_state."""
        cpu.pc = state["pc"]
        if hasattr(cpu, "r"):
            for n in range(32):
                cpu.set_r(n, state["r"][n])
            cpu.set_lr(state["lr"])
            cpu.set_ctr(state["ctr"])
            cpu.set_xer(state["xer"])
            cpu.set_msr(state["msr"])
            for n in range(8):
                cpu.set_cr(state["cr"][n], n)
        else:
            for n in range(8):
                cpu.set_d(n, state["d"][n])
                cpu.set_a(n, state["a"][n])
            cpu.sr = state["sr"]
            cpu.sp = state.get("sp", cpu.sp)


__all__ = [
    "MixedModeManager",
    "RoutineDescriptor",
    "parse_routine_descriptor",
    "proc_info_calling_convention",
    "proc_info_result_size",
    "proc_info_stack_param_count",
    "ISA_68K",
    "ISA_POWERPC",
]
