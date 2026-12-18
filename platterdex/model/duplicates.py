"""Duplicate-file detection over verified item fields."""

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from .catalog import CatalogDocument, Node
from .search import UNAVAILABLE, field_value, scope_nodes

DEFAULT_CRITERIA = ("name", "size")
AVAILABLE_CRITERIA = ("name", "size", "kind", "type", "creator",
                      "created", "modified", "depth", "archive")


@dataclass
class DuplicateGroup:
    """Items that share the same values for every chosen criterion."""

    key: Tuple
    nodes: List[Node]

    @property
    def label(self) -> str:
        return " / ".join(str(part) for part in self.key)

    @property
    def locations(self) -> List[str]:
        """Each hit's label with its archive container, when nested."""
        out = []
        for node in self.nodes:
            archive = field_value(node, "archive")
            if archive is None or archive is UNAVAILABLE:
                out.append(node.label)
            else:
                out.append(f"{archive}: {node.label}")
        return out


def find_duplicates(document: CatalogDocument,
                    criteria: Sequence[str] = DEFAULT_CRITERIA,
                    expression: Optional[object] = None,
                    mode: str = "all",
                    selected: Iterable[Node] = ()) -> List[DuplicateGroup]:
    """Group items by the chosen criteria, optionally after a pre-filter.

    ``expression`` uses the M2 evaluator; only items it matches are
    grouped. Items with an unavailable criterion are skipped and never
    reported as duplicates.
    """
    fields = tuple(criteria)
    if not fields:
        raise ValueError("at least one duplicate criterion is required")
    buckets: dict[tuple, List[Node]] = {}
    for node in scope_nodes(document, mode, selected):
        if expression is not None:
            result = expression.matches(node) if hasattr(expression, "matches") else True
            if result is not True:
                continue
        key = tuple(field_value(node, field) for field in fields)
        if any(value is UNAVAILABLE for value in key):
            continue
        if any(value is None and field != "archive"
               for field, value in zip(fields, key)):
            continue
        key = tuple(str(v) if isinstance(v, bytes) else v for v in key)
        buckets.setdefault(key, []).append(node)
    return [DuplicateGroup(key, nodes) for key, nodes in buckets.items()
            if len(nodes) > 1]


def export_duplicates(groups: Sequence[DuplicateGroup], path,
                      fmt: str = "csv") -> None:
    """Write a duplicate report to ``path`` (CSV, JSON or text)."""
    import csv
    import json

    target = str(path)
    if fmt == "json":
        data = [{"criteria": list(group.key),
                 "locations": group.locations}
                for group in groups]
        Path(target).write_text(json.dumps(data, indent=2,
                                           ensure_ascii=False) + "\n",
                                encoding="utf-8")
        return
    with open(target, "w", newline="", encoding="utf-8") as handle:
        if fmt == "csv":
            writer = csv.writer(handle)
            writer.writerow(["group", "location"])
            for number, group in enumerate(groups, 1):
                for location in group.locations:
                    writer.writerow([number, location])
        elif fmt == "text":
            for number, group in enumerate(groups, 1):
                handle.write(f"{number}. {group.label}\n")
                for location in group.locations:
                    handle.write(f"   {location}\n")
        else:
            raise ValueError(f"unsupported duplicate export format: {fmt}")
