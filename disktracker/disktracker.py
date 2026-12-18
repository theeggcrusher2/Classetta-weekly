"""Core reader/writer for the DiskTracker 2 .dtc format."""

import struct
from dataclasses import dataclass
from typing import List, Union

HEADER_SIZE = 0x2F0
ITEM_FRONT = 39

# Disk Tracker 1.x layout (from the .dt1 samples, cross-checked against
# the 2.x conversion code in the OS X binary): a 0x37e-byte header, then
# per disk a 76-byte volume record followed by `descendants`
# variable-length item records (36 fixed bytes, then a Pascal name).
# A gap of padding may follow before the next volume record.
V1_HEADER_SIZE = 0x37e
V1_VOLUME_SIZE = 76
V1_ITEM_BASE = 37       # 36 fixed bytes, name length at +0x24, name at +0x25
V1_SCAN_LIMIT = 0x4000  # max gap searched for the next volume record

try:
    b'\xa5'.decode('mac_roman')

    def _decode_mac_roman(b: bytes) -> str:
        return b.decode('mac_roman', 'replace')
except LookupError:
    def _decode_mac_roman(b: bytes) -> str:
        return b.decode('latin-1', 'replace')

@dataclass(slots=True)
class RecordRef:
    """Cheap index entry for one record; no Item object is built."""
    offset: int
    end: int
    depth: int
    kind: str
    name: str
    size: int = 0
    type: bytes = b""
    creator: bytes = b""
    items: int = 0
    descendants: int = 0
    created: int = 0
    modified: int = 0


@dataclass
class Disk:
    name: str
    items: int
    created: int
    modified: int
    offset: int
    suffix: bytes

@dataclass
class Item:
    kind: str  # 'disk' | 'file' | 'folder'
    name: str
    offset: int = 0
    type: bytes = b''
    creator: bytes = b''
    size: int = 0
    parent: int = 0
    created: int = 0
    modified: int = 0
    depth: int = 0
    items: int = 0
    descendants: int = 0
    tail: bytes = b''
    front: bytes = b''
    suffix: bytes = b''
    # Exact bytes of the original record, used by write_dtc_preserving
    # so an unmodified catalog round-trips byte-for-byte.
    raw: bytes = b''
    end: int = 0
    finder_flags: int = 0  # Platterdex display metadata, not a dt2 field
    deleted: bool = False  # Platterdex update marker: omit this record

def parse_dtc(data: bytes) -> List[Item]:
    """Parse a .dtc or .dt1 file (auto-detecting 1.x or 2.x format)."""
    if data[:8] == b'disktrak':
        if len(data) >= 0x10 and struct.unpack('>I', data[12:16])[0] == 1:
            return parse_dtc_v1(data)
        items = _parse_dtc_v2(data)
        if items:
            return items
        # DiskTracker 2.0 writes version-2 catalogs whose records use the
        # older 40-byte front + Pascal name layout.
        return _parse_dtc_v2_legacy(data)
    return parse_dtc_v1(data)


def is_legacy_v2(data: bytes) -> bool:
    """True for a version-2 catalog using DiskTracker 2.0's item layout."""
    if data[:8] != b'disktrak' or len(data) < 0x10:
        return False
    if struct.unpack('>I', data[12:16])[0] != 2:
        return False
    return bool(_parse_dtc_v2_legacy(data))


