"""Content hashing and index-vs-original comparison.

Built on :mod:`platterdex.scan.identity` so update, compare and nested
discovery agree on what identifies a file. Hashing is optional and lives
in the Platterdex extended index: CRC32 digests, sizes and times are
stored on :class:`ItemExtras` for each indexed file.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from ..indexfmt import ItemExtras
from .identity import (  # re-exported for existing callers
    Signature, hash_file, indexed_paths, signature, source_files,
    source_path,
)


def _store(extra: ItemExtras, sig: Signature) -> None:
    extra.content_hash = sig.hash_text
    extra.content_size = sig.size
    extra.content_mtime = sig.mtime


def index_hashes(document) -> int:
    """Hash every indexed file with a known source path; store the digests.

    A top-level archive or image is a file item, so it is hashed like any
    other. Items whose source is gone keep their previous baseline.
    """
    count = 0
    for index, item in enumerate(document.items):
        if item.kind != "file":
            continue
        path = source_path(document, index)
        if path is None or not path.is_file():
            continue
        sig = signature(path)
        if sig is None:
            continue
        _store(document.extras.setdefault(index, ItemExtras()), sig)
        count += 1
    document.dirty_extended = True
    return count


@dataclass
class Change:
    """One difference between the index and the source tree."""

    kind: str            # new | deleted | content | metadata | same
    path: str
    detail: str = ""
    index: Optional[int] = None


@dataclass
class Comparison:
    """Result of an index-versus-source comparison."""

    changes: List[Change] = field(default_factory=list)

    def of_kind(self, kind: str) -> List[Change]:
        return [change for change in self.changes if change.kind == kind]

    @property
    def summary(self) -> Dict[str, int]:
        counts = {kind: 0 for kind in ("new", "deleted", "content",
                                       "metadata", "same")}
        for change in self.changes:
            counts[change.kind] = counts.get(change.kind, 0) + 1
        return counts


def compare(document, source_root=None) -> Comparison:
    """Compare indexed files against a source tree.

    When ``source_root`` is given, its files are enumerated and joined to
    the index by source path. Otherwise each indexed file's own recorded
    source path is checked directly. Stored signatures are compared with
    fresh ones; with no baseline the current one is stored and the file is
    reported unchanged.
    """
    root = Path(source_root) if source_root is not None else None
    if root is not None and not root.is_dir():
        raise ValueError(f"not a directory: {root}")

    indexed = indexed_paths(document, root)
    sources = source_files(root) if root is not None else {
        path: path for path in indexed}

    result = Comparison()
    seen = set()
    for path in sorted(sources):
        entries = indexed.get(path, [])
        if not entries:
            sig = signature(sources[path])
            result.changes.append(Change(
                "new", str(sources[path]),
                f"CRC32 {sig.hash_text}" if sig is not None else "unreadable"))
            continue
        seen.add(path)
        current = signature(sources[path])
        for index, item in entries:
            extra = document.extras.get(index)
            if current is None:
                result.changes.append(Change(
                    "deleted", str(sources[path]), "source unreadable", index))
                continue
            if extra is None or not extra.content_hash:
                extra = document.extras.setdefault(index, ItemExtras())
                result.changes.append(Change("same", str(sources[path]),
                                             index=index))
            elif extra.content_hash != current.hash_text:
                result.changes.append(Change(
                    "content", str(sources[path]),
                    f"{extra.content_hash} -> {current.hash_text}", index))
            elif (extra.content_size != current.size or
                    extra.content_mtime != current.mtime):
                result.changes.append(Change(
                    "metadata", str(sources[path]),
                    f"size {extra.content_size} -> {current.size}", index))
            else:
                result.changes.append(Change("same", str(sources[path]),
                                             index=index))
            if extra is not None:
                _store(extra, current)

    for path in sorted(set(indexed) - seen):
        for index, item in indexed[path]:
            result.changes.append(Change("deleted", str(path), item.name, index))

    document.dirty_extended = True
    return result


def format_report(result: Comparison) -> str:
    """Human-readable text report of a comparison."""
    counts = result.summary
    lines = [
        "Platterdex index vs source",
        "=" * 60,
        f"New:      {counts['new']}",
        f"Deleted:  {counts['deleted']}",
        f"Content:  {counts['content']}",
        f"Metadata: {counts['metadata']}",
        f"Same:     {counts['same']}",
        "",
    ]
    labels = {"new": "NEW", "deleted": "DELETED", "content": "CHANGED",
              "metadata": "METADATA", "same": "SAME"}
    for kind in ("new", "deleted", "content", "metadata"):
        changes = result.of_kind(kind)
        if not changes:
            continue
        lines.append(f"{labels[kind]} ({len(changes)}):")
        for change in changes:
            suffix = f"  [{change.detail}]" if change.detail else ""
            lines.append(f"  {change.path}{suffix}")
        lines.append("")
    return "\n".join(lines)
