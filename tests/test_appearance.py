"""Appearance Manager: Gestalt selectors for the Platinum look."""

from macrt.appearance import (APP_ATTR, APP_VERSION, APP_EXISTS,
                              APP_VERSION_VALUE, appearance_available,
                              gestalt_attr, gestalt_version)


def test_appearance_is_present_on_ppc_only():
    assert appearance_available("ppc") is True
    assert appearance_available("iici") is False
    assert appearance_available("plus") is False


def test_gestalt_selectors():
    # PPC reports Appearance present with functions available and
    # systemwide platinum auto-mapping on (compat bit clear).
    assert gestalt_attr("ppc") == (1 << APP_EXISTS)
    assert gestalt_version("ppc") == APP_VERSION_VALUE == 0x0101
    # 68k reports absent: no bits, no version selector.
    assert gestalt_attr("iici") == 0
    assert gestalt_version("iici") is None


def test_selector_values_are_four_char_codes():
    assert APP_ATTR == 0x61707072       # 'appr'
    assert APP_VERSION == 0x61707672    # 'apvr'
