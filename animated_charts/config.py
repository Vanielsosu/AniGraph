"""Application defaults, option lists and settings persistence.

Settings live in ``~/.config/animated_charts/settings.json`` (XDG aware).
The environment used for development has a read-only ``$HOME``; in that case
:func:`save_settings` raises a warning-free ``OSError`` which the UI surfaces as
a status message while keeping the in-memory settings.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path

APP_ID = "io.github.vanielsosu.AniGraph"
APP_NAME = "AniGraph"
CONFIG_DIR_NAME = "animated_charts"
SETTINGS_FILE = "settings.json"

# ---------------------------------------------------------------- option lists

CHART_TYPES = ("bar", "barh", "line", "pie", "donut", "function")
CHART_TYPE_LABELS = {
    "bar": "Bar chart",
    "barh": "Horizontal bars",
    "line": "Line chart",
    "pie": "Pie chart",
    "donut": "Donut chart",
    "function": "Function graph",
}

EASINGS = ("linear", "ease_in", "ease_out", "ease_in_out", "cubic", "bounce",
           "elastic", "spring", "back")
EASING_LABELS = {
    "linear": "Linear",
    "ease_in": "Ease in",
    "ease_out": "Ease out",
    "ease_in_out": "Ease in-out",
    "cubic": "Cubic",
    "bounce": "Bounce",
    "elastic": "Elastic",
    "spring": "Spring",
    "back": "Back (overshoot)",
}
#: Easings that intentionally overshoot or wobble around their target value.
OVERSHOOT_EASINGS = ("bounce", "elastic", "spring", "back")

LEGEND_POSITIONS = ("right", "bottom", "top", "left")
LEGEND_POSITION_LABELS = {
    "right": "Right",
    "bottom": "Bottom",
    "top": "Top",
    "left": "Left",
}

PIE_DIRECTIONS = ("cw", "ccw")
PIE_DIRECTION_LABELS = {"cw": "Clockwise", "ccw": "Counter-clockwise"}

PIE_REVEALS = ("sweep", "grow")
PIE_REVEAL_LABELS = {"sweep": "Sweep (rotate in)", "grow": "Grow from center"}

THEMES = ("system", "light", "dark")
THEME_LABELS = {"system": "System", "light": "Light", "dark": "Dark"}

LANGUAGES = {"en": "English", "ru": "Русский"}

FONT_FAMILIES = (
    "System",
    "Adwaita Sans",
    "DejaVu Sans",
    "FreeSans",
    "Noto Sans",
    "Liberation Sans",
    "Cantarell",
    "JetBrainsMono Nerd Font Mono",
    "FreeMono",
    "DejaVu Serif",
    "FreeSerif",
)

EXPORT_FORMATS = ("mp4", "webm", "gif", "png_sequence", "apng")
FORMAT_LABELS = {
    "mp4": "MP4 video (.mp4)",
    "webm": "WebM video (.webm)",
    "gif": "Animated GIF (.gif)",
    "png_sequence": "PNG sequence (folder)",
    "apng": "Animated PNG (.png)",
}

RESOLUTIONS_UI = {
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "1440p": (2560, 1440),
    "2160p": (3840, 2160),
}

# ---------------------------------------------------------------- defaults

DEFAULT_STYLING: dict = {
    "palette": "Vivid",
    "colors": {},  # per-item overrides, {"0": "#e63946"}
    "background_transparent": False,
    "background": "#101828",
    "font_family": "System",
    "title_font_family": "",  # empty = inherit the base font family
    "title_size": 20,
    "title_bold": True,
    "subtitle_size": 13,
    "label_size": 12,
    "value_size": 11,
    "value_bold": False,
    "legend_size": 11,
    "show_values": True,
    "show_legend": True,
    "legend_position": "right",
    "theme": "system",
    "subtitle": "",
    "x_axis_label": "",
    "y_axis_label": "",
    "number_decimals": None,  # None = compact (``%g``), otherwise 0..4
    "number_prefix": "",
    "number_suffix": "",
    # Pie/donut strokes: a stroke around every slice and one around the whole
    # chart (outer circle + the donut hole).  Empty color = automatic.
    "slice_stroke_width": 1.0,
    "slice_stroke_color": "",
    "chart_stroke_width": 0.0,
    "chart_stroke_color": "",
}

DEFAULT_ANIMATION: dict = {
    "chart_type": "bar",
    "easing": "ease_in_out",
    "duration": 2.0,
    "hold": 1.0,
    "loop": False,
    "pie_direction": "cw",
    "pie_reveal": "sweep",
    "start_angle": 90.0,
    "explode": True,
    # Delay (seconds) before the next bar / slice starts animating.
    "stagger": 0.0,
}

DEFAULT_FUNCTION: dict = {
    "expressions": ["sin(x)"],
    "x_min": -6.283185307179586,
    "x_max": 6.283185307179586,
    "samples": 400,
    "area_fill": False,
    "markers_enabled": True,
    "markers": [],  # x values where points are marked, max 12
    "guide_lines": True,  # faint dash-dotted lines from points to the axes
    "show_point_labels": True,  # A, B, C ... next to marked points
}

DEFAULT_DATA: dict = {
    "title": "Quarterly revenue",
    "items": [
        {"label": "Q1", "value": 24.0, "color": None},
        {"label": "Q2", "value": 31.5, "color": None},
        {"label": "Q3", "value": 28.0, "color": None},
        {"label": "Q4", "value": 36.5, "color": None},
    ],
}

DEFAULT_EXPORT: dict = {
    "format": "mp4",
    "resolution": "1080p",
    "width": 1920,
    "height": 1080,
    "fps": 30,
    "transparent": False,
    "output_dir": str(Path.home() / "Videos"),
    "open_folder": True,
    "batch_resolutions": False,
}

DEFAULT_SETTINGS: dict = {
    "language": "en",
    "styling": DEFAULT_STYLING,
    "animation": DEFAULT_ANIMATION,
    "data": DEFAULT_DATA,
    "export": DEFAULT_EXPORT,
    "function": DEFAULT_FUNCTION,
    "recent_presets": [],
    "recent_projects": [],
    "window_width": 1180,
    "window_height": 1000,
}


# ---------------------------------------------------------------- config dirs

def config_dir() -> Path:
    """Return the settings directory, respecting XDG_CONFIG_HOME.

    The explicit ``ANIMATED_CHARTS_CONFIG_DIR`` override exists for tests and is
    documented in the README.
    """

    override = os.environ.get("ANIMATED_CHARTS_CONFIG_DIR", "").strip()
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / CONFIG_DIR_NAME


def settings_path() -> Path:
    return config_dir() / SETTINGS_FILE


# ---------------------------------------------------------------- merge utils

def _merge(base: dict, incoming: dict) -> dict:
    """Recursively merge ``incoming`` into a copy of ``base`` (dicts only)."""

    result = copy.deepcopy(base)
    if not isinstance(incoming, dict):
        return result
    for key, value in incoming.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def default_settings() -> dict:
    return copy.deepcopy(DEFAULT_SETTINGS)


def normalize_settings(raw: dict | None) -> dict:
    return _merge(DEFAULT_SETTINGS, raw or {})


def load_settings() -> dict:
    """Load settings from disk, always returning a complete structure."""

    path = settings_path()
    try:
        with path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return default_settings()
    if not isinstance(raw, dict):
        return default_settings()
    return normalize_settings(raw)


def save_settings(settings: dict) -> None:
    """Atomically persist settings; raises OSError if the directory is unwritable."""

    directory = config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / SETTINGS_FILE
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(normalize_settings(settings), fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def is_config_writable() -> bool:
    try:
        directory = config_dir()
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write-probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def warn(message: str) -> None:
    """Small helper so headless/CLI code can report non-fatal problems."""

    print(f"[anigraph] {message}", file=sys.stderr)
