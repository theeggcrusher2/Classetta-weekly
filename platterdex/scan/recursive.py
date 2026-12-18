"""Recursive scanning into supported images and archives."""

from pathlib import Path
from typing import Dict, Optional, Tuple

from disktracker import Item
from disktracker.index import index_image
from disktracker.lazy import (
    _detect_format, _get_archive_loader, register_archive_format,
)
from disktracker.writer import _item_record

from ..indexfmt import ItemExtras, VolumeExtras, newest_vers
from .bndl import (
    apply_application_associations, apply_associations, capture_extras,
    capture_fork_extras,
)
from .image_extras import capture_image_extras, capture_image_extras_bytes
from .directory import scan_directory

IMAGE_SUFFIXES = frozenset({
    ".img", ".dsk", ".iso", ".cdr", ".hfs", ".dtc", ".dt1", ".dmg",
    ".7z", ".sit", ".zip", ".hqx", ".sea", ".cpt", ".bin", ".image",
})
ARCHIVE_SUFFIXES = frozenset({".7z", ".sit", ".zip", ".hqx", ".sea",
                              ".cpt", ".bin"})


def register_scanner_format(fmt: str, loader) -> None:
    """Register a recursive-scan loader for an archive/image format.

    ``loader(path, offset)`` returns a list of ``Item`` records. This is
    the same registry ``disktracker.lazy`` uses.
    """
    register_archive_format(fmt, loader)


def _entry_item(entry, name: str, depth: int) -> Item:
    is_folder = name.endswith("/") or entry.type == b"fldr"
    return Item(kind="folder" if is_folder else "file",
                name=name.rstrip("/"), depth=depth,
                size=entry.sizes()[0], type=entry.type,
                creator=entry.creator, created=entry.crdate,
                modified=entry.mddate,
                finder_flags=getattr(entry, "flags", 0))


def _index_image_bytes(data: bytes, name: str) -> list[Item]:
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=Path(name).suffix) as handle:
        handle.write(data)
        handle.flush()
        try:
            return index_image(handle.name)
        except (OSError, ValueError, ImportError):
            return []


def scan_embedded(path, with_extras: bool = False, known_icons=None):
    """Index one image or archive into items; empty when unsupported.

    Archive formats are read as archives before anything tries to parse
    their compressed bytes as a disk image.
    """
    known = known_icons or set()
    p = Path(path)
    if not p.is_file():
        return ([], {}, {}, {}) if with_extras else []
    if p.suffix.lower() in ARCHIVE_SUFFIXES:
        try:
            from macrt.macfile import archive_entries
            entries = archive_entries(p.read_bytes(), p.name)
            if entries:
                out: list[Item] = []
                embedded_extras: Dict[int, ItemExtras] = {}
                embedded_icons: Dict[str, bytes] = {}
                embedded_versions: Dict[str, str] = {}
                for entry in entries:
                    full = entry.name.rstrip("/")
                    depth = 1 + full.count("/")
                    leaf = full.rsplit("/", 1)[-1]
                    entry_index = len(out)
                    out.append(_entry_item(entry, leaf, depth))
                    try:
                        own = capture_fork_extras(bytes(entry.rsrc),
                                                  entry.creator, known)
                    except Exception:
                        own = {}
                    if own:
                        extra = embedded_extras.setdefault(entry_index, ItemExtras())
                        extra.versions = own["versions"]
                        if entry.type in own["kinds"]:
                            extra.kind_override = own["kinds"][entry.type]
                        for ftype, png in own["icons"].items():
                            pair = (f"{ftype.decode('mac_roman', 'replace')}/"
                                    f"{own['creator'].decode('mac_roman', 'replace')}")
                            extra.icon = pair
                            embedded_icons[pair] = png
                            embedded_versions[pair] = own["versions"] and (
                                newest_vers(own["versions"])) or ""
                    if (Path(leaf).suffix.lower() in IMAGE_SUFFIXES
                            and entry.sizes()[0]):
                        nested = _index_image_bytes(entry.data, leaf)
                        assocs = capture_image_extras_bytes(entry.data, known)
                        for child in nested:
                            child.depth += depth + 1
                            index = len(out)
                            out.append(child)
                            mapping = assocs.get(child.creator)
                            if not mapping:
                                continue
                            extra = embedded_extras.setdefault(index, ItemExtras())
                            extra.versions = list(mapping.get("versions", []))
                            if child.type in mapping.get("kinds", {}):
                                extra.kind_override = mapping["kinds"][child.type]
                            if child.type in mapping.get("icons", {}):
                                pair = (f"{child.type.decode('mac_roman', 'replace')}/"
                                        f"{child.creator.decode('mac_roman', 'replace')}")
                                extra.icon = pair
                                embedded_icons[pair] = mapping["icons"][child.type]
                                embedded_versions[pair] = (
                                    mapping.get("icon_versions", {}).get(
                                        child.type, ""))
                if with_extras:
                    return out, embedded_extras, embedded_icons, embedded_versions
                return out
        except (ImportError, OSError, ValueError):
            pass
        if p.suffix.lower() == ".7z":
            try:
                import py7zr
                with py7zr.SevenZipFile(p) as archive:
                    names = archive.getnames()
                out = [Item(kind="folder" if name.endswith("/") else "file",
                            name=name.rstrip("/").rsplit("/", 1)[-1],
                            depth=1 + name.count("/")) for name in names]
                return (out, {}, {}, {}) if with_extras else out
            except (ImportError, OSError, ValueError):
                pass
    if p.suffix.lower() in IMAGE_SUFFIXES:
        try:
            result = index_image(p)
            return (result, {}, {}, {}) if with_extras else result
        except (OSError, ValueError, ImportError):
            pass
    try:
        fmt = _detect_format(p)
        items = _get_archive_loader(fmt)(p, 0)
        result = [i for i in items if isinstance(i, Item)]
        return (result, {}, {}, {}) if with_extras else result
    except (KeyError, ImportError, OSError, ValueError):
        return ([], {}, {}, {}) if with_extras else []


