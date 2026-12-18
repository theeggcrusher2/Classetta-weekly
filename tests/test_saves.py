"""Content-addressed saves (macrt.saves): identity by archive bytes, the
on-disk round trip, no-overwrite imports, preference resets, and restoring
plus harvesting against a live machine's volumes."""

import json
import shutil

import pytest

from macrt import demo, saves, survey
from macrt.macfile import HostFolder
from macrt.saves import SaveFile, SaveStore
from macrt.toolbox import files as fm
from macrt.toolbox.files import FileManager
from macrt.toolbox.system import System


def archive(tmp_path, name="Game.bin", data=b"abc"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def snapshot(path="Game/Pilots/Rick Hardslab", data=b"\x01\x02\x03", rsrc=b"\x04\x05\x06\x07"):
    return SaveFile(path, data, rsrc, b"PIL ", b"EVO!", 0x4000, 123, 456)


def tree_bytes(root):
    root = saves.Path(root)
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


# -- identity and the manifest -------------------------------------------------
def test_identity_survives_moves_renames_and_copies_but_not_updates(tmp_path):
    data_dir = tmp_path / "data"
    original = archive(tmp_path, "Original.sit")
    root = saves.prepare_store(original, data_dir)
    assert root.name == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    saves.persist_save_file(root, snapshot("Game/Pilot"))

    renamed = tmp_path / "Renamed.sit"
    original.rename(renamed)
    assert saves.prepare_store(renamed, data_dir) == root
    moved = tmp_path / "Moved"
    moved.mkdir()
    there = moved / "Renamed.sit"
    renamed.rename(there)
    assert saves.prepare_store(there, data_dir) == root
    copy = tmp_path / "Copy.sit"
    shutil.copy(there, copy)
    assert saves.prepare_store(copy, data_dir) == root
    assert saves.load_saved_files(root) == [snapshot("Game/Pilot")]

    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["display_name"] == "Copy.sit"
    assert len(manifest["source_paths"]) == 4
    assert manifest["version"] == 1 and manifest["sha256"] == root.name

    copy.write_bytes(b"updated")
    updated = saves.prepare_store(copy, data_dir)
    assert updated != root
    assert saves.load_saved_files(updated) == []


def test_an_unknown_manifest_version_is_not_overwritten(tmp_path):
    arc = archive(tmp_path)
    root = saves.prepare_store(arc, tmp_path / "data")
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["version"] = 2
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    before = (root / "manifest.json").read_bytes()
    with pytest.raises(ValueError, match="unsupported"):
        saves.prepare_store(arc, tmp_path / "data")
    assert (root / "manifest.json").read_bytes() == before


def test_the_data_dir_is_absolute_env_or_xdg_or_home(tmp_path, monkeypatch):
    monkeypatch.setenv("MACRT_DATA_HOME", str(tmp_path / "mine"))
    assert saves.application_data_dir() == tmp_path / "mine"
    monkeypatch.delenv("MACRT_DATA_HOME")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert saves.application_data_dir() == tmp_path / "xdg" / "macrt"
    monkeypatch.setenv("XDG_DATA_HOME", "relative")          # not absolute: ignored
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert saves.application_data_dir() == tmp_path / "home" / ".local" / "share" / "macrt"


# -- the on-disk round trip ------------------------------------------------------
def test_a_save_round_trips_both_forks_and_metadata(tmp_path):
    root = tmp_path / "store"
    original = snapshot("EV Override 1.0.1/Pilots/Rick:Hard%slab")
    saves.persist_save_file(root, original)
    assert saves.load_saved_files(root) == [original]
    assert saves.strict_saved_files(root) == [original]


def test_guest_names_cannot_collide_with_the_manifest(tmp_path):
    root = tmp_path / "store"
    root.mkdir()
    (root / "manifest.json").write_text('{"version": 1}\n')
    for name in ("manifest.json", "manifest.json. ", "viewport.json"):
        saves.persist_save_file(root, snapshot(name))
    loaded = saves.load_saved_files(root)
    assert [s.path for s in loaded] == ["manifest.json", "manifest.json. ", "viewport.json"]
    assert json.loads((root / "manifest.json").read_text())["version"] == 1


def test_components_are_percent_encoded(tmp_path):
    assert saves._encode_component("Pilots") == "Pilots"
    assert saves._encode_component("EV:Override%") == "EV%3AOverride%25"
    assert saves._encode_component(".") == "%2E"
    assert saves._encode_component("..") == "%2E%2E"


def test_the_user_save_filter_skips_system_support_files():
    assert saves.is_user_save_path("Macintosh HD/Pilots/Rick Hardslab")
    assert saves.is_user_save_path("Macintosh HD/System Folder/Preferences/EV License")
    assert saves.is_user_save_path("Pilots/Rick")
    assert not saves.is_user_save_path("")
    assert not saves.is_user_save_path("Macintosh HD/Temporary Items/scratch")
    assert not saves.is_user_save_path("Macintosh HD/Trash/Old Pilot")
    assert not saves.is_user_save_path("Macintosh HD/Desktop DB")
    assert not saves.is_user_save_path("Macintosh HD/Desktop DF")
    assert not saves.is_user_save_path("Macintosh HD/TheVolume")
    assert not saves.is_user_save_path("Macintosh HD/__rsrc__/Pilots/Rick")
    assert not saves.is_user_save_path("Macintosh HD/System Folder/System")


# -- imports ---------------------------------------------------------------------
def test_import_copies_saves_and_never_touches_the_source(tmp_path):
    data_dir = tmp_path / "data"
    arc = archive(tmp_path, data=b"one")
    source = saves.prepare_store(arc, data_dir)
    saves.persist_save_file(source, snapshot("Game/Pilot"))
    before = tree_bytes(source)

    other = archive(tmp_path, "Other.bin", b"two")
    root = saves.prepare_store(other, data_dir, import_from=source)
    assert saves.load_saved_files(root) == [snapshot("Game/Pilot")]
    assert tree_bytes(source) == before                       # source only read
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["imports"] == [{"source": str(source.resolve()),
                                     "sha256": source.name}]


def test_import_refuses_conflicts_before_writing_anything(tmp_path):
    data_dir = tmp_path / "data"
    arc = archive(tmp_path, data=b"one")
    root = saves.prepare_store(arc, data_dir)
    saves.persist_save_file(root, snapshot("Game/Pilot", data=b"mine"))
    before = tree_bytes(root)
    manifest_before = (root / "manifest.json").read_bytes()

    source = tmp_path / "recovery"
    clash = snapshot("game/pilot", data=b"theirs")            # same guest path, any case
    saves.persist_save_file(source, clash)
    saves.persist_save_file(source, snapshot("Game/Other Pilot"))
    with pytest.raises(FileExistsError, match="conflict"):
        saves.prepare_store(arc, data_dir, import_from=source)
    assert tree_bytes(root) == before
    assert (root / "manifest.json").read_bytes() == manifest_before
    assert saves.load_saved_files(root) == [snapshot("Game/Pilot", data=b"mine")]
    assert len(saves.load_saved_files(source)) == 2           # source intact


def test_importing_a_store_into_itself_is_refused(tmp_path):
    arc = archive(tmp_path)
    root = saves.prepare_store(arc, tmp_path / "data")
    with pytest.raises(ValueError, match="into itself"):
        saves.prepare_store(arc, tmp_path / "data", import_from=root)


def test_a_failed_import_publishes_no_partial_store(tmp_path):
    arc = archive(tmp_path)
    source = tmp_path / "broken"
    saves.persist_save_file(source, snapshot("Game/Pilot"))
    broken = saves.save_dir_for_path(source, "Game/Pilot") / "Broken"
    broken.mkdir(parents=True)
    (broken / "metadata.json").write_bytes(b"not json")
    target_root = saves.root_for_archive(arc, tmp_path / "data")
    with pytest.raises(ValueError):
        saves.prepare_store(arc, tmp_path / "data", import_from=source)
    assert not target_root.exists()


def test_a_legacy_store_without_a_manifest_imports_with_no_sha(tmp_path):
    arc = archive(tmp_path)
    source = tmp_path / "legacy"
    saves.persist_save_file(source, snapshot("Game/Pilot"))
    saves.persist_save_file(source, snapshot("manifest.json"))
    root = saves.prepare_store(arc, tmp_path / "data", import_from=source)
    assert len(saves.load_saved_files(root)) == 2
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["imports"][0]["sha256"] is None


# -- resetting preferences ---------------------------------------------------------
def test_reset_preferences_removes_only_the_preferences(tmp_path):
    arc = archive(tmp_path)
    root = saves.prepare_store(arc, tmp_path / "data")
    prefs = snapshot("Macintosh HD/System Folder/Preferences/Game Prefs")
    pilot = snapshot("Macintosh HD/Pilots/Rick")
    saves.persist_save_file(root, prefs)
    saves.persist_save_file(root, pilot)
    removed, where = saves.reset_preferences(arc, tmp_path / "data")
    assert (removed, where) == (1, root)
    assert saves.load_saved_files(root) == [pilot]
    removed, _ = saves.reset_preferences(arc, tmp_path / "data")
    assert removed == 0


# -- against a live machine ------------------------------------------------------------
def put(files, dirid, name, data, rsrc=b""):
    """Make (or find) a file in a directory and write both forks."""
    try:
        files.lookup_file(0, dirid, name)
    except fm.FileError:
        files.create(0, dirid, name)
    for is_rsrc, fork in ((False, data), (True, rsrc)):
        path = files.open(0, dirid, name, is_rsrc, fm.fsRdWrPerm)
        try:
            files.write(path.refnum, fork, fm.fsFromStart, 0)
            files.set_eof(path.refnum, len(fork))
        finally:
            files.close(path.refnum)


def boot_files():
    s = System()
    return s, FileManager(s.files, None, s.files.boot.root)


def test_restore_then_sync_only_what_changed(qapp, tmp_path):
    s, files = boot_files()
    fs = s.files
    put(files, fm.ROOT, "ArchiveDoc", b"original")            # the archive's own file

    root = tmp_path / "store"
    pilot = SaveFile("Macintosh HD/Game/Pilot", b"pilot-data", b"pilot-rsrc",
                     b"PIL ", b"EVO!", 0x4000, 123, 456)
    saved_doc = SaveFile("Macintosh HD/SavedDoc", b"saved", b"saved-rsrc",
                         b"TEXT", b"ttxt", 0, 111, 222)
    saves.persist_save_file(root, pilot)
    saves.persist_save_file(root, saved_doc)

    store = SaveStore(root)
    assert store.restore(fs) == 2
    node = files.lookup_file(0, 0, "Macintosh HD:SavedDoc")
    assert [bytes(f) for f in node.forks()] == [b"saved", b"saved-rsrc"]
    assert (node.type, node.creator, node.crdate, node.mddate) == (b"TEXT", b"ttxt", 111, 222)
    assert [bytes(f) for f in files.lookup_file(0, 0, ":Game:Pilot").forks()] == \
        [b"pilot-data", b"pilot-rsrc"]

    store.sync(fs)                                            # nothing moved
    assert sorted(s.path for s in saves.load_saved_files(root)) == \
        ["Macintosh HD/Game/Pilot", "Macintosh HD/SavedDoc"]  # ArchiveDoc not kept

    put(files, fm.ROOT, "ArchiveDoc", b"changed!")            # archive file, modified
    put(files, fm.ROOT, "SavedDoc", b"saved-more")            # restored save, modified
    put(files, fm.ROOT, "NewDoc", b"brand new", b"new-rsrc")  # a new file
    game = fs.boot.root.child("Game")
    files.delete(0, game.cnid, "Pilot")                       # a persisted save, deleted
    store.sync(fs)

    loaded = {s.path: s for s in saves.load_saved_files(root)}
    assert sorted(loaded) == ["Macintosh HD/ArchiveDoc", "Macintosh HD/NewDoc",
                              "Macintosh HD/SavedDoc"]
    assert loaded["Macintosh HD/ArchiveDoc"].data == b"changed!"
    assert loaded["Macintosh HD/SavedDoc"].data == b"saved-more"
    assert loaded["Macintosh HD/NewDoc"].rsrc == b"new-rsrc"

    before = tree_bytes(root)
    store.sync(fs)                                            # and again: nothing new
    assert tree_bytes(root) == before


def test_a_host_folder_volume_is_written_through_not_harvested(qapp, tmp_path):
    host = tmp_path / "shared"
    host.mkdir()
    s = System()
    fs = s.files
    files = FileManager(fs, None, fs.dir_for(HostFolder(host)))
    put(files, fm.ROOT, "Doc", b"on the host")
    root = tmp_path / "store"
    store = SaveStore(root)
    store.restore(fs)                     # baselines the boot volume, printer file and all
    store.sync(fs)
    assert saves.load_saved_files(root) == []
    assert (host / "Doc").read_bytes() == b"on the host"      # write-through, as before


def test_a_save_whose_volume_never_mounted_is_not_deleted(qapp, tmp_path):
    s, files = boot_files()
    root = tmp_path / "store"
    ghost = SaveFile("Ghost Disk/Pilot", b"boo")
    saves.persist_save_file(root, ghost)
    store = SaveStore(root)
    assert store.restore(s.files) == 1                        # counted, not imported
    put(files, fm.ROOT, "Doc", b"x")
    store.sync(s.files)
    assert ghost in saves.load_saved_files(root)


# -- the demo's no-launch modes ------------------------------------------------------
@pytest.fixture
def data_home(tmp_path, monkeypatch):
    home = tmp_path / "data-home"
    monkeypatch.setenv("MACRT_DATA_HOME", str(home))
    return home


def test_save_dir_prints_the_folder_without_launching(tmp_path, data_home, capsys):
    arc = archive(tmp_path)
    assert demo.main([str(arc), "--save-dir"]) == 0
    printed = capsys.readouterr().out.strip()
    root = saves.root_for_archive(arc, data_home)
    assert printed == str(root)
    assert (root / "manifest.json").exists()


def test_save_dir_needs_a_file(tmp_path, data_home, capsys):
    folder = tmp_path / "Icons"
    folder.mkdir()
    assert demo.main([str(folder), "--save-dir"]) == 2
    assert demo.main(["--save-dir"]) == 2
    assert "need" in capsys.readouterr().err


def test_import_saves_flag(tmp_path, data_home, capsys):
    arc = archive(tmp_path)
    source = tmp_path / "recovery"
    saves.persist_save_file(source, snapshot())
    assert demo.main([str(arc), "--import-saves", str(source)]) == 0
    root = saves.Path(capsys.readouterr().out.strip())
    assert saves.load_saved_files(root) == [snapshot()]
    # ...and a second import of the same saves refuses, leaving them be.
    assert demo.main([str(arc), "--import-saves", str(source)]) == 2
    assert saves.load_saved_files(root) == [snapshot()]


def test_reset_preferences_flag(tmp_path, data_home, capsys):
    arc = archive(tmp_path)
    root = saves.prepare_store(arc, data_home)
    saves.persist_save_file(root, snapshot("Macintosh HD/System Folder/Preferences/P"))
    saves.persist_save_file(root, snapshot("Macintosh HD/Pilots/Rick"))
    assert demo.main([str(arc), "--reset-preferences"]) == 0
    assert "Removed 1" in capsys.readouterr().out
    assert [s.path for s in saves.load_saved_files(root)] == ["Macintosh HD/Pilots/Rick"]


def test_the_save_modes_are_mutually_exclusive(tmp_path):
    arc = archive(tmp_path)
    with pytest.raises(SystemExit):
        demo.parse_args([str(arc), "--save-dir", "--reset-preferences"])


# -- survey plumbing -------------------------------------------------------------------
def test_a_survey_run_can_opt_into_saves(tmp_path):
    entry, = survey.check_runs(
        [{"file": "x.bin", "saves": True}], tmp_path)
    assert "--saves" in survey.one_argv(entry, tmp_path / "out")
    args = survey.parse_args(["one", "x.bin", "--out", "o", "--saves"])
    assert args.saves is True
    assert survey.parse_args(["one", "x.bin", "--out", "o"]).saves is False
    with pytest.raises(ValueError, match="saves is true or false"):
        survey.check_runs([{"file": "x.bin", "saves": "yes"}], tmp_path)


# -- through a Display -------------------------------------------------------------------
def test_a_display_restores_at_launch_and_harvests_at_shutdown(harness, tmp_path):
    arc = archive(tmp_path, data=b"display-game")
    root = saves.prepare_store(arc, tmp_path / "data")
    pilot = SaveFile("Macintosh HD/Pilot", b"restored-pilot", ftype=b"PIL ", creator=b"EVO!")
    saves.persist_save_file(root, pilot)

    h = harness(save_root=str(root))
    fs = h.d.system.files
    files = FileManager(fs, None, fs.boot.root)
    node = files.lookup_file(0, 0, "Pilot")
    assert bytes(node.forks()[0]) == b"restored-pilot"        # restored before launch

    put(files, fm.ROOT, "Diary", b"dear diary")               # what the run made
    h.d.flush_saves()
    loaded = {s.path: s for s in saves.load_saved_files(root)}
    assert loaded["Macintosh HD/Diary"].data == b"dear diary"
    assert loaded["Macintosh HD/Pilot"].data == b"restored-pilot"
