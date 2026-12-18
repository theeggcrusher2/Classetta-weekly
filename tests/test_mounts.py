"""Mount discipline (ROMAW-style): repeatable read-only locked mounts,
remembered mounts in macrt.prefs, and never launching from a mounted
volume."""

import tempfile
from pathlib import Path

import machfs
import pytest

from macrt import demo, prefs
from macrt.macfile import load_volume, open_disks
from macrt.prefs import MOUNT_RO, MOUNT_RW, read_mounts, write_mounts


def make_image(tmp_path, name="Apps.dsk", app_name="TestApp"):
    """A disk image holding one application, written to a real file."""
    vol = machfs.Volume()
    vol.name = "Apps"
    f = machfs.File()
    f.name = app_name
    f.type = b"APPL"
    f.creator = b"TAPP"
    f.data = b"\x00\x00\x00\x01CODE"
    f.rsrc = b""
    vol[app_name] = f
    path = tmp_path / name
    path.write_bytes(vol.write(size=800 * 1024, desktopdb=False, bootable=False))
    return path


# -- mount persistence ----------------------------------------------------------
def test_read_mounts_round_trip(tmp_path):
    path = tmp_path / "macrt.prefs"
    mounts = [("/Disk A.dsk", MOUNT_RO), ("/Disk B.dsk", MOUNT_RW)]
    write_mounts(path, mounts)
    assert read_mounts(path) == mounts
    # a second write replaces the section, leaving other sections alone
    path.write_text(path.read_text() + "\n[Defaults]\nSystemVersion=7.0.0\n")
    write_mounts(path, [("/Disk C.dsk", MOUNT_RO)])
    assert read_mounts(path) == [("/Disk C.dsk", MOUNT_RO)]
    text = path.read_text()
    assert "SystemVersion=7.0.0" in text


def test_read_mounts_defaults_to_read_write(tmp_path):
    path = tmp_path / "macrt.prefs"
    path.write_text("[MountedImages]\nCount=1\nImage0=/Disk.dsk\nMode0=-mount-rw\n")
    assert read_mounts(path) == [("/Disk.dsk", MOUNT_RW)]
    path.write_text("[MountedImages]\nCount=1\nImage0=/Disk.dsk\nMode0=-mount-ro\n")
    assert read_mounts(path) == [("/Disk.dsk", MOUNT_RO)]


def test_mount_mode_normalisation():
    assert prefs._mount_mode("-mount-ro") == MOUNT_RO
    assert prefs._mount_mode("ro") == MOUNT_RO
    assert prefs._mount_mode("-mount-rw") == MOUNT_RW
    assert prefs._mount_mode("-mount") == MOUNT_RW
    assert prefs._mount_mode("rw") == MOUNT_RW


# -- never launch from a mounted volume -----------------------------------------
def test_open_disks_refuses_an_app_from_a_mounted_volume(tmp_path):
    img = make_image(tmp_path)
    mounted = {img.resolve()}
    with pytest.raises(ValueError, match="won't launch.*mounted volume"):
        open_disks([str(img)], mounted=mounted)

    # the same image, not mounted: launches fine
    apps, _ = open_disks([str(img)], mounted=set())
    assert len(apps) == 1
    assert apps[0].name == "TestApp"


def test_cli_refuses_to_launch_from_a_mounted_volume(tmp_path):
    img = make_image(tmp_path)
    # --app forces launch mode (browse=False), so the app on the mounted
    # image is refused instead of being shown in the Filer.
    status = demo.main([str(img), "--app", "TestApp", "--mount-ro", str(img)])
    assert status == 2


# -- mounting through a Display -------------------------------------------------
def test_a_read_only_mount_is_locked(harness, tmp_path):
    img = make_image(tmp_path)
    h = harness(mounts=[(str(img), MOUNT_RO)])
    try:
        vols = h.d.system.files.volumes
        assert any(v.name == "Apps" for v in vols)
        vol = next(v for v in vols if v.name == "Apps")
        assert vol.locked
    finally:
        h.d.shutdown(quit_app=False)
        h.d.join()


def test_a_read_write_mount_is_not_locked(harness, tmp_path):
    img = make_image(tmp_path)
    h = harness(mounts=[(str(img), MOUNT_RW)])
    try:
        vol = next(v for v in h.d.system.files.volumes
                   if v.name == "Apps")
        assert not vol.locked
    finally:
        h.d.shutdown(quit_app=False)
        h.d.join()


def test_a_read_only_mount_rejects_guest_writes(harness, tmp_path):
    img = make_image(tmp_path)
    h = harness(mounts=[(str(img), MOUNT_RO)])
    try:
        vol = next(v for v in h.d.system.files.volumes
                   if v.name == "Apps")
        from macrt.toolbox import files as fm
        mgr = fm.FileManager(h.d.system.files, None, vol.root)
        with pytest.raises(fm.FileError) as e:
            mgr.create(vol.vref, fm.ROOT, "NewFile")
        assert e.value.code in (fm.vLckdErr, fm.wPrErr)
    finally:
        h.d.shutdown(quit_app=False)
        h.d.join()


# -- demo CLI mount flags -------------------------------------------------------
def test_mount_args_parse(tmp_path):
    img = make_image(tmp_path)
    args = demo.parse_args(["--mount", str(img), "--mount-ro", str(img), "--mount-rw", str(img)])
    assert args.mount == [str(img)]
    assert args.mount_ro == [str(img)]
    assert args.mount_rw == [str(img)]
