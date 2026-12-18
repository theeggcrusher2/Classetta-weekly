"""Injection into and dumping of the boot volume."""

from pathlib import Path

from disktracker.index import index_image

from macrt.dump_volume import inject_files, write_volume
from macrt.macfile import MacFile
from macrt.toolbox.files import FileSystem, Store, _file_from


def test_inject_and_dump_round_trip(tmp_path):
    fs = FileSystem.__new__(FileSystem)   # no System needed for a bare volume
    vol = fs.boot if hasattr(fs, "boot") else None
    from macrt.toolbox.files import Volume

    vol = Volume("Macintosh HD", -1, 3, Store())
    source = tmp_path / "note.txt"
    source.write_bytes(b"hello platterdex")

    names = inject_files(vol, [f"{source}:Note.txt"])
    assert names == ["Note.txt"]
    assert any(node.name == "Note.txt" for node in vol.root.children.values())

    image = write_volume(vol, tmp_path / "boot.dsk")
    items = index_image(image)
    note = next(i for i in items if i.name == "Note.txt")
    assert note.kind == "file"


def test_dump_grows_past_the_default_image_size(tmp_path):
    """An installer-filled volume (Adventure Creator's, onto an 8MB
    disk) does not fit the 4MB default image: write_volume doubles
    the size until machfs can hold everything, instead of losing the
    dump to OutOfSpaceError."""
    from macrt.toolbox.files import Volume

    vol = Volume("Macintosh HD", -1, 3, Store())
    source = tmp_path / "big.bin"
    source.write_bytes(b"x" * (600 * 1024))

    inject_files(vol, [f"{source}:Big.bin"])
    image = write_volume(vol, tmp_path / "big.dsk", size=400 * 1024)
    items = index_image(image)
    assert any(i.name == "Big.bin" for i in items)
    assert image.stat().st_size > 600 * 1024
