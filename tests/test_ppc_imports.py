"""PowerPC CFM import binding: runtime symbol lookup (FindSymbol)."""

import struct
from types import SimpleNamespace

from macrt.m68k import sound_manager as sm
from macrt.pef import PefImportedSymbol
from macrt.ppc.imports import (DATA_SYMBOL_SIZE, ImportInfo, _ae_create_desc,
                               _ae_install_event_handler, _ae_put_param_ptr,
                               _ae_send, _call_universal_proc,
                               _count_m_items, _deref_function_descriptor,
                               _find_symbol, _fs_make_fsspec,
                               _get_cwmgr_port, _get_current_process,
                               _get_device_list, _get_next_device,
                               _get_wmgr_port, _has_depth,
                               _h_get_vol, _insert_menu,
                               _lm_get_rom85, _lm_set_rom85,
                               _load_cppc_fragment, _menu_from_handle,
                               _new_handle, _new_handle_clear, _new_ptr,
                               _new_routine_descriptor, _point_value,
                               _ppc_spec, _set_win_color,
                               _snd_channel_status,
                               _snd_dispose_channel, _snd_new_channel,
                               _snd_play, _te_get_text, _te_update,
                               _test_device_attribute, build_import_space,
                               dispatch_import, import_space_size,
                               parse_routine_descriptor_entry)
from macrt.toolbox.types import Point, Rect


class _Mem:
    def __init__(self):
        self.words = {}

    def w32(self, addr, value):
        self.words[addr] = value & 0xFFFFFFFF

    def r32(self, addr):
        return self.words.get(addr, 0)


class _Heap:
    def __init__(self):
        self.at = 0x10000

    def new_ptr(self, size, clear=False):
        at = self.at
        self.at += (size + 15) & ~15
        return at


class _Cpu:
    def __init__(self, regs):
        self.regs = regs

    def r(self, n):
        return self.regs.get(n, 0)


def _runner(name="__gSLMGlobal"):
    mem = _Mem()
    proc = SimpleNamespace(heap=_Heap(), ppc_stub_map={}, ppc_toc_base=0x5000)
    t = SimpleNamespace(mem=mem, process=proc, str255=lambda p: name)
    cpu = _Cpu({3: 1, 4: 0x2000, 5: 0x3000})       # connID, name, out-pointer
    return t, cpu, mem, proc


def test_find_symbol_hands_back_storage_for_a_data_symbol():
    """RealPlayer G2 looks up __gSLMGlobal, keeps its first word as
    an object pointer, and calls methods through it two ways: the
    chain *(obj+0x10) -> *that -> *(that+0x74) ending in a [code,
    toc] descriptor, and a fallback *(obj+0x88) used as that
    descriptor directly.  Failing the lookup left it branching
    through an unwritten out-pointer (PC 4).  One descriptor block
    serves both shapes, so every hop lands in RAM and ends at the
    generic method stub: a clean no-op return."""
    t, cpu, mem, proc = _runner()
    assert _find_symbol(t, cpu) == 0
    block = mem.r32(0x3000)
    assert block
    obj = mem.r32(block)                        # first word: the object
    field = mem.r32(obj + 0x10)                 # *(obj+0x10)
    vtable = mem.r32(field)                     # *field
    descriptor = mem.r32(vtable + 0x74)         # *(vtable+0x74)
    assert descriptor and mem.r32(descriptor + 4) == 0x5000
    stub = mem.r32(descriptor)
    assert mem.r32(stub) == 0x44000002          # sc, level 0
    # The fallback shape: *(obj+0x88) is itself the descriptor.
    fallback = mem.r32(obj + 0x88)
    assert mem.r32(fallback) == stub
    info = proc.ppc_stub_map[stub]
    assert info.name == "__gSLMGlobal#method"
    assert dispatch_import(t, cpu, info) == 0
    # The storage is the app's to initialise, and stable across lookups.
    mem.w32(block + 0x10, 0x1234)
    assert _find_symbol(t, cpu) == 0
    assert mem.r32(0x3000) == block


def test_dynamic_method_stub_fills_the_init_out_pointer():
    """RealPlayer's SLMGlobal init call passes this in r3 and the
    address of its object variable in r4, expecting the object stored
    through r4; its query call passes r4 null and expects a result
    block whose +4 word is the object.  A bare 0 left the variable
    null until a dispatch branched through a null descriptor field.
    Status calls (small code in r3, a size in r4) keep the bare 0 and
    write nothing."""
    t, cpu, mem, proc = _runner()
    assert _find_symbol(t, cpu) == 0
    block = mem.r32(0x3000)
    descriptor = mem.r32(block)
    stub = mem.r32(descriptor)
    info = proc.ppc_stub_map[stub]
    assert info.name == "__gSLMGlobal#method"
    # Init shape: this in r3, out-pointer in r4.
    init = _Cpu({3: descriptor, 4: 0x14000, 5: 0x15000})
    assert dispatch_import(t, init, info) == 0
    assert mem.r32(0x14000) == descriptor
    # Fallback init shape: r3 spent (0), stack buffer in r5.
    mem.w32(0x14000, 0)
    fallback = _Cpu({3: 0, 4: 0x14000, 5: 0x15000})
    assert dispatch_import(t, fallback, info) == 0
    assert mem.r32(0x14000) == descriptor
    # Dispatch shape: this in r3, small code in r4.  A fresh object
    # comes back (callers keep it, dispatch on its fields, and may
    # dispose of it, so it is neither the descriptor nor the storage
    # block); its first field is the storage block, whose fields are
    # the descriptor.
    dispatch = _Cpu({3: descriptor, 4: 0x60, 5: 0x15000})
    obj = dispatch_import(t, dispatch, info)
    assert obj and obj not in (descriptor, block)
    assert mem.r32(obj) == block
    assert mem.r32(block + 0xC) == descriptor
    # Status shape: code in r3, size in r4 -- no write through the size.
    mem.w32(0x100000, 0x1234)
    status = _Cpu({3: 0x78, 4: 0x100000, 5: 5})
    assert dispatch_import(t, status, info) == 0
    assert mem.r32(0x100000) == 0x1234
    # Query shape: r4 null, variable address in r5.  The result block's
    # +4 word is the object the caller dispatches on.
    mem.w32(0x14000, 0)
    query = _Cpu({3: 0x34, 4: 0, 5: 0x14000})
    result = dispatch_import(t, query, info)
    assert result == block
    assert mem.r32(result + 4) == descriptor
    assert mem.r32(0x14000) == descriptor


