"""Write a FileSystem volume to an HFS disk image, and inject host files.

``write_volume`` turns macrt's in-memory ``Dir``/``File`` tree into a
``machfs.Volume`` and serialises it with machfs. The result is a raw HFS
image that can be mounted by macrt, Basilisk II or Platterdex.

``inject_files`` adds host files to a volume before launch, as if they had
been copied onto the disk.
"""

from pathlib import Path

import machfs

from .macfile import MacFile
from .toolbox.files import Dir, File, Volume, _file_from

MAC_EPOCH = 2082844800


def _name(node) -> str:
    return getattr(node, "name", "")


def _walk(src: Dir, dst, vol: Volume, times: dict | None = None) -> None:
    for node in src.items():
        name = _name(node)
        if not name or name in (".", ".."):
            continue
        if isinstance(node, Dir):
            folder = machfs.Folder()
            folder.crdate = getattr(node, "crdate", 0)
            folder.mddate = getattr(node, "mddate", 0)
            dst[name] = folder
            _walk(node, folder, vol, times)
        elif isinstance(node, File):
            data, rsrc = node.forks()
            f = machfs.File()
            f.type = bytes(node.type)
            f.creator = bytes(node.creator)
            f.flags = int(node.flags)
            f.crdate = getattr(node, "crdate", 0)
            f.mddate = getattr(node, "mddate", 0)
            f.data = bytes(data)
            f.rsrc = bytes(rsrc)
            dst[name] = f
        if times is not None and getattr(node, "cnid", 0):
            times[node.cnid] = (getattr(node, "crdate", 0),
                                getattr(node, "mddate", 0))


def write_volume(vol: Volume, path, size: int = 4 * 1024 * 1024,
                 bootable: bool = False) -> Path:
    """Serialise a live volume to a raw HFS image at ``path``.

    The image is sized to fit the volume's contents, doubling from
    ``size`` until machfs can hold everything: a volume an installer
    has just filled (Adventure Creator's, at 4376K onto an 8MB disk)
    does not fit the 4MB default."""
    target = Path(path)
    while True:
        out = machfs.Volume()
        out.name = vol.name
        out.crdate = vol.crdate
        out.mddate = vol.mddate
        _walk(vol.root, out, vol)
        try:
            data = out.write(size=size, bootable=bootable)
            break
        except machfs.OutOfSpaceError:
            size *= 2
            if size > 512 * 1024 * 1024:
                raise
    target.write_bytes(data)
    return target


def inject_files(vol: Volume, specs) -> list[str]:
    """Copy host files onto a volume's root.

    ``specs`` items are host paths, or ``host_path:mac_name`` pairs.
    Returns the Mac names added.
    """
    added = []
    for spec in specs:
        text = str(spec)
        if ":" in text:
            host, name = text.rsplit(":", 1)
        else:
            host, name = text, Path(text).name
        p = Path(host)
        if not p.is_file():
            raise FileNotFoundError(p)
        ftype, creator = b"TEXT", b"ttxt"
        if p.suffix.lower() in (".dtc", ".dt1", ".dtx"):
            ftype, creator = b"CTL2", b"dTrK"   # DiskTracker 2 catalog
        mf = MacFile(
            name,
            data=p.read_bytes(),
            rsrc=b"",
            type=ftype,
            creator=creator,
        )
        vol.add(vol.root, _file_from(mf))
        added.append(name)
    return added
