"""Invisible ID files used to identify a physical disk.

The filename is a Platterdex convention, not a decoded DiskTracker
filename: the manual describes the purpose but not the on-disk name.
These files are never written into a catalog.
"""

import json
from pathlib import Path
from typing import Optional

ID_FILE = ".platterdex-id.json"


def write_id_file(directory, serial: int) -> Path:
    target = Path(directory) / ID_FILE
    target.write_text(json.dumps({"serial": int(serial)}), encoding="utf-8")
    return target


def read_id_file(directory) -> Optional[int]:
    target = Path(directory) / ID_FILE
    if not target.is_file():
        return None
    try:
        return int(json.loads(target.read_text(encoding="utf-8"))["serial"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def strip_id_file(directory) -> bool:
    target = Path(directory) / ID_FILE
    if target.is_file():
        target.unlink()
        return True
    return False
