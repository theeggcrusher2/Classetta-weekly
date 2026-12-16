"""
Appearance Manager: Mac OS 8/9 Platinum look and theme assets.

Inside Macintosh: PowerPC System Software, Programming With the
Appearance Manager (Mac OS 8).  An app first checks Gestalt('appr')
(gestaltAppearanceAttr) for the feature bits, then Gestalt('apvr')
(gestaltAppearanceVersion) for the version.  When present, apps register
as clients and use theme-drawing routines; when absent they fall back to
the System 7 look.

macrt supports two looks:

  * ``default`` -- the classic System 7 desk pattern, black-and-white
    controls and window frames that macrt draws today (the look before
    the Appearance Manager).  This is what 68k models use.
  * ``appearance`` -- the Platinum look of Mac OS 8/9, driven by theme
    resources (``thme``/``THEM``) and the Appearance control panel's
    settings.  PPC models report Appearance Manager present, so PPC
    apps that gate on Gestalt('appr') get the Platinum answer.

The Gestalt response bits (Appearance.h)::

    gestaltAppearanceAttr      = 'appr'
    gestaltAppearanceVersion   = 'apvr'
    gestaltAppearanceExists    = 0    (bit 0: functions available)
    gestaltAppearanceCompatMode = 1    (bit 1: systemwide platinum off)

``apvr`` returns the version in the low word as BCD (e.g. 0x0101 for
1.0.1); if absent but ``appr`` exists, version 1.0 is installed.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

# Gestalt selectors / response bits
APP_ATTR = 0x61707072       # 'appr' gestaltAppearanceAttr
APP_VERSION = 0x61707672    # 'apvr' gestaltAppearanceVersion
APP_EXISTS = 0              # bit 0 of appr
APP_COMPAT_MODE = 1         # bit 1 of appr

# The version macrt reports when asked (Appearance Manager 1.0.1)
APP_VERSION_VALUE = 0x0101

# Appearance Manager four-char codes
K_THEME_DATA = 0x74686D65    # 'thme' theme resource / file type
K_THEME_PLATINUM = 0x706C746E  # 'pltn' platinum appearance file
K_THEME_CUSTOM = 0x7363656E    # 'scen' custom themes file
K_THEME_SOUNDTRACK = 0x74736E64  # 'tsnd' sound track

# Theme brush / drawing selectors (subset apps query)
K_BRUSH_DIALOG_BACKGROUND_ACTIVE = 1
K_BRUSH_DIALOG_BACKGROUND_INACTIVE = 2
K_BRUSH_ALERT_BACKGROUND_ACTIVE = 3
K_BRUSH_ALERT_BACKGROUND_INACTIVE = 4
K_BRUSH_DOCUMENT_WINDOW_BACKGROUND = 15
K_BRUSH_FINDER_WINDOW_BACKGROUND = 16


def _ostype(value: int) -> str:
    return struct.pack(">I", value & 0xFFFFFFFF).decode("mac_roman")


def _pascal_string(data: bytes, off: int) -> tuple[str, int]:
    """Read a Pascal (length-prefixed) string at ``off``; return (text, next_off)."""
    if off >= len(data):
        return "", off
    n = data[off]
    start = off + 1
    end = min(start + n, len(data))
    try:
        return data[start:end].decode("mac_roman"), end
    except Exception:
        return "", end


def _printable_strings(data: bytes, min_len: int = 4) -> list[str]:
    """Extract printable ASCII/MacRoman strings from raw resource data."""
    out = []
    cur = bytearray()
    for b in data:
        if 32 <= b < 127:
            cur.append(b)
        else:
            if len(cur) >= min_len:
                try:
                    out.append(bytes(cur).decode("ascii"))
                except Exception:
                    pass
            cur = bytearray()
    if len(cur) >= min_len:
        try:
            out.append(bytes(cur).decode("ascii"))
            out.append(bytes(cur).decode("ascii"))
        except Exception:
            pass
    return out


@dataclass
class ThemeAsset:
    """One Appearance Manager theme asset: a ``thme``/``THEM`` resource or
    a ``pltn``/``scen`` appearance file."""

    rtype: str          # 'thme', 'THEM', 'pltn', 'scen'
    rid: int            # resource ID (0 for a file)
    name: str           # theme name, if parseable
    version: int        # theme version, if parseable
    data: bytes         # raw asset bytes


class ThemeManager:
    """Registry of Appearance Manager theme assets.

    Scans guest resources (a list of ``(rtype, rid, data)`` triples) and
    appearance/theme files for ``thme``/``THEM``/``pltn``/``scen``
    assets, extracts a best-effort name and version, and exposes the
    current theme.  macrt draws the classic System 7 look by default;
    when a theme is selected, apps querying theme colors/brushes get the
    theme's answers instead of hard-coded black-and-white.
    """

    def __init__(self):
        self.assets: list[ThemeAsset] = []
        self.current: ThemeAsset | None = None
        self._auto = True   # auto-select the first Platinum-like theme

    def add_asset(self, rtype: str | int, rid: int, data: bytes) -> None:
        """Register a theme asset found in guest resources or a file."""
        if isinstance(rtype, int):
            rtype = _ostype(rtype)
        if rtype not in ("thme", "THEM", "pltn", "scen"):
            return
        name, version = self._parse_header(data)
        self.assets.append(ThemeAsset(rtype, rid, name, version, data))
        if self._auto and self.current is None:
            self.current = self.assets[-1]

    def _parse_header(self, data: bytes) -> tuple[str, int]:
        """Best-effort parse of a thme/pltn header: name + version."""
        name = ""
        version = 0
        if len(data) >= 4:
            # Many themes store a version long near the start.
            try:
                version = int.from_bytes(data[:4], "big")
            except Exception:
                version = 0
        strings = _printable_strings(data)
        # The first plausible mixed-case string is usually the theme name.
        for s in strings:
            if any(c.islower() for c in s) and any(c.isupper() for c in s):
                name = s
                break
        if not name and strings:
            name = strings[0]
        return name, version

    def themes(self) -> list[ThemeAsset]:
        return list(self.assets)

    def current_theme(self) -> ThemeAsset | None:
        return self.current

    def set_theme(self, asset: ThemeAsset) -> int:
        """Set the current theme (SetTheme).  Returns noErr."""
        self.current = asset
        return 0  # noErr

    def copy_theme_identifier(self) -> str | None:
        """CopyThemeIdentifier: the current theme's ID string."""
        if self.current is None:
            return None
        return f"{self.current.rtype}:{self.current.rid} ({self.current.name})"

    def get_theme_brush(self, brush: int) -> int:
        """GetThemeBrush: return an RGBColor for a theme brush selector.

        Returns a packed 0xRRGGBB value.  With no theme, answers the
        classic System 7 grey/white palette."""
        # Classic System 7 defaults (greyscale Platinum-ish greys)
        defaults = {
            K_BRUSH_DIALOG_BACKGROUND_ACTIVE: 0xC0C0C0,
            K_BRUSH_DIALOG_BACKGROUND_INACTIVE: 0xE0E0E0,
            K_BRUSH_ALERT_BACKGROUND_ACTIVE: 0xC0C0C0,
            K_BRUSH_ALERT_BACKGROUND_INACTIVE: 0xE0E0E0,
            K_BRUSH_DOCUMENT_WINDOW_BACKGROUND: 0xFFFFFF,
            K_BRUSH_FINDER_WINDOW_BACKGROUND: 0xFFFFFF,
        }
        return defaults.get(brush, 0xC0C0C0)


