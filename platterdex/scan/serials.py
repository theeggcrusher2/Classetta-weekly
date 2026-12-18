"""Disk serial assignment (application state, not catalog bytes)."""

from typing import Dict, List

from ..model.catalog import CatalogDocument, Node


def next_serial(document: CatalogDocument) -> int:
    used = set(document.serials.values())
    serial = 1
    while serial in used:
        serial += 1
    return serial


def assign_serials(document: CatalogDocument, disks: List[Node] | None = None,
                   start: int = 1) -> Dict[int, int]:
    """Give each selected disk a unique serial, skipping numbers in use."""
    targets = disks if disks is not None else document.disks
    used = set(document.serials.values())
    serial = max(start, 1)
    for disk in targets:
        if disk.item.kind != "disk":
            continue
        while serial in used:
            serial += 1
        document.serials[disk.index] = serial
        used.add(serial)
        serial += 1
    return dict(document.serials)
