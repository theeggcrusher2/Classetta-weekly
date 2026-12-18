"""Application preferences (JSON, app-local)."""

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Dict, List

from .scan.prefs import ScanPrefs

DEFAULT_PATH = (Path.home() / ".local" / "share" / "platterdex" / "prefs.json")


@dataclass
class Preferences:
    export_delimiter: str = "\t"
    export_header: bool = True
    export_indent: str = "  "
    export_columns: List[str] = field(default_factory=lambda: [
        "Name", "Size", "Kind", "Type", "Creator", "Created", "Modified"])
    read_only_open: bool = False
    show_hidden: bool = False
    window_width: int = 1100
    window_height: int = 700
    reopen_last: bool = False
    last_catalog: str = ""
    saved_filters: Dict[str, dict] = field(default_factory=dict)
    scan: ScanPrefs = field(default_factory=ScanPrefs)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["scan"] = self.scan.to_dict()
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Preferences":
        scan = ScanPrefs.from_dict(data.get("scan", {}))
        names = {f.name for f in fields(cls)}
        known = {k: v for k, v in data.items() if k != "scan"}
        prefs = cls(**{k: v for k, v in known.items() if k in names})
        prefs.scan = scan
        return prefs

    def save(self, path=None) -> Path:
        target = Path(path) if path is not None else DEFAULT_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path=None) -> "Preferences":
        target = Path(path) if path is not None else DEFAULT_PATH
        if not target.exists():
            return cls()
        return cls.from_dict(json.loads(target.read_text(encoding="utf-8")))
