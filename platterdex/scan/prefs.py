"""Auto-scanner and scanning preferences (JSON, app-local)."""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List


@dataclass
class ScanPrefs:
    auto_scan_enabled: bool = False
    watched_paths: List[str] = field(default_factory=list)
    create_id_files: bool = False  # "Don't create ID files" unchecked
    match_name: bool = True
    match_date: bool = False
    include_hidden: bool = False
    archive_scanning: bool = False
    recursive_scanning: bool = True
    capture_bndl: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ScanPrefs":
        prefs = cls()
        for key in prefs.__dict__:
            if key in data:
                setattr(prefs, key, data[key])
        return prefs

    def save(self, path) -> Path:
        p = Path(path)
        p.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path) -> "ScanPrefs":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
