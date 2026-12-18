"""The System version the guest is told it has."""

from macrt.prefs import format_version, parse_os_version
from macrt.toolbox.system import (LAST_SYSTEM_7, PPC_SYSTEM_VERSION,
                                  SYSTEM_VERSION, system_version)


def test_parse_and_format_version_round_trip():
    assert parse_os_version("9.2.2") == 0x922
    assert parse_os_version("7.5") == 0x750
    assert parse_os_version("0x0922") == 0x922
    assert format_version(PPC_SYSTEM_VERSION) == "9.2.2"
    assert format_version(SYSTEM_VERSION) == "7.0.1"
    for bad in ("7.16.0", "wide", "10.0.0"):
        try:
            parse_os_version(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad} was accepted")


def test_a_power_mac_reports_system_9_by_default():
    assert system_version(None, "ppc") == PPC_SYSTEM_VERSION == 0x922
    assert system_version(None, "iici") == SYSTEM_VERSION
    assert system_version(None, None) == SYSTEM_VERSION


def test_os_version_flag_overrides_any_model():
    assert system_version(None, "ppc", 0x755) == 0x755
    assert system_version(None, "iici", PPC_SYSTEM_VERSION) == PPC_SYSTEM_VERSION
    assert system_version(None, "ppc", 0x100) == 0x600   # bounded
    assert system_version(None, "ppc", 0xFFFF) == PPC_SYSTEM_VERSION


def test_the_version_reaches_the_system(harness):
    from types import SimpleNamespace

    from macrt.m68k.glue_os import gestalt_table

    h = harness(model="ppc")
    assert h.d.system.version == PPC_SYSTEM_VERSION
    table = gestalt_table(SimpleNamespace(system=h.d.system))
    assert table[_ostype("sysv")] == PPC_SYSTEM_VERSION
    assert table[_ostype("sysa")] == 2         # PowerPC, not 68k
    assert harness(model="iici").d.system.version == SYSTEM_VERSION
    assert harness(model="ppc", os_version=0x761).d.system.version == LAST_SYSTEM_7


def _ostype(text: str) -> int:
    return int.from_bytes(text.encode("mac_roman"), "big")