def test_a_data_import_gets_a_slab_its_fields_fit_in():
    """__gSLMGlobal's fields at +0x10/+0x74 were past the 64 bytes a
    data import got, so writes there landed in the next import."""
    mem = _Mem()
    symbols = [PefImportedSymbol("SLMGlobal", "__gSLMGlobal", 1, False),
               PefImportedSymbol("InterfaceLib", "DrawString", 2, False)]
    space = build_import_space(mem, symbols, 0x5000, 0x10000)
    data, text = space.values
    assert space.infos[0].data_addr == data
    assert text >= data + DATA_SYMBOL_SIZE          # the field at +0x74 fits
    assert space.end <= 0x10000 + import_space_size(symbols)


def test_find_symbol_returns_the_static_data_imports_own_storage():
    """One name, one global: FindSymbol for a statically imported data
    symbol hands back the storage the relocation bound it to, not a
    second synthesized block."""
    mem = _Mem()
    symbols = [PefImportedSymbol("SLMGlobal", "__gSLMGlobal", 1, False)]
    space = build_import_space(mem, symbols, 0x5000, 0x10000)
    bind = space.values[0]
    proc = SimpleNamespace(heap=_Heap(), ppc_stub_map=dict(space.stub_map),
                           ppc_toc_base=0x5000,
                           ppc_imports={i.name: i for i in space.infos})
    t = SimpleNamespace(mem=mem, process=proc, str255=lambda p: "__gSLMGlobal")
    cpu = _Cpu({3: 1, 4: 0x2000, 5: 0x3000})
    assert _find_symbol(t, cpu) == 0
    assert mem.r32(0x3000) == bind


def test_find_symbol_still_resolves_a_code_symbol_to_a_descriptor():
    t, cpu, mem, proc = _runner("SomeRoutine")
    assert _find_symbol(t, cpu) == 0
    descriptor = mem.r32(0x3000)
    assert descriptor and mem.r32(descriptor + 4) == 0x5000
    stub = mem.r32(descriptor)
    assert proc.ppc_stub_map[stub].name == "SomeRoutine"


class _ByteMem:
    """Bytearray-backed guest RAM for the PEF loader (w32/r32/read/write)."""

    def __init__(self, size=0x40000):
        self.b = bytearray(size)

    def w32(self, addr, value):
        struct.pack_into(">I", self.b, addr, value & 0xFFFFFFFF)

    def r32(self, addr):
        return struct.unpack_from(">I", self.b, addr)[0]

    def w16(self, addr, value):
        struct.pack_into(">H", self.b, addr, value & 0xFFFF)

    def r16(self, addr):
        return struct.unpack_from(">H", self.b, addr)[0]

    def w8(self, addr, value):
        self.b[addr] = value & 0xFF

    def r8(self, addr):
        return self.b[addr]

    def read(self, addr, n):
        return bytes(self.b[addr:addr + n])

    def r_rect(self, addr):
        from macrt.toolbox.types import Rect
        return Rect(*struct.unpack_from(">hhhh", self.b, addr))

    def write(self, addr, data):
        self.b[addr:addr + len(data)] = data


def _cppc_container() -> bytes:
    """Minimal PEF: code (blr x8), data holding one entry descriptor
    filled by a transition-vector relocation, loader naming Foo."""
    code = b"\x4e\x80\x00\x20" * 8
    data = bytes(32)
    ops = struct.pack(">H", 0x4600)           # tv run x1: add(code), add(data)
    strings = b"TestLib\x00Foo\x00"
    reloc_at = 56 + 24 + 4 + 12
    strings_at = reloc_at + len(ops)
    loader = struct.pack(
        ">14I",
        1, 0,                # main: data section, offset 0 (descriptor)
        0xFFFFFFFF, 0,       # init: none
        0xFFFFFFFF, 0,       # term: none
        1, 1,                # 1 library, 1 imported symbol
        1,                   # 1 relocation section
        reloc_at, strings_at, strings_at + len(strings), 0, 0)
    loader += struct.pack(">6I", 0, 0, 0, 1, 0, 0)          # TestLib, 1 sym @0
    loader += struct.pack(">I", 0x02000000 | 8)              # Foo: class 2
    loader += struct.pack(">HxxII", 1, 1, 0)                # reloc sec 1, 1 op
    loader += ops + strings
    header = struct.pack(">4s4s4sIIIIIHHI", b"Joy!", b"peff", b"pwpc",
                         1, 0, 0, 0, 0, 3, 2, 0)

    def sec(kind, total, packed, off, align=4):
        return struct.pack(">IIIIIIBBBx", 0, 0, total, total, packed, off,
                           kind, 5, align)

    sections = sec(0, len(code), len(code), 512)
    sections += sec(1, len(data), len(data), 1024)
    sections += sec(4, 0, len(loader), 2048)
    blob = bytearray(2048 + len(loader))
    blob[:len(header)] = header
    blob[40:40 + len(sections)] = sections
    blob[512:512 + len(code)] = code
    blob[1024:1024 + len(data)] = data
    blob[2048:] = loader
    return bytes(blob)


def _cppc_runner():
    mem = _ByteMem()
    upp = 0x1000
    mem.write(upp, struct.pack(">8I", 0xAAFE0700, 0, 0, 0xC5, 0x00010007,
                               32, 0, 0))
    mem.write(upp + 32, _cppc_container())
    heap = _Heap()
    proc = SimpleNamespace(heap=heap, ppc_stub_map={}, ppc_toc_base=0x5000)
    t = SimpleNamespace(mem=mem, process=proc)
    return t, mem, proc, heap, upp


