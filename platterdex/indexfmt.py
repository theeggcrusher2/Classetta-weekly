"""Platterdex Extended Index (``.dtx``).

A ``.dtx`` file is a ZIP containing:

* ``CATALOG`` — a complete, standard DiskTracker 2 ``.dtc`` data fork;
* ``INDEX.json`` — Platterdex extras: source paths, BNDL association
  records and icon images.

The catalog entry is unchanged, so extracting it yields a normal dt2
index. Scanning without the BNDL option writes only the ``.dtc``.
"""

import base64
import dataclasses
import json
import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

CATALOG_ENTRY = "CATALOG"
INDEX_ENTRY = "INDEX.json"
FORMAT = "platterdex-index"
VERSION = 1
MAX_CATALOG_BYTES = 512 * 1024 * 1024
MAX_INDEX_BYTES = 64 * 1024 * 1024


def version_key(text: str) -> tuple[int, ...]:
    """Leading dotted version number, for picking the newest `vers`."""
    match = re.search(r"(\d+(?:\.\d+)*)", text or "")
    return (tuple(int(part) for part in match.group(1).split("."))
            if match else (0,))


def newest_vers(messages) -> str:
    """The message with the highest version number."""
    return max((m for m in messages if m), key=version_key, default="")


@dataclass
class IconRecord:
    """One icon per TYPE/CREATOR, tagged with its newest `vers` message."""

    vers: str = ""
    png: bytes = b""

    def to_dict(self) -> dict:
        return {
            "vers": self.vers,
            "png": base64.b64encode(self.png).decode("ascii"),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "IconRecord":
        return cls(vers=data.get("vers", ""),
                   png=base64.b64decode(data.get("png", "")))


@dataclass
class VolumeExtras:
    path: str = ""
    bndl: bytes = b""
    icons: Dict[int, bytes] = field(default_factory=dict)  # id -> PNG bytes
    icon_map: Dict[str, bytes] = field(default_factory=dict)  # TYPE/CREATOR -> PNG
    icon_versions: Dict[str, str] = field(default_factory=dict)  # pair -> vers
    icon_kind: str = ""  # folder | floppy | cd | hd

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "bndl": base64.b64encode(self.bndl).decode("ascii"),
            "icons": {str(k): base64.b64encode(v).decode("ascii")
                      for k, v in self.icons.items()},
            "icon_map": {k: base64.b64encode(v).decode("ascii")
                         for k, v in self.icon_map.items()},
            "icon_versions": dict(self.icon_versions),
            "icon_kind": self.icon_kind,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "VolumeExtras":
        return cls(
            path=data.get("path", ""),
            bndl=base64.b64decode(data.get("bndl", "")),
            icons={int(k): base64.b64decode(v)
                   for k, v in data.get("icons", {}).items()},
            icon_map={k: base64.b64decode(v)
                      for k, v in data.get("icon_map", {}).items()},
            icon_versions=dict(data.get("icon_versions", {})),
            icon_kind=data.get("icon_kind", ""),
        )


@dataclass
class ItemExtras:
    source_path: str = ""
    icon: str = ""            # "volume-id/icon-id" reference
    association: str = ""     # e.g. "sFLd → icon 1"
    kind_override: str = ""
    expanded: bool = False
    parent_offset: int | None = None
    versions: list[str] = field(default_factory=list)
    content_hash: str = ""  # CRC32 of the original file, in hex
    content_size: int = 0   # size when hashed, for metadata diffing
    content_mtime: int = 0  # mtime when hashed, for metadata diffing
    finder_flags: int = 0   # display metadata, not a dt2 field
    note: str = ""
    comment: str = ""
    version: str = ""
    alias: str = ""

    def to_dict(self) -> dict:
        return {
            "source_path": self.source_path,
            "icon": self.icon,
            "association": self.association,
            "kind_override": self.kind_override,
            "expanded": self.expanded,
            "parent_offset": self.parent_offset,
            "versions": self.versions,
            "content_hash": self.content_hash,
            "content_size": self.content_size,
            "content_mtime": self.content_mtime,
            "finder_flags": self.finder_flags,
            "note": self.note,
            "comment": self.comment,
            "version": self.version,
            "alias": self.alias,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ItemExtras":
        return cls(
            source_path=data.get("source_path", ""),
            icon=data.get("icon", ""),
            association=data.get("association", ""),
            kind_override=data.get("kind_override", ""),
            expanded=bool(data.get("expanded", False)),
            parent_offset=data.get("parent_offset"),
            versions=list(data.get("versions", [])),
            content_hash=data.get("content_hash", ""),
            content_size=int(data.get("content_size", 0) or 0),
            content_mtime=int(data.get("content_mtime", 0) or 0),
            finder_flags=int(data.get("finder_flags", 0) or 0),
            note=data.get("note", ""),
            comment=data.get("comment", ""),
            version=data.get("version", ""),
            alias=data.get("alias", ""),
        )


@dataclass
class ExtendedIndex:
    dtc: bytes
    volumes: Dict[str, VolumeExtras] = field(default_factory=dict)
    items: Dict[int, ItemExtras] = field(default_factory=dict)
    icons: Dict[str, IconRecord] = field(default_factory=dict)
    serials: Dict[str, int] = field(default_factory=dict)

    def to_json(self) -> str:
        self.consolidate_icons()
        # JSON holds one global icon copy; keep the in-memory volume maps
        # intact so a failed save does not lose icons.
        volumes = {}
        for key, volume in self.volumes.items():
            saved = dataclasses.replace(volume, icon_map={}, icon_versions={})
            volumes[key] = saved.to_dict()
        return json.dumps({
            "format": FORMAT,
            "version": VERSION,
            "volumes": volumes,
            "items": {str(k): v.to_dict() for k, v in self.items.items()},
            "icons": {k: v.to_dict() for k, v in self.icons.items()},
            "serials": {str(k): int(v) for k, v in self.serials.items()},
        }, indent=2)

    @classmethod
    def from_json(cls, dtc: bytes, data: str) -> "ExtendedIndex":
        parsed = json.loads(data)
        if parsed.get("format") != FORMAT:
            raise ValueError("not a Platterdex extended index")
        if int(parsed.get("version", 0)) > VERSION:
            raise ValueError(
                f"index schema version {parsed['version']} is newer than "
                f"this build supports ({VERSION})")
        return cls(
            dtc=dtc,
            volumes={k: VolumeExtras.from_dict(v)
                     for k, v in parsed.get("volumes", {}).items()},
            items={int(k): ItemExtras.from_dict(v)
                   for k, v in parsed.get("items", {}).items()},
            icons={k: IconRecord.from_dict(v)
                   for k, v in parsed.get("icons", {}).items()},
            serials={int(k): int(v)
                     for k, v in parsed.get("serials", {}).items()},
        )

    def has_icon(self, pair: str, vers: str = "") -> bool:
        """True when this (vers, type/creator) is already in the index."""
        record = self.icons.get(pair)
        if record is None:
            return False
        return not vers or record.vers == vers

    def add_icon(self, pair: str, vers: str, png: bytes) -> bool:
        """Keep one icon per pair, preferring the newest `vers`.

        Returns False when an equal or newer record already exists, so a
        scan can skip extracting an icon it would not store anyway.
        """
        existing = self.icons.get(pair)
        if existing is not None:
            if version_key(existing.vers) > version_key(vers):
                return False
            if version_key(existing.vers) == version_key(vers):
                if existing.png == png:
                    # Same bytes: record a newer message string if given.
                    if vers and vers != existing.vers:
                        existing.vers = vers
                    return False
                return False
        self.icons[pair] = IconRecord(vers=vers, png=png)
        return True

    def consolidate_icons(self) -> None:
        """Fold per-volume icons into one versioned global registry.

        Older `.dtx` files stored a copy per volume; those are merged here
        so only the newest version of each TYPE/CREATOR survives, and the
        per-volume copies are dropped from the saved JSON.
        """
        for volume in self.volumes.values():
            for pair, png in volume.icon_map.items():
                self.add_icon(pair, volume.icon_versions.get(pair, ""), png)

    def save(self, path, atomic: bool = False) -> Path:
        """Write the index, optionally by atomic rename.

        An interrupted or failed write must never leave a half-written
        archive at ``path``. With ``atomic``, the ZIP is built beside the
        target, flushed to disk, then renamed over it in one step.
        """
        if self.dtc and self.dtc[:8] != b"disktrak":
            raise ValueError("refusing to save an index with a damaged "
                             "CATALOG (the dt2 magic is missing)")
        target = Path(path)
        temporary = target.with_name(
            f".{target.name}.{os.getpid()}.tmp")
        destination = temporary if atomic else target
        try:
            with zipfile.ZipFile(destination, "w",
                                 zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(CATALOG_ENTRY, self.dtc)
                archive.writestr(INDEX_ENTRY, self.to_json())
            if atomic:
                with temporary.open("rb") as handle:
                    os.fsync(handle.fileno())
                os.replace(temporary, target)
            return target
        finally:
            if temporary.exists():
                temporary.unlink()

    @classmethod
    def load(cls, path) -> "ExtendedIndex":
        with zipfile.ZipFile(Path(path)) as archive:
            sizes = {info.filename: info.file_size for info in archive.infolist()}
            if sizes.get(CATALOG_ENTRY, 0) > MAX_CATALOG_BYTES:
                raise ValueError("extended index catalog entry is too large")
            if sizes.get(INDEX_ENTRY, 0) > MAX_INDEX_BYTES:
                raise ValueError("extended index metadata entry is too large")
            dtc = archive.read(CATALOG_ENTRY)
            if dtc and dtc[:8] != b"disktrak":
                raise ValueError("damaged extended index: CATALOG is not a "
                                 "DiskTracker catalog")
            return cls.from_json(dtc,
                                 archive.read(INDEX_ENTRY).decode("utf-8"))

    def icon_png(self, reference: str) -> Optional[bytes]:
        if not reference:
            return None
        record = self.icons.get(reference)
        if record is not None:
            return record.png
        for volume in self.volumes.values():
            if reference in volume.icon_map:
                return volume.icon_map[reference]
        if "/" not in reference:
            return None
        volume, icon_id = reference.split("/", 1)
        extras = self.volumes.get(volume)
        if extras is None:
            return None
        try:
            return extras.icons.get(int(icon_id))
        except ValueError:
            return None
