"""Regression tests for pie / donut rendering and responsive pie layout.

These pin the fixes for three 2.1 issues:

* re-angling ``ax.pie`` wedges left stale path segments behind, drawing coloured
  slivers and mismatched slice/colour pairs (fixed by rebuilding ``Wedge``
  patches with explicit angles);
* zero-value slices produced labels and hairlines instead of being skipped;
* a fixed square ``Axes`` made pie/donut charts tiny on 16:9 canvases.

Run with the project venv, e.g.:
    /home/vaniels/disks/ssd1/deepseek/animated-charts-venv/bin/python -m pytest tests/test_renderer_pie.py -q
"""

import copy
import math
import os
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

from animated_charts import config, data, renderer  # noqa: E402

RED = "#ff0000"
GREEN = "#00ff00"
BLUE = "#0000ff"
DARK_BACKGROUND = (16, 24, 40)  # config.DEFAULT_STYLING["background"] #101828


# ---------------------------------------------------------------- helpers

def make_data(pairs):
    return data.ChartData(
        title="",
        items=[data.ChartItem(label=label, value=value) for label, value in pairs],
    )


def make_spec(animation=None, styling=None):
    spec = {
        "styling": copy.deepcopy(config.DEFAULT_STYLING),
        "animation": copy.deepcopy(config.DEFAULT_ANIMATION),
    }
    spec["styling"].update(styling or {})
    spec["animation"].update(animation or {})
    return spec


def render(spec, chart_data, frame, width=400, height=400):
    return renderer.render_frame_rgba(
        spec, chart_data, frame, width, height, transparent=True
    )


def final_frame(animation=None):
    spec = make_spec(animation=animation)
    return max(0, renderer.frame_count(spec["animation"]) - 1)


def color_mask(rgba, hex_color):
    red = int(hex_color[1:3], 16)
    green = int(hex_color[3:5], 16)
    blue = int(hex_color[5:7], 16)
    return (
        (rgba[..., 0] == red)
        & (rgba[..., 1] == green)
        & (rgba[..., 2] == blue)
        & (rgba[..., 3] == 255)
    )


def colored_bbox(rgba):
    """Bounding box (x0, y0, x1, y1) of non-transparent pixels, or None."""
    mask = rgba[..., 3] > 0
    rows = np.any(mask, axis=1)
    cols = np.any(mask, axis=0)
    if not rows.any():
        return None
    y0, y1 = np.where(rows)[0][[0, -1]]
    x0, x1 = np.where(cols)[0][[0, -1]]
    return int(x0), int(y0), int(x1), int(y1)


def sample_at_angle(rgba, angle_deg, radius_fraction=0.6):
    """RGB colour at ``radius_fraction`` of the drawn circle at ``angle_deg``.

    ``0`` degrees points right, ``90`` points up (matplotlib convention).
    """
    box = colored_bbox(rgba)
    assert box is not None, "nothing was drawn"
    x0, y0, x1, y1 = box
    center_x = (x0 + x1) / 2.0
    center_y = (y0 + y1) / 2.0
    radius = (x1 - x0) / 2.0
    radians = math.radians(angle_deg)
    x = int(round(center_x + math.cos(radians) * radius * radius_fraction))
    y = int(round(center_y - math.sin(radians) * radius * radius_fraction))
    return tuple(int(value) for value in rgba[y, x, :3])


def hex_rgb(hex_color):
    return (
        int(hex_color[1:3], 16),
        int(hex_color[3:5], 16),
        int(hex_color[5:7], 16),
    )


class FakeFigure:
    """Minimal stand-in for a matplotlib Figure used by the layout helper."""

    def __init__(self, width_inches, height_inches):
        self._size = (width_inches, height_inches)

    def get_size_inches(self):
        return self._size


# ---------------------------------------------------------------- slices

def test_slice_areas_follow_values():
    chart_data = make_data([("A", 50), ("B", 30), ("C", 20)])
    spec = make_spec(
        animation={"chart_type": "pie"},
        styling={
            "colors": {"0": RED, "1": GREEN, "2": BLUE},
            "show_values": False,
            "show_legend": False,
        },
    )
    rgba = render(spec, chart_data, final_frame({"chart_type": "pie"}))
    counts = {
        color: int(color_mask(rgba, color).sum()) for color in (RED, GREEN, BLUE)
    }
    total = sum(counts.values())
    assert total > 10000, counts
    for color, value in ((RED, 50), (GREEN, 30), (BLUE, 20)):
        share = counts[color] / total
        assert abs(share - value / 100.0) < 0.02, (color, share, counts)


def test_clockwise_direction_orientation():
    # 75% slice starting at 90 deg going clockwise covers 90 -> -180.
    chart_data = make_data([("A", 75), ("B", 25)])
    spec = make_spec(
        animation={
            "chart_type": "pie",
            "pie_direction": "cw",
            "start_angle": 90.0,
        },
        styling={
            "colors": {"0": RED, "1": BLUE},
            "show_values": False,
            "show_legend": False,
        },
    )
    rgba = render(spec, chart_data, final_frame({"chart_type": "pie"}))
    assert sample_at_angle(rgba, 60.0) == hex_rgb(RED)
    assert sample_at_angle(rgba, 120.0) == hex_rgb(BLUE)