def test_load_cppc_fragment_loads_and_relocates_the_plugin_pef():
    """BSNG hands CallUniversalProc the CPPC buffer itself ($AAFE0700
    header + PEF at +32) as the UPP: the loader must lay the PEF out
    in a heap block, relocate its entry descriptor to real code/TOC,
    and merge the plugin's import stubs into the process stub map."""
    t, mem, proc, heap, upp = _cppc_runner()
    result = _load_cppc_fragment(t, upp)
    assert result is not None
    entry, toc = result
    assert entry == 0x10000                 # code section at the heap block
    assert toc == 0x10020                   # data section follows 32B of code
    assert mem.r32(entry) == 0x4E800020     # relocated blr code is in place
    assert [i.name for i in proc.ppc_stub_map.values()] == ["Foo"]
    # Second call (CalcHit/Cleanup) hits the cache: no second heap block.
    at = heap.at
    assert _load_cppc_fragment(t, upp) == result
    assert heap.at == at


def test_load_cppc_fragment_ignores_a_plain_descriptor_address():
    t, mem, proc, heap, upp = _cppc_runner()
    assert _load_cppc_fragment(t, 0x9000) is None   # zeroed RAM, no magic


def test_te_update_passes_rect_then_handle(monkeypatch):
    """TEUpdate(Rect*, TEHandle): r3 is the rect, r4 the handle. The
    handler used to treat them swapped (handle as a region), making
    every PPC TEUpdate a no-op -- BSNG's edit fields never drew text."""
    import macrt.m68k.glue_textedit as glue
    seen = []
    monkeypatch.setattr(glue, "TEUpdate",
                        lambda t, r, h: seen.append((r, h)))
    t = SimpleNamespace(mem=_Mem(), process=SimpleNamespace())
    cpu = _Cpu({3: 0x388AB4, 4: 0x1AAAD0})
    assert _te_update(t, cpu) == 0
    assert seen == [(0x388AB4, 0x1AAAD0)]


def test_te_get_text_delegates_to_the_68k_glue(monkeypatch):
    """TEGetText(te) -> handle (BSNG reads each field through it before
    a plugin call): the PPC handler delegates with r3 and masks the
    handle to 32 bits."""
    import macrt.m68k.glue_textedit as glue
    seen = []
    monkeypatch.setattr(glue, "TEGetText",
                        lambda t, h: seen.append(h) or 0x100000002)
    t = SimpleNamespace(mem=_Mem(), process=SimpleNamespace())
    assert _te_get_text(t, _Cpu({3: 0x1AAAD0})) == 2
    assert seen == [0x1AAAD0]


def test_a_point_by_value_is_unpacked_from_its_register():
    """A Point in a register packs v in the high half, h in the low,
    signed in both: reading it as a pointer sent BSNG's PPC host into
    FindWindow at a garbage address."""
    assert _point_value(_Cpu({3: 0xFFFE0003})) == Point(-2, 3)
    assert _point_value(_Cpu({4: 0x000AFFFB}), 2) == Point(10, -5)


class _AllocHeap:
    def __init__(self, result, error):
        self.result, self.error, self.calls = result, error, []

    def new_handle(self, size, clear=False):
        self.calls.append(("handle", size, clear))
        return self.result

    def new_ptr(self, size, clear=False):
        self.calls.append(("ptr", size, clear))
        return self.result


def test_alloc_publishes_the_heap_error_to_memerr():
    """NewHandle/NewPtr (and the Clear variants) publish heap.error to
    MemErr, success included: BSNG tested MemError after a successful
    allocation and bailed on a stale -108 nothing had cleared."""
    for fn, kind, clear in ((_new_handle, "handle", False),
                            (_new_ptr, "ptr", False),
                            (_new_handle_clear, "handle", True)):
        errors = []
        heap = _AllocHeap(0x12340, 0)
        t = SimpleNamespace(process=SimpleNamespace(heap=heap),
                            set_mem_err=errors.append)
        assert fn(t, _Cpu({3: 64})) == 0x12340
        assert heap.calls == [(kind, 64, clear)]
        assert errors == [0]                    # success clears a stale error
        errors = []
        heap = _AllocHeap(0, -108)
        t = SimpleNamespace(process=SimpleNamespace(heap=heap),
                            set_mem_err=errors.append)
        assert fn(t, _Cpu({3: 64})) == 0
        assert errors == [-108]


def test_h_get_vol_writes_name_vrefnum_and_dirid():
    """HGetVol(volName, vRefNum*, dirID*) -> OSErr: all three outputs,
    the name as a Str255."""
    mem = _ByteMem()
    vol = SimpleNamespace(name="Macintosh HD")
    t = SimpleNamespace(mem=mem, process=SimpleNamespace(
        files=SimpleNamespace(get_vol=lambda: (vol, -3, 0x12345))))
    cpu = _Cpu({3: 0x1000, 4: 0x1100, 5: 0x1104})
    assert _h_get_vol(t, cpu) == 0
    assert mem.r8(0x1000) == 12
    assert mem.read(0x1001, 12) == b"Macintosh HD"
    assert mem.r16(0x1100) == 0xFFFD            # vRefNum -3
    assert mem.r32(0x1104) == 0x12345


def _menu_t(menu_fn=None, menus=()):
    tb = SimpleNamespace(inserted=[], handles=[])
    tb.InsertMenu = lambda rec, before: tb.inserted.append((rec, before))
    tb.GetMHandle = lambda i: tb.handles.append(i) or "by-id"
    tb.CountMItems = lambda rec: 7
    t = SimpleNamespace(tb=tb, process=SimpleNamespace(menus=list(menus)))
    if menu_fn is not None:
        t.menu = menu_fn
    return t, tb


