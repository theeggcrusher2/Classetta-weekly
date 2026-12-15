"""PEF container parsing, pattern unpacking, and the relocation program.

The synthetic container built here has a code section, a data section
holding one routine descriptor and spare words, and a loader section
naming one library with two imported symbols (one weak).  Its
relocation program fills the descriptor with the code/data adjusts,
writes the first import address, adds the data adjust, then skips a
word and adds it again."""

import struct

import pytest

from macrt.pef import (PefContainer, PefError, PefLoader, PefRelocSection,
                       cfrg_data_fork_offset, find_pef_container,
                       relocate_section, unpack_pattern)


def _container() -> bytes:
    code = b"\x4e\x80\x00\x20" * 8                       # blr x8
    data = bytearray(64)
    # Relocation ops (u16 BE):
    #   0x4600 transition-vector run x1: add(c), add(d)
    #   0x6000 import index 0: add(imported(0))
    #   0x6601 add(adjust(1))            (011 0011 000000001)
    #   0x0041 skip 1 word, run 1 x d    (000000 00000001 000001)
    ops = struct.pack(">4H", 0x4600, 0x6000, 0x6601, 0x0041)
    strings = b"TestLib\x00Foo\x00Bar\x00"
    reloc_at = 56 + 24 + 2 * 4 + 12
    strings_at = reloc_at + len(ops)
    loader = struct.pack(
        ">14I",
        1, 0,                # main: data section, offset 0 (descriptor)
        0xFFFFFFFF, 0,       # init: none
        0xFFFFFFFF, 0,       # term: none
        1, 2,                # 1 library, 2 imported symbols
        1,                   # 1 relocation section
        reloc_at, strings_at, strings_at + len(strings), 0, 0)
    loader += struct.pack(">6I", 0, 0, 0, 2, 0, 0)          # TestLib, 2 syms @0
    # Foo: class 2 (text).  Bar: class 2, weak (bit 31).
    loader += struct.pack(">2I", 0x02000000 | 8, 0x82000000 | 12)
    loader += struct.pack(">HxxII", 1, 4, 0)                # reloc sec 1, 4 ops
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


class _Mem:
    def __init__(self):
        self.b = bytearray(0x40000)

    def write(self, addr, data):
        self.b[addr:addr + len(data)] = data

    def r32(self, addr):
        return struct.unpack_from(">I", self.b, addr)[0]


def test_loader_header_and_imports():
    c = PefContainer(_container())
    assert c.loader.main_section == 1
    assert c.loader.init_section == -1
    assert c.loader.imported_library_count == 1
    assert c.loader.total_imported_symbol_count == 2
    assert c.loader.reloc_section_count == 1
    libs = c.imported_libraries()
    assert [(l.name, l.symbol_count, l.first_symbol) for l in libs] == [
        ("TestLib", 2, 0)]
    syms = c.imported_symbols()
    assert [(s.library, s.name, s.symbol_class, s.weak) for s in syms] == [
        ("TestLib", "Foo", 2, False), ("TestLib", "Bar", 2, True)]
    relocs = c.reloc_sections()
    assert [(r.section_index, r.instruction_count, r.first_instruction)
            for r in relocs] == [(1, 4, 0)]


def test_load_relocates_descriptor_and_import():
    c = PefContainer(_container())
    mem = _Mem()
    loaded = PefLoader().load(c, mem, [0x7777, 0x8888])
    code_at, data_at = loaded.load_addrs[0], loaded.load_addrs[1]
    assert code_at == 0x10000
    words = [mem.r32(data_at + 4 * i) for i in range(6)]
    # descriptor [code adjust, data adjust], import 0, add(adjust 1),
    # skipped word stays 0, then run of data adjust.
    assert words == [code_at, data_at, 0x7777, data_at, 0, data_at]
    # main is the descriptor at data+0: entry is its code word.
    assert loaded.entry_pc == code_at
    assert loaded.toc_base == data_at


def test_pattern_unpack_kinds():
    packed = b""
    packed += b"\x00\x05"                 # kind 0, count form: 5 zeros
    packed += b"\x23abc"                  # kind 1: literal 3
    packed += b"\x42\x02xy"               # kind 2: block x3
    packed += b"\x82\x01\x01Z"            # kind 4: zeros, Z, zeros
    packed += b"\x61\x01\x01AB"           # kind 3: A, B, A
    assert unpack_pattern(packed, 5 + 3 + 6 + 5 + 3) == (
        b"\x00" * 5 + b"abc" + b"xyxyxy" + b"\x00\x00Z\x00\x00" + b"ABA")


