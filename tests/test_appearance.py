"""Appearance Manager: Gestalt selectors and theme asset support."""

from macrt.appearance import (APP_ATTR, APP_VERSION, APP_EXISTS,
                              APP_VERSION_VALUE, appearance_available,
                              gestalt_attr, gestalt_version, ThemeManager,
                              ThemeAsset, K_THEME_DATA, K_THEME_PLATINUM,
                              K_BRUSH_DIALOG_BACKGROUND_ACTIVE,
                              K_BRUSH_FINDER_WINDOW_BACKGROUND,
                              add_theme_asset, theme_assets, current_theme,
                              set_theme, copy_theme_identifier,
                              get_theme_brush)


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