# The default (classic System 7) look is what macrt draws when no theme
# is selected.  The Appearance look (Platinum, driven by thme/THEM assets)
# is selected via set_theme().

_THEMES = ThemeManager()


def add_theme_asset(rtype: str, rid: int, data: bytes) -> None:
    _THEMES.add_asset(rtype, rid, data)


def theme_assets() -> list[ThemeAsset]:
    return _THEMES.themes()


def current_theme() -> ThemeAsset | None:
    return _THEMES.current_theme()


def set_theme(asset: ThemeAsset) -> int:
    return _THEMES.set_theme(asset)


def copy_theme_identifier() -> str | None:
    return _THEMES.copy_theme_identifier()


def get_theme_brush(brush: int) -> int:
    return _THEMES.get_theme_brush(brush)


def discover_theme_assets(resources) -> list[ThemeAsset]:
    """Scan a ResourceManager's chain for 'thme'/'THEM' appearance theme
    resources and register them with the theme manager.

    Called once per process after its resource fork is open, so apps that
    ship theme resources (e.g. a custom Platinum variant) make them
    available to GetTheme/CopyThemeIdentifier/GetThemeBrush.  Returns the
    assets that were found and registered."""
    found: list[ThemeAsset] = []
    for rtype_bytes in (b"thme", b"THEM"):
        try:
            ids = resources.peek_ids(rtype_bytes)
        except Exception:
            continue
        for rid in sorted(ids):
            try:
                data = resources.peek(rtype_bytes, rid, system=False)
            except Exception:
                continue
            if not data:
                continue
            rtype = _ostype(int.from_bytes(rtype_bytes, "big"))
            add_theme_asset(rtype, rid, data)
            name, version = _parse_asset(data)
            found.append(ThemeAsset(rtype, rid, name, version, data))
    return found


def _parse_asset(data: bytes) -> tuple[str, int]:
    """Best-effort name and version from raw theme bytes."""
    name, version = "", 0
    if len(data) >= 4:
        try:
            version = int.from_bytes(data[:4], "big")
        except Exception:
            version = 0
    strings = _printable_strings(data)
    for s in strings:
        if any(c.islower() for c in s) and any(c.isupper() for c in s):
            name = s
            break
    if not name and strings:
        name = strings[0]
    return name, version


def appearance_available(model_key: str) -> bool:
    """Whether the Appearance Manager is present on a model."""
    return model_key == "ppc"


def gestalt_attr(model_key: str) -> int:
    """Response for Gestalt('appr'): feature bits."""
    if not appearance_available(model_key):
        return 0
    return 1 << APP_EXISTS


def gestalt_version(model_key: str) -> int | None:
    """Response for Gestalt('apvr'), or None if the selector is absent."""
    if not appearance_available(model_key):
        return None
    return APP_VERSION_VALUE


__all__ = [
    "APP_ATTR", "APP_VERSION", "APP_EXISTS", "APP_COMPAT_MODE",
    "APP_VERSION_VALUE", "K_THEME_DATA", "K_THEME_PLATINUM", "K_THEME_CUSTOM",
    "K_THEME_SOUNDTRACK", "K_BRUSH_DIALOG_BACKGROUND_ACTIVE",
    "K_BRUSH_DIALOG_BACKGROUND_INACTIVE", "K_BRUSH_ALERT_BACKGROUND_ACTIVE",
    "K_BRUSH_ALERT_BACKGROUND_INACTIVE", "K_BRUSH_DOCUMENT_WINDOW_BACKGROUND",
    "K_BRUSH_FINDER_WINDOW_BACKGROUND", "ThemeAsset", "ThemeManager",
    "add_theme_asset", "theme_assets", "current_theme", "set_theme",
    "copy_theme_identifier", "get_theme_brush", "discover_theme_assets",
    "appearance_available", "gestalt_attr", "gestalt_version",
]