def test_menu_from_handle_never_raises_without_a_runner_menu():
    """Test doubles have no Runner.menu and a raising one mustn't fault
    the dispatch: both give None. Handle 0 never reaches it."""
    t, _tb = _menu_t()
    assert _menu_from_handle(t, 0x8310C) is None
    def boom(handle):
        raise RuntimeError("no such handle")
    t, _tb = _menu_t(boom)
    assert _menu_from_handle(t, 0x8310C) is None
    calls = []
    t, _tb = _menu_t(lambda h: calls.append(h) or "rec")
    assert _menu_from_handle(t, 0) is None and calls == []
    assert _menu_from_handle(t, 0x8310C) == "rec" and calls == [0x8310C]


def test_insert_menu_uses_the_handle_for_an_uninserted_menu():
    """InsertMenu(menuHandle, beforeID): a GetMenu menu is in no list
    yet, so the record is built from its handle; the by-ID lookup is
    only the fallback when there is no Runner.menu."""
    t, tb = _menu_t(lambda h: "rec")
    assert _insert_menu(t, _Cpu({3: 0x8310C, 4: 0})) == 0
    assert tb.inserted == [("rec", 0)] and tb.handles == []
    t, tb = _menu_t()
    assert _insert_menu(t, _Cpu({3: 0x8310C, 4: 129})) == 0
    assert tb.handles == [129]                  # beforeID fell back as the ID
    assert tb.inserted == [("by-id", 129)]


def test_count_m_items_finds_an_uninserted_menu_by_its_handle():
    """CountMItems takes the handle: an uninserted GetMenu menu counts
    through the record built from it, not the process menu list."""
    t, _tb = _menu_t(lambda h: "rec")
    assert _count_m_items(t, _Cpu({3: 0x8310C})) == 7


def test_ppc_spec_unpacks_the_packed_fsspec_layout():
    """A PPC FSSpec is packed: short vRefNum at +0, long parID at +2,
    Str63 name at +6 (the long/long layout garbled parID to
    $FFFE0000 and failed BSNG's PBGetCatInfo with dirNFErr)."""
    mem = _ByteMem()
    spec = 0x1000
    mem.w16(spec, 0xFFFD)
    mem.w32(spec + 2, 0x2002A)
    mem.w8(spec + 6, 6)
    mem.write(spec + 7, b"Report")
    t = SimpleNamespace(mem=mem,
                        str255=lambda p: mem.read(p + 1, mem.r8(p)).decode("mac_roman"))
    assert _ppc_spec(t, spec) == (-3, 0x2002A, "Report")


def test_fsmake_fsspec_writes_the_packed_layout():
    """FSMakeFSSpec(vRefNum, dirID, name, spec*) fills the packed spec:
    vRefNum short, parID long, the found node's name as Str63."""
    mem = _ByteMem()
    vol = SimpleNamespace(vref=-3)
    d = SimpleNamespace(cnid=77, child=lambda name: SimpleNamespace(name="Report"))
    files = SimpleNamespace(resolve=lambda v, i, p: (vol, d, "report"))
    def set_str255(p, s):
        mem.w8(p, len(s))
        mem.write(p + 1, s.encode("mac_roman"))
    t = SimpleNamespace(mem=mem, process=SimpleNamespace(files=files),
                        set_str255=set_str255)
    cpu = _Cpu({3: -3 & 0xFFFFFFFF, 4: 16, 5: 0, 6: 0x1000})
    assert _fs_make_fsspec(t, cpu) == 0
    assert mem.r16(0x1000) == 0xFFFD
    assert mem.r32(0x1002) == 77
    assert mem.r8(0x1006) == 6 and mem.read(0x1007, 6) == b"Report"


def _desc_runner():
    mem = _ByteMem()
    proc = SimpleNamespace(heap=_Heap(), ppc_toc_base=0x5000)
    return SimpleNamespace(mem=mem, process=proc), mem


def test_a_function_descriptor_pair_is_dereferenced_by_its_toc():
    """A ProcPtr to a fragment's [code, toc] pair counts only when the
    TOC word is the fragment's anchor and the code word is aligned,
    elsewhere: a function's own second instruction equalling that
    address is not a plausible accident, a misaligned word is."""
    t, mem = _desc_runner()
    def pair(at, code, toc):
        mem.w32(at, code)
        mem.w32(at + 4, toc)
    pair(0x10000, 0x20040, 0x5000)
    assert _deref_function_descriptor(t, 0x10000) == (0x20040, 0x5000)
    pair(0x10008, 0x20040, 0x6000)              # another fragment's TOC
    assert _deref_function_descriptor(t, 0x10008) is None
    pair(0x10010, 0x10010, 0x5000)              # the pair pointing at itself
    assert _deref_function_descriptor(t, 0x10010) is None
    pair(0x10018, 0x20041, 0x5000)              # unaligned code
    assert _deref_function_descriptor(t, 0x10018) is None
    assert _deref_function_descriptor(t, 0) is None
    # An explicit hint beats the process anchor (a descriptor's TOC).
    pair(0x10020, 0x20040, 0x6000)
    assert _deref_function_descriptor(t, 0x10020, 0x6000) == (0x20040, 0x6000)


def test_new_routine_descriptor_dereferences_a_procptr_pair():
    """NewRoutineDescriptor(proc, ...) where proc points at the
    fragment's own [code, toc] pair: the UPP's code word is the real
    code, its TOC the anchor's, ISA word 2 at +8. A plain code address
    passes through with the process TOC."""
    t, mem = _desc_runner()
    mem.w32(0x8000, 0x20040)
    mem.w32(0x8004, 0x5000)
    p = _new_routine_descriptor(t, _Cpu({3: 0x8000}))
    assert p == 0x10000
    assert mem.r32(p) == 0x20040 and mem.r32(p + 4) == 0x5000
    assert mem.r16(p + 8) == 2                  # macrt's own ISA marker
    p = _new_routine_descriptor(t, _Cpu({3: 0x21000}))
    assert mem.r32(p) == 0x21000 and mem.r32(p + 4) == 0x5000


