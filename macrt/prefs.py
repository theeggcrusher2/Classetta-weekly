"""Per-application preferences: what one title needs the machine to say.

ROMAW-style INI, keyed by the application's file type and creator:

    [Defaults]
    SystemVersion=7.5.5
    [APPL.8BIM]
    SystemVersion=7.0.0
    Gestalt('fs  ')={0,1};
    Rule000000=Version(0x0700):0x0755{Gestalt('scri')={0,1};};

``[Defaults]`` applies first, then the application's own section, in
file order.  A four-character component that can't be written plainly
uses ``0x`` and eight hex digits (``[APPL.0x4a465b33]``); section names
are case sensitive.  ``//`` comments run to the end of the line.

Of the keys, only ``SystemVersion`` (``x.y.z``, or a hex word like
``0x0755``) and direct ``Gestalt(selector)={error,response};``
statements do anything here — a selector is four quoted characters or
``0x`` with eight hex digits, and the response may be a decimal or hex
number.  Other keys are kept (they describe a title, and a future macrt
may act on them) but inert.  Conditional ``RuleNNNNNN=`` statements run
their ``{...}`` body when their condition holds: ``Version(lo):hi``
against the system version in force at that point (0 is no bound), or
``CRC('TYPE',id):0xNNNN`` when the named resource's Executor CRC-16
equals the value (a missing resource has CRC 0, as Executor counts it).

An alert whose text says a system is required — "requires System 7.5 or
later" — is also recognised (see ``required_version_in``): when the
required version is newer than the one in force, and no newer than
System 7.6.1 (the newest macrt honestly reports), ``SystemVersion`` is
written into the application's section and macrt restarts with the same
launch operands.  The write is monotonic: once satisfied, the alert no
longer triggers.  Reference implementation: ROMAW's ``options/ecf.c``,
``dialogs/dialAlert.c`` and ``include/rsys/system_version_request.h``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .resfork import read_fork

# The newest system version macrt reports (toolbox.system.LAST_SYSTEM_7);
# an auto-bump never asks for more than the machine can honestly be.
BUMP_MAX = 0x0761
# ROMAW's bounded range for a version an alert may require.
REQUIRED_MIN, REQUIRED_MAX = 0x0600, 0x0922


# ---------------------------------------------------------------------------
# Versions: 7.5.5 is 0x0755, nibbles all the way down
# ---------------------------------------------------------------------------
def parse_version(text: str) -> int | None:
    """``x.y[.z]`` (each part one or two digits, minor/bugfix a nibble)
    or a ``0x....`` word, as a system-version int; None if it isn't one."""
    text = text.strip().rstrip(";").strip()
    if text.lower().startswith("0x"):
        try:
            value = int(text, 16)
        except ValueError:
            return None
        return value if 0 <= value <= 0xFFFF else None
    m = re.fullmatch(r"(\d{1,2})(?:\.(\d{1,2}))?(?:\.(\d{1,2}))?", text)
    if not m:
        return None
    major, minor, bugfix = (int(g) if g else 0 for g in m.groups())
    if minor > 15 or bugfix > 15:
        return None
    return major << 8 | minor << 4 | bugfix


def format_version(version: int) -> str:
    """0x0755 -> "7.5.5"."""
    return f"{version >> 8}.{(version >> 4) & 15}.{version & 15}"


def parse_os_version(text: str) -> int:
    """'9.2.2', '7.5' or '0x0922' -> the packed version macrt reports."""
    text = text.strip()
    if "." in text:
        parts = text.split(".")
        if not 2 <= len(parts) <= 3:
            raise ValueError(f"{text!r} is a version like 9.2.2")
        try:
            digits = [int(p, 10) for p in parts]
        except ValueError:
            raise ValueError(f"{text!r} is a version like 9.2.2") from None
        if any(not 0 <= d <= 15 for d in digits):
            raise ValueError(f"{text!r} has a nibble past 15")
        digits += [0] * (3 - len(digits))
        version = digits[0] << 8 | digits[1] << 4 | digits[2]
    else:
        try:
            version = int(text, 0)
        except ValueError:
            raise ValueError(f"{text!r} is a version like 9.2.2") from None
    if not REQUIRED_MIN <= version <= REQUIRED_MAX:
        raise ValueError(f"{format_version(version)} is outside "
                         f"{format_version(REQUIRED_MIN)}..{format_version(REQUIRED_MAX)}")
    return version


