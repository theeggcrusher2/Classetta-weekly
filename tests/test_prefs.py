"""Per-application preferences (macrt.prefs): the ROMAW-style file, its
SystemVersion formatting, Gestalt overrides in the trap, application at
launch through a Display, and the requires-System alert auto-bump."""

from pathlib import Path

import pytest
from builders import alrt, ditl
from guest import Guest
from test_dialogs import NoDisplay

from macrt import demo, prefs, survey
from macrt.macfile import load_file
from macrt.m68k.glue_os import Gestalt
from macrt.resfork import Resource, build_fork
from macrt.toolbox.templates import statText

HELLO = Path(__file__).resolve().parent / "apps" / "Hello.bin"
FS = int.from_bytes(b"fs  ", "big")
SCR = int.from_bytes(b"scr#", "big")


def write_prefs(tmp_path, text, name="macrt.prefs"):
    path = tmp_path / name
    path.write_text(text, encoding="latin-1")
    return path


# -- versions, CRC, required-version text ---------------------------------------
def test_versions_parse_and_format():
    assert prefs.parse_version("7.5.5") == 0x0755
    assert prefs.parse_version("7.0") == 0x0700
    assert prefs.parse_version("0x0755") == 0x0755
    assert prefs.parse_version("7.16.0") is None
    assert prefs.parse_version("wide") is None
    assert prefs.format_version(0x0755) == "7.5.5"
    assert prefs.format_version(0x0700) == "7.0.0"


def test_the_executor_crc():
    assert prefs.crc16(b"") == 0
    assert prefs.crc16(b"123456789") == 0xA915
    assert prefs.crc16(b"\x01") == 0x100


REQUIRED_CASES = [
    ("This program requires Mac OS 8.6 or later.", 0x860),
    ("Requires System 7.5.3.", 0x753),
    ("This application REQUIRES SYSTEM SOFTWARE VERSION 9.0.4", 0x904),
    ("Application can only run on Mac OS 9.2.2.", 0x922),
    ("This app requires Mac OS version 8.6", 0x860),
    ("Requires System 7", 0x700),
    ("Requires System 10.0", 0),
    ("Requires Mac OS X 10.4", 0),
    ("Requires System 9.3", 0),
    ("Requires Mac OS 8.60", 0),
    ("Requires Mac OS 8.6.4.1", 0),
    ("Requires Mac OS 8.6beta", 0),
    ("Requires Mac OS ", 0),
    ("Mac OS 8.6 is supported.", 0),
    ("Requires 8.6 MB of memory.", 0),
    ("Version 8.6 requires 16 MB.", 0),
    ("Mac OS version 8.6 is too new.", 0),
    ("Requires System 8.", 0x800),
]


@pytest.mark.parametrize("text,expected", REQUIRED_CASES)
def test_required_version_in_alert_text(text, expected):
    assert prefs.required_version_in(text) == expected
    assert prefs.required_version_in(text.encode()) == expected


# -- sections, statements, evaluation --------------------------------------------
PREFS_TEXT = """\
// a comment
[Defaults]
SystemVersion=7.5.5
Gestalt('vers')={0,1};
[APPL.HELO]
SystemVersion=7.0.1
Gestalt('fs  ')={0,1};
Gestalt(0x73637223)={0,0x1234};
Rule000000=Version(0x0700):0x0755{Gestalt('scri')={0,9};};
Rule000001=CRC('CODE',1):0xA915{Gestalt('vers')={0,3};};
Comments="kept // as text"
[APPL.OTHR]
BitsPerPixel=8
"""


