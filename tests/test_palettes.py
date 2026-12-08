"""Tests for animated_charts.palettes (pure stdlib module)."""

from __future__ import annotations

import re

import pytest

from animated_charts import palettes

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


# ---------------------------------------------------------------- constants

def test_required_palettes_present():
    for name in ("Vivid", "Ocean", "Sunset", "Forest", "Monochrome", "Pastel"):
        assert name in palettes.PALETTES


def test_every_palette_has_at_least_six_valid_hex_colors():
    assert len(palettes.PALETTES) >= 6
    for name, colors in palettes.PALETTES.items():
        assert isinstance(colors, list), name
        assert len(colors) >= 6, name
        for color in colors:
            assert HEX_RE.match(color), f"{name}: bad hex {color!r}"


def test_palette_names_match_palettes_order():
    assert palettes.PALETTE_NAMES == list(palettes.PALETTES.keys())
    assert len(palettes.PALETTE_NAMES) == len(palettes.PALETTES)


def test_themes_light_and_dark_keys():
    assert set(palettes.THEMES) >= {"light", "dark"}
    expected = {"fg", "muted", "grid", "surface", "surface_alt"}
    for theme_name, theme in palettes.THEMES.items():
        assert expected <= set(theme), theme_name
        for key in expected:
            assert HEX_RE.match(theme[key]), f"{theme_name}.{key}"


def test_legend_positions():
    assert palettes.LEGEND_POSITIONS == ("right", "bottom", "top", "left")


def test_resolutions():
    assert palettes.RESOLUTIONS == {
        "720p": (1280, 720),
        "1080p": (1920, 1080),
        "1440p": (2560, 1440),
        "2160p": (3840, 2160),
    }


def test_export_formats_contract():
    assert set(palettes.EXPORT_FORMATS) == {
        "mp4", "webm", "gif", "png_sequence", "apng"}
    expected = {
        "mp4": {"extension": ".mp4", "transparent": False, "video": True},
        "webm": {"extension": ".webm", "transparent": True, "video": True},
        "gif": {"extension": ".gif", "transparent": False, "video": True},
        "png_sequence": {"extension": "", "transparent": True, "video": False},
        "apng": {"extension": ".apng", "transparent": True, "video": True},
    }
    for fmt, fields in expected.items():
        info = palettes.EXPORT_FORMATS[fmt]
        assert set(info) >= {"label", "extension", "transparent", "video"}
        for key, value in fields.items():
            assert info[key] == value, f"{fmt}.{key}"
        assert isinstance(info["label"], str) and info["label"]


# ---------------------------------------------------------------- get_palette

def test_get_palette_known_names():
    for name in palettes.PALETTE_NAMES:
        assert palettes.get_palette(name) == palettes.PALETTES[name]


def test_get_palette_unknown_falls_back_to_vivid():
    assert palettes.get_palette("Nope") == palettes.PALETTES["Vivid"]
    assert palettes.get_palette("") == palettes.PALETTES["Vivid"]


def test_get_palette_returns_copy():
    colors = palettes.get_palette("Ocean")
    colors.append("#000000")
    assert "#000000" not in palettes.PALETTES["Ocean"]


# ---------------------------------------------------------------- item_colors

class _Item:
    def __init__(self, label="x", value=1.0):
        self.label = label
        self.value = value


def test_item_colors_cycles_palette():
    items = [_Item() for _ in range(9)]
    colors = palettes.item_colors(items, {"palette": "Vivid"})
    vivid = palettes.PALETTES["Vivid"]
    assert len(colors) == 9
    for i, color in enumerate(colors):
        assert color == vivid[i % len(vivid)]


def test_item_colors_overrides_by_index():
    items = [_Item() for _ in range(3)]
    styling = {"palette": "Vivid", "colors": {"1": "#123456"}}
    colors = palettes.item_colors(items, styling)
    vivid = palettes.PALETTES["Vivid"]
    assert colors == [vivid[0], "#123456", vivid[2]]