# ---------------------------------------------------------------------------
# The Executor CRC-16 (Tanenbaum's polydivide, as in ROMAW's services/crc.c)
# ---------------------------------------------------------------------------
def crc16(data: bytes) -> int:
    # The C folds each set top bit against GEN, GEN>>1, ... in turn; the
    # generator shifts as it goes, so write it out the way it reads there.
    def polydivide(l: int) -> int:
        g = 0x88108000
        for bit in (0x80000000, 0x40000000, 0x20000000, 0x10000000,
                    0x08000000, 0x04000000, 0x02000000, 0x01000000):
            if l & bit:
                l ^= g
            g >>= 1
        return l & 0xFFFFFFFF

    n = len(data)
    if n == 0:
        l = 0
    elif n == 1:
        l = data[0]
    elif n == 2:
        l = data[0] << 8 | data[1]
    else:
        l = data[0] << 16 | data[1] << 8 | data[2]
    at, length = 3, n - 3
    while True:
        length -= 1
        if length < 0:
            break
        l = polydivide(((l << 8) | data[at]) & 0xFFFFFFFF)
        at += 1
    l = polydivide((l << 8) & 0xFFFFFFFF)
    l = polydivide((l << 8) & 0xFFFFFFFF)
    return (l >> 8) & 0xFFFF


# ---------------------------------------------------------------------------
# "requires System X" in alert text (ROMAW's bounded parser, ported)
# ---------------------------------------------------------------------------
_PHRASES = (
    "requires mac os ", "requires system ", "requires mac os version ",
    "requires system version ", "requires system software ",
    "requires system software version ", "needs mac os ", "needs system ",
    "can only run on mac os ", "only runs on mac os ",
    "must be running mac os ",
)


def _is_digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _is_alpha(ch: str) -> bool:
    return "a" <= ch <= "z" or "A" <= ch <= "Z"


def parse_required_version(text: str, at: int = 0) -> tuple[int, int] | None:
    """A version at text[at:] as ROMAW's bounded parser reads it: one
    digit per part, at most three parts, 0x0600..0x0922.  (Version,
    index past it), or None."""
    parts = [0, 0, 0]
    n = len(text)
    for part in range(3):
        if at >= n or not _is_digit(text[at]):
            return None
        parts[part] = ord(text[at]) - ord("0")
        at += 1
        if at >= n or text[at] != ".":
            break
        if at + 1 >= n or not _is_digit(text[at + 1]):
            break                       # a trailing full stop ends the sentence
        if part == 2:
            return None
        at += 1
    if at < n and (_is_digit(text[at]) or _is_alpha(text[at])):
        return None
    version = parts[0] << 8 | parts[1] << 4 | parts[2]
    if not REQUIRED_MIN <= version <= REQUIRED_MAX:
        return None
    return version, at


def required_version_in(text: str | bytes) -> int:
    """The system version an alert's text requires, or 0 when it doesn't
    say.  Case-insensitive; the phrase must start at a word's start."""
    if isinstance(text, bytes):
        text = text.decode("mac_roman", "replace")
    lowered = text.lower()
    for at in range(len(text)):
        if at and _is_alpha(text[at - 1]):
            continue
        for phrase in _PHRASES:
            if lowered.startswith(phrase, at):
                got = parse_required_version(text, at + len(phrase))
                if got is not None:
                    return got[0]
    return 0