def _parse_dtc_v2_legacy(data: bytes) -> List[Item]:
    """Parse the record layout written by DiskTracker 2.0.

    The header and volume header are shared with 2.4.7, but each item is
    a 40-byte front followed by a Pascal name and has no trailing byte.
    """
    out: List[Item] = []
    known = (b'TEXT', b'APPL', b'PARM', b'LPAG', b'LTMP', b'ttro',
             b'\x00\x00\xff\xff', b'icon')
    candidates = []
    for pos in range(HEADER_SIZE + 0x7C, len(data) - 41):
        if data[pos + 2:pos + 6] not in known:
            continue
        nl = data[pos + 40]
        if not (1 <= nl <= 80 and pos + 41 + nl <= len(data)):
            continue
        name = data[pos + 41:pos + 41 + nl]
        if not all(b >= 0x20 or b == 0x0D for b in name):
            continue
        candidates.append((pos, pos + 41 + nl))
    # Keep non-overlapping records in file order.
    starts = []
    last = HEADER_SIZE + 0x7C
    for pos, end in candidates:
        if pos >= last:
            starts.append((pos, end))
            last = end

    off = HEADER_SIZE
    while off + 0x7C <= len(data):
        count = struct.unpack('>I', data[off + 0x14:off + 0x18])[0]
        nlen = data[off + 0x18]
        if not (1 <= nlen <= 0x30 and all(b >= 0x20 for b in data[off + 0x19:off + 0x19 + nlen])):
            break
        name = _decode_mac_roman(data[off + 0x19:off + 0x19 + nlen])
        disk_end = off + 0x7C
        out.append(Item(kind='disk', name=name, offset=off, items=count,
                        front=data[off:off + 0x40], suffix=data[off + 0x40:disk_end],
                        raw=data[off:disk_end], end=disk_end))
        for pos, end in starts:
            if pos < disk_end or pos >= len(data) or data[off + 0x14:off + 0x18] == b'\x00' * 4:
                continue
            raw = data[pos:end]
            flags = struct.unpack_from('>H', raw, 0)[0]
            out.append(Item(
                kind='folder' if flags & 0x8000 else 'file',
                name=_decode_mac_roman(raw[41:]), offset=pos, end=end,
                type=raw[2:6], creator=raw[6:10],
                size=struct.unpack_from('>I', raw, 14)[0],
                parent=struct.unpack_from('>I', raw, 18)[0],
                created=struct.unpack_from('>I', raw, 22)[0],
                modified=struct.unpack_from('>I', raw, 26)[0],
                depth=struct.unpack_from('>H', raw, 30)[0],
                items=struct.unpack_from('>I', raw, 32)[0],
                descendants=struct.unpack_from('>I', raw, 36)[0],
                front=raw[:40], raw=raw,
            ))
        break
    return out


def _v1_volume_ok(data: bytes, off: int) -> bool:
    if off + V1_VOLUME_SIZE > len(data):
        return False
    rec = data[off:off+V1_VOLUME_SIZE]
    ln = rec[0x24]
    if not (1 <= ln <= 39 and off + 0x25 + ln <= len(data)):
        return False
    name = rec[0x25:0x25+ln]
    if not all(b >= 0x20 for b in name):
        return False
    items, desc = struct.unpack('>II', rec[0x1c:0x24])
    if not (0 < desc <= 500000):
        return False
    created, modified = struct.unpack('>II', rec[0x12:0x1a])
    if created <= 0x80000000 and modified <= 0x80000000:
        return False
    depth, = struct.unpack('>H', rec[0x1a:0x1c])
    return depth == 0


def _v1_scan(data: bytes, start: int, limit: int) -> Union[int, None]:
    for off in range(start, min(start + limit, len(data) - V1_VOLUME_SIZE)):
        if _v1_volume_ok(data, off):
            return off
    return None


