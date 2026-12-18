"""
PowerPC CFM import binding: synthesized stubs and by-name dispatch.

The PEF relocator writes, for each imported symbol, the address macrt
gives it here.  For a text (code) symbol that address is a routine
descriptor macrt lays out in guest memory — [code, TOC] — whose code
word is a one-instruction stub: ``sc``.  PowerPC CFM clients call
imports through descriptors (load the descriptor, take code + TOC from
it, ``bctrl``), so the stub is where execution lands with LR set and
the PowerPC calling convention in the registers (args r3-r10, result
r3).  The runner (_run_ppc) recognizes the stub's ``sc`` by address and
hands off to :func:`dispatch_import`, which calls a Python handler by
symbol name: Toolbox/OS routines delegate to the same Toolbox API the
68k glue uses, everything else is logged once and returns 0 so the
guest can keep going and say what it needs next.

For a data symbol the resolved value is a zeroed guest allocation.
Weak imports resolve like strong ones (a present stub returning 0)
rather than to 0: guests that test weak-import presence then call a
bench stub instead of branching around a feature they then miss.

One extra stub, the exit stub, is where LR points at entry: a main
that returns lands there and the run ends cleanly.

Set MACRT_PPC_TRACE=1 to log every import call (name + registers) to
stderr — the way to grow the handler table below from a guest's own
behavior.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field

from ..pef import PefImportedSymbol
from ..opentransport import OTInetAddress, OTEndpoint, kOTBadReferenceErr, kOTNoError

SC_INSTRUCTION = 0x44000002     # sc (system call), level 0

EXIT_NAME = "<main returned>"

log = __import__("logging").getLogger("macrt.ppc.imports")


@dataclass
class ImportInfo:
    """One bound import: where its stub/data sits and what it is."""

    index: int
    library: str
    name: str
    symbol_class: int
    weak: bool
    stub_addr: int | None = None        # text symbols: the sc stub
    descriptor_addr: int | None = None  # text symbols: [stub, toc]
    data_addr: int | None = None        # data symbols: zeroed storage

    @property
    def is_exit(self) -> bool:
        return self.name == EXIT_NAME


DATA_SYMBOL_SIZE = 4096   # storage handed to one data import (see below)


@dataclass
class ImportSpace:
    """The synthesized import region: resolved values for the
    relocator, the stub-address map for the runner, and the end of
    the region (where the stack area begins)."""

    values: list[int] = field(default_factory=list)
    stub_map: dict[int, ImportInfo] = field(default_factory=dict)
    infos: list[ImportInfo] = field(default_factory=list)
    exit_stub: int = 0
    trap_stub: int = 0
    end: int = 0


def import_space_size(symbols: list[PefImportedSymbol]) -> int:
    """Bytes ``build_import_space`` will lay out for ``symbols``, header
    stubs included, so the caller can size the PEF's heap block first."""
    size = 32                                   # exit stub + trap stub
    for sym in symbols:
        size += DATA_SYMBOL_SIZE if sym.symbol_class == 1 else 32
        size = _align16(size)
    return size


def _align16(value: int) -> int:
    return (value + 15) & ~15


def build_import_space(mem, symbols: list[PefImportedSymbol],
                       toc_base: int | None, start: int) -> ImportSpace:
    """Lay out stubs/descriptors/data for ``symbols`` at ``start`` in
    guest memory (``mem`` needs ``w32``).  Text symbols (class 2, or
    unknown class 0) get descriptor + stub; data symbols (class 1) get
    DATA_SYMBOL_SIZE bytes of zeroed storage: the exporting fragment's
    own global, whose true size macrt doesn't carry, so the slab is
    generous — RealPlayer G2's __gSLMGlobal has fields at +0x74, past
    the 64 bytes a token allocation would give it, and writes there
    would land in the next import.  Returns the resolved value per
    symbol in index order — the list the relocation program consumes."""
    space = ImportSpace()
    cursor = _align16(start)
    toc = toc_base or 0

    space.exit_stub = cursor
    mem.w32(cursor, SC_INSTRUCTION)
    space.stub_map[cursor] = ImportInfo(-1, "", EXIT_NAME, 2, False,
                                        stub_addr=cursor)
    cursor += 16
    # A bare ``blr``: handed out as the address of Toolbox traps a guest
    # asks about with GetTrapAddress/NGetTrapAddress, so a guest that
    # calls what it asked about simply returns.
    space.trap_stub = cursor
    mem.w32(cursor, 0x4E800020)          # blr
    cursor += 16

    for index, sym in enumerate(symbols):
        info = ImportInfo(index, sym.library, sym.name, sym.symbol_class,
                          sym.weak)
        space.infos.append(info)
        if sym.symbol_class == 1:
            info.data_addr = cursor
            space.values.append(cursor)
            cursor += DATA_SYMBOL_SIZE
        else:
            info.stub_addr = cursor
            info.descriptor_addr = cursor + 16
            mem.w32(cursor, SC_INSTRUCTION)
            mem.w32(info.descriptor_addr, cursor)
            mem.w32(info.descriptor_addr + 4, toc)
            space.stub_map[cursor] = info
            space.values.append(info.descriptor_addr)
            cursor += 32
        cursor = _align16(cursor)

    space.end = cursor
    return space


# =========================================================================
# By-name dispatch
# =========================================================================

def _arg(cpu, n: int) -> int:
    """PowerPC argument n (1-based: r3, r4, ...)."""
    return cpu.r(2 + n)


def _s16(value: int) -> int:
    value &= 0xFFFF
    return value - 0x10000 if value >= 0x8000 else value


def _s32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value >= 0x80000000 else value


def _ostype(value: int) -> str:
    return struct.pack(">I", value & 0xFFFFFFFF).decode("mac_roman")


def _rect(t, cpu, n: int):
    return t.mem.r_rect(_arg(cpu, n))


def _pstr(t, cpu, n: int) -> str:
    p = _arg(cpu, n)
    return t.str255(p) if p else ""


def _window(t, cpu, n: int = 1):
    """The WindowRecord for the guest window pointer in argument n,
    or None."""
    addr = _arg(cpu, n)
    if not addr:
        return None
    for rec in t.process.windows:
        if rec.addr == addr:
            return rec
    return None


def _ptr(t, rec) -> int:
    return rec.addr if rec is not None else 0


def _handle_addr(rec) -> int:
    """Guest handle of a MenuInfo."""
    return rec.handle if rec is not None and hasattr(rec, "handle") else 0


# --- event / mouse / timing --------------------------------------------

def _tick_count(t, cpu):
    t.process.events.timed()
    # No 68k Machine ticker maintains lowmem Ticks in a PPC-only run.
    return t.tb.TickCount() & 0xFFFFFFFF


def _trace_event(name, got, ev):
    if got and _trace_enabled():
        msg = ev.message.addr if hasattr(ev.message, "addr") else int(ev.message or 0)
        print(f"PPC{ name} -> what={ev.what} where=({ev.where.h},{ev.where.v}) "
              f"msg={msg:#x} when={ev.when}", flush=True)


def _get_next_event(t, cpu):
    got, ev = t.tb.GetNextEvent(_arg(cpu, 1) & 0xFFFF)
    ev_p = _arg(cpu, 2)
    if ev_p:
        t.write_event(ev_p, ev)
    _trace_event("EVENT GetNextEvent", got, ev)
    return 1 if got else 0


def _wait_next_event(t, cpu):
    got, ev = t.tb.WaitNextEvent(_arg(cpu, 1) & 0xFFFF, _arg(cpu, 3), None)
    ev_p = _arg(cpu, 2)
    if ev_p:
        t.write_event(ev_p, ev)
    _trace_event("EVENT WaitNextEvent", got, ev)
    return 1 if got else 0


def _event_avail(t, cpu):
    got, ev = t.process.events.peek(_arg(cpu, 1) & 0xFFFF, t.tb._next_update)
    ev_p = _arg(cpu, 2)
    if ev_p:
        t.write_event(ev_p, ev)
    return 1 if got else 0


def _get_mouse(t, cpu):
    p = _arg(cpu, 1)
    if p:
        t.set_point(p, t.tb.GetMouse())
    return 0


# --- windows -------------------------------------------------------------

def _new_window(t, cpu):
    # NewWindow(storage, bounds, title, visible, procID, behind, goAway,
    # refCon): the CFM argument order, as the 68k glue takes it.
    from ..m68k.glue_windows import NewWindow
    rec = NewWindow(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                    bool(_arg(cpu, 4) & 0xFF), _s16(_arg(cpu, 5)),
                    _arg(cpu, 6), bool(_arg(cpu, 7) & 0xFF), _arg(cpu, 8))
    return _ptr(t, rec)


def _get_new_window(t, cpu):
    from ..m68k.glue_windows import GetNewWindow
    rec = GetNewWindow(t, _s16(_arg(cpu, 1)), _arg(cpu, 2), _arg(cpu, 3))
    return _ptr(t, rec)


def _window_call(t, cpu, method: str):
    rec = _window(t, cpu)
    if rec is not None:
        getattr(t.tb, method)(rec)
    return 0


def _front_window(t, cpu):
    return _ptr(t, t.tb.FrontWindow())


def _point_value(cpu, n: int = 1):
    """A Point passed by value in register n: the PPC convention packs
    a 4-byte struct into one register (v in the high half, h in the low).
    Reading it as a pointer dereferences garbage (BSNG's PPC host spent
    its event loop in FindWindow at $8E400015 that way)."""
    from ..toolbox.types import Point
    packed = _arg(cpu, n) & 0xFFFFFFFF
    return Point(_s16(packed >> 16), _s16(packed & 0xFFFF))


def _find_window(t, cpu):
    # FindWindow(pt, &window) -> part code; window pointer via arg 2.
    code, rec = t.tb.FindWindow(_point_value(cpu, 1))
    out = _arg(cpu, 2)
    if out:
        t.mem.w32(out, _ptr(t, rec))
    return code


def _set_w_title(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.SetWTitle(rec, _pstr(t, cpu, 2))
    return 0


def _get_w_title(t, cpu):
    rec = _window(t, cpu)
    title = t.tb.GetWTitle(rec) if rec is not None else ""
    out = _arg(cpu, 2)
    if out:
        t.mem.w8(out, len(title))
        t.mem.write(out + 1, title.encode("mac_roman", "replace"))
    return 0


def _set_w_refcon(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.SetWRefCon(rec, _arg(cpu, 2))
    return 0


def _get_w_refcon(t, cpu):
    rec = _window(t, cpu)
    return t.tb.GetWRefCon(rec) if rec is not None else 0


def _move_window(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.MoveWindow(rec, _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)),
                        bool(_arg(cpu, 4) & 0xFF))
    return 0


def _size_window(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.SizeWindow(rec, _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)),
                        bool(_arg(cpu, 4) & 0xFF))
    return 0


def _zoom_window(t, cpu):
    rec = _window(t, cpu)
    if rec is not None:
        t.tb.ZoomWindow(rec, _s16(_arg(cpu, 2)))
    return 0


# --- menus ---------------------------------------------------------------

def _new_menu(t, cpu):
    rec = t.tb.NewMenu(_s16(_arg(cpu, 1)), _pstr(t, cpu, 2))
    return _handle_addr(rec)


def _get_menu(t, cpu):
    rec = t.tb.GetMenu(_s16(_arg(cpu, 1)))
    return _handle_addr(rec)


def _menu_from_handle(t, handle):
    """The MenuInfo for a guest handle, never raising: handles that
    aren't menus (or test doubles without Runner.menu) give None."""
    fn = getattr(t, "menu", None)
    if not fn or not handle:
        return None
    try:
        return fn(handle)
    except Exception:
        return None


def _insert_menu(t, cpu):
    # InsertMenu(menu, beforeID): the menu comes by handle, and a menu
    # not yet in the bar is in no list to search -- BSNG's PPC host
    # GetMenu+InsertMenus four menus at startup and every one was
    # dropped, leaving the bar empty and CountMItems answering 0.
    # Runner.menu builds the MenuInfo straight from the handle.
    handle = _arg(cpu, 1)
    rec = _menu_from_handle(t, handle)
    if rec is None:
        rec = t.tb.GetMHandle(_s16(_arg(cpu, 2))) if _arg(cpu, 2) else None
    if rec is not None:
        t.tb.InsertMenu(rec, _s16(_arg(cpu, 2)))
    return 0


def _menu_by_id(t, cpu, n=1):
    """The menu for argument n, by MenuHandle first and menuID second.

    EnableItem/DisableItem/CheckItem/SetItemMark/SetItem/GetItem/
    CountMItems all take the handle, not the ID: BSNG's PPC host passes
    handles like $8310C, and reading the low word as an ID found no
    menu, so every call raised (swallowed as a 0 return) and no item
    was ever enabled or disabled."""
    handle = _arg(cpu, n)
    for m in t.process.menus:
        if getattr(m, "handle", None) == handle:
            return m
    # A menu GetMenu made but not yet InsertMenu'd is in no list, yet
    # its handle is a plain heap handle: build the record from it.
    rec = _menu_from_handle(t, handle)
    if rec is not None:
        return rec
    want = _s16(handle)
    for m in t.process.menus:
        if getattr(m, "id", None) == want:
            return m
    return t.tb.GetMHandle(want)


def _get_m_handle(t, cpu):
    rec = t.tb.GetMHandle(_s16(_arg(cpu, 1)))
    return _handle_addr(rec)


def _menu_select(t, cpu):
    return t.tb.MenuSelect(_point_value(cpu, 1)) & 0xFFFFFFFF


def _menu_key(t, cpu):
    return t.tb.MenuKey(_arg(cpu, 1) & 0xFF) & 0xFFFFFFFF


def _menu_item_string(t, cpu, setter: bool):
    rec = _menu_by_id(t, cpu, 1)
    item = _s16(_arg(cpu, 2))
    if setter:
        if rec is not None:
            t.tb.SetItem(rec, item, _pstr(t, cpu, 3))
        return 0
    text = t.tb.GetItem(rec, item) if rec is not None else ""
    out = _arg(cpu, 3)
    if out:
        t.mem.w8(out, len(text))
        t.mem.write(out + 1, text.encode("mac_roman", "replace"))
    return 0


def _count_m_items(t, cpu):
    rec = _menu_by_id(t, cpu)
    return t.tb.CountMItems(rec) if rec is not None else 0


def _menu_item_flag(t, cpu, enabled: bool):
    rec = _menu_by_id(t, cpu)
    if rec is not None:
        (t.tb.EnableItem if enabled else t.tb.DisableItem)(rec, _s16(_arg(cpu, 2)))
    return 0


def _menu_item_checked(t, cpu):
    rec = _menu_by_id(t, cpu)
    if rec is not None:
        t.tb.CheckItem(rec, _s16(_arg(cpu, 2)), bool(_arg(cpu, 3) & 0xFF))
    return 0


def _menu_item_mark(t, cpu):
    rec = _menu_by_id(t, cpu)
    if rec is not None:
        t.tb.SetItemMark(rec, _s16(_arg(cpu, 2)), chr(_arg(cpu, 3) & 0xFF))
    return 0


# --- memory manager ------------------------------------------------------

def _heap(t):
    return t.process.heap


def _alloc(t, cpu, clear=False, handle=True):
    # NewHandle/NewPtr (and Clear variants): publish the heap's error
    # to the MemErr global as the 68k glue does — BSNG tests MemError
    # after allocating a fallback icon and bailed on a stale -108
    # from an earlier failure because success never cleared it.
    heap = _heap(t)
    size = _arg(cpu, 1) & 0xFFFFFFFF
    result = (heap.new_handle(size, clear=clear) if handle
              else heap.new_ptr(size, clear=clear))
    t.set_mem_err(heap.error)
    return result


def _new_handle(t, cpu):
    return _alloc(t, cpu)


def _new_ptr(t, cpu):
    return _alloc(t, cpu, handle=False)


def _ptr_and_hand(t, cpu):
    # PtrAndHand(ptr, handle, size) -> OSErr: appends size bytes at ptr
    # to the end of the handle. Anarchie copies event-template bytes
    # this way and then calls through a pointer read from the handle;
    # with the copy missing it branched to address 4.
    from ..m68k.glue_os import PtrAndHand
    return PtrAndHand(t, _arg(cpu, 1), _arg(cpu, 2), _s32(_arg(cpu, 3))) & 0xFFFF


def _ptr_to_hand(t, cpu):
    # PtrToHand(ptr, handlePtr, size) -> OSErr: copies size bytes at
    # ptr into a new handle, stored through handlePtr.
    from ..m68k.glue_os import PtrToHand
    err, h = PtrToHand(t, _arg(cpu, 1), _s32(_arg(cpu, 3)))
    out = _arg(cpu, 2)
    if out:
        t.mem.w32(out, h)
    return err & 0xFFFF


def _get_dctl_entry(t, cpu):
    # GetDCtlEntry(refNum) -> DCtlHandle: InterfaceLib returns the unit
    # table's DCE handle (callers dereference it), nil when no driver
    # is installed there. MPEGSplit dereferences the result right after
    # installing its driver; returning 0 unconditionally faulted it.
    from ..toolbox import lowmem
    unit = ~_s16(_arg(cpu, 1))
    if unit < 0:
        return 0
    table = t.mem.r32(lowmem.UTableBase)
    if not table or unit >= t.mem.r16(lowmem.UnitNtryCnt):
        return 0
    return t.mem.r32(table + 4 * unit)


def _drvr_install(t, cpu):
    # DrvrInstall(driverHeaderHandle, refNum) -> OSErr: InterfaceLib
    # installs a fresh device control entry (system heap, unit table
    # at the given refNum, dRAMBased set) for the caller's driver
    # header; the caller fills the entry in afterwards through
    # GetDCtlEntry. MPEGSplit installs a ".console"-style driver this
    # way (refNum -28) from a 42-byte header PtrToHand copied for it.
    from ..toolbox import lowmem
    from ..m68k.glue_devices import DCE_SIZE, dCtlFlags, dCtlRefNum, dRAMBased
    refnum = _s16(_arg(cpu, 2))
    unit = ~refnum
    table = t.mem.r32(lowmem.UTableBase)
    if refnum >= 0 or not table or not (0 <= unit < t.mem.r16(lowmem.UnitNtryCnt)):
        return (-21) & 0xFFFF       # badUnitErr
    system = getattr(t, 'system', None)
    heap = system.sys_heap if system is not None else _heap(t)
    dh = heap.new_handle(DCE_SIZE, clear=True)
    if not dh:
        return (-108) & 0xFFFF      # memFullErr
    dce = t.mem.r32(dh)
    t.mem.w16(dce + dCtlFlags, t.mem.r16(dce + dCtlFlags) | dRAMBased)
    t.mem.w16(dce + dCtlRefNum, refnum & 0xFFFF)
    t.mem.w32(table + 4 * unit, dh)
    try:
        t.machine.drivers[unit] = t.process
    except AttributeError:
        pass
    return 0


def _dispose_handle(t, cpu):
    h = _arg(cpu, 1)
    if h:
        _heap(t).dispose_handle(h)
    return 0


def _dispose_ptr(t, cpu):
    p = _arg(cpu, 1)
    if p:
        _heap(t).dispose_ptr(p)
    return 0


def _get_handle_size(t, cpu):
    h = _arg(cpu, 1)
    return _heap(t).handle_size(h) if h else 0


def _get_ptr_size(t, cpu):
    p = _arg(cpu, 1)
    return _heap(t).ptr_size(p) if p else 0


def _set_handle_size(t, cpu):
    h = _arg(cpu, 1)
    heap = _heap(t)
    if h:
        heap.set_handle_size(h, _arg(cpu, 2) & 0xFFFFFFFF)
        t.set_mem_err(heap.error)
    return 0


def _set_ptr_size(t, cpu):
    p = _arg(cpu, 1)
    heap = _heap(t)
    if p:
        heap.set_ptr_size(p, _arg(cpu, 2) & 0xFFFFFFFF)
        t.set_mem_err(heap.error)
    return 0


def _hand_to(t, cpu):
    # HandTo(srcHandle, Handle*): copy src's block into a new handle
    # stored through the second argument.
    src, dst_p = _arg(cpu, 1), _arg(cpu, 2)
    if src and dst_p:
        heap = _heap(t)
        size = heap.handle_size(src)
        data = bytes(t.mem._b[heap.deref(src):heap.deref(src) + size])
        t.mem.w32(dst_p, heap.new_handle_with(data))
    return 0


def _hand_to_hand(t, cpu):
    # HandToHand(srcHandle, Handle*): like HandTo, keeping src's flags
    # as the Memory Manager copies them; the copy is what matters here.
    return _hand_to(t, cpu)


