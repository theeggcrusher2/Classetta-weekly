"""Directory scanner producing disktracker ``Item`` records."""

import os
from pathlib import Path
from typing import List

from disktracker import Item

HFS_EPOCH_OFFSET = 2082844800  # Mac 1904 epoch to Unix 1970 epoch


def _mac_date(timestamp: float) -> int:
    return max(0, int(timestamp) + HFS_EPOCH_OFFSET)


def _type_creator(path: Path) -> tuple[bytes, bytes]:
    """Read classic Mac type/creator from xattrs where the host has them."""
    listxattr = getattr(os, "listxattr", None)
    getxattr = getattr(os, "getxattr", None)
    if listxattr is None or getxattr is None:
        return b"", b""
    try:
        attrs = listxattr(path, follow_symlinks=False)
    except (OSError, ValueError):
        return b"", b""
    type_code = b""
    creator = b""
    for attr in attrs:
        if " FinderInfo" in str(attr) or "com.apple.FinderInfo" == str(attr):
            try:
                info = getxattr(path, attr, follow_symlinks=False)
            except OSError:
                continue
            if len(info) >= 8:
                type_code, creator = info[0:4], info[4:8]
            break
    return type_code, creator


def _finder_flags(path) -> int:
    listxattr = getattr(os, "listxattr", None)
    getxattr = getattr(os, "getxattr", None)
    if listxattr is None or getxattr is None:
        return 0
    try:
        for attr in listxattr(path, follow_symlinks=False):
            if "FinderInfo" in str(attr):
                info = getxattr(path, attr, follow_symlinks=False)
                if len(info) >= 10:
                    return int.from_bytes(info[8:10], "big")
    except OSError:
        pass
    return 0


def scan_directory(path, volume_name: str | None = None,
                   include_hidden: bool = False) -> List[Item]:
    """Walk a directory tree into a disk record followed by pre-order items.

    Classic Mac metadata is only recovered from FinderInfo xattrs. On
    Linux it is normally absent, so type and creator stay empty and the
    UI must say so rather than inventing values.
    """
    root = Path(path)
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    items: List[Item] = [Item(kind="disk",
                              name=volume_name or root.name,
                              offset=0, depth=0)]

    def walk(directory: Path, depth: int) -> List[Item]:
        children: List[Item] = []
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError:
            return children
        for entry in entries:
            if not include_hidden and entry.name.startswith("."):
                continue
            try:
                stat = entry.stat(follow_symlinks=False)
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            typ, creator = _type_creator(Path(entry.path))
            if is_dir:
                typ = typ or b"\x00\x00\xff\xff"
            node = Item(
                kind="folder" if is_dir else "file",
                name=entry.name,
                depth=depth,
                size=0 if is_dir else stat.st_size,
                type=typ,
                creator=creator,
                created=_mac_date(stat.st_ctime),
                modified=_mac_date(stat.st_mtime),
                finder_flags=_finder_flags(entry.path),
            )
            children.append(node)
            if is_dir:
                descendants = walk(Path(entry.path), depth + 1)
                node.items = len(descendants)
                node.descendants = sum(1 + child.descendants
                                       for child in descendants)
                children.extend(descendants)
        return children

    items.extend(walk(root, 1))
    items[0].items = sum(1 for child in items[1:] if child.depth == 1)
    items[0].descendants = len(items) - 1
    return items
