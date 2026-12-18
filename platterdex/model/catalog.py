"""Document model: parsed catalog plus a navigable item tree."""

import mmap
import os
import struct
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from disktracker import (
    Item, catalog_version, parse_dtc, write_dtc, write_dtc_v1,
)
from disktracker.disktracker import (
    RecordRef, _parse_item_at, scan_records,
)

from ..indexfmt import ExtendedIndex, ItemExtras, VolumeExtras

MMAP_THRESHOLD = 16 * 1024 * 1024
LAZY_NODE_THRESHOLD = 50_000


def _index_parents(items: List[Item]) -> List[int]:
    """Parent list index for each record, from its depth and pre-order."""
    parents = [-1] * len(items)
    stack: dict[int, int] = {}
    last_disk = -1
    for index, item in enumerate(items):
        if item.kind == "disk":
            last_disk = index
            stack = {0: index}
            continue
        parent = stack.get(item.depth - 1, last_disk)
        parents[index] = parent
        stack[item.depth] = index
        for depth in [d for d in stack if d > item.depth]:
            del stack[depth]
    return parents


class LazyItemList(Sequence):
    """Sequence of Items parsed on demand from a record index."""

    CACHE_LIMIT = 256

    def __init__(self, data, records):
        self.data = data
        self.records = records
        self._cache: OrderedDict[int, Item] = OrderedDict()

    def __len__(self) -> int:
        return len(self.records)

    def extend(self, items) -> None:
        for item in items:
            index = len(self.records)
            self.records.append(RecordRef(
                item.offset, item.end or item.offset, item.depth,
                item.kind, item.name, item.size, item.type, item.creator,
                item.items, item.descendants, item.created, item.modified))
            self._cache[index] = item

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index in self._cache:
            self._cache.move_to_end(index)
            return self._cache[index]
        ref = self.records[index]
        if ref.kind == "disk":
            item = Item(kind="disk", name=ref.name, offset=ref.offset,
                        items=ref.items, created=ref.created,
                        modified=ref.modified,
                        raw=bytes(self.data[ref.offset:ref.end]), end=ref.end)
        else:
            item, _ = _parse_item_at(self.data, ref.offset)
            if item is None:
                raise IndexError(index)
            item.raw = bytes(self.data[ref.offset:ref.end])
            item.end = ref.end
        self._cache[index] = item
        while len(self._cache) > self.CACHE_LIMIT:
            self._cache.popitem(last=False)
        return item


@dataclass
class Node:
    """One item in the catalog hierarchy."""

    item: Item
    index: int
    parent: Optional["Node"] = None
    children: List["Node"] = field(default_factory=list)
    row: int = -1
    loaded: bool = True
    size_cache: int | None = None
    extras: object | None = None

    @property
    def label(self) -> str:
        return self.item.name


def subtree_nodes(node: Node) -> List[Node]:
    """Node and all its descendants, in pre-order."""
    out = [node]
    for child in node.children:
        out.extend(subtree_nodes(child))
    return out


def subtree_size(node: Node) -> int:
    """Total bytes of file items under a node."""
    if node.size_cache is not None:
        return node.size_cache
    total = node.item.size if node.item.kind == "file" else 0
    for child in node.children:
        total += subtree_size(child)
    return total


def build_tree(items: List[Item]) -> List[Node]:
    """Turn the flat pre-order record list into a tree.

    Disk records are roots. An item belongs to the most recent folder at
    depth minus one; a missing parent falls back to the current disk so a
    damaged catalog still opens instead of losing its tail.
    """
    roots: List[Node] = []
    nodes: List[Node] = []
    stack: dict[int, Node] = {}
    for index, item in enumerate(items):
        if getattr(item, "deleted", False):
            continue
        node = Node(item=item, index=index,
                    extras=self.extras.get(index) if self.extras else None)
        nodes.append(node)
        if item.kind == "disk":
            node.row = len(roots)
            roots.append(node)
            stack = {0: node}
            continue
        parent = stack.get(item.depth - 1)
        if parent is None:
            parent = roots[-1] if roots else None
        node.parent = parent
        if parent is not None:
            node.row = len(parent.children)
            parent.children.append(node)
        stack[item.depth] = node
        for depth in [d for d in stack if d > item.depth]:
            del stack[depth]
    return roots