# ---------------------------------------------------------------------------
# Sections and statements
# ---------------------------------------------------------------------------
def _component_bytes(text: str) -> bytes | None:
    """One section component: four characters, or 0x + eight hex digits."""
    if len(text) == 10 and text[:2].lower() == "0x":
        try:
            return int(text[2:], 16).to_bytes(4, "big")
        except ValueError:
            return None
    if len(text) == 4:
        return text.encode("latin-1", "replace")
    return None


def _component_text(component: bytes) -> str:
    component = bytes(component)
    if len(component) == 4 and all(32 <= b < 127 and chr(b) not in "[]" for b in component):
        return component.decode("ascii")
    return "0x%08x" % int.from_bytes(component.ljust(4, b"\0")[:4], "big")


def section_name(ftype: bytes, creator: bytes) -> str:
    """TYPE.CREATOR as a section name, hex where it can't be written plainly."""
    return f"{_component_text(ftype)}.{_component_text(creator)}"


def _section_key(name: str):
    """A section's key: "defaults", (type, creator) bytes, or None."""
    if name == "Defaults":
        return "defaults"
    if len(name) >= 9 and name[4] == ".":
        ftype = _component_bytes(name[:4])
        creator = _component_bytes(name[5:])
        if ftype is not None and creator is not None:
            return (ftype, creator)
    return None


_GESTALT_RE = re.compile(
    r"^Gestalt\s*\(\s*(?:'([^']*)'|(0[xX][0-9a-fA-F]{8}))\s*\)\s*=\s*"
    r"\{\s*(-?(?:0[xX][0-9a-fA-F]+|\d+))\s*,\s*(-?(?:0[xX][0-9a-fA-F]+|\d+))\s*\}\s*;?\s*$")
_RULE_HEAD_RE = re.compile(
    r"^(Version|CRC)\s*\(([^)]*)\)\s*:\s*(-?(?:0[xX][0-9a-fA-F]+|\d+))\s*\{(.*)\}\s*;?\s*$",
    re.S)


def _number(text: str) -> int | None:
    try:
        return int(text, 0)
    except ValueError:
        return None


def _split_body(body: str) -> list[str]:
    """Statements in a rule body, split on ';' outside braces and quotes."""
    out, depth, quoted, start = [], 0, False, 0
    for i, ch in enumerate(body):
        if quoted:
            if ch == "'":
                quoted = False
        elif ch == "'":
            quoted = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == ";" and depth == 0:
            out.append(body[start:i])
            start = i + 1
    out.append(body[start:])
    return [s.strip() for s in out if s.strip()]


def _parse_statement(text: str):
    """One preference statement: ("gestalt", sel, err, value),
    ("key", name, value), ("rule", condition, [statements]), or None."""
    m = _GESTALT_RE.match(text)
    if m:
        quoted, hexed, err, value = m.groups()
        if quoted is not None:
            if len(quoted) != 4:
                return None
            selector = int.from_bytes(quoted.encode("latin-1", "replace"), "big")
        else:
            selector = int(hexed, 16)
        return ("gestalt", selector, _number(err) & 0xFFFF, _number(value) & 0xFFFFFFFF)
    m = re.match(r"^Rule\d+\s*=\s*(.*)$", text, re.S)
    if m:
        head = _RULE_HEAD_RE.match(m.group(1).strip())
        if not head:
            return None
        what, args, number, body = head.groups()
        body_stmts = [s for s in (_parse_statement(p) for p in _split_body(body)) if s]
        if what == "Version":
            lo = _number(args.strip())
            if lo is None:
                return None
            return ("rule", ("version", lo, _number(number)), body_stmts)
        parts = args.split(",")
        if len(parts) != 2:
            return None
        rtype = parts[0].strip().strip("'\"")
        rid = _number(parts[1].strip())
        if len(rtype) != 4 or rid is None:
            return None
        return ("rule", ("crc", rtype.encode("latin-1", "replace"), rid,
                         _number(number) & 0xFFFF), body_stmts)
    if "=" in text:
        key, _, value = text.partition("=")
        key, value = key.strip(), value.strip().rstrip(";").strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            return ("key", key, value)
    return None


