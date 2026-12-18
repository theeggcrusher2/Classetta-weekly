"""Host-platform integration: launch, reveal, print and page setup.

Finder-specific legacy commands map to the host's file manager. For
classic Macintosh files that macrt understands, Launch runs macrt instead
of asking the host to open an unknown binary.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

MAC_FILE_SUFFIXES = frozenset({
    ".bin", ".hqx", ".sit", ".sea", ".dsk", ".image", ".img", ".iso",
    ".dmg", ".cpt", ".dtc", ".dt1", ".dtx",
})


def is_mac_artifact(path) -> bool:
    candidate = Path(path)
    return candidate.is_file() and candidate.suffix.lower() in MAC_FILE_SUFFIXES


def launch(path) -> bool:
    """Open a file with the host, or with macrt for classic artifacts."""
    path = Path(path)
    if not path.exists():
        return False
    if is_mac_artifact(path):
        try:
            subprocess.Popen(
                [sys.executable, "-m", "macrt", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            return False
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    elif sys.platform == "win32":
        subprocess.Popen(["explorer", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])
    return True


def show_in_file_manager(path) -> bool:
    """Reveal a file in the host's file manager (legacy Show in Finder)."""
    path = Path(path)
    if not path.exists():
        return False
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    elif sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(path)])
    else:
        parent = path.parent if path.is_file() else path
        subprocess.Popen(["xdg-open", str(parent)])
    return True