def expand_archives(document, base_dir) -> int:
    """Index archives already listed in a catalog, as nested items.

    ``base_dir`` resolves item names to files. Returns the number of
    nested items appended. Existing records stay untouched; the new
    items are rebuilt on save.
    """
    root = Path(base_dir)
    # Archives in a catalog often live in subfolders of its source tree.
    by_name = {}
    if root.is_dir():
        for candidate in root.rglob("*"):
            if candidate.is_file():
                by_name.setdefault(candidate.name, candidate)
    additions = []
    running = max([i.end for i in document.items if getattr(i, "end", 0)]
                  or [0]) + 1
    for index, item in enumerate(document.items):
        if item.kind != "file":
            continue
        if Path(item.name).suffix.lower() not in IMAGE_SUFFIXES:
            continue
        extra = document.extras.get(index)
        if extra is not None and extra.expanded:
            continue
        recorded = document.extras.get(index)
        recorded_path = Path(recorded.source_path) if recorded and recorded.source_path else None
        candidate = (recorded_path if recorded_path and recorded_path.is_file()
                     else by_name.get(item.name) or root / item.name)
        if not candidate.is_file():
            continue
        nested = scan_embedded(candidate)
        if not nested:
            continue
        depth = item.depth + 1
        added_here: list[tuple[Item, int]] = []
        direct_depth = min(child.depth for child in nested)
        for child in nested:
            relative_depth = child.depth
            child.depth += depth
            child.offset = running
            child.end = running + len(_item_record(child))
            child.raw = b""
            if relative_depth == direct_depth:
                parent = index
            else:
                parent = next((j for member, j in reversed(added_here)
                               if member.depth < child.depth), index)
            new_index = len(document.items) + len(additions) + len(added_here)
            document._virtual_parents[new_index] = parent
            parent_offset = (item.offset if parent == index else
                             next(entry.offset for entry, j in added_here
                                  if j == parent))
            child_extra = ItemExtras(source_path=str(candidate),
                                     parent_offset=parent_offset)
            document.extras[new_index] = child_extra
            added_here.append((child, new_index))
            running = child.end
        additions.extend(nested)
        document.extras[index] = extra or ItemExtras()
        document.extras[index].expanded = True
        document.extras[index].source_path = str(candidate)
    if additions:
        document.items.extend(additions)
        document.rebuild_tree()
        document.dirty = True
        document.structure_changed = True
    return len(additions)


