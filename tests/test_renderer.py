"""Integration tests for animated_charts.renderer (real matplotlib Agg rendering).

Run with the project venv, e.g.:
    /home/vaniels/disks/ssd1/deepseek/animated-charts-venv/bin/python -m pytest tests/test_renderer.py -q

No GTK, no display, no network: the renderer uses the Agg backend exclusively.
"""

import copy
import os
import struct
import sys
import tempfile
from pathlib import Path

# Must happen BEFORE any matplotlib import: keep matplotlib's config cache out
# of a possibly read-only HOME.
os.environ.setdefault("MPLCONFIGDIR", tempfile.mkdtemp(prefix="ac-mpl-"))

import numpy as np

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from animated_charts import config, data, palettes  # noqa: E402
from animated_charts import renderer  # noqa: E402


# ---------------------------------------------------------------- helpers

def spec(overrides=None):
    """Build a full spec dict from defaults with deep-merged overrides."""
    result = {
        "styling": copy.deepcopy(config.DEFAULT_STYLING),
        "animation": copy.deepcopy(config.DEFAULT_ANIMATION),
    }
    for section in ("styling", "animation"):
        extra = (overrides or {}).get(section) or {}
        result[section].update(copy.deepcopy(extra))
    return result


def sample():
    """5 pie-valid items (values sum to 100)."""
    return data.sample_data()


def final_frame(animation_overrides=None, styling_overrides=None):
    """Frame index at 100% progress for the given animation overrides."""
    s = spec({"animation": animation_overrides or {}, "styling": styling_overrides or {}})
    return max(0, renderer.frame_count(s["animation"]) - 1)


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------- 1. frame_count

def test_frame_count_default():
    anim = copy.deepcopy(config.DEFAULT_ANIMATION)
    expected = int(round((anim["duration"] + anim["hold"]) * renderer.FPS))
    assert renderer.frame_count(anim) == expected == 90


def test_frame_count_zero_duration_hold_is_one():
    assert renderer.frame_count({"duration": 0.0, "hold": 0.0}) == 1


def test_frame_count_grows_with_duration_and_hold():
    base = renderer.frame_count({"duration": 1.0, "hold": 0.0})
    longer = renderer.frame_count({"duration": 2.0, "hold": 0.0})
    held = renderer.frame_count({"duration": 1.0, "hold": 1.0})
    assert longer > base
    assert held > base


def test_frame_count_never_negative_or_zero():
    for anim in ({"duration": -5.0, "hold": -2.0},
                 {"duration": 0.0, "hold": 0.0},
                 {"duration": "bad", "hold": None}):
        assert renderer.frame_count(anim) >= 1


# ---------------------------------------------------------------- 2. frame_progress

def test_frame_progress_endpoints():
    anim = copy.deepcopy(config.DEFAULT_ANIMATION)
    n = renderer.frame_count(anim)
    assert renderer.frame_progress(0, anim) == 0.0
    assert abs(renderer.frame_progress(n - 1, anim) - 1.0) < 1e-6


def test_frame_progress_monotonic_and_bounded_per_easing():
    anim = copy.deepcopy(config.DEFAULT_ANIMATION)
    n = renderer.frame_count(anim)
    for easing in config.EASINGS:
        anim["easing"] = easing
        values = [renderer.frame_progress(f, anim) for f in range(n)]
        if easing in config.OVERSHOOT_EASINGS:
            # Overshooting curves wobble around the target on purpose: they may
            # exceed 1 (and dip below it) mid-animation, but stay in a sane
            # range and end exactly on the target.
            assert all(-0.4 <= v <= 1.4 for v in values), easing
            assert abs(values[0]) < 1e-9 and abs(values[-1] - 1.0) < 1e-6
            continue
        assert all(0.0 <= v <= 1.0 for v in values), easing
        for prev, cur in zip(values, values[1:]):
            assert cur >= prev - 1e-12, (easing, prev, cur)


def test_frame_progress_zero_duration_is_full():
    assert renderer.frame_progress(0, {"duration": 0.0}) == 1.0
    assert renderer.frame_progress(50, {"duration": 0.0}) == 1.0


# ---------------------------------------------------------------- 3. render all chart types

def test_render_frame_rgba_shape_and_dtype_for_every_chart_type():
    d = sample()
    for chart_type in config.CHART_TYPES:
        s = spec({"animation": {"chart_type": chart_type}})
        frame = final_frame({"chart_type": chart_type})
        rgba = renderer.render_frame_rgba(s, d, frame, 320, 180)
        assert isinstance(rgba, np.ndarray), chart_type
        assert rgba.shape == (180, 320, 4), chart_type
        assert rgba.dtype == np.uint8, chart_type


# ---------------------------------------------------------------- 4. transparent background

def test_transparent_background_corners_have_zero_alpha():
    d = sample()
    s = spec({"styling": {"background_transparent": True}})
    # sanity: resolve_style (which the renderer applies internally) nulls bg
    resolved = palettes.resolve_style(s["styling"])
    assert resolved["background"] is None
    rgba = renderer.render_frame_rgba(s, d, final_frame(), 320, 180)
    for y, x in ((0, 0), (0, -1), (-1, 0), (-1, -1)):
        assert rgba[y, x, 3] == 0, (y, x)


