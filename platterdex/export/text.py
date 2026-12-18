"""Configurable text, CSV, XML and JSON export for catalogs."""

import csv
import io
import json
from datetime import datetime
from typing import Iterable, List, Sequence
from xml.etree.ElementTree import Element, SubElement, tostring

from ..format import format_size
from ..kinds import kind_for
from ..model.catalog import Node, subtree_size

COLUMNS = ("Name", "Size", "Kind", "Type", "Creator", "Created",
           "Modified", "Depth", "Path")
HFS_EPOCH_OFFSET = 2082844800


def _date(value: int) -> str:
    if not value:
        return ""
    try:
        return datetime.fromtimestamp(value - HFS_EPOCH_OFFSET).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return str(value)


def _path(node: Node) -> str:
    names = []
    current = node
    while current is not None and current.item.kind != "disk":
        names.append(current.item.name)
        current = current.parent
    if current is not None:
        names.append(current.item.name)
    return ":".join(reversed(names))


def field_text(node: Node, column: str) -> str:
    item = node.item
    if column == "Name":
        return item.name
    if column == "Size":
        if item.kind == "disk":
            return format_size(subtree_size(node))
        return "" if item.kind != "file" else format_size(item.size)
    if column == "Kind":
        return kind_for(item)
    if column in ("Type", "Creator") and item.kind != "file":
        return ""
    if column == "Type":
        return item.type.decode("mac_roman", "replace").rstrip("\x00")
    if column == "Creator":
        return item.creator.decode("mac_roman", "replace").rstrip("\x00")
    if column == "Created":
        return _date(item.created)
    if column == "Modified":
        return _date(item.modified)
    if column == "Depth":
        return str(item.depth)
    if column == "Path":
        return _path(node)
    return ""


def export_text(nodes: Iterable[Node], columns: Sequence[str] = COLUMNS,
                delimiter: str = "\t", header: bool = True,
                indent: str = "  ") -> str:
    """Export nodes as delimited text with depth indentation in Name."""
    lines: List[str] = []
    if header:
        lines.append(delimiter.join(columns))
    for node in nodes:
        values = [field_text(node, column) for column in columns]
        if "Name" in columns and indent:
            position = columns.index("Name")
            values[position] = indent * node.item.depth + values[position]
        lines.append(delimiter.join(value.replace(delimiter, " ") for value in values))
    return "\n".join(lines) + ("\n" if lines else "")


def records(nodes: Iterable[Node], columns: Sequence[str] = COLUMNS) -> List[dict]:
    """Raw field values, without display indentation."""
    return [{column: field_text(node, column) for column in columns}
            for node in nodes]


def to_csv(nodes: Iterable[Node], columns: Sequence[str] = COLUMNS,
           delimiter: str = ",", header: bool = True) -> str:
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=delimiter, lineterminator="\n")
    rows = records(nodes, columns)
    if header:
        writer.writerow(list(columns))
    for row in rows:
        writer.writerow([row[column] for column in columns])
    return stream.getvalue()


def to_json(nodes: Iterable[Node], columns: Sequence[str] = COLUMNS) -> str:
    return json.dumps(records(nodes, columns), indent=2, ensure_ascii=False) + "\n"


def to_xml(nodes: Iterable[Node], columns: Sequence[str] = COLUMNS) -> str:
    root = Element("catalog")
    for row in records(nodes, columns):
        item = SubElement(root, "item")
        for column in columns:
            child = SubElement(item, column.lower().replace(" ", "_"))
            child.text = row[column]
    return tostring(root, encoding="unicode") + "\n"
