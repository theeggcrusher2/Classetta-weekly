"""Content hashing and index-vs-source comparison."""

import zlib
from pathlib import Path

import pytest

from disktracker import Item, parse_dtc, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.indexfmt import ExtendedIndex, ItemExtras
from platterdex.model.catalog import CatalogDocument
from platterdex.scan.compare import (
    Change, Comparison, compare, format_report, hash_file, index_hashes,
)


@pytest.fixture
def source_tree(tmp_path):
    root = tmp_path / "vol"
    root.mkdir()
    (root / "alpha.txt").write_bytes(b"alpha" * 10)
    (root / "beta.txt").write_bytes(b"beta" * 10)
    return root


@pytest.fixture
def document(source_tree, tmp_path):
    items = [
        Item(kind="disk", name="vol", offset=HEADER_SIZE, items=2),
        Item(kind="file", name="alpha.txt", depth=1, size=50,
             type=b"TEXT", creator=b"ttxt"),
        Item(kind="file", name="beta.txt", depth=1, size=50,
             type=b"TEXT", creator=b"ttxt"),
    ]
    dtc = write_dtc(items)
    parsed = parse_dtc(dtc)
    extras = {
        parsed[1].offset: ItemExtras(source_path=str(source_tree / "alpha.txt")),
        parsed[2].offset: ItemExtras(source_path=str(source_tree / "beta.txt")),
    }
    index = ExtendedIndex(dtc, {}, extras)
    path = index.save(tmp_path / "test.dtx")
    return CatalogDocument.load(path)


def test_hash_file_and_index_hashes(document, source_tree):
    assert hash_file(source_tree / "alpha.txt") == zlib.crc32(b"alpha" * 10)
    assert hash_file(source_tree / "missing") is None
    count = index_hashes(document)
    assert count == 2
    hashes = [ex.content_hash for ex in document.extras.values()]
    assert all(len(h) == 8 for h in hashes)
    assert document.dirty_extended


def test_compare_baseline_and_changes(document, source_tree):
    compare(document, source_tree)  # establish baseline
    result = compare(document, source_tree)
    assert result.summary["same"] == 2
    assert not result.of_kind("content")

    (source_tree / "alpha.txt").write_bytes(b"alpha changed")
    (source_tree / "gamma.txt").write_bytes(b"new")
    (source_tree / "beta.txt").unlink()

    result = compare(document, source_tree)
    assert result.summary["content"] == 1
    assert result.summary["new"] == 1
    assert result.summary["deleted"] == 1
    assert result.of_kind("content")[0].path.endswith("alpha.txt")
    assert result.of_kind("new")[0].path.endswith("gamma.txt")
    assert result.of_kind("deleted")[0].path.endswith("beta.txt")


def test_compare_detects_metadata_only_change(document, source_tree):
    compare(document, source_tree)  # baseline
    import os
    alpha = source_tree / "alpha.txt"
    os.utime(alpha, (alpha.stat().st_atime, alpha.stat().st_mtime + 100))
    result = compare(document, source_tree)
    assert result.summary["metadata"] == 1
    assert result.summary["content"] == 0
    assert result.of_kind("metadata")[0].path.endswith("alpha.txt")


def test_content_hash_round_trips_in_dtx(document, tmp_path):
    index_hashes(document)
    target = tmp_path / "hashed.dtx"
    document.save(target)
    loaded = CatalogDocument.load(target)
    hashes = [ex.content_hash for ex in loaded.extras.values()]
    assert len(hashes) == 2 and all(len(h) == 8 for h in hashes)


def test_compare_rejects_non_directory(document, tmp_path):
    with pytest.raises(ValueError, match="not a directory"):
        compare(document, tmp_path / "missing")
