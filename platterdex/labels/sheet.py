"""Sheet imposition layout: page grid, start cell and offsets."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Tuple

FORMAT_VERSION = 1


@dataclass
class SheetLayout:
    name: str = "A4 3x7"
    page_width_mm: float = 210.0
    page_height_mm: float = 297.0
    columns: int = 3
    rows: int = 7
    start_cell: int = 0
    x_offset_mm: float = 0.0
    y_offset_mm: float = 0.0
    gap_x_mm: float = 0.0
    gap_y_mm: float = 0.0
    margin_x_mm: float = 10.0
    margin_y_mm: float = 10.0

    @property
    def cells(self) -> int:
        return self.columns * self.rows

    def cell_position(self, index: int) -> Tuple[float, float]:
        """Top-left of a grid cell, in millimetres."""
        column = index % self.columns
        row = index // self.columns
        x = self.margin_x_mm + column * self.gap_x_mm + self.x_offset_mm
        y = self.margin_y_mm + row * self.gap_y_mm + self.y_offset_mm
        return x, y

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["format"] = FORMAT_VERSION
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SheetLayout":
        layout = cls()
        for key in (k for k in cls().__dict__ if k in data):
            setattr(layout, key, data[key])
        return layout

    def save(self, path) -> Path:
        p = Path(path)
        p.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path) -> "SheetLayout":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