def _mem_error(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r16(lowmem.MemErr) & 0xFFFF


# --- resources -----------------------------------------------------------

def _get_resource(t, cpu):
    h = t.tb.GetResource(_ostype(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
    if _trace_enabled():
        try:
            rm = t.process.resources
            chain = [m.refnum for m in rm.maps()]
            found = rm.peek(_ostype(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
            heap = t.process.heap
            print(f"PPCRES {_ostype(_arg(cpu, 1))} {_s16(_arg(cpu, 2))} -> {h} "
                  f"err={rm.error} maps={chain} cur={rm.cur_map} "
                  f"peek={len(found) if found is not None else None} "
                  f"free={heap.free_bytes()} maxblock={heap.max_block()} "
                  f"heap=({heap.start:#x},{heap.end:#x},limit={heap.limit:#x})",
                  flush=True)
        except Exception:
            import traceback
            traceback.print_exc()
    return h


def _get_named_resource(t, cpu):
    return t.tb.GetNamedResource(_ostype(_arg(cpu, 1)), _pstr(t, cpu, 2))


def _release_resource(t, cpu):
    t.tb.ReleaseResource(_arg(cpu, 1))
    return 0


def _load_resource(t, cpu):
    t.tb.LoadResource(_arg(cpu, 1))
    return 0


def _size_resource(t, cpu):
    return t.tb.SizeResource(_arg(cpu, 1))


def _get_string(t, cpu):
    return t.tb.GetString(_s16(_arg(cpu, 1)))


def _get_ind_string(t, cpu):
    # PPC GetIndString(Str255 out, short listID, short index).
    text = t.tb.GetIndString(_s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    out = _arg(cpu, 1)
    if out:
        t.mem.w8(out, len(text))
        t.mem.write(out + 1, text.encode("mac_roman", "replace"))
    return 0


def _count_resources(t, cpu):
    return t.tb.CountResources(_ostype(_arg(cpu, 1)))


def _get_ind_resource(t, cpu):
    # GetIndResource/Get1IndResource return the handle in r3.
    return t.tb.GetIndResource(_ostype(_arg(cpu, 1)), _s16(_arg(cpu, 2)))


def _get_res_info(t, cpu):
    # GetResInfo(handle, &id, &type, name): id and type are out-params,
    # name is a Str255 buffer.
    rid, rtype, name = t.tb.GetResInfo(_arg(cpu, 1))
    if _arg(cpu, 2):
        t.mem.w16(_arg(cpu, 2), rid)
    if _arg(cpu, 3):
        t.mem.write(_arg(cpu, 3), bytes(rtype)[:4].ljust(4, b" "))
    out = _arg(cpu, 4)
    if out:
        t.mem.w8(out, len(name))
        t.mem.write(out + 1, name.encode("mac_roman", "replace"))
    return 0


# --- misc toolbox --------------------------------------------------------

def _exit_to_shell(t, cpu):
    return None     # stop the run, cleanly


def _sys_beep(t, cpu):
    t.tb.SysBeep(_arg(cpu, 1))
    return 0


def _delay(t, cpu):
    # Delay(ticksPtr): wait, and hand back the ticks waited.
    from ..m68k.glue_os import Delay as _glue_delay
    ticks = _arg(cpu, 1)
    waited = t.mem.r32(ticks) if ticks else 0
    _glue_delay(t, waited)
    if ticks:
        t.mem.w32(ticks, waited)
    return 0


def _gestalt(t, cpu):
    # Gestalt(selector, &response) -> OSErr, answered from the same
    # table the 68k glue uses.
    from ..m68k.glue_os import gestalt_table
    selector = _arg(cpu, 1) & 0xFFFFFFFF
    out = _arg(cpu, 2)
    value = gestalt_table(t).get(selector)
    if value is not None:
        if out:
            t.mem.w32(out, value & 0xFFFFFFFF)
        return 0
    if out:
        t.mem.w32(out, 0)
    return -5552    # gestaltUnknownErr


def _no_op(t, cpu):
    return 0


def _zero_handle_out(t, cpu):
    """Routines whose result is a handle written through arg1 (rare):
    leave a nil handle there."""
    out = _arg(cpu, 1)
    if out:
        t.mem.w32(out, 0)
    return 0


def _get_appl_limit(t, cpu):
    from ..toolbox import lowmem
    limit = t.process.world.r32(lowmem.ApplLimit)
    return limit if limit else _heap(t).limit


def _set_appl_limit(t, cpu):
    # As the 68k glue's SetApplLimit: a limit nearer CurStackBase than
    # DefltStack becomes the launch limit, so a guest computing its
    # limit from a stale stack base can't shrink its heap to nothing.
    from ..toolbox import lowmem
    proc = t.process
    p = _arg(cpu, 1) & t.mem.system.addr_mask
    cap = (proc.partition.stack_base - t.mem.r32(lowmem.DefltStack)) & ~3
    p = min(p, cap)
    proc.world.w32(lowmem.ApplLimit, p)
    _heap(t).set_limit(p)
    t.set_mem_err(0 if p >= _heap(t).end else -108)   # memFullErr
    return 0


def _max_appl_zone(t, cpu):
    from ..toolbox import lowmem
    limit = t.process.world.r32(lowmem.ApplLimit) or _heap(t).limit
    _heap(t).grow(limit)
    return 0


def _lm_get_cur_stack_base(t, cpu):
    from ..toolbox import lowmem
    base = t.process.world.r32(lowmem.CurStackBase)
    return base if base else t.process.partition.stack_base


def _get_zone(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r32(lowmem.TheZone) or _heap(t).start


def _info_scrap(t, cpu):
    # InfoScrap(ScrapStuff*): nil scrap, size 0 — an empty clipboard.
    p = _arg(cpu, 1)
    if p:
        t.mem.write(p, b"\x00" * 16)
    return 0


def _get_cursor(t, cpu):
    # GetCursor(id) -> CSpot handle: 68 zero bytes; guests that only
    # save/restore the cursor around their own work are unaffected.
    return _heap(t).new_handle(68, clear=True)


def _sys_environs(t, cpu):
    from ..m68k.glue_os import SysEnvirons
    return SysEnvirons(t, _arg(cpu, 1), _arg(cpu, 2)) & 0xFFFF


def _get_main_device(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r32(lowmem.MainDevice)


def _get_date_time(t, cpu):
    import time
    p = _arg(cpu, 1)
    if p:
        t.mem.w32(p, (int(time.time()) + 2082844800) & 0xFFFFFFFF)
    return 0


def _get_trap_address(t, cpu):
    return t.process.ppc_trap_stub or 0


def _draw_string(t, cpu):
    from ..m68k.glue_quickdraw import DrawString
    DrawString(t, _arg(cpu, 1))
    return 0


def _set_pt(t, cpu):
    p = _arg(cpu, 1)
    if p:
        t.mem.w16(p, _s16(_arg(cpu, 3)))
        t.mem.w16(p + 2, _s16(_arg(cpu, 2)))
    return 0


def _get_keys(t, cpu):
    from ..m68k.glue_events import GetKeys
    if _arg(cpu, 1):
        GetKeys(t, _arg(cpu, 1))
    return 0


def _cur_res_file(t, cpu):
    return t.tb.CurResFile()


def _lm_get_cur_dir_store(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r32(lowmem.CurDirStore)


def _lm_set_cur_dir_store(t, cpu):
    from ..toolbox import lowmem
    t.process.world.w32(lowmem.CurDirStore, _arg(cpu, 1))
    return 0


def _open_res_file(t, cpu):
    # OpenResFile(Str255 *) -> short: the new file's refNum, -1 when the
    # file isn't found (t.tb sets the resource error either way).
    return t.tb.OpenResFile(_pstr(t, cpu, 1)) & 0xFFFF


def _set_entries(t, cpu):
    from ..m68k.glue_color import SetEntries
    SetEntries(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)), _arg(cpu, 3))
    return 0


def _make_itable(t, cpu):
    from ..m68k.glue_color import MakeITable
    MakeITable(t, _arg(cpu, 1), _arg(cpu, 2), _s16(_arg(cpu, 3)))
    return 0


def _dynamic_symbol_entry(t, name):
    """(stub, descriptor) for a synthesized symbol an app looks up at
    runtime (FindSymbol), allocated in the app heap and registered in
    the stub map, so calling through either runs the same by-name
    dispatch as a statically bound import.  (0, 0) when there is no
    stub map or heap room."""
    stub_map = getattr(t.process, "ppc_stub_map", None)
    if stub_map is None:
        return 0, 0
    cache = getattr(t.process, "ppc_dynamic_symbols", None)
    if cache is None:
        cache = t.process.ppc_dynamic_symbols = {}
    if name in cache:
        descriptor_addr = cache[name]
        for info in stub_map.values():
            if info.descriptor_addr == descriptor_addr:
                return info.stub_addr, descriptor_addr
        return 0, descriptor_addr
    block = t.process.heap.new_ptr(32, clear=True)
    if not block:
        return 0, 0
    stub_addr = block
    descriptor_addr = block + 16
    t.mem.w32(stub_addr, SC_INSTRUCTION)
    t.mem.w32(descriptor_addr, stub_addr)
    t.mem.w32(descriptor_addr + 4, t.process.ppc_toc_base or 0)
    stub_map[stub_addr] = ImportInfo(-2, "", name, 2, False,
                                     stub_addr=stub_addr,
                                     descriptor_addr=descriptor_addr)
    cache[name] = descriptor_addr
    return stub_addr, descriptor_addr


def _dynamic_symbol_addr(t, name):
    """The descriptor for a synthesized FindSymbol symbol: callers
    that load a function pointer dereference [code, toc] from it."""
    return _dynamic_symbol_entry(t, name)[1]


def _get_shared_library(t, cpu):
    # GetSharedLibrary(ConstStr255Param, long *connID, void **libPtr):
    # every library is the one we emulate, named by connID 1.  Only an
    # out-pointer landing in guest RAM is written through (some
    # callers leave a stale register where an out-pointer would be);
    # FindSymbol ignores the connID and resolves by name anyway.
    if _trace_enabled():
        print(f"PPCGETLIB {_pstr(t, cpu, 1)!r} r4={_arg(cpu, 2):#x} "
              f"r5={_arg(cpu, 3):#x}", flush=True)
    for n in (2, 3):
        out = _arg(cpu, n)
        if 0x1000 <= out < 0x1000000:
            t.mem.w32(out, 1)
    return 0


def _dynamic_data_symbol_addr(t, name):
    """A synthesized data symbol (FindSymbol for a global the fragment
    would have provided): heap blocks cached per name, shaped like
    the nested struct the guest was compiled against.  RealPlayer G2
    looks up __gSLMGlobal, keeps its first word as an object pointer,
    and calls methods through it two ways: a three-hop chain
    *(obj+0x10) -> *that -> *(that+0x74) ending in a [code, toc]
    descriptor a Mixed Mode trampoline branches through, and a
    fallback *(obj+0x88) used as that descriptor directly.  With no
    block at all it branched through an unwritten out-pointer and
    died at PC 4; a plain layered template satisfied the chain but
    made the fallback branch into descriptor data.  So one
    descriptor block serves both shapes: it holds [method stub, toc]
    at +0/+4 and its own address in every other word, the method
    stub block holds the sc trap at +0 and the descriptor address
    everywhere else, and the returned storage's words all point at
    the descriptor block.  Every hop of either pattern lands in real
    guest RAM and ends at the generic method stub, whose by-name
    dispatch returns 0 and fills simple out-pointers (see
    _dynamic_method_result); plain reads/writes land in RAM too.  It is
    not the fragment's own global -- nothing here invents its real
    contents -- but the app can initialise and use the storage, and
    its compiled access patterns resolve."""
    cache = getattr(t.process, "ppc_dynamic_data_symbols", None)
    if cache is None:
        cache = t.process.ppc_dynamic_data_symbols = {}
    if name in cache:
        return cache[name]
    stub_map = getattr(t.process, "ppc_stub_map", None)
    if stub_map is None:
        return 0
    stub_block = t.process.heap.new_ptr(4096, clear=True)
    descriptor = t.process.heap.new_ptr(4096, clear=True) if stub_block else 0
    block = t.process.heap.new_ptr(4096, clear=True) if descriptor else 0
    if not block:
        return 0
    t.mem.w32(stub_block, SC_INSTRUCTION)
    t.mem.w32(descriptor, stub_block)
    t.mem.w32(descriptor + 4, t.process.ppc_toc_base or 0)
    for at in range(stub_block + 4, stub_block + 4096, 4):
        t.mem.w32(at, descriptor)
    for at in range(descriptor + 8, descriptor + 4096, 4):
        t.mem.w32(at, descriptor)
    for at in range(block, block + 4096, 4):
        t.mem.w32(at, descriptor)
    stub_map[stub_block] = ImportInfo(-2, "", name + "#method", 2, False,
                                      stub_addr=stub_block,
                                      descriptor_addr=descriptor)
    symbols = getattr(t.process, "ppc_dynamic_symbols", None)
    if symbols is None:
        symbols = t.process.ppc_dynamic_symbols = {}
    symbols[name + "#method"] = descriptor
    cache[name] = block
    return block


def _find_symbol(t, cpu):
    # FindSymbol(connID, ConstStr255Param, void **symbol): hand back a
    # descriptor for a synthesized stub of that name.
    name = _pstr(t, cpu, 2)
    # A name the app also statically imports resolves to that import's
    # own storage/descriptor — the two bindings must be one address,
    # or the app would see two different globals under one name.  The
    # import's PEF symbol class says data or text, which the __-prefix
    # guess below cannot.
    known = getattr(t.process, "ppc_imports", {}).get(name)
    if known is not None:
        addr = known.data_addr if known.symbol_class == 1 else known.descriptor_addr
        out = _arg(cpu, 3)
        if out and addr:
            t.mem.w32(out, addr)
        if _trace_enabled():
            print(f"PPCFINDSYM {name!r} (static import) -> {addr or 0:#x}", flush=True)
        return 0 if addr else -43          # fnfErr
    if name.startswith('__') and name.lstrip('_') not in HANDLERS:
        # A data symbol (RealPlayer's __gSLMGlobal global struct):
        # hand back synthesized storage, not a callable descriptor.
        addr = _dynamic_data_symbol_addr(t, name)
        out = _arg(cpu, 3)
        if out and addr:
            t.mem.w32(out, addr)
        if _trace_enabled():
            print(f"PPCFINDSYM {name!r} (data) -> {addr:#x}", flush=True)
        return 0 if addr else -43          # fnfErr
    addr = _dynamic_symbol_addr(t, name)
    out = _arg(cpu, 3)
    if out and addr:
        t.mem.w32(out, addr)
    if _trace_enabled():
        print(f"PPCFINDSYM {name!r} -> {addr:#x}", flush=True)
    return 0 if addr else -43          # fnfErr


def _param_text(t, cpu):
    from ..m68k.glue_dialogs import ParamText
    ParamText(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3), _arg(cpu, 4))
    return 0


def _stop_alert(t, cpu):
    from ..m68k.glue_dialogs import StopAlert
    return StopAlert(t, _s16(_arg(cpu, 1)), 0) & 0xFFFF
def _caution_alert(t, cpu):
    # CautionAlert(alertID, filterProc) -> OSErr
    from ..m68k.glue_dialogs import CautionAlert
    return CautionAlert(t, _s16(_arg(cpu, 1)), 0) & 0xFFFF


def _alert(t, cpu):
    # Alert(alertID, filterProc) -> short (item hit)
    from ..m68k.glue_dialogs import Alert
    return Alert(t, _s16(_arg(cpu, 1)), 0) & 0xFFFF


def _note_alert(t, cpu):
    from ..m68k.glue_dialogs import NoteAlert
    return NoteAlert(t, _s16(_arg(cpu, 1)), 0) & 0xFFFF


def _get_os_event(t, cpu):
    # GetOSEvent(mask, eventRecord *) -> Boolean
    from ..m68k.glue_os import GetOSEvent
    return 1 if GetOSEvent(t, _arg(cpu, 1), _arg(cpu, 2)) else 0

def _num_to_string(t, cpu):
    text = str(_s32(_arg(cpu, 1)))
    out = _arg(cpu, 2)
    if out:
        t.mem.w8(out, len(text))
        t.mem.write(out + 1, text.encode("mac_roman"))
    return 0


def _debug_str(t, cpu):
    p = _arg(cpu, 1)
    if p:
        log.warning("DebugStr: %s", t.str255(p))
    return 0


def _get_port(t, cpu):
    port = t.tb.GetPort()
    out = _arg(cpu, 1)
    if out:
        t.mem.w32(out, port.addr if port is not None else 0)
    return 0


def _set_port(t, cpu):
    addr = _arg(cpu, 1)
    port = t.system.port_at(addr) if addr else None
    t.tb.SetPort(port)
    return 0


def _deref_function_descriptor(t, addr: int, toc_hint: int = 0):
    """(code, toc) if addr points at a CFM function descriptor -- the
    two words [code address, TOC] a PPC fragment's ProcPtrs point at --
    else None.

    BSNG's PPC host hands NewRoutineDescriptor its handler ProcPtrs,
    which are pointers to such descriptor pairs in its data section
    ($151280, $151288, ... spaced 8 bytes apart), not code addresses.
    Storing the descriptor address itself as the code word made every
    callback execute its own descriptor: invalid-instruction exception
    $60 at the AE handler, taking the Open Application event (and the
    window it opens) with it.  A pair counts when its TOC word is the
    fragment's TOC anchor -- a function's second instruction equalling
    that exact address is not a plausible accident."""
    if not addr:
        return None
    base = getattr(t.process, "ppc_toc_base", 0) or 0
    hint = toc_hint or base
    try:
        code = t.mem.r32(addr)
        toc = t.mem.r32(addr + 4)
    except Exception:
        return None
    if code and code % 4 == 0 and code != addr and toc and toc == hint:
        return code, toc
    return None


def _new_routine_descriptor(t, cpu):
    # NewRoutineDescriptor(proc, creator, reserves, data, ...) -> UPP:
    # a 16-byte descriptor [code, toc, ISA=PPC, ...] in the heap.  The
    # ISA word at +8 (2) is the marker parse_routine_descriptor_entry
    # recognizes for descriptors macrt itself made; a guest-made
    # descriptor follows the Mixed Mode layout parsed there instead.
    # proc may be a plain code address or a pointer to the fragment's
    # own [code, toc] function descriptor; the latter is dereferenced
    # so the UPP names real code (see _deref_function_descriptor).
    proc_addr = _arg(cpu, 1)
    derefed = _deref_function_descriptor(t, proc_addr)
    code, toc = derefed if derefed else (
        proc_addr, getattr(t.process, "ppc_toc_base", 0) or 0)
    p = _heap(t).new_ptr(16, clear=True)
    if p:
        t.mem.w32(p, code)
        t.mem.w32(p + 4, toc)
        t.mem.w16(p + 8, 2)             # ISA: PowerPC
    return p


def parse_routine_descriptor_entry(t, addr: int):
    """(entry point, TOC) for a routine descriptor at addr, or (0, 0).

    Three layouts reach macrt: its own NewRoutineDescriptor blocks
    ([code, toc, ISA=2, ...]); a Mixed Mode descriptor ([ProcInfo,
    ISA byte at +4, address at +8, TOC at +12] -- a fat descriptor's
    first entry is at +4, as macrt.mixed_mode parses them); and a
    plain code address, which a caller with no descriptor passes
    straight through."""
    if not addr:
        return 0, 0
    mem = t.mem
    entry = toc = 0
    try:
        if mem.r16(addr + 8) == 2 and not mem.r32(addr + 12):
            entry, toc = mem.r32(addr), mem.r32(addr + 4)
        else:
            from ..mixed_mode import parse_routine_descriptor, ISA_POWERPC
            desc = parse_routine_descriptor(mem.r32, addr)
            if desc is not None and desc.isa == ISA_POWERPC:
                # A fat descriptor's first entry starts at +4, so its
                # TOC word is at +16, not +12.
                toc_at = addr + (16 if desc.fat else 12)
                entry, toc = desc.address, mem.r32(toc_at)
    except Exception:
        return 0, 0
    if not entry:
        # A plain address: a code entry, or a pointer to the fragment's
        # own [code, toc] function descriptor passed straight through.
        derefed = _deref_function_descriptor(t, addr)
        if derefed:
            return derefed
        return addr, getattr(t.process, "ppc_toc_base", 0) or 0
    # A descriptor's address word may itself name a [code, toc] pair in
    # the fragment (a ProcPtr stored, not yet dereferenced).
    derefed = _deref_function_descriptor(t, entry, toc)
    return derefed if derefed else (entry, toc)


def call_ppc_routine(t, cpu, entry: int, toc: int, args) -> int:
    """Run a PowerPC routine nested inside the current import dispatch
    and return its r3, with the caller's registers restored after.

    This is the PPC half of mixed mode: AE handlers, dialog filters and
    CallUniversalProc all reach guest PPC code this way (a nested
    cpu.run to the process's exit stub, dispatching any imports the
    routine itself makes).  Runner.call's PPC branch used to save and
    restore the same context and return 0, so every PPC callback was a
    silent no-op."""
    proc = t.process
    exit_stub = getattr(proc, "ppc_exit_stub", None)
    if not entry or not exit_stub:
        return 0
    depth = getattr(proc, "_ppc_call_depth", 0)
    if depth > 8:
        log.warning("PPC nested call too deep at $%08X", entry)
        return 0
    proc._ppc_call_depth = depth + 1
    ctx = cpu.context()
    result = 0
    from ..toolbox.events import ProcessKilled
    try:
        for i, value in enumerate(args):
            cpu.set_r(3 + i, value & 0xFFFFFFFF)
        cpu.set_r(2, toc or getattr(proc, "ppc_toc_base", 0) or 0)
        cpu.set_lr(exit_stub)
        cpu.pc = entry
        stub_map = getattr(proc, "ppc_stub_map", None) or {}
        while True:
            event = cpu.run(exit_stub)
            if event.kind == "until":
                result = cpu.r(3)
                break
            if event.kind != "trap":
                log.warning("PPC nested call at $%08X stopped: %s $%X",
                            entry, event.kind, event.detail or 0)
                break
            info = stub_map.get(event.at)
            if info is not None:
                got = dispatch_import(t, cpu, info)
                if got is None:         # ExitToShell inside the callback
                    break
                cpu.set_r(3, got & 0xFFFFFFFF)
                if not cpu.lr:
                    break
                cpu.pc = cpu.lr
                continue
            got = t.ppc_dispatcher.dispatch(cpu, event.detail)
            if got is not None:
                cpu.set_r(3, got & 0xFFFFFFFF)
    except ProcessKilled:
        raise           # survey/host shutdown: not a guest fault
    except Exception:
        log.exception("PPC nested call at $%08X raised", entry)
    finally:
        proc._ppc_call_depth = depth
        cpu.restore(ctx)
        if getattr(cpu, "_fresh", False):
            cpu._fresh = False
    return result & 0xFFFFFFFF


def _load_cppc_fragment(t, upp: int):
    """(entry, TOC) for a CPPC plugin buffer at ``upp``, loaded and
    relocated as its own fragment, or None if ``upp`` is not one.

    BSNG's PPC host passes ``*CPPC_handle`` -- the plugin resource's
    data start -- straight as the UPP to CallUniversalProc, expecting
    the CFM loader (which macrt replaces) to have turned that buffer
    into a callable fragment.  The buffer is a 32-byte header
    ($AAFE0700, ..., PEF offset at +20) followed by a PEF container;
    loading it the way the display loads the host PEF -- heap block,
    import space bound to the by-name dispatch, PefLoader relocation
    -- gives the entry descriptor in its data section a real code
    address and TOC, and its imports stubs whose descriptors carry
    the plugin's own TOC.  Results are cached per buffer contents:
    the same plugin is called for Init, CalcHit and Cleanup."""
    mem = t.mem
    try:
        if not upp or mem.r32(upp) != 0xAAFE0700:
            return None
        off = mem.r32(upp + 20)
        if not 0 < off < 0x10000:
            off = 32
        pef = upp + off
        if mem.r32(pef) != 0x4A6F7921 or mem.r32(pef + 4) != 0x70656666:
            return None                     # 'Joy!' / 'peff'
        proc = t.process
        key = (upp, mem.read(upp, 64))
        cache = getattr(proc, "_ppc_cppc", None)
        if cache is None:
            cache = proc._ppc_cppc = {}
        if key in cache:
            return cache[key]
        from ..pef import PefContainer, PefLoader
        blob = mem.read(pef, 4096)
        container = PefContainer(blob)
        needed = max((s.container_offset + s.packed_size
                      for s in container.sections), default=0)
        if needed > len(blob):
            container = PefContainer(mem.read(pef, needed))
        symbols = container.imported_symbols()
        loader = PefLoader()
        _, span = loader.layout(container, 0)
        span += import_space_size(symbols) + 16
        block = _heap(t).new_ptr(span, clear=True)
        if not block:
            system = getattr(t, "system", None)
            if system is not None:
                block = system.temp_heap().new_ptr(span, clear=True)
        if not block:
            return None
        base = (block + 15) & ~15
        layout, sections_end = loader.layout(container, base)
        toc_base = loader.toc_base(container, layout)
        space = build_import_space(mem, symbols, toc_base, sections_end)
        loaded = loader.load(container, mem, space.values, base)
        if not loaded.entry_pc:
            return None
        stub_map = getattr(proc, "ppc_stub_map", None)
        if stub_map is None:
            stub_map = proc.ppc_stub_map = {}
        for addr, info in space.stub_map.items():
            if addr != space.exit_stub:     # the host's exit stub stays
                stub_map[addr] = info
        result = (loaded.entry_pc, loaded.toc_base or toc_base or 0)
        cache[key] = result
        if _trace_enabled():
            print(f"PPCCPPC loaded upp={upp:#x} entry={result[0]:#x} "
                  f"toc={result[1]:#x} imports={len(symbols)}", flush=True)
        return result
    except Exception:
        log.exception("CPPC load at $%08X failed", upp)
        return None


def _call_universal_proc(t, cpu):
    # CallUniversalProc(UniversalProcPtr, ProcInfoType, ...) -> result:
    # the routine's own arguments follow in r5..., as the calling PPC
    # code left them (with stack copies at SP+8 for stack routines).
    # BSNG's PPC host calls its CPPC plugins exactly this way: UPP in
    # r3, the plugin's __procinfo in r4, the BSNGParamBlock in r5/on
    # the stack.
    upp = _arg(cpu, 1)
    cppc = _load_cppc_fragment(t, upp)
    if cppc is not None:
        entry, toc = cppc
    else:
        entry, toc = parse_routine_descriptor_entry(t, upp)
    if not entry:
        return 0
    args = [_arg(cpu, n) for n in range(3, 11)]
    if not any(args):
        sp = cpu.r(1)
        if sp:
            try:
                args = [t.mem.r32(sp + 8 + 4 * i) for i in range(4)]
            except Exception:
                pass
    result = call_ppc_routine(t, cpu, entry, toc, args[:4])
    if _trace_enabled() and cppc is not None and args and args[0]:
        # BSNG plugins return void; what matters is the ParamBlock they
        # leave behind (error @156, itemValue[] @190).
        pb = args[0]
        try:
            vals = []
            for i in range(2):
                p = t.mem.r32(pb + 190 + 4 * i)
                vals.append(t.str255(p) if p else None)
            print(f"PPCCALL entry={entry:#x} msg={t.mem.r16s(pb)} "
                  f"item={t.mem.r32(pb + 2):#x} err={_s32(t.mem.r32(pb + 156))} "
                  f"itemValue={vals!r} -> {result:#x}", flush=True)
        except Exception:
            pass
    return result


# --- parameter-block file calls -------------------------------------------
# The 68k glue has the catalog logic (_get_cat_info and friends take the
# Runner as t, which a PPC dispatch is too); these wrap it, returning the
# OSErr in r3 and leaving it in the block's ioResult as well.

def _pb_sync(t, cpu, fn):
    from ..toolbox.files import FileError
    pb = _arg(cpu, 1)
    if not pb:
        return -50                        # paramErr
    if _trace_enabled():
        try:
            np = t.mem.r32(pb + 18)
            nm = t.pstr(np) if np else None
        except Exception:
            nm = "<bad>"
        print(f"PPCPB pb={pb:#x} lr={cpu.lr:#x} vref={t.mem.r16s(pb + 22)} "
              f"fdiridx={t.mem.r16s(pb + 28)} dirid={t.mem.r32(pb + 48)} name={nm!r} "
              f"{t.mem.read(pb, 96).hex()}", flush=True)
    try:
        fn(pb)
        err = 0
    except FileError as e:
        err = e.code
    t.mem.w16(pb + 16, err & 0xFFFF)      # ioResult
    return err


def _pb_get_cat_info(t, cpu):
    from ..m68k.glue_files import _get_cat_info
    return _pb_sync(t, cpu, lambda pb: _get_cat_info(t, pb))


def _pb_set_cat_info(t, cpu):
    from ..m68k.glue_files import _set_cat_info
    return _pb_sync(t, cpu, lambda pb: _set_cat_info(t, pb))


def _pb_get_finfo(t, cpu, hfs):
    from ..m68k.glue_files import _get_finfo
    return _pb_sync(t, cpu, lambda pb: _get_finfo(t, pb, hfs))


def _pb_get_vinfo(t, cpu, hfs):
    from ..m68k.glue_files import _get_vinfo
    return _pb_sync(t, cpu, lambda pb: _get_vinfo(t, pb, hfs))


def _pb_open_wd(t, cpu):
    from ..m68k.glue_files import _open_wd
    return _pb_sync(t, cpu, lambda pb: _open_wd(t, pb))


def _fs_open(t, cpu):
    # FSOpen(Str255 name, short vRefNum, short *refNum): the data fork,
    # read-only as the runtime opens its project.
    from ..toolbox.files import FileError
    name = t.str255(_arg(cpu, 1)) if _arg(cpu, 1) else None
    try:
        fcb = t.process.files.open(_s16(_arg(cpu, 2)), 0, name, False, 3)
        err = 0
    except FileError as e:
        err, fcb = e.code, None
    if fcb is not None and _arg(cpu, 3):
        t.mem.w16(_arg(cpu, 3), fcb.refnum)
    if _trace_enabled():
        print(f"PPCFSOPEN name={name!r} vref={_s16(_arg(cpu, 2))} -> {err} "
              f"refnum={fcb.refnum if fcb else 0}", flush=True)
    return err


def _fs_read(t, cpu):
    # FSRead(short refNum, long *count, Ptr buffer): reads that many,
    # writes back how many it got; a short read is eofErr.
    from ..toolbox.files import FileError
    refnum, count_p, buf = _s16(_arg(cpu, 1)), _arg(cpu, 2), _arg(cpu, 3)
    count = _s32(t.mem.r32(count_p)) if count_p else 0
    try:
        data, err = t.process.files.read(refnum, max(count, 0))
    except FileError as e:
        data, err = b"", e.code
    if buf and data:
        t.mem.write(buf, data)
    if count_p:
        t.mem.w32(count_p, len(data))
    if _trace_enabled():
        print(f"PPCFSREAD refnum={refnum} count={count} -> {err} "
              f"data={data[:32].hex()} {data[:16]!r}", flush=True)
    return err


def _set_fpos(t, cpu):
    from ..toolbox.files import FileError
    try:
        _mark, err = t.process.files.set_fpos(_s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)),
                                              _s32(_arg(cpu, 3)))
        return err
    except FileError as e:
        return e.code


def _fs_write(t, cpu):
    # FSWrite(refNum, long *count, buffer): writes that many, writes back
    # how many it wrote; a short write is eofErr.
    from ..toolbox.files import FileError, eofErr
    refnum, count_p, buf = _s16(_arg(cpu, 1)), _arg(cpu, 2), _arg(cpu, 3)
    count = _s32(t.mem.r32(count_p)) if count_p else 0
    data = t.mem.read(buf, max(count, 0)) if buf else b""
    try:
        written = t.process.files.write(refnum, data)
        err = 0 if written >= count else eofErr
    except FileError as e:
        written, err = 0, e.code
    if count_p:
        t.mem.w32(count_p, written)
    if _trace_enabled():
        print(f"PPCFSWRITE refnum={refnum} count={count} -> {err} "
              f"data={data[:16].hex()}", flush=True)
    return err


def _fs_close(t, cpu):
    from ..toolbox.files import FileError
    try:
        t.process.files.close(_s16(_arg(cpu, 1)))
        return 0
    except FileError as e:
        return e.code


def _open_driver(t, cpu):
    # OpenDriver(name: Ptr, refNum: Ptr) -> OSErr
    # Open a device driver; store a refNum at *refNum and return noErr.
    refnum_p = _arg(cpu, 2)
    if refnum_p:
        t.mem.w16(refnum_p, 1)        # driver refNum 1
    return 0


def _custom_get_file(t, cpu):
    # CustomGetFile(fileFilter, numTypes, typeList, dlgHook, where,
    #                dialogTitle, reply) -> OSErr
    # Standard File "get file" dialog.  Stub: pretend the user clicked OK
    # with an empty file spec, filling sfGood and a minimal FSSpec in the
    # reply record.
    reply_p = _arg(cpu, 7)
    if reply_p:
        t.mem.w8(reply_p, 1)            # sfGood = true
        t.mem.w8(reply_p + 1, 0)        # sfReject = false
        t.mem.w16(reply_p + 2, 0)       # sfItem = 0
        t.mem.w16(reply_p + 4, 0)       # sfFile.vRefNum = 0
        t.mem.w32(reply_p + 6, 0)       # sfFile.parID = 0
        t.mem.w8(reply_p + 10, 0)       # sfFile.name length = 0 (empty)
    return 0


def _control(t, cpu):
    # Control(paramBlock: CntrlParamPtr) -> OSErr
    # Device driver control call; no-op here, return noErr.
    return 0


def _pb_read_sync(t, cpu):
    # PBReadSync(refNum, countPtr, buffer) -> OSErr
    # Read from a driver; nothing to read, return eofErr.
    from ..toolbox.files import eofErr
    return eofErr


def _pb_write_sync(t, cpu):
    # PBWriteSync(refNum, countPtr, buffer) -> OSErr
    # Write to a driver; pretend it succeeded.
    count_p = _arg(cpu, 2)
    if count_p:
        t.mem.w32(count_p, _s32(t.mem.r32(count_p)))
    return 0


def _pb_control_sync(t, cpu):
    # PBControlSync(paramBlockPtr) -> OSErr
    return 0


def _pb_control_async(t, cpu):
    # PBControlAsync(paramBlockPtr) -> OSErr
    return 0


def _kill_io(t, cpu):
    # KillIO(refNum) -> OSErr
    return 0


def _find_folder(t, cpu):
    # FindFolder(vRefNum, folderType, createFolder, vRefOut, dirIDOut)
    # -> OSErr. The old stub wrote the folder-type OSType through the
    # dirID out-pointer; Settlers II Demo then built an FSSpec against
    # dirID 'pref' and faulted. Delegate to the 68k glue.
    from ..m68k.glue_files import FindFolder
    return FindFolder(t, _s16(_arg(cpu, 1)), _arg(cpu, 2) & 0xFFFFFFFF,
                      _arg(cpu, 3) & 0xFF, _arg(cpu, 4), _arg(cpu, 5)) & 0xFFFF


def _h_lock_hi(t, cpu):
    # HLockHi(Handle) -> OSErr
    return 0


def _inval_menu_bar(t, cpu):
    # InvalMenuBar() -> void
    return 0


def _get_menu_handle(t, cpu):
    # GetMenuHandle(menuID) -> MenuHandle
    h = t.process.heap.new_handle(8, clear=True)
    if h:
        return h
    return 0


def _get_res_attrs(t, cpu):
    # GetResAttrs(Handle) -> SignedByte
    return 0


def _res_error(t, cpu):
    # ResError() -> OSErr
    return 0


def _ae_manager_info(t, cpu):
    # AEManagerInfo(ComponentInstancePtr, AEManagerInfoPtr) -> OSErr
    return 0


def _set_menu_item_text(t, cpu):
    # SetMenuItemText(MenuHandle, item, Str255) -> OSErr
    rec = _menu_by_id(t, cpu, 1)
    if rec is not None:
        t.tb.SetItem(rec, _s16(_arg(cpu, 2)), _pstr(t, cpu, 3))
    return 0


def _os_event_avail(t, cpu):
    # OSEventAvail(eventMask, EventRecordPtr) -> Boolean: the event
    # GetNextEvent would return, left queued, as EventAvail does.  The
    # old stub always answered false and wrote nothing, so BSNG's PPC
    # host polled a zeroed event record in its idle loop.
    got, ev = t.process.events.peek(_arg(cpu, 1) & 0xFFFF, t.tb._next_update)
    ev_p = _arg(cpu, 2)
    if ev_p:
        t.write_event(ev_p, ev)
    return 1 if got else 0


def _set_rect_rgn(t, cpu):
    # SetRectRgn(RgnHandle, short, short, short, short) -> OSErr
    return 0


def _unload_scrap(t, cpu):
    # UnloadScrap() -> OSErr
    return 0


def _new_rgn(t, cpu):
    # NewRgn() -> RgnHandle
    # Allocate a new empty region handle and return it.
    from ..toolbox.memmgr import noErr
    h = t.process.heap.new_handle(8, clear=True)
    if h:
        return h
    return 0


def _set_grow_zone(t, cpu):
    # SetGrowZone(growZoneProc) -> OSErr
    return 0


def _h_set_zone(t, cpu):
    # SetZone(zone) -> void - sets current heap zone
    return 0


def _new_color_dialog(t, cpu):
    # NewColorDialog(...) -> DialogPtr - creates color dialog
    h = t.process.heap.new_handle(8, clear=True)
    if h:
        return h
    return 0


def _pb_h_get_vol_sync(t, cpu):
    # PBHGetVolSync(volumeParamPtr) -> OSErr
    return 0


def _lm_get_sf_save_disk(t, cpu):
    # LMGetSFSaveDisk() -> Integer - vRefNum of last save disk
    from ..toolbox import lowmem
    return t.process.world.r16(lowmem.SFSaveDisk)


def _lm_set_sf_save_disk(t, cpu):
    # LMSetSFSaveDisk(vRefNum): Standard File's last save disk, as a
    # negative vRefNum. PrintShop Mail 4.02 Demo calls the setter.
    from ..toolbox import lowmem
    t.process.world.w16(lowmem.SFSaveDisk, _s16(_arg(cpu, 1)))
    return 0


def _pb_h_get_vol_parms_sync(t, cpu):
    # PBHGetVolParmsSync(volumeParamPtr) -> OSErr
    return 0


def _get_device_list(t, cpu):
    # GetDeviceList() -> GDHandle: head of the guest-memory device
    # list. The old stub allocated a fresh dummy handle per call, so
    # BSNG's device walk never terminated (25k GetNextDevice calls).
    from ..m68k.glue_color import GetDeviceList
    return GetDeviceList(t)


def _pb_h_open_df_sync(t, cpu):
    # PBHOpenDFSync(fileParamPtr) -> OSErr
    return 0


def _set_zone(t, cpu):
    # SetZone(zone) -> void - sets current heap zone
    return 0


def _test_device_attribute(t, cpu):
    # TestDeviceAttribute(device, attribute) -> Boolean (low byte of r3)
    from ..m68k.glue_color import TestDeviceAttribute
    return 1 if TestDeviceAttribute(t, _arg(cpu, 1), _s16(_arg(cpu, 2))) else 0


def _get_next_device(t, cpu):
    # GetNextDevice(device) -> GDHandle (0 at the end of the list)
    from ..m68k.glue_color import GetNextDevice
    return GetNextDevice(t, _arg(cpu, 1))


def _get_process_information(t, cpu):
    # GetProcessInformation(ProcessSerialNumberPtr, ProcessInfoRecPtr) -> OSErr
    return 0


def _get_front_process(t, cpu):
    # GetFrontProcess(ProcessSerialNumberPtr) -> OSErr
    return 0


def _same_process(t, cpu):
    # SameProcess(ProcessSerialNumberPtr, ProcessSerialNumberPtr, BooleanPtr) -> Boolean
    return 0


def _get_app_font(t, cpu):
    # GetAppFont() -> INTEGER
    return 0


def _get_def_font_size(t, cpu):
    # GetDefFontSize() -> INTEGER
    return 0


def _h_get_state(t, cpu):
    # HGetState(Handle) -> SignedByte
    return 0


def _h_set_state(t, cpu):
    # HSetState(Handle, SignedByte) -> OSErr
    return 0


def _get_ccursor(t, cpu):
    # GetCCursor(CursorPtr, CursHandle) -> OSErr
    return 0


def _ae_object_init(t, cpu):
    # AEObjectInit() -> OSErr
    return 0


def _ae_install_object_accessor(t, cpu):
    # AEInstallObjectAccessor(DescType, DescType, ProcPtr, LONGINT, Boolean) -> OSErr
    from ..m68k.glue_aevents import AEInstallObjectAccessor
    return AEInstallObjectAccessor(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                                   _arg(cpu, 4), bool(_arg(cpu, 5) & 0xFF)) & 0xFFFF


def _ae_set_object_callbacks(t, cpu):
    from ..m68k.glue_aevents import AESetObjectCallbacks
    return AESetObjectCallbacks(t, *[_arg(cpu, n) for n in range(1, 8)]) & 0xFFFF


def _ae_create_desc(t, cpu):
    # AECreateDesc(DescType, Ptr, LONGINT, AEDescPtr) -> OSErr.  BSNG's
    # PPC host builds its 'psn ' and 'type' descriptors through this at
    # startup; the old stub returned 0 without writing the result, so
    # every descriptor it made stayed zeroed.
    from ..m68k.glue_aevents import AECreateDesc
    return AECreateDesc(t, _arg(cpu, 1), _arg(cpu, 2), _s32(_arg(cpu, 3)),
                        _arg(cpu, 4)) & 0xFFFF


def _ae_create_list(t, cpu):
    # AECreateList(void*, LONGINT, Boolean, AEDescListPtr) -> OSErr
    from ..m68k.glue_aevents import AECreateList
    return AECreateList(t, _arg(cpu, 1), _s32(_arg(cpu, 2)),
                        bool(_arg(cpu, 3) & 0xFF), _arg(cpu, 4)) & 0xFFFF


def _ae_create_apple_event(t, cpu):
    # AECreateAppleEvent(DescType, DescType, AEAddressDesc, LONGINT, LONGINT, AppleEventPtr) -> OSErr
    from ..m68k.glue_aevents import AECreateAppleEvent
    return AECreateAppleEvent(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                              _s32(_arg(cpu, 4)), _s32(_arg(cpu, 5)), _arg(cpu, 6)) & 0xFFFF


def _ae_dispose_desc(t, cpu):
    # AEDisposeDesc(AEDescPtr) -> OSErr
    from ..m68k.glue_aevents import AEDisposeDesc
    return AEDisposeDesc(t, _arg(cpu, 1)) & 0xFFFF


def _ae_duplicate_desc(t, cpu):
    from ..m68k.glue_aevents import AEDuplicateDesc
    return AEDuplicateDesc(t, _arg(cpu, 1), _arg(cpu, 2)) & 0xFFFF


def _ae_put_desc(t, cpu):
    # AEPutDesc(AEDescListPtr, LONGINT, AEDescPtr) -> OSErr
    from ..m68k.glue_aevents import AEPutDesc
    return AEPutDesc(t, _arg(cpu, 1), _s32(_arg(cpu, 2)), _arg(cpu, 3)) & 0xFFFF


def _ae_put_param_desc(t, cpu):
    from ..m68k.glue_aevents import AEPutParamDesc
    return AEPutParamDesc(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3)) & 0xFFFF


def _ae_count_items(t, cpu):
    from ..m68k.glue_aevents import AECountItems
    return AECountItems(t, _arg(cpu, 1), _arg(cpu, 2)) & 0xFFFF


def _ae_install_event_handler(t, cpu):
    # AEInstallEventHandler(DescType, DescType, ProcPtr, LONGINT, Boolean):
    # the proc is a routine descriptor (a UPP); glue_aevents.handle calls
    # it back through Runner.call, which parses the descriptor.
    from ..m68k.glue_aevents import AEInstallEventHandler
    return AEInstallEventHandler(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                                 _arg(cpu, 4), bool(_arg(cpu, 5) & 0xFF)) & 0xFFFF


def _ae_remove_event_handler(t, cpu):
    from ..m68k.glue_aevents import AERemoveEventHandler
    return AERemoveEventHandler(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                                bool(_arg(cpu, 4) & 0xFF)) & 0xFFFF


def _ae_process_apple_event(t, cpu):
    # AEProcessAppleEvent(const EventRecord*) -> OSErr: dispatches the
    # queued high-level event to the handler table above.
    from ..m68k.glue_aevents import AEProcessAppleEvent
    return AEProcessAppleEvent(t, _arg(cpu, 1)) & 0xFFFF


def _ae_manager_info(t, cpu):
    from ..m68k.glue_aevents import AEManagerInfo
    return AEManagerInfo(t, _arg(cpu, 1), _arg(cpu, 2)) & 0xFFFF


def _ae_put_param_ptr(t, cpu):
    # AEPutParamPtr(AppleEvent, AEKeyword, DescType, Ptr, LONGINT) -> OSErr
    from ..m68k.glue_aevents import AEPutParamPtr
    return AEPutParamPtr(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3), _arg(cpu, 4),
                         _s32(_arg(cpu, 5))) & 0xFFFF


def _ae_send(t, cpu):
    # AESend(AppleEventPtr, AppleEventPtr, LONGINT, LONGINT, LONGINT, IdleProc, ProcPtr) -> OSErr
    from ..m68k.glue_aevents import AESend
    return AESend(t, *[_arg(cpu, n) for n in range(1, 8)]) & 0xFFFF


def _fs_make_fsspec(t, cpu):
    # FSMakeFSSpec(vRefNum, dirID, fileName, FSSpec*). The FSSpec layout
    # is the packed one the 68k glue uses (short vRefNum, long parID,
    # Str63 name at +6): BSNG's PPC host reads the spec it asked us to
    # fill exactly that way (vRef at +0, parID at +2, name at +6), and
    # the long/long layout garbled parID into $FFFE0000, failing every
    # PBGetCatInfo it built from the spec with dirNFErr (-120).
    from ..toolbox import files as fm
    from ..toolbox.files import FileError
    spec = _arg(cpu, 4)
    path = t.str255(_arg(cpu, 3)) if _arg(cpu, 3) else ""
    err = 0
    try:
        vol, d, leaf = t.process.files.resolve(_s16(_arg(cpu, 1)),
                                               _s32(_arg(cpu, 2)), path)
        if leaf is None:
            if d is vol.top:
                raise FileError(fm.dirNFErr)
            leaf, parid = d.name, d.parid
        else:
            if not fm.valid_name(leaf, 63):
                raise FileError(fm.bdNamErr)
            node = d.child(leaf)
            err = 0 if node is not None else fm.fnfErr
            if node is not None:
                leaf = node.name
            parid = d.cnid
    except FileError as e:
        return e.code
    if spec:
        t.mem.w16(spec, vol.vref & 0xFFFF)
        t.mem.w32(spec + 2, parid)
        t.set_str255(spec + 6, leaf[:63])
    return err


def _ppc_spec(t, spec):
    # A PPC FSSpec, packed like the 68k one: short vRefNum, long parID,
    # Str63 name at +6 (see _fs_make_fsspec). PPC handlers unpack the
    # spec themselves and call the Files layer directly.
    return (_s16(t.mem.r16(spec)), _s32(t.mem.r32(spec + 2)),
            t.str255(spec + 6))


def _fsp_create(t, cpu):
    # FSpCreate(spec*, creator, fileType, scriptCode) -> OSErr
    from ..toolbox.files import FileError
    try:
        node = t.process.files.create(*_ppc_spec(t, _arg(cpu, 1)))
        node.type, node.creator = t.ostype(_arg(cpu, 3)), t.ostype(_arg(cpu, 2))
        t.process.files.metadata_changed(node)
    except FileError as e:
        return e.code
    return 0


def _fsp_open(t, cpu, rsrc):
    # FSpOpenDF/RF(spec*, permission, refNum*) -> OSErr
    from ..toolbox.files import FileError
    out = _arg(cpu, 3)
    if out:
        t.mem.w16(out, 0)
    try:
        fcb = t.process.files.open(*_ppc_spec(t, _arg(cpu, 1)), rsrc,
                                   _s16(_arg(cpu, 2)))
    except FileError as e:
        return e.code
    if out:
        t.mem.w16(out, fcb.refnum)
    return 0


def _fsp_open_df(t, cpu):
    return _fsp_open(t, cpu, False)


def _fsp_open_rf(t, cpu):
    return _fsp_open(t, cpu, True)


def _fsp_get_finfo(t, cpu):
    # FSpGetFInfo(spec*, FInfo*) -> OSErr
    from ..toolbox.files import FileError
    try:
        node = t.process.files.lookup_file(*_ppc_spec(t, _arg(cpu, 1)))
    except FileError as e:
        return e.code
    t.mem.write(_arg(cpu, 2), bytes(node.finfo))
    return 0


def _fsp_set_finfo(t, cpu):
    # FSpSetFInfo(spec*, FInfo*) -> OSErr
    from ..toolbox.files import FileError
    try:
        node = t.process.files.lookup_file(*_ppc_spec(t, _arg(cpu, 1)))
        if node.volume.lock_error:
            raise FileError(node.volume.lock_error)
        node.finfo[:] = t.mem.read(_arg(cpu, 2), 16)
        t.process.files.metadata_changed(node)
    except FileError as e:
        return e.code
    return 0


def _resolve_alias_file(t, cpu):
    # ResolveAliasFile(FSSpec*, resolveChain, *wasAliased, *aliasChanged):
    # macrt has no aliases; a spec naming a plain file resolves to itself.
    from ..toolbox.files import FileError
    spec = _arg(cpu, 1)
    try:
        vref = _s16(t.mem.r16(spec))
        parid = _s32(t.mem.r32(spec + 2))
        name = t.str255(spec + 6)
        t.process.files.lookup_file(vref, parid, name)
        err = 0
    except FileError as e:
        err = e.code
    except Exception:
        err = -43
    if _arg(cpu, 3):
        t.mem.w8(_arg(cpu, 3), 0)
    if _arg(cpu, 4):
        t.mem.w8(_arg(cpu, 4), 0)
    return err


def _get_eof(t, cpu):
    from ..toolbox.files import FileError
    try:
        size = t.process.files.get_eof(_s16(_arg(cpu, 1)))
        err = 0
    except FileError as e:
        size, err = 0, e.code
    if _arg(cpu, 2):
        t.mem.w32(_arg(cpu, 2), size)
    return err


def _get_vol(t, cpu):
    # GetVol(Str255 volName, short *vRefNum): name first, then the number.
    vol, given, _dirid = t.process.files.get_vol()
    name_p = _arg(cpu, 1)
    if name_p:
        name = vol.name.encode("mac_roman", "replace")[:255]
        t.mem.w8(name_p, len(name))
        t.mem.write(name_p + 1, name)
    out = _arg(cpu, 2)
    if out:
        t.mem.w16(out, given)
    return 0


def _h_get_vol(t, cpu):
    # HGetVol(volName, vRefNum*, dirID*) -> OSErr: GetVol plus the
    # current directory ID. BSNG's PPC host asks after its splash; with
    # it unimplemented the outputs stayed zeroed.
    vol, given, dirid = t.process.files.get_vol()
    name_p = _arg(cpu, 1)
    if name_p:
        name = vol.name.encode("mac_roman", "replace")[:255]
        t.mem.w8(name_p, len(name))
        t.mem.write(name_p + 1, name)
    out = _arg(cpu, 2)
    if out:
        t.mem.w16(out, given)
    out = _arg(cpu, 3)
    if out:
        t.mem.w32(out, dirid)
    return 0


def _get_vref_num(t, cpu):
    # GetVRefNum(vref) -> the volume's own reference number (a working
    # directory's number maps to its volume); 0 asks for the default.
    vref = _s16(_arg(cpu, 1))
    try:
        return t.process.files.volume_for(vref).vref if vref else \
            t.process.files.get_vol()[0].vref
    except Exception:
        return 0


# --- LMGet* low-memory accessors ------------------------------------------

def _lm_get_mbar_height(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r16(lowmem.MBarHeight)


def _lm_get_sys_map(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r32(lowmem.SysMapHndl)


def _lm_get_top_map(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r32(lowmem.TopMapHndl)


def _lm_get_cur_map(t, cpu):
    from ..toolbox import lowmem
    return t.process.world.r16(lowmem.CurMap)


# --- QuickDraw utilities / misc -------------------------------------------

def _set_rect(t, cpu):
    from ..m68k.glue_quickdraw import SetRect
    SetRect(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)),
            _s16(_arg(cpu, 4)), _s16(_arg(cpu, 5)))
    return 0


def _inset_rect(t, cpu):
    from ..m68k.glue_quickdraw import InsetRect
    InsetRect(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    return 0


def _block_move(t, cpu):
    n = _s32(_arg(cpu, 3))
    if n > 0:
        t.mem.move(_arg(cpu, 1), _arg(cpu, 2), n)
    return 0


def _bit_tst(t, cpu):
    p, n = _arg(cpu, 1), _arg(cpu, 2)
    byte = t.mem.r8(p + (n >> 3))
    return 1 if byte & (0x80 >> (n & 7)) else 0


def _bit_set(t, cpu):
    p, n = _arg(cpu, 1), _arg(cpu, 2)
    at = p + (n >> 3)
    t.mem.w8(at, t.mem.r8(at) | (0x80 >> (n & 7)))
    return 0


def _new_handle_clear(t, cpu):
    return _alloc(t, cpu, clear=True)


def _new_ptr_clear(t, cpu):
    return _alloc(t, cpu, clear=True, handle=False)


def _free_mem(t, cpu):
    return _heap(t).free_bytes(grow=False)


def _max_block(t, cpu, sys_zone=False):
    return _heap(t).max_block()


def _compact_mem(t, cpu):
    heap = _heap(t)
    size = _arg(cpu, 1) & 0xFFFFFFFF
    if heap.max_block(grow=False) < size:
        heap.compact()
    return heap.max_block()


def _purge_mem(t, cpu):
    ok = _heap(t).purge_for(_arg(cpu, 1) & 0xFFFFFFFF)
    t.set_mem_err(0 if ok else -108)
    return 0


def _purge_space(t, cpu):
    return _heap(t).purge_space()[0]


def _snd_sound_manager_version(t, cpu):
    from ..m68k.glue_sound import SndSoundManagerVersion
    return SndSoundManagerVersion(t)


def _reserve_mem(t, cpu):
    ok = _heap(t).reserve(_arg(cpu, 1) & 0xFFFFFFFF)
    t.set_mem_err(0 if ok else -108)
    return 0


def _new_c_window(t, cpu):
    # NewCWindow(storage, bounds, title, visible, procID, behind, goAway,
    # refCon): the CFM argument order, as the 68k glue takes it.
    from ..m68k.glue_cport import NewCWindow
    rec = NewCWindow(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                     bool(_arg(cpu, 4) & 0xFF), _s16(_arg(cpu, 5)),
                     _arg(cpu, 6), bool(_arg(cpu, 7) & 0xFF), _arg(cpu, 8))
    return _ptr(t, rec)


def _append_res_menu(t, cpu):
    from ..m68k.glue_menus import AppendResMenu
    AppendResMenu(t, _arg(cpu, 1), _arg(cpu, 2) & 0xFFFFFFFF)
    return 0


def _with_manual_port(t, make):
    """Run a port-dependent allocation; if it failed because thePort
    names a record the guest built by hand (BSNG fills its main
    WindowRecord from a PPob template itself and never calls
    NewWindow/SetPort for it), wrap that record as a GrafPort,
    register it, and retry. On a real Mac thePort is just a global
    QuickDraw reads, registered or not."""
    h = make()
    if h:
        return h
    try:
        from ..m68k.glue_common import _the_port_var
        from ..toolbox.quickdraw import GrafPort
        p = t.mem.r32(_the_port_var(t)) & t.mem.system.addr_mask
        if p and t.system.port_at(p) is None:
            t.system.register(GrafPort(t.mem, p))
            return make()
    except Exception:
        pass
    return h


def _te_new(t, cpu):
    from ..m68k.glue_textedit import TENew
    return _with_manual_port(t, lambda: TENew(t, _arg(cpu, 1), _arg(cpu, 2)))


def _lm_get_te_scrp_handle(t, cpu):
    # LMGetTEScrpHandle() -> Handle: TextEdit's scrap handle. A PPC-only
    # boot never creates it (TEInit's 68k state does), so programs that
    # resize it first (MPEGSplit) dereferenced nil. Make an empty one.
    from ..toolbox import lowmem
    h = t.mem.r32(lowmem.TEScrpHandle)
    if not h:
        h = _heap(t).new_handle(0)
        if h:
            t.mem.w32(lowmem.TEScrpHandle, h)
    return h


def _lm_set_te_scrp_length(t, cpu):
    from ..toolbox.textedit import set_scrap_length
    set_scrap_length(t.process.world, _arg(cpu, 1))
    return 0


def _te_paste(t, cpu):
    from ..m68k.glue_textedit import TEPaste
    TEPaste(t, _arg(cpu, 1))
    return 0


def _te_update(t, cpu):
    # TEUpdate(rect*, te): redraw the text within the rect. (The
    # arguments were swapped here: r3 is the Rect*, r4 the TEHandle --
    # treating the handle as a region made every PPC TEUpdate a no-op,
    # so BSNG's fields never drew their text.)
    from ..m68k.glue_textedit import TEUpdate
    TEUpdate(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _text_font(t, cpu):
    from ..m68k.glue_quickdraw import TextFont
    TextFont(t, _s16(_arg(cpu, 1)))
    return 0


def _text_face(t, cpu):
    from ..m68k.glue_quickdraw import TextFace
    TextFace(t, _arg(cpu, 1) & 0xFF)
    return 0


def _text_size(t, cpu):
    from ..m68k.glue_quickdraw import TextSize
    TextSize(t, _s16(_arg(cpu, 1)))
    return 0


def _get_font_info(t, cpu):
    from ..m68k.glue_quickdraw import GetFontInfo
    GetFontInfo(t, _arg(cpu, 1))
    return 0


def _empty_rgn(t, cpu):
    from ..m68k.glue_quickdraw import EmptyRgn
    return 1 if EmptyRgn(t, _arg(cpu, 1)) else 0


def _inval_rect(t, cpu):
    from ..m68k.glue_windows import InvalRect
    InvalRect(t, _arg(cpu, 1))
    return 0


def _new_palette(t, cpu):
    size = _arg(cpu, 1) & 0xFFFF
    return _heap(t).new_handle(max(64, size * 8 + 16), clear=True)


def _init_graf(t, cpu):
    # InitGraf(thePort): lay out the QD globals there, screenBits and all.
    # The 68k glue also moves the partition's A5 world to the caller's,
    # which a PowerPC guest has no A5 to move.
    from ..toolbox.quickdraw import init_qd_globals
    init_qd_globals(t.mem, _arg(cpu, 1), t.system.screen_of(t.process))
    return 0


def _lm_get_cur_ap_name(t, cpu):
    from ..toolbox import lowmem
    return lowmem.CurApName


def _recover_handle(t, cpu):
    return _heap(t).recover_handle(_arg(cpu, 1))


def _get_gworld_pixmap(t, cpu):
    from ..m68k.glue_gworld import GetGWorldPixMap
    return GetGWorldPixMap(t, _arg(cpu, 1))


def _block_move_data(t, cpu):
    n = _arg(cpu, 3) & 0xFFFFFFFF
    if n:
        t.mem.move(_arg(cpu, 1), _arg(cpu, 2), n)
    return 0


def _c2pstr(t, cpu):
    # c2pstr(char *): rewrite the C string at the pointer as a Pascal
    # string there (length byte, then the characters), return it.
    p = _arg(cpu, 1)
    if not p:
        return 0
    chars = bytearray()
    while len(chars) < 255:
        b = t.mem.r8(p + len(chars))
        if not b:
            break
        chars.append(b)
    t.mem.w8(p, len(chars))
    t.mem.write(p + 1, bytes(chars))
    return p


def _clip_rect(t, cpu):
    from ..m68k.glue_quickdraw import ClipRect
    ClipRect(t, _arg(cpu, 1))
    return 0


def _copy_rgn(t, cpu):
    from ..m68k.glue_quickdraw import CopyRgn
    CopyRgn(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _draw_controls(t, cpu):
    from ..m68k.glue_controls import DrawControls
    DrawControls(t, _arg(cpu, 1))
    return 0


def _erase_rect(t, cpu):
    t.tb.EraseRect(_rect(t, cpu, 1))
    return 0


def _get_control_value(t, cpu):
    from ..m68k.glue_controls import GetControlValue
    return GetControlValue(t, _arg(cpu, 1)) & 0xFFFF


def _get_ct_seed(t, cpu):
    from ..m68k.glue_color import GetCTSeed
    return GetCTSeed(t)


def _get_gworld(t, cpu):
    from ..m68k.glue_gworld import GetGWorld
    GetGWorld(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_pix_base_addr(t, cpu):
    from ..m68k.glue_gworld import GetPixBaseAddr
    return GetPixBaseAddr(t, _arg(cpu, 1))


def _hide_control(t, cpu):
    from ..m68k.glue_controls import HideControl
    HideControl(t, _arg(cpu, 1))
    return 0


def _hilite_control(t, cpu):
    from ..m68k.glue_controls import HiliteControl
    HiliteControl(t, _arg(cpu, 1), _s16(_arg(cpu, 2)))
    return 0


def _hide_dialog_item(t, cpu):
    from ..m68k.glue_dialogs import HideDialogItem
    HideDialogItem(t, _arg(cpu, 1), _s16(_arg(cpu, 2)))
    return 0


def _lm_get_mem_err(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r16s(lowmem.MemErr)


def _lm_get_window_list(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r32(lowmem.WindowList)


def _lock_pixels(t, cpu):
    from ..m68k.glue_gworld import LockPixels
    return 1 if LockPixels(t, _arg(cpu, 1)) else 0


def _new_control(t, cpu):
    from ..m68k.glue_controls import NewControl
    return NewControl(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                      bool(_arg(cpu, 4) & 0xFF), _s16(_arg(cpu, 5)),
                      _s16(_arg(cpu, 6)), _s16(_arg(cpu, 7)),
                      _s16(_arg(cpu, 8)), _arg(cpu, 9))


def _offset_rect(t, cpu):
    from ..m68k.glue_quickdraw import OffsetRect
    OffsetRect(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    return 0


def _sect_rect(t, cpu):
    from ..m68k.glue_quickdraw import SectRect
    return 1 if SectRect(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3)) else 0


def _set_control_title(t, cpu):
    from ..m68k.glue_controls import SetControlTitle
    SetControlTitle(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _set_gworld(t, cpu):
    from ..m68k.glue_gworld import SetGWorld
    SetGWorld(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _set_origin(t, cpu):
    from ..m68k.glue_quickdraw import SetOrigin
    SetOrigin(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
    return 0


def _valid_rect(t, cpu):
    t.tb.ValidRect(_rect(t, cpu, 1))
    return 0


def _unlock_pixels(t, cpu):
    from ..m68k.glue_gworld import UnlockPixels
    UnlockPixels(t, _arg(cpu, 1))
    return 0


def _stack_space(t, cpu):
    # Bytes available below the stack pointer: down to ApplLimit,
    # which the guest's SetApplLimit may have lowered to leave the
    # stack more room.
    from ..toolbox import lowmem
    bottom = t.process.world.r32(lowmem.ApplLimit)
    if not bottom:
        bottom = getattr(t.process, "ppc_stack_bottom", 0) or 0
    return max(0, cpu.r(1) - bottom) & 0xFFFFFFFF


def _std_bits(t, cpu):
    # StdBits(BitMap*, rowBytes, bounds) -> Ptr: the bitmap's baseAddr.
    p = _arg(cpu, 1)
    return t.mem.r32(p) if p else 0


def _local_to_global(t, cpu):
    from ..m68k.glue_quickdraw import LocalToGlobal
    LocalToGlobal(t, _arg(cpu, 1))
    return 0


def _open_cport(t, cpu):
    from ..m68k.glue_cport import OpenCPort
    OpenCPort(t, _arg(cpu, 1))
    return 0


def _fore_color(t, cpu):
    from ..m68k.glue_color import ForeColor
    ForeColor(t, _s16(_arg(cpu, 1)))
    return 0


def _back_color(t, cpu):
    from ..m68k.glue_color import BackColor
    BackColor(t, _s16(_arg(cpu, 1)))
    return 0


def _draw_picture(t, cpu):
    from ..m68k.glue_pict import DrawPicture
    DrawPicture(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_gdevice(t, cpu):
    from ..m68k.glue_color import GetGDevice
    return GetGDevice(t)


def _set_gdevice(t, cpu):
    from ..m68k.glue_color import SetGDevice
    SetGDevice(t, _arg(cpu, 1))
    return 0


def _new_pixmap(t, cpu):
    # NewPixMap() -> PixMapHandle. Shark! Shark!'s offscreen PixMap
    # came from here unimplemented (nil record, pattern-filled
    # pmTable), and faulted copying the main screen's colour-table
    # seed into it.
    from ..m68k.glue_cport import NewPixMap
    return NewPixMap(t)


def _dispose_pixmap(t, cpu):
    from ..m68k.glue_cport import DisposePixMap
    DisposePixMap(t, _arg(cpu, 1))
    return 0


def _copy_pixmap(t, cpu):
    from ..m68k.glue_cport import CopyPixMap
    CopyPixMap(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_ctable(t, cpu):
    from ..m68k.glue_color import GetCTable
    return GetCTable(t, _s16(_arg(cpu, 1)))


def _copy_bits(t, cpu):
    # CopyBits(srcBits, dstBits, srcRect, dstRect, mode, maskRgn):
    # Shark! Shark! blits its framebuffer this way every frame.
    from ..m68k.glue_quickdraw import CopyBits
    CopyBits(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3), _arg(cpu, 4),
             _s16(_arg(cpu, 5)), _arg(cpu, 6))
    return 0


def _microseconds(t, cpu):
    # Microseconds(microseconds *) -> void: 64-bit count at the pointer.
    from ..m68k.glue_os import microseconds
    p = _arg(cpu, 1)
    if p:
        us = microseconds()
        t.mem.w32(p, (us >> 32) & 0xFFFFFFFF)
        t.mem.w32(p + 4, us & 0xFFFFFFFF)
    return 0


def _random(t, cpu):
    from ..m68k.glue_quickdraw import Random
    return Random(t) & 0xFFFF


def _new_gworld(t, cpu):
    from ..m68k.glue_gworld import NewGWorld
    if _trace_enabled():
        bp = _arg(cpu, 3)
        print(f"PPCGW gw={_arg(cpu, 1):#x} depth={_s32(_arg(cpu, 2))} "
              f"boundsptr={bp:#x} rect={t.mem.r_rect(bp) if bp else None} raw={t.mem.read(bp, 8).hex() if bp else ''} "
              f"ct={_arg(cpu, 4):#x} gdh={_arg(cpu, 5):#x} flags={_s32(_arg(cpu, 6))} lr={cpu.lr:#x} r1={cpu.r(1):#x} "
              f"devices={t.system.devices is not None}", flush=True)
    return NewGWorld(t, _arg(cpu, 1), _s32(_arg(cpu, 2)), _arg(cpu, 3),
                     _arg(cpu, 4), _arg(cpu, 5), _s32(_arg(cpu, 6)))


def _dispose_gworld(t, cpu):
    from ..m68k.glue_gworld import DisposeGWorld
    DisposeGWorld(t, _arg(cpu, 1))
    return 0


def _get_new_dialog(t, cpu):
    from ..m68k.glue_dialogs import GetNewDialog
    rec = GetNewDialog(t, _s16(_arg(cpu, 1)), _arg(cpu, 2), _s32(_arg(cpu, 3)))
    return rec.addr if hasattr(rec, "addr") else (rec or 0)


def _dispose_dialog(t, cpu):
    from ..m68k.glue_dialogs import DisposeDialog
    DisposeDialog(t, _arg(cpu, 1))
    return 0


def _close_dialog(t, cpu):
    from ..m68k.glue_dialogs import CloseDialog
    CloseDialog(t, _arg(cpu, 1))
    return 0


def _modal_dialog(t, cpu):
    # ModalDialog(filterProc UPP, itemHit*): the 68k glue calls the
    # filter back through Runner.call, whose PPC branch runs the
    # guest's PowerPC filter nested (descriptor parsed there).
    from ..m68k.glue_dialogs import ModalDialog
    ModalDialog(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_dialog_item(t, cpu):
    from ..m68k.glue_dialogs import GetDialogItem
    GetDialogItem(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _arg(cpu, 3),
                  _arg(cpu, 4), _arg(cpu, 5))
    return 0


def _set_dialog_item(t, cpu):
    from ..m68k.glue_dialogs import SetDialogItem
    SetDialogItem(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _arg(cpu, 3),
                  _arg(cpu, 4), _arg(cpu, 5))
    return 0


def _get_dialog_item_text(t, cpu):
    from ..m68k.glue_dialogs import GetDialogItemText
    GetDialogItemText(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _set_dialog_item_text(t, cpu):
    from ..m68k.glue_dialogs import SetDialogItemText
    SetDialogItemText(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_icon(t, cpu):
    return t.tb.GetResource("ICON", _s16(_arg(cpu, 1)))


def _frame_round_rect(t, cpu):
    t.tb.FrameRoundRect(_rect(t, cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    return 0


def _pen_size(t, cpu):
    from ..m68k.glue_quickdraw import PenSize
    PenSize(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
    return 0


def _pen_normal(t, cpu):
    from ..m68k.glue_quickdraw import PenNormal
    PenNormal(t)
    return 0


def _get_scrap(t, cpu):
    from ..m68k.glue_scrap import GetScrap
    # GetScrap(handle, type, offset*) -> long length; the glue writes
    # through the out-pointer and returns the length (or noTypeErr).
    result = GetScrap(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3))
    return result & 0xFFFFFFFF


def _zero_scrap(t, cpu):
    from ..m68k.glue_scrap import ZeroScrap
    return ZeroScrap(t) & 0xFFFF


def _put_scrap(t, cpu):
    # PutScrap(length, type, source) -> OSErr.  The CPPC BSNG plugins
    # (Adobe SNC, the SDK example) put their result TEXT on the scrap.
    from ..m68k.glue_scrap import PutScrap
    return PutScrap(t, _s32(_arg(cpu, 1)), _arg(cpu, 2), _arg(cpu, 3)) & 0xFFFF


def _string_to_num(t, cpu):
    # StringToNum(Str255, long*) -> Boolean: value through the pointer,
    # and true when a digit was converted (the 68k glue's last-four-bits
    # rule).  Every CPPC BSNG plugin's calculator goes through this.
    from ..m68k.glue_utilities import StringToNum
    _none, value = StringToNum(t, _arg(cpu, 1))
    out = _arg(cpu, 2)
    if out:
        t.mem.w32(out, value & 0xFFFFFFFF)
    return 1


def _num_to_string(t, cpu):
    # NumToString(long, Str255) -> void
    from ..m68k.glue_utilities import NumToString
    NumToString(t, _s32(_arg(cpu, 1)), _arg(cpu, 2))
    return 0


def _move_to(t, cpu):
    # MoveTo(h, v): shorts in the low halves of r3/r4.
    from ..m68k.glue_quickdraw import MoveTo
    MoveTo(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
    return 0


def _line_to(t, cpu):
    # LineTo(h, v): shorts in the low halves of r3/r4. BSNG draws its
    # splash badge outline and arc text with several hundred of these.
    from ..m68k.glue_quickdraw import LineTo
    LineTo(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)))
    return 0


def _dispose_rgn(t, cpu):
    from ..m68k.glue_quickdraw import DisposeRgn
    DisposeRgn(t, _arg(cpu, 1))
    return 0


def _get_cicon(t, cpu):
    # GetCIcon(iconID) -> CIconHandle (0 if the 'cicn' is missing/bad).
    # BSNG loads each plugin's cicn 1000 while enumerating the Plugins
    # folder; with it returning 0 the host bailed out of its launch
    # handler with memFullErr before ever opening its main window.
    from ..m68k.glue_icons import GetCIcon
    return GetCIcon(t, _s16(_arg(cpu, 1)))


def _get_fore_color(t, cpu):
    from ..m68k.glue_color import GetForeColor
    GetForeColor(t, _arg(cpu, 1))
    return 0


def _get_back_color(t, cpu):
    from ..m68k.glue_color import GetBackColor
    GetBackColor(t, _arg(cpu, 1))
    return 0


def _rgb_back_color(t, cpu):
    from ..m68k.glue_color import RGBBackColor
    RGBBackColor(t, _arg(cpu, 1))
    return 0


def _hilite_window(t, cpu):
    # HiliteWindow(window, hilite): boolean in the low half of r4.
    from ..m68k.glue_windows import HiliteWindow
    HiliteWindow(t, _arg(cpu, 1), bool(_arg(cpu, 2)))
    return 0


def _rect_rgn(t, cpu):
    # RectRgn(rgnHandle, rect*): the glue takes the rect pointer.
    from ..m68k.glue_quickdraw import RectRgn
    RectRgn(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _sect_rgn(t, cpu):
    from ..m68k.glue_quickdraw import SectRgn
    SectRgn(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3))
    return 0


def _get_pen_state(t, cpu):
    from ..m68k.glue_quickdraw import GetPenState
    GetPenState(t, _arg(cpu, 1))
    return 0


def _frame_rect(t, cpu):
    t.tb.FrameRect(_rect(t, cpu, 1))
    return 0


def _get_clip(t, cpu):
    # GetClip(rgnHandle): the guest passes the region handle itself
    # (r3 equals the handle its NewRgn just returned).
    from ..m68k.glue_quickdraw import GetClip
    GetClip(t, _arg(cpu, 1))
    return 0


def _text_mode(t, cpu):
    from ..m68k.glue_quickdraw import TextMode
    TextMode(t, _s16(_arg(cpu, 1)))
    return 0


def _global_to_local(t, cpu):
    # GlobalToLocal(pt*): the point is in memory, mutated in place.
    from ..m68k.glue_quickdraw import GlobalToLocal
    GlobalToLocal(t, _arg(cpu, 1))
    return 0


def _set_clip(t, cpu):
    from ..m68k.glue_quickdraw import SetClip
    SetClip(t, _arg(cpu, 1))
    return 0


def _set_pen_state(t, cpu):
    from ..m68k.glue_quickdraw import SetPenState
    SetPenState(t, _arg(cpu, 1))
    return 0


def _draw_text(t, cpu):
    # DrawText(text*, firstChar, charCount)
    from ..m68k.glue_quickdraw import DrawText
    DrawText(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    return 0


def _text_width(t, cpu):
    # TextWidth(text*, firstChar, charCount) -> short width
    from ..m68k.glue_quickdraw import TextWidth
    return TextWidth(t, _arg(cpu, 1), _s16(_arg(cpu, 2)),
                     _s16(_arg(cpu, 3))) & 0xFFFF


def _visible_length(t, cpu):
    # VisibleLength(text*, byteCount) -> short (visible byte count)
    from ..m68k.glue_script import VisibleLength
    return VisibleLength(t, _arg(cpu, 1), _s16(_arg(cpu, 2))) & 0xFFFF


def _long2fix(t, cpu):
    # Long2Fix(value) -> Fixed: the long shifted into the integer half.
    return (_s32(_arg(cpu, 1)) << 16) & 0xFFFFFFFF


def _get_sys_direction(t, cpu):
    # GetSysDirection() -> short: 0 = left-to-right (the only layout
    # macrt renders).
    return 0


def _seconds_to_date(t, cpu):
    # SecondsToDate(seconds, DateTimeRec*): 7 shorts, year first.
    from ..m68k.glue_os import SecondsToDate
    SecondsToDate(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _close_res_file(t, cpu):
    # CloseResFile(refNum) -> OSErr
    try:
        t.process.resources.CloseResFile(_s16(_arg(cpu, 1)))
    except Exception:
        return (-37) & 0xFFFF                # badRefNum-ish; guest moves on
    return 0


def _set_control_value(t, cpu):
    from ..m68k.glue_controls import SetControlValue
    SetControlValue(t, _arg(cpu, 1), _s16(_arg(cpu, 2)))
    return 0


def _set_control_minimum(t, cpu):
    from ..m68k.glue_controls import SetControlMinimum
    SetControlMinimum(t, _arg(cpu, 1), _s16(_arg(cpu, 2)))
    return 0


def _set_control_maximum(t, cpu):
    from ..m68k.glue_controls import SetControlMaximum
    SetControlMaximum(t, _arg(cpu, 1), _s16(_arg(cpu, 2)))
    return 0


def _set_control_action(t, cpu):
    # SetControlAction(control, actionProc UPP)
    from ..m68k.glue_controls import SetControlAction
    SetControlAction(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _offset_rgn(t, cpu):
    # OffsetRgn(rgn, dh, dv)
    from ..m68k.glue_quickdraw import OffsetRgn
    OffsetRgn(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _s16(_arg(cpu, 3)))
    return 0


def _diff_rgn(t, cpu):
    from ..m68k.glue_quickdraw import DiffRgn
    DiffRgn(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3))
    return 0


def _fm_swap_font(t, cpu):
    # FMSwapFont(FMInput*) -> OSErr
    from ..m68k.glue_fonts import FMSwapFont
    return FMSwapFont(t, _arg(cpu, 1)) & 0xFFFF


def _te_set_select(t, cpu):
    # TESetSelect(from, to, te)
    from ..m68k.glue_textedit import TESetSelect
    TESetSelect(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)), _arg(cpu, 3))
    return 0


def _te_get_text(t, cpu):
    # TEGetText(te) -> text handle (BSNG reads each field this way
    # before handing values to a plugin; returning 0 made it copy
    # zero bytes into the ParamBlock).
    from ..m68k.glue_textedit import TEGetText
    return TEGetText(t, _arg(cpu, 1)) & 0xFFFFFFFF


def _te_set_text_ppc(t, cpu):
    # TESetText(text*, length, te)
    from ..m68k.glue_textedit import TESetText
    TESetText(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _arg(cpu, 3))
    return 0


def _draw_grow_icon(t, cpu):
    # DrawGrowIcon(window): needs the registered WindowRecord object.
    rec = t.system.port_at(_arg(cpu, 1) & t.mem.system.addr_mask)
    if rec is not None and getattr(rec, "definition", None) is not None:
        t.tb.DrawGrowIcon(rec)
    return 0


def _rel_string(t, cpu):
    # RelString(s1, s2, caseSensitive, ignoreDiacriticals) -> -1/0/1
    from ..m68k.glue_os import _fold
    def pbytes(p):
        if not p:
            return b""
        n = t.mem.r8(p)
        return t.mem.read(p + 1, n)
    word = (0x400 if _arg(cpu, 3) else 0) | (0x200 if _arg(cpu, 4) else 0)
    a = _fold(pbytes(_arg(cpu, 1)), word)
    b = _fold(pbytes(_arg(cpu, 2)), word)
    return 0 if a == b else (-1 if a < b else 1)


def _inval_rgn(t, cpu):
    from ..m68k.glue_windows import InvalRgn
    InvalRgn(t, _arg(cpu, 1))
    return 0


def _show_control(t, cpu):
    from ..m68k.glue_controls import ShowControl
    ShowControl(t, _arg(cpu, 1))
    return 0


def _draw_1_control(t, cpu):
    from ..m68k.glue_controls import Draw1Control
    Draw1Control(t, _arg(cpu, 1))
    return 0


def _plot_cicon_handle(t, cpu):
    # PlotCIconHandle(rect*, align, transform, iconHandle) -> OSErr
    from ..m68k.glue_icons import PlotCIconHandle
    return PlotCIconHandle(t, _arg(cpu, 1), _s16(_arg(cpu, 2)),
                           _s16(_arg(cpu, 3)), _arg(cpu, 4)) & 0xFFFF


def _trunc_string(t, cpu):
    # TruncString(availWidth, string*, truncWhere) -> 0/1 (fits/truncated).
    # BSNG truncates plugin names to the list width (where = smTruncMiddle).
    from ..m68k.glue_script import TruncString
    return TruncString(t, _s16(_arg(cpu, 1)), _arg(cpu, 2),
                       _s16(_arg(cpu, 3))) & 0xFFFF


def _lm_get_hilite_mode(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r8(lowmem.HiliteMode)


def _lm_set_hilite_mode(t, cpu):
    from ..toolbox import lowmem
    t.mem.w8(lowmem.HiliteMode, _arg(cpu, 1) & 0xFF)
    return 0


def _lm_get_da_strings(t, cpu):
    # LMGetDAStrings() -> handle to the DAStrings array at lowmem $AA0
    from ..toolbox import lowmem
    return t.mem.r32(lowmem.DAStrings)


def _lm_get_cur_ap_ref_num(t, cpu):
    # LMGetCurApRefNum() -> the current application's refnum
    from ..toolbox import lowmem
    return t.mem.r16(lowmem.CurApRefNum)


def _lm_set_cur_activate(t, cpu):
    # LMSetCurActivate(activate): which window gets the activate event
    from ..toolbox import lowmem
    t.mem.w32(lowmem.CurActivate, _arg(cpu, 1))
    return 0


def _iumag_pstring(t, cpu):
    from ..m68k.glue_intl import IUMagPString
    return IUMagPString(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                        _arg(cpu, 4), _arg(cpu, 5)) & 0xFFFF


def _back_pat(t, cpu):
    from ..m68k.glue_quickdraw import BackPat
    BackPat(t, _arg(cpu, 1))
    return 0


def _get_max_device(t, cpu):
    # GetMaxDevice() -> main GDevice handle; macrt has one screen, so
    # returning 0 is fine for apps that just check it's non-nil.
    return 0


def _get_wmgr_port(t, cpu):
    # GetWMgrPort() -> GrafPtr: InterfaceLib returns the port itself
    # (the 68k trap writes it through an out-pointer). Returning 0 made
    # Funnel Web Lite 3.6 draw through a null port and fault.
    from ..toolbox import lowmem
    return t.mem.r32(lowmem.WMgrPort)


def _get_cwmgr_port(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r32(lowmem.WMgrCPort) or t.mem.r32(lowmem.WMgrPort)


def _lm_get_rom85(t, cpu):
    from ..toolbox import lowmem
    return t.mem.r16(lowmem.ROM85)


def _lm_set_rom85(t, cpu):
    from ..toolbox import lowmem
    t.mem.w16(lowmem.ROM85, _arg(cpu, 1) & 0xFFFF)
    return 0


def _set_win_color(t, cpu):
    from ..m68k.glue_cport import SetWinColor
    SetWinColor(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _has_depth(t, cpu):
    from ..m68k.glue_video import HasDepth
    return HasDepth(t, _arg(cpu, 1), _s16(_arg(cpu, 2)),
                    _s16(_arg(cpu, 3)), _s16(_arg(cpu, 4))) & 0xFFFF


def _get_current_process(t, cpu):
    from ..m68k.glue_process import GetCurrentProcess
    return GetCurrentProcess(t, _arg(cpu, 1)) & 0xFFFF


def _obscure_cursor(t, cpu):
    from ..m68k.glue_quickdraw import ObscureCursor
    ObscureCursor(t)
    return 0


def _count_ditl(t, cpu):
    from ..m68k.glue_dialogs import CountDITL
    return CountDITL(t, _arg(cpu, 1)) & 0xFFFF


def _bit_and(t, cpu):
    from ..m68k.glue_utilities import BitAnd
    return BitAnd(t, _arg(cpu, 1), _arg(cpu, 2)) & 0xFFFFFFFF


def _bit_shift(t, cpu):
    from ..m68k.glue_utilities import BitShift
    return BitShift(t, _arg(cpu, 1), _s16(_arg(cpu, 2))) & 0xFFFFFFFF


def _empty_rect(t, cpu):
    from ..m68k.glue_quickdraw import EmptyRect
    return 1 if EmptyRect(t, _arg(cpu, 1)) else 0


def _equal_rect(t, cpu):
    from ..m68k.glue_quickdraw import EqualRect
    return 1 if EqualRect(t, _arg(cpu, 1), _arg(cpu, 2)) else 0


def _draw_dialog(t, cpu):
    from ..m68k.glue_dialogs import DrawDialog
    DrawDialog(t, _arg(cpu, 1))
    return 0


def _paint_behind(t, cpu):
    from ..m68k.glue_windows import PaintBehind
    PaintBehind(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _calc_vis_behind(t, cpu):
    from ..m68k.glue_windows import CalcVisBehind
    CalcVisBehind(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_new_mbar(t, cpu):
    from ..m68k.glue_menus import GetNewMBar
    return GetNewMBar(t, _arg(cpu, 1))


def _set_menu_bar(t, cpu):
    from ..m68k.glue_menus import SetMenuBar
    SetMenuBar(t, _arg(cpu, 1))
    return 0


def _munger(t, cpu):
    from ..m68k.glue_utilities import Munger
    return Munger(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3), _arg(cpu, 4),
                  _arg(cpu, 5), _arg(cpu, 6)) & 0xFFFFFFFF


def _get_tool_trap_address(t, cpu):
    from ..m68k.glue_os import GetTrapAddress
    return GetTrapAddress(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3))


def _pt_in_rect(t, cpu):
    from ..m68k.glue_quickdraw import PtInRect
    return 1 if PtInRect(t, _point_value(cpu, 1), _rect(t, cpu, 2)) else 0


def _pb_get_fcb_info_sync(t, cpu):
    from ..m68k.glue_files import _get_fcb_info
    _get_fcb_info(t, _arg(cpu, 1))
    return 0


def _paint_rgn(t, cpu):
    # PaintRgn(rgnHandle): fill with the pen pattern (no glue trap;
    # goes through the same region painter the shape verbs use).
    from ..m68k.glue_quickdraw import _port, _rgn
    port = _port(t)
    if port is not None:
        t.tb.qd._paint_region(port, "Paint", _rgn(t, _arg(cpu, 1)), None)
    return 0


def _paint_round_rect(t, cpu):
    # PaintRoundRect(rect*, ovalWidth, ovalHeight)
    t.tb.shape("Paint", "RoundRect", _rect(t, cpu, 1),
               (_s16(_arg(cpu, 2)), _s16(_arg(cpu, 3))))
    return 0


def _set_outline_preferred(t, cpu):
    from ..m68k.glue_fonts import SetOutlinePreferred
    SetOutlinePreferred(t, _arg(cpu, 1))
    return 0


def _string_width(t, cpu):
    # StringWidth(string*) -> short pixel width
    from ..m68k.glue_quickdraw import StringWidth
    return StringWidth(t, _arg(cpu, 1)) & 0xFFFF


def _get_menu_item_text(t, cpu):
    # GetMenuItemText(menuHandle, item, text*)
    from ..m68k.glue_menus import GetMenuItemText
    GetMenuItemText(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _arg(cpu, 3))
    return 0


def _te_activate(t, cpu):
    from ..m68k.glue_textedit import TEActivate
    TEActivate(t, _arg(cpu, 1))
    return 0


def _te_deactivate(t, cpu):
    from ..m68k.glue_textedit import TEDeactivate
    TEDeactivate(t, _arg(cpu, 1))
    return 0


def _te_idle(t, cpu):
    from ..m68k.glue_textedit import TEIdle
    TEIdle(t, _arg(cpu, 1))
    return 0


def _te_key(t, cpu):
    # TEKey(character, te): the character is the low byte of r3.
    from ..m68k.glue_textedit import TEKey
    TEKey(t, _arg(cpu, 1) & 0xFF, _arg(cpu, 2))
    return 0


def _te_click(t, cpu):
    # TEClick(pt packed in r3, extend in r4, te in r5). The glue's
    # trap entry expects a decoded Point; call its worker directly.
    from ..m68k.glue_textedit import click
    click(t, _arg(cpu, 3), _point_value(cpu, 1), bool(_arg(cpu, 2)))
    return 0


def _te_get_point(t, cpu):
    # TEGetPoint(&pt, offset, te): the guest passes a Point buffer
    # first (r3), the character offset second, the record third —
    # written out as two shorts (v, h) at the buffer.
    from ..m68k.glue_textedit import TEGetPoint
    packed = TEGetPoint(t, _s16(_arg(cpu, 2)), _arg(cpu, 3)) & 0xFFFFFFFF
    out = _arg(cpu, 1)
    if out:
        t.mem.w16(out, (packed >> 16) & 0xFFFF)
        t.mem.w16(out + 2, packed & 0xFFFF)
    return 0


def _get_sys_font(t, cpu):
    # GetSysFont() -> short: font 0 (Chicago, the system font).
    return 0


def _rect_in_rgn(t, cpu):
    # RectInRgn(rect*, rgn) -> Boolean
    from ..m68k.glue_quickdraw import RectInRgn
    return 1 if RectInRgn(t, _arg(cpu, 1), _arg(cpu, 2)) else 0


def _set_empty_rgn(t, cpu):
    from ..m68k.glue_quickdraw import SetEmptyRgn
    SetEmptyRgn(t, _arg(cpu, 1))
    return 0


def _get_picture(t, cpu):
    # GetPicture(picID) -> PicHandle: the 'PICT' resource, loaded.
    return t.tb.GetResource("PICT", _s16(_arg(cpu, 1)))


def _get_new_c_window(t, cpu):
    # GetNewCWindow(windowID, storage, behind) -> CWindowPtr
    from ..m68k.glue_cport import GetNewCWindow
    rec = GetNewCWindow(t, _s16(_arg(cpu, 1)), _arg(cpu, 2), _arg(cpu, 3))
    return _ptr(t, rec)


# --- QuickDraw pen/paint, TextEdit styled text, sound, misc (BSNG's PPC
# host splash and startup call these; each was an unimplemented import
# returning 0, so the splash text never styled and rectangles never
# painted).  All delegate to the 68k glue as the other wrappers do.

def _paint_rect(t, cpu):
    t.tb.PaintRect(_rect(t, cpu, 1))
    return 0


def _invert_rect(t, cpu):
    t.tb.InvertRect(_rect(t, cpu, 1))
    return 0


def _pen_mode(t, cpu):
    from ..m68k.glue_quickdraw import PenMode
    PenMode(t, _s16(_arg(cpu, 1)))
    return 0


def _hide_pen(t, cpu):
    from ..m68k.glue_quickdraw import HidePen
    HidePen(t)
    return 0


def _show_pen(t, cpu):
    from ..m68k.glue_quickdraw import ShowPen
    ShowPen(t)
    return 0


def _rgb_fore_color(t, cpu):
    from ..m68k.glue_color import RGBForeColor
    RGBForeColor(t, _arg(cpu, 1))
    return 0


def _get_f_num(t, cpu):
    # GetFNum(familyName, fontNum*) -> void
    from ..m68k.glue_fonts import GetFNum
    GetFNum(t, _arg(cpu, 1), _arg(cpu, 2))
    return 0


def _get_gworld_device(t, cpu):
    from ..m68k.glue_gworld import GetGWorldDevice
    return GetGWorldDevice(t, _arg(cpu, 1))


def _get_item_cmd(t, cpu):
    from ..m68k.glue_menus import GetItemCmd
    rec = _menu_by_id(t, cpu, 1)
    if rec is not None:
        GetItemCmd(t, rec.handle, _s16(_arg(cpu, 2)), _arg(cpu, 3))
    return 0


def _te_style_new(t, cpu):
    from ..m68k.glue_textedit import TEStyleNew
    return _with_manual_port(t, lambda: TEStyleNew(t, _arg(cpu, 1), _arg(cpu, 2)))


def _te_feature_flag(t, cpu):
    # TEFeatureFlag(feature, action, teHandle) -> previous setting bit
    from ..m68k.glue_textedit import TEFeatureFlag
    return TEFeatureFlag(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)),
                         _arg(cpu, 3)) & 0xFFFF


def _te_dispose(t, cpu):
    from ..m68k.glue_textedit import TEDispose
    TEDispose(t, _arg(cpu, 1))
    return 0


def _te_cal_text(t, cpu):
    from ..m68k.glue_textedit import TECalText
    TECalText(t, _arg(cpu, 1))
    return 0


def _te_set_alignment(t, cpu):
    # TESetAlignment(just, te): short in the low half of r3.
    from ..m68k.glue_textedit import TESetAlignment
    TESetAlignment(t, _s16(_arg(cpu, 1)), _arg(cpu, 2))
    return 0


def _te_style_insert(t, cpu):
    # TEStyleInsert(text, length, styleHandle, te)
    from ..m68k.glue_textedit import TEStyleInsert
    TEStyleInsert(t, _arg(cpu, 1), _s32(_arg(cpu, 2)), _arg(cpu, 3), _arg(cpu, 4))
    return 0


def _te_get_height(t, cpu):
    # TEGetHeight(endLine, startLine, te) -> Fixed (long)
    from ..m68k.glue_textedit import TEGetHeight
    return TEGetHeight(t, _s16(_arg(cpu, 1)), _s16(_arg(cpu, 2)), _arg(cpu, 3)) & 0xFFFFFFFF


def _snd_new_channel(t, cpu):
    # SndNewChannel(channel**, synthType, init, userRoutine UPP) -> OSErr.
    # A PPC-only run has no 68k Machine (Runner.machine is None), so the
    # glue's SoundManager registration cannot run; allocate the channel
    # record the guest expects and report success, silently.
    if getattr(t, "machine", None) is None:
        from ..m68k import sound_manager as sm
        chan_p = _arg(cpu, 1)
        chan = t.mem.r32(chan_p) & t.mem.system.addr_mask if chan_p else 0
        if not chan:
            if not chan_p:
                return 0
            chan = t.process.heap.new_ptr(sm.CHANNEL_SIZE, clear=True)
            if not chan:
                return (-108) & 0xFFFF         # memFullErr
            t.mem.w16(chan + sm.QLENGTH, sm.STD_QLENGTH)
            t.w32(chan_p, chan)
        t.mem.w32(chan + sm.CALLBACK, _arg(cpu, 4))
        return 0
    from ..m68k.glue_sound import SndNewChannel
    return SndNewChannel(t, _arg(cpu, 1), _s16(_arg(cpu, 2)), _s32(_arg(cpu, 3)),
                         _arg(cpu, 4)) & 0xFFFF


def _snd_play(t, cpu):
    # SndPlay(channel, soundHandle, async) -> OSErr. Silent on a
    # PPC-only run (no 68k Machine to play through), as _snd_new_channel.
    if getattr(t, "machine", None) is None:
        return 0
    from ..m68k.glue_sound import SndPlay
    return SndPlay(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3)) & 0xFFFF


def _snd_channel_status(t, cpu):
    # SndChannelStatus(channel, length, status*) -> OSErr: an SCStatus
    # (24 bytes, all zero = idle) when we track no channel.
    if getattr(t, "machine", None) is None:
        if not _arg(cpu, 1):
            return (-205) & 0xFFFF             # badChannel
        status = _arg(cpu, 3)
        if status:
            t.mem.write(status, bytes(min(max(_s32(_arg(cpu, 2)), 0), 24)))
        return 0
    from ..m68k.glue_sound import SndChannelStatus
    return SndChannelStatus(t, _arg(cpu, 1), _s32(_arg(cpu, 2)),
                            _arg(cpu, 3)) & 0xFFFF


def _snd_dispose_channel(t, cpu):
    # SndDisposeChannel(channel**, quietNow) -> OSErr: free the record
    # _snd_new_channel allocated on a PPC-only run and null the handle.
    if getattr(t, "machine", None) is None:
        chan_p = _arg(cpu, 1)
        if not chan_p:
            return (-205) & 0xFFFF             # badChannel
        chan = t.mem.r32(chan_p) & t.mem.system.addr_mask
        if chan:
            try:
                t.process.heap.dispose_ptr(chan)
            except Exception:
                pass
            t.w32(chan_p, 0)
        return 0
    from ..m68k.glue_sound import SndDisposeChannel
    return SndDisposeChannel(t, _arg(cpu, 1), _arg(cpu, 2)) & 0xFFFF


def _use_res_file(t, cpu):
    t.tb.UseResFile(_s16(_arg(cpu, 1)))
    return 0


def _fsp_open_res_file(t, cpu):
    # FSpOpenResFile(spec*, permission) -> short refNum (-1 on error);
    # the PPC FSSpec layout is unpacked by _ppc_spec.
    spec = _arg(cpu, 1)
    if not spec:
        return 0xFFFF
    refnum = t.process.resources.HOpenResFile(
        *_ppc_spec(t, spec), _s16(_arg(cpu, 2)))
    return refnum & 0xFFFF


def _ae_get_param_desc(t, cpu):
    # AEGetParamDesc(event, keyword, desiredType, AEDescPtr) -> OSErr.
    # BSNG's PPC host asks for the direct object of its Open Application
    # event; unwritten, its descriptor stayed zeroed.
    from ..m68k.glue_aevents import AEGetParamDesc
    return AEGetParamDesc(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3),
                          _arg(cpu, 4)) & 0xFFFF


def _ae_get_param_ptr(t, cpu):
    from ..m68k.glue_aevents import AEGetParamPtr
    return AEGetParamPtr(t, _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3), _arg(cpu, 4),
                         _arg(cpu, 5), _s32(_arg(cpu, 6)), _arg(cpu, 7)) & 0xFFFF


# STRuntime (FinderMind's framework): minimal native stand-ins.  The
# runtime object model (windows, controls, lists) is its own; what
# these do here is keep the guest's startup sequence moving while the
# trace shows which calls it actually depends on.
def _runtime_alloc(t, cpu):
    try:
        return _heap(t).new_ptr(256, clear=True)
    except Exception:
        return 0


def _get_mem_fragment(t, cpu):
    """GetMemFragment(memAddr, length, fragName, findFlags, connID,
    mainAddr, errName) -> OSErr.  Prepares a memory-based fragment for
    execution.  macrt already loads fragments directly, so this is a
    no-op success: set *connID and *mainAddr, return fragNoErr."""
    mem = t.mem
    connID_p = _arg(cpu, 5)
    mainAddr_p = _arg(cpu, 6)
    memAddr = _arg(cpu, 1)
    if connID_p:
        mem.w32(connID_p, 1)
    if mainAddr_p:
        mem.w32(mainAddr_p, memAddr & mem.system.addr_mask)
    return 0  # fragNoErr


def _close_connection(t, cpu):
    """CloseConnection(connID) -> OSErr.  Closes a connection to a
    fragment.  macrt doesn't track fragment connections, so this is a
    no-op success."""
    return 0  # fragNoErr


def _get_qd_globals_screen_bits(t, cpu):
    """GetQDGlobalsScreenBits() -> long.  Returns the screen's pixel
    depth (bit depth).  macrt's screen is typically 8-bit (256 colors)."""
    return 8


def _get_window_port_bounds(t, cpu):
    """GetWindowPortBounds(window, rectPtr) -> OSErr.  Gets the port
    bounds of a window.  macrt doesn't have full Carbon window support,
    so return a default 640x480 bounds rect and noErr."""
    rect_ptr = _arg(cpu, 2)
    if rect_ptr:
        mem = t.mem
        mem.w16(rect_ptr, 0)       # top
        mem.w16(rect_ptr + 2, 0)   # left
        mem.w16(rect_ptr + 4, 480) # bottom
        mem.w16(rect_ptr + 6, 640) # right
    return 0  # noErr


def _cf_bundle_get_main_bundle(t, cpu):
    """CFBundleGetMainBundle() -> CFBundleRef.  Returns 0 since macrt
    doesn't implement Core Foundation bundles."""
    return 0


def _new_modal_filter_upp(t, cpu):
    """NewModalFilterUPP(userRoutine UPP) -> ModalFilterUPP.  Creates a
    universal procedure pointer for a modal filter procedure.  macrt
    dispatches directly, so return a dummy non-zero descriptor."""
    return 0x1000


def _new_user_item_upp(t, cpu):
    """NewUserItemUPP(userRoutine UPP) -> UserItemUPP.  Creates a UPP for
    a dialog user item procedure.  Return a dummy non-zero descriptor."""
    return 0x1000


def _get_qd_globals_arrow(t, cpu):
    """GetQDGlobalsArrow() -> CursorHandle.  Returns the arrow cursor.
    macrt doesn't have cursors as handles, so return 0."""
    return 0


def _set_dialog_default_item(t, cpu):
    """SetDialogDefaultItem(theDialog, itemNo) -> void.  Sets the default
    item in a dialog.  No-op."""
    return 0


def _get_param_text(t, cpu):
    """GetParamText(messageNumber, str) -> void.  Gets parameter text from
    a string list.  No-op."""
    return 0


def _get_dialog_window(t, cpu):
    """GetDialogWindow(theDialog) -> WindowPtr.  Returns the window for a
    dialog.  Return 0 since macrt doesn't track dialog windows as
    Carbon-style windows."""
    return 0


# UPP creation routines - return dummy non-zero descriptors since macrt
# dispatches directly without UPP indirection
def _upp_creator(t, cpu):
    return 0x1000


def _more_master_pointers(t, cpu):
    """MoreMasterPointers(count) -> void.  Allocates more master pointers
    for the Memory Manager.  macrt handles this implicitly, so return
    void."""
    return 0


def _make_data_executable(t, cpu):
    """MakeDataExecutable(addr, length) -> OSErr.  Makes data executable
    for self-modifying code.  macrt maps all guest RAM as
    read-write-execute, so this is a no-op success."""
    return 0  # noErr


# ---------------------------------------------------------------------------
# AppearanceLib (Mac OS 8/9 Platinum look and theme assets).  Control
# Manager routines route to the 68k glue; theme / focus / accent routines
# answer sensibly so apps that register as Appearance clients can proceed.
# ---------------------------------------------------------------------------
def _appearance_register(t, cpu):
    """RegisterAppearanceClient() -> OSStatus.  Registration makes an app
    an Appearance client; macrt's drawing already follows the HIG, so
    this is a no-op success (as in ROMAW's classic backend)."""
    return 0  # noErr


def _appearance_unregister(t, cpu):
    """UnregisterAppearanceClient() -> OSStatus.  No-op success."""
    return 0


def _appearance_control(t, cpu, glue_name: str, *args):
    """Call a 68k Control Manager routine, ignoring failures."""
    from ..m68k import glue_controls as gc
    fn = getattr(gc, glue_name, None)
    if fn is None:
        return 0
    try:
        fn(t, *args)
        return 0
    except Exception:
        return 0


def _activate_control(t, cpu):
    # ActivateControl(ControlHandle, Boolean) -> void
    return _appearance_control(t, cpu, "HiliteControl", _arg(cpu, 1),
                               0 if _arg(cpu, 2) else 255)


def _deactivate_control(t, cpu):
    return _appearance_control(t, cpu, "HiliteControl", _arg(cpu, 1), 255)


def _draw_control_in_port(t, cpu):
    # DrawControlInCurrentPort(ControlHandle) -> void
    return _appearance_control(t, cpu, "Draw1Control", _arg(cpu, 1))


def _handle_control_click(t, cpu):
    # HandleControlClick(ControlHandle, Point, short, ControlActionUPP) -> SInt16
    from ..m68k.glue_controls import TrackControl
    try:
        pt = Point(_s16(_arg(cpu, 3) >> 16), _s16(_arg(cpu, 3)))
        return TrackControl(t, _arg(cpu, 1), pt, _arg(cpu, 4)) & 0xFFFF
    except Exception:
        return 0


def _get_control_data(t, cpu):
    # GetControlData(handle, part, tag, size, buffer, outSize) -> OSErr
    return 0


def _set_control_data(t, cpu):
    # SetControlData(handle, part, tag, size, buffer) -> OSErr
    return 0


def _get_control_features(t, cpu):
    # GetControlFeatures(ControlHandle) -> UInt32
    return 0


def _control_bool(t, cpu, value=0):
    # IsControlVisible / IsControlActive -> Boolean
    return value


def _control_root(t, cpu):
    # GetRootControl(WindowPtr, ControlHandle*) -> OSErr; root control
    # of a window.  macrt has no root control; return noErr, nil handle.
    out = _arg(cpu, 2)
    if out:
        t.mem.w32(out, 0)
    return 0


def _embed_control(t, cpu):
    # EmbedControl(ControlHandle, ControlHandle) -> OSErr; no-op.
    return 0


def _create_root_control(t, cpu):
    # CreateRootControl(WindowPtr, ControlHandle*) -> OSErr; no-op.
    out = _arg(cpu, 2)
    if out:
        t.mem.w32(out, 0)
    return 0


def _send_control_message(t, cpu):
    # SendControlMessage(ControlHandle, SInt16, SInt32) -> SInt32
    return 0


def _set_control_visibility(t, cpu):
    # SetControlVisibility(handle, Boolean, Boolean) -> void
    return 0


def _set_keyboard_focus(t, cpu):
    # SetKeyboardFocus(WindowPtr, ControlHandle, FocusPart) -> OSStatus
    return 0


def _appearance_void(t, cpu):
    # Theme drawing / background routines that don't change guest state.
    return 0


def _theme_color(t, cpu):
    # GetThemeTextColor / GetThemeBrushAsColor / GetThemeAccentColors:
    # write a black RGBColor to the output and report noErr.
    out = _arg(cpu, 1)
    if out:
        t.mem.w16(out, 0)       # red
        t.mem.w16(out + 2, 0)   # green
        t.mem.w16(out + 4, 0)   # blue
    return 0


def _theme_bool(t, cpu):
    # IsThemeInColor() -> Boolean; theme drawing uses colors on colour
    # models, so answer for the model.
    return 1 if getattr(t.system.model, "color", False) else 0


def _standard_alert(t, cpu):
    # StandardAlertmessage) -> DialogItemIndex.  Delegate to the 68k
    # StopAlert glue, which draws the alert and waits for a click.
    from ..m68k.glue_dialogs import StopAlert
    try:
        return StopAlert(t, _s16(_arg(cpu, 1)), 0) & 0xFFFF
    except Exception:
        return 0


def _menu_event(t, cpu):
    # MenuEvent(WindowPtr, Point, EventRecord*) -> Boolean
    return 0


def _get_indexed_sub_control(t, cpu):
    # GetIndexedSubControl(ControlHandle, SInt16, ControlHandle*) -> OSErr
    out = _arg(cpu, 3)
    if out:
        t.mem.w32(out, 0)
    return 0


def _handle_control_key(t, cpu):
    # HandleControlKey(ControlHandle, SInt16 keyCode, SInt16 charCode,
    # SInt16 modifiers) -> Boolean.  No-op.
    return 0


# ---------------------------------------------------------------------------
# Appearance Manager theme routines.  These operate on the global
# ThemeManager (macrt.appearance): themes discovered from thme/THEM/pltn
# assets in guest resources.  SetTheme/GetTheme/CopyThemeIdentifier let an
# app select and read the current theme; GetThemeBrush answers a brush
# color; SetAppearance toggles platinum on/off.
# ---------------------------------------------------------------------------
from ..appearance import (ThemeAsset, add_theme_asset, theme_assets,
                          current_theme, set_theme, copy_theme_identifier,
                          get_theme_brush, K_THEME_DATA, K_THEME_PLATINUM,
                          K_THEME_CUSTOM, K_THEME_SOUNDTRACK)


def _theme_set_theme(t, cpu):
    # SetTheme(themeHandle) -> OSStatus: themeHandle is a handle to a
    # ThemeRecord.  macrt stores themes by (rtype, rid); accept a dummy
    # non-zero handle and select the first registered theme.
    if theme_assets():
        set_theme(theme_assets()[0])
        return 0
    return -1  # paramErr: no themes registered


def _theme_get_theme(t, cpu):
    # GetTheme(themeHandle*) -> OSStatus: write the current theme handle
    # out.  Return 0 (nil handle) when none selected.
    out = _arg(cpu, 1)
    cur = current_theme()
    if out and cur is not None:
        t.mem.w32(out, 0x1000)  # dummy non-zero theme handle
    return 0


def _theme_copy_theme_identifier(t, cpu):
    # CopyThemeIdentifier(identifierPtr) -> OSStatus: write a Pascal string
    # naming the current theme.
    out = _arg(cpu, 1)
    ident = copy_theme_identifier() or "Platinum"
    data = ident.encode("mac_roman", "replace")
    if out:
        t.mem.w8(out, min(len(data), 255))
        t.mem.write(out + 1, data)
    return 0


def _theme_get_theme_brush(t, cpu):
    # GetThemeBrush(brush, color*) -> OSStatus: write an RGBColor (6 bytes:
    # red, green, blue as big-endian shorts) to color.
    brush = _arg(cpu, 1)
    out = _arg(cpu, 2)
    value = get_theme_brush(brush)
    if out:
        t.mem.w16(out, (value >> 16) & 0xFFFF)   # red
        t.mem.w16(out + 2, (value >> 8) & 0xFFFF)  # green
        t.mem.w16(out + 4, value & 0xFFFF)       # blue
    return 0


def _theme_set_appearance(t, cpu):
    # SetAppearance(appearance) -> OSStatus: platinum on/off.  No-op.
    return 0


def _theme_apply_background(t, cpu):
    # ApplyThemeBackground(rgn, brush) -> OSStatus: fill the region's
    # bounding box with the theme brush's color on the current port.
    from ..toolbox.controls import Painter
    from ..toolbox.types import Rect
    from ..toolbox.qdraw import rect_path
    rgn_handle = _arg(cpu, 1)
    brush = _arg(cpu, 2)
    port = t.tb.GetPort()
    if port is None or rgn_handle == 0:
        return 0
    try:
        rgn_ptr = t.mem.r32(rgn_handle)
        if rgn_ptr == 0:
            return 0
        # Region record: rgnSize (2 bytes), rgnBBox Rect (top,left,bottom,right)
        top = t.mem.r16s(rgn_ptr + 2)
        left = t.mem.r16s(rgn_ptr + 4)
        bottom = t.mem.r16s(rgn_ptr + 6)
        right = t.mem.r16s(rgn_ptr + 8)
        rgb = get_theme_brush(brush)
        color = ((rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF)
        r = Rect(top, left, bottom, right)
        p = Painter(t.tb.qd, port)
        p.fill_color(rect_path(r), color)
    except Exception:
        pass
    return 0


def _theme_draw_focus_rect(t, cpu):
    # DrawThemeFocusRect(r, drawFocus) -> OSStatus: draw a focus rectangle
    # around the given rect.
    from ..toolbox.controls import Painter
    from ..toolbox.types import Rect
    from ..toolbox.qdraw import rect_path
    r_ptr = _arg(cpu, 1)
    port = t.tb.GetPort()
    if port is None or r_ptr == 0:
        return 0
    try:
        top = t.mem.r16s(r_ptr)
        left = t.mem.r16s(r_ptr + 2)
        bottom = t.mem.r16s(r_ptr + 4)
        right = t.mem.r16s(r_ptr + 6)
        r = Rect(top, left, bottom, right)
        p = Painter(t.tb.qd, port)
        p.frame(rect_path(r))
    except Exception:
        pass
    return 0


def _theme_draw_focus_region(t, cpu):
    # DrawThemeFocusRegion(rgn, brush) -> OSStatus: fill the region's
    # bounding box with the theme brush's color (like ApplyThemeBackground).
    return _theme_apply_background(t, cpu)


def _theme_draw_edit_text_frame(t, cpu):
    # DrawThemeEditTextFrame(r, state) -> OSStatus: draw an edit text frame.
    # Minimal: draw a simple frame around the rect.
    from ..toolbox.controls import Painter
    from ..toolbox.types import Rect
    from ..toolbox.qdraw import rect_path
    r_ptr = _arg(cpu, 1)
    port = t.tb.GetPort()
    if port is None or r_ptr == 0:
        return 0
    try:
        top = t.mem.r16s(r_ptr)
        left = t.mem.r16s(r_ptr + 2)
        bottom = t.mem.r16s(r_ptr + 4)
        right = t.mem.r16s(r_ptr + 6)
        r = Rect(top, left, bottom, right)
        p = Painter(t.tb.qd, port)
        p.frame(rect_path(r))
    except Exception:
        pass
    return 0


# ---------------------------------------------------------------------------
# MathLib / SANE.  PowerPC floating-point functions take doubles in FPR1,
# FPR2 and return a double in FPR1 (or an integer in GPR3 for some).
# ---------------------------------------------------------------------------
import math as _math


def _math_unary(name: str):
    """A one-argument math function: FPR1 -> FPR1."""
    fn = getattr(_math, name)
    def handler(t, cpu):
        try:
            cpu.set_f(1, fn(cpu.f(1)))
        except (ValueError, OverflowError, ZeroDivisionError):
            cpu.set_f(1, float("nan"))
        return 0
    return handler


def _math_binary(name: str):
    """A two-argument math function: FPR1, FPR2 -> FPR1."""
    fn = getattr(_math, name)
    def handler(t, cpu):
        try:
            cpu.set_f(1, fn(cpu.f(1), cpu.f(2)))
        except (ValueError, OverflowError, ZeroDivisionError):
            cpu.set_f(1, float("nan"))
        return 0
    return handler


def _math_sqrt(t, cpu):
    try:
        cpu.set_f(1, _math.sqrt(cpu.f(1)))
    except ValueError:
        cpu.set_f(1, 0.0)
    return 0


def _math_pow(t, cpu):
    try:
        cpu.set_f(1, _math.pow(cpu.f(1), cpu.f(2)))
    except (ValueError, OverflowError, ZeroDivisionError):
        cpu.set_f(1, float("nan"))
    return 0


def _math_ldexp(t, cpu):
    # ldexp(x, i): double in FPR1, int in GPR3
    try:
        cpu.set_f(1, _math.ldexp(cpu.f(1), _s32(cpu.r(3))))
    except (OverflowError, ValueError):
        cpu.set_f(1, float("nan"))
    return 0


def _math_frexp(t, cpu):
    # frexp(x, int *exp): double in FPR1, pointer in GPR3
    try:
        m, e = _math.frexp(cpu.f(1))
        cpu.set_f(1, m)
        if cpu.r(3):
            t.mem.w32(cpu.r(3), e & 0xFFFFFFFF)
    except (ValueError, OverflowError):
        cpu.set_f(1, 0.0)
    return 0


def _math_modf(t, cpu):
    # modf(x, double *iptr): double in FPR1, pointer in GPR3
    try:
        frac, ip = _math.modf(cpu.f(1))
        cpu.set_f(1, frac)
        if cpu.r(3):
            t.mem.write(cpu.r(3), struct.pack(">d", ip))
    except (ValueError, OverflowError):
        cpu.set_f(1, 0.0)
    return 0


def _math_pi(t, cpu):
    cpu.set_f(1, _math.pi)
    return 0


def _math_nan(t, cpu):
    cpu.set_f(1, float("nan"))
    return 0


def _math_inf(t, cpu):
    cpu.set_f(1, float("inf"))
    return 0


def _math_fpclassify(t, cpu):
    # __fpclassifyd(double) -> int in GPR3
    x = cpu.f(1)
    if _math.isnan(x):
        cpu.set_r(3, 2)
    elif _math.isinf(x):
        cpu.set_r(3, 1)
    elif x == 0:
        cpu.set_r(3, 0)
    else:
        cpu.set_r(3, 3)
    return 0


def _math_pred(t, cpu, pred):
    cpu.set_r(3, 1 if pred(cpu.f(1)) else 0)
    return 0


def _math_noop(t, cpu):
    # FPU environment / rounding-mode routines: no-op success
    return 0


# ---------------------------------------------------------------------------
# SANE decimal conversions (MathLib).  struct decform {char style, char pad,
# short digits}; struct decimal {char sgn, char pad, short exp,
# {unsigned char length, unsigned char text[36], unsigned char pad} sig}.
# The significand's implied decimal point sits after its first digit, so
# value = (-1)^sgn * 0.d1d2...dn * 10^(exp+1).
# ---------------------------------------------------------------------------
SIGDIGLEN = 36
FLOATDECIMAL, FIXEDDECIMAL = 0, 1


def _cstring(t, addr: int, limit: int = 256) -> bytes:
    out = bytearray()
    for i in range(limit):
        b = t.mem.r8(addr + i)
        if not b:
            break
        out.append(b)
    return bytes(out)


def _write_decimal(t, d: int, value: float, style: int, digits: int) -> None:
    """Format ``value`` into a SANE decimal record at ``d``."""
    sgn = 1 if value < 0 or (value == 0 and struct.pack(">d", value)[0] & 0x80) else 0
    x = abs(value)
    if style == FIXEDDECIMAL:
        s = f"{x:.{min(digits, 40)}f}"
    else:
        s = f"{x:.{min(max(digits, 1), 40)}g}"
    # Normalise to a digit string and an exponent (implied point after d1).
    if "e" in s or "E" in s:
        mant, _, exp_s = s.lower().partition("e")
        e = int(exp_s)
    else:
        mant, e = s, 0
    intpart, dot, fracpart = mant.partition(".")
    if intpart.lstrip("0"):
        digits_s = (intpart + fracpart).lstrip("0")
        exp10 = len(intpart.lstrip("0")) - 1 + e
    else:
        digits_s = fracpart.lstrip("0")
        lead = len(fracpart) - len(digits_s)
        exp10 = -lead - 1 + e
    if not digits_s:
        digits_s, exp10 = "0", 0
    digits_s = digits_s[:SIGDIGLEN]
    t.mem.w8(d, sgn)
    t.mem.w16(d + 2, exp10 & 0xFFFF)
    t.mem.w8(d + 4, len(digits_s))
    t.mem.write(d + 5, digits_s.encode("ascii"))


def _decimal_value(t, d: int) -> float:
    """Decode a SANE decimal record at ``d`` into a float."""
    sgn = t.mem.r8(d)
    exp10 = t.mem.r16s(d + 2)
    n = t.mem.r8(d + 4)
    text = t.mem.read(d + 5, min(n, SIGDIGLEN)).decode("latin-1", "replace")
    if not text:
        return 0.0
    significand = float(text) / (10.0 ** (len(text) - 1))
    value = significand * (10.0 ** exp10)
    return -value if sgn else value


def _math_num2dec(t, cpu):
    # num2dec(const decform *f, double x, decimal *d): f=r3, x=FPR1, d=r4.
    # A floating-point argument uses FPR1 and does not consume a GPR slot.
    f = _arg(cpu, 1)
    style = t.mem.r8(f) if f else FLOATDECIMAL
    digits = t.mem.r16s(f + 2) if f else 6
    _write_decimal(t, _arg(cpu, 2), cpu.f(1), style & 0xFF, digits)
    return 0


def _math_dec2num(t, cpu):
    # dec2num(const decimal *d) -> double in FPR1; d=r3
    cpu.set_f(1, _decimal_value(t, _arg(cpu, 1)))
    return 0


def _math_dec2str(t, cpu):
    # dec2str(const decform *f, const decimal *d, char *s): r3,r4,r5
    f, d, s = _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3)
    style = t.mem.r8(f) if f else FLOATDECIMAL
    digits = t.mem.r16s(f + 2) if f else 6
    value = _decimal_value(t, d)
    if (style & 0xFF) == FIXEDDECIMAL:
        out = f"{value:.{min(digits, 40)}f}"
    else:
        out = f"{value:.{min(max(digits, 1), 40)}g}"
    t.mem.write(s, out.encode("ascii") + b"\0")
    return 0


def _math_str2dec(t, cpu):
    # str2dec(const char *s, short *ix, decimal *d, short *valid): r3-r6
    s, ix, d, valid = (_arg(cpu, n) for n in range(1, 5))
    raw = _cstring(t, s).decode("latin-1", "replace")
    import re
    m = re.match(r"\s*([+-]?)(\d*\.?\d*)([eE][+-]?\d+)?", raw)
    consumed = m.end() if m and m.group(2) else 0
    num_s = (m.group(2) or "0") if m else "0"
    if m and m.group(3):
        num_s += m.group(3).replace("D", "e").replace("d", "e")
    try:
        value = float(num_s)
    except ValueError:
        value = 0.0
    if m and m.group(1) == "-":
        value = -value
    _write_decimal(t, d, value, FLOATDECIMAL, SIGDIGLEN)
    if ix:
        t.mem.w16(ix, consumed & 0xFFFF)
    if valid:
        t.mem.w16(valid, 0 if consumed else 1)  # 0 = valid
    return 0


# ---------------------------------------------------------------------------
# StdCLib: the classic Mac stdio/string/heap library.  Arguments are in
# r3, r4, ... and results in r3; guest memory is addressed through t.mem.
# ---------------------------------------------------------------------------
def _c_str(t, addr, limit=4096):
    return _cstring(t, addr, limit)


def _c_strlen(t, addr, limit=4096):
    n = 0
    while n < limit and t.mem.r8(addr + n):
        n += 1
    return n


def _clib_strlen(t, cpu):
    return _c_strlen(t, _arg(cpu, 1))


def _clib_memset(t, cpu):
    dst, c, n = _arg(cpu, 1), _arg(cpu, 2) & 0xFF, _arg(cpu, 3)
    data = bytes([c]) * min(n, 1 << 20)
    t.mem.write(dst, data)
    return dst


def _clib_memcpy(t, cpu):
    dst, src, n = _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3)
    t.mem.write(dst, t.mem.read(src, min(n, 1 << 20)))
    return dst


def _clib_memmove(t, cpu):
    return _clib_memcpy(t, cpu)


def _clib_memcmp(t, cpu):
    a, b, n = _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3)
    ba = t.mem.read(a, min(n, 1 << 20))
    bb = t.mem.read(b, min(n, 1 << 20))
    for x, y in zip(ba, bb):
        if x != y:
            return (x - y) & 0xFFFFFFFF
    return 0


def _clib_strcpy(t, cpu):
    dst, src = _arg(cpu, 1), _arg(cpu, 2)
    data = _c_str(t, src) + b"\0"
    t.mem.write(dst, data)
    return dst


def _clib_strncpy(t, cpu):
    dst, src, n = _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3)
    data = _c_str(t, src, n)
    data = (data + b"\0" * n)[:n]
    t.mem.write(dst, data)
    return dst


def _clib_strcat(t, cpu):
    dst, src = _arg(cpu, 1), _arg(cpu, 2)
    at = _c_strlen(t, dst)
    t.mem.write(dst + at, _c_str(t, src) + b"\0")
    return dst


def _clib_strcmp(t, cpu):
    a = _c_str(t, _arg(cpu, 1))
    b = _c_str(t, _arg(cpu, 2))
    return (a > b) - (a < b) & 0xFFFFFFFF


def _clib_strncmp(t, cpu):
    n = _arg(cpu, 3)
    a = _c_str(t, _arg(cpu, 1), n)
    b = _c_str(t, _arg(cpu, 2), n)
    return ((a > b) - (a < b)) & 0xFFFFFFFF


def _clib_strstr(t, cpu):
    hay = _c_str(t, _arg(cpu, 1))
    needle = _c_str(t, _arg(cpu, 2))
    i = hay.find(needle)
    return _arg(cpu, 1) + i if i >= 0 else 0


def _clib_malloc(t, cpu):
    return _heap(t).new_ptr(_arg(cpu, 1) & 0xFFFFFFFF, clear=True)


def _clib_free(t, cpu):
    try:
        _heap(t).dispose_ptr(_arg(cpu, 1))
    except Exception:
        pass
    return 0


_clib_seed = 1


def _clib_srand(t, cpu):
    global _clib_seed
    _clib_seed = _arg(cpu, 1) or 1
    return 0


def _clib_rand(t, cpu):
    global _clib_seed
    # Park-Miller minimal standard generator
    _clib_seed = (_clib_seed * 16807) % 0x7FFFFFFF
    return _clib_seed & 0x7FFFFFFF


def _clib_abs(t, cpu):
    v = _s32(_arg(cpu, 1))
    return abs(v) & 0xFFFFFFFF


def _clib_labs(t, cpu):
    return _clib_abs(t, cpu)


def _clib_atoi(t, cpu):
    import re
    s = _c_str(t, _arg(cpu, 1)).decode("latin-1", "replace").lstrip()
    m = re.match(r"[+-]?\d+", s)
    return int(m.group()) & 0xFFFFFFFF if m else 0


def _clib_strtol(t, cpu):
    import re
    s_addr, endptr, base = _arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3)
    s = _c_str(t, s_addr).decode("latin-1", "replace").lstrip()
    base = base or 10
    m = re.match(r"[+-]?[0-9a-zA-Z]+", s)
    if m:
        try:
            value = int(m.group(), base)
            if endptr:
                t.mem.w32(endptr, s_addr + len(s) - len(s.lstrip()) + m.end())
            return value & 0xFFFFFFFF
        except ValueError:
            pass
    if endptr:
        t.mem.w32(endptr, s_addr)
    return 0


def _clib_ctype(t, cpu, upper):
    c = _arg(cpu, 1) & 0xFF
    if upper and 0x61 <= c <= 0x7A:
        return c - 0x20
    if not upper and 0x41 <= c <= 0x5A:
        return c + 0x20
    return c


def _clib_getenv(t, cpu):
    # No host environment in the guest: always NULL.
    return 0


def _clib_qsort(t, cpu):
    # Sorting guest memory through a guest callback is out of scope;
    # leave the array untouched.
    return 0


def _clib_atexit(t, cpu):
    return 0


def _clib_exit(t, cpu):
    # Ask the runner to end this process.
    runner = getattr(t, "runner", None)
    if runner is not None and hasattr(runner, "exit_process"):
        try:
            runner.exit_process(getattr(t, "process", None))
        except Exception:
            pass
    return 0


def _clib_printf(t, fmt, args):
    """Minimal printf: %d %u %x %X %s %c %f %g %p %%."""
    import re
    out = []
    i = 0
    ai = 0
    while i < len(fmt):
        if fmt[i] != "%":
            out.append(fmt[i]); i += 1; continue
        m = re.match(r"%([-+ #0]*)(\d*)(?:\.(\d*))?([diuxXscfgp%])", fmt[i:])
        if not m:
            out.append(fmt[i]); i += 1; continue
        flags, width, prec, conv = m.groups()
        i += m.end()
        if conv == "%":
            out.append("%"); continue
        arg = args[ai] if ai < len(args) else 0
        ai += 1
        if conv in ("d", "i"):
            text = str(_s32(arg))
        elif conv == "u":
            text = str(arg & 0xFFFFFFFF)
        elif conv in ("x", "X"):
            text = format(arg & 0xFFFFFFFF, "x" if conv == "x" else "X")
        elif conv == "s":
            text = _c_str(t, arg).decode("latin-1", "replace")
        elif conv == "c":
            text = chr(arg & 0xFF)
        elif conv in ("f", "g"):
            import struct as _st
            f = _st.unpack(">d", _st.pack(">Q", arg))[0] if conv == "f" and arg > 0xFFFFFFFF else float(arg)
            text = f"{f:.{int(prec) if prec else 6}f}" if conv == "f" else f"{f:g}"
        elif conv == "p":
            text = hex(arg)
        else:
            text = ""
        if width:
            w = int(width)
            text = text.rjust(w) if "-" not in flags else text.ljust(w)
        out.append(text)
    return "".join(out)


def _clib_sprintf(t, cpu):
    # sprintf(char *s, const char *fmt, ...) -> int.  Varargs are r4+.
    dst = _arg(cpu, 1)
    fmt = _c_str(t, _arg(cpu, 2)).decode("latin-1", "replace")
    args = [_arg(cpu, n) for n in range(3, 11)]
    out = _clib_printf(t, fmt, args)
    t.mem.write(dst, out.encode("latin-1", "replace") + b"\0")
    return len(out)


def _clib_vsprintf(t, cpu):
    return _clib_sprintf(t, cpu)


def _clib_sscanf(t, cpu):
    # sscanf(const char *s, const char *fmt, ...) -> int (no conversions).
    return 0


def _clib_time(t, cpu):
    import time as _time
    return int(_time.time())


# ---------------------------------------------------------------------------
# Open Transport helpers.  An OTAddress in guest memory is {addr_ptr, len};
# the address it points to is an OTInetAddress (16 bytes).  Helpers read
# it and return an OTInetAddress, or None when it can't be parsed.
# ---------------------------------------------------------------------------
def _ot_address(t, cpu, n: int) -> OTInetAddress | None:
    addr_ptr = _arg(cpu, n)
    if not addr_ptr:
        return None
    try:
        blk = t.mem.read(addr_ptr, 8)
        ptr = (blk[0] << 24) | (blk[1] << 16) | (blk[2] << 8) | blk[3]
        ln = (blk[4] << 24) | (blk[5] << 16) | (blk[6] << 8) | blk[7]
        if ptr:
            data = t.mem.read(ptr, min(ln or 16, 16))
        else:
            data = t.mem.read(addr_ptr + 8, 16)
        return OTInetAddress.unpack(data)
    except Exception:
        return None


def _ot_endpoint(t, cpu) -> OTEndpoint | None:
    ep = t.ot._get_endpoint(_arg(cpu, 1))
    return ep


def _ot_out_ref(t, cpu, handle: int, n: int) -> None:
    out = _arg(cpu, n)
    if out:
        t.mem.w32(out, handle)


def _cstr(t, addr: int, limit: int = 256) -> bytes:
    out = bytearray()
    for i in range(limit):
        b = t.mem.r8(addr + i)
        if not b:
            break
        out.append(b)
    return bytes(out)


HANDLERS = {
    # StdCLib
    "longjmp": _no_op, "exit": _clib_exit, "_BreakPoint": _no_op,
    "__target_for_exit": _no_op, "_IntEnv": _no_op, "__C_phase": _no_op,
    "_exit_status": _no_op, "__NubAt3": _no_op, "__p_CType": _no_op,
    "strlen": _clib_strlen, "memset": _clib_memset, "memcpy": _clib_memcpy,
    "memmove": _clib_memmove, "memcmp": _clib_memcmp,
    "strcpy": _clib_strcpy, "strncpy": _clib_strncpy, "strcat": _clib_strcat,
    "strcmp": _clib_strcmp, "strncmp": _clib_strncmp, "strstr": _clib_strstr,
    "malloc": _clib_malloc, "free": _clib_free,
    "rand": _clib_rand, "srand": _clib_srand,
    "abs": _clib_abs, "labs": _clib_labs, "atoi": _clib_atoi,
    "strtol": _clib_strtol, "getenv": _clib_getenv, "qsort": _clib_qsort,
    "toupper": lambda t, c: _clib_ctype(t, c, True),
    "tolower": lambda t, c: _clib_ctype(t, c, False),
    "atexit": _clib_atexit, "sprintf": _clib_sprintf,
    "vsprintf": _clib_vsprintf, "sscanf": _clib_sscanf,
    "time": _clib_time, "setbuf": _no_op, "strftime": _no_op,
    "localtime": _no_op, "mktime": _no_op, "fopen": _no_op,
    "fgets": _no_op, "fscanf": _clib_sscanf, "fprintf": _no_op,
    "fgetpos": _no_op, "fsetpos": _no_op, "fclose": _no_op,
    "TrapAvailable": _no_op,
    # MathLib / SANE
    "num2dec": _math_num2dec, "dec2num": _math_dec2num,
    "dec2str": _math_dec2str, "str2dec": _math_str2dec,
    "dec2d": _math_dec2num, "dec2f": _math_dec2num,
    "dec2s": lambda t, c: (c.set_r(3, int(_decimal_value(t, _arg(c, 1))) & 0xFFFF), 0)[1],
    "dec2l": lambda t, c: (c.set_r(3, int(_decimal_value(t, _arg(c, 1))) & 0xFFFFFFFF), 0)[1],
    "sqrt": _math_sqrt, "pow": _math_pow,
    "sin": _math_unary("sin"), "cos": _math_unary("cos"),
    "tan": _math_unary("tan"), "asin": _math_unary("asin"),
    "acos": _math_unary("acos"), "atan": _math_unary("atan"),
    "sinh": _math_unary("sinh"), "cosh": _math_unary("cosh"),
    "tanh": _math_unary("tanh"),
    "exp": _math_unary("exp"), "log": _math_unary("log"),
    "log10": _math_unary("log10"), "log2": _math_unary("log2"),
    "exp2": _math_unary("exp2"), "expm1": _math_unary("expm1"),
    "log1p": _math_unary("log1p"),
    "floor": _math_unary("floor"), "ceil": _math_unary("ceil"),
    "trunc": _math_unary("trunc"), "fabs": _math_unary("fabs"),
    "rint": lambda t, c: (c.set_f(1, float(_math.rint(c.f(1)))), 0)[1],
    "round": lambda t, c: (c.set_f(1, float(_math.floor(c.f(1) + 0.5))), 0)[1],
    "atan2": _math_binary("atan2"), "fmod": _math_binary("fmod"),
    "remainder": _math_binary("remainder"),
    "ldexp": _math_ldexp, "frexp": _math_frexp, "modf": _math_modf,
    "pi": _math_pi, "nan": _math_nan, "__inf": _math_inf,
    "__fpclassifyd": _math_fpclassify,
    "__isfinited": lambda t, c: _math_pred(t, c, lambda x: not (_math.isnan(x) or _math.isinf(x))),
    "__isnand": lambda t, c: _math_pred(t, c, _math.isnan),
    "__isnan": lambda t, c: _math_pred(t, c, _math.isnan),
    "__signbitd": lambda t, c: _math_pred(t, c, lambda x: _math.copysign(1.0, x) < 0),
    "copysign": _math_binary("copysign"),
    "fmax": lambda t, c: (c.set_f(1, max(c.f(1), c.f(2))), 0)[1],
    "fmin": lambda t, c: (c.set_f(1, min(c.f(1), c.f(2))), 0)[1],
    "scalb": _math_ldexp,
    "logb": lambda t, c: (c.set_f(1, float(_math.floor(_math.log2(abs(c.f(1)))))), 0)[1],
    "compound": lambda t, c: (c.set_f(1, c.f(1) * c.f(2)), 0)[1],
    "rinttol": lambda t, c: (c.set_r(3, int(_math.rint(c.f(1))) & 0xFFFFFFFF), 0)[1],
    "roundtol": lambda t, c: (c.set_r(3, int(_math.floor(c.f(1) + 0.5)) & 0xFFFFFFFF), 0)[1],
    "remquo": _math_noop, "annuity": _math_noop, "randomx": _math_noop,
    "fesetround": _math_noop, "fegetround": _math_noop,
    "fetestexcept": _math_noop, "feclearexcept": _math_noop,
    "dtox80": _math_noop, "x80told": _math_noop, "ldtox80": _math_noop,
    "x80tod": _math_noop,
    # AppearanceLib (Mac OS 8/9 Platinum look and theme assets)
    "RegisterAppearanceClient": _appearance_register,
    "UnregisterAppearanceClient": _appearance_unregister,
    "ActivateControl": _activate_control,
    "DeactivateControl": _deactivate_control,
    "DrawControlInCurrentPort": _draw_control_in_port,
    "HandleControlClick": _handle_control_click,
    "GetControlData": _get_control_data,
    "SetControlData": _set_control_data,
    "GetControlFeatures": _get_control_features,
    "IsControlVisible": lambda t, c: _control_bool(t, c, 1),
    "IsControlActive": lambda t, c: _control_bool(t, c, 0),
    "GetRootControl": _control_root,
    "CreateRootControl": _create_root_control,
    "EmbedControl": _embed_control,
    "SendControlMessage": _send_control_message,
    "SetControlVisibility": _set_control_visibility,
    "SetKeyboardFocus": _set_keyboard_focus,
    "GetIndexedSubControl": _get_indexed_sub_control,
    "DrawThemeEditTextFrame": _theme_draw_edit_text_frame,
    "DrawThemeFocusRegion": _theme_draw_focus_region,
    "DrawThemeFocusRect": _theme_draw_focus_rect,
    "ApplyThemeBackground": _theme_apply_background,
    "SetThemeBackground": _appearance_void,
    "GetThemeBrushAsColor": _theme_color,
    "GetThemeTextColor": _theme_color,
    "GetThemeAccentColors": _theme_color,
    "IsThemeInColor": _theme_bool,
    "StandardAlert": _standard_alert,
    "MenuEvent": _menu_event,
    "SetControlFontStyle": _appearance_void,
    "HandleControlKey": _handle_control_key,
    "SetTheme": _theme_set_theme,
    "GetTheme": _theme_get_theme,
    "CopyThemeIdentifier": _theme_copy_theme_identifier,
    "GetThemeBrush": _theme_get_theme_brush,
    "SetAppearance": _theme_set_appearance,
    # CarbonLib / CFM fragment loading
    "GetMemFragment": _get_mem_fragment, "CloseConnection": _close_connection,
    "MoreMasterPointers": _more_master_pointers,
    "MakeDataExecutable": _make_data_executable,
    "NewModalFilterUPP": _new_modal_filter_upp,
    "NewUserItemUPP": _new_user_item_upp,
    "GetQDGlobalsScreenBits": _get_qd_globals_screen_bits,
    "GetQDGlobalsArrow": _get_qd_globals_arrow,
    "GetWindowPortBounds": _get_window_port_bounds,
    "SetDialogDefaultItem": _set_dialog_default_item,
    "GetParamText": _get_param_text,
    "GetDialogWindow": _get_dialog_window,
    "CFBundleGetMainBundle": _cf_bundle_get_main_bundle,
    # Font Manager
    "FMGetNextFontFamily": _no_op,
    "FMGetFontFamilyName": _no_op,
    # UPP creation routines (CarbonLib)
    "UCCreateTextBreakLocator": _upp_creator,
    "NewThreadEntryUPP": _upp_creator,
    "NewThreadSwitchUPP": _upp_creator,
    "NewIOCompletionUPP": _upp_creator,
    "NewTimerUPP": _upp_creator,
    "NewGrowZoneUPP": _upp_creator,
    # Thread Manager routines
    "GetCurrentThread": _no_op,
    "SetThreadSwitcher": _no_op,
    "Enqueue": _no_op,
    "NewThread": _no_op,
    "ThreadBeginCritical": _no_op,
    "SetThreadStateEndCritical": _no_op,
    "YieldToThread": _no_op,
    "ThreadEndCritical": _no_op,
    # Queue Manager
    "Dequeue": _no_op,
    # QuickDraw / Window / Menu / Dialog / TextEdit initialization
    "InitGraf": _init_graf, "InitFonts": _no_op, "InitWindows": _no_op,
    "InitMenus": _no_op, "InitDialogs": _no_op, "InitTE": _no_op,
    "InitCursor": _no_op, "CQDInit": _no_op, "QDInit": _no_op,
    # Events, mouse, timing
    "TickCount": _tick_count, "GetNextEvent": _get_next_event,
    "WaitNextEvent": _wait_next_event, "EventAvail": _event_avail,
    "FlushEvents": lambda t, c: (t.tb.FlushEvents(_arg(c, 1) & 0xFFFF,
                                                   _arg(c, 2) & 0xFFFF), 0)[1],
    "GetMouse": _get_mouse,
    "Button": lambda t, c: 1 if t.tb.Button() else 0,
    "StillDown": lambda t, c: 1 if t.tb.StillDown() else 0,
    "WaitMouseUp": lambda t, c: 1 if t.tb.WaitMouseUp() else 0,
    "Delay": _delay,
    # Windows
    "NewWindow": _new_window, "GetNewWindow": _get_new_window,
    "CloseWindow": lambda t, c: _window_call(t, c, "CloseWindow"),
    "DisposeWindow": lambda t, c: _window_call(t, c, "DisposeWindow"),
    "ShowWindow": lambda t, c: _window_call(t, c, "ShowWindow"),
    "HideWindow": lambda t, c: _window_call(t, c, "HideWindow"),
    "SelectWindow": lambda t, c: _window_call(t, c, "SelectWindow"),
    "BringToFront": lambda t, c: _window_call(t, c, "BringToFront"),
    "FrontWindow": _front_window, "FindWindow": _find_window,
    "BeginUpdate": lambda t, c: _window_call(t, c, "BeginUpdate"),
    "EndUpdate": lambda t, c: _window_call(t, c, "EndUpdate"),
    "SetWTitle": _set_w_title, "GetWTitle": _get_w_title,
    "SetWRefCon": _set_w_refcon, "GetWRefCon": _get_w_refcon,
    "MoveWindow": _move_window, "SizeWindow": _size_window,
    "ZoomWindow": _zoom_window,
    # Menus
    "NewMenu": _new_menu, "GetMenu": _get_menu, "InsertMenu": _insert_menu,
    "GetMHandle": _get_m_handle,
    "MenuSelect": _menu_select, "MenuKey": _menu_key,
    "SetItem": lambda t, c: _menu_item_string(t, c, True),
    "GetItem": lambda t, c: _menu_item_string(t, c, False),
    "CountMItems": _count_m_items,
    "DrawMenuBar": lambda t, c: (t.tb.DrawMenuBar(), 0)[1],
    "ClearMenuBar": lambda t, c: (t.tb.ClearMenuBar(), 0)[1],
    "HiliteMenu": lambda t, c: (t.tb.HiliteMenu(_s16(_arg(c, 1))), 0)[1],
    "DeleteMenu": lambda t, c: (t.tb.DeleteMenu(_s16(_arg(c, 1))), 0)[1],
    "EnableItem": lambda t, c: _menu_item_flag(t, c, True),
    "DisableItem": lambda t, c: _menu_item_flag(t, c, False),
    "CheckItem": lambda t, c: _menu_item_checked(t, c),
    "SetItemMark": lambda t, c: _menu_item_mark(t, c),
    # Memory manager
    "NewHandle": _new_handle, "NewPtr": _new_ptr,
    "DisposeHandle": _dispose_handle, "DisposePtr": _dispose_ptr,
    "GetHandleSize": _get_handle_size, "GetPtrSize": _get_ptr_size,
    "SetHandleSize": _set_handle_size, "SetPtrSize": _set_ptr_size,
    "HandTo": _hand_to, "HandToHand": _hand_to_hand, "MemError": _mem_error,
    "PtrAndHand": _ptr_and_hand, "PtrToHand": _ptr_to_hand,
    "GetDCtlEntry": _get_dctl_entry, "DrvrInstall": _drvr_install,
    "NewEmptyHandle": lambda t, c: _heap(t).new_empty_handle(),
    "HLock": _no_op, "HUnlock": _no_op, "HPurge": _no_op, "HNoPurge": _no_op,
    "MoveHHi": _no_op, "EmptyHandle": _no_op,
    # Resources
    "GetResource": _get_resource, "Get1Resource": _get_resource,
    "GetNamedResource": _get_named_resource,
    "Get1NamedResource": _get_named_resource,
    "ReleaseResource": _release_resource, "LoadResource": _load_resource,
    "SizeResource": _size_resource, "GetString": _get_string,
    "GetIndString": _get_ind_string, "CountResources": _count_resources,
    "Count1Resources": _count_resources, "GetIndResource": _get_ind_resource,
    "Get1IndResource": _get_ind_resource, "GetResInfo": _get_res_info,
    "DetachResource": _no_op, "SetResLoad": _no_op, "UpdateResFile": _no_op,
    # Misc OS / toolbox
    "ExitToShell": _exit_to_shell, "SysBeep": _sys_beep, "Gestalt": _gestalt,
    "GetResourceInfo": _no_op,
    "TEInit": _no_op, "__setjmp": _no_op,
    "GetApplLimit": _get_appl_limit, "SetApplLimit": _set_appl_limit,
    "LMGetApplLimit": _get_appl_limit, "LMSetApplLimit": _set_appl_limit,
    "LMGetCurStackBase": _lm_get_cur_stack_base,
    "MaxApplZone": _max_appl_zone, "MoreMasters": _no_op,
    "GetZone": _get_zone, "InfoScrap": _info_scrap, "LoadScrap": _no_op,
    "GetCursor": _get_cursor, "SetCursor": _no_op,
    "SysEnvirons": _sys_environs,
    "GetScriptManagerVariable": _no_op, "SetScriptManagerVariable": _no_op,
    "DebugStr": _debug_str, "GetMainDevice": _get_main_device,
    "GetDateTime": _get_date_time,
    "GetTrapAddress": _get_trap_address, "NGetTrapAddress": _get_trap_address,
    "DrawString": _draw_string, "SetPt": _set_pt, "GetKeys": _get_keys,
    "GetPort": _get_port, "SetPort": _set_port,
    "ObscureCursor": _obscure_cursor, "DrawDialog": _draw_dialog,
    "PtInRect": _pt_in_rect, "PBGetFCBInfoSync": _pb_get_fcb_info_sync,
    "DILoad": _no_op, "GetTime": _get_date_time,
    "LMGetMBarHeight": _lm_get_mbar_height, "GetMBarHeight": _lm_get_mbar_height,
    "CountDITL": _count_ditl, "BitAnd": _bit_and, "BitShift": _bit_shift,
    "EmptyRect": _empty_rect, "EqualRect": _equal_rect,
    "GetWMgrPort": _get_wmgr_port, "GetCWMgrPort": _get_cwmgr_port,
    "LMGetROM85": _lm_get_rom85, "LMSetROM85": _lm_set_rom85,
    "SetWinColor": _set_win_color, "HasDepth": _has_depth,
    "GetCurrentProcess": _get_current_process,
    "PBOpenWDSync": _pb_open_wd,
    "FSOpen": _fs_open, "FSRead": _fs_read, "FSClose": _fs_close,
    "FSMakeFSSpec": _fs_make_fsspec, "ResolveAliasFile": _resolve_alias_file,
    "FSpCreate": _fsp_create, "FSpOpenDF": _fsp_open_df,
    "FSpOpenRF": _fsp_open_rf, "FSpGetFInfo": _fsp_get_finfo,
    "FSpSetFInfo": _fsp_set_finfo,
    "GetEOF": _get_eof, "SetFPos": _set_fpos, "FSWrite": _fs_write,
    "PBGetCatInfoSync": _pb_get_cat_info, "PBGetCatInfoAsync": _pb_get_cat_info,
    "PBSetCatInfoSync": _pb_set_cat_info, "PBSetCatInfoAsync": _pb_set_cat_info,
    "PBGetFInfoSync": lambda t, c: _pb_get_finfo(t, c, False),
    "PBHGetFInfoSync": lambda t, c: _pb_get_finfo(t, c, True),
    "PBGetVInfoSync": lambda t, c: _pb_get_vinfo(t, c, False),
    "PBHGetVInfoSync": lambda t, c: _pb_get_vinfo(t, c, True),
    "GetVol": _get_vol, "HGetVol": _h_get_vol, "GetVRefNum": _get_vref_num,
    "LMGetMBarHeight": _lm_get_mbar_height, "LMGetSysMap": _lm_get_sys_map,
    "LMGetTopMap": _lm_get_top_map, "LMGetCurMap": _lm_get_cur_map,
    "SetRect": _set_rect, "InsetRect": _inset_rect, "BlockMove": _block_move,
    "BitTst": _bit_tst, "BitSet": _bit_set,
    "NewHandleClear": _new_handle_clear, "NewPtrClear": _new_ptr_clear,
    "FreeMem": _free_mem, "MaxBlock": _max_block, "CompactMem": _compact_mem,
    "PurgeMem": _purge_mem, "PurgeSpace": _purge_space, "ReserveMem": _reserve_mem,
    "SndSoundManagerVersion": _snd_sound_manager_version,
    "HMGetBalloons": _no_op, "AEInstallCoercionHandler": _no_op,
    "NewCWindow": _new_c_window,
    "AppendResMenu": _append_res_menu, "TENew": _te_new,
    "LMGetTEScrpHandle": _lm_get_te_scrp_handle,
    "LMSetTEScrpLength": _lm_set_te_scrp_length,
    "TEPaste": _te_paste, "TEUpdate": _te_update,
    "TextFont": _text_font, "TextFace": _text_face, "TextSize": _text_size,
    "GetFontInfo": _get_font_info, "EmptyRgn": _empty_rgn,
    "InvalRect": _inval_rect,
    "NewPalette": _new_palette, "SetPalette": _no_op, "GetScrap": _get_scrap,
    "LMGetCurApName": _lm_get_cur_ap_name, "RecoverHandle": _recover_handle,
    "GetGWorldPixMap": _get_gworld_pixmap,
    "BlockMoveData": _block_move_data, "c2pstr": _c2pstr,
    "ClipRect": _clip_rect, "CopyRgn": _copy_rgn, "DrawControls": _draw_controls,
    "EraseRect": _erase_rect, "GetControlValue": _get_control_value,
    "GetCTSeed": _get_ct_seed, "GetGWorld": _get_gworld,
    "GetPixBaseAddr": _get_pix_base_addr, "HideControl": _hide_control,
    "HiliteControl": _hilite_control, "HideDialogItem": _hide_dialog_item,
    "LMGetMemErr": _lm_get_mem_err, "LMGetWindowList": _lm_get_window_list,
    "LockPixels": _lock_pixels, "NewControl": _new_control,
    "OffsetRect": _offset_rect, "SectRect": _sect_rect,
    "SetControlTitle": _set_control_title, "LocalToGlobal": _local_to_global,
    "OpenCPort": _open_cport, "ForeColor": _fore_color,
    "BackColor": _back_color, "DrawPicture": _draw_picture,
    "SetGWorld": _set_gworld, "SetOrigin": _set_origin,
    "ValidRect": _valid_rect, "UnlockPixels": _unlock_pixels,
    "StackSpace": _stack_space, "StdBits": _std_bits, "ShowHide": _no_op,
    "GetGDevice": _get_gdevice, "SetGDevice": _set_gdevice,
    "NewPixMap": _new_pixmap, "DisposePixMap": _dispose_pixmap,
    "CopyPixMap": _copy_pixmap, "GetCTable": _get_ctable,
    "CopyBits": _copy_bits, "Microseconds": _microseconds,
    "Random": _random,
    "GetNewCWindow": _get_new_c_window, "GetPicture": _get_picture,
    "StringToNum": _string_to_num, "NumToString": _num_to_string,
    "PutScrap": _put_scrap, "ZeroScrap": _zero_scrap, "MoveTo": _move_to,
    "LineTo": _line_to, "DisposeRgn": _dispose_rgn, "GetCIcon": _get_cicon,
    "GetForeColor": _get_fore_color, "GetBackColor": _get_back_color,
    "RGBBackColor": _rgb_back_color, "HiliteWindow": _hilite_window,
    "PaintBehind": _paint_behind, "CalcVisBehind": _calc_vis_behind,
    "GetNewMBar": _get_new_mbar, "SetMenuBar": _set_menu_bar,
    "Munger": _munger, "GetToolTrapAddress": _get_tool_trap_address,
    "RectRgn": _rect_rgn, "SectRgn": _sect_rgn, "GetPenState": _get_pen_state,
    "FrameRect": _frame_rect, "GetClip": _get_clip,
    "RectInRgn": _rect_in_rgn, "SetEmptyRgn": _set_empty_rgn,
    "TextMode": _text_mode, "GlobalToLocal": _global_to_local,
    "SetClip": _set_clip, "SetPenState": _set_pen_state,
    "DrawText": _draw_text, "TextWidth": _text_width,
    "VisibleLength": _visible_length, "Long2Fix": _long2fix,
    "GetSysDirection": _get_sys_direction, "SecondsToDate": _seconds_to_date,
    "CloseResFile": _close_res_file,
    "SetControlValue": _set_control_value,
    "SetControlMinimum": _set_control_minimum,
    "SetControlMaximum": _set_control_maximum,
    "SetControlAction": _set_control_action,
    "OffsetRgn": _offset_rgn, "DiffRgn": _diff_rgn,
    "FMSwapFont": _fm_swap_font, "TESetSelect": _te_set_select,
    "TESetText": _te_set_text_ppc, "DrawGrowIcon": _draw_grow_icon,
    "TruncString": _trunc_string, "LMGetHiliteMode": _lm_get_hilite_mode,
    "LMSetHiliteMode": _lm_set_hilite_mode, "PaintRgn": _paint_rgn,
    "LMGetDAStrings": _lm_get_da_strings, "LMGetCurApRefNum": _lm_get_cur_ap_ref_num,
    "LMSetCurActivate": _lm_set_cur_activate, "IUMagPString": _iumag_pstring,
    "BackPat": _back_pat, "GetMaxDevice": _get_max_device,
    # QuickDraw / Window / Menu / Dialog / TextEdit initialization
    "InitGraf": _init_graf, "InitFonts": _no_op, "InitWindows": _no_op,
    "InitMenus": _no_op, "InitDialogs": _no_op, "InitTE": _no_op,
    "InitCursor": _no_op, "CQDInit": _no_op, "QDInit": _no_op,
    # Events, mouse, timing
    "TickCount": _tick_count, "GetNextEvent": _get_next_event,
    "WaitNextEvent": _wait_next_event, "EventAvail": _event_avail,
    "FlushEvents": lambda t, c: (t.tb.FlushEvents(_arg(c, 1) & 0xFFFF,
                                                  _arg(c, 2) & 0xFFFF), 0)[1],
    "GetMouse": _get_mouse,
    "Button": lambda t, c: 1 if t.tb.Button() else 0,
    "StillDown": lambda t, c: 1 if t.tb.StillDown() else 0,
    "WaitMouseUp": lambda t, c: 1 if t.tb.WaitMouseUp() else 0,
    "Delay": _delay,
    # Windows
    "NewWindow": _new_window, "GetNewWindow": _get_new_window,
    "CloseWindow": lambda t, c: _window_call(t, c, "CloseWindow"),
    "DisposeWindow": lambda t, c: _window_call(t, c, "DisposeWindow"),
    "ShowWindow": lambda t, c: _window_call(t, c, "ShowWindow"),
    "HideWindow": lambda t, c: _window_call(t, c, "HideWindow"),
    "SelectWindow": lambda t, c: _window_call(t, c, "SelectWindow"),
    "BringToFront": lambda t, c: _window_call(t, c, "BringToFront"),
    "FrontWindow": _front_window, "FindWindow": _find_window,
    "BeginUpdate": lambda t, c: _window_call(t, c, "BeginUpdate"),
    "EndUpdate": lambda t, c: _window_call(t, c, "EndUpdate"),
    "SetWTitle": _set_w_title, "GetWTitle": _get_w_title,
    "SetWRefCon": _set_w_refcon, "GetWRefCon": _get_w_refcon,
    "MoveWindow": _move_window, "SizeWindow": _size_window,
    "ZoomWindow": _zoom_window,
    # Menus
    "NewMenu": _new_menu, "GetMenu": _get_menu, "InsertMenu": _insert_menu,
    "GetMHandle": _get_m_handle,
    "MenuSelect": _menu_select, "MenuKey": _menu_key,
    "SetItem": lambda t, c: _menu_item_string(t, c, True),
    "GetItem": lambda t, c: _menu_item_string(t, c, False),
    "CountMItems": _count_m_items,
    "DrawMenuBar": lambda t, c: (t.tb.DrawMenuBar(), 0)[1],
    "ClearMenuBar": lambda t, c: (t.tb.ClearMenuBar(), 0)[1],
    "HiliteMenu": lambda t, c: (t.tb.HiliteMenu(_s16(_arg(c, 1))), 0)[1],
    "DeleteMenu": lambda t, c: (t.tb.DeleteMenu(_s16(_arg(c, 1))), 0)[1],
    "EnableItem": lambda t, c: _menu_item_flag(t, c, True),
    "DisableItem": lambda t, c: _menu_item_flag(t, c, False),
    "CheckItem": lambda t, c: _menu_item_checked(t, c),
    "SetItemMark": lambda t, c: _menu_item_mark(t, c),
    # Memory manager
    "NewHandle": _new_handle, "NewPtr": _new_ptr,
    "DisposeHandle": _dispose_handle, "DisposePtr": _dispose_ptr,
    "GetHandleSize": _get_handle_size, "GetPtrSize": _get_ptr_size,
    "SetHandleSize": _set_handle_size, "SetPtrSize": _set_ptr_size,
    "HandTo": _hand_to, "HandToHand": _hand_to_hand, "MemError": _mem_error,
    "PtrAndHand": _ptr_and_hand, "PtrToHand": _ptr_to_hand,
    "GetDCtlEntry": _get_dctl_entry, "DrvrInstall": _drvr_install,
    "NewEmptyHandle": lambda t, c: _heap(t).new_empty_handle(),
    "HLock": _no_op, "HUnlock": _no_op, "HPurge": _no_op, "HNoPurge": _no_op,
    "MoveHHi": _no_op, "EmptyHandle": _no_op,
    # Resources
    "GetResource": _get_resource, "Get1Resource": _get_resource,
    "GetNamedResource": _get_named_resource,
    "Get1NamedResource": _get_named_resource,
    "ReleaseResource": _release_resource, "LoadResource": _load_resource,
    "SizeResource": _size_resource, "GetString": _get_string,
    "GetIndString": _get_ind_string, "CountResources": _count_resources,
    "Count1Resources": _count_resources, "GetIndResource": _get_ind_resource,
    "Get1IndResource": _get_ind_resource, "GetResInfo": _get_res_info,
    "DetachResource": _no_op, "SetResLoad": _no_op, "UpdateResFile": _no_op,
    # Misc OS / toolbox
    "ExitToShell": _exit_to_shell, "SysBeep": _sys_beep, "Gestalt": _gestalt,
    "GetResourceInfo": _no_op,
    "TEInit": _no_op, "__setjmp": _no_op,
    "GetApplLimit": _get_appl_limit, "SetApplLimit": _set_appl_limit,
    "LMGetApplLimit": _get_appl_limit, "LMSetApplLimit": _set_appl_limit,
    "LMGetCurStackBase": _lm_get_cur_stack_base,
    "MaxApplZone": _max_appl_zone, "MoreMasters": _no_op,
    "GetZone": _get_zone, "InfoScrap": _info_scrap, "LoadScrap": _no_op,
    "GetCursor": _get_cursor, "SetCursor": _no_op,
    "SysEnvirons": _sys_environs,
    "GetScriptManagerVariable": _no_op, "SetScriptManagerVariable": _no_op,
    "DebugStr": _debug_str, "GetMainDevice": _get_main_device,
    "GetDateTime": _get_date_time,
    "GetTrapAddress": _get_trap_address, "NGetTrapAddress": _get_trap_address,
    "DrawString": _draw_string, "SetPt": _set_pt, "GetKeys": _get_keys,
    "GetPort": _get_port, "SetPort": _set_port,
    "ObscureCursor": _obscure_cursor, "DrawDialog": _draw_dialog,
    "PtInRect": _pt_in_rect, "PBGetFCBInfoSync": _pb_get_fcb_info_sync,
    "DILoad": _no_op, "GetTime": _get_date_time,
    "LMGetMBarHeight": _lm_get_mbar_height, "GetMBarHeight": _lm_get_mbar_height,
    "CountDITL": _count_ditl, "BitAnd": _bit_and, "BitShift": _bit_shift,
    "EmptyRect": _empty_rect, "EqualRect": _equal_rect,
    "GetWMgrPort": _get_wmgr_port, "GetCWMgrPort": _get_cwmgr_port,
    "LMGetROM85": _lm_get_rom85, "LMSetROM85": _lm_set_rom85,
    "SetWinColor": _set_win_color, "HasDepth": _has_depth,
    "GetCurrentProcess": _get_current_process,
    "PBOpenWDSync": _pb_open_wd,
    "FSOpen": _fs_open, "FSRead": _fs_read, "FSClose": _fs_close,
    "FSMakeFSSpec": _fs_make_fsspec, "ResolveAliasFile": _resolve_alias_file,
    "FSpCreate": _fsp_create, "FSpOpenDF": _fsp_open_df,
    "FSpOpenRF": _fsp_open_rf, "FSpGetFInfo": _fsp_get_finfo,
    "FSpSetFInfo": _fsp_set_finfo,
    "GetEOF": _get_eof, "SetFPos": _set_fpos, "FSWrite": _fs_write,
    "PBGetCatInfoSync": _pb_get_cat_info, "PBGetCatInfoAsync": _pb_get_cat_info,
    "PBSetCatInfoSync": _pb_set_cat_info, "PBSetCatInfoAsync": _pb_set_cat_info,
    "PBGetFInfoSync": lambda t, c: _pb_get_finfo(t, c, False),
    "PBHGetFInfoSync": lambda t, c: _pb_get_finfo(t, c, True),
    "PBGetVInfoSync": lambda t, c: _pb_get_vinfo(t, c, False),
    "PBHGetVInfoSync": lambda t, c: _pb_get_vinfo(t, c, True),
    "GetVol": _get_vol, "HGetVol": _h_get_vol, "GetVRefNum": _get_vref_num,
    "LMGetMBarHeight": _lm_get_mbar_height, "LMGetSysMap": _lm_get_sys_map,
    "LMGetTopMap": _lm_get_top_map, "LMGetCurMap": _lm_get_cur_map,
    "SetRect": _set_rect, "InsetRect": _inset_rect, "BlockMove": _block_move,
    "BitTst": _bit_tst, "BitSet": _bit_set,
    "NewHandleClear": _new_handle_clear, "NewPtrClear": _new_ptr_clear,
    "FreeMem": _free_mem, "MaxBlock": _max_block, "CompactMem": _compact_mem,
    "PurgeMem": _purge_mem, "PurgeSpace": _purge_space, "ReserveMem": _reserve_mem,
    "SndSoundManagerVersion": _snd_sound_manager_version,
    "HMGetBalloons": _no_op, "AEInstallCoercionHandler": _no_op,
    "NewCWindow": _new_c_window,
    "AppendResMenu": _append_res_menu, "TENew": _te_new,
    "LMGetTEScrpHandle": _lm_get_te_scrp_handle,
    "LMSetTEScrpLength": _lm_set_te_scrp_length,
    "TEPaste": _te_paste, "TEUpdate": _te_update,
    "TextFont": _text_font, "TextFace": _text_face, "TextSize": _text_size,
    "GetFontInfo": _get_font_info, "EmptyRgn": _empty_rgn,
    "InvalRect": _inval_rect,
    "NewPalette": _new_palette, "SetPalette": _no_op, "GetScrap": _get_scrap,
    "LMGetCurApName": _lm_get_cur_ap_name, "RecoverHandle": _recover_handle,
    "GetGWorldPixMap": _get_gworld_pixmap,
    "BlockMoveData": _block_move_data, "c2pstr": _c2pstr,
    "ClipRect": _clip_rect, "CopyRgn": _copy_rgn, "DrawControls": _draw_controls,
    "EraseRect": _erase_rect, "GetControlValue": _get_control_value,
    "GetCTSeed": _get_ct_seed, "GetGWorld": _get_gworld,
    "GetPixBaseAddr": _get_pix_base_addr, "HideControl": _hide_control,
    "HiliteControl": _hilite_control, "HideDialogItem": _hide_dialog_item,
    "LMGetMemErr": _lm_get_mem_err, "LMGetWindowList": _lm_get_window_list,
    "LockPixels": _lock_pixels, "NewControl": _new_control,
    "OffsetRect": _offset_rect, "SectRect": _sect_rect,
    "SetControlTitle": _set_control_title, "LocalToGlobal": _local_to_global,
    "OpenCPort": _open_cport, "ForeColor": _fore_color,
    "BackColor": _back_color, "DrawPicture": _draw_picture,
    "SetGWorld": _set_gworld, "SetOrigin": _set_origin,
    "ValidRect": _valid_rect, "UnlockPixels": _unlock_pixels,
    "StackSpace": _stack_space, "StdBits": _std_bits, "ShowHide": _no_op,
    "GetGDevice": _get_gdevice, "SetGDevice": _set_gdevice,
    "NewPixMap": _new_pixmap, "DisposePixMap": _dispose_pixmap,
    "CopyPixMap": _copy_pixmap, "GetCTable": _get_ctable,
    "CopyBits": _copy_bits, "Microseconds": _microseconds,
    "Random": _random,
    "GetNewCWindow": _get_new_c_window, "GetPicture": _get_picture,
    "StringToNum": _string_to_num, "NumToString": _num_to_string,
    "PutScrap": _put_scrap, "ZeroScrap": _zero_scrap, "MoveTo": _move_to,
    "LineTo": _line_to, "DisposeRgn": _dispose_rgn, "GetCIcon": _get_cicon,
    "GetForeColor": _get_fore_color, "GetBackColor": _get_back_color,
    "RGBBackColor": _rgb_back_color, "HiliteWindow": _hilite_window,
    "PaintBehind": _paint_behind, "CalcVisBehind": _calc_vis_behind,
    "GetNewMBar": _get_new_mbar, "SetMenuBar": _set_menu_bar,
    "Munger": _munger, "GetToolTrapAddress": _get_tool_trap_address,
    "RectRgn": _rect_rgn, "SectRgn": _sect_rgn, "GetPenState": _get_pen_state,
    "FrameRect": _frame_rect, "GetClip": _get_clip,
    "RectInRgn": _rect_in_rgn, "SetEmptyRgn": _set_empty_rgn,
    "TextMode": _text_mode, "GlobalToLocal": _global_to_local,
    "SetClip": _set_clip, "SetPenState": _set_pen_state,
    "DrawText": _draw_text, "TextWidth": _text_width,
    "VisibleLength": _visible_length, "Long2Fix": _long2fix,
    "GetSysDirection": _get_sys_direction, "SecondsToDate": _seconds_to_date,
    "CloseResFile": _close_res_file,
    "SetControlValue": _set_control_value,
    "SetControlMinimum": _set_control_minimum,
    "SetControlMaximum": _set_control_maximum,
    "SetControlAction": _set_control_action,
    "OffsetRgn": _offset_rgn, "DiffRgn": _diff_rgn,
    "FMSwapFont": _fm_swap_font, "TESetSelect": _te_set_select,
    "TESetText": _te_set_text_ppc, "DrawGrowIcon": _draw_grow_icon,
    "RelString": _rel_string,
    "InvalRgn": _inval_rgn, "ShowControl": _show_control,
    "Draw1Control": _draw_1_control, "PlotCIconHandle": _plot_cicon_handle,
    "TruncString": _trunc_string, "LMGetHiliteMode": _lm_get_hilite_mode,
    "LMSetHiliteMode": _lm_set_hilite_mode, "PaintRgn": _paint_rgn,
    "LMGetDAStrings": _lm_get_da_strings, "LMGetCurApRefNum": _lm_get_cur_ap_ref_num,
    "LMSetCurActivate": _lm_set_cur_activate, "IUMagPString": _iumag_pstring,
    "BackPat": _back_pat, "GetMaxDevice": _get_max_device,
    "PaintRoundRect": _paint_round_rect,
    "SetOutlinePreferred": _set_outline_preferred,
    "StringWidth": _string_width, "GetMenuItemText": _get_menu_item_text,
    "TEActivate": _te_activate, "TEDeactivate": _te_deactivate,
    "TEIdle": _te_idle, "TEKey": _te_key, "TEClick": _te_click,
    "TEGetPoint": _te_get_point, "GetSysFont": _get_sys_font,
    "TEGetText": _te_get_text,
    "SetGrowZone": _set_grow_zone,
    "PaintRect": _paint_rect, "InvertRect": _invert_rect,
    "PenMode": _pen_mode, "HidePen": _hide_pen, "ShowPen": _show_pen,
    "RGBForeColor": _rgb_fore_color, "GetFNum": _get_f_num,
    "GetGWorldDevice": _get_gworld_device, "GetItemCmd": _get_item_cmd,
    "TEStyleNew": _te_style_new, "TEDispose": _te_dispose,
    "TEFeatureFlag": _te_feature_flag,
    "TECalText": _te_cal_text, "TESetAlignment": _te_set_alignment,
    "TEStyleInsert": _te_style_insert, "TEGetHeight": _te_get_height,
    "SndNewChannel": _snd_new_channel, "SndPlay": _snd_play,
    "SndChannelStatus": _snd_channel_status,
    "SndDisposeChannel": _snd_dispose_channel, "UseResFile": _use_res_file,
    "FSpOpenResFile": _fsp_open_res_file,
    "AEGetParamDesc": _ae_get_param_desc, "AEGetParamPtr": _ae_get_param_ptr,
    "NewGWorld": _new_gworld, "DisposeGWorld": _dispose_gworld,
    "OpenDriver": _open_driver,
    "CustomGetFile": _custom_get_file,
    "Control": _control,
    "PBReadSync": _pb_read_sync,
    "PBWriteSync": _pb_write_sync,
    "PBControlSync": _pb_control_sync,
    "PBControlAsync": _pb_control_async,
    "KillIO": _kill_io,
    "UnloadScrap": _unload_scrap,
    "HSetZone": _h_set_zone,
    "NewColorDialog": _new_color_dialog,
    "PBHGetVolSync": _pb_h_get_vol_sync,
    "LMGetSFSaveDisk": _lm_get_sf_save_disk, "LMSetSFSaveDisk": _lm_set_sf_save_disk,
    "PBHGetVolParmsSync": _pb_h_get_vol_parms_sync,
    "GetDeviceList": _get_device_list,
    "PBHOpenDFSync": _pb_h_open_df_sync,
    "SetZone": _set_zone,
    "TestDeviceAttribute": _test_device_attribute,
    "GetNextDevice": _get_next_device,
    "FindFolder": _find_folder,
    "HLockHi": _h_lock_hi,
    "InvalMenuBar": _inval_menu_bar,
    "GetMenuHandle": _get_menu_handle,
    "GetResAttrs": _get_res_attrs,
    "ResError": _res_error,
    "AEManagerInfo": _ae_manager_info,
    "AECreateList": _ae_create_list,
    "AEDuplicateDesc": _ae_duplicate_desc,
    "AESetObjectCallbacks": _ae_set_object_callbacks,
    "SetMenuItemText": _set_menu_item_text,
    "OSEventAvail": _os_event_avail,
    "SetRectRgn": _set_rect_rgn,
    "NewRgn": _new_rgn,
    "GetProcessInformation": _get_process_information,
    "GetFrontProcess": _get_front_process,
    "SameProcess": _same_process,
    "GetAppFont": _get_app_font,
    "GetDefFontSize": _get_def_font_size,
    "HGetState": _h_get_state,
    "HSetState": _h_set_state,
    "GetCCursor": _get_ccursor,
    "AEObjectInit": _ae_object_init,
    "AEInstallObjectAccessor": _ae_install_object_accessor,
    "AECreateDesc": _ae_create_desc,
    "AECreateAppleEvent": _ae_create_apple_event,
    "AEDisposeDesc": _ae_dispose_desc,
    "AEPutParamPtr": _ae_put_param_ptr,
    "AESend": _ae_send,
    "GetNewDialog": _get_new_dialog, "DisposeDialog": _dispose_dialog,
    "CloseDialog": _close_dialog, "ModalDialog": _modal_dialog,
    "GetDialogItem": _get_dialog_item, "SetDialogItem": _set_dialog_item,
    "GetDialogItemText": _get_dialog_item_text,
    "SetDialogItemText": _set_dialog_item_text, "GetIcon": _get_icon,
    "FrameRoundRect": _frame_round_rect, "PenSize": _pen_size,
    "PenNormal": _pen_normal, "AEInteractWithUser": _no_op,
    "TECustomHook": _no_op, "CallUniversalProc": _call_universal_proc,
    "PrOpen": _no_op, "PrClose": _no_op, "PrintDefault": _no_op,
    "CurResFile": _cur_res_file, "ParamText": _param_text,
    "LMGetCurDirStore": _lm_get_cur_dir_store,
    "LMSetCurDirStore": _lm_set_cur_dir_store,
    "OpenResFile": _open_res_file, "ShowCursor": _no_op,
    "SetEntries": _set_entries, "MakeITable": _make_itable,
    "GetSharedLibrary": _get_shared_library, "FindSymbol": _find_symbol,
    "StopAlert": _stop_alert, "CautionAlert": _caution_alert,
    "Alert": _alert, "NoteAlert": _note_alert, "GetOSEvent": _get_os_event,
    "NewRoutineDescriptor": _new_routine_descriptor,
    "DisposeRoutineDescriptor": _no_op,
    "AEInstallEventHandler": _ae_install_event_handler,
    "AERemoveEventHandler": _ae_remove_event_handler,
    "AEProcessAppleEvent": _ae_process_apple_event,
    "AEPutDesc": _ae_put_desc, "AEPutParamDesc": _ae_put_param_desc,
    "AECountItems": _ae_count_items,
    "NavServicesCanRun": _no_op, "OpenDefaultComponent": _no_op,
    # STRuntime framework (minimal stand-ins; see note above)
    "RuntimeInit": _no_op, "RuntimeRun": _no_op,
    "RuntimeNewObject": _runtime_alloc, "RuntimeLockObject": _no_op,
    "RuntimeUnlockObject": _no_op, "RuntimeNilObject": _no_op,
    "RuntimeCreateWindow": _runtime_alloc, "RuntimeCloseWindow": _no_op,
    "RuntimeMsgBox": _no_op, "RuntimeMenuReference": _no_op,
    "RuntimeControlReference": _no_op, "RuntimeControlFetch": _no_op,
    "RuntimeAddString": _runtime_alloc, "RuntimeListAddRow": _no_op,
    "RuntimeBackgroundTask": _no_op, "RuntimeStackCheck": _no_op,
}


# ---------------------------------------------------------------------------
# Smaller Carbon libraries: ContextualMenu, Internet Config, AppleScript
# (OSA), Speech and Apple Event object support.  Most routines are no-ops
# for survey purposes; the few that return values answer noErr / dummy.
# ---------------------------------------------------------------------------
HANDLERS.update({
    # ContextualMenu
    "ReloadContextualMenuPlugins": _no_op, "InitContextualMenus": _no_op,
    "IsShowContextualMenuClick": _no_op, "ContextualMenuSelect": _no_op,
    # ICAp;InternetConfigLib
    "ICLaunchURL": _no_op, "ICFindConfigFile": _no_op, "ICStop": _no_op,
    "ICStart": _no_op, "ICGetPref": _no_op, "ICSetPref": _no_op,
    "ICGetMapEntry": _no_op, "ICGetSeed": _no_op, "ICCountMapEntries": _no_op,
    "ICEnd": _no_op, "ICMapTypeCreator": _no_op, "ICBegin": _no_op,
    "ICMapFilename": _no_op, "ICEditPreferences": _no_op,
    "ICFindPrefHandle": _no_op,
    # AppleScriptLib (OSA)
    "OSADispose": _no_op, "OSAExecute": _no_op, "OSALoad": _no_op,
    "OSAScriptError": _no_op, "OSAStore": _no_op, "OSADisplay": _no_op,
    "OSAGetSource": _no_op, "OSASetActiveProc": _no_op, "OSACompile": _no_op,
    "OSAGetScriptInfo": _no_op, "OSASetSendProc": _no_op, "OSAMakeContext": _no_op,
    "OSADoEvent": _no_op, "OSAExecuteEvent": _no_op, "OSACoerceToDesc": _no_op,
    "ASGetHandler": _no_op, "OSAGetStorageType": _no_op, "ASInit": _no_op,
    # SpeechLib
    "DisposeSpeechChannel": _no_op, "NewSpeechChannel": lambda t, c: 0x1000,
    "SpeakText": _no_op, "GetVoiceDescription": _no_op,
    "SpeechBusy": _no_op, "GetIndVoice": _no_op,
    "CountVoices": lambda t, c: 1, "SetSpeechInfo": _no_op,
    "StopSpeech": _no_op, "ContinueSpeech": _no_op,
    "SetSpeechRate": _no_op, "SpeakString": _no_op,
    "GetSpeechRate": _no_op, "PauseSpeechAt": _no_op,
    "UseDictionary": _no_op, "SpeakBuffer": _no_op,
    "SpeechManagerVersion": _no_op, "SetSpeechPitch": _no_op,
    # ObjectSupportLib (missing pieces; AE* already bound elsewhere)
    "AEResolve": _no_op, "CreateObjSpecifier": _no_op,
    "CreateOffsetDescriptor": _no_op, "CreateRangeDescriptor": _no_op,
    "AECallObjectAccessor": _no_op, "AEDisposeToken": _no_op,
    "AERemoveObjectAccessor": _no_op,
})


# ---------------------------------------------------------------------------
# Remaining Carbon libraries: Navigation, Windows, Translation, Display,
# Menus, Controls, URLAccess, IconServices, Sound and Drag.  No-ops for
# survey purposes; a few return dummy handles or version numbers.
# ---------------------------------------------------------------------------
HANDLERS.update({
    # NavigationLib
    "NavServicesCanRun": lambda t, c: 1,
    "NavLibraryVersion": lambda t, c: 0x01100000,
    "NavGetFile": lambda t, c: 0, "NavChooseFile": lambda t, c: 0,
    "NavChooseFolder": lambda t, c: 0, "NavPutFile": lambda t, c: 0,
    "NavGetDefaultDialogOptions": _no_op, "NavDisposeReply": _no_op,
    "NavLoad": _no_op, "NavUnload": _no_op,
    "NavAskSaveChanges": _no_op, "NavAskDiscardChanges": _no_op,
    "NavChooseObject": _no_op, "NavCustomControl": _no_op,
    # WindowsLib
    "CreateNewWindow": lambda t, c: 0x1000, "GetWindowBounds": _no_op,
    "WindowPathSelect": _no_op, "IsWindowPathSelectClick": _no_op,
    "SetWindowContentColor": _no_op, "TrackWindowProxyDrag": _no_op,
    "SetWindowModified": _no_op, "IsWindowModified": _no_op,
    "InvalWindowRect": _no_op, "SetWindowProxyFSSpec": _no_op,
    "InitFloatingWindows": _no_op, "FrontNonFloatingWindow": lambda t, c: 0,
    "GetWindowClass": _no_op, "RepositionWindow": _no_op,
    # Translation
    "TranslateFile": _no_op, "InstallDesktopResources": _no_op,
    "PreflightPaulIconInstall": _no_op, "GetDocumentKindString": _no_op,
    # DisplayLib
    "DMNewDisplayModeList": lambda t, c: 0x1000,
    "DMGetIndexedDisplayModeFromList": _no_op,
    "DMGetDisplayMode": _no_op, "DMDisposeList": _no_op,
    "DMUseScreenPrefs": _no_op,
    # MenusLib
    "SetMenuFont": _no_op, "EnableMenuItem": _no_op,
    "DisableMenuItem": _no_op, "IsMenuItemEnabled": lambda t, c: 1,
    # ControlsLib
    "SetControlViewSize": _no_op, "GetControlRegion": _no_op,
    "SetControlColorProc": _no_op, "SetControlProperty": _no_op,
    "GetControlProperty": _no_op,
    # URLAccessLib
    "URLGetURLAccessVersion": lambda t, c: 0x01100000,
    "URLSimpleDownload": _no_op,
    # IconServicesLib
    "GetIconRefFromFile": lambda t, c: 0x1000,
    "GetIconRef": lambda t, c: 0x1000,
    "RegisterIconRefFromIconFamily": lambda t, c: 0x1000,
    "ReleaseIconRef": _no_op, "PlotIconRef": _no_op,
    "IconFamilyToIconSuite": _no_op, "IconRefToIconFamily": _no_op,
    "PtInIconRef": _no_op, "IconRefToRgn": _no_op, "RectInIconRef": _no_op,
    # SoundLib
    "GetCompressionInfo": _no_op, "ParseSndHeader": _no_op,
    "SndSetInfo": _no_op, "SndGetInfo": _no_op,
    "UnsignedFixedMulDiv": _no_op,
    # DragLib
    "NewDrag": lambda t, c: 0x1000, "DisposeDrag": _no_op,
    "TrackDrag": _no_op, "AddDragItemFlavor": _no_op,
    "GetFlavorData": _no_op, "CountDragItems": _no_op,
    "GetDragItemReferenceNumber": _no_op,
    "InstallTrackingHandler": _no_op, "InstallReceiveHandler": _no_op,
    "ShowDragHilite": _no_op, "HideDragHilite": _no_op,
    "WaitMouseMoved": _no_op,
})


# ---------------------------------------------------------------------------
# STRuntime (REALbasic): 564 runtime routines from REALbasic-built apps.
# All are effectively no-ops for survey purposes -- the fallback already
# returns 0; registering them here just suppresses per-symbol warnings.
_STRUNTIME_SYMBOLS = frozenset({
    'ApplicationQuit', 'BinaryStreamClose', 'BinaryStreamEOF', 'BinaryStreamGetLength',
    'BinaryStreamGetPosition', 'BinaryStreamRead', 'BinaryStreamReadDouble', 'BinaryStreamReadLong',
    'BinaryStreamReadPString', 'BinaryStreamSetLength', 'BinaryStreamSetPosition', 'BinaryStreamWrite',
    'BinaryStreamWriteDouble', 'BinaryStreamWriteLong', 'BinaryStreamWritePString', 'BitwiseAnd',
    'BitwiseOr', 'BitwiseXor', 'ControlVisibleSetter', 'DisableAutoWaitCursor', 'DragItemDrag',
    'DragItemFolderItemAvailable', 'DragItemGetMacData', 'DragItemMacDataAvailable', 'DragItemNextItem',
    'DragItemPictureAvailable', 'DragItemSetMacData', 'DragItemTextAvailable', 'FPToInt',
    'FindInterfaceVTableCode', 'FindVTableCode', 'FolderChild', 'FolderItemAppendTextFile',
    'FolderItemCopyFileTo', 'FolderItemCreateAsFolder', 'FolderItemCreateBinaryFile',
    'FolderItemCreateTextFile', 'FolderItemDelete', 'FolderItemItem', 'FolderItemLaunch',
    'FolderItemMoveFileTo', 'FolderItemOpenBinaryFile', 'FolderItemOpenImage', 'FolderItemOpenMovie',
    'FolderItemOpenStyledEditField', 'FolderItemOpenTextFile', 'FolderItemTrueItem', 'FolderTrueChild',
    'GlobalShowURL', 'IntToFP', 'IsCMMClick', 'RuntimeAbs', 'RuntimeAddIntegerScriptParam',
    'RuntimeAddIntegerXCMDParam', 'RuntimeAddString', 'RuntimeAddStringScriptParam',
    'RuntimeAddStringXCMDParam', 'RuntimeArrayCreateAddIndex', 'RuntimeArrayStartReadAccess',
    'RuntimeArrayStartWriteAccess', 'RuntimeBackgroundTask', 'RuntimeBeep', 'RuntimeCeil',
    'RuntimeCheckCast', 'RuntimeCloneControlReference', 'RuntimeCloneMenu', 'RuntimeCloseMenuItem',
    'RuntimeCloseWindow', 'RuntimeCompleteParamScriptExecute', 'RuntimeCompleteParamScriptFunction',
    'RuntimeCompleteParamXCMDExecute', 'RuntimeCompleteParamXFCNExecute', 'RuntimeControlArrayItemReference',
    'RuntimeControlFetch', 'RuntimeControlReference', 'RuntimeControlRefresh', 'RuntimeControlRefreshRect',
    'RuntimeCos', 'RuntimeCreateArray', 'RuntimeCreateFastBooleanArray', 'RuntimeCreateWindow',
    'RuntimeDirectReadDoubleArray', 'RuntimeDirectReadIntArray', 'RuntimeDirectReadObjectArray',
    'RuntimeDirectReadStringArray', 'RuntimeDirectWriteDoubleArray', 'RuntimeDirectWriteIntArray',
    'RuntimeDirectWriteObjectArray', 'RuntimeDirectWriteStringArray', 'RuntimeDisposeFastBooleanArray',
    'RuntimeDisposeIntArray', 'RuntimeDisposeObjectArray', 'RuntimeDisposeStringArray',
    'RuntimeDoubleArrayAppend', 'RuntimeEnableMenu', 'RuntimeExp', 'RuntimeFastArrayUBound',
    'RuntimeFastReadBoolArray', 'RuntimeFastWriteBoolArray', 'RuntimeFindHookCode', 'RuntimeFloor',
    'RuntimeGetFolderItem', 'RuntimeGetOpenFolderItem', 'RuntimeGetRow', 'RuntimeGetSaveFolderItem',
    'RuntimeGraphicsClearRect', 'RuntimeGraphicsDrawLine', 'RuntimeGraphicsDrawOval',
    'RuntimeGraphicsDrawPicture', 'RuntimeGraphicsDrawRect', 'RuntimeGraphicsDrawRoundRect',
    'RuntimeGraphicsDrawString', 'RuntimeGraphicsFillOval', 'RuntimeGraphicsFillRect',
    'RuntimeGraphicsFillRoundRect', 'RuntimeGraphicsNextPage', 'RuntimeGraphicsStringWidth',
    'RuntimeGraphicsTextAscent', 'RuntimeGraphicsTextHeight', 'RuntimeHSV', 'RuntimeHex',
    'RuntimeHideWindow', 'RuntimeInit', 'RuntimeIntArrayAppend', 'RuntimeIntArrayInsert',
    'RuntimeIntArrayRemove', 'RuntimeListAddParent', 'RuntimeListAddRow', 'RuntimeListEmpty',
    'RuntimeListInsertRow', 'RuntimeLockObject', 'RuntimeLockString', 'RuntimeLog', 'RuntimeMax',
    'RuntimeMediaPlay', 'RuntimeMediaStop', 'RuntimeMenuArrayReference', 'RuntimeMenuReference',
    'RuntimeMicroseconds', 'RuntimeMin', 'RuntimeMsgBox', 'RuntimeNewObject', 'RuntimeNilObject',
    'RuntimeObjectArrayAppend', 'RuntimeObjectArrayInsert', 'RuntimeObjectArrayRemove', 'RuntimeObjectIsa',
    'RuntimeOpenPrinter', 'RuntimeOpenPrinterDialog', 'RuntimePictureReference', 'RuntimePopupAddRow',
    'RuntimePopupAddSeparator', 'RuntimePopupCountGetter', 'RuntimePopupEmpty', 'RuntimePopupGetRow',
    'RuntimePopupInsertRow', 'RuntimePopupRemoveRow', 'RuntimePopupSelectionGetter',
    'RuntimePopupSelectionSetter', 'RuntimePow', 'RuntimeRGB', 'RuntimeRaiseException',
    'RuntimeReadIntArray', 'RuntimeReadObjectArray', 'RuntimeRedimIntArrayLevel',
    'RuntimeRedimObjectArrayLevel', 'RuntimeRedimStringArrayLevel', 'RuntimeRemoveRow',
    'RuntimeReraiseException', 'RuntimeRound', 'RuntimeRun', 'RuntimeScriptExecute', 'RuntimeSetFocus',
    'RuntimeSetRow', 'RuntimeShowModal', 'RuntimeShowWindow', 'RuntimeSin', 'RuntimeSqrt',
    'RuntimeStackCheck', 'RuntimeStartParamScript', 'RuntimeStartParamXCMD', 'RuntimeStringArrayAppend',
    'RuntimeStringArrayInsert', 'RuntimeStringArrayRemove', 'RuntimeStringArraySort', 'RuntimeStringCompare',
    'RuntimeTicks', 'RuntimeUBound', 'RuntimeUnlockObject', 'RuntimeUnlockString', 'RuntimeWriteIntArray',
    'RuntimeWriteObjectArray', 'SocketConnect', 'SocketReadAll', 'SocketWrite', 'StringAsc', 'StringChr',
    'StringCountFields', 'StringDBCSAsc', 'StringDBCSChr', 'StringDBCSInStr', 'StringDBCSLeft',
    'StringDBCSLen', 'StringDBCSMid2', 'StringDBCSMid3', 'StringDBCSRight', 'StringFormat', 'StringInStr',
    'StringInStrB', 'StringLCase', 'StringLeft', 'StringLen', 'StringMid2', 'StringMid3', 'StringNthField',
    'StringReplace', 'StringReplaceAll', 'StringRight', 'StringStr', 'StringStrCompare', 'StringToCString',
    'StringToOSType', 'StringToPString', 'StringUCase', 'StringVal', 'TextInputStreamClose',
    'TextInputStreamEOF', 'TextInputStreamReadAll', 'TextInputStreamReadLine', 'TextOutputStreamClose',
    'TextOutputStreamWrite', 'TextOutputStreamWriteLine', 'WindowVisibleGetter', 'WindowVisibleSetter',
    'appMouseCursorSetter', 'appResourceForkGetter', 'appleEventDescListAppendFolderItem',
    'appleEventGetStringParam', 'appleEventReplyIntegerSetter', 'appleEventSend', 'appleEventSetDescParam',
    'appleEventSetFolderItemParam', 'appleEventSetStringParam', 'asyncModifierKeyGetter',
    'canvasBackdropSetter', 'canvasGraphicsGetter', 'canvasScroll', 'checkBoxTextFontSetter',
    'checkBoxTextSizeSetter', 'checkBoxTitleSetter', 'checkBoxValueGetter', 'checkBoxValueSetter',
    'clipboardAddMacData', 'clipboardClose', 'clipboardMacData', 'clipboardMacDataAvailable',
    'clipboardPictureAvailable', 'clipboardPictureGetter', 'clipboardSetText', 'clipboardTextAvailable',
    'clipboardTextGetter', 'clipboardTextSetter', 'collectionAdd', 'collectionCount', 'collectionIdxItem',
    'collectionItem', 'collectionKeyRemove', 'contextualMenuAddRow', 'contextualMenuAddSeparator',
    'contextualMenuOpen', 'contextualMenuResetContent', 'controlAcceptFileDrop', 'controlAcceptMacDataDrop',
    'controlEnabledGetter', 'controlEnabledSetter', 'controlMouseCursorSetter', 'controlNewDragItem',
    'controlVisibleGetter', 'controlWindowGetter', 'ctlPosGetter', 'ctlPosSetter', 'dateFieldGetter',
    'dateFieldSetter', 'dateStringGetter', 'dateTotalSecondsGetter', 'dateTotalSecondsSetter',
    'dictionaryHasKey', 'dictionaryValueGetter', 'dictionaryValueSetter', 'dragItemFolderItemGetter',
    'dragItemFolderItemSetter', 'dragItemPictureGetter', 'dragItemTextGetter', 'dragItemTextSetter',
    'editBoldSetter', 'editLimitTextSetter', 'editPasswordGetter', 'editPasswordSetter',
    'editReadOnlyGetter', 'editScrollPositionSetter', 'editSelBoldSetter', 'editSelLengthGetter',
    'editSelLengthSetter', 'editSelStartGetter', 'editSelStartSetter', 'editSelTextColorSetter',
    'editSelTextFontGetter', 'editSelTextSetter', 'editSelTextSizeSetter', 'editSetTextAndStyle',
    'editStyleTextPrinter', 'editTextColorSetter', 'editTextFontGetter', 'editTextFontSetter',
    'editTextGetter', 'editTextSetter', 'editTextSizeGetter', 'editTextSizeSetter', 'fileAbsolutePathGetter',
    'fileAliasGetter', 'fileCountGetter', 'fileDirectoryGetter', 'fileExistsGetter', 'fileMacCreatorGetter',
    'fileMacCreatorSetter', 'fileMacTypeGetter', 'fileMacTypeSetter', 'fileNameGetter', 'fileNameSetter',
    'fileRFSizeGetter', 'fileSizeGetter', 'fileVisibleGetter', 'fileVisibleSetter',
    'folderCreateResourceFork', 'folderFindFolder', 'folderGetCreation', 'folderGetModified',
    'folderOpenResourceFork', 'folderParentGetter', 'folderSetCreation', 'folderSetModified',
    'formAcceptFileDrop', 'formAcceptMacDataDrop', 'formAcceptTextDrop', 'formDrawInto',
    'formMouseCursorSetter', 'formNewDragItem', 'formRefresh', 'formRefreshRect', 'getAppObject',
    'getAppleMenuFolder', 'getApplicationSupportFolder', 'getArrowCursor', 'getDesktopFolder',
    'getExtensionsFolder', 'getFillColor', 'getFontCount', 'getFontName', 'getFontTextEncoding',
    'getInternetTextEncoding', 'getKeyboardObject', 'getMouseDown', 'getMouseX', 'getMouseY',
    'getNamedObjectDescriptor', 'getPreferencesFolder', 'getScreen', 'getScreenCount',
    'getStartupItemsFolder', 'getSystemFolder', 'getSystemObject', 'getTemporaryItemsFolder',
    'getTextConverter', 'getTextEncoding', 'getTrashFolder', 'getUserCancelled', 'getVolume',
    'getVolumeCount', 'getWatchCursor', 'getWindow', 'getWindowCount', 'graphicsBoldSetter',
    'graphicsDrawCautionIcon', 'graphicsDrawNoteIcon', 'graphicsDrawStopIcon', 'graphicsForeColorGetter',
    'graphicsForeColorSetter', 'graphicsHeightGetter', 'graphicsItalicSetter', 'graphicsPenHeightSetter',
    'graphicsPenWidthSetter', 'graphicsPixelGetter', 'graphicsPixelSetter', 'graphicsTextFontGetter',
    'graphicsTextFontSetter', 'graphicsTextSizeGetter', 'graphicsTextSizeSetter', 'graphicsUnderlineSetter',
    'graphicsWidthGetter', 'groupCaptionSetter', 'guessJapaneseEncoding', 'keyboardAsyncKeyDown',
    'listCellAlignmentOffsetSetter', 'listCellCheckGetter', 'listCellCheckSetter', 'listCellTypeSetter',
    'listColumnAlignmentSetter', 'listColumnCountSetter', 'listColumnTypeGetter', 'listColumnTypeSetter',
    'listCountGetter', 'listGetCell', 'listGetExpanded', 'listGetSelected', 'listLastIndexGetter',
    'listSelectionGetter', 'listSelectionSetter', 'listSetCell', 'listSetCellBold', 'listSetCellItalic',
    'listSetExpanded', 'listSetRowPicture', 'listSetSelected', 'listTextFontSetter', 'listTextGetter',
    'listTextSizeSetter', 'mediaControllerLoopingSetter', 'mediaControllerPalindromeSetter',
    'mediaMovieSetter', 'memoryBlockGetPtr', 'memoryGetByte', 'memoryGetCString', 'memoryGetLong',
    'memoryGetPString', 'memoryGetPtr', 'memoryGetShort', 'memoryGetUShort', 'memorySetByte',
    'memorySetCString', 'memorySetLong', 'memorySetPString', 'memorySetShort', 'menuItemCommandKeySetter',
    'menuItemTextGetter', 'menuItemTextSetter', 'modifierKeyGetter', 'movieBaseHeightGetter',
    'movieBaseWidthGetter', 'movieHandleGetter', 'newAppleEventObject', 'newMemoryBlock', 'newPicture',
    'objSetter', 'objectToVariant', 'paneBoolSetter', 'paneIntGetter', 'paneIntSetter', 'paneShortSetter',
    'paneStringGetter', 'paneStringSetter', 'pictureGraphicsGetter', 'pictureHeightGetter',
    'pictureMaskGetter', 'pictureRGBSurfaceGetter', 'pictureTransparentSetter', 'pictureWidthGetter',
    'popupTextFontSetter', 'popupTextGetter', 'popupTextSizeSetter', 'printerSetupPageSetup',
    'progressMaximumGetter', 'progressMaximumSetter', 'progressValueGetter', 'progressValueSetter',
    'pushButtonCancelSetter', 'pushButtonDefaultGetter', 'pushButtonDefaultSetter', 'pushButtonPush',
    'pushButtonTextFontGetter', 'pushButtonTextFontSetter', 'pushButtonTextSizeGetter',
    'pushButtonTextSizeSetter', 'pushButtonTitleGetter', 'pushButtonTitleSetter', 'radioTextFontSetter',
    'radioTextSizeSetter', 'radioTitleSetter', 'radioValueGetter', 'radioValueSetter', 'readColorBlue',
    'readColorGreen', 'readColorHue', 'readColorRed', 'readColorSaturation', 'resourceForkAddPicture',
    'resourceForkAddResource', 'resourceForkClose', 'resourceForkGetCicn', 'resourceForkGetCursor',
    'resourceForkGetNamedPicture', 'resourceForkGetNamedResource', 'resourceForkGetPicture',
    'resourceForkGetResource', 'resourceForkRemoveResource', 'resourceForkResourceCount',
    'resourceForkResourceID', 'resourceForkResourceName', 'rgbSurfaceGetPixel', 'rgbSurfaceSetPixel', 'rnd',
    'runCStr', 'runTrim', 'screenDepthGetter', 'screenHeightGetter', 'screenLeftGetter', 'screenTopGetter',
    'screenWidthGetter', 'scrollerPropGetter', 'scrollerPropSetter', 'selectColor', 'socketClose',
    'socketLastErrorCode', 'socketLocalAddressGetter', 'socketLookahead', 'socketPoll', 'socketRead',
    'soundPlay', 'spriteSurfaceClose', 'spriteSurfaceGraphicsGetter', 'spriteSurfaceRun',
    'staticAttributeSetter', 'staticCaptionSetter', 'staticTextColorSetter', 'staticTextFontSetter',
    'staticTextSizeSetter', 'stringSetter', 'stringToVariant', 'styledPrinterDrawBlock', 'systemGestalt',
    'tabPanelValueGetter', 'tabPanelValueSetter', 'textConverterConvert', 'textEncodingBaseGetter',
    'textEncodingFormatGetter', 'textEncodingInternetName', 'textEncodingVariantGetter', 'threadRun',
    'timerModeSetter', 'timerPeriodSetter', 'variantToObject', 'variantToString', 'windowBackColorGetter',
    'windowBackColorSetter', 'windowBackdropSetter', 'windowControl', 'windowControlCountGetter',
    'windowFullScreenSetter', 'windowGraphicsGetter', 'windowGrowIconSetter', 'windowMenusVisibleSetter',
    'windowPosGetter', 'windowPosSetter', 'windowTitleGetter', 'windowTitleSetter',
})

for _name in _STRUNTIME_SYMBOLS:
    HANDLERS.setdefault(_name, _no_op)

_MULTIMEDIA_SYMBOLS = frozenset({
    'AddFilePreview', 'AddMediaSample', 'AddMovieResource', 'AddMovieSelection', 'AddTrackReference',
    'AddUserData', 'AddUserDataText', 'AlignWindow', 'BeginFullScreen', 'BeginMediaEdits',
    'CDSequenceDisposeDataSource', 'CDSequenceEnd', 'CDSequenceNewDataSource', 'CDSequenceSetSourceData',
    'CDSequenceSetTimeBase', 'CloseMovieFile', 'CompSub', 'CompressPicture', 'CompressPictureFile',
    'CompressSequenceBegin', 'CompressSequenceFrame', 'ConcatMatrix', 'ConvertFileToMovieFile',
    'ConvertMovieToFile', 'CountUserDataType', 'CreateMovieFile', 'DecompressSequenceBegin',
    'DecompressSequenceBeginS', 'DecompressSequenceFrame', 'DecompressSequenceFrameS',
    'DecompressSequenceFrameWhen', 'DeleteMovieSegment', 'DeleteTrackSegment', 'DisposeCodecNameList',
    'DisposeICMProgressUPP', 'DisposeMCActionFilterWithRefConUPP', 'DisposeMovie', 'DisposeMovieController',
    'DisposeMovieProgressUPP', 'DisposeMovieTrack', 'DisposeTimeBase', 'DisposeUserData', 'EndFullScreen',
    'EndMediaEdits', 'EnterMovies', 'ExitMovies', 'FCompressImage', 'FCompressPicture', 'FDecompressImage',
    'FindCodec', 'FlattenMovie', 'FlattenMovieData', 'GetCodecInfo', 'GetCodecNameList',
    'GetGraphicsImporterForDataRef', 'GetGraphicsImporterForFile', 'GetGraphicsImporterForFileWithFlags',
    'GetImageDescriptionCTable', 'GetImageDescriptionExtension', 'GetMaxCompressionSize', 'GetMediaDataSize',
    'GetMediaDuration', 'GetMediaHandler', 'GetMediaHandlerDescription', 'GetMediaSample',
    'GetMediaSampleDescription', 'GetMediaTimeScale', 'GetMovieActive', 'GetMovieBox', 'GetMovieDataSize',
    'GetMovieDuration', 'GetMovieGWorld', 'GetMovieIndTrack', 'GetMovieIndTrackType', 'GetMovieMatrix',
    'GetMovieNaturalBoundsRect', 'GetMoviePict', 'GetMoviePosterPict', 'GetMoviePosterTime',
    'GetMoviePreferredRate', 'GetMovieProgressProc', 'GetMovieRate', 'GetMovieTime', 'GetMovieTimeBase',
    'GetMovieTimeScale', 'GetMovieTrackCount', 'GetMovieUserData', 'GetMoviesError', 'GetNextUserDataType',
    'GetSoundDescriptionExtension', 'GetTrackDataSize', 'GetTrackDimensions', 'GetTrackDuration',
    'GetTrackEnabled', 'GetTrackID', 'GetTrackLoadSettings', 'GetTrackMatrix', 'GetTrackMedia',
    'GetTrackMovie', 'GetTrackNextInterestingTime', 'GetTrackOffset', 'GetTrackReference',
    'GetTrackReferenceCount', 'GetTrackUserData', 'GetTrackVolume', 'GetUserData', 'GetUserDataItem',
    'GetUserDataText', 'GoToBeginningOfMovie', 'GoToEndOfMovie', 'GraphicsExportDoExport',
    'GraphicsExportGetCompressionQuality', 'GraphicsExportGetDefaultFileNameExtension',
    'GraphicsExportGetDefaultFileTypeAndCreator', 'GraphicsExportGetOutputFileTypeAndCreator',
    'GraphicsExportGetSettingsAsAtomContainer', 'GraphicsExportGetSettingsAsText',
    'GraphicsExportGetTargetDataSize', 'GraphicsExportRequestSettings', 'GraphicsExportSetColorSyncProfile',
    'GraphicsExportSetCompressionQuality', 'GraphicsExportSetInputGWorld', 'GraphicsExportSetInputPicture',
    'GraphicsExportSetOutputFile', 'GraphicsExportSetOutputFileTypeAndCreator',
    'GraphicsExportSetOutputHandle', 'GraphicsExportSetResolution',
    'GraphicsExportSetSettingsFromAtomContainer', 'GraphicsExportSetTargetDataSize',
    'GraphicsImportDoExportImageFileDialog', 'GraphicsImportDraw', 'GraphicsImportExportImageFile',
    'GraphicsImportGetAsPicture', 'GraphicsImportGetBoundsRect', 'GraphicsImportGetColorSyncProfile',
    'GraphicsImportGetDataOffsetAndSize', 'GraphicsImportGetDataReference', 'GraphicsImportGetDefaultMatrix',
    'GraphicsImportGetExportImageTypeList', 'GraphicsImportGetImageCount',
    'GraphicsImportGetImageDescription', 'GraphicsImportGetNaturalBounds', 'GraphicsImportReadData',
    'GraphicsImportSetClip', 'GraphicsImportSetDataFile', 'GraphicsImportSetDataHandle',
    'GraphicsImportSetDestRect', 'GraphicsImportSetGWorld', 'GraphicsImportSetGraphicsMode',
    'GraphicsImportSetImageIndex', 'GraphicsImportSetMatrix', 'GraphicsImportSetProgressProc',
    'GraphicsImportValidate', 'ImageCodecEffectConvertEffectSourceToFormat', 'InsertMediaIntoTrack',
    'InsertMovieSegment', 'InsertTrackSegment', 'InvokeMovieProgressUPP', 'IsMovieDone', 'MCActivate',
    'MCClick', 'MCDoAction', 'MCDraw', 'MCEnableEditing', 'MCGetClip', 'MCGetControllerBoundsRect',
    'MCGetControllerInfo', 'MCGetControllerPort', 'MCGetCurrentTime', 'MCGetIndMovie', 'MCGetVisible',
    'MCGetWindowRgn', 'MCIdle', 'MCIsPlayerEvent', 'MCMovieChanged', 'MCSetActionFilterWithRefCon',
    'MCSetClip', 'MCSetControllerBoundsRect', 'MCSetControllerPort', 'MCSetVisible',
    'MakeImageDescriptionForEffect', 'MakeImageDescriptionForPixMap', 'MakeThumbnailFromPicture',
    'MakeThumbnailFromPixMap', 'MediaGetName', 'MediaGetSoundEqualizerBandLevels',
    'MediaSetSoundEqualizerBands', 'MovieExportDoUserDialog', 'MovieExportGetCreatorType',
    'MovieExportGetFileNameExtension', 'MovieExportGetSettingsAsAtomContainer', 'MovieExportSetProgressProc',
    'MovieExportSetSettingsFromAtomContainer', 'MovieExportToFile', 'MovieExportValidate',
    'MovieImportDataRef', 'MovieImportFile', 'MovieImportValidate', 'MoviesTask', 'NewICMProgressUPP',
    'NewImageGWorld', 'NewMCActionFilterWithRefConUPP', 'NewMovie', 'NewMovieController',
    'NewMovieFromDataRef', 'NewMovieFromFile', 'NewMovieProgressUPP', 'NewMovieRgnCoverUPP', 'NewMovieTrack',
    'NewSGDataUPP', 'NewTimeBase', 'NewTrackMedia', 'NewUserData', 'NewUserDataFromHandle', 'OpenMovieFile',
    'PrerollMovie', 'PreviewShowData', 'PutUserDataIntoHandle', 'QTCopyAtom', 'QTCopyAtomDataToHandle',
    'QTCopyAtomDataToPtr', 'QTCountChildrenOfType', 'QTCreateStandardParameterDialog',
    'QTDismissStandardParameterDialog', 'QTDisposeAtomContainer', 'QTDisposeTween', 'QTDoTween',
    'QTFindChildByID', 'QTFindChildByIndex', 'QTGetAtomDataPtr', 'QTGetEffectsList',
    'QTGetFileNameExtension', 'QTGetPixMapHandleRowBytes', 'QTGetPixelSize', 'QTInsertChild',
    'QTIsStandardParameterDialogEvent', 'QTLockContainer', 'QTNewAtomContainer', 'QTNewGWorld', 'QTNewTween',
    'QTRemoveAtom', 'QTSetAtomData', 'QTStandardParameterDialogDoAction', 'QTUnlockContainer',
    'QTVRGetQTVRInstance', 'QTVRGetQTVRTrack', 'QTVRGetViewingLimits', 'QTVRSetAngularUnits',
    'QTVRSetPanAngle', 'RectMatrix', 'RemoveUserData', 'RotateMatrix', 'SCCompressSequenceBegin',
    'SCCompressSequenceEnd', 'SCCompressSequenceFrame', 'SCGetInfo', 'SCGetSettingsAsText',
    'SCRequestImageSettings', 'SCRequestSequenceSettings', 'SCSetInfo', 'SCSetSettingsFromAtomContainer',
    'SCSetTestImagePictHandle', 'SGDisposeChannel', 'SGGetAlignmentProc', 'SGGetChannelBounds',
    'SGGetChannelSampleDescription', 'SGGetChannelSettings', 'SGGetChannelTimeScale', 'SGGetChannelUsage',
    'SGGetPreferredPacketSize', 'SGGetSoundInputParameters', 'SGGetSoundInputRate', 'SGGetSrcVideoBounds',
    'SGGetVideoCompressor', 'SGGetVideoCompressorType', 'SGGetVideoDigitizerComponent', 'SGGetVideoRect',
    'SGGrabPict', 'SGIdle', 'SGInitialize', 'SGNewChannel', 'SGPause', 'SGPrepare', 'SGRelease',
    'SGSetAdditionalSoundRates', 'SGSetChannelBounds', 'SGSetChannelPlayFlags', 'SGSetChannelRefCon',
    'SGSetChannelSettings', 'SGSetChannelUsage', 'SGSetDataOutput', 'SGSetDataProc', 'SGSetDataRef',
    'SGSetGWorld', 'SGSetPreferredPacketSize', 'SGSetSoundInputParameters', 'SGSetSoundInputRate',
    'SGSetSoundRecordChunkSize', 'SGSetVideoCompressorType', 'SGSetVideoDigitizerComponent',
    'SGSetVideoRect', 'SGSettingsDialog', 'SGStartPreview', 'SGStartRecord', 'SGStop', 'SGUpdate',
    'ScaleMatrix', 'SetCSequencePreferredPacketSize', 'SetDSequenceFlags', 'SetDSequenceMatrix',
    'SetIdentityMatrix', 'SetMediaInputMap', 'SetMediaTimeScale', 'SetMovieActive', 'SetMovieBox',
    'SetMovieCoverProcs', 'SetMovieDefaultDataRef', 'SetMovieDisplayClipRgn', 'SetMovieGWorld',
    'SetMovieMatrix', 'SetMoviePlayHints', 'SetMovieProgressProc', 'SetMovieRate', 'SetMovieSelection',
    'SetMovieTime', 'SetMovieTimeScale', 'SetMovieTimeValue', 'SetMovieVolume', 'SetTimeBaseFlags',
    'SetTimeBaseRate', 'SetTimeBaseValue', 'SetTrackEnabled', 'SetTrackLayer', 'SetTrackMatrix',
    'SetTrackOffset', 'StartMovie', 'StopMovie', 'TextMediaAddTextSample', 'TrackTimeToMediaTime',
    'TransformFixedPoints', 'TransformPoints', 'TransformRect', 'TranslateMatrix', 'UpdateMovie',
    'UpdateMovieResource',
})


# ---------------------------------------------------------------------------
for _name in _MULTIMEDIA_SYMBOLS:
    HANDLERS.setdefault(_name, _no_op)

# QuickTimeLib: bound last (highest-frequency deferred library).  The
# common movie/controller/media routines already exist as no-ops from
# Apple;Carbon;Multimedia; register the remaining 77 symbols and give
# a few commonly-branched-on results sensible answers.
# ---------------------------------------------------------------------------
HANDLERS.update({
    "EnterMovies": _no_op, "ExitMovies": _no_op,
    "GetMoviesError": lambda t, c: 0, "ClearMoviesStickyError": _no_op,
    "GetMovieDuration": lambda t, c: 0,
    "GetMovieTimeScale": lambda t, c: 600,
    "GetMovieTrackCount": lambda t, c: 0,
    "NewMovieFromFile": lambda t, c: 0x1000,
    "NewMovieFromHandle": lambda t, c: 0x1000,
    "OpenMovieFile": lambda t, c: 1,
    "CreateMovieFile": lambda t, c: 0x1000,
    "NewMovieController": lambda t, c: 0x1000,
})

# ---------------------------------------------------------------------------
# Open Transport bindings: endpoint management over host sockets.
# Symbols not listed here fall through to _no_op via the
# _QUICKTIME_SYMBOLS/_MULTIMEDIA_SYMBOLS setdefault loops, but the
# ones below have real (dummy-network) implementations so networked
# titles can open endpoints, connect, send and receive instead of
# silently degrading.
# ---------------------------------------------------------------------------
def _ot_init(t, cpu):
    return t.ot.init()


def _ot_create_configuration(t, cpu):
    return t.ot.create_configuration()


def _ot_destroy_configuration(t, cpu):
    return t.ot.destroy_configuration(_arg(cpu, 1))


def _ot_set_attribute_value(t, cpu):
    return t.ot.set_attribute_value(_arg(cpu, 1), _arg(cpu, 2),
                                    _arg(cpu, 3), _arg(cpu, 4))


def _ot_get_active_config_id(t, cpu):
    return t.ot.get_active_config_id()


def _ot_open_configurations_db(t, cpu):
    return t.ot.open_configurations_db()


def _ot_close_configurations_db(t, cpu):
    return t.ot.close_configurations_db(_arg(cpu, 1))


def _ot_open_endpoint(t, cpu):
    # OTOpenEndpoint(InContext)(config, name, flags, context, outRef) -> OSStatus
    name = _cstr(t, _arg(cpu, 2))
    out = _arg(cpu, 5)
    err = t.ot.open_endpoint(_arg(cpu, 1), name, _arg(cpu, 3), out)
    return err


def _ot_close_provider(t, cpu):
    return t.ot.close_provider(_arg(cpu, 1))


def _ot_bind(t, cpu):
    addr = _ot_address(t, cpu, 2)
    ep = _ot_endpoint(t, cpu)
    if ep is None or addr is None:
        return kOTBadReferenceErr
    return t.ot.bind(ep.handle, addr, 16)


def _ot_unbind(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.unbind(ep.handle)


def _ot_connect(t, cpu):
    addr = _ot_address(t, cpu, 2)
    ep = _ot_endpoint(t, cpu)
    if ep is None or addr is None:
        return kOTBadReferenceErr
    return t.ot.connect(ep.handle, addr, 16)


def _ot_listen(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.listen(ep.handle)


def _ot_accept(t, cpu):
    # OTAccept(listenEndpoint, outNewEndpoint, address, ...) -> OSStatus
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    new_handle = t.ot._alloc_handle()  # placeholder; real accept happens on data
    out = _arg(cpu, 2)
    if out:
        t.mem.w32(out, new_handle)
    return kOTNoError


def _ot_rcv_connect(t, cpu):
    return kOTNoError


def _ot_snd(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.send(ep.handle, _arg(cpu, 2), _arg(cpu, 3), _arg(cpu, 4))


def _ot_rcv(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.receive(ep.handle, _arg(cpu, 2), _arg(cpu, 3), _arg(cpu, 4))


def _ot_count_data_bytes(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.count_data_bytes(ep.handle)


def _ot_snd_disconnect(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.snd_disconnect(ep.handle)


def _ot_rcv_disconnect(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.rcv_disconnect(ep.handle)


def _ot_snd_orderly_disconnect(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.snd_orderly_disconnect(ep.handle)


def _ot_rcv_orderly_disconnect(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.rcv_orderly_disconnect(ep.handle)


def _ot_install_notifier(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.install_notifier(ep.handle, _arg(cpu, 2), _arg(cpu, 3))


def _ot_remove_notifier(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.remove_notifier(ep.handle, _arg(cpu, 2), _arg(cpu, 3))


def _ot_set_asynchronous(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.set_asynchronous(ep.handle)


def _ot_set_synchronous(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.set_synchronous(ep.handle)


def _ot_set_blocking(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.set_blocking(ep.handle)


def _ot_set_non_blocking(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.set_non_blocking(ep.handle)


def _ot_use_sync_idle_events(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.use_sync_idle_events(ep.handle)


def _ot_cancel_synchronous_calls(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.cancel_synchronous_calls(ep.handle)


def _ot_look(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.look(ep.handle)


def _ot_idle(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.idle(ep.handle)


def _ot_get_endpoint_state(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.get_endpoint_state(ep.handle)


def _ot_get_prot_address(t, cpu):
    ep = _ot_endpoint(t, cpu)
    if ep is None:
        return kOTBadReferenceErr
    return t.ot.get_prot_address(ep.handle, _arg(cpu, 2), _arg(cpu, 3))


def _ot_option_management(t, cpu):
    return kOTNoError


def _ot_ack_sends(t, cpu):
    return kOTNoError


def _ot_dont_ack_sends(t, cpu):
    return kOTNoError


def _ot_is_acking_sends(t, cpu):
    return 0


def _ot_inet_string_to_address(t, cpu):
    return t.ot.inet_string_to_address(_arg(cpu, 1), _arg(cpu, 2))


def _ot_init_inet_address(t, cpu):
    return t.ot.init_inet_address(_arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3))


def _ot_inet_address_to_name(t, cpu):
    return t.ot.inet_address_to_name(_arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3))


def _ot_inet_get_interface_info(t, cpu):
    return t.ot.inet_get_interface_info()


def _ot_init_dns_address(t, cpu):
    return t.ot.init_dns_address()


def _ot_inet_string_to_host(t, cpu):
    return t.ot.inet_string_to_host(_arg(cpu, 1), _arg(cpu, 2))


def _ot_inet_get_secondary_addresses(t, cpu):
    return t.ot.inet_get_secondary_addresses()


def _ot_memzero(t, cpu):
    t.ot.memzero(_arg(cpu, 1), _arg(cpu, 2))
    return kOTNoError


def _ot_memset(t, cpu):
    t.ot.memset(_arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3))
    return kOTNoError


def _ot_memcpy(t, cpu):
    t.ot.memcpy(_arg(cpu, 1), _arg(cpu, 2), _arg(cpu, 3))
    return kOTNoError


def _ot_strcopy(t, cpu):
    t.ot.strcopy(_arg(cpu, 1), _arg(cpu, 2))
    return kOTNoError


def _ot_alloc_mem(t, cpu):
    return t.ot.alloc_mem(_arg(cpu, 1))


def _ot_free_mem(t, cpu):
    t.ot.free_mem(_arg(cpu, 1))
    return kOTNoError


def _ot_enter_interrupt(t, cpu):
    t.ot.enter_interrupt()
    return kOTNoError


def _ot_leave_interrupt(t, cpu):
    t.ot.leave_interrupt()
    return kOTNoError


def _ot_get_user_port_name(t, cpu):
    return t.ot.get_user_port_name_from_portref(_arg(cpu, 1), _arg(cpu, 2))


def _ot_tcp_change_configuration(t, cpu):
    return t.ot.tcp_change_configuration(_arg(cpu, 1), _arg(cpu, 2))


def _ot_noop(t, cpu):
    return kOTNoError


HANDLERS.update({
    # OTClientLib / Apple;Carbon;Networking endpoint core
    "OTInitOpenTransportPriv": _ot_init,
    "OTCreateConfiguration": _ot_create_configuration,
    "OTDestroyConfiguration": _ot_destroy_configuration,
    "OTSetAttributeValue": _ot_set_attribute_value,
    "OTGetActiveConfigID": _ot_get_active_config_id,
    "OTOpenConfigurationsDB": _ot_open_configurations_db,
    "OTCloseConfigurationsDB": _ot_close_configurations_db,
    "OTOpenEndpointPriv": _ot_open_endpoint,
    "OTOpenEndpointInContext": _ot_open_endpoint,
    "OTCloseProvider": _ot_close_provider,
    "OTCloseProviderPriv": _ot_close_provider,
    "OTBind": _ot_bind,
    "OTUnbind": _ot_unbind,
    "OTConnect": _ot_connect,
    "OTListen": _ot_listen,
    "OTAccept": _ot_accept,
    "OTRcvConnect": _ot_rcv_connect,
    "OTSnd": _ot_snd,
    "OTRcv": _ot_rcv,
    "OTCountDataBytes": _ot_count_data_bytes,
    "OTSndDisconnect": _ot_snd_disconnect,
    "OTRcvDisconnect": _ot_rcv_disconnect,
    "OTSndOrderlyDisconnect": _ot_snd_orderly_disconnect,
    "OTRcvOrderlyDisconnect": _ot_rcv_orderly_disconnect,
    "OTInstallNotifier": _ot_install_notifier,
    "OTRemoveNotifier": _ot_remove_notifier,
    "OTSetAsynchronous": _ot_set_asynchronous,
    "OTSetSynchronous": _ot_set_synchronous,
    "OTSetBlocking": _ot_set_blocking,
    "OTSetNonBlocking": _ot_set_non_blocking,
    "OTUseSyncIdleEvents": _ot_use_sync_idle_events,
    "OTCancelSynchronousCalls": _ot_cancel_synchronous_calls,
    "OTLook": _ot_look,
    "OTIdle": _ot_idle,
    "OTGetEndpointState": _ot_get_endpoint_state,
    "OTGetProtAddress": _ot_get_prot_address,
    "OTOptionManagement": _ot_option_management,
    "OTAckSends": _ot_ack_sends,
    "OTDontAckSends": _ot_dont_ack_sends,
    "OTIsAckingSends": _ot_is_acking_sends,
    "OTAsyncOpenEndpointPriv": _ot_noop,
    "OTOpenMapperPriv": _ot_noop,
    # OTClientUtilLib init/exit/memory
    "InitOpenTransportPriv": _ot_init,
    "OTExitPatchPriv": _ot_noop,
    "CloseOpenTransportPriv": _ot_noop,
    "OTFreeMem": _ot_free_mem,
    "OTAllocMemPriv": _ot_alloc_mem,
    "OTGetIndexedPort": _ot_get_user_port_name,
    # OTInetClientLib address resolution
    "OTInetStringToAddress": _ot_inet_string_to_address,
    "OTInitInetAddress": _ot_init_inet_address,
    "OTOpenInternetServicesPriv": _ot_noop,
    "OTInetAddressToName": _ot_inet_address_to_name,
    "OTInetGetInterfaceInfo": _ot_inet_get_interface_info,
    "OTInitDNSAddress": _ot_init_dns_address,
    "OTAsyncOpenInternetServicesPriv": _ot_noop,
    # OTUtilityLib memory/interrupt
    "OTMemzero": _ot_memzero,
    "OTEnterInterrupt": _ot_enter_interrupt,
    "OTLeaveInterrupt": _ot_leave_interrupt,
    "OTStrCopy": _ot_strcopy,
    "OTGetDeviceTypeFromPortRef": _ot_noop,
    "OTMemcpy": _ot_memcpy,
    # OTConfigLib config DB / MacTCP emulation
    "TCPChangeConfiguration": _ot_tcp_change_configuration,
    "OTGetUserPortNameFromPortRef": _ot_get_user_port_name,
    # Apple;Carbon;Networking aliases (same routines, different library)
    "InitOpenTransportInContext": _ot_init,
    "CloseOpenTransportInContext": _ot_noop,
    "OTCloseProvider": _ot_close_provider,
    "OTMemset": _ot_memset,
    "OTInetStringToHost": _ot_inet_string_to_host,
    "OTInetGetSecondaryAddresses": _ot_inet_get_secondary_addresses,
    "NewOTNotifyUPP": _ot_noop,
    "DisposeOTNotifyUPP": _ot_noop,
    "OTAllocMemInContext": _ot_alloc_mem,
    "OTAtomicAdd32": _ot_noop,
    "OTScheduleTimerTask": _ot_noop,
    "OTFree": _ot_free_mem,
    "OTCloneConfiguration": _ot_noop,
    "OTIoctl": _ot_noop,
    "OTCompareAndSwap8": _ot_noop,
    "OTRcvUDErr": _ot_noop,
    "OTIsBlocking": _ot_noop,
    "OTAtomicSetBit": _ot_noop,
    "OTAtomicClearBit": _ot_noop,
    "OTAtomicTestBit": _ot_noop,
    "OTCreateTimerTaskInContext": _ot_noop,
    "OTCreateDeferredTaskInContext": _ot_noop,
    "OTDestroyConfiguration": _ot_destroy_configuration,
    "OTDestroyDeferredTask": _ot_noop,
    "OTDestroyTimerTask": _ot_noop,
    "OTCancelTimerTask": _ot_noop,
    "DisposeOTProcessUPP": _ot_noop,
    "NewOTProcessUPP": _ot_noop,
    "OTAllocInContext": _ot_alloc_mem,
    "OTOpenInternetServicesInContext": _ot_noop,
    "OTSndUData": _ot_noop,
    "OTRcvUData": _ot_noop,
    "OTAsyncOpenInternetServicesInContext": _ot_noop,
    "OTLeaveNotifier": _ot_noop,
    "OTEnterNotifier": _ot_noop,
    "OTLIFODequeue": _ot_noop,
    "OTAsyncOpenEndpointInContext": _ot_noop,
    "OTLIFOEnqueue": _ot_noop,
    "OTLIFOStealList": _ot_noop,
    "OTScheduleDeferredTask": _ot_noop,
})



_QUICKTIME_SYMBOLS = frozenset({
    'DisposeMovie', 'CloseMovieFile', 'NewMovieFromFile', 'OpenMovieFile', 'GetMovieDuration',
    'GetMoviesError', 'MCDoAction', 'GetMovieTimeScale', 'EnterMovies', 'GetMovieTimeBase',
    'UpdateMovieResource', 'CreateMovieFile', 'AddMovieResource', 'GetTrackMedia',
    'GetMediaHandlerDescription', 'GetMovieTrackCount', 'GetMovieIndTrack', 'MoviesTask', 'GetTrackEnabled',
    'SetTrackEnabled', 'GetMovieBox', 'StartMovie', 'ExitMovies', 'CDSequenceEnd', 'SetMovieBox',
    'NewMovieController', 'DisposeMovieController', 'GetMoviePict', 'GetMaxCompressionSize', 'NewMovieTrack',
    'NewTrackMedia', 'GetMediaDuration', 'BeginMediaEdits', 'EndMediaEdits', 'AddMediaSample',
    'InsertMediaIntoTrack', 'GetTrackMovie', 'SCRequestSequenceSettings', 'SCGetInfo', 'SCSetInfo',
    'GetTrackNextInterestingTime', 'GetTrackDuration', 'GetTrackOffset', 'GetMediaTimeScale',
    'SCCompressSequenceBegin', 'SCCompressSequenceFrame', 'SCCompressSequenceEnd', 'SetMovieGWorld',
    'SetMovieTimeScale', 'GetUserData', 'GetMovieUserData', 'IsMovieDone', 'PrerollMovie', 'GetMovieTime',
    'SetMovieRate', 'SetMovieVolume', 'GetTrackID', 'GetTrackDataSize', 'DecompressSequenceBeginS',
    'NewTimeBase', 'SetTimeBaseValue', 'DecompressSequenceFrameWhen', 'QTDisposeAtomContainer',
    'SetTimeBaseRate', 'QTNewAtomContainer', 'CDSequenceSetTimeBase', 'CDSequenceNewDataSource',
    'CDSequenceSetSourceData', 'MakeImageDescriptionForPixMap', 'QTInsertChild', 'GetMovieRate',
    'SetMovieActive', 'StopMovie', 'GoToBeginningOfMovie', 'CountUserDataType', 'SCRequestImageSettings',
    'CompressSequenceBegin', 'CompressSequenceFrame', 'MCDraw', 'MCIdle', 'MCSetControllerPort',
    'MCSetVisible', 'MCGetIndMovie', 'GetTrackDimensions', 'GraphicsExportSetInputPicture',
    'GetMoviePosterPict', 'MCGetCurrentTime', 'GraphicsExportGetCompressionQuality',
    'GraphicsExportSetTargetDataSize', 'GraphicsExportSetOutputFileTypeAndCreator', 'AddUserDataText',
    'GraphicsExportGetTargetDataSize', 'GraphicsExportSetInputGWorld', 'GraphicsExportRequestSettings',
    'GetMovieDataSize', 'AddUserData', 'QTCopyAtom', 'GraphicsExportDoExport',
    'GraphicsExportGetDefaultFileNameExtension', 'GraphicsExportGetOutputFileTypeAndCreator',
    'RemoveUserData', 'GraphicsExportSetOutputFile', 'SetMediaTimeScale', 'SetTrackOffset',
    'GraphicsExportSetCompressionQuality', 'GetUserDataText', 'LoadMovieIntoRam', 'UpdateMovie',
    'MCActivate', 'MCSetActionFilterWithRefCon', 'MCMovieChanged', 'SetMovieTime', 'MCClick',
    'GetMovieVolume', 'GetMoviePosterTime', 'MCSetMovie', 'MCSetClip', 'ConvertTimeScale',
    'MCSetControllerAttached', 'SetMoviePreferredRate', 'MCPositionController', 'GetMovieActive',
    'GetMoviePreferredRate', 'MCGetVisible', 'ClearMoviesStickyError', 'GoToEndOfMovie',
    'PutMovieIntoHandle', 'SetMovieActiveSegment', 'GetMovieActiveSegment', 'NewMovieFromHandle',
    'HasMovieChanged', 'SetIdentityMatrix', 'SetMovieTimeValue', 'GetMediaSample', 'TrackTimeToMediaTime',
    'DecompressImage', 'StandardGetFilePreview', 'SetImageDescriptionCTable', 'TransformRect',
    'MCSetControllerBoundsRect', 'GetMediaHandler', 'MCGetControllerBoundsRect', 'ConvertFileToMovieFile',
    'CompressImage', 'GetMovieNextInterestingTime', 'DisposeCallBack', 'CallMeWhen', 'NewCallBack',
    'NewMovieFromScrap', 'PutMovieOnScrap', 'SetTimeBaseFlags', 'SetMovieMatrix', 'MCIsPlayerEvent',
    'GetMovieColorTable', 'NewMovieFromDataFork', 'FDecompressImage', 'GetImageDescriptionCTable',
    'MakeThumbnailFromPixMap', 'GetCompressedPixMapInfo', 'DecompressSequenceBegin',
    'DecompressSequenceFrame', 'RectMatrix', 'MediaHasCharacteristic', 'GetMovieGWorld',
    'GetTrackDisplayBoundsRgn', 'DeleteMovieFile', 'GetMovieIndTrackType', 'GetTrackUserData',
    'DisposeCodecNameList', 'CompressPicture', 'MCGetControllerPort', 'GetCodecNameList', 'GetCodecInfo',
    'DrawTrimmedPicture', 'SetCompressedPixMapInfo', 'StdPix', 'CustomGetFilePreview', 'AddFilePreview',
    'SetDSequenceMatrix', 'SetDSequenceAccuracy', 'GetMatrixType', 'TranslateMatrix', 'InverseMatrix',
    'MediaSetHandlerCapabilities', 'SetMovieDisplayClipRgn', 'GetMovieDisplayBoundsRgn', 'GetMovieMatrix',
    'GetMovieTrack', 'GetMediaTrack', 'GetMediaSampleDescriptionCount', 'GetMediaSampleReference',
    'GetUserDataItem', 'SetMovieProgressProc', 'GetMovieSelection', 'SCSetTestImagePixMap',
    'MovieExportSetSampleDescription', 'GetMediaSampleDescription', 'MovieExportToHandle',
    'SetDSequenceMask', 'GetMoviePreviewMode', 'GetMovieDisplayClipRgn', 'SetMoviePreviewTime',
    'SetMoviePosterTime', 'FlattenMovie', 'GetMovieSegmentDisplayBoundsRgn', 'SetMoviePlayHints',
    'MCSetActionFilter', 'MCGetWindowRgn', 'DisposeTrackMedia', 'MovieImportDoUserDialog',
    'SetSequenceProgressProc', 'AlignWindow', 'MCEnableEditing', 'DragAlignedGrayRgn', 'ScaleMovieSegment',
    'AddTextSample', 'EndFullScreen', 'BeginFullScreen', 'GetMediaSampleCount', 'CancelCallBack',
    'MakeImageDescriptionForEffect', 'SetMovieColorTable', 'GetMoviePreferredVolume',
    'MCGetControllerBoundsRgn', 'PtInTrack', 'GetSoundMediaBalance', 'GetTrackLayer', 'GetTrackVolume',
    'SetMovieDrawingCompleteProc', 'MCGetClip', 'MCGetControllerInfo', 'MCIsControllerAttached',
    'GetTrackMovieBoundsRgn', 'SetSoundMediaBalance', 'NANewNoteChannel', 'NAPlayNote',
    'NADisposeNoteChannel', 'FCompressImage', 'FCompressPictureFile', 'ConvertMovieToFile',
    'GraphicsImportSaveAsPicture', 'GraphicsImportGetNaturalBounds', 'GraphicsImportSetClip',
    'GraphicsImportDraw', 'GraphicsImportSetBoundsRect', 'GraphicsImportSetGWorld',
    'GetGraphicsImporterForFile', 'MediaGetName',
})
for _name in _QUICKTIME_SYMBOLS:
    HANDLERS.setdefault(_name, _no_op)


def _trace_enabled() -> bool:
    return bool(os.environ.get("MACRT_PPC_TRACE"))


def _dynamic_method_result(t, cpu, info: ImportInfo) -> int | None:
    """Result for a synthesized data symbol's generic method stub, or
    None when ``info`` is not one.  The stub stands in for the missing
    fragment's methods, which return a status in r3 and fill simple
    out-pointers: RealPlayer's init call (this in r3, the address of
    its global-object variable in r4) expects the synthesized object
    stored through r4, its query call (r4 null, the variable's
    address in r5) expects a result block whose +4 word is that
    object, which it then dispatches on, and a dispatch on the object
    (this in r3, a small code in r4) expects an object back, since
    callers keep the result and dispatch on its fields.  Returning a
    bare 0 left the variable null, so a later dispatch branched
    through a null descriptor field.  Calls that pass a small code in
    r3 with a size in r4 are status calls: they keep the bare 0 and
    nothing is written through the size."""
    if info.library or not info.name.endswith("#method"):
        return None
    cache = getattr(t.process, "ppc_dynamic_data_symbols", None) or {}
    block = cache.get(info.name[:-len("#method")])
    if not block:
        return None
    descriptor = t.mem.r32(block)

    def fill(ptr):
        if 0x1000 <= ptr < 0x1000000 and t.mem.r32(ptr) == 0:
            t.mem.w32(ptr, descriptor)

    this_arg = _arg(cpu, 1)
    arg4 = _arg(cpu, 2)
    arg5 = _arg(cpu, 3)
    if this_arg in (descriptor, block):
        # A dispatch (small code in r4) returns a fresh object whose
        # fields lead back to the descriptor: callers keep the result
        # as the object, dispatch on its fields, and may dispose of
        # it, so it must not be the descriptor block itself -- guest
        # cleanup writes through the result and would corrupt the
        # descriptor the next dispatch reads.  An init call (a
        # variable address in r4) fills the variable instead.
        if arg4 < 0x10000:
            obj = t.process.heap.new_ptr(4096, clear=True)
            if not obj:
                return this_arg
            for at in range(obj, obj + 4096, 4):
                t.mem.w32(at, block)
            return obj
        fill(arg4)
        return 0
    if this_arg == 0 and arg4 >= 0x10000 and arg5 >= 0x1000:
        fill(arg4)
        return 0
    if this_arg < 0x10000 and arg4 == 0 and arg5 >= 0x1000:
        fill(arg5)
        return block
    return 0


def dispatch_import(t, cpu, info: ImportInfo) -> int | None:
    """Call the import at a synthesized stub.  ``t`` is the Runner.
    Returns the value for r3, or None to stop the run cleanly."""
    if info.is_exit:
        return None
    if _trace_enabled():
        regs = " ".join(f"r{n}={cpu.r(n):#x}" for n in range(3, 11))
        print(f"PPCIMPORT {info.library}:{info.name} {regs} lr={cpu.lr:#x}",
              flush=True)
    handler = HANDLERS.get(info.name)
    if handler is None:
        dynamic = _dynamic_method_result(t, cpu, info)
        if dynamic is not None:
            if _trace_enabled():
                print(f"PPCRESULT {info.library}:{info.name} -> {dynamic}",
                      flush=True)
            return dynamic & 0xFFFFFFFF
        seen = getattr(t.process, "ppc_import_seen", None)
        if seen is None:
            seen = t.process.ppc_import_seen = set()
        key = (info.library, info.name)
        if key not in seen:
            seen.add(key)
            log.warning("unimplemented PPC import: %s:%s (returning 0)",
                        info.library, info.name)
        return 0
    try:
        result = handler(t, cpu)
    except Exception as exc:
        # A killed process must stay killed: swallowing ProcessKilled
        # would turn a survey shutdown inside ModalDialog into a fake
        # DisposeDialog/ExitToShell sequence.
        from ..toolbox.events import ProcessKilled
        if isinstance(exc, ProcessKilled):
            raise
        log.exception("PPC import %s:%s raised", info.library, info.name)
        return 0
    if _trace_enabled():
        print(f"PPCRESULT {info.library}:{info.name} -> {result}", flush=True)
    return None if result is None else result & 0xFFFFFFFF