def scan_recursive(source, include_bndl: bool = False,
                   max_depth: int = 3, known_icons=None) -> Tuple[list[Item],
                                                Dict[str, VolumeExtras],
                                                Dict[int, ItemExtras]]:
    """Scan a directory or image, then recurse into nested images/archives.

    Returns the item list plus extended-index extras. ``include_bndl``
    controls whether BNDL/icon resources are captured; source paths are
    always recorded in the extras mapping.
    """
    root = Path(source)
    known = known_icons or set()
    packed_extras: Dict[int, ItemExtras] = {}
    packed_icons: Dict[str, bytes] = {}
    packed_versions: Dict[str, str] = {}
    if root.is_dir():
        items = scan_directory(root)
    else:
        packed = scan_embedded(root, with_extras=True, known_icons=known)
        items, packed_extras, packed_icons, packed_versions = packed
    volumes: Dict[str, VolumeExtras] = {}
    extras: Dict[int, ItemExtras] = dict(packed_extras if not root.is_dir() else {})
    key = root.name or "volume"
    if packed_icons:
        icon_volume = VolumeExtras(path=str(root), icon_kind="hd",
                                   icon_map=packed_icons,
                                   icon_versions=packed_versions)
        volumes[key] = icon_volume
    if not root.is_dir():
        assocs = capture_image_extras(root, known)
        if assocs:
            image_volume = VolumeExtras(path=str(root), icon_kind="hd")
            for creator, mapping in assocs.items():
                for file_type, png in mapping["icons"].items():
                    pair = (f"{file_type.decode('mac_roman', 'replace')}/"
                            f"{creator.decode('mac_roman', 'replace')}")
                    image_volume.icon_map[pair] = png
                    image_volume.icon_versions[pair] = (
                        mapping.get("icon_versions", {}).get(file_type, ""))
                for index, item in enumerate(items):
                    if item.creator != creator:
                        continue
                    extra = extras.setdefault(index, ItemExtras())
                    extra.versions = list(mapping.get("versions", []))
                    if item.type in mapping["kinds"]:
                        extra.kind_override = mapping["kinds"][item.type]
                    if item.type in mapping["icons"]:
                        extra.icon = (
                            f"{item.type.decode('mac_roman', 'replace')}/"
                            f"{creator.decode('mac_roman', 'replace')}")
            volumes[key] = image_volume
    if include_bndl or root.is_dir():
        volume_extras = capture_extras(root, key, items)
        suffix = root.suffix.lower()
        if root.is_dir():
            volume_extras.icon_kind = "folder"
        elif suffix in (".iso", ".cdr", ".dmg"):
            volume_extras.icon_kind = "cd"
        elif suffix in (".img", ".dsk", ".image") and root.stat().st_size <= 2 * 1024 * 1024:
            volume_extras.icon_kind = "floppy"
        else:
            volume_extras.icon_kind = "hd"
        volumes[key] = volume_extras
        apply_associations(items, volume_extras, key, extras,
                           known_icons=known)
        apply_application_associations(items, root, key, extras, volume_extras)
        if root.is_dir() and items:
            extras.setdefault(0, ItemExtras()).kind_override = "Indexed Folder"

    if max_depth > 0:
        directory = root if root.is_dir() else root.parent
        additions: list[Item] = []
        by_name = {}
        if root.is_dir():
            for found in root.rglob("*"):
                if found.is_file():
                    by_name.setdefault(found.name, found)
        base_index = len(items)
        for item_index, item in enumerate(items):
            if item.kind != "file":
                continue
            info = extras.get(item_index)
            candidate = (Path(info.source_path) if info and info.source_path
                         else by_name.get(item.name) or directory / item.name)
            if not candidate.is_file():
                continue
            if candidate.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            nested, nested_volumes, nested_extras = scan_recursive(
                candidate, include_bndl, max_depth - 1, known)
            if not nested:
                continue
            base = item.depth + 1
            running = max([i.end for i in items + additions if i.end] or [0]) + 1
            direct_depth = min(child.depth for child in nested)
            added_here: list[tuple[Item, int]] = []
            for position, child in enumerate(nested):
                old_offset = child.offset
                relative = child.depth
                child.depth += base
                child.offset = running
                child.end = running + len(_item_record(child))
                running = child.end
                if relative == direct_depth:
                    parent = item_index
                else:
                    parent = next((j for member, j in reversed(added_here)
                                   if member.depth < child.depth), item_index)
                child_extra = nested_extras.get(old_offset) or ItemExtras()
                child_extra.source_path = child_extra.source_path or str(candidate)
                child_extra.parent_offset = parent
                global_index = base_index + len(additions) + position
                extras[global_index] = child_extra
                added_here.append((child, global_index))
            if info is not None:
                info.expanded = True
            additions.extend(nested)
            volumes.update(nested_volumes)
        items.extend(additions)
    # Assign unique placeholder offsets to every record so extras and
    # virtual parents can be re-keyed by CatalogDocument.from_scan.
    running = 0
    for item in items:
        item.offset = running
        item.end = running + len(_item_record(item))
        running = item.end
    remapped = {}
    for index, value in extras.items():
        if not 0 <= index < len(items):
            continue
        if value.parent_offset is not None and 0 <= value.parent_offset < len(items):
            value.parent_offset = items[value.parent_offset].offset
        remapped[items[index].offset] = value
    return items, volumes, remapped