def test_opaque_background_corners_have_full_alpha():
    d = sample()
    s = spec({"styling": {"background_transparent": False}})
    rgba = renderer.render_frame_rgba(s, d, final_frame(), 320, 180)
    for y, x in ((0, 0), (0, -1), (-1, 0), (-1, -1)):
        assert rgba[y, x, 3] == 255, (y, x)


# ---------------------------------------------------------------- 5. chart types differ

def test_different_chart_types_produce_different_pixels():
    d = sample()
    frame = final_frame()
    frames = {}
    for chart_type in ("bar", "line", "pie"):
        s = spec({"animation": {"chart_type": chart_type}})
        frames[chart_type] = renderer.render_frame_rgba(s, d, frame, 320, 180)
    assert not np.array_equal(frames["bar"], frames["line"])
    assert not np.array_equal(frames["bar"], frames["pie"])
    assert not np.array_equal(frames["line"], frames["pie"])


# ---------------------------------------------------------------- 6. pie / donut knobs

def test_pie_direction_and_start_angle_render():
    d = sample()
    for chart_type in ("pie", "donut"):
        for direction in ("cw", "ccw"):
            for start in (0.0, 90.0, 180.0):
                s = spec({"animation": {"chart_type": chart_type,
                                        "pie_direction": direction,
                                        "start_angle": start}})
                rgba = renderer.render_frame_rgba(s, d, final_frame(
                    {"chart_type": chart_type}), 320, 180)
                assert rgba.shape == (180, 320, 4)


def test_pie_explode_changes_final_frame():
    d = sample()
    for chart_type in ("pie", "donut"):
        frame = final_frame({"chart_type": chart_type})
        exploded = spec({"animation": {"chart_type": chart_type, "explode": True}})
        flat = spec({"animation": {"chart_type": chart_type, "explode": False}})
        a = renderer.render_frame_rgba(exploded, d, frame, 320, 180)
        b = renderer.render_frame_rgba(flat, d, frame, 320, 180)
        assert not np.array_equal(a, b), chart_type
        diff = float(np.mean(np.abs(a.astype(int) - b.astype(int))))
        assert diff > 0.0, chart_type


# ---------------------------------------------------------------- 7. styling knobs

def test_show_values_changes_pixels():
    d = sample()
    frame = final_frame()
    on = spec({"styling": {"show_values": True}})
    off = spec({"styling": {"show_values": False}})
    a = renderer.render_frame_rgba(on, d, frame, 320, 180)
    b = renderer.render_frame_rgba(off, d, frame, 320, 180)
    assert not np.array_equal(a, b)


def test_show_legend_changes_pixels():
    d = sample()
    frame = final_frame()
    on = spec({"styling": {"show_legend": True}})
    off = spec({"styling": {"show_legend": False}})
    a = renderer.render_frame_rgba(on, d, frame, 320, 180)
    b = renderer.render_frame_rgba(off, d, frame, 320, 180)
    assert not np.array_equal(a, b)


def test_every_legend_position_renders():
    d = sample()
    frame = final_frame()
    for position in config.LEGEND_POSITIONS:
        s = spec({"styling": {"legend_position": position}})
        rgba = renderer.render_frame_rgba(s, d, frame, 320, 180)
        assert rgba.shape == (180, 320, 4), position


def test_font_family_and_label_size_do_not_crash():
    d = sample()
    frame = final_frame()
    for family in ("DejaVu Sans", "DejaVu Serif"):
        for label_size in (8, 16):
            s = spec({"styling": {"font_family": family, "label_size": label_size}})
            rgba = renderer.render_frame_rgba(s, d, frame, 320, 180)
            assert rgba.shape == (180, 320, 4)


# ---------------------------------------------------------------- 8. render_preview_png

def test_render_preview_png_magic_and_dimensions():
    d = sample()
    s = spec()
    png = renderer.render_preview_png(s, d, 480, 270)
    assert isinstance(png, bytes) and len(png) > 0
    assert png.startswith(PNG_MAGIC)
    width, height = struct.unpack(">II", png[16:24])  # IHDR chunk
    assert (width, height) == (480, 270)


# ---------------------------------------------------------------- 9. determinism

def test_repeated_render_is_deterministic():
    d = sample()
    s = spec({"animation": {"chart_type": "line"}})
    frame = final_frame({"chart_type": "line"})
    a = renderer.render_frame_rgba(s, d, frame, 320, 180)
    b = renderer.render_frame_rgba(s, d, frame, 320, 180)
    assert np.array_equal(a, b)


# ---------------------------------------------------------------- 10. import-safe without GTK

def test_renderer_import_does_not_pull_in_gtk():
    assert "gi" not in sys.modules
    # re-import must not introduce it either
    import importlib
    importlib.reload(renderer)
    assert "gi" not in sys.modules
