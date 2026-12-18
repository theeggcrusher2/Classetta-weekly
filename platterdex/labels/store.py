"""JSON template storage in a user directory."""

from pathlib import Path
from typing import List

from .template import LabelTemplate


class TemplateStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def paths(self) -> List[Path]:
        return sorted(self.directory.glob("*.json"))

    def names(self) -> List[str]:
        return [LabelTemplate.load(p).name for p in self.paths()]

    def load(self, name: str) -> LabelTemplate:
        for path in self.paths():
            template = LabelTemplate.load(path)
            if template.name == name:
                return template
        raise KeyError(name)

    def save(self, template: LabelTemplate) -> Path:
        safe = "".join(c if c.isalnum() or c in " -_" else "_"
                       for c in template.name).strip() or "Untitled"
        return template.save(self.directory / f"{safe}.json")
