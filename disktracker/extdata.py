"""DiskTracker 2 extended-data block codec.

DiskTracker keeps item notes, comments, versions, volume aliases and
user volume names outside the catalog's item records.  The layout was
confirmed from a controlled 68k DiskTracker 2.0 sample (a note, comment
and label set on one item) and from the DiskTracker 2.4.7 i386 binary:
the block is written into the catalog's DATA FORK, not its resource
fork.

Block layout (big-endian)::

    u16 total_bytes   # length of the whole block, including this header
    u16 count         # number of entries
    repeat count:
        u16 length    # payload length
        u16 id        # 0 version, 1 comment, 2 item note, ... (see IDs)
        bytes length  # payload

Offsets stored on in-memory item records (at item struct +0x50) point
at an entry inside this block.
"""

import os
import struct
from pathlib import Path
from typing import Dict, Iterable, Tuple

ID_VERSION = 0
ID_COMMENT = 1
ID_ITEM_NOTE = 2
ID_VOLUME_ALIAS = 3
ID_LONG_NAME = 4
ID_USER_VOLUME_NAME = 5
ID_VOLUME_PATH = 6

NAMES = {
    ID_VERSION: "version",
    ID_COMMENT: "comment",
    ID_ITEM_NOTE: "item note",
    ID_VOLUME_ALIAS: "volume alias",
    ID_LONG_NAME: "long name",
    ID_USER_VOLUME_NAME: "user volume name",
    ID_VOLUME_PATH: "volume path",
}

HEADER_SIZE = 4
ENTRY_HEADER_SIZE = 4


def decode(block: bytes) -> Dict[int, bytes]:
    """Decode an ext-data block. Duplicate ids keep the first entry.

    The original lookup also returns the first match, so this matches
    DiskTracker's behaviour when an id appears more than once.
    """
    if len(block) < HEADER_SIZE:
        return {}
    total, count = struct.unpack_from(">HH", block, 0)
    if total and total <= len(block):
        block = block[:total]
    out: Dict[int, bytes] = {}
    pos = HEADER_SIZE
    for _ in range(count):
        if pos + ENTRY_HEADER_SIZE > len(block):
            break
        length, ident = struct.unpack_from(">HH", block, pos)
        pos += ENTRY_HEADER_SIZE
        payload = block[pos:pos + length]
        if len(payload) < length:
            break
        pos += length
        out.setdefault(ident, payload)
    return out


def entries(block: bytes) -> Iterable[Tuple[int, int, bytes]]:
    """Yield ``(id, offset, payload)`` for every entry, in file order.

    ``offset`` is relative to the start of the block and is the value
    DiskTracker stores on an item record when that item uses the entry.
    """
    if len(block) < HEADER_SIZE:
        return
    total, count = struct.unpack_from(">HH", block, 0)
    if total and total <= len(block):
        block = block[:total]
    pos = HEADER_SIZE
    for _ in range(count):
        if pos + ENTRY_HEADER_SIZE > len(block):
            return
        length, ident = struct.unpack_from(">HH", block, pos)
        start = pos
        pos += ENTRY_HEADER_SIZE
        payload = block[pos:pos + length]
        if len(payload) < length:
            return
        pos += length
        yield ident, start, payload


def encode(values: Dict[int, bytes]) -> bytes:
    """Build an ext-data block from an id → payload mapping.

    Ids are emitted in ascending order, as DiskTracker's writer rebuilds
    the block from the entry table rather than preserving old positions.
    """
    body = bytearray()
    for ident in sorted(values):
        payload = bytes(values[ident])
        if len(payload) > 0xFFFF:
            raise ValueError(f"ext data id {ident} is longer than 65535 bytes")
        body += struct.pack(">HH", len(payload), ident)
        body += payload
    total = HEADER_SIZE + len(body)
    if total > 0xFFFF:
        raise ValueError("ext data block is longer than 65535 bytes")
    return struct.pack(">HH", total, len(values)) + bytes(body)


def resource_fork_path(path) -> Path | None:
    """Find an extracted resource fork beside a catalog, if one exists.

    HFS archives unpacked on Linux lose the fork unless the extractor
    wrote a ``name:rsrc`` or AppleDouble ``._name`` sidecar. Checking
    those is cheap and lets a caller report metadata as unavailable
    instead of silently treating it as empty.
    """
    p = Path(path)
    for candidate in (p.with_name(p.name + ":rsrc"),
                      p.with_name("._" + p.name)):
        if candidate.is_file() and candidate.stat().st_size:
            return candidate
    return None


def has_resource_fork(path) -> bool:
    """True when a sidecar or xattr suggests ext data can be read."""
    if resource_fork_path(path) is not None:
        return True
    listxattr = getattr(os, "listxattr", None)
    if listxattr is None:
        return False
    try:
        return "com.apple.ResourceFork" in listxattr(path)
    except (OSError, ValueError):
        return False


def find_blocks(data: bytes) -> Iterable[tuple[int, Dict[int, bytes]]]:
    """Find well-formed ext-data blocks anywhere in a catalog data fork.

    Yields ``(start, decoded)``. A candidate must declare a total that
    fits and entries that consume exactly that total, which keeps the
    scan from matching ordinary item records.
    """
    for start in range(0, max(0, len(data) - HEADER_SIZE)):
        total, count = struct.unpack_from(">HH", data, start)
        if total < HEADER_SIZE or total > len(data) - start:
            continue
        if not (0 < count <= (total - HEADER_SIZE) // ENTRY_HEADER_SIZE):
            continue
        pos = start + HEADER_SIZE
        limit = start + total
        values: Dict[int, bytes] = {}
        ok = True
        for _ in range(count):
            if pos + ENTRY_HEADER_SIZE > limit:
                ok = False
                break
            length, ident = struct.unpack_from(">HH", data, pos)
            pos += ENTRY_HEADER_SIZE
            if pos + length > limit:
                ok = False
                break
            values.setdefault(ident, data[pos:pos + length])
            pos += length
        if ok and pos == limit and values:
            yield start, values


def item_ext_data(raw: bytes) -> Dict[int, bytes]:
    """Ext-data entries embedded in one dt2 item record's raw bytes.

    DiskTracker writes the block in the record tail, after the name. The
    first byte of the block's total is the name's terminating NUL, so a
    normal block scan over the record finds it.
    """
    for start, values in find_blocks(raw):
        if any(0 <= ident <= 6 for ident in values):
            return values
    return {}


def version_string(payload: bytes) -> str:
    """Format a classic Mac ``vers`` resource payload.

    DiskTracker stores the four bytes of the scanned file's ``vers``
    resource verbatim. The first byte is BCD: high nibble major, low
    nibble minor. Stage bytes are rendered only when present.
    """
    if len(payload) < 4:
        return ""
    major, minor = payload[0] >> 4, payload[0] & 0x0F
    text = f"{major}.{minor}"
    stage = {1: "a", 2: "b", 3: "d"}.get(payload[1])
    if stage and payload[2]:
        text += f"{stage}{payload[2]}"
    return text
