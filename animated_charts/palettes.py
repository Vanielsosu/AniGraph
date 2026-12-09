"""Palettes, themes, resolutions and export formats for AniGraph.

Pure stdlib module (no GTK / matplotlib imports). Implements the contract
from SPEC.md section ``### palettes.py (worker)``.
"""

from __future__ import annotations

import re

from . import formatting

# ---------------------------------------------------------------- palettes

PALETTES: dict[str, list[str]] = {
    "Vivid": [
        "#e63946", "#f4a261", "#2a9d8f", "#457b9d",
        "#9b5de5", "#00bbf9", "#fee440", "#ef476f",
    ],
    "Ocean": [
        "#034078", "#1282a2", "#28c1d5", "#79f2c0",
        "#0b525b", "#a1fffe", "#843b62", "#1f7a8c",
    ],
    "Sunset": [
        "#ff6b35", "#f7c59f", "#efefd0", "#00a8e8",
        "#762d85", "#ffb238", "#d81e5b", "#540d6e",
    ],
    "Forest": [
        "#2d6a4f", "#40916c", "#74c69d", "#b7e4c7",
        "#1b4332", "#95d5b2", "#d8f3dc", "#52b788",
    ],
    "Monochrome": [
        "#111111", "#333333", "#555555", "#888888",
        "#aaaaaa", "#cccccc", "#eeeeee", "#ffffff",
    ],
    "Pastel": [
        "#ffadad", "#ffd6a5", "#fdffb6", "#caffbf",
        "#9bf6ff", "#a0c4ff", "#bdb2ff", "#ffc6ff",
    ],
}

PALETTE_NAMES: list[str] = list(PALETTES.keys())

# ---------------------------------------------------------------- themes

THEMES: dict[str, dict[str, str]] = {
    "light": {
        "fg": "#111827",
        "muted": "#6b7280",
        "grid": "#d1d5db",
        "surface": "#ffffff",
        "surface_alt": "#f3f4f6",
    },
    "dark": {
        "fg": "#f3f4f6",
        "muted": "#9ca3af",
        "grid": "#374151",
        "surface": "#101828",
        "surface_alt": "#1f2937",
    },
}

# ---------------------------------------------------------------- options

LEGEND_POSITIONS = ("right", "bottom", "top", "left")

RESOLUTIONS: dict[str, tuple[int, int]] = {
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "1440p": (2560, 1440),
    "2160p": (3840, 2160),
}

EXPORT_FORMATS: dict[str, dict] = {
    "mp4": {"label": "MP4 video", "extension": ".mp4",
            "transparent": False, "video": True},
    "webm": {"label": "WebM video", "extension": ".webm",
             "transparent": True, "video": True},
    "gif": {"label": "Animated GIF", "extension": ".gif",
            "transparent": False, "video": True},
    "png_sequence": {"label": "PNG sequence", "extension": "",
                     "transparent": True, "video": False},
    "apng": {"label": "Animated PNG", "extension": ".apng",
             "transparent": True, "video": True},
}

DEFAULT_PALETTE = "Vivid"
DEFAULT_THEME = "dark"
DEFAULT_BACKGROUND = "#101828"
DEFAULT_FONT_FAMILY = "DejaVu Sans"

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _is_hex(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX_RE.match(value))


# ---------------------------------------------------------------- public API

def get_palette(name: str) -> list[str]:
    """Return the palette ``name``; unknown names fall back to Vivid."""

    return list(PALETTES.get(str(name), PALETTES[DEFAULT_PALETTE]))


def _palette_of(styling: dict) -> list[str]:
    """Palette colors from a styling dict (name or already-resolved list)."""

    palette = styling.get("palette", DEFAULT_PALETTE)
    if isinstance(palette, str):
        return get_palette(palette)
    if isinstance(palette, (list, tuple)):
        colors = [str(c) for c in palette if _is_hex(c)]
        if colors:
            return colors
    return get_palette(DEFAULT_PALETTE)


def _overrides_of(styling: dict) -> dict[int, str]:
    """Valid per-index hex overrides from ``styling["colors"]``.

    Accepts both the settings form (``{"0": "#rrggbb"}``) and the resolved
    style form (a plain list of colors indexed by item).
    """

    raw = styling.get("colors") or {}
    result: dict[int, str] = {}
    if isinstance(raw, dict):
        pairs = raw.items()
    elif isinstance(raw, (list, tuple)):
        pairs = enumerate(raw)
    else:
        return result
    for key, value in pairs:
        try:
            index = int(key)
        except (TypeError, ValueError):
            continue
        if index >= 0 and _is_hex(value):
            result[index] = str(value).lower()
    return result