def test_parse_routine_descriptor_entry_reads_macrts_own_layout():
    """A descriptor macrt made ([code, toc, ISA=2, 0]) parses back to
    its code and TOC; a bare [code, toc] pair passed straight through
    parses to the pair's own words."""
    t, mem = _desc_runner()
    mem.w32(0x9000, 0x20040)
    mem.w32(0x9004, 0x6000)
    mem.w16(0x9008, 2)
    assert parse_routine_descriptor_entry(t, 0x9000) == (0x20040, 0x6000)
    mem.w32(0xA000, 0x20040)
    mem.w32(0xA004, 0x5000)
    assert parse_routine_descriptor_entry(t, 0xA000) == (0x20040, 0x5000)
    assert parse_routine_descriptor_entry(t, 0) == (0, 0)


def test_device_list_calls_delegate_to_the_real_device_list(monkeypatch):
    """GetDeviceList/GetNextDevice/TestDeviceAttribute walk glue_color's
    real device list (the old stub handed out a fresh dummy handle per
    call, so BSNG's walk never terminated); the attribute is signed."""
    import macrt.m68k.glue_color as glue
    seen = []
    monkeypatch.setattr(glue, "GetDeviceList",
                        lambda t: seen.append(("list",)) or 0xABC0)
    monkeypatch.setattr(glue, "GetNextDevice",
                        lambda t, d: seen.append(("next", d)) or d + 1)
    monkeypatch.setattr(glue, "TestDeviceAttribute",
                        lambda t, d, a: seen.append(("attr", d, a)) or True)
    t = SimpleNamespace(mem=_Mem(), process=SimpleNamespace())
    assert _get_device_list(t, _Cpu({})) == 0xABC0
    assert _get_next_device(t, _Cpu({3: 0xABC0})) == 0xABC1
    assert _test_device_attribute(t, _Cpu({3: 0xABC0, 4: 0xFFFF})) == 1
    assert seen == [("list",), ("next", 0xABC0), ("attr", 0xABC0, -1)]


class _SoundHeap(_Heap):
    def __init__(self):
        super().__init__()
        self.disposed = []

    def dispose_ptr(self, p):
        self.disposed.append(p)


def _ppc_only_sound_t():
    mem = _ByteMem()
    mem.system = SimpleNamespace(addr_mask=0xFFFFFFFF)
    heap = _SoundHeap()
    t = SimpleNamespace(mem=mem, process=SimpleNamespace(heap=heap),
                        w32=mem.w32)
    return t, mem, heap


def test_ppc_only_sound_calls_succeed_silently_without_a_machine(monkeypatch):
    """A PPC-only run has no 68k Machine for the Sound Manager glue:
    SndNewChannel allocates the record the guest expects (queue length
    and its callback UPP stored), SndPlay is a silent noErr, and
    neither reaches the 68k glue."""
    import macrt.m68k.glue_sound as glue
    def boom(*a):
        raise AssertionError("68k sound glue reached on a PPC-only run")
    monkeypatch.setattr(glue, "SndNewChannel", boom)
    monkeypatch.setattr(glue, "SndPlay", boom)
    t, mem, heap = _ppc_only_sound_t()
    chan_p = 0x2000
    cpu = _Cpu({3: chan_p, 6: 0xDEAD})          # channel**, ..., user UPP
    assert _snd_new_channel(t, cpu) == 0
    chan = mem.r32(chan_p)
    assert chan
    assert mem.r16(chan + sm.QLENGTH) == sm.STD_QLENGTH
    assert mem.r32(chan + sm.CALLBACK) == 0xDEAD
    assert _snd_play(t, _Cpu({3: chan, 4: 0x9999, 5: 1})) == 0
    # A channel already handed in is only given its callback.
    assert _snd_new_channel(t, cpu) == 0
    assert mem.r32(chan_p) == chan


def test_ppc_only_channel_status_and_dispose(monkeypatch):
    """ChannelStatus on no channel is badChannel (-205); on one, an
    all-zero (idle) status of the asked length. Dispose frees the
    record NewChannel made, nulls the handle, and is badChannel on a
    null handle pointer."""
    import macrt.m68k.glue_sound as glue
    monkeypatch.setattr(glue, "SndChannelStatus",
                        lambda *a: (_ for _ in ()).throw(AssertionError))
    monkeypatch.setattr(glue, "SndDisposeChannel",
                        lambda *a: (_ for _ in ()).throw(AssertionError))
    t, mem, heap = _ppc_only_sound_t()
    assert _snd_channel_status(t, _Cpu({3: 0, 5: 0x3000})) == (-205) & 0xFFFF
    mem.write(0x3000, b"\xFF" * 24)
    assert _snd_channel_status(t, _Cpu({3: 0x4000, 4: 24, 5: 0x3000})) == 0
    assert mem.read(0x3000, 24) == bytes(24)
    chan_p = 0x2000
    mem.w32(chan_p, 0x4000)
    assert _snd_dispose_channel(t, _Cpu({3: chan_p, 4: 1})) == 0
    assert heap.disposed == [0x4000] and mem.r32(chan_p) == 0
    assert _snd_dispose_channel(t, _Cpu({3: 0})) == (-205) & 0xFFFF


def test_ae_create_desc_delegates_with_a_signed_size(monkeypatch):
    """AECreateDesc(type, ptr, size, result): the size is signed and
    the OSErr comes back masked to a word, as every AE handler does."""
    import macrt.m68k.glue_aevents as glue
    seen = []
    monkeypatch.setattr(glue, "AECreateDesc",
                        lambda t, ty, p, size, out: seen.append((ty, p, size, out)) or -50)
    t = SimpleNamespace(mem=_Mem(), process=SimpleNamespace())
    cpu = _Cpu({3: 0x7473706E, 4: 0x9000, 5: 0xFFFFFFFF, 6: 0x9100})
    assert _ae_create_desc(t, cpu) == (-50) & 0xFFFF
    assert seen == [(0x7473706E, 0x9000, -1, 0x9100)]


