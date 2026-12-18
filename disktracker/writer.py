"""DiskTracker 2 .dtc format writer."""

import dataclasses
import struct
from typing import List, Union
from .disktracker import (
    Disk, Item, HEADER_SIZE, V1_HEADER_SIZE, V1_VOLUME_SIZE, _wide_tail,
)

PAGE_SIZE = 4096

# A DiskTracker catalog is more than records: its header also stores the
# last window layout. The 32-byte block below is the sequence of window and
# column dimensions written by DiskTracker itself (seen in both
# `dt2/ASR Catalog.dt1` at +0x13E and `dt2/1989 Catalog.dtc` at +0x166).
# Without it the legacy application opens the catalog but draws no list
# view, so the file looks empty even though every record is present.
WINDOW_LAYOUT = bytes.fromhex(
    "00f0003200820028"  # 240, 50, 130, 40
    "0028006400640032"  # 40, 100, 100, 50
    "0064003c001e001e"  # 100, 60, 30, 30
    "00c8003c003c00c8"  # 200, 60, 60, 200
)
WINDOW_LAYOUT_V1 = 0x13E
WINDOW_LAYOUT_V2 = 0x166

# In 2.4.7 _ReadInFile restores the front window from a QuickDraw Rect at
# header +0x1E4 (top, left, bottom, right). The values come from a real
# catalog; zeros collapse the window to a sliver.
WINDOW_RECT_V2 = 0x1E4
WINDOW_RECT_V2_BYTES = struct.pack(">4H", 47, 2, 668, 579)

# DiskTracker 2.0/2.4.7 share the volume header, but 2.0 refuses a catalog
# whose volume header is all zero. These canonical values come from a real
# 2.4.7 catalog and are safe defaults for generated catalogs.
VOLUME_HEADER_DEFAULTS = bytes.fromhex(
    "00010002"  # version and volume count
    "efec0002"  # volume signature/checksum
    "efeaffff"  # modification stamp
    "ffff0000"
)
VOLUME_HEADER_DEFAULTS_OFF = 0x270


