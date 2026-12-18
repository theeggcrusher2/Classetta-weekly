"""Icons, FREF and kind data from files inside a scanned image."""

from pathlib import Path
from types import SimpleNamespace
from typing import Dict

from disktracker.index import _find_hfsplus, _read_hfs
from macrt.assoc import parse_fref, parse_kind
from macrt.hfsplus import read_hfsplus
from macrt.macfile import volume_files
from macrt.resfork import is_fork, read_fork, vers_messages

from ..indexfmt import newest_vers
from .bndl import color_icon_png, icon_to_png


def _volume(path: Path):
    data = path.read_bytes()
    if (len(data) >= 0x454 and 1 <= data[0] <= 63
            and data[0x54 + 1024:0x54 + 1026] == b"BD"):
        data = data[0x54:]
    try:
        return _read_hfs(data)
    except Exception:
        pass
    at = _find_hfsplus(data)
    if at is not None:
        return read_hfsplus(data[at:])
    return None


def capture_image_extras_bytes(data: bytes, known_icons=None) -> Dict[bytes, Dict[str, dict]]:
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".image") as handle:
        handle.write(data)
        handle.flush()
        return capture_image_extras(Path(handle.name), known_icons)


def capture_image_extras(path, known_icons=None) -> Dict[bytes, Dict[str, dict]]:
    """Map creator → kinds, icons, versions and icon_versions by type.

    ``known_icons`` holds ``(vers, pair)`` tuples already stored in the
    index; matching icons are not extracted again.
    """
    known = known_icons or set()
    volume = _volume(Path(path))
    if volume is None:
        return {}
    out: Dict[bytes, Dict[str, dict]] = {}
    for entry in volume_files(volume):
        try:
            fork = bytes(entry.rsrc)
        except Exception:
            continue
        if not fork or not is_fork(fork):
            continue
        try:
            resources = read_fork(fork)
        except Exception:
            # A malformed fork in one file must not lose the whole scan.
            continue
        kinds: Dict[bytes, str] = {}
        frefs: Dict[bytes, int] = {}
        creator = bytes(getattr(entry, "creator", b"????"))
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
            continue
        messages = [message for message in vers_messages(fork) if message]
        vers = newest_vers(messages)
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
                    mapped = _bndl_icon_id(resource.data, local_id)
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
        if not (kinds or icons):
            continue
        slot = out.setdefault(creator, {"kinds": {}, "icons": {},
                                        "versions": [],
                                        "icon_versions": {}})
        slot["kinds"].update(kinds)
        slot["icons"].update(icons)
        slot["icon_versions"].update(icon_versions)
        for message in messages:
            if message not in slot["versions"]:
                slot["versions"].append(message)
    return out


def _bndl_icon_id(data: bytes, local_id: int) -> int | None:
    from macrt.assoc import parse_bundle

    bundle = parse_bundle(data)
    return bundle.get(b"ICN#", {}).get(local_id)
