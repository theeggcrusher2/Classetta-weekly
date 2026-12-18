"""Locate a catalog disk by name and, optionally, creation date."""

from pathlib import Path
from typing import List

from ..model.catalog import CatalogDocument, Node
from .directory import scan_directory


def locate_disk(document: CatalogDocument, name: str,
                created: int | None = None,
                match_name: bool = True,
                match_date: bool = False) -> List[Node]:
    """Return disks matching the chosen identity criteria."""
    result = []
    for disk in document.disks:
        if match_name and disk.item.name != name:
            continue
        if match_date and created is not None and disk.item.created != created:
            continue
        result.append(disk)
    return result


def locate_mounted_volume(document: CatalogDocument, path) -> List[Node]:
    """Identify a mounted volume by its name and creation date."""
    items = scan_directory(path)
    if not items:
        return []
    disk = items[0]
    return locate_disk(document, disk.name, disk.created,
                       match_name=True, match_date=True)