def _strip_comment(line: str) -> str:
    quoted = ""
    for i in range(len(line) - 1):
        ch = line[i]
        if quoted:
            if ch == quoted:
                quoted = ""
        elif ch in "\"'":
            quoted = ch
        elif ch == "/" and line[i + 1] == "/":
            return line[:i]
    return line


@dataclass
class Settings:
    """What a title's preferences came to: the system version to report
    (None: the machine's own), the Gestalt overrides (selector ->
    (error, response)), and the other keys, kept but inert here."""

    version: int | None = None
    gestalt: dict[int, tuple[int, int]] = field(default_factory=dict)
    values: dict[str, str] = field(default_factory=dict)


@dataclass
class Prefs:
    """A parsed preferences file: statements per section, in file order."""

    path: Path | None = None
    sections: dict = field(default_factory=dict)   # key -> [statements]
    errors: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> Prefs:
        """The preferences at path (an absent file is an empty one).
        Unreadable lines are collected in .errors, not fatal."""
        path = Path(path)
        prefs = cls(path)
        try:
            text = path.read_bytes().decode("latin-1")
        except OSError:
            return prefs
        key, seen = None, False
        for lineno, raw in enumerate(text.splitlines(), 1):
            line = _strip_comment(raw).strip()
            if not line:
                continue
            m = re.fullmatch(r"\[(.*)\]", line)
            if m:
                key = _section_key(m.group(1).strip())
                seen = True
                if key is None:
                    prefs.errors.append(f"{path}:{lineno}: bad section [{m.group(1)}]")
                else:
                    prefs.sections.setdefault(key, [])
                continue
            stmt = _parse_statement(line)
            if stmt is None or not seen:
                prefs.errors.append(f"{path}:{lineno}: {raw.strip()}")
                continue
            if key is not None:
                prefs.sections[key].append(stmt)
        return prefs

    def for_app(self, ftype: bytes, creator: bytes, rsrc: bytes = b"",
                system_version: int = 0) -> Settings:
        """The settings for the file (type, creator) with resource fork
        rsrc: Defaults first, then its own section, in statement order.
        system_version is the version in force, for Version rules."""
        try:
            resources = {(r.type, r.id): r.data for r in read_fork(rsrc)} if rsrc else {}
        except Exception:  # noqa: BLE001 - a fork that won't read has no resources to match
            resources = {}
        out = Settings()
        version = system_version
        explicit = False

        def apply(stmts):
            nonlocal version, explicit
            for stmt in stmts:
                if stmt[0] == "gestalt":
                    out.gestalt[stmt[1]] = (stmt[2], stmt[3])
                elif stmt[0] == "key":
                    out.values[stmt[1]] = stmt[2]
                    if stmt[1].lower() == "systemversion":
                        parsed = parse_version(stmt[2])
                        if parsed is not None:
                            version, explicit = parsed, True
                else:
                    _, cond, body = stmt
                    if cond[0] == "version":
                        holds = (cond[1] == 0 or version >= cond[1]) and \
                                (cond[2] == 0 or version <= cond[2])
                    else:
                        holds = crc16(resources.get((cond[1], cond[2]), b"")) == cond[3]
                    if holds:
                        apply(body)

        apply(self.sections.get("defaults", []))
        apply(self.sections.get((bytes(ftype), bytes(creator)), []))
        out.version = version if explicit else None
        return out


def default_prefs_path(data_dir: str | Path | None = None) -> Path:
    """The default preferences file: macrt.prefs in the data folder."""
    if data_dir is None:
        from .saves import application_data_dir
        data_dir = application_data_dir()
    return Path(data_dir) / "macrt.prefs"


