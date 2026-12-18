"""Finder flag descriptions."""

from platterdex.finder import describe


def test_describe_flags():
    assert describe(0) == []
    locked = describe(0x8000)
    assert len(locked) == 1 and "Locked" in locked[0]
    combined = describe(0xC000)
    assert len(combined) == 2
    assert any("Invisible" in text for text in combined)
