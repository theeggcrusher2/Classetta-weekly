"""Update and compare share one identity backend."""

import os
from pathlib import Path

from disktracker import Item, parse_dtc, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.indexfmt import ExtendedIndex, ItemExtras
from platterdex.model.catalog import CatalogDocument
from platterdex.scan import compare, update
from platterdex.scan.identity import (
    identity, item_path_tuples, nested_candidates, node_path_tuples,
    signature, source_path, source_files,
)


def _document(tmp_path):
    root = tmp_path / "vol"
    root.mkdir()
    (root / "a.txt").write_bytes(b"alpha")
    archive = root / "nested.7z"
    archive.write_bytes(b"not really an archive")
    items = [
        Item(kind="disk", name="vol", offset=HEADER_SIZE, items=2),
        Item(kind="file", name="a.txt", depth=1, size=5,
             type=b"TEXT", creator=b"ttxt"),
        Item(kind="file", name="nested.7z", depth=1, size=21),
    ]
    dtc = write_dtc(items)
    parsed = parse_dtc(dtc)
    extras = {
        parsed[1].offset: ItemExtras(source_path=str(root / "a.txt")),
        parsed[2].offset: ItemExtras(source_path=str(archive)),
    }
    index = ExtendedIndex(dtc, {}, extras)
    path = index.save(tmp_path / "index.dtx")
    return CatalogDocument.load(path), root


def test_shared_identity_helpers(tmp_path):
    document, root = _document(tmp_path)
    assert node_path_tuples(document).keys() == item_path_tuples(
        document.items).keys()
    assert identity(Item(kind="file", name="a", size=5),
                    ("name", "size")) == ("a", 5)
    assert source_path(document, 1) == root / "a.txt"
    assert source_files(root).keys() == {
        (root / "a.txt").resolve(), (root / "nested.7z").resolve()}


def test_nested_candidates_skips_expanded_and_missing(tmp_path):
    document, root = _document(tmp_path)
    candidates = nested_candidates(document)
    assert [path.name for _, path in candidates] == ["nested.7z"]
    document.extras[2].expanded = True
    # Marked expanded but nothing was indexed: still a candidate.
    assert len(nested_candidates(document)) == 1


def test_update_uses_shared_backend(tmp_path):
    document, root = _document(tmp_path)
    scanned = [
        Item(kind="disk", name="vol", offset=HEADER_SIZE, items=1),
        Item(kind="file", name="a.txt", depth=1, size=5,
             type=b"TEXT", creator=b"ttxt"),
    ]
    changes = update.reconcile(document, scanned)
    assert [change.kind for change in changes] == ["removed"]
    assert changes[0].path == "nested.7z"


def test_compare_uses_shared_backend(tmp_path):
    document, root = _document(tmp_path)
    os.utime(root / "a.txt", None)
    result = compare.compare(document, root)
    assert result.summary["same"] == 2  # no stored baseline
    assert signature(root / "a.txt") is not None
