"""Reconcile a catalog against a freshly scanned volume."""

from dataclasses import dataclass
from typing import Dict, Iterable, List, Sequence, Tuple

from disktracker import Item

from ..model.catalog import CatalogDocument, Node
from .identity import identity, item_path_tuples, node_path_tuples

# The path is the identity: matching is keyed by it, so a file edited
# in place (new size, new dates) is the same file, reported "changed"
# and patched in place — its notes and labels, keyed to its record,
# survive.  Matching on name+size instead reported every size change
# as a removal plus an addition, and the addition started with none.
# Callers may still pass explicit fields to reconcile() for a stricter
# identity; a mismatch then still splits into removed + added.
IDENTITY_FIELDS: Tuple[str, ...] = ()
COMPARE_FIELDS = ("kind", "type", "creator", "size", "created",
                  "modified", "depth")


@dataclass
class Change:
    path: str
    kind: str  # added | removed | changed
    old: Item | None = None
    new: Item | None = None
    index: int | None = None  # catalog index for removed/changed


# Path and identity logic lives in scan.identity so the update engine and
# the content comparator agree on what identifies a file.
def _old_nodes(document: CatalogDocument) -> Dict[Tuple[str, ...], Node]:
    return node_path_tuples(document)


def _new_items(items: Iterable[Item]) -> Dict[Tuple[str, ...], Item]:
    return item_path_tuples(items)


def _identity(item: Item, fields: Sequence[str]) -> Tuple:
    return identity(item, fields)


def reconcile(document: CatalogDocument, scanned: Iterable[Item],
              match: Sequence[str] = IDENTITY_FIELDS) -> List[Change]:
    """Compare catalog items to a scan, keyed by path + identity fields.

    No catalog bytes are changed. Apply is deliberately absent: the
    byte-preserving writer needs an explicit rebuild of each changed
    record before that is safe.
    """
    old = _old_nodes(document)
    new = _new_items(scanned)
    old_keys = {path: _identity(node.item, match) for path, node in old.items()}
    new_keys = {path: _identity(item, match) for path, item in new.items()}
    changes: List[Change] = []

    for path, node in old.items():
        if path not in new or old_keys[path] != new_keys[path]:
            # An identity change is reported as remove + add.
            changes.append(Change(":".join(path), "removed",
                                  old=node.item, index=node.index))
            continue
        item = new[path]
        if any(getattr(node.item, field, None) != getattr(item, field, None)
               for field in COMPARE_FIELDS):
            changes.append(Change(":".join(path), "changed",
                                  old=node.item, new=item, index=node.index))

    for path, item in new.items():
        if path not in old or old_keys[path] != new_keys[path]:
            changes.append(Change(":".join(path), "added", new=item))

    return changes


FIELDS = ("kind", "type", "creator", "size", "parent", "created",
          "modified", "depth", "items", "descendants")


def apply_changes(document: CatalogDocument, changes: List[Change]) -> None:
    """Apply reconciliation results to the in-memory document.

    Removals are marked on their records so the byte-preserving writer
    patches them out; changed records have ``raw`` cleared so they are
    rebuilt from their new fields; additions are appended after the
    existing bytes with source paths recorded in the extended index.
    Nothing is written to disk until the caller saves.
    """
    from ..indexfmt import ItemExtras

    added = 0
    end = max([len(document.raw)]
              + [i.end for i in document.items if getattr(i, "end", 0)])
    for change in changes:
        if change.kind == "removed" and change.index is not None:
            item = document.items[change.index]
            item.deleted = True
        elif change.kind == "changed" and change.index is not None:
            item = document.items[change.index]
            for field in FIELDS:
                setattr(item, field, getattr(change.new, field))
            item.raw = b""          # force a rebuild of this record
        elif change.kind == "added" and change.new is not None:
            item = change.new
            item.offset = end
            item.end = end + len(item.raw) if item.raw else end + 1
            end = item.end
            document.items.extend([item])
            document.extras[len(document.items) - 1] = ItemExtras(
                source_path=change.path)
            added += 1
    document.rebuild_tree()
    document.dirty = True
    document.dirty_extended = True
    document.structure_changed = True