def parse_dtc_v1(data: bytes) -> List[Item]:
    """Parse Disk Tracker 1.x format files (lacking comments, notes, and large volume extensions)."""
    if data[:8] != b'disktrak' or len(data) < V1_HEADER_SIZE:
        return []
    out: List[Item] = []
    off = V1_HEADER_SIZE if _v1_volume_ok(data, V1_HEADER_SIZE) else _v1_scan(data, V1_HEADER_SIZE, V1_SCAN_LIMIT)
    while off is not None and len(out) < 500000:
        rec = data[off:off+V1_VOLUME_SIZE]
        ln = rec[0x24]
        name = _decode_mac_roman(rec[0x25:0x25+ln])
        created, modified = struct.unpack('>II', rec[0x12:0x1a])
        items, desc = struct.unpack('>II', rec[0x1c:0x24])
        
        disk_item = Item(
            kind='disk',
            name=name,
            offset=off,
            created=created,
            modified=modified,
            depth=0,
            items=desc,          # total descendants count for v2 parity
            descendants=items,   # immediate children count
            front=rec,
            raw=data[off:off + V1_VOLUME_SIZE],
            end=off + V1_VOLUME_SIZE,
        )
        out.append(disk_item)
        off += V1_VOLUME_SIZE

        truncated = False
        for _ in range(desc):
            if off + V1_ITEM_BASE > len(data):
                truncated = True
                break
            it_bytes = data[off:]
            if len(it_bytes) < V1_ITEM_BASE:
                truncated = True
                break
            flags, = struct.unpack('>H', it_bytes[0:2])
            typ = it_bytes[2:6]
            cre = it_bytes[6:10]
            size, parent, created, modified = struct.unpack('>IIII', it_bytes[10:26])
            depth, items_c, desc_c = struct.unpack('>HII', it_bytes[26:36])
            iln = it_bytes[36]
            if off + V1_ITEM_BASE + iln > len(data):
                truncated = True
                break
            iname = _decode_mac_roman(it_bytes[37:37+iln])
            
            is_folder = (flags & 0x8000) or (typ[2:] == b'\xff\xff')
            kind = 'folder' if is_folder else 'file'
            
            item = Item(
                kind=kind,
                name=iname,
                offset=off,
                type=typ,
                creator=cre,
                size=size,
                parent=parent,
                created=created,
                modified=modified,
                depth=depth,
                items=items_c,
                descendants=desc_c,
                front=it_bytes[:V1_ITEM_BASE],
                raw=data[off:off + V1_ITEM_BASE + iln],
                end=off + V1_ITEM_BASE + iln,
            )
            out.append(item)
            off += V1_ITEM_BASE + iln
        if truncated:
            break
        off = _v1_scan(data, off, V1_SCAN_LIMIT)
    return out


def _is_disk_record(data: bytes, off: int) -> bool:
    """Check if off points to a valid disk record header.

    Disk records: four NUL bytes at +1, a plausible count at +0x14, a valid
    name length at +0x52 and a printable name at +0x53, with the same name
    echoed at +0x19 (embedded volume-name field).  The echo matches every
    known disk record in the corpus and rejects item records and catalog
    junk, so b0 is not constrained.  The count may be 0: an empty disk is
    a real record (no items follow it), and the echo guard above is what
    keeps a stray run of zero bytes from passing as one.
    """
    if off + 0x53 >= len(data):
        return False
    if data[off + 1:off + 5] != b'\x00\x00\x00\x00':
        return False
    count = struct.unpack('>I', data[off + 0x14:off + 0x18])[0]
    if count > 1_000_000:
        return False
    nlen = data[off + 0x52]
    if not (1 <= nlen <= 63):
        return False
    if off + 0x53 + nlen > len(data):
        return False
    name = data[off + 0x53:off + 0x53 + nlen]
    if not _disk_name_ok(name):
        return False
    return data[off + 0x19:off + 0x19 + nlen] == name


_NAME_CTRL_OK = frozenset(range(0x00, 0x20)) | {0x7F}


