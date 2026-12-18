"""Built-in type/creator kind labels."""

from disktracker import Item

from platterdex.kinds import kind_for


def test_builtin_types():
    for typ, expected in (
        (b"APPL", "Application"),
        (b"INIT", "System Extension"),
        (b"CDEV", "Control Panel"),
        (b"FONT", "Font"),
        (b"TEXT", "Text Document"),
        (b"SIT!", "StuffIt Archive"),
        (b"GIFf", "GIF Image"),
        (b"cdev", "Control Panel"),
        (b"osax", "Scripting Addition"),
        (b"FFIL", "Font Suitcase"),
        (b"DFIL", "Desk Accessory Suitcase"),
        (b"FNDR", "Finder File"),
        (b"ZSYS", "System File"),
        (b"WORD", "MS Word Document"),
        (b"ufob", "File System Extension"),
        (b"visa", "Document Translator Definition"),
        (b"rohd", "NDIF Disk Image"),
    ):
        assert kind_for(Item(kind="file", name="x", type=typ)) == expected


def test_creators_and_suffixes():
    assert kind_for(Item(kind="file", name="x", creator=b"ttxt")) == "Text Document"
    assert kind_for(Item(kind="file", name="x", type=b"TEXT",
                         creator=b"R*ch")) == "HTML Document"
    assert kind_for(Item(kind="file", name="x", type=b"TEXT",
                         creator=b"CWIE")) == "C Source"
    assert kind_for(Item(kind="file", name="x", type=b"FFIL",
                         creator=b"DMOV")) == "Font Suitcase"
    assert kind_for(Item(kind="file", name="x", type=b"DFIL",
                         creator=b"DMOV")) == "Desk Accessory Suitcase"
    assert kind_for(Item(kind="file", name="x", creator=b"DMOV")) == (
        "Font/DA Mover")
    assert kind_for(Item(kind="file", name="arc.sit")) == "StuffIt Archive"
    assert kind_for(Item(kind="file", name="vol.iso")) == "ISO 9660 Image"
    assert kind_for(Item(kind="folder", name="Docs")) == "Folder"
    assert kind_for(Item(kind="disk", name="Disk")) == "Disk"
