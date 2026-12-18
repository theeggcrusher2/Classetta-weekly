"""Sidecar write style (HostStore): where a plain host file's resource
fork is written back, chosen by --sidecar-style; and that an AppleDouble
`. _` sidecar is read as the resource fork when a file is loaded."""

import struct
from pathlib import Path

import machfs
import pytest

from macrt.macfile import AS_NAME, AS_RSRC, load_file
from macrt.resfork import Resource, build_fork
from macrt.toolbox import files as fm
from macrt.toolbox.files import APPLE_DOUBLE, Dir, File, HostRef, HostStore, _side_path


def _apple_double(rsrc: bytes, name: str = "Foo") -> bytes:
    from macrt.toolbox.files import _apple_single, APPLE_DOUBLE
    entries = {AS_RSRC: rsrc, AS_NAME: name.encode("mac_roman")}
    return _apple_single(APPLE_DOUBLE, entries)


def plain_file(store: HostStore, name: str, data: bytes = b"", rsrc: bytes = b""):
    """A plain File directly under the volume root, with its host path
    = store.root / name, ready for save()."""
    root = Dir("Host")                          # Volume.root has no parent, so path() stops here
    f = File(name, b"TEXT", b"ttxt", 0)
    f.ref = HostRef(name, "plain")
    f.parent = root
    f._forks = [bytearray(data), bytearray(rsrc)]
    return f


def test_apple_double_sidecar_is_read_as_the_resource_fork(tmp_path):
    data_file = tmp_path / "Adventure Creator 2.0"
    data_file.write_bytes(b"")
    rsrc = build_fork([Resource(b"CODE", 1, b"\x4E75\x4E75")])
    side = tmp_path / "._Adventure Creator 2.0"
    side.write_bytes(_apple_double(rsrc))
    f = load_file(str(data_file))
    assert f.rsrc == rsrc
    assert f.data == b""


def test_sidecar_style_writes_the_resource_fork(tmp_path):
    store = HostStore(tmp_path, sidecar_style="._")
    f = plain_file(store, "Foo", data=b"data", rsrc=b"rsrc")
    store.save(f)
    assert (tmp_path / "Foo").read_bytes() == b"data"
    assert (tmp_path / "._Foo").read_bytes() != b""          # AppleDouble sidecar written
    # the sidecar decodes back to the resource fork
    from macrt.toolbox.files import _entries
    blob = (tmp_path / "._Foo").read_bytes()
    assert _entries(blob)[0x00000002] == b"rsrc"             # AS_RSRC


def test_sidecar_style_dot_apple_double(tmp_path):
    store = HostStore(tmp_path, sidecar_style=".AppleDouble")
    f = plain_file(store, "Foo", data=b"data", rsrc=b"rsrc")
    store.save(f)
    blob = (tmp_path / ".AppleDouble" / "Foo").read_bytes()
    assert fm._entries(blob)[AS_RSRC] == b"rsrc"        # AppleDouble container holding the fork
    assert not (tmp_path / "._Foo").exists()


def test_sidecar_style_percent_executor(tmp_path):
    store = HostStore(tmp_path, sidecar_style="%")
    f = plain_file(store, "Foo", data=b"data", rsrc=b"rsrc")
    store.save(f)
    assert (tmp_path / "%Foo").read_bytes() == b"rsrc"


def test_sidecar_style_default_is_dot_under(tmp_path):
    store = HostStore(tmp_path)                              # None -> detected side else "._"
    f = plain_file(store, "Foo", data=b"data", rsrc=b"rsrc")
    store.save(f)
    assert (tmp_path / "._Foo").read_bytes() != b""


def test_invalid_sidecar_style_is_rejected():
    from macrt.ui.display import DisplayConfig
    with pytest.raises(ValueError):
        DisplayConfig(sidecar_style="bogus")


def test_sidecar_styles_are_valid_side_path_keys():
    from macrt.toolbox.files import _side_path
    for side in ("._", ".AppleDouble", "namedfork", ".rsrc", ".rsrc/", "%"):
        p = _side_path(Path("/d"), "Foo", side)
        assert p is not None
