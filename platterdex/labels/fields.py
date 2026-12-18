"""Fields that can be placed on a label."""

from typing import Dict

from ..format import format_size
from ..kinds import kind_for
from ..model.catalog import Node, subtree_size
from ..model.search import UNAVAILABLE, field_value

FIELDS = (
    "name", "size", "kind", "type", "creator", "created", "modified",
    "depth", "items", "descendants", "disk name", "serial number",
    "disk label", "item note", "version",
)

UNAVAILABLE_FIELDS = frozenset({
    "serial number", "disk label", "item note", "version",
})


def _disk_name(node: Node) -> str:
    parent = node
    while parent.parent is not None:
        parent = parent.parent
    return parent.item.name


def values_for(node: Node) -> Dict[str, str]:
    """Rendered field values for one item; unavailable fields say so."""
    out: Dict[str, str] = {}
    item = node.item
    for name in FIELDS:
        if name in UNAVAILABLE_FIELDS:
            out[name] = "unavailable"
        elif name == "disk name":
            out[name] = _disk_name(node)
        else:
            value = kind_for(node.item) if name == "kind" else field_value(node, name)
            if value is UNAVAILABLE or value is None:
                out[name] = ""
            elif isinstance(value, (list, tuple)):
                out[name] = ", ".join(str(v) for v in value)
            else:
                out[name] = str(value)
    if item.kind == "disk":
        out["size"] = format_size(subtree_size(node))
    elif item.kind != "file":
        out["size"] = ""
    return out