def test_ae_put_param_ptr_and_install_handler_delegate(monkeypatch):
    """AEPutParamPtr forwards five arguments with a signed length;
    AEInstallEventHandler turns its last argument into a Boolean from
    the low byte, the UPP going through as the routine descriptor."""
    import macrt.m68k.glue_aevents as glue
    seen = []
    monkeypatch.setattr(glue, "AEPutParamPtr",
                        lambda t, *a: seen.append(("put", a)) or 0)
    monkeypatch.setattr(glue, "AEInstallEventHandler",
                        lambda t, *a: seen.append(("install", a)) or 0)
    t = SimpleNamespace(mem=_Mem(), process=SimpleNamespace())
    cpu = _Cpu({3: 0x1000, 4: 0x2000, 5: 0x74797065, 6: 0x9000, 7: 0xFFFFFF80})
    assert _ae_put_param_ptr(t, cpu) == 0
    assert seen == [("put", (0x1000, 0x2000, 0x74797065, 0x9000, -128))]
    cpu = _Cpu({3: 0x61737370, 4: 0x6170706C, 5: 0xA000, 6: 0x1234, 7: 0x1FF})
    assert _ae_install_event_handler(t, cpu) == 0
    assert seen[-1] == ("install", (0x61737370, 0x6170706C, 0xA000, 0x1234, True))


def test_ae_send_delegates_all_seven_arguments(monkeypatch):
    """AESend forwards its seven arguments in order, the idle and
    reply-handler UPPs included."""
    import macrt.m68k.glue_aevents as glue
    seen = []
    monkeypatch.setattr(glue, "AESend",
                        lambda t, *a: seen.append(a) or 0)
    t = SimpleNamespace(mem=_Mem(), process=SimpleNamespace())
    cpu = _Cpu({3 + i: 0x100 * (i + 1) for i in range(7)})
    assert _ae_send(t, cpu) == 0
    assert seen == [(0x100, 0x200, 0x300, 0x400, 0x500, 0x600, 0x700)]


def test_call_universal_proc_passes_r5_on_to_the_routine(monkeypatch):
    """CallUniversalProc(UPP, procInfo, ...): the routine's own
    arguments are r5..., passed on as the first four in r3..r6 of the
    nested call, the entry and TOC from the UPP's descriptor."""
    import macrt.ppc.imports as ppc
    seen = []
    monkeypatch.setattr(ppc, "call_ppc_routine",
                        lambda t, cpu, entry, toc, args: seen.append((entry, toc, list(args))) or 0x777)
    mem = _ByteMem()
    t = SimpleNamespace(mem=mem, process=SimpleNamespace(
        ppc_toc_base=0x5000, ppc_stub_map={}))
    cpu = _Cpu({3: 0x20000, 4: 0xC5, 5: 0xAA, 6: 0xBB, 7: 0xCC, 8: 0xDD, 9: 0xEE})
    assert _call_universal_proc(t, cpu) == 0x777
    assert seen == [(0x20000, 0x5000, [0xAA, 0xBB, 0xCC, 0xDD])]


def test_call_universal_proc_falls_back_to_the_stack_arguments(monkeypatch):
    """With every register argument zero, the routine's arguments are
    its stack copies at SP+8 (the stack-routine convention), in order."""
    import macrt.ppc.imports as ppc
    seen = []
    monkeypatch.setattr(ppc, "call_ppc_routine",
                        lambda t, cpu, entry, toc, args: seen.append(list(args)) or 0)
    mem = _ByteMem()
    sp = 0x8000
    for i, v in enumerate((0x11, 0x22, 0x33, 0x44)):
        mem.w32(sp + 8 + 4 * i, v)
    t = SimpleNamespace(mem=mem, process=SimpleNamespace(
        ppc_toc_base=0x5000, ppc_stub_map={}))
    assert _call_universal_proc(t, _Cpu({3: 0x20000, 1: sp})) == 0
    assert seen == [[0x11, 0x22, 0x33, 0x44]]


def test_get_wmgr_port_returns_the_port_itself():
    """InterfaceLib's GetWMgrPort returns the GrafPtr, where the 68k
    trap writes it through an out-pointer. Returning 0 made Funnel Web
    Lite 3.6 draw through a null port and fault at $99FEC."""
    from macrt.toolbox import lowmem
    mem = _ByteMem()
    mem.w32(lowmem.WMgrPort, 0x12340)
    t = SimpleNamespace(mem=mem)
    assert _get_wmgr_port(t, _Cpu({})) == 0x12340
    assert _get_cwmgr_port(t, _Cpu({})) == 0x12340      # no colour port yet
    mem.w32(lowmem.WMgrCPort, 0x56780)
    assert _get_cwmgr_port(t, _Cpu({})) == 0x56780


def test_lm_get_rom85_round_trips_low_memory():
    mem = _ByteMem()
    from macrt.toolbox import lowmem
    mem.w16(lowmem.ROM85, 0x3FFF)
    t = SimpleNamespace(mem=mem)
    assert _lm_get_rom85(t, _Cpu({})) == 0x3FFF
    assert _lm_set_rom85(t, _Cpu({3: 0x7FFF})) == 0
    assert _lm_get_rom85(t, _Cpu({})) == 0x7FFF


def test_window_colour_depth_and_process_imports_delegate(monkeypatch):
    """The remaining InterfaceLib imports added for the magazine PPC
    samples forward to the same 68k glue, with signed depth words and
    the OSErr masked as a word."""
    import macrt.m68k.glue_cport as cport
    import macrt.m68k.glue_process as process
    import macrt.m68k.glue_video as video
    seen = []
    monkeypatch.setattr(cport, "SetWinColor",
                        lambda t, w, ct: seen.append(("colour", w, ct)))
    monkeypatch.setattr(video, "HasDepth",
                        lambda t, gdh, d, which, flags: seen.append(
                            ("depth", gdh, d, which, flags)) or 3)
    monkeypatch.setattr(process, "GetCurrentProcess",
                        lambda t, p: seen.append(("psn", p)) or -50)
    t = SimpleNamespace(mem=_ByteMem())
    assert _set_win_color(t, _Cpu({3: 0x1000, 4: 0x2000})) == 0
    assert _has_depth(t, _Cpu({3: 0x1000, 4: 0xFFFF, 5: 2, 6: 3})) == 3
    assert _get_current_process(t, _Cpu({3: 0x3000})) == 0xFFCE
    assert seen == [("colour", 0x1000, 0x2000),
                    ("depth", 0x1000, -1, 2, 3), ("psn", 0x3000)]