def set_system_version(path: str | Path, ftype: bytes, creator: bytes, version: int) -> None:
    """Write SystemVersion into (type, creator)'s section of the
    preferences at path, creating the file and section as needed and
    leaving every other line as it was."""
    path = Path(path)
    try:
        lines = path.read_bytes().decode("latin-1").splitlines()
    except OSError:
        lines = []
    target = (bytes(ftype), bytes(creator))
    name = section_name(ftype, creator)
    new_line = f"SystemVersion={format_version(version)}"
    section_at = insert_at = None
    for i, raw in enumerate(lines):
        m = re.fullmatch(r"\s*\[(.*)\]\s*", raw)
        if m:
            if insert_at is None and section_at is not None:
                insert_at = i
            if _section_key(m.group(1).strip()) == target:
                section_at = i
    if insert_at is None and section_at is not None:
        insert_at = len(lines)
    if section_at is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"[{name}]", new_line]
    else:
        for i in range(section_at + 1, insert_at):
            if re.match(r"\s*SystemVersion\s*=", _strip_comment(lines[i]), re.I):
                lines[i] = new_line
                break
        else:
            lines.insert(insert_at, new_line)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("\n".join(lines) + "\n").encode("latin-1"))


MOUNT_RO, MOUNT_RW = "ro", "rw"


def _mount_mode(text: str) -> str:
    t = text.strip().lower()
    if t in ("-mount-ro", "ro", "readonly", "read-only"):
        return MOUNT_RO
    return MOUNT_RW                       # "-mount-rw", "rw", "-mount", anything else


def _mounts_section(lines: list[str]) -> int | None:
    for i, raw in enumerate(lines):
        if re.fullmatch(r"\s*\[MountedImages\]\s*", raw, re.I):
            return i
    return None


def read_mounts(path: str | Path) -> list[tuple[str, str]]:
    """Remembered mounts from [MountedImages]: [(path, mode)], mode 'ro' or 'rw'."""
    path = Path(path)
    try:
        lines = path.read_bytes().decode("latin-1").splitlines()
    except OSError:
        return []
    at = _mounts_section(lines)
    if at is None:
        return []
    count = 0
    for raw in lines[at + 1:]:
        if re.fullmatch(r"\s*\[.*\]\s*", raw):
            break
        m = re.fullmatch(r"\s*Count\s*=\s*(\d+)\s*", raw, re.I)
        if m:
            count = int(m.group(1))
    mounts = []
    for n in range(count):
        image = mode = None
        for raw in lines[at + 1:]:
            if re.fullmatch(r"\s*\[.*\]\s*", raw):
                break
            m = re.fullmatch(rf"\s*Image{n}\s*=\s*(.+?)\s*", raw, re.I)
            if m:
                image = m.group(1).strip()
            m = re.fullmatch(rf"\s*Mode{n}\s*=\s*(.+?)\s*", raw, re.I)
            if m:
                mode = _mount_mode(m.group(1))
        if image:
            mounts.append((image, mode or MOUNT_RW))
    return mounts


def write_mounts(path: str | Path, mounts: list[tuple[str, str]]) -> None:
    """Write [MountedImages] (Count, ImageN, ModeN), preserving everything else."""
    path = Path(path)
    try:
        lines = path.read_bytes().decode("latin-1").splitlines()
    except OSError:
        lines = []
    at = _mounts_section(lines)
    block = ["[MountedImages]", f"Count={len(mounts)}"]
    for n, (image, mode) in enumerate(mounts):
        block.append(f"Image{n}={image}")
        block.append(f"Mode{n}={'-mount-ro' if mode == MOUNT_RO else '-mount-rw'}")
    if at is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += block
    else:
        end = at + 1
        while end < len(lines) and not re.fullmatch(r"\s*\[.*\]\s*", lines[end]):
            end += 1
        lines[at:end] = block
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("\n".join(lines) + "\n").encode("latin-1"))


__all__ = [
    "BUMP_MAX", "MOUNT_RO", "MOUNT_RW", "Prefs", "Settings", "crc16",
    "default_prefs_path", "format_version", "parse_os_version", "parse_required_version",
    "parse_version", "read_mounts", "required_version_in", "section_name",
    "set_system_version", "write_mounts",
]