def test_pattern_unpack_rejects_short_output():
    with pytest.raises(PefError):
        unpack_pattern(b"\x23ab", 3)


def test_relocate_rejects_unknown_opcode():
    image = bytearray(16)
    with pytest.raises(PefError):
        relocate_section(struct.pack(">H", 0xF000), image, [0, 0], lambda i: 0)


def test_bad_magic_rejected():
    with pytest.raises(PefError):
        PefContainer(b"nope" + b"\x00" * 40)


def test_reloc_first_offset_is_in_bytes():
    # The relocation header's first-offset field is a byte offset from
    # the relocation area's start (SK8 1.2 PPC, whose second section's
    # program was read from inside its loader strings when the offset
    # was taken as a block count).
    c = PefContainer(_container())
    ops = c.reloc_ops(PefRelocSection(1, 2, 4))
    assert ops == struct.pack(">2H", 0x6601, 0x0041)


def _sk8_container(code: bytes) -> bytes:
    """A container whose entry descriptor (no relocations touch it)
    names code+2 and an odd TOC word -- SK8 1.2 PPC's shape.  The code
    section lands at $10000 and the data section at $10020."""
    data = struct.pack(">II", 0x10002, 0x10021) + bytes(8)
    strings = b"Lib\x00"
    loader = struct.pack(
        ">14I",
        1, 0,                # main: data section, offset 0 (descriptor)
        0xFFFFFFFF, 0,       # init: none
        0xFFFFFFFF, 0,       # term: none
        1, 0,                # 1 library, 0 imported symbols
        0,                   # 0 relocation sections
        56 + 24, 56 + 24, 56 + 24 + len(strings), 0, 0)
    loader += struct.pack(">6I", 0, 0, 0, 0, 0, 0)          # Lib, 0 syms @0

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


# lwz r4,disp(r2); lwz r5,0(r4); mr r3,r2; mtctr r5; lwz r2,4(r4); bctr
_DESCRIPTOR_STUB = struct.pack(
    ">6I", 0x80821234, 0x80A40000, 0x7C621000, 0x7CA903A6, 0x80440004,
    0x4E800420)


def test_an_entry_descriptor_two_bytes_past_its_stub_snaps_back():
    # SK8 1.2 PPC: the descriptor names stub+2, where execution dies
    # at entry+4; the stub itself is clean Metrowerks code just below.
    code = _DESCRIPTOR_STUB + b"\x4e\x80\x00\x20" * 2
    loaded = PefLoader().load(PefContainer(_sk8_container(code)), _Mem(), [])
    assert loaded.entry_pc == 0x10000
    assert loaded.toc_base == 0x10020


def test_an_entry_two_bytes_past_no_stub_is_left_alone():
    code = b"\x4e\x80\x00\x20" * 8                    # blr x8, no stub
    loaded = PefLoader().load(PefContainer(_sk8_container(code)), _Mem(), [])
    assert loaded.entry_pc == 0x10002


def test_cfrg_data_fork_offset():
    cfrg = bytearray(80)
    cfrg[32:36] = b"pwpc"                       # arch
    struct.pack_into(">I", cfrg, 36, 0)         # location: data fork
    struct.pack_into(">I", cfrg, 56, 332800)    # fragment offset
    assert cfrg_data_fork_offset(bytes(cfrg)) == 332800
    struct.pack_into(">I", cfrg, 36, 1)         # location: resource
    assert cfrg_data_fork_offset(bytes(cfrg)) is None
    assert cfrg_data_fork_offset(b"") is None


def _stray_pef_header() -> bytes:
    """A 'Joy!peff' whose header fields are mid-instruction garbage,
    the shape BBEdit Lite 4.6 carries inside its 68k code: format and
    reserved words nonzero, section count past any real container."""
    return struct.pack(">4s4s4sIIIIIHHI", b"Joy!", b"peff", b"pwpc",
                       1088622467, 0, 0, 0, 3733064223, 47128, 897,
                       2965927) + bytes(200)


def test_find_pef_container_finds_a_plain_container():
    assert find_pef_container(_container()) == 0
    assert find_pef_container(b"junk" + _container()) == 4


def test_find_pef_container_skips_a_stray_magic():
    stray = _stray_pef_header()
    blob = stray + _container()
    assert find_pef_container(blob) == len(stray)
    # A fork whose only magic is the stray has no PEF at all.
    assert find_pef_container(b"code " + stray) == -1
    assert find_pef_container(b"no fragment here") == -1