def test_item_colors_ignores_invalid_overrides():
    items = [_Item() for _ in range(3)]
    styling = {"palette": "Ocean", "colors": {
        "0": "not-a-color", "1": "#GGGGGG", "2": 42, "x": "#abcdef"}}
    colors = palettes.item_colors(items, styling)
    ocean = palettes.PALETTES["Ocean"]
    assert colors == [ocean[0], ocean[1], ocean[2]]


def test_item_colors_empty_items():
    assert palettes.item_colors([], {"palette": "Vivid"}) == []


def test_item_colors_accepts_resolved_style_with_sparse_list():
    # resolve_style produces a sparse list; item_colors must honor indices.
    items = [_Item() for _ in range(3)]
    style = palettes.resolve_style(
        {"palette": "Vivid", "colors": {"2": "#abcdef"}})
    colors = palettes.item_colors(items, style)
    vivid = palettes.PALETTES["Vivid"]
    assert colors == [vivid[0], vivid[1], "#abcdef"]


# ---------------------------------------------------------------- resolve_style

def test_resolve_style_defaults():
    style = palettes.resolve_style({})
    assert style["palette"] == palettes.PALETTES["Vivid"]
    assert style["background"] == "#101828"
    assert style["theme"] == "dark"
    assert style["fg"] == palettes.THEMES["dark"]["fg"]
    assert style["muted"] == palettes.THEMES["dark"]["muted"]
    assert style["grid"] == palettes.THEMES["dark"]["grid"]
    assert style["surface"] == palettes.THEMES["dark"]["surface"]
    assert style["font_family"]
    assert style["title_size"] == 20
    assert style["label_size"] == 12
    assert style["value_size"] == 11
    assert style["show_values"] is True
    assert style["show_legend"] is True
    assert style["legend_position"] == "right"
    assert isinstance(style["colors"], list)


def test_resolve_style_transparent_background_is_none():
    style = palettes.resolve_style({"background_transparent": True,
                                    "background": "#ff0000"})
    assert style["background"] is None


def test_resolve_style_theme_keys_light_and_dark():
    for theme_name in ("light", "dark"):
        style = palettes.resolve_style({"theme": theme_name})
        assert style["theme"] == theme_name
        for key in ("fg", "muted", "grid", "surface"):
            assert style[key] == palettes.THEMES[theme_name][key]


def test_resolve_style_unknown_theme_falls_back():
    style = palettes.resolve_style({"theme": "chartreuse"})
    assert style["theme"] == "dark"


def test_resolve_style_invalid_values_are_sanitized():
    style = palettes.resolve_style({
        "palette": "Unknown",
        "background": "red",
        "legend_position": "middle",
        "title_size": "big",
        "colors": {"0": "#zzzzzz"},
    })
    assert style["palette"] == palettes.PALETTES["Vivid"]
    assert style["background"] == "#101828"
    assert style["legend_position"] == "right"
    assert style["title_size"] == 20
    assert style["colors"] == []


def test_resolve_style_keeps_valid_overrides():
    style = palettes.resolve_style({"colors": {"0": "#AABBCC"}})
    assert style["colors"][0] == "#aabbcc"


# ---------------------------------------------------------------- format helpers

@pytest.mark.parametrize("fmt,expected", [
    ("mp4", False),
    ("webm", True),
    ("gif", False),
    ("png_sequence", True),
    ("apng", True),
    ("unknown_format", False),
])
def test_is_transparent_supported(fmt, expected):
    assert palettes.is_transparent_supported(fmt) is expected


@pytest.mark.parametrize("fmt,expected", [
    ("mp4", ".mp4"),
    ("webm", ".webm"),
    ("gif", ".gif"),
    ("png_sequence", ""),
    ("apng", ".apng"),
    ("unknown_format", ".png"),
])
def test_default_output_extension(fmt, expected):
    assert palettes.default_output_extension(fmt) == expected
