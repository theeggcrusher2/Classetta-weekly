"""Item search: criteria, boolean expressions and scope resolution.

No Qt imports here. Unavailable fields (resource-fork metadata and
undecoded disk attributes) produce ``None`` rather than a false match,
so the UI can tell the user that a query could not be answered.
"""

import re
from pathlib import Path
from dataclasses import dataclass
from typing import Iterable, List, Optional

from ..finder import label_name
from ..kinds import kind_for
from ..scan.identity import NESTED_SUFFIXES
from .catalog import CatalogDocument, Node, subtree_size

UNAVAILABLE = object()

# Fields that exist in the data fork and can be searched faithfully.
AVAILABLE_FIELDS = frozenset({
    "name", "size", "kind", "type", "creator", "created", "modified",
    "depth", "items", "descendants", "attribute", "parent name",
    "ancestor name", "label", "item note", "version", "finder comment",
    "archive",
})

# Manual criteria whose data lives in a resource fork or in undecoded
# volume-header/flag bytes. Reported as unavailable, never as "no match".
UNAVAILABLE_FIELDS = frozenset({
    "disk type", "scanned date", "labeled date", "free space",
    "serial number",
})


@dataclass
class Criterion:
    field: str
    op: str = "contains"
    value: object = ""
    case_sensitive: bool = False

    def matches(self, node: Node) -> Optional[bool]:
        value = _value(node, self.field)
        if value is UNAVAILABLE:
            return None
        if self.op == "pcre":
            if value is None:
                return False
            flags = 0 if self.case_sensitive else re.IGNORECASE
            try:
                pattern = re.compile(str(self.value), flags)
            except re.error:
                return None
            values = value if isinstance(value, (list, tuple)) else [value]
            return any(pattern.search(str(v)) for v in values)
        if self.op in ("contains", "equals", "starts_with", "ends_with"):
            if value is None:
                return False
            values = value if isinstance(value, (list, tuple)) else [value]
            needle = str(self.value)
            if not self.case_sensitive:
                values = [str(v).lower() for v in values]
                needle = needle.lower()
            for item_value in values:
                text = "" if item_value is None else str(item_value)
                if self.op == "contains" and needle in text:
                    return True
                if self.op == "equals" and text == needle:
                    return True
                if self.op == "starts_with" and text.startswith(needle):
                    return True
                if self.op == "ends_with" and text.endswith(needle):
                    return True
            return False
        if value is None:
            return False
        try:
            number = float(self.value)
        except (TypeError, ValueError):
            return False
        if self.op in ("gt", ">"):
            return value > number
        if self.op in ("lt", "<"):
            return value < number
        if self.op in ("gte", ">="):
            return value >= number
        if self.op in ("lte", "<="):
            return value <= number
        if self.op in ("eq", "="):
            return value == number
        if self.op in ("neq", "!="):
            return value != number
        return False


@dataclass
class And:
    terms: List[object]

    def matches(self, node: Node) -> Optional[bool]:
        results = [_matches(t, node) for t in self.terms]
        if False in results:
            return False
        if None in results:
            return None
        return True


@dataclass
class Or:
    terms: List[object]

    def matches(self, node: Node) -> Optional[bool]:
        results = [_matches(t, node) for t in self.terms]
        if True in results:
            return True
        if None in results:
            return None
        return False


@dataclass
class Xor:
    terms: List[object]

    def matches(self, node: Node) -> Optional[bool]:
        results = [_matches(t, node) for t in self.terms]
        if None in results:
            return None
        result = False
        for value in results:
            result ^= bool(value)
        return result


Expression = object


COMBINERS = {"and": And, "or": Or, "xor": Xor}


def expression_to_dict(expr: Expression) -> dict:
    """Serialise a criteria tree for named/saved filters."""
    if isinstance(expr, Criterion):
        return {"type": "criterion", "field": expr.field, "op": expr.op,
                "value": expr.value, "case_sensitive": expr.case_sensitive}
    for name, cls in COMBINERS.items():
        if isinstance(expr, cls):
            return {"type": name,
                    "terms": [expression_to_dict(t) for t in expr.terms]}
    raise ValueError(f"cannot serialise {expr!r}")


def expression_from_dict(data: dict) -> Expression:
    """Rebuild a criteria tree from a saved filter."""
    kind = data.get("type")
    if kind == "criterion":
        return Criterion(data.get("field", "name"), data.get("op", "contains"),
                         data.get("value", ""), bool(data.get("case_sensitive")))
    if kind in COMBINERS:
        return COMBINERS[kind](
            [expression_from_dict(term) for term in data.get("terms", [])])
    raise ValueError(f"unknown filter term: {kind!r}")