def _parents_from_refs(records) -> List[int]:
    parents = [-1] * len(records)
    stack: dict[int, int] = {}
    last_disk = -1
    for index, ref in enumerate(records):
        if ref.kind == "disk":
            last_disk = index
            stack = {0: index}
            continue
        parents[index] = stack.get(ref.depth - 1, last_disk)
        stack[ref.depth] = index
        for depth in [d for d in stack if d > ref.depth]:
            del stack[depth]
    return parents


def _sizes_from_refs(records, parents) -> List[int]:
    sizes = [ref.size if ref.kind == "file" else 0 for ref in records]
    for index in range(len(records) - 1, -1, -1):
        parent = parents[index]
        if parent >= 0 and records[index].kind != "disk":
            sizes[parent] += sizes[index]
    return sizes


class CatalogDocument:
    """A loaded catalog, its tree, and the bytes it came from."""

    def __init__(self, items: List[Item], raw: bytes = b"", path: Optional[Path] = None,
                 extras: Optional[Dict[int, ItemExtras]] = None,
                 volumes: Optional[Dict[str, VolumeExtras]] = None,
                 extended: Optional[ExtendedIndex] = None,
                 records: Optional[List[RecordRef]] = None):
        if records is not None:
            items = LazyItemList(raw, records)
        self.items = items
        self.raw = raw
        self.format = catalog_version(raw) if raw else 2
        # DiskTracker 2.0 writes version-2 catalogs with 40-byte item
        # fronts. Keep that layout when saving an edited catalog.
        self.legacy_v2 = (
            self.format == 2 and bool(raw)
            and (raw[0x36E:0x372] in (b'TEXT', b'APPL', b'\x00\x00\xff\xff')
                 and 0 < raw[0x394] < 80)
        )
        self.path = Path(path) if path is not None else None
        self._records = records
        self._virtual_parents: Dict[int, int] = {}
        self.lazy = records is not None or len(items) >= LAZY_NODE_THRESHOLD
        self._parents = []
        self._sizes = []
        self.roots = []
        self.rebuild_tree()
        self.dirty = False
        self.dirty_extended = False
        self.structure_changed = False
        # Label assignments are application state, not catalog bytes:
        # the original stores them in a volume block this corpus lacks.
        self.label_templates: Dict[int, str] = {}
        if self.format == 2 and raw and len(raw) >= 0x2F0:
            for index, item in enumerate(items):
                if item.kind != "disk":
                    continue
                at = getattr(item, "offset", 0) - 0x88 + 0x32
                if at < 0 or at + 1 > len(raw):
                    continue
                length = raw[at]
                name = raw[at + 1:at + 1 + length]
                if 1 <= length <= 31 and all(0x20 <= b < 0x7F for b in name):
                    self.label_templates[index] = name.decode("mac_roman")
        self.label_copies: Dict[int, int] = {}
        self.serials: Dict[int, int] = {}
        if extended is not None and extended.serials:
            by_offset = ({ref.offset: index for index, ref in enumerate(records)}
                         if records is not None else
                         {item.offset: index for index, item in enumerate(items)})
            self.serials = {
                by_offset[int(offset)]: serial
                for offset, serial in extended.serials.items()
                if int(offset) in by_offset
            }
        elif self.format == 2 and not getattr(self, 'legacy_v2', True) and raw:
            # 2.4.7 stores the next serial number as a u16 at 0x1D2.
            next_serial = struct.unpack_from('>H', raw, 0x1D2)[0]
            if next_serial > 1:
                disks = [i for i, item in enumerate(items)
                         if item.kind == 'disk']
                if disks:
                    self.serials[disks[0]] = next_serial - 1
        by_offset = ({ref.offset: index for index, ref in enumerate(records)}
                     if records is not None else
                     {item.offset: index for index, item in enumerate(items)})
        self.extras: Dict[int, ItemExtras] = {
            by_offset.get(key, key): value
            for key, value in (extras or {}).items()
        }
        self.volumes: Dict[str, VolumeExtras] = volumes or {}
        self.extended = extended
        for volume in self.volumes.values():
            if not volume.icon_kind and volume.path and Path(volume.path).is_dir():
                volume.icon_kind = "folder"
                first = next((index for index, item in enumerate(self.items)
                              if item.kind == "disk"), None)
                if first is not None:
                    self.extras.setdefault(first, ItemExtras()).kind_override = (
                        "Indexed Folder")
        self._load_item_extdata()
        for index, extra in self.extras.items():
            if extra.parent_offset in by_offset:
                self._virtual_parents[index] = by_offset[extra.parent_offset]
        if self._virtual_parents:
            self.rebuild_tree()
        self._mmap = None

    def _load_item_extdata(self) -> None:
        """Decode ext-data blocks embedded in each record's raw bytes."""
        from disktracker.extdata import (
            ID_COMMENT, ID_ITEM_NOTE, ID_USER_VOLUME_NAME, ID_VERSION,
            ID_VOLUME_ALIAS, item_ext_data, version_string,
        )

        for index, item in enumerate(self.items):
            raw = getattr(item, "raw", b"")
            if not raw:
                continue
            values = item_ext_data(raw)
            if not values:
                continue
            extra = self.extras.setdefault(index, ItemExtras())
            if ID_ITEM_NOTE in values:
                extra.note = values[ID_ITEM_NOTE].decode(
                    "mac_roman", "replace").rstrip("\x00")
            if ID_COMMENT in values:
                extra.comment = values[ID_COMMENT].decode(
                    "mac_roman", "replace").rstrip("\x00")
            if ID_VERSION in values:
                extra.version = version_string(values[ID_VERSION])
            if ID_VOLUME_ALIAS in values:
                extra.alias = values[ID_VOLUME_ALIAS].decode(
                    "mac_roman", "replace").rstrip("\x00")

    @classmethod
    def from_scan(cls, items: List[Item], volumes=None, extras=None,
                  path=None, mark_expanded: bool = True) -> "CatalogDocument":
        """Build a document from freshly scanned items.

        Writer-generated offsets replace the scan-time placeholders, and
        extras keyed by old offsets are re-keyed to the real records.
        """
        dtc = write_dtc(items)
        parsed = parse_dtc(dtc)
        positions = {item.offset: index for index, item in enumerate(items)}
        mapped = {}
        for offset, value in (extras or {}).items():
            index = positions.get(offset)
            if index is None or index >= len(parsed):
                continue
            if value.parent_offset in positions:
                parent_index = positions[value.parent_offset]
                value.parent_offset = (parsed[parent_index].offset
                                       if parent_index < len(parsed) else None)
            mapped[parsed[index].offset] = value
        document = cls(parsed, dtc, path, extras=mapped,
                       volumes=volumes or {})
        parsed_positions = {item.offset: index
                            for index, item in enumerate(parsed)}
        by_index = {positions.get(offset): value
                    for offset, value in (extras or {}).items()}
        for index, value in by_index.items():
            if index is None:
                continue
            # Finder flags are display metadata, not dt2 bytes: take them
            # from the scan items, not from the re-parsed records.
            scanned_item = items[index] if index < len(items) else None
            if scanned_item is not None:
                value.finder_flags = getattr(scanned_item, "finder_flags", 0)
            item = parsed[index] if index < len(parsed) else None
            if (mark_expanded and item is not None
                    and item.name.lower().endswith(
                        (".7z", ".sit", ".zip", ".img", ".dsk", ".image",
                         ".iso", ".cdr", ".dmg", ".hqx", ".sea", ".cpt",
                         ".bin"))):
                value.expanded = True
            if value.parent_offset is None:
                continue
            parent = parsed_positions.get(value.parent_offset)
            if parent is not None:
                document._virtual_parents[index] = parent
        document.rebuild_tree()
        return document

    @classmethod
    def load(cls, path) -> "CatalogDocument":
        p = Path(path)
        if p.suffix.lower() == ".dtx":
            extended = ExtendedIndex.load(p)
            records = (scan_records(extended.dtc)
                       if len(extended.dtc) >= MMAP_THRESHOLD else None)
            doc = cls(None if records else parse_dtc(extended.dtc),
                      extended.dtc, p, extended.items, extended.volumes,
                      extended, records=records)
            return doc
        if p.stat().st_size >= MMAP_THRESHOLD:
            handle = p.open("rb")
            mapping = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
            records = scan_records(mapping)
            if records:
                document = cls(None, mapping, p, records=records)
            else:
                document = cls(parse_dtc(mapping), mapping, p)
            document._mmap = mapping
            document._handle = handle
            return document
        data = p.read_bytes()
        return cls(parse_dtc(data), data, p)

    def save(self, path: Optional[Path] = None,
             fmt: Optional[int] = None, atomic: bool = False) -> Path:
        """Write the catalog, optionally converting between 1.x and 2.x.

        Same-format saves are byte-preserving. Conversion rebuilds
        records from the item fields and drops metadata that the target
        format cannot carry. With ``atomic`` the bytes are written to a
        sibling temporary file and renamed over the target, so an
        interrupted write cannot corrupt an existing index.
        """
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ValueError("no path to save to")
        version = self.format if fmt is None else int(fmt)
        if not self.dirty and version == self.format and self.raw:
            # Copy before any write: self.raw may be an mmap of target
            # itself, which would be truncated by opening it for writing.
            data = bytes(self.raw)
        elif version == self.format == 1:
            data = self.raw
        elif version == 1:
            data = write_dtc_v1(self.items)
        elif version == self.format:
            data = write_dtc(self.items, self.raw,
                             patch_counts=self.structure_changed,
                             legacy_v2=self.legacy_v2)
        else:
            data = write_dtc(self.items)
        if version == 2 and self.label_templates and len(data) >= 0x2F0:
            mutable = bytearray(data)
            for index, name in self.label_templates.items():
                if not (0 <= index < len(self.items)):
                    continue
                item = self.items[index]
                if item.kind != "disk":
                    continue
                at = getattr(item, "offset", 0) - 0x88 + 0x32
                if at < 0 or at + 1 >= len(mutable):
                    continue
                encoded = name.encode("mac_roman", "replace")[:31]
                mutable[at] = len(encoded)
                mutable[at + 1:at + 1 + len(encoded)] = encoded
            data = bytes(mutable)
        if version == 2 and target.suffix.lower() == ".dtx":
            extended = self.extended or ExtendedIndex(dtc=data)
            extended.dtc = data
            extended.items = {
                self.items[index].offset: value
                for index, value in self.extras.items()
                if 0 <= index < len(self.items)
            }
            extended.volumes = self.volumes
            extended.serials = {
                self.items[index].offset: serial
                for index, serial in self.serials.items()
                if 0 <= index < len(self.items)
            }
            extended.save(target, atomic=atomic)
            self.extended = extended
        elif atomic:
            temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
            try:
                with temporary.open("wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, target)
            finally:
                if temporary.exists():
                    temporary.unlink()
        else:
            target.write_bytes(data)
        self.format = version
        self.raw = data
        self.path = target
        self.dirty = False
        self.dirty_extended = False
        self.structure_changed = False
        return target

    def child_indices(self, node: Node) -> List[int]:
        """Indexes of a lazy node's children."""
        return [index for index, parent in enumerate(self._parents)
                if parent == node.index]

    def child_node(self, index: int, parent: Node) -> Node:
        if self._records is not None:
            ref = self._records[index]
            return Node(ref, index, parent=parent,
                        size_cache=self._sizes[index], loaded=False,
                        extras=self.extras.get(index))
        return Node(self.items[index], index, parent=parent,
                    extras=self.extras.get(index))

    def load_children(self, node: Node) -> List[Node]:
        """Populate a lazy node's children once."""
        if not self.lazy or node.loaded:
            return node.children
        for child_index in self.child_indices(node):
            child = self.child_node(child_index, node)
            child.row = len(node.children)
            node.children.append(child)
        node.loaded = True
        return node.children

    def iter_nodes(self):
        """Yield all nodes without keeping a full tree in memory."""
        if not self.lazy:
            def visit(node):
                yield node
                for child in node.children:
                    yield from visit(child)
            for root in self.roots:
                yield from visit(root)
            return
        cache: dict[int, Node] = {}
        entries = (self._records if self._records is not None
                   else self.items)
        for index, item in enumerate(entries):
            parent = None
            if self._parents[index] >= 0:
                parent_index = self._parents[index]
                parent = cache.get(parent_index)
                if parent is None:
                    parent_obj = entries[parent_index]
                    parent = Node(parent_obj, parent_index)
                    cache[parent_index] = parent
            node = Node(item, index, parent=parent)
            if self._records is not None:
                node.size_cache = self._sizes[index]
            cache[index] = node
            yield node

    def rebuild_tree(self) -> None:
        """Rebuild hierarchy, honouring virtual parents from archives."""
        if self._records is not None:
            base = len(self._records)
            # Only entries appended past the record index need converting;
            # slicing self.items would parse every lazy record.
            pending = ([item for index, item in sorted(self.items._cache.items())
                        if index >= base]
                       if isinstance(self.items, LazyItemList)
                       else list(self.items)[base:])
            for item in pending:
                self._records.append(RecordRef(
                    item.offset, item.end or item.offset, item.depth,
                    item.kind, item.name, item.size, item.type, item.creator,
                    item.items, item.descendants, item.created, item.modified))
            self.lazy = True
            parents = _parents_from_refs(self._records)
            entries = self._records
        else:
            self.lazy = len(self.items) >= LAZY_NODE_THRESHOLD
            parents = _index_parents(self.items)
            entries = self.items
        for child, parent in self._virtual_parents.items():
            if 0 <= child < len(parents) and 0 <= parent < len(parents):
                parents[child] = parent
        self._parents = parents
        self._sizes = (_sizes_from_refs(self._records, parents)
                       if self._records is not None else [])
        child_counts: dict[int, int] = {}
        for parent in parents:
            if parent >= 0:
                child_counts[parent] = child_counts.get(parent, 0) + 1
        nodes: List[Node] = []
        roots: List[Node] = []
        sibling_rows: dict[int, int] = {}
        for index, item in enumerate(entries):
            if getattr(item, "deleted", False):
                continue
            delay = self.lazy and child_counts.get(index, 0) > 0
            node = Node(item, index, loaded=not delay,
                        size_cache=(self._sizes[index]
                                    if self._records is not None else None))
            nodes.append(node)
            if item.kind == "disk" and parents[index] < 0:
                node.row = len(roots)
                roots.append(node)
                continue
            parent_index = parents[index]
            parent = nodes[parent_index] if parent_index >= 0 else None
            if parent is None:
                parent = roots[-1] if roots else None
            if parent is not None:
                node.parent = parent
                key = parents[index] if parents[index] >= 0 else -1
                node.row = sibling_rows.get(key, 0)
                sibling_rows[key] = node.row + 1
                if not self.lazy:
                    parent.children.append(node)
        self.roots = roots

    def close(self) -> None:
        """Release a mapped catalog file, keeping its bytes readable."""
        if self._mmap is not None:
            snapshot = bytes(self._mmap)
            self.raw = snapshot
            if isinstance(self.items, LazyItemList):
                self.items.data = snapshot
            self._mmap.close()
            self._mmap = None
        handle = getattr(self, "_handle", None)
        if handle is not None:
            handle.close()
            self._handle = None

    def icon_kind_for(self, node: Node) -> str:
        """Explicit icon kind for the volume holding a node."""
        root = node
        while root.parent is not None:
            root = root.parent
        name = root.item.name
        for volume in self.volumes.values():
            if volume.path and Path(volume.path).name == name:
                return volume.icon_kind
        if len(self.volumes) == 1:
            return next(iter(self.volumes.values())).icon_kind
        return ""

    def icon_for(self, item) -> bytes | None:
        """Icon registered for an item's type/creator pair, if any.

        The versioned global registry is authoritative; per-volume maps
        are only a fallback for indexes saved before it existed.
        """
        pair = (f"{item.type.decode('mac_roman', 'replace')}/"
                f"{item.creator.decode('mac_roman', 'replace')}")
        if self.extended is not None:
            png = self.extended.icon_png(pair)
            if png is not None:
                return png
        for volume in self.volumes.values():
            if pair in volume.icon_map:
                return volume.icon_map[pair]
        return None

    def source_path_for(self, node: Node) -> str:
        """Source path from extras, or the dt2 mount path in a disk suffix."""
        extra = self.extras.get(node.index)
        if extra is not None and extra.source_path:
            return extra.source_path
        suffix = getattr(node.item, "suffix", b"")
        at = suffix.find(b"Volumes/")
        if at >= 0:
            end = suffix.find(b"\x00", at)
            return suffix[at:end if end >= 0 else None].decode(
                "mac_roman", "replace")
        # No dt2 mount path: use where the catalog itself was loaded from.
        if self.path is not None:
            base = self.path.parent
            if node.item.kind == "disk":
                return str(base)
            return str(base / node.item.name)
        return ""

    def label_nodes(self) -> List[Node]:
        """Disks repeated by their assigned label copy counts."""
        out: List[Node] = []
        for node in self.disks:
            copies = max(1, self.label_copies.get(node.index, 1))
            out.extend([node] * copies)
        return out

    def label_template_for(self, node: Node) -> str:
        return self.label_templates.get(node.index, "")

    def assign_label(self, node: Node, template: str, copies: int = 1) -> None:
        if node.item.kind != "disk":
            raise ValueError("labels are assigned to disks")
        self.label_templates[node.index] = template
        self.label_copies[node.index] = max(1, copies)

    @property
    def disks(self) -> List[Node]:
        return self.roots

    @property
    def item_count(self) -> int:
        return len(self.items)

    @property
    def disk_count(self) -> int:
        return len(self.roots)

    def summary(self) -> str:
        disks = self.disk_count
        items = self.item_count - disks
        return f"{disks} disk{'s' if disks != 1 else ''}, {items:,} items"
