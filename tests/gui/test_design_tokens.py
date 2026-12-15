"""Measured design rules: contrast of the shared palette and text fitting.

No display is needed. Ratios use the WCAG relative-luminance formula on the
exact hex values in theme.py.
"""

import pytest

from cz_control.gui import theme, typography


def luminance(colour):
    channels = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first, second):
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("text,surface", [
    (theme.TEXT, theme.PANEL), (theme.TEXT, theme.BG), (theme.MUTED, theme.PANEL),
    (theme.MUTED, theme.BG), (theme.MUTED, theme.LOCKED), (theme.MUTED, theme.TRACK),
    (theme.TEAL, theme.PANEL), (theme.BLUE, theme.PANEL), (theme.GREEN, theme.PANEL),
    (theme.AMBER, theme.PANEL), (theme.RED, theme.PANEL), (theme.PANEL, theme.TEAL),
])
def test_text_colours_reach_4_5_to_1_on_their_surfaces(text, surface):
    assert contrast(text, surface) >= 4.5


def test_editable_field_outline_reaches_3_to_1_and_locked_fields_stay_quieter():
    assert contrast(theme.FIELD_BORDER, theme.PANEL) >= 3
    assert contrast(theme.BORDER, theme.PANEL) < contrast(theme.FIELD_BORDER, theme.PANEL)
    assert theme.text_options()["highlightbackground"] == theme.FIELD_BORDER
    assert theme.text_options(readonly=True)["highlightbackground"] == theme.BORDER


@pytest.mark.parametrize("status", [theme.GREEN, theme.AMBER, theme.RED, theme.BLUE, theme.TEAL])
def test_status_pill_tint_keeps_its_text_readable_and_is_not_a_solid_fill(status):
    surface = theme.tint(status)
    assert contrast(status, surface) >= 4.5       # coloured label on its own tint
    assert contrast(surface, theme.PANEL) < 1.5    # pale: cannot be taken for a filled button
    assert theme.tint(status, 0) == status and theme.tint(status, 1) == "#ffffff"


def test_fitted_font_shrinks_only_as_far_as_needed(monkeypatch):
    # 10 px per character per point of size, for a deterministic "font".
    monkeypatch.setattr(typography, "text_width",
                        lambda _widget, text, font: len(text) * font[1])
    font = ("Any", 18, "bold")
    assert typography.fitted_font(None, "abcdefgh", font, 200) == font            # already fits
    assert typography.fitted_font(None, "abcdefgh", font, 120) == ("Any", 15, "bold")
    assert typography.fitted_font(None, "abcdefgh", font, 10, minimum=13) == ("Any", 13, "bold")
