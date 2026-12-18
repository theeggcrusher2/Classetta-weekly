"""Appearance Manager: Gestalt selectors and theme asset support."""

import macrt.appearance as appearance_mod

import pytest

from macrt.appearance import (APP_ATTR, APP_VERSION, APP_EXISTS,
                              APP_VERSION_VALUE, appearance_available,
                              gestalt_attr, gestalt_version, ThemeManager,
                              ThemeAsset, K_THEME_DATA, K_THEME_PLATINUM,
                              K_BRUSH_DIALOG_BACKGROUND_ACTIVE,
                              K_BRUSH_FINDER_WINDOW_BACKGROUND,
                              add_theme_asset, theme_assets, current_theme,
                              set_theme, copy_theme_identifier,
                              get_theme_brush, discover_theme_assets)


@pytest.fixture(autouse=True)
def _reset_global_themes():
    appearance_mod._THEMES.assets.clear()
    appearance_mod._THEMES.current = None


class _MockResources:
    """Minimal ResourceManager stand-in: peek_ids/peek by type."""

    def __init__(self, by_type):
        self._by_type = by_type

    def peek_ids(self, rtype):
        return set(self._by_type.get(rtype, {}).keys())

    def peek(self, rtype, rid, system=True):
        return self._by_type.get(rtype, {}).get(rid)


def test_discover_theme_assets_from_resources():
    res = _MockResources({
        b"thme": {
            128: b"\x00\x00\x00\x01Platinum Theme\x00extra",
            129: b"\x00\x00\x00\x02Hi-Theme\0",
        },
        b"THEM": {
            1: b"\x00\x00\x00\x03Classic\0",
        },
    })
    found = discover_theme_assets(res)
    assert len(found) == 3
    names = sorted((a.rtype, a.rid, a.name) for a in found)
    assert ("THEM", 1, "Classic") in names
    assert ("thme", 128, "Platinum Theme") in names
    assert ("thme", 129, "Hi-Theme") in names


def test_discover_theme_assets_empty():
    res = _MockResources({})
    assert discover_theme_assets(res) == []


def test_discover_theme_assets_unknown_type_ignored():
    res = _MockResources({
        b"WDEF": {0: b"\x00\x00\x00\x01not a theme\0"},
    })
    assert discover_theme_assets(res) == []


def test_appearance_is_present_on_ppc_only():
    assert appearance_available("ppc") is True
    assert appearance_available("iici") is False
    assert appearance_available("plus") is False


def test_gestalt_selectors():
    assert gestalt_attr("ppc") == (1 << APP_EXISTS)
    assert gestalt_version("ppc") == APP_VERSION_VALUE == 0x0101
    assert gestalt_attr("iici") == 0
    assert gestalt_version("iici") is None


def test_selector_values_are_four_char_codes():
    assert APP_ATTR == 0x61707072       # 'appr'
    assert APP_VERSION == 0x61707672    # 'apvr'


def test_theme_manager_add_and_current():
    tm = ThemeManager()
    tm.add_asset(K_THEME_DATA, 128, b"\x00\x00\x00\x01Platinum Theme\x00extra")
    assert len(tm.themes()) == 1
    t = tm.current_theme()
    assert t is not None and t.name == "Platinum Theme"
    assert t.version == 1
    assert t.rtype == "thme" and t.rid == 128


def test_theme_manager_pltn_file():
    tm = ThemeManager()
    tm.add_asset(K_THEME_PLATINUM, 0, b"\x00\x00\x00\x02Platinum\0")
    assert tm.current_theme().name == "Platinum"
    assert tm.current_theme().version == 2


def test_theme_set_and_copy_identifier():
    tm = ThemeManager()
    tm.add_asset(K_THEME_DATA, 1, b"\x00\x00\x00\x01HiTheme\0")
    ident = tm.copy_theme_identifier()
    assert ident is not None and "HiTheme" in ident and "thme:1" in ident
    t2 = ThemeAsset(K_THEME_PLATINUM, 0, "Platinum", 1, b"x")
    tm.set_theme(t2)
    assert tm.current_theme().name == "Platinum"


def test_theme_brush_defaults():
    tm = ThemeManager()
    assert get_theme_brush(999) == 0xC0C0C0
    # no theme yet: classic System 7 greys
    tm.add_asset(K_THEME_DATA, 1, b"\x00\x00\x00\x01X\0")
    assert get_theme_brush(K_BRUSH_DIALOG_BACKGROUND_ACTIVE) == 0xC0C0C0
    assert get_theme_brush(K_BRUSH_FINDER_WINDOW_BACKGROUND) == 0xFFFFFF


def test_global_registry_starts_empty():
    assert theme_assets() == []
    assert current_theme() is None
