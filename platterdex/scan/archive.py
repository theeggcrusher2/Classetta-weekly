"""Archive scanning adapter over ``disktracker.lazy`` loaders."""

from pathlib import Path
from typing import List

from disktracker import Item
from disktracker.lazy import ArchiveLoader, _detect_format


class ArchiveUnavailable(Exception):
    """The archive format has no loader in this environment."""


def scan_archive(path) -> List[Item]:
    """Return archive members as items, or raise with a clear reason."""
    p = Path(path)
    fmt = _detect_format(p)
    try:
        items = ArchiveLoader.load(p, 0, fmt)
    except (KeyError, ImportError, OSError, ValueError) as exc:
        raise ArchiveUnavailable(f"no loader for {fmt} archive {p.name}: {exc}") from exc
    return [i for i in items if isinstance(i, Item)]
