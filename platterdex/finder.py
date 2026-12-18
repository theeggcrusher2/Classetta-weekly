"""FinderInfo flag and label names for the item information pane."""

FLAG_DESCRIPTORS = (
    (0x8000, "Locked — the file cannot be renamed, moved or deleted"),
    (0x4000, "Invisible — hidden from Finder listings"),
    (0x2000, "Bundle bit — resource fork uses a bundle structure"),
    (0x1000, "System file — reserved for the system"),
    (0x0800, "Printed — use the print-inhibited flag (classic Mac)"),
    (0x0400, "Has custom icon — ICON resource in the resource fork"),
    (0x0200, "Stationery — opening creates a new document"),
    (0x0100, "Name locked — the Finder cannot rename it"),
    (0x0080, "Has bundle — BNDL resource declares document types"),
    (0x0040, "Invisible alias target — hidden in Finder views"),
    (0x0020, "Alias file — resolves to another item"),
    (0x0010, "Extended attribute — reserved for the Finder"),
    (0x0008, "Shared — may be accessed by multiple users"),
    (0x0004, "No writes — the file is read-only"),
    (0x0002, "Has been inited — Finder initialised the desktop entry"),
    (0x0001, "Reserved — low Finder flag bit"),
)

# Finder stores a label as three flag bits: $80 = 1, $100 = 2, $200 = 4.
# GetLabel numbers them in reverse order, so 1 is "Project 2" and 7 is
# "Essential" (Technical Note TB 535). Names are the System 7 defaults;
# a user's Labels control panel can rename them.
LABEL_NAMES = (
    "",             # no label
    "Project 2",    # 0x80
    "Project 1",    # 0x100
    "Personal",     # 0x180
    "Cool",         # 0x200
    "Hot",          # 0x280
    "Work",         # 0x300
    "Essential",    # 0x380
)


def label_number(flags: int) -> int:
    """Finder label number 0-7 from the three label flag bits."""
    return ((1 if flags & 0x0080 else 0)
            | (2 if flags & 0x0100 else 0)
            | (4 if flags & 0x0200 else 0))


def label_name(flags: int) -> str:
    """Default Finder label name, or '' when no label bit is set."""
    return LABEL_NAMES[label_number(flags)]


def describe(flags: int) -> list[str]:
    """Human-readable descriptions of every set Finder flag bit."""
    return [text for bit, text in FLAG_DESCRIPTORS if flags & bit]
