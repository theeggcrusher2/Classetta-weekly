"""Tests for the verified extended-data block layout."""

import pytest

from disktracker.extdata import (
    find_blocks,
    ID_COMMENT,
    ID_ITEM_NOTE,
    ID_VERSION,
    decode,
    encode,
    entries,
    has_resource_fork,
    resource_fork_path,
    version_string,
)


def test_round_trip_and_offsets():
    block = encode({
        ID_VERSION: b"\x35\x00\x00\x00",
        ID_COMMENT: b"hello",
        ID_ITEM_NOTE: b"a note",
    })
    assert block[:4] == b"\x00\x1f\x00\x03"  # 31 bytes, 3 entries
    assert block[4:8] == b"\x00\x04\x00\x00"  # length 4, id 0
    assert decode(block) == {
        ID_VERSION: b"\x35\x00\x00\x00",
        ID_COMMENT: b"hello",
        ID_ITEM_NOTE: b"a note",
    }
    got = [(ident, payload) for ident, _, payload in entries(block)]
    assert got == [
        (ID_VERSION, b"\x35\x00\x00\x00"),
        (ID_COMMENT, b"hello"),
        (ID_ITEM_NOTE, b"a note"),
    ]
    offsets = [off for _, off, _ in entries(block)]
    assert offsets == [4, 12, 21]


def test_first_duplicate_wins():
    block = encode({ID_COMMENT: b"first"})
    twice = bytearray(block)
    twice += b"\x00\x06\x00\x01second"
    struct_pack = __import__("struct").pack_into
    struct_pack(">H", twice, 2, 2)
    struct_pack(">H", twice, 0, len(twice))
    assert decode(bytes(twice))[ID_COMMENT] == b"first"


def test_truncated_block_is_tolerated():
    assert decode(b"") == {}
    assert decode(b"\x00\x04\x00\x01") == {}
    assert decode(b"\x00\x0c\x00\x01\x00\x04\x00\x01x") == {}


def test_find_blocks_in_real_catalog(tmp_path):
    path = tmp_path / "with-note.dtc"
    path.write_bytes(
        b"disktrak" + b"\x00" * 900
        + b"\x00\x0c\x00\x01\x00\x04\x00\x02note"
    )
    found = list(find_blocks(path.read_bytes()))
    assert found and found[0][0] == 908
    assert found[0][1] == {ID_ITEM_NOTE: b"note"}


def test_version_string():
    assert version_string(b"\x35\x00\x00\x00") == "3.5"
    assert version_string(b"\x10\x00\x00\x00") == "1.0"
    assert version_string(b"\x21\x02\x02\x00") == "2.1b2"


def test_resource_fork_detection(tmp_path):
    catalog = tmp_path / "sample.dtc"
    catalog.write_bytes(b"disktrak")
    assert not has_resource_fork(catalog)
    assert resource_fork_path(catalog) is None

    sidecar = tmp_path / "sample.dtc:rsrc"
    sidecar.write_bytes(b"fork")
    assert resource_fork_path(catalog) == sidecar
    assert has_resource_fork(catalog)


def test_oversized_payload_rejected():
    with pytest.raises(ValueError):
        encode({ID_COMMENT: b"x" * 0x10000})
