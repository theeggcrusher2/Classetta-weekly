"""Scan a set of selected files into one disk group."""

from pathlib import Path
from typing import Iterable, List, Tuple

from disktracker import Item

from ..indexfmt import ItemExtras
from .directory import _finder_flags, _mac_date, _type_creator


def scan_files(paths: Iterable) -> Tuple[List[Item], dict]:
    """Build one disk record holding each selected file.

    Returns the item list and extras keyed by list index, with a source
    path for every file so content comparison and auto-saving work.
    """
    targets = sorted(Path(p) for p in paths if Path(p).is_file())
    items: List[Item] = [Item(kind="disk", name="Selected Files",
                              offset=0, depth=0, items=len(targets))]
    extras = {}
    for index, path in enumerate(targets, start=1):
        try:
            stat = path.stat()
        except OSError:
            continue
        typ, creator = _type_creator(path)
        items.append(Item(
            kind="file", name=path.name, depth=1, size=stat.st_size,
            type=typ, creator=creator,
            created=_mac_date(stat.st_ctime),
            modified=_mac_date(stat.st_mtime),
            finder_flags=_finder_flags(path), offset=index))
        extras[index] = ItemExtras(source_path=str(path))
    items[0].items = len(items) - 1
    items[0].descendants = len(items) - 1
    return items, extras