def _disk_name_ok(name: bytes) -> bool:
    """Disk records have printable names; binary junk can echo itself.

    Requiring no embedded NUL and few control bytes rejects false disk
    records found inside file data, whose name and +0x19 echo can still
    happen to match.
    """
    core = name.rstrip(b"\x00")
    if not core or b"\x00" in core or b"\x3a" in core:
        return False
    control = sum(1 for b in core if b < 0x20 or b == 0x7F)
    return control <= max(1, len(core) // 10)


def _name_ok(name: bytes) -> bool:
    """Name bytes.  Disk Tracker does not sanitize: real names in the
    corpus contain NULs, 0x01-0x03, LF/CR, 0x7f and Shift-JIS lead/trail
    bytes anywhere.  Failures we keep: empty (NUL-only) names, and names
    containing ':' (0x3A), the Classic Mac OS path separator, which real
    filenames never contain — it appears only in mount-path suffix junk
    (e.g. 'Volumes/AP Ref & Pres Winter 91:92')."""
    stripped = name.rstrip(b'\x00')
    if not stripped:
        return False
    return b'\x3a' not in stripped


def _plain_type(typ: bytes, creator: bytes) -> bool:
    """True when both four-byte codes are printable MacRoman-ish bytes."""
    return (all(32 <= b < 127 or b >= 0x80 for b in typ)
            and all(32 <= b < 127 or b >= 0x80 for b in creator))


def _name_clean(name: bytes) -> bool:
    """Guard for records whose type/creator carry control bytes.

    Export text from the original app shows real control-byte codes only
    on ordinary printable names.  A phantom record found inside binary
    data nearly always has a name full of NULs and control bytes.
    """
    core = name.rstrip(b'\x00')
    if not core:
        return False
    trailing = len(name) - len(core)
    control = sum(1 for b in core
                  if (b < 0x20 and b not in (9, 10, 13)) or b == 0x7F)
    return trailing <= 1 and control <= max(1, len(core) // 12)


def _decode_name(b: bytes) -> str:
    try:
        return b.decode('utf-8')
    except UnicodeDecodeError:
        return _decode_mac_roman(b)


def _type_ok(typ: bytes, creator: bytes = b'') -> bool:
    # Real DiskTracker catalogs contain four-byte type codes with control
    # bytes: the ASR export alone has b'\nWP1' (307 items), b'\nWP2' (68)
    # and creators such as b'\n\x1aWP'.  Printability cannot be required
    # here; _parse_item_at checks the name instead when a type is odd.
    if len(typ) == 4:
        return True
    if typ[2:] == b'\xff\xff':
        return True
    if typ[0] == 0 and typ[2] == 0 and typ[3] == 0:
        # Embedded-archive/no-type record: 00 <flags> 00 00
        return True
    if creator == b'pdos':
        # PC Exchange DOS/MacBinary records carry binary type codes
        return True
    if creator == b'jedi':
        # AppleWorks stationery embedded parts: binary type codes
        # (00 1a 1e 34, 00 15 38 94, ...) with creator 'jedi'
        return True
    if creator == b'edi\xa9' and len(typ) == 4 and typ[3] == ord('j'):
        # AppleWorks stationery embedded parts, split across the
        # type/creator boundary ('14 00 07 6a' + 'edi\xa9' = 'jedi\xa9')
        return True
    if (typ, creator) in ((b'\x00\x00\x52\x33', b'\x58\x50\x00\x00'),
                          (b'\x00\x00\x2a\x2a', b'\x2a\x2a\x00\x00')):
        # AppleWorks stationery part signature ('Signature\r' items, b0=0x48)
        return True
    return all(32 <= b < 127 or b >= 0x80 for b in typ)


def _wide_tail(typ: bytes) -> bool:
    """Records in the embedded/no-type family (or folders) carry a 5-byte tail."""
    if typ[2:] == b'\xff\xff':
        return True
    return typ[0] == 0 and typ[2] == 0 and typ[3] == 0


def _front_fields(data: bytes, off: int) -> dict:
    lb = off + ITEM_FRONT
    return {
        'type': data[off + 1:off + 5],
        'creator': data[off + 5:off + 9],
        'size': struct.unpack('>I', data[off + 13:off + 17])[0],
        'parent': struct.unpack('>I', data[off + 17:off + 21])[0],
        'created': struct.unpack('>I', data[off + 21:off + 25])[0],
        'modified': struct.unpack('>I', data[off + 25:off + 29])[0],
        'depth': struct.unpack('>H', data[off + 29:off + 31])[0],
        'items': struct.unpack('>I', data[off + 31:off + 35])[0],
        'descendants': struct.unpack('>I', data[off + 35:off + 39])[0],
    }


# Item counts in a real catalog are bounded by the disk's item total;
# the largest disk in the corpus holds 281,958 items.  Phantoms that
# start inside binary data routinely carry 32-bit garbage here.
MAX_ITEM_DEPTH = 64
MAX_ITEM_COUNT = 1_000_000


def _plausible_front(f: dict) -> bool:
    """Reject records whose fixed fields are obviously binary garbage."""
    return (1 <= f['depth'] <= MAX_ITEM_DEPTH
            and f['items'] <= MAX_ITEM_COUNT
            and f['descendants'] <= MAX_ITEM_COUNT)


def _parse_item_at(data: bytes, off: int, lookahead: bool = True):
    """Parse item record at off. Returns (Item, next_offset) or None.

    Handles the long-name variant: 39-byte front, 0xe1 marker at the length
    byte, 31-byte truncated name, NUL, 8-byte meta, full UTF-8 name, NUL.
    """
    if off + ITEM_FRONT + 2 > len(data):
        return None
    f = _front_fields(data, off)
    if not _plausible_front(f):
        return None
    typ = f['type']
    if not _type_ok(typ, f['creator']):
        return None
    is_folder = typ[2:] == b'\xff\xff'
    tail_len = 5 if _wide_tail(typ) else 1
    lb = off + ITEM_FRONT
    ln = data[lb]
    if ln >= 0xC0:
        # Long-name variant: 39-byte front, length-marker byte ln, name1 of
        # (256 - ln) bytes, NUL, 8-byte meta.  The meta's last byte is the
        # full-name field length in bytes (0 means name1 is the complete
        # name).  The stored full name is the real name followed by trailing
        # binary junk; the real name ends at the first NUL byte (this also
        # matches name1, which is the real name truncated to name1_len).
        name1_len = 256 - ln
        if not (1 <= name1_len <= 63):
            return None
        name1 = data[lb + 1:lb + 1 + name1_len]
        if len(name1) < name1_len or data[lb + 1 + name1_len] != 0:
            return None
        mp = lb + 2 + name1_len
        # Candidate meta positions: the exact byte after name1's NUL (most
        # records — meta often begins with NULs, e.g. flen==0 records carry
        # no full name), or the first non-NUL byte for writers that
        # zero-pad between name1's NUL and the meta.  Pick the candidate
        # whose next_off lands on a parseable record; otherwise keep the
        # exact position (historical behaviour).
        candidates = [mp]
        m2 = mp
        while m2 < len(data) and data[m2] == 0:
            m2 += 1
        if m2 != mp:
            candidates.append(m2)
        picked = None
        fallback = None
        for cand in candidates:
            if cand + 8 > len(data):
                continue
            meta = data[cand:cand + 8]
            flen = meta[7]
            fp = cand + 8
            if flen:
                full = data[fp:fp + flen]
                if len(full) < flen:
                    continue
                name = full.split(b'\x00', 1)[0]
                next_off = fp + flen + 1
            else:
                name = name1.split(b'\x00', 1)[0]
                next_off = fp + 8
            if not name:
                continue
            if fallback is None:
                fallback = (name, next_off)
            if next_off <= len(data) and (
                    _is_disk_record(data, next_off)
                    or (lookahead and _parse_ref(
                        data, next_off, lookahead=False) is not None)):
                picked = (name, next_off)
                break
        if picked is None:
            picked = fallback
        if picked is None:
            return None
        name, next_off = picked
        if not (_plain_type(typ, f['creator']) or _name_clean(name1)):
            return None
        item = Item(kind='folder' if is_folder else 'file',
                    name=_decode_name(name.rstrip(b'\x00')), offset=off,
                    type=typ, creator=f['creator'], size=f['size'],
                    parent=f['parent'], created=f['created'], modified=f['modified'],
                    depth=f['depth'], items=f['items'], descendants=f['descendants'],
                    tail=b'', front=data[off:lb + 1],
                    raw=data[off:next_off], end=next_off)
        return item, next_off
    if not (1 <= ln <= 63):
        return None
    if lb + 1 + ln > len(data):
        return None
    name_bytes = data[lb + 1:lb + 1 + ln]
    if not _name_ok(name_bytes):
        return None
    if not (_plain_type(typ, f['creator']) or _name_clean(name_bytes)):
        return None
    if lb + 1 + ln + tail_len > len(data):
        return None
    item = Item(kind='folder' if is_folder else 'file',
                name=_decode_name(name_bytes.rstrip(b'\x00')), offset=off,
                type=typ, creator=f['creator'], size=f['size'],
                parent=f['parent'], created=f['created'], modified=f['modified'],
                depth=f['depth'], items=f['items'], descendants=f['descendants'],
                tail=data[lb + 1 + ln:lb + 1 + ln + tail_len],
                front=data[off:lb + 1],
                raw=data[off:lb + 1 + ln + tail_len],
                end=lb + 1 + ln + tail_len)
    return item, item.end


def _is_item_start(data: bytes, off: int) -> bool:
    return _parse_item_at(data, off) is not None


def _item_chain_ok(data: bytes, parsed) -> bool:
    """True if the record following a parsed item is itself parseable
    (as an item or a disk record).  Rejects phantom one-off parses.
    A successor that lands exactly at end of data is accepted: a disk
    whose only record ends the file has nothing to chain against."""
    _, nxt = parsed
    if nxt == len(data):
        return True
    return _is_item_start(data, nxt) or _is_disk_record(data, nxt)


def _find_first_item(data: bytes, after_name: int, max_scan: int = 5000) -> int | None:
    """Scan forward from after_name to find first real item record.

    Disk record suffix length varies (mount path, source location, network
    info), so items cannot be assumed to start at after_name + 308.  First
    item has depth=1, parses cleanly, and its successor must parse too —
    single phantom records in the header suffix pass a depth==1 test.
    """
    end = min(after_name + max_scan, len(data))
    fallback = None
    for candidate in range(after_name, end):
        depth = int.from_bytes(data[candidate + 29:candidate + 31], 'big')
        if depth != 1:
            continue
        parsed = _parse_item_at(data, candidate)
        if parsed is None:
            continue
        if _item_chain_ok(data, parsed):
            return candidate
        if fallback is None:
            # Some catalogs have a few pad bytes between the first item
            # and its successor. Accept a depth-1 record whose successor
            # appears just past the gap, but only as a fallback.
            nxt = parsed[1]
            for probe in range(nxt, min(nxt + 16, len(data))):
                if (_parse_item_at(data, probe) is not None
                        or _is_disk_record(data, probe)):
                    fallback = candidate
                    break
    return fallback


def _next_disk_record(data: bytes, start: int) -> int:
    """Offset of the next disk record at or after start, or len(data):
    where a disk record with no items (an empty disk, or one whose items
    no longer parse) ends and the following one begins."""
    for probe in range(start, len(data)):
        if _is_disk_record(data, probe):
            return probe
    return len(data)


def _parse_dtc_v2(data: bytes) -> List[Item]:
    """Parse Disk Tracker 2 .dtc format."""
    out: List[Item] = []
    off = HEADER_SIZE
    while off < len(data) - 0x52:
        # Skip to next disk record if current position isn't one
        if not _is_disk_record(data, off):
            off += 1
            continue

        count = struct.unpack('>I', data[off + 0x14:off + 0x18])[0]
        nlen = data[off + 0x52]
        name = _decode_mac_roman(data[off + 0x53:off + 0x53 + nlen])
        after = off + 0x53 + nlen

        # Find where first item starts (suffix length is variable)
        first_item = _find_first_item(data, after) if count > 0 else None
        if first_item is None:
            # An empty disk (count 0), or one whose items no longer
            # parse: the record still counts, ending where the next
            # disk record begins (or at the end of the data).
            end = _next_disk_record(data, after)
            out.append(Item(kind='disk', name=name, offset=off, items=count,
                            created=struct.unpack('>I', data[off + 6:off + 10])[0],
                            modified=struct.unpack('>I', data[off + 10:off + 14])[0],
                            suffix=data[after:end],
                            front=data[off:after],
                            raw=data[off:end], end=end))
            off = end
            continue

        disk_rec = Item(kind='disk', name=name, offset=off, items=count,
                        created=struct.unpack('>I', data[off + 6:off + 10])[0],
                        modified=struct.unpack('>I', data[off + 10:off + 14])[0],
                        suffix=data[after:first_item],
                        front=data[off:after],
                        raw=data[off:first_item], end=first_item)
        out.append(disk_rec)
        off = first_item

        # Parse items for this disk until count is reached or next disk found
        while count > 0 and off + 40 <= len(data):
            # Stop at next disk record
            if _is_disk_record(data, off):
                break

            parsed = _parse_item_at(data, off)
            if parsed is not None:
                item, off = parsed
                out.append(item)
                count -= 1
                continue

            # Unparseable record: find the next plausible item record (or
            # disk record) within a bounded window and count the skipped
            # span as one item so per-disk counts stay aligned.
            nxt = None
            probe_end = min(off + 512, len(data) - 40)
            for probe in range(off + 1, probe_end):
                if _is_disk_record(data, probe):
                    nxt = probe
                    break
                if _parse_item_at(data, probe) is not None:
                    nxt = probe
                    break
            if nxt is None:
                break
            gap = data[off:nxt]
            # A few pad bytes between records are not a missing item.
            if not (len(gap) <= 16 and all(b == 0 for b in gap)):
                count -= 1
            off = nxt

    return out


def _parse_ref(data: bytes, off: int, lookahead: bool = True):
    """Parse a record into a RecordRef without allocating an Item."""
    if off + ITEM_FRONT + 2 > len(data):
        return None
    f = _front_fields(data, off)
    if not _plausible_front(f):
        return None
    typ = f['type']
    if not _type_ok(typ, f['creator']):
        return None
    is_folder = typ[2:] == b'\xff\xff'
    tail_len = 5 if _wide_tail(typ) else 1
    lb = off + ITEM_FRONT
    ln = data[lb]
    if ln >= 0xC0:
        # Long-name records are rare; reuse the full parser for them.
        parsed = _parse_item_at(data, off, lookahead=lookahead)
        if parsed is None:
            return None
        item, nxt = parsed
        return RecordRef(off, nxt, f['depth'], item.kind, item.name,
                         f['size'], typ, f['creator'], f['items'],
                         f['descendants'], f['created'], f['modified'])
    if not (1 <= ln <= 63):
        return None
    name_bytes = data[lb + 1:lb + 1 + ln]
    if not _name_ok(name_bytes):
        return None
    if not (_plain_type(typ, f['creator']) or _name_clean(name_bytes)):
        return None
    end = lb + 1 + ln + tail_len
    if end > len(data):
        return None
    return RecordRef(off, end, f['depth'],
                     'folder' if is_folder else 'file',
                     _decode_name(name_bytes.rstrip(b'\x00')),
                     f['size'], typ, f['creator'], f['items'],
                     f['descendants'], f['created'], f['modified'])


def scan_records(data) -> List[RecordRef]:
    """Walk a v2 catalog, collecting offsets and display fields only.

    This is the index used by Platterdex's lazy document. It deliberately
    does not build ``Item`` objects, so opening a large catalog is cheap.
    """
    out: List[RecordRef] = []
    if data[:8] != b'disktrak' or data[12:16] == struct.pack('>I', 1):
        return out
    off = HEADER_SIZE
    while off < len(data) - 0x52:
        if not _is_disk_record(data, off):
            off += 1
            continue
        count = struct.unpack('>I', data[off + 0x14:off + 0x18])[0]
        nlen = data[off + 0x52]
        name = _decode_mac_roman(data[off + 0x53:off + 0x53 + nlen])
        after = off + 0x53 + nlen
        first = _find_first_item(data, after) if count > 0 else None
        if first is None:
            # Empty disk (or unparseable items): keep the record,
            # ending where the next disk record begins.
            end = _next_disk_record(data, after)
            out.append(RecordRef(
                off, end, 0, 'disk', name, items=count,
                created=struct.unpack('>I', data[off + 6:off + 10])[0],
                modified=struct.unpack('>I', data[off + 10:off + 14])[0]))
            off = end
            continue
        out.append(RecordRef(
            off, first, 0, 'disk', name, items=count,
            created=struct.unpack('>I', data[off + 6:off + 10])[0],
            modified=struct.unpack('>I', data[off + 10:off + 14])[0]))
        off = first
        while count > 0 and off + 40 <= len(data):
            if _is_disk_record(data, off):
                break
            ref = _parse_ref(data, off)
            if ref is not None:
                out.append(ref)
                off = ref.end
                count -= 1
                continue
            nxt = None
            for probe in range(off + 1, min(off + 512, len(data) - 40)):
                if _is_disk_record(data, probe) or _parse_ref(data, probe) is not None:
                    nxt = probe
                    break
            if nxt is None:
                break
            gap = data[off:nxt]
            if not (len(gap) <= 16 and all(b == 0 for b in gap)):
                count -= 1
            off = nxt
    return out
