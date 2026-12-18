"""Finder labels and PCRE search."""

import pytest

from disktracker import Item, write_dtc
from disktracker.disktracker import HEADER_SIZE

from platterdex.finder import label_name
from platterdex.model.catalog import CatalogDocument
from platterdex.model.search import Criterion, search


def test_default_label_names():
    assert label_name(0) == ""
    assert label_name(0x80) == "Project 2"
    assert label_name(0x100) == "Project 1"
    assert label_name(0x380) == "Essential"


def test_pcre_search(tmp_path):
    items = [
        Item(kind="disk", name="d", offset=HEADER_SIZE, items=3),
        Item(kind="file", name="Alpha123", depth=1, size=1),
        Item(kind="file", name="Beta", depth=1, size=1),
        Item(kind="file", name="Gamma-9", depth=1, size=1),
    ]
    path = tmp_path / "p.dtc"
    path.write_bytes(write_dtc(items))
    doc = CatalogDocument.load(path)

    hits, _ = search(doc, Criterion("name", "pcre", r"^[A-Z][a-z]+[0-9]+$"))
    assert [n.item.name for n in hits] == ["Alpha123"]
    hits, _ = search(doc, Criterion("name", "pcre", r"beta$"))
    assert [n.item.name for n in hits] == ["Beta"]
    assert not search(doc, Criterion("name", "pcre", "["))[0]
