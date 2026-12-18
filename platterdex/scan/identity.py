"""Shared identity, signature and path helpers for scan/update/compare.

Keeping these in one place makes "what is the same file" mean the same
thing to the update engine, the content comparator and the nested-archive
discoverer.
"""

import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from disktracker import Item

from ..model.catalog import CatalogDocument, Node

CHUNK = 1 << 20


@dataclass
class Signature:
    """Content hash plus the metadata needed for metadata-only diffs."""

    digest: int
    size: int
    mtime: int

    @property
    def hash_text(self) -> str:
        return f"{self.digest:08x}"


def signature(path) -> Optional[Signature]:
    """Read a file's CRC32, size and mtime, or None if unreadable."""
    digest = 0
    try:
        path = Path(path)
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK), b""):
                digest = zlib.crc32(chunk, digest)
        stat = path.stat()
    except OSError:
        return None
    return Signature(digest & 0xFFFFFFFF, stat.st_size, int(stat.st_mtime))


def hash_file(path) -> Optional[int]:
    sig = signature(path)
    return sig.digest if sig is not None else None


def source_path(document: CatalogDocument, index: int) -> Optional[Path]:
    """Where an indexed item's original lives, if recorded."""
    extra = document.extras.get(index)
    if extra is not None and extra.source_path:
        return Path(extra.source_path)
    item = document.items[index]
    if item.kind == "disk" and document.path is not None:
        return document.path.parent
    if document.path is not None:
        return document.path.parent / item.name
    return None


def indexed_paths(document: CatalogDocument,
                  root=None) -> Dict[Path, List[Tuple[int, Item]]]:
    """Map absolute source paths to the items that claim them."""
    out: Dict[Path, List[Tuple[int, Item]]] = {}
    for index, item in enumerate(document.items):
        if item.kind != "file":
            continue
        path = source_path(document, index)
        if path is not None:
            out.setdefault(path.resolve(), []).append((index, item))
    return out


def source_files(root) -> Dict[Path, Path]:
    """All files below a source tree, keyed by resolved path."""
    root = Path(root)
    return {path.resolve(): path for path in root.rglob("*")
            if path.is_file()}


# -- path/identity logic shared with update.py ---------------------------
def item_path_tuples(items: Iterable[Item]) -> Dict[Tuple[str, ...], Item]:
    out: Dict[Tuple[str, ...], Item] = {}
    parents: Dict[int, str] = {}
    for item in items:
        if item.kind == "disk":
            parents = {}
            continue
        path = tuple(parents[d] for d in range(1, item.depth)) + (item.name,)
        out[path] = item
        parents[item.depth] = item.name
        for depth in [d for d in parents if d > item.depth]:
            del parents[depth]
    return out


def item_path_indices(items: Iterable[Item]) -> Dict[Tuple[str, ...], int]:
    """Flat depth paths mapped to list indices (shared by update/compare)."""
    out: Dict[Tuple[str, ...], int] = {}
    parents: Dict[int, str] = {}
    for index, item in enumerate(items):
        if item.kind == "disk":
            parents = {}
            continue
        path = tuple(parents[d] for d in range(1, item.depth)) + (item.name,)
        out[path] = index
        parents[item.depth] = item.name
        for depth in [d for d in parents if d > item.depth]:
            del parents[depth]
    return out


def node_path_tuples(document: CatalogDocument) -> Dict[Tuple[str, ...], Node]:
    """Same path keys as ``item_path_tuples``, mapped to tree nodes.

    The old implementation walked virtual-parent tree paths, while the
    scan side builds flat depth paths. That made every nested archive
    item appear as both removed and added. Both sides now use the flat
    depth rule.
    """
    paths = item_path_indices(document.items)
    nodes = {node.index: node for node in document.iter_nodes()}
    return {path: nodes[index] for path, index in paths.items()
            if index in nodes}


NESTED_SUFFIXES = frozenset({
    ".img", ".dsk", ".iso", ".cdr", ".hfs", ".dtc", ".dt1", ".dmg",
    ".7z", ".sit", ".zip", ".hqx", ".sea", ".cpt", ".bin", ".image",
})


def nested_candidates(document: CatalogDocument,
                      expanded: Optional[set[str]] = None
                      ) -> List[Tuple[int, Path]]:
    """File records whose original is an unindexed image or archive.

    ``expanded`` holds resolved paths already scanned in this session;
    records whose extras are marked expanded are skipped as well.
    """
    seen = set(expanded or ())
    out: List[Tuple[int, Path]] = []
    # An "expanded" record with no indexed children never produced its
    # contents (unsupported image, cancelled scan, failed archive). Treat
    # it as still pending so a later scan can fill it in.
    child_counts: Dict[int, int] = {}
    for parent in getattr(document, "_parents", []):
        if parent >= 0:
            child_counts[parent] = child_counts.get(parent, 0) + 1
    for index, item in enumerate(document.items):
        if item.kind != "file":
            continue
        path = source_path(document, index)
        if path is None or not path.is_file():
            continue
        if path.suffix.lower() not in NESTED_SUFFIXES:
            continue
        extra = document.extras.get(index)
        if (extra is not None and extra.expanded
                and child_counts.get(index, 0)):
            continue
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        out.append((index, path))
    return out


def identity(item: Item, fields: Sequence[str]) -> Tuple:
    values = []
    for field in fields:
        value = getattr(item, field, "")
        values.append(value.decode("mac_roman", "replace")
                      if isinstance(value, bytes) else value)
    return tuple(values)
