"""Binary-unit size formatting."""

from platterdex.format import format_size


def test_unit_progression():
    assert format_size(0) == "0 B"
    assert format_size(1023) == "1023 B"
    assert format_size(1024) == "1 KiB"
    assert format_size(1536) == "1.5 KiB"
    assert format_size(1024 ** 2) == "1 MiB"
    assert format_size(1024 ** 3) == "1 GiB"
    assert format_size(1024 ** 4) == "1 TiB"
    assert format_size(1024 ** 5) == "1 PiB"
    assert format_size(None) == ""