def item_colors(items, styling: dict) -> list[str]:
    """Colors per item: palette cycling plus valid per-index overrides."""

    palette = _palette_of(styling)
    overrides = _overrides_of(styling)
    colors: list[str] = []
    for index in range(len(items)):
        override = overrides.get(index)
        if override is not None:
            colors.append(override)
        else:
            colors.append(palette[index % len(palette)])
    return colors


def resolve_style(styling: dict) -> dict:
    """Resolve a styling settings dict into renderer-ready style values."""

    styling = styling or {}
    theme_name = str(styling.get("theme", DEFAULT_THEME))
    # "system" is resolved by the app; the renderer falls back to the dark
    # theme so the module stays usable without GTK.
    if theme_name not in THEMES:
        theme_name = DEFAULT_THEME
    theme = THEMES[theme_name]

    background_transparent = bool(styling.get("background_transparent", False))
    background = styling.get("background")
    if not _is_hex(background):
        background = DEFAULT_BACKGROUND

    legend_position = str(styling.get("legend_position", "right"))
    if legend_position not in LEGEND_POSITIONS:
        legend_position = "right"

    def _size(key: str, default: int) -> int:
        try:
            return max(1, int(styling.get(key, default)))
        except (TypeError, ValueError):
            return default

    def _float(key: object, default: float) -> float:
        try:
            value = float(key)
        except (TypeError, ValueError):
            return default
        return value if value == value else default  # NaN guard

    # Sparse per-index list: entry i is the override hex for item i or ""
    # when the item uses its palette color. Keeps indices intact so that
    # item_colors(items, resolved_style) maps overrides to the right items.
    overrides = _overrides_of(styling)
    colors = [""] * ((max(overrides) + 1) if overrides else 0)
    for index, value in overrides.items():
        colors[index] = value

    return {
        "palette": _palette_of(styling),
        "background": None if background_transparent else str(background),
        "background_transparent": background_transparent,
        "fg": theme["fg"],
        "muted": theme["muted"],
        "grid": theme["grid"],
        "surface": theme["surface"],
        "font_family": str(styling.get("font_family") or DEFAULT_FONT_FAMILY),
        "title_font_family": str(styling.get("title_font_family") or ""),
        "title_size": _size("title_size", 20),
        "title_bold": bool(styling.get("title_bold", True)),
        "subtitle_size": _size("subtitle_size", 13),
        "label_size": _size("label_size", 12),
        "value_size": _size("value_size", 11),
        "value_bold": bool(styling.get("value_bold", False)),
        "legend_size": _size("legend_size", 11),
        "show_values": bool(styling.get("show_values", True)),
        "show_legend": bool(styling.get("show_legend", True)),
        "legend_position": legend_position,
        "theme": theme_name,
        "colors": colors,
        "subtitle": str(styling.get("subtitle") or ""),
        "x_axis_label": str(styling.get("x_axis_label") or ""),
        "y_axis_label": str(styling.get("y_axis_label") or ""),
        "number_decimals": formatting.resolve_decimals(
            styling.get("number_decimals")),
        "number_prefix": str(styling.get("number_prefix") or ""),
        "number_suffix": str(styling.get("number_suffix") or ""),
        "slice_stroke_width": _float(styling.get("slice_stroke_width"), 1.0),
        "slice_stroke_color": str(styling.get("slice_stroke_color") or ""),
        "chart_stroke_width": _float(styling.get("chart_stroke_width"), 0.0),
        "chart_stroke_color": str(styling.get("chart_stroke_color") or ""),
    }


def is_transparent_supported(fmt: str) -> bool:
    """True when the export format can carry a transparent background."""

    info = EXPORT_FORMATS.get(str(fmt))
    return bool(info and info.get("transparent"))


def default_output_extension(fmt: str) -> str:
    """File extension for an export format; ``.png`` for unknown formats."""

    info = EXPORT_FORMATS.get(str(fmt))
    if info is None:
        return ".png"
    return str(info.get("extension", ""))
