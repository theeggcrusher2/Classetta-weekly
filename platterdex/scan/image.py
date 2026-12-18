"""Image scanning with progress and cancellation."""

from pathlib import Path
from typing import Callable, Iterable, List, Optional

from disktracker import Item
from disktracker.index import index_image


def scan_images(paths: Iterable, progress: Optional[Callable[[int, int, Path], None]] = None,
                cancelled: Optional[Callable[[], bool]] = None) -> List[Item]:
    """Index each image into one disk group.

    ``progress`` is called before each image with ``(done, total, path)``;
    ``cancelled`` returning true stops the scan and returns what was read
    so far.
    """
    targets = [Path(p) for p in paths]
    out: List[Item] = []
    for done, path in enumerate(targets):
        if cancelled is not None and cancelled():
            break
        if progress is not None:
            progress(done, len(targets), path)
        out.extend(index_image(path))
    return out
