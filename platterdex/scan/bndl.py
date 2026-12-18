"""BNDL/icon capture using macrt's resource-fork readers."""

import struct
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from macrt.assoc import _app_info, parse_bundle, parse_fref, parse_kind
from macrt.resfork import Resource, is_fork, read_fork, vers_messages
from macrt.toolbox.icons import LARGE, bitmap_icon, color_suite_icon

from ..indexfmt import ItemExtras, VolumeExtras, newest_vers


def maybe_fork(path: Path) -> bool:
    """Cheap header-only check before reading a whole file as a fork."""
    try:
        size = path.stat().st_size
        if size < 16 or not path.is_file():
            return False
        with path.open("rb") as handle:
            head = handle.read(16)
        if len(head) < 16:
            return False
        data_at, map_at, data_len, map_len = struct.unpack(">IIII", head)
        return (map_len >= 16 and map_at + map_len <= size
                and data_at + data_len <= size)
    except (OSError, struct.error):
        return False


def parse_resource_fork(data: bytes) -> List[Resource]:
    """Resources in a fork, or an empty list when it is not readable."""
    if not is_fork(data):
        return []
    try:
        return read_fork(data)
    except Exception:
        return []


@lru_cache(maxsize=64)
def bndl_associations(data: bytes) -> Dict[bytes, int]:
    """Flatten a BNDL to ``{file type: icon resource id}``."""
    bundle = parse_bundle(data)
    out: Dict[bytes, int] = {}
    for ftype, local_map in bundle.items():
        for local_id, resource_id in local_map.items():
            out.setdefault(ftype, resource_id)
    return out


def _png(image) -> bytes:
    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def icon_to_png(data: bytes) -> Optional[bytes]:
    """Convert an ICON or ICN# resource to PNG bytes."""
    icon = bitmap_icon(data, LARGE)
    return _png(icon.image()) if icon is not None else None


def color_icon_png(resources, resource_id: int) -> Optional[bytes]:
    """Prefer icl8/icl4 colour icons; fall back to the 1-bit ICON/ICN#."""
    def get(kind: str) -> bytes:
        for resource in resources:
            if resource.type == kind.encode("ascii") and resource.id == resource_id:
                return resource.data
        return b""

    icon = color_suite_icon(get, LARGE, 8)
    if icon is not None and icon.pixels is not None:
        return _png(icon.pixels)
    return None


def apply_application_associations(items, folder, volume_key: str,
                                   result: Dict[int, ItemExtras],
                                   volume_extras: VolumeExtras) -> None:
    """Use apps beside the documents as the Finder does.

    An application's BNDL/FREF/kind resources declare which document
    types it owns and which icon and kind string they get. This covers
    cases like a DocViewer application shipped in the same folder as its
    documents, with no separate desktop database.
    """
    directory = Path(folder)
    if not directory.is_dir():
        return
    for path in directory.iterdir():
        if not path.is_file() or not maybe_fork(path):
            continue
        try:
            fork = path.read_bytes()
        except OSError:
            continue
        if not is_fork(fork):
            for sidecar in (path.with_name(path.name + ":rsrc"),
                            path / (path.name + ":rsrc")):
                try:
                    data = sidecar.read_bytes()
                except OSError:
                    continue
                if is_fork(data):
                    fork = data
                    break
            else:
                continue
        info = _app_info(fork)
        if info is None or not info.frefs:
            continue
        creator = None
        for (_type, _ident), body in info.by_id.items():
            if _type == b"BNDL" and len(body) >= 4:
                creator = body[:4]
                break
        if creator is None:
            continue
        app_name = info.app_name or path.name
        for file_type, local_id in info.frefs.items():
            kind = info.kinds.get(file_type) or f"{app_name} document"
            resource_id = info.icon_resource_id(file_type)
            png = None
            if resource_id is not None:
                from types import SimpleNamespace

                mapped = [SimpleNamespace(type=k, id=i, data=v)
                          for (k, i), v in info.by_id.items()]
                png = color_icon_png(mapped, resource_id)
                if png is None:
                    for kind_id in (b"ICON", b"ICN#"):
                        body = info.by_id.get((kind_id, resource_id))
                        if body:
                            png = icon_to_png(body)
                            if png:
                                break
            suffix = "." + file_type.decode("mac_roman", "replace").lower()
            for index, item in enumerate(items):
                matches_type = item.type == file_type
                # Directory scans on Linux have no FinderInfo; fall back
                # to the document extension when the type is unknown.
                matches_suffix = (not item.type
                                  and item.name.lower().endswith(suffix))
                if not (matches_type or matches_suffix):
                    continue
                if item.creator not in (b"", creator):
                    continue
                item.creator = creator
                extra = result.setdefault(index, ItemExtras())
                extra.kind_override = kind
                extra.association = (
                    f"{file_type.decode('mac_roman', 'replace')} → "
                    f"{app_name} (icon {resource_id})")
                if png is not None:
                    volume_extras.icons.setdefault(resource_id, png)
                    pair = (f"{file_type.decode('mac_roman', 'replace')}/"
                            f"{creator.decode('mac_roman', 'replace')}")
                    volume_extras.icon_map[pair] = png
                    extra.icon = pair