def test_sections_defaults_then_app_in_order(tmp_path):
    loaded = prefs.Prefs.load(write_prefs(tmp_path, PREFS_TEXT))
    assert loaded.errors == []
    code = build_fork([Resource(b"CODE", 1, b"123456789")])
    s = loaded.for_app(b"APPL", b"HELO", code, 0x0701)
    assert s.version == 0x0701                       # its own section wins
    assert s.gestalt[FS] == (0, 1)
    assert s.gestalt[SCR] == (0, 0x1234)             # hex selector and response
    assert s.gestalt[int.from_bytes(b"scri", "big")] == (0, 9)    # 7.0.1 in range
    assert s.gestalt[int.from_bytes(b"vers", "big")] == (0, 3)    # CRC matched, later wins
    assert s.values["Comments"] == "kept // as text"

    other = loaded.for_app(b"APPL", b"OTHR", b"", 0x0701)
    assert other.version == 0x0755                   # Defaults'
    assert other.gestalt == {int.from_bytes(b"vers", "big"): (0, 1)}
    assert other.values["BitsPerPixel"] == "8"       # kept, inert


def test_rules_that_dont_hold_dont_apply(tmp_path):
    loaded = prefs.Prefs.load(write_prefs(tmp_path, PREFS_TEXT))
    s = loaded.for_app(b"APPL", b"HELO", b"", 0x0701)      # no CODE 1: CRC 0
    assert s.gestalt[int.from_bytes(b"vers", "big")] == (0, 1)    # Defaults', rule didn't fire
    high = loaded.for_app(b"APPL", b"HELO", b"", 0x0800)   # app sets 7.0.1 first anyway
    assert int.from_bytes(b"scri", "big") in high.gestalt  # still in range after its own key

    text = "[APPL.HELO]\nRule000000=Version(0x0800):0x0900{Gestalt('fs  ')={0,7};};\n"
    loaded = prefs.Prefs.load(write_prefs(tmp_path, text, "range.prefs"))
    assert loaded.for_app(b"APPL", b"HELO", b"", 0x0701).gestalt == {}
    assert loaded.for_app(b"APPL", b"HELO", b"", 0x0860).gestalt == {FS: (0, 7)}


def test_hex_sections_and_bad_lines(tmp_path):
    loaded = prefs.Prefs.load(write_prefs(tmp_path,
                                          "[APPL.0x48454c4f]\nSystemVersion=7.5.0\n"
                                          "SoundOn=banana\nnot a statement\n[Bad]\nX=1\n"))
    assert loaded.for_app(b"APPL", b"HELO", b"", 0x0701).version == 0x0750
    assert [e.split(": ", 1)[-1] for e in loaded.errors] == \
        ["not a statement", "bad section [Bad]"]


def test_setting_a_system_version_preserves_the_file(tmp_path):
    path = write_prefs(tmp_path, PREFS_TEXT)
    before = path.read_text()
    prefs.set_system_version(path, b"APPL", b"HELO", 0x0761)
    after = path.read_text()
    assert after.count("SystemVersion=7.6.1") == 1
    assert after.count("[APPL.HELO]") == 1
    assert "Gestalt('fs  ')={0,1};" in after
    assert prefs.Prefs.load(path).for_app(b"APPL", b"HELO", b"", 0x0701).version == 0x0761
    prefs.set_system_version(path, b"APPL", b"NEW!", 0x0750)
    assert prefs.Prefs.load(path).for_app(b"APPL", b"NEW!", b"", 0x0701).version == 0x0750
    assert before.splitlines()[:2] == after.splitlines()[:2]


# -- the Gestalt trap --------------------------------------------------------------
def test_a_gestalt_override_answers_before_the_table(qapp):
    g = Guest()
    assert Gestalt(g, FS) == (0, 3)                  # the machine's own
    g.system.gestalt_overrides[FS] = (0, 1)
    assert Gestalt(g, FS) == (0, 1)
    zzzz = int.from_bytes(b"zzzz", "big")
    g.system.gestalt_overrides[zzzz] = (-5551, 42)   # an invented selector, error and all
    assert Gestalt(g, zzzz) == (-5551, 42)
    assert g.missing_asked == []                     # answered, not missing