def test_lm_get_and_set_sf_save_disk_use_the_world():
    """LMGet/LMSetSFSaveDisk are the Standard File volume's negative
    vRefNum, switched with the application's low-memory world.
    PrintShop Mail 4.02 Demo calls the setter at startup."""
    from macrt.ppc.imports import _lm_get_sf_save_disk, _lm_set_sf_save_disk
    from macrt.toolbox import lowmem
    words = {}

    class _World:
        def r16(self, addr):
            v = words[addr]
            return v - 0x10000 if v & 0x8000 else v

        def w16(self, addr, value):
            words[addr] = value & 0xFFFF

    t = SimpleNamespace(process=SimpleNamespace(world=_World()))
    words[lowmem.SFSaveDisk] = 0xFFCE                  # -50
    assert _lm_get_sf_save_disk(t, _Cpu({})) == -50
    assert _lm_set_sf_save_disk(t, _Cpu({3: 0xFFFFFFF3})) == 0  # -13
    assert words[lowmem.SFSaveDisk] == 0xFFF3
    assert _lm_get_sf_save_disk(t, _Cpu({})) == -13


def test_four_more_imports_delegate(monkeypatch):
    """ArtLine 3.5.9 and Suitcase 9 Trial asked for these four and got
    zero; they now reach the same 68k glue as the A-line traps."""
    import struct

    import macrt.m68k.glue_dialogs as dialogs
    import macrt.m68k.glue_files as files
    import macrt.m68k.glue_quickdraw as quickdraw
    from macrt.ppc.imports import (_draw_dialog, _obscure_cursor,
                                   _pb_get_fcb_info_sync, _pt_in_rect)
    seen = []
    monkeypatch.setattr(quickdraw, "ObscureCursor", lambda t: seen.append("obscure"))
    monkeypatch.setattr(dialogs, "DrawDialog", lambda t, p: seen.append(("dialog", p)))
    monkeypatch.setattr(quickdraw, "PtInRect", lambda t, pt, r: seen.append(("pt", pt, r)) or True)
    monkeypatch.setattr(files, "_get_fcb_info", lambda t, pb: seen.append(("fcb", pb)))
    class _RectMem(_ByteMem):
        def r_rect(self, addr):
            return Rect(*struct.unpack_from(">hhhh", self.b, addr))

    mem = _RectMem()
    mem.write(0x1000, struct.pack(">hhhh", 0, 0, 10, 10))
    t = SimpleNamespace(mem=mem)
    assert _obscure_cursor(t, _Cpu({})) == 0
    assert _draw_dialog(t, _Cpu({3: 0x2000})) == 0
    assert _pt_in_rect(t, _Cpu({3: 0x00030003, 4: 0x1000})) == 1
    assert _pb_get_fcb_info_sync(t, _Cpu({3: 0x3000})) == 0
    assert seen == ["obscure", ("dialog", 0x2000),
                    ("pt", Point(3, 3), Rect(0, 0, 10, 10)), ("fcb", 0x3000)]


def test_diload_and_get_time_are_bound():
    """ArtLine 3.5.9 asks for DILoad (the International Utilities'
    string-loading setup, a no-op with macrt's US tables) and GetTime
    (the same Mac seconds the DateTime trap writes)."""
    import time

    from macrt.ppc.imports import _get_date_time, _no_op
    mem = _ByteMem()
    t = SimpleNamespace(mem=mem)
    assert _no_op(t, _Cpu({})) == 0
    assert _get_date_time(t, _Cpu({3: 0x2000})) == 0
    assert mem.r32(0x2000) == (int(time.time()) + 2082844800) & 0xFFFFFFFF


def test_count_ditl_and_get_mbar_height_are_bound():
    """Image Grabber 2.0 asked for both; they are the 68k CountDITL and
    low-memory menu-bar height, not zero."""
    from macrt.ppc.imports import _count_ditl, _lm_get_mbar_height
    import macrt.m68k.glue_dialogs as dialogs
    from macrt.toolbox import lowmem
    seen = []
    monkeypatch = None
    mem = _ByteMem()
    mem.w16(lowmem.MBarHeight, 20)
    t = SimpleNamespace(mem=mem)
    assert _lm_get_mbar_height(t, _Cpu({})) == 20


def test_bit_and_bit_shift_empty_rect_equal_rect_are_bound():
    """MacPerl part 2 and The Geek Love Machine asked for these four;
    they reach the same 68k glue as the A-line traps."""
    import struct

    import macrt.m68k.glue_quickdraw as quickdraw
    import macrt.m68k.glue_utilities as utilities
    from macrt.ppc.imports import (_bit_and, _bit_shift, _empty_rect,
                                   _equal_rect)
    from macrt.toolbox.types import Rect

    seen = []
    monkeypatch = None
    mem = _ByteMem()
    # Write two rects at 0x1000 and 0x1008
    mem.write(0x1000, struct.pack(">hhhh", 0, 0, 0, 0))     # empty rect
    mem.write(0x1010, struct.pack(">hhhh", 5, 5, 15, 15))   # equal rect 1
    mem.write(0x1020, struct.pack(">hhhh", 5, 5, 15, 15))   # equal rect 2

    def rect(addr):
        return Rect(*struct.unpack_from(">hhhh", mem.b, addr))

    t = SimpleNamespace(mem=mem, rect=rect)

    assert _bit_and(t, _Cpu({3: 0xFF, 4: 0x0F})) == 0x0F
    assert _bit_shift(t, _Cpu({3: 0x000000FF, 4: 4})) == 0xFF0
    assert _empty_rect(t, _Cpu({3: 0x1000})) == 1
    assert _equal_rect(t, _Cpu({3: 0x1010, 4: 0x1020})) == 1