def capture_fork_extras(fork: bytes, default_creator: bytes = b"????",
                        known_icons=None) -> dict:
    """BNDL/FREF/kind/icon/vers data from one resource fork."""
    known = known_icons or set()
    if not fork or not is_fork(fork):
        return {}
    try:
        resources = read_fork(fork)
    except Exception:
        return {}
    creator = default_creator
    kinds: Dict[bytes, str] = {}
    frefs: Dict[bytes, int] = {}
    icon_ids: set[int] = set()
    for resource in resources:
        if resource.type == b"BNDL" and len(resource.data) >= 4:
            creator = resource.data[:4]
        elif resource.type == b"FREF":
            parsed = parse_fref(resource.data)
            if parsed:
                frefs[parsed[0]] = parsed[1]
        elif resource.type == b"kind":
            kinds.update(parse_kind(resource.data))
        elif resource.type in (b"icl8", b"icl4", b"ICON", b"ICN#"):
            icon_ids.add(resource.id)
    if not (frefs or icon_ids):
        return {}
    versions = [message for message in vers_messages(fork) if message]
    vers = newest_vers(versions)
    icons: Dict[bytes, bytes] = {}
    icon_versions: Dict[bytes, str] = {}
    for file_type, local_id in frefs.items():
        pair = (f"{file_type.decode('mac_roman', 'replace')}/"
                f"{creator.decode('mac_roman', 'replace')}")
        icon_versions[file_type] = vers
        if (vers, pair) in known:
            continue
        resource_id = local_id
        for resource in resources:
            if resource.type == b"BNDL" and len(resource.data) >= 8:
                from macrt.assoc import parse_bundle
                mapped = parse_bundle(resource.data).get(b"ICN#", {}).get(local_id)
                if mapped is not None:
                    resource_id = mapped
                    break
        png = color_icon_png(resources, resource_id)
        if png is None:
            for kind in (b"ICON", b"ICN#"):
                body = next((r.data for r in resources
                             if r.type == kind and r.id == resource_id), None)
                if body:
                    png = icon_to_png(body)
                    if png:
                        break
        if png:
            icons[file_type] = png
    return {"creator": creator, "kinds": kinds, "icons": icons,
            "versions": versions, "icon_versions": icon_versions}


def capture_extras(source, volume_name: str, items) -> VolumeExtras:
    """Read BNDL, FREF, kind and icon resources beside a volume/image."""
    path = Path(source)
    extras = VolumeExtras(path=str(path))
    forks = [path, path.with_name(path.name + ":rsrc"),
             path / (path.name + ":rsrc"),
             path.with_name("._" + path.name), path / ("._" + path.name)]
    resources: List[Resource] = []
    for fork in forks:
        if not maybe_fork(fork):
            continue
        try:
            data = fork.read_bytes()
        except OSError:
            continue
        if is_fork(data):
            resources = parse_resource_fork(data)
            break
    if not resources:
        return extras

    types: Dict[bytes, Dict[int, int]] = {}
    kinds: Dict[bytes, str] = {}
    for resource in resources:
        if resource.type == b"BNDL":
            extras.bndl = resource.data
        elif resource.type == b"FREF":
            parsed = parse_fref(resource.data)
            if parsed:
                types.setdefault(parsed[0], {})[resource.id] = parsed[1]
        elif resource.type == b"kind":
            kinds.update(parse_kind(resource.data))
        elif resource.type in (b"ICON", b"ICN#") and resource.id not in extras.icons:
            png = icon_to_png(resource.data)
            if png:
                extras.icons[resource.id] = png
    # Colour suites win; 1-bit ICON/ICN# is only the fallback.
    for resource in resources:
        if resource.type in (b"icl8", b"icl4"):
            png = color_icon_png(resources, resource.id)
            if png:
                extras.icons[resource.id] = png
    return extras


def apply_associations(items, extras: VolumeExtras, volume_key: str,
                       result: Dict[int, ItemExtras],
                       kinds: Optional[Dict[bytes, str]] = None,
                       known_icons=None, vers: str = "") -> None:
    """Attach source paths, BNDL icons and kind strings to indexed items."""
    associations = bndl_associations(extras.bndl)
    kinds = kinds or {}
    # Rebuild each item's real path from its depth and the folder stack.
    # Using root/name would misplace anything inside a nested folder, and
    # the recursive scanner would then skip that item's archive or image.
    folders: Dict[int, str] = {}
    for index, item in enumerate(items):
        info = result.setdefault(index, ItemExtras())
        if item.kind == "disk":
            if not info.source_path:
                info.source_path = extras.path or item.name
            continue
        folders[item.depth] = item.name
        for depth in [d for d in folders if d > item.depth]:
            del folders[depth]
        parts = [folders[d] for d in sorted(folders) if d < item.depth]
        parts.append(item.name)
        if not info.source_path:
            info.source_path = (str(Path(extras.path).joinpath(*parts))
                                if extras.path else item.name)
        resource_id = associations.get(item.type)
        if resource_id is None:
            continue
        info.association = f"{item.type.decode('mac_roman', 'replace')} → icon {resource_id}"
        if resource_id in extras.icons:
            pair = f"{item.type.decode('mac_roman', 'replace')}/{item.creator.decode('mac_roman', 'replace')}"
            if known_icons and (vers, pair) in known_icons:
                pass
            else:
                extras.icon_map[pair] = extras.icons[resource_id]
                extras.icon_versions[pair] = vers
                info.icon = f"{volume_key}/{resource_id}"
        custom = kinds.get(item.type)
        if custom:
            info.kind_override = custom
        elif item.type == b"APPL":
            info.kind_override = "Application"
        else:
            info.kind_override = "Document"
