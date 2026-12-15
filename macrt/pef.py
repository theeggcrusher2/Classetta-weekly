"""
Preferred Executable Format (PEF) loader for PowerPC CFM applications.

PEF is the executable format used by PowerPC Mac applications (System 7.1.2
through Mac OS 9).  A PEF container is typically stored in a file's data
fork and begins with the magic "Joy!peff".  It contains:

- A 40-byte container header identifying the architecture and format version
- A section table (28-byte headers) starting at offset 40
- A loader section (sectionKind 4) with import/export info and the entry point

This module parses PEF containers, materializes their sections into
guest memory, applies the PEF relocation program (transition vectors,
section-address runs, and imported-symbol values), and unpacks
pattern-compressed (kind 2) sections.  CFM import binding itself — what
address an imported symbol resolves to — is the caller's job: the
relocator asks a callback for each import's value, and the PowerPC
loader in macrt.ppc.imports answers with synthesized stub/data
addresses that dispatch back here by name.

Reference: Inside Macintosh: PowerPC System Software (1994), chapter 8;
ROMAW's synppc loader/pef.rs; Systemless's src/systems/macintosh/loader/pef.rs.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Callable

PEF_MAGIC = b"Joy!peff"

PEF_CONTAINER_HEADER_SIZE = 40
PEF_SECTION_HEADER_SIZE = 28
PEF_LOADER_HEADER_SIZE = 56
PEF_IMPORTED_LIBRARY_SIZE = 24
PEF_IMPORTED_SYMBOL_SIZE = 4
PEF_RELOCATION_HEADER_SIZE = 12

SECTION_KIND_CODE = 0
SECTION_KIND_UNPACKED_DATA = 1
SECTION_KIND_PATTERN_DATA = 2
SECTION_KIND_CONSTANT = 3
SECTION_KIND_LOADER = 4
SECTION_KIND_DEBUG = 5
SECTION_KIND_EXECUTABLE_DATA = 6


class PefError(Exception):
    """Raised when a PEF container is invalid or cannot be loaded."""


def pef_container_offset(data: bytes) -> int:
    """Return the offset of the ``Joy!peff`` magic in ``data``, or -1."""
    return data.find(PEF_MAGIC)


def _is_plausible_pef(data: bytes, off: int) -> bool:
    """Whether the ``Joy!peff`` at ``off`` heads a real container.

    A magic found by scanning can be a stray inside 68k code or data:
    BBEdit Lite 4.6 carries one at data-fork offset 19797 whose header
    fields are mid-instruction garbage (47128 sections, terabyte
    sizes), and taking it at face value sends the loader looking for
    heap room for a span no Mac ever held.  A real container has the
    'pwpc' architecture and format version 1, a bounded section count
    with the instantiated count inside it and the reserved word zero,
    known section kinds whose packed bytes fit before the fork ends,
    and a loader section whose entry points and import tables parse.
    """
    if off + PEF_CONTAINER_HEADER_SIZE > len(data):
        return False
    (_tag1, _tag2, arch, fmt_ver, _dts, _old_def, _old_imp, _cur,
     sec_count, inst_count, reserved) = struct.unpack_from(
        ">4s4s4sIIIIIHHI", data, off)
    if arch != b"pwpc" or fmt_ver != 1 or reserved != 0:
        return False
    if not 1 <= sec_count <= 64 or inst_count > sec_count:
        return False
    try:
        container = PefContainer(data[off:])
    except Exception:
        return False
    if container.loader is None or not container.code_sections():
        return False
    remaining = len(data) - off
    for sec in container.sections:
        if sec.section_kind > SECTION_KIND_EXECUTABLE_DATA:
            return False
        if sec.container_offset + sec.packed_size > remaining:
            return False
    loader = container.loader
    for index in (loader.main_section, loader.init_section,
                  loader.term_section):
        if index < -1 or index >= len(container.sections):
            return False
    try:
        container.imported_libraries()
        container.imported_symbols()
    except Exception:
        return False
    return True


def find_pef_container(data: bytes) -> int:
    """Offset of the first plausible PEF container in ``data``, or -1.

    Like :func:`pef_container_offset`, but skips stray ``Joy!peff``
    magics inside other code or data (see :func:`_is_plausible_pef`).
    Use this when scanning a fork of unknown contents; a 'cfrg'
    resource that names its fragment's offset needs no scan at all.
    """
    at = 0
    while True:
        off = data.find(PEF_MAGIC, at)
        if off < 0:
            return -1
        if _is_plausible_pef(data, off):
            return off
        at = off + 1


def cfrg_data_fork_offset(cfrg: bytes) -> int | None:
    """The data-fork offset a 'cfrg' resource names for its pwpc
    fragment, or None.  CFM locates the fragment by this offset, not
    by scanning: RoF Shapes Patcher carries a stray Joy!peff header
    331 bytes before the fragment its cfrg names, and the scan finds
    the stray.  In the pwpc entry the location-kind word right after
    the arch is 0 for a data-fork fragment, and the fragment's byte
    offset in the data fork follows 24 bytes after the arch."""
    at = cfrg.find(b"pwpc")
    if at < 0 or at + 28 > len(cfrg):
        return None
    (kind,) = struct.unpack_from(">I", cfrg, at + 4)
    if kind != 0:
        return None
    (off,) = struct.unpack_from(">I", cfrg, at + 24)
    return off or None


def data_fork_is_pef(data: bytes) -> bool:
    """Return True if ``data`` begins with the PEF magic 'Joy!peff'."""
    return len(data) >= 8 and data[:8] == PEF_MAGIC


@dataclass
class PefHeader:
    """Parsed 40-byte PEF container header."""

    architecture: bytes        # 4 bytes: 'pwpc' for PowerPC CFM
    format_version: int
    date_time_stamp: int
    old_def_version: int
    old_imp_version: int
    current_version: int
    section_count: int
    instantiated_section_count: int
    reserved_a: int


@dataclass
class PefSection:
    """One entry from the PEF section header table."""

    name_offset: int
    default_address: int
    total_size: int
    unpacked_size: int
    packed_size: int
    container_offset: int
    section_kind: int
    share_kind: int
    alignment: int

    @property
    def kind_name(self) -> str:
        return {
            SECTION_KIND_CODE: "code",
            SECTION_KIND_UNPACKED_DATA: "unpacked_data",
            SECTION_KIND_PATTERN_DATA: "pattern_data",
            SECTION_KIND_CONSTANT: "constant",
            SECTION_KIND_LOADER: "loader",
            SECTION_KIND_DEBUG: "debug",
            SECTION_KIND_EXECUTABLE_DATA: "executable_data",
        }.get(self.section_kind, f"unknown({self.section_kind})")


@dataclass
class PefLoaderHeader:
    """Parsed 56-byte loader section header."""

    main_section: int
    main_offset: int
    init_section: int
    init_offset: int
    term_section: int
    term_offset: int
    imported_library_count: int
    total_imported_symbol_count: int
    reloc_section_count: int
    reloc_instr_offset: int
    loader_strings_offset: int
    export_hash_offset: int
    export_hash_table_power: int
    exported_symbol_count: int


@dataclass
class PefImportedLibrary:
    """One 24-byte imported-library record from the loader section."""

    name: str
    old_version: int
    current_version: int
    first_symbol: int
    symbol_count: int


@dataclass
class PefImportedSymbol:
    """One imported symbol: which library, its name, PEF symbol class
    (1 = data, 2 = text/code; 0 = unknown) and weak-import flag."""

    library: str
    name: str
    symbol_class: int
    weak: bool


@dataclass
class PefRelocSection:
    """One 12-byte relocation-section header: the section whose words the
    next ``instruction_count`` u16 relocation ops (starting
    ``first_instruction`` ops into the relocation program) rewrite."""

    section_index: int
    instruction_count: int
    first_instruction: int


class PefContainer:
    """A parsed PEF container, ready to be loaded into guest memory."""

    def __init__(self, data: bytes):
        """Parse a PEF container whose ``data`` starts at the ``Joy!peff``
        magic (use :func:`pef_container_offset` to locate it in a fork)."""
        self.data = data
        self.header: PefHeader | None = None
        self.sections: list[PefSection] = []
        self.loader: PefLoaderHeader | None = None
        self._parse()

    def _parse(self) -> None:
        """Parse the container header, section table, and loader section."""
        if len(self.data) < 8 or self.data[:8] != PEF_MAGIC:
            raise PefError("not a PEF container (missing 'Joy!peff' magic)")

        if len(self.data) < PEF_CONTAINER_HEADER_SIZE:
            raise PefError("PEF container too short for header")

        # Container header (40 bytes):
        #   tag1(4s) tag2(4s) architecture(4s)
        #   formatVersion(I) dateTimeStamp(I) oldDefVersion(I)
        #   oldImpVersion(I) currentVersion(I)
        #   sectionCount(H) instSectionCount(H) reservedA(I)
        (tag1, tag2, arch,
         fmt_ver, dts, old_def, old_imp, cur,
         sec_count, inst_sec_count, reserved) = struct.unpack_from(
            ">4s4s4sIIIIIHHI", self.data, 0)

        if tag1 != b"Joy!" or tag2 != b"peff":
            raise PefError("not a PEF container (bad container tags)")

        self.header = PefHeader(
            architecture=arch,
            format_version=fmt_ver,
            date_time_stamp=dts,
            old_def_version=old_def,
            old_imp_version=old_imp,
            current_version=cur,
            section_count=sec_count,
            instantiated_section_count=inst_sec_count,
            reserved_a=reserved,
        )

        # Section headers start at offset 40, immediately after the header.
        off = PEF_CONTAINER_HEADER_SIZE
        needed = off + self.header.section_count * PEF_SECTION_HEADER_SIZE
        if needed > len(self.data):
            raise PefError("PEF section table extends past end of container")

        for _ in range(self.header.section_count):
            (name_off, def_addr, total_size, unpacked_size, packed_size,
             cont_off, kind, share, align) = struct.unpack_from(
                ">IIIIIIBBBx", self.data, off)
            self.sections.append(PefSection(
                name_offset=name_off,
                default_address=def_addr,
                total_size=total_size,
                unpacked_size=unpacked_size,
                packed_size=packed_size,
                container_offset=cont_off,
                section_kind=kind,
                share_kind=share,
                alignment=align,
            ))
            off += PEF_SECTION_HEADER_SIZE

        # The loader section is the section with sectionKind 4.  Its contents
        # (at container_offset) hold the 56-byte loader header: fourteen
        # longs — main/init/term (section, offset) pairs with signed
        # section indices (-1 = none), then imported library/symbol
        # counts, relocation section count, and offsets of the relocation
        # program, loader strings, and export hash table.
        loader_secs = [s for s in self.sections
                       if s.section_kind == SECTION_KIND_LOADER]
        if loader_secs:
            sec = loader_secs[0]
            loff = sec.container_offset
            if loff + PEF_LOADER_HEADER_SIZE <= len(self.data):
                words = struct.unpack_from(">14I", self.data, loff)

                def _sec(word: int) -> int:
                    return word - 0x100000000 if word >= 0x80000000 else word

                self.loader = PefLoaderHeader(
                    main_section=_sec(words[0]),
                    main_offset=words[1],
                    init_section=_sec(words[2]),
                    init_offset=words[3],
                    term_section=_sec(words[4]),
                    term_offset=words[5],
                    imported_library_count=words[6],
                    total_imported_symbol_count=words[7],
                    reloc_section_count=words[8],
                    reloc_instr_offset=words[9],
                    loader_strings_offset=words[10],
                    export_hash_offset=words[11],
                    export_hash_table_power=words[12],
                    exported_symbol_count=words[13],
                )

    def code_sections(self) -> list[PefSection]:
        """Return sections that contain executable code."""
        return [s for s in self.sections
                if s.section_kind == SECTION_KIND_CODE]

    def loader_section_data(self) -> bytes:
        """Return the raw bytes of the loader section, or empty bytes."""
        loader_secs = [s for s in self.sections
                       if s.section_kind == SECTION_KIND_LOADER]
        if not loader_secs:
            return b""
        sec = loader_secs[0]
        off = sec.container_offset
        size = sec.packed_size
        return self.data[off:off + size]

    def loader_string(self, offset: int) -> str:
        """The NUL-terminated loader string at ``offset`` (loader-relative)."""
        data = self.loader_section_data()
        if offset < 0 or offset >= len(data):
            raise PefError(f"PEF loader string at {offset} outside loader section")
        end = data.find(b"\x00", offset)
        if end < 0:
            raise PefError(f"unterminated PEF loader string at {offset}")
        return data[offset:end].decode("mac_roman")

    def imported_libraries(self) -> list[PefImportedLibrary]:
        """The imported-library records (24 bytes each at loader+56)."""
        if self.loader is None:
            return []
        data = self.loader_section_data()
        base = self.loader.loader_strings_offset
        out = []
        for i in range(self.loader.imported_library_count):
            at = PEF_LOADER_HEADER_SIZE + i * PEF_IMPORTED_LIBRARY_SIZE
            if at + PEF_IMPORTED_LIBRARY_SIZE > len(data):
                raise PefError("PEF imported library table past loader section")
            name_off, old_ver, cur_ver, count, first = struct.unpack_from(
                ">IIIII", data, at)
            out.append(PefImportedLibrary(
                name=self.loader_string(base + name_off),
                old_version=old_ver, current_version=cur_ver,
                first_symbol=first, symbol_count=count))
        return out

    def imported_symbols(self) -> list[PefImportedSymbol]:
        """All imported symbols in index order (one 4-byte word each,
        following the library records): class in bits 24-27, weak flag in
        bit 31, name offset (loader-strings-relative) in the low 24 bits."""
        if self.loader is None:
            return []
        data = self.loader_section_data()
        base = self.loader.loader_strings_offset
        sym_base = (PEF_LOADER_HEADER_SIZE
                    + self.loader.imported_library_count * PEF_IMPORTED_LIBRARY_SIZE)
        by_index: dict[int, PefImportedSymbol] = {}
        for lib in self.imported_libraries():
            for j in range(lib.first_symbol, lib.first_symbol + lib.symbol_count):
                at = sym_base + j * PEF_IMPORTED_SYMBOL_SIZE
                if at + 4 > len(data):
                    raise PefError("PEF imported symbol table past loader section")
                (word,) = struct.unpack_from(">I", data, at)
                by_index[j] = PefImportedSymbol(
                    library=lib.name,
                    name=self.loader_string(base + (word & 0x00FFFFFF)),
                    symbol_class=(word >> 24) & 0xF,
                    weak=bool(word & 0x80000000))
        return [by_index[i] for i in range(self.loader.total_imported_symbol_count)
                if i in by_index]

    def reloc_sections(self) -> list[PefRelocSection]:
        """The relocation-section headers (12 bytes each, after the
        imported-symbol words).  Each names a section and a run of u16
        relocation instructions in the relocation program."""
        if self.loader is None:
            return []
        data = self.loader_section_data()
        base = (PEF_LOADER_HEADER_SIZE
                + self.loader.imported_library_count * PEF_IMPORTED_LIBRARY_SIZE
                + self.loader.total_imported_symbol_count * PEF_IMPORTED_SYMBOL_SIZE)
        out = []
        for i in range(self.loader.reloc_section_count):
            at = base + i * PEF_RELOCATION_HEADER_SIZE
            if at + PEF_RELOCATION_HEADER_SIZE > len(data):
                raise PefError("PEF relocation section table past loader section")
            sec_index, count, first = struct.unpack_from(">HxxII", data, at)
            out.append(PefRelocSection(sec_index, count, first))
        return out

    def reloc_ops(self, reloc: PefRelocSection) -> bytes:
        """The raw relocation-instruction bytes for one reloc section.
        The header's first-offset field is a byte offset from the
        start of the relocation area (its count is in 16-bit blocks):
        SK8 1.2 PPC has three relocation sections, and treating the
        offset as blocks put the second section's program inside the
        loader strings."""
        if self.loader is None:
            return b""
        data = self.loader_section_data()
        start = self.loader.reloc_instr_offset + reloc.first_instruction
        end = start + reloc.instruction_count * 2
        if start > len(data) or end > len(data):
            raise PefError("PEF relocation program past loader section")
        return data[start:end]

    def instantiated(self, index: int) -> bool:
        """True if section ``index`` is instantiated (within the
        instantiated-section count) and is not the loader section."""
        if self.header is None or index >= self.header.instantiated_section_count:
            return False
        return self.sections[index].section_kind != SECTION_KIND_LOADER

    def section_image(self, index: int) -> bytearray:
        """The section's initial in-memory image: ``total_size`` bytes,
        pattern-unpacked (kind 2) or copied from the container, zero
        filled past the unpacked size — as the CFM loader lays it out."""
        sec = self.sections[index]
        raw = self.data[sec.container_offset:sec.container_offset + sec.packed_size]
        if sec.section_kind == SECTION_KIND_PATTERN_DATA:
            body = unpack_pattern(raw, sec.unpacked_size)
        else:
            body = raw[:sec.unpacked_size]
        image = bytearray(sec.total_size or sec.unpacked_size)
        image[:len(body)] = body
        return image

    def entry_point(self) -> int:
        """The main entry point offset relative to its section's default
        address, or 0 if not specified.  The loader's ``main_section`` names
        the section holding the main symbol; fall back to the first code
        section when it points at a non-code section (some PEFs record a
        data-section routine descriptor there)."""
        if self.loader is None:
            return 0
        if self.loader.main_section >= 0 and \
           self.loader.main_section < len(self.sections):
            sec = self.sections[self.loader.main_section]
            if sec.section_kind == SECTION_KIND_CODE:
                return sec.default_address + self.loader.main_offset
        code_secs = self.code_sections()
        if code_secs:
            return code_secs[0].default_address
        return 0


def _pattern_count(data: bytes, pos: int) -> tuple[int, int]:
    """One PEF pattern count: 7-bit chunks, high bit set on all but the
    last byte.  Returns (value, new_pos)."""
    value = 0
    for _ in range(5):
        if pos >= len(data):
            raise PefError("truncated PEF pattern count")
        v = data[pos]
        pos += 1
        value = (value << 7) | (v & 0x7F)
        if not v & 0x80:
            return value, pos
    raise PefError("overlong PEF pattern count")


def unpack_pattern(data: bytes, size: int) -> bytes:
    """Expand a PEF pattern-compressed (kind 2) section to ``size`` bytes.

    Each op byte is (kind << 5) | amount, where amount 0 means a count
    follows: kind 0 = zero run, 1 = literal bytes, 2 = repeat the next
    ``amount`` bytes ``count + 1`` times, 3 = interleave a common block
    with per-round custom blocks, 4 = interleave zeros with custom
    blocks."""
    out = bytearray()
    pos = 0
    while pos < len(data):
        op = data[pos]
        pos += 1
        kind, amount = op >> 5, op & 31
        if amount == 0:
            amount, pos = _pattern_count(data, pos)
        if kind == 0:
            out += b"\x00" * amount
        elif kind == 1:
            out += data[pos:pos + amount]
            pos += amount
        elif kind == 2:
            times, pos = _pattern_count(data, pos)
            block = data[pos:pos + amount]
            pos += amount
            out += block * (times + 1)
        elif kind in (3, 4):
            custom, pos = _pattern_count(data, pos)
            times, pos = _pattern_count(data, pos)
            common = b"\x00" * amount
            if kind == 3:
                common = data[pos:pos + amount]
                pos += amount
            for i in range(times + 1):
                out += common
                if i < times:
                    out += data[pos:pos + custom]
                    pos += custom
        else:
            raise PefError(f"unsupported PEF pattern opcode kind {kind}")
        if len(out) > size:
            raise PefError("PEF pattern output overflows section")
    if len(out) != size:
        raise PefError(f"PEF pattern produced {len(out)} bytes, expected {size}")
    return bytes(out)


def relocate_section(ops: bytes, image: bytearray, adjusts: list[int],
                     imported_value: Callable[[int], int]) -> None:
    """Run one section's PEF relocation program over ``image`` in place.

    ``adjusts[i]`` is section i's load address minus its default
    address; ``imported_value(i)`` is the resolved address of import i.
    The program is a stream of big-endian u16 ops: words in the image
    hold default-based offsets (or zeros), and each op adds an adjust
    (or an import address, per import in sequence) to words as it walks.
    Registers c/d start as section 0's and section 1's adjusts."""
    n = len(image)

    def u32(at: int) -> int:
        return struct.unpack_from(">I", image, at)[0]

    def put32(at: int, value: int) -> None:
        struct.pack_into(">I", image, at, value & 0xFFFFFFFF)

    position = 0
    import_index = 0
    c = adjusts[0] if adjusts else 0
    d = adjusts[1] if len(adjusts) > 1 else 0
    repeat_at: int | None = None
    repeat_left = 0
    ip = 0
    budget = n * 8 + len(ops) * 16 + 1024

    def adjust(index: int) -> int:
        if index >= len(adjusts):
            raise PefError(f"PEF relocation names missing section {index}")
        return adjusts[index]

    while ip < len(ops):
        budget -= 1
        if budget < 0:
            raise PefError("excessive PEF relocation work")
        start = ip
        (op,) = struct.unpack_from(">H", ops, ip)
        ip += 2

        def add(value: int) -> None:
            nonlocal position
            if position > n or 4 > n - position:
                raise PefError("PEF relocation write outside section")
            put32(position, u32(position) + value)
            position += 4

        def run(count: int, value: int) -> None:
            if count > (n - position) // 4:
                raise PefError("PEF relocation run past section")
            for _ in range(count):
                add(value)

        def take_u16() -> int:
            nonlocal ip
            if ip + 2 > len(ops):
                raise PefError("truncated PEF relocation program")
            (v,) = struct.unpack_from(">H", ops, ip)
            ip += 2
            return v

        top2 = op >> 14
        top3 = op >> 13
        if top2 == 0:
            skipped = ((op >> 6) & 0xFF) * 4
            if position + skipped > n:
                raise PefError("PEF relocation address overflow")
            position += skipped
            run(op & 63, d)
        elif top3 == 2:
            sub = (op >> 9) & 0xF
            count = (op & 511) + 1
            if sub == 0:
                run(count, c)
            elif sub == 1:
                run(count, d)
            elif sub == 2:
                if count > (n - position) // 12:
                    raise PefError("PEF transition-vector relocation overflow")
                for _ in range(count):
                    add(c)
                    add(d)
                    position += 4
            elif sub == 3:
                if count > (n - position) // 8:
                    raise PefError("PEF transition-vector relocation overflow")
                for _ in range(count):
                    add(c)
                    add(d)
            elif sub == 4:
                if count > (n - position) // 8:
                    raise PefError("PEF transition-vector relocation overflow")
                for _ in range(count):
                    add(d)
                    position += 4
            elif sub == 5:
                if import_index + count > 0xFFFFFFFF:
                    raise PefError("PEF import run overflow")
                for _ in range(count):
                    add(imported_value(import_index))
                    import_index += 1
            else:
                raise PefError(f"unknown PEF relocation value opcode {op:#06x}")
        elif top3 == 3:
            sub = (op >> 9) & 0xF
            index = op & 511
            if sub == 0:
                import_index = index
                add(imported_value(import_index))
                import_index += 1
            elif sub == 1:
                c = adjust(index)
            elif sub == 2:
                d = adjust(index)
            elif sub == 3:
                add(adjust(index))
            else:
                raise PefError(f"unknown PEF relocation index opcode {op:#06x}")
        elif (op >> 12) == 8:
            skipped = (op & 4095) + 1
            if position + skipped > n:
                raise PefError("PEF relocation address overflow")
            position += skipped
        elif (op >> 12) == 9 or (op >> 10) == 0x2C:
            if (op >> 12) == 9:
                chunks = ((op >> 8) & 15) + 1
                times = (op & 255) + 1
            else:
                chunks = ((op >> 6) & 15) + 1
                times = ((op & 63) << 16) | take_u16()
            if chunks > start // 2:
                raise PefError("PEF repeat before relocation stream")
            if repeat_at is None:
                repeat_at, repeat_left = start, times
            elif repeat_at != start:
                raise PefError("nested PEF relocation repeat")
            if repeat_left:
                repeat_left -= 1
                ip = start - 2 * chunks
            else:
                repeat_at = None
        elif (op >> 10) in (0x28, 0x29):
            value = ((op & 1023) << 16) | take_u16()
            if (op >> 10) == 0x28:
                if value > n:
                    raise PefError("PEF relocation position outside section")
                position = value
            else:
                import_index = value
                add(imported_value(import_index))
                import_index += 1
        elif (op >> 10) == 0x2D:
            sub = (op >> 6) & 0xF
            index = ((op & 63) << 16) | take_u16()
            if sub == 0:
                add(adjust(index))
            elif sub == 1:
                c = adjust(index)
            elif sub == 2:
                d = adjust(index)
            else:
                raise PefError(f"unknown PEF large section opcode {op:#06x}")
        else:
            raise PefError(f"unknown PEF relocation opcode {op:#06x}")
    if repeat_at is not None:
        raise PefError("unfinished PEF relocation repeat")


@dataclass
class LoadedPef:
    """Where a container's sections landed, and the entry/TOC the
    loader header names (entry already dereferenced when the main
    section holds a routine descriptor rather than code)."""

    load_addrs: dict[int, int]          # section index -> guest address
    adjusts: list[int]                  # per section: load - default
    end: int                            # first guest address past sections
    entry_pc: int                       # code address to start at
    toc_base: int | None                # r2 at entry (data section base)
    images: dict[int, bytearray]        # relocated section images


def _align_up(value: int, alignment: int) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


def _is_descriptor_stub(mem, at: int) -> bool:
    """Whether a Metrowerks routine-descriptor stub sits at ``at``:
    ``lwz r4,disp(r2); lwz r5,0(r4); mr r3,r2; mtctr r5; lwz r2,4(r4);
    bctr`` -- the stub a descriptor's code word names when the code
    dispatches through another descriptor in the TOC."""
    try:
        w = [mem.r32(at + 4 * i) for i in range(6)]
    except Exception:                                     # noqa: BLE001 - not RAM
        return False

    def lwz(word: int, rt: int, ra: int) -> bool:
        return word >> 26 == 32 and (word >> 21) & 31 == rt and (word >> 16) & 31 == ra

    return (lwz(w[0], 4, 2)
            and lwz(w[1], 5, 4) and w[1] & 0xFFFF == 0
            and w[2] >> 26 == 31 and (w[2] >> 21) & 31 == 3
            and (w[2] >> 16) & 31 == 2 and (w[2] >> 11) & 31 == 2
            and w[3] >> 26 == 31 and (w[3] >> 21) & 31 == 5
            and (w[3] >> 16) & 31 == 9                    # SPR 9 = CTR
            and lwz(w[4], 2, 4) and w[4] & 0xFFFF == 4
            and w[5] == 0x4E800420)                       # bctr


class PefLoader:
    """Lays out and relocates a PEF container's instantiated sections
    in guest memory.

    Sections sit contiguously from ``base_address`` (their default
    addresses are all 0 in practice, which would overlap), honoring
    each section's alignment.  ``import_values`` supplies the resolved
    address of every imported symbol, in index order — import binding
    (stubs, data) is the caller's side of CFM; this loader only runs
    the relocation program that writes those addresses in."""

    def layout(self, container: PefContainer,
               base_address: int = 0x10000) -> tuple[dict[int, int], int]:
        """Where the instantiated sections will sit, contiguously from
        ``base_address`` honoring alignments: (section index -> guest
        address, first address past the last section)."""
        load_addrs: dict[int, int] = {}
        cursor = base_address
        for index, sec in enumerate(container.sections):
            if not container.instantiated(index):
                continue
            align = max(16, 1 << sec.alignment) if sec.alignment <= 16 else 16
            cursor = _align_up(cursor, align)
            load_addrs[index] = cursor
            cursor += max(sec.total_size, sec.unpacked_size)
        return load_addrs, cursor

    def toc_base(self, container: PefContainer,
                 load_addrs: dict[int, int]) -> int | None:
        """The TOC anchor for a layout: the first instantiated data
        section (kind 1 or 6).  Routine descriptors' TOC words and the
        initial r2 both point here."""
        for index in sorted(load_addrs):
            if container.sections[index].section_kind in (
                    SECTION_KIND_CODE, SECTION_KIND_LOADER,
                    SECTION_KIND_DEBUG):
                continue
            return load_addrs[index]
        return None

    def load(self, container: PefContainer, mem,
             import_values: list[int], base_address: int = 0x10000) -> LoadedPef:
        """Load, relocate, and write the sections; return where they
        landed.  ``mem`` needs ``write(addr, bytes)`` and ``r32(addr)``."""
        loader = container.loader
        load_addrs, cursor = self.layout(container, base_address)

        def adjust(index: int) -> int:
            if index not in load_addrs:
                raise PefError(f"relocation names uninstantiated section {index}")
            return (load_addrs[index] - container.sections[index].default_address) & 0xFFFFFFFF

        adjusts = [adjust(i) if i in load_addrs else 0
                   for i in range(len(container.sections))]
        images = {i: container.section_image(i) for i in load_addrs}

        def imported_value(index: int) -> int:
            if index >= len(import_values):
                raise PefError(f"relocation names missing import {index}")
            return import_values[index]

        for reloc in container.reloc_sections():
            if reloc.section_index not in images:
                raise PefError(f"relocation targets unloaded section "
                               f"{reloc.section_index}")
            relocate_section(container.reloc_ops(reloc),
                             images[reloc.section_index], adjusts,
                             imported_value)

        for index, image in images.items():
            if image:
                mem.write(load_addrs[index], bytes(image))

        # TOC anchor: the first instantiated data section (kind 1 or 6).
        toc_base = self.toc_base(container, load_addrs)

        # Entry: the loader's main (section, offset).  Code section:
        # start there.  Anything else holds a routine descriptor
        # [code, toc] the relocation program has just filled in.
        entry_pc = 0
        entry_toc = toc_base
        if loader is not None and loader.main_section in load_addrs:
            at = load_addrs[loader.main_section] + loader.main_offset
            sec = container.sections[loader.main_section]
            if sec.section_kind == SECTION_KIND_CODE:
                entry_pc = at
            elif loader.main_offset + 8 <= len(images[loader.main_section]):
                entry_pc = mem.r32(at)
                entry_toc = mem.r32(at + 4)
        # SK8 1.2 PPC's entry descriptors point 2 bytes past their
        # stubs (and its TOC word is odd in the same way): the stub
        # itself sits at the 4-aligned address just below, clean
        # Metrowerks descriptor code, but the descriptor names
        # entry+2, where execution dies.  Snap only on the stub
        # pattern, so a well-formed PEF is untouched.
        if entry_pc % 4 == 2 and _is_descriptor_stub(mem, entry_pc - 2):
            entry_pc -= 2
        if entry_toc and entry_toc % 4:
            aligned_toc = entry_toc & ~3
            if aligned_toc == toc_base or aligned_toc in load_addrs.values():
                entry_toc = aligned_toc
        if not entry_pc:
            for index in sorted(load_addrs):
                if container.sections[index].section_kind == SECTION_KIND_CODE:
                    entry_pc = load_addrs[index]
                    entry_toc = toc_base
                    break

        return LoadedPef(load_addrs=load_addrs, adjusts=adjusts, end=cursor,
                         entry_pc=entry_pc, toc_base=entry_toc, images=images)


__all__ = [
    "PefError",
    "PefHeader",
    "PefSection",
    "PefLoaderHeader",
    "PefImportedLibrary",
    "PefImportedSymbol",
    "PefRelocSection",
    "PefContainer",
    "PefLoader",
    "LoadedPef",
    "data_fork_is_pef",
    "pef_container_offset",
    "find_pef_container",
    "unpack_pattern",
    "relocate_section",
    "PEF_MAGIC",
    "SECTION_KIND_CODE",
    "SECTION_KIND_LOADER",
]
