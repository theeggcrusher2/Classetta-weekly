"""Batch scanning across folders, images and archives."""

from pathlib import Path
from typing import Callable, Iterable, List, Optional

from disktracker import Item

from .archive import ArchiveUnavailable, scan_archive
from .directory import scan_directory
from .image import scan_images


def batch_scan(folders: Iterable = (), images: Iterable = (),
               archives: Iterable = (),
               progress: Optional[Callable[[int, int, Path, str], None]] = None,
               cancelled: Optional[Callable[[], bool]] = None) -> List[Item]:
    """Scan many sources into one item list.

    Sources are processed folders, images, then archives. A failed
    archive is skipped rather than losing the rest of the batch; callers
    that need the reason can scan it separately with ``scan_archive``.
    """
    jobs = ([("folder", p) for p in folders]
            + [("image", p) for p in images]
            + [("archive", p) for p in archives])
    out: List[Item] = []
    for done, (kind, path) in enumerate(jobs):
        target = Path(path)
        if cancelled is not None and cancelled():
            break
        if progress is not None:
            progress(done, len(jobs), target, kind)
        try:
            if kind == "folder":
                out.extend(scan_directory(target))
            elif kind == "image":
                out.extend(scan_images([target]))
            else:
                out.extend(scan_archive(target))
        except (ArchiveUnavailable, ValueError, OSError):
            continue
    return out
