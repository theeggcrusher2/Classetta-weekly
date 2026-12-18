"""Kind labels from Mac type/creator codes and common file suffixes."""

from functools import lru_cache
from pathlib import Path

TYPE_KINDS = {
    b"APPL": "Application",
    # System and Finder are honorary applications for BNDL/FREF/vers
    # extraction only; their Kind stays descriptive, not "Application".
    b"FNDR": "Finder File",
    b"ZSYS": "System File",
    b"appe": "Application",
    b"INIT": "System Extension",
    b"CDEV": "Control Panel",
    b"FONT": "Font",
    b"suit": "Suitcase",
    b"pref": "Preferences",
    b"TEXT": "Text Document",
    b"SIT!": "StuffIt Archive",
    b"SIT5": "StuffIt Archive",
    b"SITD": "StuffIt Archive",
    b"CPT?": "Compact Pro Archive",
    b"ZIP": "ZIP Archive",
    b"LHA": "LHA Archive",
    b"ARC": "ARC Archive",
    b"ddsk": "Disk Image",
    b"DISK": "Disk Image",
    b"GIFf": "GIF Image",
    b"JPEG": "JPEG Image",
    b"PNGf": "PNG Image",
    b"tiff": "TIFF Image",
    b"PICT": "PICT Image",
    b"cdev": "Control Panel",
    b"osax": "Scripting Addition",
    b"osas": "Script",
    b"WORD": "MS Word Document",
    b"ufob": "File System Extension",
    b"visa": "Document Translator Definition",
    b"FFIL": "Font Suitcase",
    b"DFIL": "Desk Accessory Suitcase",
    b"fdrp": "Finder Document",
    b"icon": "Icon File",
    b"rsrc": "Resource File",
    b"alis": "Alias File",
    b"MooV": "QuickTime Movie",
    b"AIFF": "AIFF Audio",
    b"8BPS": "Photoshop Document",
    b"PDF ": "PDF Document",
    b"SITX": "StuffIt Archive",
    b"SIT5": "StuffIt Archive",
    b"rohd": "NDIF Disk Image",
    b"hdro": "NDIF Disk Image",
    b"hscr": "Disk Image",
    b"DMdf": "Disk Image",
}

# High-confidence pairs from the shipped catalogs' own export text.
PAIR_KINDS = {
    (b"TEXT", b"R*ch"): "HTML Document",
    (b"TEXT", b"hbwr"): "HTML Document",
    (b"TEXT", b"MSIE"): "HTML Document",
    (b"TEXT", b"MOSS"): "HTML Document",
    (b"TEXT", b"GoMk"): "HTML Document",
    (b"TEXT", b"ttxt"): "SimpleText Document",
    (b"ttro", b"ttxt"): "SimpleText Document",
    (b"TEXT", b"????"): "SimpleText Document",
    (b"TEXT", b"EDIT"): "SimpleText Document",
    (b"TEXT", b"PJMM"): "SimpleText Document",
    (b"TEXT", b"ALFA"): "SimpleText Document",
    (b"TEXT", b"CWIE"): "C Source",
    (b"TEXT", b"KAHL"): "C Source",
    (b"TEXT", b"MMCC"): "C Source",
    (b"TEXT", b"THIN"): "C Source",
    (b"TEXT", b"OMEG"): "Objective-C Source",
    (b"fdrp", b"MACS"): "Finder Document",
    (b"icon", b"MACS"): "Finder Document",
    (b"gbly", b"MACS"): "Finder Document",
    (b"help", b"MACS"): "Finder Document",
    (b"zsys", b"MACS"): "Finder Document",
    (b"fact", b"MACS"): "Finder Document",
    (b"FFIL", b"DMOV"): "Font Suitcase",
    (b"DFIL", b"DMOV"): "Desk Accessory Suitcase",
    (b"rohd", b"ddsk"): "NDIF Disk Image",
    (b"hdro", b"ddsk"): "NDIF Disk Image",
    (b"hscr", b"ddsk"): "DiskImageMounter Document",
    (b"DMdf", b"DskM"): "DART Disk Image",
    (b"osas", b"ToyS"): "Script",
    (b"osax", b"ascr"): "Scripting Addition",
    (b"cdev", b"sdsk"): "Control Panel",
    (b"SITX", b"SIT!"): "StuffIt Archive",
    (b"SIT5", b"SIT!"): "StuffIt Archive",
    (b"MooV", b"TVOD"): "QuickTime Movie",
    (b"MooV", b"Kid2"): "QuickTime Movie",
    (b"AIFF", b"jBox"): "AIFF Audio",
    (b"8BPS", b"8BIM"): "Photoshop Document",
    (b"PDF ", b"CARO"): "PDF Document",
    (b"WDBN", b"MSWD"): "Word Document",
    (b"TEXT", b"MSWD"): "Word Document",
    (b"STOT", b"hbwr"): "Help Viewer Document",
    (b"prof", b"sync"): "ICC Profile",
    (b"tfil", b"movr"): "TrueType Font",
}

CREATOR_KINDS = {
    b"DMOV": "Font/DA Mover",
    b"ufob": "File System Extension",
    b"visa": "Document Translator Definition",
    b"SIT!": "StuffIt Archive",
    b"SHUT": "StuffIt Archive",
    b"ttxt": "Text Document",
    b"MSWD": "Word Document",
    b"XLS5": "Spreadsheet",
}

SUFFIX_KINDS = {
    ".sit": "StuffIt Archive",
    ".sea": "Self-extracting Archive",
    ".cpt": "Compact Pro Archive",
    ".zip": "ZIP Archive",
    ".7z": "7-Zip Archive",
    ".lha": "LHA Archive",
    ".arc": "ARC Archive",
    ".hqx": "BinHex File",
    ".bin": "MacBinary File",
    ".img": "Disk Image",
    ".image": "Disk Image",
    ".dsk": "Disk Image",
    ".iso": "ISO 9660 Image",
    ".cdr": "Disc Image",
    ".vdr": "Disk Image",
    ".dtc": "DiskTracker Catalog",
    ".dt1": "DiskTracker Catalog",
    ".txt": "Text Document",
    ".pdf": "PDF Document",
}


@lru_cache(maxsize=256)
def _kind_for_codes(typ: bytes, creator: bytes, suffix: str) -> str:
    pair = (typ, creator)
    if pair in PAIR_KINDS:
        return PAIR_KINDS[pair]
    if typ in TYPE_KINDS:
        return TYPE_KINDS[typ]
    # Codes like b"PDF " keep a significant trailing space; callers also
    # pass stripped forms, so try both without losing either lookup.
    if typ and not typ.endswith(b" ") and typ + b" " in TYPE_KINDS:
        return TYPE_KINDS[typ + b" "]
    if creator in CREATOR_KINDS:
        return CREATOR_KINDS[creator]
    return SUFFIX_KINDS.get(suffix, "Document")


def kind_for(item) -> str:
    """A human kind string for an Item, independent of Qt."""
    if item.kind == "disk":
        return "Disk"
    if item.kind == "folder":
        return "Folder"
    return _kind_for_codes(item.type.rstrip(b" "),
                           item.creator.rstrip(b" "),
                           Path(item.name).suffix.lower())