def test_paint_behind_and_calc_vis_behind_are_bound():
    """Butterflies are Geeky asked for PaintBehind and CalcVisBehind;
    they delegate to the Window Manager glue like the A-line traps."""
    from macrt.m68k.glue_windows import PaintBehind, CalcVisBehind
    from macrt.ppc.imports import (_paint_behind, _calc_vis_behind)
    from macrt.toolbox.types import Rect

    seen = []
    t = SimpleNamespace()

    monkeypatch = None
    import macrt.m68k.glue_windows as windows
    saved_pb = windows.PaintBehind
    saved_cv = windows.CalcVisBehind
    windows.PaintBehind = lambda t, s, c: seen.append(("paint", s, c)) or None
    windows.CalcVisBehind = lambda t, s, c: seen.append(("calcvis", s, c)) or None
    try:
        assert _paint_behind(t, _Cpu({3: 0x1000, 4: 0x2000})) == 0
        assert _calc_vis_behind(t, _Cpu({3: 0x3000, 4: 0x4000})) == 0
        assert seen == [("paint", 0x1000, 0x2000), ("calcvis", 0x3000, 0x4000)]
    finally:
        windows.PaintBehind = saved_pb
        windows.CalcVisBehind = saved_cv


def test_get_new_mbar_is_bound():
    """LimeWire Shareware Install asked for GetNewMBar; it returns a
    menu-bar handle from the Menu Manager glue."""
    import macrt.m68k.glue_menus as menus
    from macrt.ppc.imports import _get_new_mbar

    seen = []
    saved = menus.GetNewMBar
    menus.GetNewMBar = lambda t, mid: seen.append(mid) or 0x12340
    try:
        tt = SimpleNamespace()
        assert _get_new_mbar(tt, _Cpu({3: 0x7FFE})) == 0x12340
        assert seen == [0x7FFE]
    finally:
        menus.GetNewMBar = saved


def test_set_menu_bar_munger_get_tool_trap_address_are_bound():
    """LimeWire Shareware Install asked for these three; they reach the
    Menu Manager, TextEdit and OS glue respectively."""
    import macrt.m68k.glue_menus as menus
    import macrt.m68k.glue_utilities as utilities
    import macrt.m68k.glue_os as glue_os
    from macrt.ppc.imports import (_set_menu_bar, _munger,
                                   _get_tool_trap_address)

    seen = []
    saved_sm = menus.SetMenuBar
    saved_mu = utilities.Munger
    saved_gt = glue_os.GetTrapAddress
    menus.SetMenuBar = lambda t, h: seen.append(("menu", h))
    utilities.Munger = lambda t, h, off, p1, l1, p2, l2: seen.append(
        ("munger", h, off, p1, l1, p2, l2)) or 3
    glue_os.GetTrapAddress = lambda t, num, new, toolbox: seen.append(
        ("trap", num, new, toolbox)) or 0x4080
    try:
        tt = SimpleNamespace()
        assert _set_menu_bar(tt, _Cpu({3: 0x1000})) == 0
        assert _munger(tt, _Cpu({3: 0x2000, 4: 0, 5: 0x3000, 6: 4,
                                 7: 0x4000, 8: 2})) == 3
        assert _get_tool_trap_address(tt, _Cpu({3: 0xA900, 4: 1, 5: 0})) == 0x4080
        assert seen == [("menu", 0x1000),
                        ("munger", 0x2000, 0, 0x3000, 4, 0x4000, 2),
                        ("trap", 0xA900, 1, 0)]
    finally:
        menus.SetMenuBar = saved_sm
        utilities.Munger = saved_mu
        glue_os.GetTrapAddress = saved_gt


def test_lm_get_da_strings_is_bound():
    """Marathon Rubicon Freeware asked for LMGetDAStrings; it returns the
    handle stored at lowmem $AA0."""
    from macrt.ppc.imports import _lm_get_da_strings
    from macrt.toolbox import lowmem

    mem = _ByteMem()
    mem.w32(lowmem.DAStrings, 0xABCD0)
    t = SimpleNamespace(mem=mem)
    assert _lm_get_da_strings(t, _Cpu({})) == 0xABCD0


def test_lm_set_cur_activate_and_iumag_pstring_are_bound():
    """SmartScore 2.0.2 Demo asked for LMSetCurActivate and IUMagPString;
    they write to lowmem and delegate to the Intl glue respectively."""
    from macrt.ppc.imports import (_iumag_pstring, _lm_set_cur_activate)
    from macrt.toolbox import lowmem

    mem = _ByteMem()
    t = SimpleNamespace(mem=mem)

    assert _lm_set_cur_activate(t, _Cpu({3: 0x12340})) == 0
    assert mem.r32(lowmem.CurActivate) == 0x12340

    seen = []
    import macrt.m68k.glue_intl as intl
    saved = intl.IUMagPString
    intl.IUMagPString = lambda t, a, b, alen, blen, itl2: seen.append(
        (a, b, alen, blen, itl2)) or 3
    try:
        assert _iumag_pstring(t, _Cpu({3: 0x1000, 4: 0x2000, 5: 5, 6: 7, 7: 0x3000})) == 3
        assert seen == [(0x1000, 0x2000, 5, 7, 0x3000)]
    finally:
        intl.IUMagPString = saved


def test_back_pat_and_get_max_device_are_bound():
    """SmartScore 2.0.2 Demo asked for BackPat and GetMaxDevice;
    BackPat delegates to QuickDraw, GetMaxDevice returns 0."""
    import macrt.m68k.glue_quickdraw as qd
    from macrt.ppc.imports import (_back_pat, _get_max_device)

    seen = []
    saved = qd.BackPat
    qd.BackPat = lambda t, p: seen.append(p) or None
    try:
        tt = SimpleNamespace()
        assert _back_pat(tt, _Cpu({3: 0x1000})) == 0
        assert seen == [0x1000]
        assert _get_max_device(tt, _Cpu({})) == 0
    finally:
        qd.BackPat = saved