def _matches(expr: Expression, node: Node) -> Optional[bool]:
    method = getattr(expr, "matches", None)
    return method(node) if callable(method) else None


def _value(node: Node, field: str) -> object:
    item = node.item
    if field in UNAVAILABLE_FIELDS:
        return UNAVAILABLE
    if field == "name":
        return item.name
    if field == "size":
        return subtree_size(node) if item.kind == "disk" else item.size
    if field == "kind":
        return kind_for(item)
    if field in ("type", "creator") and item.kind != "file":
        # The manual: these criteria never find volumes or folders.
        return None
    if field == "type":
        return item.type.decode("mac_roman", "replace").rstrip("\x00")
    if field == "creator":
        return item.creator.decode("mac_roman", "replace").rstrip("\x00")
    if field == "created":
        return item.created
    if field == "modified":
        return item.modified
    if field == "depth":
        return item.depth
    if field == "items":
        return item.items
    if field == "descendants":
        return item.descendants
    if field == "label":
        return label_name(getattr(item, "finder_flags", 0))
    if field in ("item note", "version", "finder comment"):
        extra = getattr(node, "extras", None)
        if extra is None:
            return UNAVAILABLE
        return {
            "item note": extra.note,
            "version": extra.version,
            "finder comment": extra.comment,
        }[field]
    if field == "attribute":
        kind = item.kind
        if kind == "disk":
            return "volume"
        if kind == "folder":
            return "folder"
        return "file"
    if field == "parent name":
        return node.parent.item.name if node.parent else UNAVAILABLE
    if field == "archive":
        parent = node.parent
        while parent is not None:
            item = parent.item
            if (item.kind == "file"
                    and Path(item.name).suffix.lower() in NESTED_SUFFIXES):
                return item.name
            parent = parent.parent
        return None
    if field == "ancestor name":
        names = []
        parent = node.parent
        while parent is not None:
            if parent.item.name:
                names.append(parent.item.name)
            parent = parent.parent
        return names or UNAVAILABLE
    return UNAVAILABLE


def field_value(node: Node, field: str) -> object:
    """Public accessor used by duplicate pre-filters and reports."""
    return _value(node, field)


def flatten(document: CatalogDocument) -> List[Node]:
    """All nodes in tree order (lazy documents stream instead of storing)."""
    if getattr(document, "lazy", False):
        return list(document.iter_nodes())
    out: List[Node] = []

    def visit(nodes: Iterable[Node]) -> None:
        for node in nodes:
            out.append(node)
            visit(node.children)

    visit(document.roots)
    return out


def descendants(node: Node) -> List[Node]:
    out: List[Node] = []

    def visit(current: Node) -> None:
        for child in current.children:
            out.append(child)
            visit(child)

    visit(node)
    return out


def scope_nodes(document: CatalogDocument, mode: str = "all",
                selected: Iterable[Node] = ()) -> List[Node]:
    """Resolve a manual search scope to the nodes it covers."""
    selection = list(selected)
    if mode == "all":
        return flatten(document)
    if mode == "selection_only":
        return selection
    if mode == "inside_selection":
        out: List[Node] = []
        for node in selection:
            out.append(node)
            out.extend(descendants(node))
        return out
    if mode == "hierarchy":
        out = []
        for node in selection:
            out.append(node)
            out.extend(descendants(node))
        return out or flatten(document)
    raise ValueError(f"unknown scope {mode!r}")


def search(document: CatalogDocument, expression: Expression,
           mode: str = "all", selected: Iterable[Node] = ()) -> tuple[List[Node], set]:
    """Return ``(matches, unavailable_fields)``.

    A field that cannot be answered is reported, not treated as a miss.
    """
    matches: List[Node] = []
    unavailable: set = set()

    def collect(expr: Expression) -> None:
        if isinstance(expr, Criterion) and expr.field in UNAVAILABLE_FIELDS:
            unavailable.add(expr.field)
        if isinstance(expr, (And, Or, Xor)):
            for term in expr.terms:
                collect(term)

    collect(expression)
    if unavailable:
        return [], unavailable
    for node in scope_nodes(document, mode, selected):
        if _matches(expression, node) is True:
            matches.append(node)
    return matches, unavailable