# -- at launch, through a Display ---------------------------------------------------
def test_preferences_apply_at_launch_and_restore_at_exit(harness, tmp_path):
    path = write_prefs(tmp_path,
                       "[APPL.HELO]\nSystemVersion=7.5.5\nGestalt('fs  ')={0,1};\n")
    h = harness(prefs=str(path))
    assert h.d.system.version == 0x0701
    proc = h.d.launch("Hello", None, app=load_file(str(HELLO)))
    assert h.d.system.version == 0x0755
    assert h.d.system.gestalt_overrides == {FS: (0, 1)}
    proc.quit()          # a natural exit, while the bridge still carries it
    h.wait_until(lambda: h.d.system.version == 0x0701, what="preferences restored")
    assert h.d.system.gestalt_overrides == {}


def test_no_preferences_file_means_no_preferences(tmp_path):
    h_home = tmp_path                                # a Display with prefs=None
    assert prefs.Prefs.load(h_home / "absent.prefs").for_app(
        b"APPL", b"HELO", b"", 0x0701).version is None


# -- the auto-bump ---------------------------------------------------------------------
def test_require_system_version_writes_the_prefs_and_restarts(harness, tmp_path):
    path = write_prefs(tmp_path, "[APPL.HELO]\nGestalt('fs  ')={0,1};\n")
    h = harness(prefs=str(path))
    proc = h.d.launch("Hello", None, app=load_file(str(HELLO)))
    assert h.d.require_system_version(proc, 0x0753) is True
    assert h.d.restarting
    assert h.d.system.version == 0x0753
    text = path.read_text()
    assert "SystemVersion=7.5.3" in text and "Gestalt('fs  ')={0,1};" in text
    assert prefs.Prefs.load(path).for_app(b"APPL", b"HELO", b"", 0x0701).version == 0x0753
    assert h.d.require_system_version(proc, 0x0755) is False      # once per launch


def test_require_system_version_declines_what_it_cannot_do(harness, tmp_path):
    path = write_prefs(tmp_path, "[APPL.HELO]\n")
    h = harness(prefs=str(path))
    proc = h.d.launch("Hello", None, app=load_file(str(HELLO)))
    assert h.d.require_system_version(proc, 0x0701) is False      # already there
    assert h.d.require_system_version(proc, 0x0860) is False      # past System 7.6.1
    assert not h.d.restarting
    assert "SystemVersion" not in path.read_text()


def test_alert_text_triggers_the_bump_instead_of_showing(qapp):
    asked = []

    class Bumping(NoDisplay):
        def require_system_version(self, proc, required):
            asked.append(required)
            return True

    from macrt.toolbox.templates import btnCtrl, ctrlItem
    items = ((statText, (10, 10, 26, 200), b"This program requires System 7.5 or later."),
             (ctrlItem + btnCtrl, (70, 230, 90, 290), b"OK"))
    g = Guest([Resource(b"DITL", 300, ditl(*items)),
               Resource(b"ALRT", 300, alrt((40, 40, 140, 340), 300))])
    g.tb._d = Bumping()
    g.tb.SysBeep = lambda duration=1: None
    assert g("StopAlert", 300, 0) == -128
    assert asked == [0x0750]


# -- plumbing ----------------------------------------------------------------------------
def test_demo_prefs_flag_defaults_to_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("MACRT_DATA_HOME", str(tmp_path / "data"))
    args = demo.parse_args(["x.bin"])
    assert demo._prefs_path(args) == str(tmp_path / "data" / "macrt.prefs")
    args = demo.parse_args(["x.bin", "--prefs", "mine.prefs"])
    assert demo._prefs_path(args) == "mine.prefs"


def test_a_survey_run_can_name_preferences(tmp_path):
    entry, = survey.check_runs([{"file": "x.bin", "prefs": "macrt.prefs"}], tmp_path)
    assert entry["prefs"] == str(tmp_path / "macrt.prefs")
    assert "--prefs" in survey.one_argv(entry, tmp_path / "out")
    args = survey.parse_args(["one", "x.bin", "--out", "o", "--prefs", "p.prefs"])
    assert args.prefs == "p.prefs"
    with pytest.raises(ValueError, match="prefs is a string"):
        survey.check_runs([{"file": "x.bin", "prefs": 3}], tmp_path)