def test_counterclockwise_direction_orientation():
    chart_data = make_data([("A", 75), ("B", 25)])
    spec = make_spec(
        animation={
            "chart_type": "pie",
            "pie_direction": "ccw",
            "start_angle": 90.0,
        },
        styling={
            "colors": {"0": RED, "1": BLUE},
            "show_values": False,
            "show_legend": False,
        },
    )
    rgba = render(spec, chart_data, final_frame({"chart_type": "pie"}))
    assert sample_at_angle(rgba, 120.0) == hex_rgb(RED)
    assert sample_at_angle(rgba, 60.0) == hex_rgb(BLUE)


def test_zero_slices_are_not_drawn():
    chart_data = make_data([("A", 50), ("B", 0), ("C", 50)])
    spec = make_spec(
        animation={"chart_type": "pie"},
        styling={
            "colors": {"0": RED, "1": GREEN, "2": BLUE},
            "show_values": True,
            "show_legend": False,
        },
    )
    rgba = render(spec, chart_data, final_frame({"chart_type": "pie"}))
    assert int(color_mask(rgba, GREEN).sum()) == 0
    red = int(color_mask(rgba, RED).sum())
    blue = int(color_mask(rgba, BLUE).sum())
    assert red > 0 and blue > 0
    assert abs(red - blue) / (red + blue) < 0.02


# ---------------------------------------------------------------- layout

def test_wide_canvas_fills_vertical_space():
    chart_data = make_data([("A", 35), ("B", 25), ("C", 22), ("D", 18)])
    spec = make_spec(
        animation={"chart_type": "pie"},
        styling={"show_values": False, "show_legend": False},
    )
    rgba = render(spec, chart_data, final_frame({"chart_type": "pie"}), 1200, 675)
    box = colored_bbox(rgba)
    assert box is not None
    x0, y0, x1, y1 = box
    height = y1 - y0
    width = x1 - x0
    assert height > 675 * 0.75, (height, width)
    assert 0.9 < width / height < 1.1, (height, width)


def test_portrait_legend_moves_below_circle():
    portrait = FakeFigure(7.0, 9.0)
    wide = FakeFigure(16.0, 9.0)
    assert renderer._pie_legend_position(
        {"legend_position": "right"}, portrait
    ) == "bottom"
    assert renderer._pie_legend_position({"legend_position": "right"}, wide) == "right"
    assert renderer._pie_legend_position({"legend_position": "left"}, portrait) == "bottom"
    assert renderer._pie_legend_position({"legend_position": "top"}, portrait) == "top"
    assert renderer._pie_legend_position({"legend_position": "bottom"}, wide) == "bottom"


# ---------------------------------------------------------------- background

def test_transparent_and_opaque_backgrounds():
    chart_data = make_data([("A", 50), ("B", 50)])
    animation = {"chart_type": "pie"}
    spec = make_spec(
        animation=animation,
        styling={"show_values": False, "show_legend": False},
    )
    frame = final_frame(animation)

    transparent = render(spec, chart_data, frame)
    assert int(transparent[0, 0, 3]) == 0

    opaque = renderer.render_frame_rgba(
        spec, chart_data, frame, 400, 400, transparent=False
    )
    assert int(opaque[0, 0, 3]) == 255
    assert tuple(int(value) for value in opaque[0, 0, :3]) == DARK_BACKGROUND
    assert int(opaque[..., 3].min()) == 255


# ---------------------------------------------------------------- animation

def test_partial_progress_reveals_part_of_circle():
    animation = {
        "chart_type": "pie",
        "duration": 4.0,
        "easing": "linear",
        "explode": False,
    }
    chart_data = make_data([("A", 60), ("B", 40)])
    spec = make_spec(animation=animation, styling={"show_values": False, "show_legend": False})
    full = int((render(spec, chart_data, final_frame(animation))[..., 3] > 0).sum())
    half_frame = int(round(0.5 * animation["duration"] * renderer.FPS))
    half = int((render(spec, chart_data, half_frame)[..., 3] > 0).sum())
    assert full > 0
    assert 0.42 < half / full < 0.58, (half, full)


def test_donut_keeps_a_transparent_hole():
    chart_data = make_data([("A", 40), ("B", 35), ("C", 25)])
    animation = {"chart_type": "donut"}
    spec = make_spec(animation=animation, styling={"show_values": False, "show_legend": False})
    rgba = render(spec, chart_data, final_frame(animation))
    box = colored_bbox(rgba)
    assert box is not None
    center_x = (box[0] + box[2]) // 2
    center_y = (box[1] + box[3]) // 2
    assert int(rgba[center_y, center_x, 3]) == 0
    radius = (box[2] - box[0]) / 2.0
    ring_x = int(center_x + radius * 0.9)
    assert int(rgba[center_y, ring_x, 3]) == 255


def test_pie_renders_same_colors_for_pie_and_donut():
    chart_data = make_data([("A", 50), ("B", 50)])
    styling = {
        "colors": {"0": RED, "1": BLUE},
        "show_values": False,
        "show_legend": False,
    }
    pie_spec = make_spec(animation={"chart_type": "pie"}, styling=styling)
    donut_spec = make_spec(animation={"chart_type": "donut"}, styling=styling)
    pie = render(pie_spec, chart_data, final_frame({"chart_type": "pie"}))
    donut = render(donut_spec, chart_data, final_frame({"chart_type": "donut"}))
    assert sample_at_angle(pie, 45.0) == hex_rgb(RED)
    assert sample_at_angle(donut, 45.0) == hex_rgb(RED)
    assert sample_at_angle(pie, 135.0) == hex_rgb(BLUE)
    assert sample_at_angle(donut, 135.0) == hex_rgb(BLUE)