class DirtyPages:
    """Track which 4 KiB pages a patch touches."""

    def __init__(self, size: int):
        self.size = size
        self.pages: set[int] = set()

    def add(self, start: int, end: int) -> None:
        if end <= start:
            return
        self.pages.update(range(start // PAGE_SIZE,
                                (end - 1) // PAGE_SIZE + 1))


def _utf8_prefix(text: str, limit: int) -> bytes:
    """A prefix of text encoded to UTF-8, no longer than limit bytes,
    cut at a codepoint boundary."""
    out = b''
    for ch in text:
        piece = ch.encode('utf-8')
        if len(out) + len(piece) > limit:
            break
        out += piece
    return out

def write_dtc_v1(items: List[Union[Item, dict]]) -> bytes:
    """Write DiskTracker 1.x records from an item list.

    This is a conversion writer, not a byte-preserving one: 1.x stores
    less metadata than 2.x, so notes and other extended data are lost.
    """
    out = bytearray(V1_HEADER_SIZE)
    out[0:8] = b'disktrak'
    struct.pack_into('>I', out, 0x0C, 1)
    # DiskTracker 1.x checks the same two header markers as 2.x, but at
    # different offsets in the shorter 1.x header: a C string "1.00" at
    # byte 0x1A6 and the literal "mark" at 0x246. Verified against the
    # real `dt2/ASR Catalog.dt1` and DiskTracker 1.0.3's file reader.
    out[0x1A6:0x1AA] = b"1.00"
    out[0x246:0x24A] = b"mark"
    # Restore the window/column layout so the legacy list view is drawn.
    out[WINDOW_LAYOUT_V1:WINDOW_LAYOUT_V1 + len(WINDOW_LAYOUT)] = WINDOW_LAYOUT

    groups: list[tuple[Item, list[Item]]] = []
    for item in items:
        if isinstance(item, Item) and item.kind == 'disk':
            groups.append((item, []))
        elif isinstance(item, Item) and groups:
            groups[-1][1].append(item)
    if not groups:
        groups.append((Item(kind='disk', name='Untitled Disk'), []))

    for disk, children in groups:
        vol = bytearray(V1_VOLUME_SIZE)
        struct.pack_into('>H', vol, 0, 0xa000)
        vol[2:6] = b'\xff\xff\xff\xff'
        struct.pack_into('>I', vol, 0x12, max(disk.created, 0xa0000000))
        struct.pack_into('>I', vol, 0x16, max(disk.modified, 0xa0000000))
        struct.pack_into('>H', vol, 0x1A, 0)
        struct.pack_into('>I', vol, 0x1C, len(children))
        struct.pack_into('>I', vol, 0x20, max(1, len(children)))
        name = disk.name.replace(':', '?').encode('mac_roman', 'replace')[:39]
        vol[0x24] = len(name)
        vol[0x25:0x25 + len(name)] = name
        out.extend(vol)

        for it in children:
            folder = it.kind == 'folder'
            typ = it.type or (b'\x00\x00\xff\xff' if folder else b'TEXT')
            cre = it.creator or b'MACS'
            rec = bytearray(36)  # fixed fields; name length follows at +36
            struct.pack_into('>H', rec, 0, 0x8000 if folder else 0)
            rec[2:6] = typ
            rec[6:10] = cre
            struct.pack_into('>I', rec, 10,
                             min(max(int(it.size), 0), 0xFFFFFFFF))
            struct.pack_into('>I', rec, 14, it.parent)
            struct.pack_into('>I', rec, 18, it.created or 0xa0000000)
            struct.pack_into('>I', rec, 22, it.modified or 0xa0000000)
            struct.pack_into('>H', rec, 26, it.depth)
            struct.pack_into('>I', rec, 28, it.items)
            struct.pack_into('>I', rec, 32, it.descendants)
            nb = it.name.replace(':', '?').encode('mac_roman', 'replace')[:39]
            out.extend(rec)
            out.append(len(nb))
            out.extend(nb)
    return bytes(out)


def catalog_version(data: bytes) -> int:
    """1 for a DiskTracker 1.x catalog, 2 for a 2.x one."""
    if data[:8] == b'disktrak' and len(data) >= 16:
        return struct.unpack_from('>I', data, 12)[0]
    return 1


def _item_record(it: Item) -> bytes:
    """Build one item record from fields (used when ``raw`` is absent)."""
    # dt2 stores sizes as unsigned 32-bit ints. Nested image indexes can
    # sum past that limit; clamp rather than crash the whole scan.
    if it.size < 0 or it.size > 0xFFFFFFFF:
        it.size = min(max(int(it.size), 0), 0xFFFFFFFF)
    is_folder = (it.kind == 'folder')
    typ = it.type if it.type else (b'????' if not is_folder else b'\x00\x00\xff\xff')
    tail_len = 5 if (is_folder or _wide_tail(typ)) else 1
    cre = it.creator if it.creator else b'MACS'

    nb = it.name.encode('mac_roman', 'replace')
    if len(nb) > 63 or ':' in it.name:
        full = it.name.encode('utf-8')
        if len(full) > 255:
            raise ValueError(f"the name {it.name!r} is too long for a Disk Tracker catalog (over 255 bytes encoded)")
        front = bytearray(39)
        if it.front:
            front[:len(it.front)] = it.front
        else:
            front[38] = 0x00
        struct.pack_into('>4s', front, 1, typ)
        struct.pack_into('>4s', front, 5, cre)
        struct.pack_into('>I', front, 13, it.size)
        struct.pack_into('>I', front, 17, it.parent)
        struct.pack_into('>I', front, 21, it.created)
        struct.pack_into('>I', front, 25, it.modified)
        struct.pack_into('>H', front, 29, it.depth)
        struct.pack_into('>I', front, 31, it.items)
        struct.pack_into('>I', front, 35, it.descendants)
        name1 = _utf8_prefix(it.name, 31)
        rec = bytes(front) + b'\xe1' + name1.ljust(31, b'\x00') + b'\x00'
        rec += b'\x80' + b'\x00' * 6 + bytes([len(full)])
        return rec + full + b'\x00'

    rec_len = 39 + 1 + len(nb) + tail_len
    item_b = bytearray(rec_len)
    if it.front:
        item_b[:len(it.front)] = it.front
    else:
        item_b[38] = 0x00
    struct.pack_into('>4s', item_b, 1, typ)
    struct.pack_into('>4s', item_b, 5, cre)
    struct.pack_into('>I', item_b, 13, it.size)
    struct.pack_into('>I', item_b, 17, it.parent)
    struct.pack_into('>I', item_b, 21, it.created)
    struct.pack_into('>I', item_b, 25, it.modified)
    struct.pack_into('>H', item_b, 29, it.depth)
    struct.pack_into('>I', item_b, 31, it.items)
    struct.pack_into('>I', item_b, 35, it.descendants)
    lb = 39
    item_b[lb] = len(nb)
    item_b[lb+1:lb+1+len(nb)] = nb
    if it.tail:
        item_b[lb+1+len(nb):lb+1+len(nb)+len(it.tail)] = it.tail
    return bytes(item_b)


def _item_record_legacy(it: Item) -> bytes:
    """Build a DiskTracker 2.0 item record: 40-byte front + Pascal name."""
    if it.size < 0 or it.size > 0xFFFFFFFF:
        it.size = min(max(int(it.size), 0), 0xFFFFFFFF)
    is_folder = it.kind == 'folder'
    typ = it.type or (b'\x00\x00\xff\xff' if is_folder else b'TEXT')
    cre = it.creator or b'MACS'
    nb = it.name.encode('mac_roman', 'replace')[:255]
    rec = bytearray(40)
    struct.pack_into('>H', rec, 0, 0x8000 if is_folder else 0)
    rec[2:6] = typ
    rec[6:10] = cre
    struct.pack_into('>I', rec, 14, it.size)
    struct.pack_into('>I', rec, 18, it.parent)
    struct.pack_into('>I', rec, 22, it.created)
    struct.pack_into('>I', rec, 26, it.modified)
    struct.pack_into('>H', rec, 30, it.depth)
    struct.pack_into('>I', rec, 32, it.items)
    struct.pack_into('>I', rec, 36, it.descendants)
    return bytes(rec) + bytes([len(nb)]) + nb


def write_dtc(items: List[Union[Item, dict]], original: bytes = None,
              stats: dict = None, patch_counts: bool = False,
              legacy_v2: bool = False) -> bytes:
    """Generate a valid DiskTracker 2 .dtc byte string from items.

    Each disk record owns the non-disk items that follow it in the
    list, in order: a multi-disk list becomes a multi-disk file.

    Pass ``original`` to keep an existing catalog byte-for-byte: the
    original header, every recorded ``Item.raw`` record and the trailing
    bytes are reused. Items without ``raw`` are rebuilt from their
    fields, so an edit can be introduced by clearing that item's raw
    bytes.
    """
    if original is not None:
        # Patch the original bytes instead of rebuilding the file. This
        # keeps trailers, zero padding and print tickets that the parser
        # does not model. An item with raw bytes is copied verbatim; an
        # edited item (raw cleared) is rebuilt in place.
        patches = []
        for i in items:
            if (isinstance(i, Item) and getattr(i, 'offset', 0) >= 0
                    and getattr(i, 'end', 0) > getattr(i, 'offset', 0)):
                if getattr(i, "deleted", False):
                    patches.append((i.offset, i.end, b""))
                    continue
                repl = i.raw if i.raw else (
                    _item_record_legacy(i) if legacy_v2 else _item_record(i)
                )
                patches.append((i.offset, i.end, repl))
        if patches and len(patches) == len(items):
            view = memoryview(original)
            dirty = DirtyPages(len(original))
            counts = {}
            if patch_counts:
                current = None
                for entry in items:
                    if (getattr(entry, "kind", "") == "disk"
                            and getattr(entry, "depth", 0) == 0):
                        current = getattr(entry, "offset", -1)
                        if current >= 0:
                            counts[current] = 0
                    elif (current is not None and current >= 0
                          and not getattr(entry, "deleted", False)):
                        counts[current] += 1
            out = bytearray()
            pos = 0
            for start, end, repl in sorted(patches):
                if start < pos:
                    continue
                if start in counts:
                    updated = bytearray(repl)
                    if len(updated) >= 0x18:
                        struct.pack_into(">I", updated, 0x14, counts[start])
                    repl = bytes(updated)
                out.extend(view[pos:start])
                out.extend(repl)
                dirty.add(start, end)
                pos = end
            out.extend(view[pos:])
            if stats is not None:
                stats["dirty_pages"] = dirty.pages
                stats["page_size"] = PAGE_SIZE
            return bytes(out)

    # Build header (constant block of 0x2F0 bytes, magic 'disktrak')
    header = bytearray(HEADER_SIZE)
    header[0:8] = b'disktrak'
    struct.pack_into('>I', header, 0x0C, 2)  # version 2
    struct.pack_into('>I', header, 0x10, 638) # block size
    # DiskTracker checks two header markers before reading any volumes:
    # a C string "1.00" at byte 0x1C8 and the literal "mark" at 0x268.
    # Ghidra decompilation of _ReadInFile indexes a 32-bit array, so its
    # "[0x72]" and "[0x9a]" are byte offsets 0x1C8 and 0x268.
    header[0x1C8:0x1CC] = b"1.00"
    # DiskTracker 2.0 also reads the two words just after the version
    # string; zero there makes it jump through a bad pointer and crash.
    header[0x1CC:0x1D0] = b"\x00\x01\x00\x01"
    header[0x268:0x26C] = b"mark"
    # Window layout and front-window Rect; see the constants above.
    header[WINDOW_LAYOUT_V2:WINDOW_LAYOUT_V2 + len(WINDOW_LAYOUT)] = WINDOW_LAYOUT
    header[WINDOW_RECT_V2:WINDOW_RECT_V2 + 8] = WINDOW_RECT_V2_BYTES
    header[VOLUME_HEADER_DEFAULTS_OFF:VOLUME_HEADER_DEFAULTS_OFF + 16] = (
        VOLUME_HEADER_DEFAULTS
    )

    # Group items: a disk record and the items that follow it
    groups: list[tuple[Item, list[Item]]] = []
    orphans: list[Item] = []
    for i in items:
        if (isinstance(i, Item) and i.kind == 'disk'
                and getattr(i, 'depth', 0) == 0):
            groups.append((i, []))
        elif isinstance(i, Item) and groups:
            groups[-1][1].append(i)
        elif isinstance(i, Item):
            orphans.append(i)
    if orphans:
        # Items have no disk record ahead of them: give them a default
        # root disk rather than dropping them silently.
        groups.insert(0, (Item(kind='disk', name='Untitled Disk',
                               offset=HEADER_SIZE, items=len(orphans)),
                          orphans))
    elif not groups and items:
        # A lone disk record with no children: keep it but ensure the
        # count is detectable (the parser requires >= 1).
        groups.append((items[0], []))

    preserve = bool(original)
    out = bytearray(original[:HEADER_SIZE]) if preserve else bytearray(header)

    # For each disk, write disk record + suffix + its items
    for disk, disk_items in groups:
        if preserve and isinstance(disk, Item) and disk.raw:
            out.extend(disk.raw)
            for it in disk_items:
                if isinstance(it, Item) and it.raw:
                    out.extend(it.raw)
                else:
                    out.extend(_item_record(it))
            continue
        # A disk record carries its name raw and its echo at +0x19; the
        # parser caps the name at 63 bytes and refuses a ':', and detection
        # needs the echo, so the name fits the space before the raw-name
        # field (0x19 + len <= 0x52). Real HFS volume names never hit that
        # (27 bytes max); a UDF one can, so long or colon-carrying names
        # are truncated at a codepoint boundary and the colon becomes
        # '?' — the catalog is an index, not the disk.
        disk_name = disk.name.replace(':', '?')
        nb_disk = _utf8_prefix(disk_name, 0x52 - 0x19)
        # Disk record header structure
        d_rec = bytearray(0x52 + 1 + len(nb_disk) + 308)
        # pack dates, count, etc.
        struct.pack_into('>I', d_rec, 6, disk.created)
        struct.pack_into('>I', d_rec, 10, disk.modified)
        struct.pack_into('>I', d_rec, 0x14, len(disk_items))

        name_b = nb_disk
        d_rec[0x52] = len(name_b)
        d_rec[0x53:0x53+len(name_b)] = name_b
        # Name echoed at +0x19, as in real Disk Tracker catalogs —
        # the parser's disk-record detection requires it.
        echo_end = 0x19 + len(name_b)
        if echo_end <= 0x52:
            d_rec[0x18] = len(name_b)
            d_rec[0x19:echo_end] = name_b
            # DiskTracker 2.0 reads the volume name from +0x18; 2.4.7
            # moved it to +0x52. Emit both so either version opens it.
        
        # Suffix / padding
        if disk.suffix:
            after = 0x52 + 1 + len(name_b)
            d_rec[after:after+len(disk.suffix)] = disk.suffix

        out.extend(d_rec)

        # dt2 requires the first record under a disk at depth 1. Archive
        # layers can arrive with depths starting at 2 or higher; renumber
        # them relative to this disk's shallowest record.
        deepest_base = min((it.depth for it in disk_items), default=1)
        for it in disk_items:
            if (deepest_base > 1 and it.depth >= deepest_base
                    and not (preserve and getattr(it, "raw", b""))):
                it = dataclasses.replace(it, depth=it.depth - deepest_base + 1)
            out.extend(_item_record(it))

    if preserve:
        # Print tickets, padding and anything after the last record are
        # not modeled; keep the original tail verbatim.
        last_end = max((i.end for i in items if getattr(i, 'end', 0)), default=0)
        if last_end and last_end < len(original):
            out.extend(original[last_end:])

    return bytes(out)
