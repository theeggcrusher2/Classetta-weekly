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

# Gestalt selectors / response bits
APP_ATTR = 0x61707072       # 'appr' gestaltAppearanceAttr
APP_VERSION = 0x61707672    # 'apvr' gestaltAppearanceVersion
APP_EXISTS = 0              # bit 0 of appr
APP_COMPAT_MODE = 1         # bit 1 of appr

# The version macrt reports when asked (Appearance Manager 1.0.1)
APP_VERSION_VALUE = 0x0101


def appearance_available(model_key: str) -> bool:
    """Whether the Appearance Manager is present on a model."""
    # Mac OS 8.1+ was PowerPC-only for the Platinum look; the 68k
    # models macrt emulates (Plus through IIci) are System 7 machines.
    return model_key == "ppc"


def gestalt_attr(model_key: str) -> int:
    """Response for Gestalt('appr'): feature bits."""
    if not appearance_available(model_key):
        return 0
    # Appearance functions available, platinum auto-mapping on (bit 1
    # clear).  macrt draws the classic look for its controls, but apps
    # registering as clients get the Platinum answer and theme routines.
    return 1 << APP_EXISTS


def gestalt_version(model_key: str) -> int | None:
    """Response for Gestalt('apvr'), or None if the selector is absent."""
    if not appearance_available(model_key):
        return None
    return APP_VERSION_VALUE


__all__ = [
    "APP_ATTR", "APP_VERSION", "APP_EXISTS", "APP_COMPAT_MODE",
    "APP_VERSION_VALUE", "appearance_available", "gestalt_attr",
    "gestalt_version",
]
