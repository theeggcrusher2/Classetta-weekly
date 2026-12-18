"""Content-addressed saves: what an application saves, kept between runs.

A title's saves live in macrt's data folder under ``saves/<sha256>``, the
full SHA-256 of the archive file (the application, or the disk image it runs
from) — like systemless's desktop save store, reworked for macrt's volumes.
Identity follows the bytes: renaming, moving or copying the archive finds
the same saves; updating it finds none (import the old store explicitly).
Each saved file keeps both forks and its Finder metadata:

    saves/<sha256>/manifest.json
    saves/<sha256>/<guest path components>/metadata.json
                                       .../data.fork
                                       .../resource.fork

A guest path is the volume name and the folders below it, joined with "/"
(a name holding "/" can't be told from a separator, and such a save is
skipped on restore).  Only files the user changed are kept: at launch the
volumes' fingerprints are taken before the saves are restored over them,
and at shutdown only files whose fingerprint moved — or that are new, or
persisted saves now deleted — are written or removed.

``--save-dir`` prints a title's folder without launching, ``--import-saves``
copies another store's saves in without overwriting any, and
``--reset-preferences`` deletes the saved System Folder Preferences.  The
reference implementation is systemless's ``desktop_save_store.rs``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .macfile import OnDisk
from .toolbox.files import Dir, File, HostStore, FileSystem, name_key

METADATA_FILE = "metadata.json"
MANIFEST_FILE = "manifest.json"
DATA_FORK_FILE = "data.fork"
RESOURCE_FORK_FILE = "resource.fork"
_STORE_VERSION = 1
_RESERVED_ROOT = ("manifest.json", "viewport.json")


@dataclass
class SaveFile:
    """One saved file: its guest path ("Volume/Folder/File"), both forks,
    and the Finder record the metadata sidecar keeps."""

    path: str
    data: bytes = b""
    rsrc: bytes = b""
    ftype: bytes = b"\0" * 4
    creator: bytes = b"\0" * 4
    flags: int = 0
    crdate: int = 0
    mddate: int = 0


# ---------------------------------------------------------------------------
# Where the store is
# ---------------------------------------------------------------------------
def application_data_dir() -> Path:
    """macrt's per-user data folder: $MACRT_DATA_HOME, else
    $XDG_DATA_HOME/macrt, else ~/.local/share/macrt.  An absolute override
    only: a relative one would key saves to wherever macrt was run from."""
    for env in ("MACRT_DATA_HOME", "XDG_DATA_HOME"):
        value = os.environ.get(env)
        if value and Path(value).is_absolute():
            return Path(value) if env == "MACRT_DATA_HOME" else Path(value) / "macrt"
    home = os.environ.get("HOME")
    if home and Path(home).is_absolute():
        return Path(home) / ".local" / "share" / "macrt"
    raise OSError("per-user application-data directory is unavailable "
                  "(no absolute MACRT_DATA_HOME, XDG_DATA_HOME or HOME)")


def archive_digest(archive_path: str | Path) -> str:
    """The full SHA-256 of an archive file's bytes."""
    hash_ = hashlib.sha256()
    with open(archive_path, "rb") as f:
        for block in iter(lambda: f.read(64 * 1024), b""):
            hash_.update(block)
    return hash_.hexdigest()


def root_for_archive(archive_path: str | Path, data_dir: str | Path | None = None) -> Path:
    """The save folder a title's archive bytes belong to (not created)."""
    base = Path(data_dir) if data_dir is not None else application_data_dir()
    return base / "saves" / archive_digest(archive_path)


@contextmanager
def _locked(stores: Path):
    """prepare_store under a lock file, so two launches can't migrate or
    import into the same store at once (fcntl where there is one)."""
    lock_path = stores / ".migration.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o666)
    try:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX)
    except (ImportError, OSError):
        pass                                    # no locking here; carry on
    try:
        yield
    finally:
        try:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
        except (ImportError, OSError):
            pass
        os.close(fd)


