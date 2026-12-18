"""Slice-and-dice treemap layout for one indexed disk."""

from dataclasses import dataclass
from typing import List, Optional

from ..model.catalog import Node, subtree_size


@dataclass
class MapRect:
    node: Node
    x: float
    y: float
    w: float
    h: float


def _layout(node: Node, x: float, y: float, w: float, h: float,
            rects: List[MapRect]) -> None:
    if node.item.kind == "file" or not node.children:
        if w > 0 and h > 0:
            rects.append(MapRect(node, x, y, w, h))
        return
    children = [child for child in node.children if subtree_size(child) > 0]
    if not children:
        return
    total = sum(subtree_size(child) for child in children)
    children.sort(key=subtree_size, reverse=True)
    if w >= h:
        cursor = x
        for child in children:
            share = w * subtree_size(child) / total
            _layout(child, cursor, y, share, h, rects)
            cursor += share
    else:
        cursor = y
        for child in children:
            share = h * subtree_size(child) / total
            _layout(child, x, cursor, w, share, rects)
            cursor += share


def treemap(disk: Node, width: float, height: float) -> List[MapRect]:
    """Rectangles for every file under ``disk``, sized by byte count."""
    rects: List[MapRect] = []
    _layout(disk, 0.0, 0.0, width, height, rects)
    return rects


def find_at(rects: List[MapRect], x: float, y: float) -> Optional[Node]:
    """Innermost node containing a point."""
    for rect in rects:
        if (rect.x <= x < rect.x + rect.w
                and rect.y <= y < rect.y + rect.h):
            return rect.node
    return None