# ---------------------------------------------------------------------------
# The manifest
# ---------------------------------------------------------------------------
def _read_manifest(root: Path) -> dict:
    try:
        manifest = json.loads((root / MANIFEST_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{root / MANIFEST_FILE}: {e}") from None
    if not isinstance(manifest, dict) or manifest.get("version") != _STORE_VERSION:
        raise ValueError(f"{root / MANIFEST_FILE}: unsupported save-store manifest version")
    sha = manifest.get("sha256")
    if not isinstance(sha, str) or len(sha) != 64 or \
            any(c not in "0123456789abcdef" for c in sha):
        raise ValueError(f"{root / MANIFEST_FILE}: manifest sha256 is not a SHA-256")
    for key in ("display_name", "source_paths", "imports"):
        if key not in manifest:
            raise ValueError(f"{root / MANIFEST_FILE}: manifest has no {key!r}")
    return manifest


def _manifest_bytes(manifest: dict) -> bytes:
    return (json.dumps(manifest, indent=2) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# Guest paths, and where they sit on the host
# ---------------------------------------------------------------------------
def is_user_save_path(path: str) -> bool:
    """Whether a guest path ("Volume/Folder/File") is a file worth keeping:
    not the Temporary Items or Trash, not the System file the runner
    publishes, not the desktop database.  System Folder Preferences are
    kept (games quit after their first-run panel and only go on once they
    find them).  The volume's own name is skipped for the folder checks."""
    parts = [p for p in path.strip("/").split("/")]
    if not parts or parts == [""]:
        return False
    lowered = [p.lower() for p in parts]
    for cand in (lowered, lowered[1:]):
        joined = "/".join(cand)
        if joined.startswith(("__rsrc__/", "temporary items/", "trash/",
                              "system folder/temporary items/")):
            return False
        if joined == "system folder/system":
            return False
    return lowered[-1] not in ("desktop db", "desktop df", "thevolume")


def _percent_all(text: str) -> str:
    return "".join(f"%{byte:02X}" for byte in text.encode("utf-8"))


def _encode_component(component: str) -> str:
    if component in (".", ".."):
        return _percent_all(component)
    out = []
    for byte in component.encode("utf-8"):
        ch = chr(byte)
        if ch.isascii() and (ch.isalnum() or ch in " .-_"):
            out.append(ch)
        else:
            out.append(f"%{byte:02X}")
    return "".join(out) or "%00"


def save_dir_for_path(root: Path, guest_path: str) -> Path:
    """The host folder a guest path's save sits in, under root.  A first
    component spelling the store's own files (manifest.json) is escaped
    whole, so a guest file of that name can't alias the manifest."""
    parts = [p for p in guest_path.strip("/").split("/") if p]
    dir_ = Path(root)
    for i, part in enumerate(parts):
        stripped = part.rstrip(". ").lower()
        if i == 0 and stripped in _RESERVED_ROOT:
            dir_ = dir_ / _percent_all(part)
        else:
            dir_ = dir_ / _encode_component(part)
    return dir_ if parts else dir_ / "%00"


def _prune_empty_dirs(root: Path, dir_: Path) -> None:
    dir_ = Path(dir_)
    while dir_ != root:
        try:
            dir_.rmdir()
        except OSError:
            break
        dir_ = dir_.parent


# ---------------------------------------------------------------------------
# One save file on disk
# ---------------------------------------------------------------------------
def persist_save_file(root: Path, save: SaveFile) -> None:
    dir_ = save_dir_for_path(root, save.path)
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / DATA_FORK_FILE).write_bytes(save.data)
    (dir_ / RESOURCE_FORK_FILE).write_bytes(save.rsrc)
    metadata = {
        "version": _STORE_VERSION,
        "path": save.path,
        "file_type": save.ftype.decode("latin-1"),
        "creator": save.creator.decode("latin-1"),
        "finder_flags": save.flags,
        "created_date": save.crdate,
        "modified_date": save.mddate,
    }
    (dir_ / METADATA_FILE).write_text(json.dumps(metadata, indent=2) + "\n",
                                      encoding="utf-8")


def delete_save_file(root: Path, guest_path: str) -> None:
    dir_ = save_dir_for_path(root, guest_path)
    shutil.rmtree(dir_, ignore_errors=True)
    _prune_empty_dirs(Path(root), dir_.parent)


def _read_saved_file(metadata_path: Path) -> SaveFile:
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{metadata_path}: {e}") from None
    if not isinstance(metadata, dict) or metadata.get("version") != _STORE_VERSION:
        raise ValueError(f"{metadata_path}: unsupported save metadata version "
                         f"{metadata.get('version') if isinstance(metadata, dict) else '?'}")
    path = metadata.get("path")
    if not isinstance(path, str) or not is_user_save_path(path):
        raise ValueError(f"{metadata_path}: stored path is not a user save path")
    ftype = str(metadata.get("file_type", "")).encode("latin-1", "replace")[:4].ljust(4, b"\0")
    creator = str(metadata.get("creator", "")).encode("latin-1", "replace")[:4].ljust(4, b"\0")

    def fork(name):
        p = metadata_path.parent / name
        return p.read_bytes() if p.exists() else b""

    def number(key):
        value = metadata.get(key, 0)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    return SaveFile(path, fork(DATA_FORK_FILE), fork(RESOURCE_FORK_FILE), ftype, creator,
                    number("finder_flags") & 0xFFFF, number("created_date"),
                    number("modified_date"))


def _metadata_files(root: Path) -> list[Path]:
    out = []
    for dirpath, _dirs, names in os.walk(root):
        if METADATA_FILE in names:
            out.append(Path(dirpath) / METADATA_FILE)
    return sorted(out)


def strict_saved_files(root: Path) -> list[SaveFile]:
    """Every save under root, any unreadable one an error (an import must
    not silently drop half of what it was handed)."""
    if not Path(root).exists():
        return []
    return [_read_saved_file(p) for p in _metadata_files(Path(root))]


def load_saved_files(root: Path) -> list[SaveFile]:
    """Every save under root that can be read; the rest are noted on
    stderr and skipped, so one damaged save doesn't lose the others."""
    out = []
    for p in _metadata_files(Path(root)) if Path(root).exists() else []:
        try:
            out.append(_read_saved_file(p))
        except (OSError, ValueError) as e:
            print(f"macrt: skipping unreadable save {p}: {e}", file=sys.stderr)
    out.sort(key=lambda s: s.path.lower())
    return out


# ---------------------------------------------------------------------------
# Preparing a store: create it, check it, import into it
# ---------------------------------------------------------------------------
def _check_import(root: Path, existed: bool, incoming: list[SaveFile]) -> None:
    """No-overwrite, checked whole before anything is written: a guest
    path (any case) already saved, or a destination folder already there,
    refuses the import."""
    names = set()
    if existed:
        for save in strict_saved_files(root):
            names.add(save.path.lower())
    for save in incoming:
        if save.path.lower() in names:
            raise FileExistsError(f"save import conflict: {save.path}")
        names.add(save.path.lower())
        if existed and save_dir_for_path(root, save.path).exists():
            raise FileExistsError(f"save import destination already exists: {save.path}")


def prepare_store(archive_path: str | Path, data_dir: str | Path | None = None,
                  import_from: str | Path | None = None) -> Path:
    """The store for archive_path's bytes, made if needed and its manifest
    brought up to date (display name, this source path); returns its root.

    With import_from, the saves under that folder are copied in first:
    any guest path already saved there (or whose destination folder is
    taken) is a FileExistsError and nothing is written.  The source is
    only ever read.  A new store is built in a staging folder and renamed
    into place, so an interrupted import can't leave a partial store that
    looks authoritative; into an existing store the new folders are
    published one by one and rolled back on error."""
    archive_path = Path(archive_path)
    digest = archive_digest(archive_path)
    base = Path(data_dir) if data_dir is not None else application_data_dir()
    stores = base / "saves"
    stores.mkdir(parents=True, exist_ok=True)
    with _locked(stores):
        return _prepare_locked(archive_path, digest, stores, import_from)


def _prepare_locked(archive_path: Path, digest: str, stores: Path,
                    import_from: str | Path | None) -> Path:
    root = stores / digest
    has_manifest = (root / MANIFEST_FILE).is_file()
    if has_manifest:
        manifest = _read_manifest(root)
        if manifest["sha256"] != digest:
            raise ValueError("save-store identity does not match archive")
    elif root.exists() and any(root.iterdir()):
        raise ValueError(f"{root}: a save folder with no manifest.json")
    else:
        manifest = {"version": _STORE_VERSION, "sha256": digest, "display_name": "",
                    "source_paths": [], "imports": []}
    existed = has_manifest
    manifest["display_name"] = archive_path.name
    source_path = str(archive_path.resolve())
    if source_path not in manifest["source_paths"]:
        manifest["source_paths"].append(source_path)

    incoming: list[SaveFile] = []
    if import_from is not None:
        source = Path(import_from)
        if existed and source.resolve() == root.resolve():
            raise ValueError("cannot import a save store into itself")
        incoming = strict_saved_files(source)
        _check_import(root, existed, incoming)
        source_sha = None
        if (source / MANIFEST_FILE).is_file():
            source_sha = _read_manifest(source)["sha256"]
        manifest["imports"].append({"source": str(source.resolve()), "sha256": source_sha})

    staging = stores / f".staging-{os.getpid()}-{time.time_ns()}"
    staging.mkdir()
    try:
        if existed:
            _publish_import(root, staging, manifest, incoming)
        else:
            for save in incoming:
                persist_save_file(staging, save)
            (staging / MANIFEST_FILE).write_bytes(_manifest_bytes(manifest))
            if root.exists():
                root.rmdir()                # an empty folder left behind
            os.rename(staging, root)
        return root
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _publish_import(root: Path, staging: Path, manifest: dict,
                    incoming: list[SaveFile]) -> None:
    """Stage the incoming saves and the manifest, then publish each save's
    folder into the live store (rolling back if one can't), and last the
    manifest over the old one."""
    for i, save in enumerate(incoming):
        persist_save_file(staging / str(i), save)
    (staging / MANIFEST_FILE).write_bytes(_manifest_bytes(manifest))
    published: list[Path] = []
    try:
        for i, save in enumerate(incoming):
            source_dir = save_dir_for_path(staging / str(i), save.path)
            target = save_dir_for_path(root, save.path)
            if target.exists():
                raise FileExistsError(f"save import destination already exists: {save.path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(source_dir, target)
            published.append(target)
        os.replace(staging / MANIFEST_FILE, root / MANIFEST_FILE)
    except BaseException:
        for target in reversed(published):
            shutil.rmtree(target, ignore_errors=True)
            _prune_empty_dirs(root, target.parent)
        raise


def locate(archive_path: str | Path, data_dir: str | Path | None = None,
           import_from: str | Path | None = None) -> Path:
    """prepare_store under its other name: find (and ready) the store
    without launching anything."""
    return prepare_store(archive_path, data_dir, import_from)


def reset_preferences(archive_path: str | Path,
                      data_dir: str | Path | None = None) -> tuple[int, Path]:
    """Delete the title's saved System Folder Preferences (the store is
    readied first, so a later launch can't reintroduce them): how many
    Preferences folders went, and the store's root."""
    root = prepare_store(archive_path, data_dir)
    removed = 0
    if root.is_dir():
        for volume_dir in root.iterdir():
            if not volume_dir.is_dir():
                continue
            for system_dir in volume_dir.iterdir():
                if not system_dir.is_dir() or system_dir.name.lower() != "system folder":
                    continue
                for prefs in system_dir.iterdir():
                    if prefs.is_dir() and prefs.name.lower() == "preferences":
                        shutil.rmtree(prefs)
                        removed += 1
    return removed, root


# ---------------------------------------------------------------------------
# Fingerprints: telling a changed file from an untouched archive file
# ---------------------------------------------------------------------------
# (data length, resource length, data SHA-256 or None, resource SHA-256 or
# None, type, creator, flags, modified date).  A hash is None when the
# forks weren't read to get it — a lazily mapped disk file nobody opened —
# and None matches anything: the lengths and date still have to agree.
def _hash(data) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def _fingerprint(node: File) -> tuple:
    data_len, rsrc_len = node.sizes()
    data_hash = rsrc_hash = None
    if node._forks is not None or not isinstance(node.ref, OnDisk):
        data, rsrc = node.forks()
        data_hash, rsrc_hash = _hash(data), _hash(rsrc)
    return (data_len, rsrc_len, data_hash, rsrc_hash,
            node.type, node.creator, node.flags, node.mddate)


def _save_fingerprint(save: SaveFile) -> tuple:
    return (len(save.data), len(save.rsrc), _hash(save.data), _hash(save.rsrc),
            save.ftype, save.creator, save.flags, save.mddate)


def _fp_equal(a: tuple, b: tuple) -> bool:
    return (a[0] == b[0] and a[1] == b[1] and a[4:] == b[4:]
            and (a[2] is None or b[2] is None or a[2] == b[2])
            and (a[3] is None or b[3] is None or a[3] == b[3]))


def _guest_path(node) -> str:
    """node's path from its volume's root: "Volume/Folder/File".  The
    volume's root directory has no parent (directory 1, which names it,
    is only a catalog fiction), so climb to the topmost ancestor and
    take its name as the volume's."""
    parts = []
    while node is not None:
        if node.name:
            parts.append(node.name)
        node = node.parent
    return "/".join(reversed(parts))


def _walk(fs: FileSystem) -> tuple[dict[str, tuple[File, tuple]], set[str]]:
    """Every keepable file on the mounted volumes except host folders
    (those are written through to the host already) and CD-ROMs (nothing
    can change on them): guest path -> (node, fingerprint), and the
    volumes walked, by lower-cased name."""
    out: dict[str, tuple[File, tuple]] = {}
    walked: set[str] = set()
    for vol in fs.volumes:
        if isinstance(vol.store, HostStore) or vol.cdrom:
            continue
        walked.add(name_key(vol.name))
        for node in vol.catalog():
            if node.is_dir or not isinstance(node, File):
                continue
            path = _guest_path(node)
            if is_user_save_path(path):
                out[path] = (node, _fingerprint(node))
    return out, walked


def _snapshot(node: File, path: str) -> SaveFile:
    data, rsrc = node.forks()
    return SaveFile(path, bytes(data), bytes(rsrc), node.type, node.creator,
                    node.flags, node.crdate, node.mddate)


# ---------------------------------------------------------------------------
# Restoring at launch, harvesting at shutdown
# ---------------------------------------------------------------------------
class SaveStore:
    """One title's saves, live against a running machine's volumes.

    restore(fs) fingerprints the volumes as they came (the archive's own
    files), then puts the saved files over them.  sync(fs) writes back
    only what moved since: a new file, a changed one, a persisted save
    now deleted.  Both take the file system's lock."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.persisted: set[str] = set()
        self.last: dict[str, tuple] = {}
        self.archive: dict[str, tuple] = {}

    def restore(self, fs: FileSystem) -> int:
        """Fingerprint the volumes, then import the saved files into them.
        How many files were restored."""
        with fs.lock:
            self.archive = {p: fp for p, (_n, fp) in _walk(fs)[0].items()}
            saves = load_saved_files(self.root)
            for save in saves:
                self._import(fs, save)
            self.persisted = {s.path for s in saves}
            self.last = {s.path: _save_fingerprint(s) for s in saves}
            return len(saves)

    def _import(self, fs: FileSystem, save: SaveFile) -> bool:
        parts = save.path.strip("/").split("/")
        if len(parts) < 2 or any(not p for p in parts):
            print(f"macrt: save {save.path!r} isn't a volume path; skipped",
                  file=sys.stderr)
            return False
        vol = next((v for v in fs.volumes if name_key(v.name) == name_key(parts[0])), None)
        if vol is None:
            return False                    # its volume isn't mounted (yet)
        d = vol.root
        for part in parts[1:-1]:
            child = d.child(part)
            if child is None:
                child = fs.make_dir(d, part)
            if not isinstance(child, Dir):
                print(f"macrt: save {save.path!r}: {part!r} isn't a folder; skipped",
                      file=sys.stderr)
                return False
            d = child
        node = d.child(parts[-1])
        if node is not None and node.is_dir:
            print(f"macrt: save {save.path!r}: a folder is in its place; skipped",
                  file=sys.stderr)
            return False
        if node is None:
            node = fs.make_file(d, parts[-1], save.ftype, save.creator)
        node.type, node.creator, node.flags = save.ftype, save.creator, save.flags
        node._forks = [bytearray(save.data), bytearray(save.rsrc)]
        node.crdate, node.mddate = save.crdate, save.mddate
        node.dirty = False
        return True

    def sync(self, fs: FileSystem) -> None:
        """Write back what changed: persist new and moved files, delete
        persisted saves the guest deleted (only from volumes walked: a
        save whose volume never mounted stays put)."""
        with fs.lock:
            walked, volumes = _walk(fs)
            next_persisted: set[str] = set()
            next_last: dict[str, tuple] = {}
            for path, (node, fp) in walked.items():
                if path not in self.persisted and path in self.archive \
                        and _fp_equal(self.archive[path], fp):
                    continue                # the archive's own file, untouched
                if path in self.persisted:
                    next_persisted.add(path)
                next_last[path] = fp
                if path in self.persisted and path in self.last \
                        and _fp_equal(self.last[path], fp):
                    continue                # a restored save, as restored
                try:
                    persist_save_file(self.root, _snapshot(node, path))
                except OSError as e:
                    print(f"macrt: could not persist save {path}: {e}", file=sys.stderr)
                    next_last.pop(path, None)
                    continue
                print(f"macrt: saved {save_dir_for_path(self.root, path)}")
                next_persisted.add(path)
            for path in sorted(self.persisted - next_persisted):
                if name_key(path.split("/", 1)[0]) not in volumes:
                    next_persisted.add(path)
                    if path in self.last:
                        next_last[path] = self.last[path]
                    continue
                try:
                    delete_save_file(self.root, path)
                except OSError as e:
                    print(f"macrt: could not remove save {path}: {e}", file=sys.stderr)
                    next_persisted.add(path)
                    if path in self.last:
                        next_last[path] = self.last[path]
            self.persisted, self.last = next_persisted, next_last


__all__ = [
    "SaveFile", "SaveStore", "application_data_dir", "archive_digest",
    "delete_save_file", "is_user_save_path", "load_saved_files", "locate",
    "persist_save_file", "prepare_store", "reset_preferences",
    "root_for_archive", "save_dir_for_path", "strict_saved_files",
]
