"""Regression tests for the new AniGraph renderer animation features.

Covers:
* easing functions (``renderer._ease``) for every ``config.EASINGS`` entry,
  including overshoot behaviour of ``config.OVERSHOOT_EASINGS``;
* per-element stagger via ``renderer.element_progress``;
* eased frame progress via ``renderer.frame_progress`` with an overshooting
  easing;
* rendering regressions: pie "grow" reveal, per-bar stagger, slice strokes and
  whole-chart stroke (real matplotlib Agg rendering);
* ``renderer.rgba_to_png`` PNG magic bytes.

No GTK, no display, no network: the renderer uses the Agg backend exclusively.
Run with the project venv, e.g.:
    /home/vaniels/disks/ssd1/deepseek/animated-charts-venv/bin/python -m pytest tests/test_renderer_features.py -q
"""

import copy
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

from animated_charts import config, data  # noqa: E402
from animated_charts import renderer  # noqa: E402

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------- helpers

def make_spec(styling_overrides=None, animation_overrides=None):
    """Full spec dict from defaults with deep-merged overrides."""
    spec = {
        "styling": copy.deepcopy(config.DEFAULT_STYLING),
        "animation": copy.deepcopy(config.DEFAULT_ANIMATION),
        "function": copy.deepcopy(config.DEFAULT_FUNCTION),
    }
    spec["styling"].update(copy.deepcopy(styling_overrides or {}))
    spec["animation"].update(copy.deepcopy(animation_overrides or {}))
    return spec


def sample():
    """5 pie-valid items (values sum to 100)."""
    return data.sample_data()


def final_frame(animation_overrides=None):
    """Frame index at 100% progress for the given animation overrides."""
    anim = copy.deepcopy(config.DEFAULT_ANIMATION)
    anim.update(copy.deepcopy(animation_overrides or {}))
    return max(0, renderer.frame_count(anim) - 1)


def differing_fraction(a, b):
    """Fraction of pixels that differ between two RGBA arrays (any channel)."""
    assert a.shape == b.shape
    diff = np.any(a != b, axis=2)
    return float(np.count_nonzero(diff)) / diff.size


# ---------------------------------------------------------------- 1. easing

def test_ease_endpoints_exact():
    for name in config.EASINGS:
        assert abs(renderer._ease(name, 0.0)) < 1e-9, name
        assert abs(renderer._ease(name, 1.0) - 1.0) < 1e-9, name


def test_ease_non_overshooting_stays_in_unit_interval():
    for name in config.EASINGS:
        if name in config.OVERSHOOT_EASINGS:
            continue
        for step in range(21):  # t = 0.00 .. 1.00 step 0.05
            value = renderer._ease(name, step * 0.05)
            assert -1e-9 <= value <= 1.0 + 1e-9, (name, step * 0.05, value)


def test_overshoot_easings_leave_unit_interval():
    # elastic/spring/back must exceed 1.0 somewhere on the 0.05 grid;
    # bounce wobbles around its target but stays within [0, 1] in this
    # implementation, so it is proven non-monotonic instead.
    for name in config.OVERSHOOT_EASINGS:
        values = [renderer._ease(name, step * 0.05) for step in range(21)]
        assert all(-0.4 <= v <= 1.4 for v in values), (name, min(values), max(values))
        if name == "bounce":
            wobble = any(values[i + 1] < values[i] for i in range(len(values) - 1))
            assert wobble, name
        else:
            assert any(v > 1.0 or v < 0.0 for v in values), name


def test_overshoot_easings_bounded_on_fine_grid():
    for name in config.OVERSHOOT_EASINGS:
        for step in range(201):  # t = 0.00 .. 1.00 step 0.005
            value = renderer._ease(name, step * 0.005)
            assert -0.4 <= value <= 1.4, (name, step * 0.005, value)


# ---------------------------------------------------------------- 2. element_progress

def _stagger_anim(stagger):
    return {"duration": 2.0, "hold": 1.0, "stagger": stagger}


def test_element_progress_stagger_orders_elements():
    anim = _stagger_anim(0.4)
    early = [renderer.element_progress(0.1, i, 3, anim) for i in range(3)]
    # element 0 starts first; later elements have not started yet at t=0.1
    assert early[0] > early[1] >= early[2], early
    mid = [renderer.element_progress(0.41, i, 3, anim) for i in range(3)]
    # once all three are running, strict start-order shows through
    assert mid[0] > mid[1] > mid[2] > 0.0, mid


def test_element_progress_endpoints():
    anim = _stagger_anim(0.4)
    for index in range(3):
        assert renderer.element_progress(0.0, index, 3, anim) == 0.0
        assert abs(renderer.element_progress(1.0, index, 3, anim) - 1.0) < 1e-9


def test_element_progress_zero_stagger_is_uniform():
    anim = _stagger_anim(0.0)
    values = [renderer.element_progress(0.37, i, 5, anim) for i in range(5)]
    assert all(v == values[0] for v in values), values
    assert abs(values[0] - 0.37) < 1e-9


def test_element_progress_clamped_and_stagger_capped():
    anim = _stagger_anim(0.4)
    for progress in (-3.0, 0.5, 5.0):
        for index in range(4):
            value = renderer.element_progress(progress, index, 4, anim)
            assert 0.0 <= value <= 1.0, (progress, index, value)
    # huge stagger is capped so the last element still finishes at progress 1
    huge = _stagger_anim(5.0)
    for index in range(6):
        assert abs(renderer.element_progress(1.0, index, 6, huge) - 1.0) < 1e-9


# ---------------------------------------------------------------- 3. frame_progress

def test_frame_progress_elastic_endpoints_and_overshoot():
    anim = {"duration": 2.0, "hold": 1.0, "easing": "elastic"}
    n = renderer.frame_count(anim)
    assert renderer.frame_progress(0, anim) == 0.0
    assert abs(renderer.frame_progress(n - 1, anim) - 1.0) < 1e-6
    mid_values = [renderer.frame_progress(f, anim) for f in range(n)]
    assert any(v > 1.0 for v in mid_values), max(mid_values)


# ---------------------------------------------------------------- 4. rendering

def test_pie_grow_reveal_differs_mid_and_matches_sweep_final():
    d = sample()
    grow = make_spec(animation_overrides={"chart_type": "pie", "pie_reveal": "grow"})
    sweep = make_spec(animation_overrides={"chart_type": "pie", "pie_reveal": "sweep"})
    final = final_frame({"chart_type": "pie", "pie_reveal": "grow"})
    mid = max(1, final // 2)

    grow_final = renderer.render_frame_rgba(grow, d, final, 320, 240)
    assert grow_final.shape == (240, 320, 4)
    assert grow_final.dtype == np.uint8

    grow_mid = renderer.render_frame_rgba(grow, d, mid, 320, 240)
    sweep_final = renderer.render_frame_rgba(sweep, d, final, 320, 240)

    # mid frame must differ from the finished animation
    assert differing_fraction(grow_mid, grow_final) > 0.01
    # ... but the final grow frame is (nearly) the same as the final sweep frame
    assert differing_fraction(grow_final, sweep_final) < 0.06


def test_per_bar_stagger_changes_mid_frame():
    d = sample()
    base = make_spec(animation_overrides={"chart_type": "bar"})
    staggered = make_spec(animation_overrides={"chart_type": "bar", "stagger": 0.5})
    final = final_frame({"chart_type": "bar"})
    mid = max(1, int(final * 0.4))

    frame_plain = renderer.render_frame_rgba(base, d, mid, 320, 240)
    frame_staggered = renderer.render_frame_rgba(staggered, d, mid, 320, 240)

    differing = int(np.count_nonzero(np.any(frame_plain != frame_staggered, axis=2)))
    assert differing >= 2000, differing


def test_slice_strokes_visible_on_final_pie():
    d = sample()
    plain = make_spec(
        animation_overrides={"chart_type": "pie"},
        styling_overrides={"slice_stroke_width": 0.0},
    )
    stroked = make_spec(
        animation_overrides={"chart_type": "pie"},
        styling_overrides={"slice_stroke_width": 4.0,
                           "slice_stroke_color": "#ffffff"},
    )
    final = final_frame({"chart_type": "pie"})

    frame_plain = renderer.render_frame_rgba(plain, d, final, 320, 240)
    frame_stroked = renderer.render_frame_rgba(stroked, d, final, 320, 240)

    differing = int(np.count_nonzero(np.any(frame_plain != frame_stroked, axis=2)))
    assert differing >= 300, differing

    # white stroke pixels exist near the pie outer edge and are absent without
    # strokes: count bright pixels in each image; the stroked render must have
    # strictly more of them.
    def bright_count(frame):
        rgb = frame[:, :, :3].astype(np.int32)
        return int(np.count_nonzero(np.all(rgb > 230, axis=2)))

    assert bright_count(frame_stroked) > bright_count(frame_plain)


def test_whole_chart_stroke_yellow_pixels():
    d = sample()
    base = make_spec(
        animation_overrides={"chart_type": "pie"},
        styling_overrides={"chart_stroke_width": 0.0},
    )
    stroked = make_spec(
        animation_overrides={"chart_type": "pie"},
        styling_overrides={"chart_stroke_width": 3.0,
                           "chart_stroke_color": "#fbbf24"},
    )
    final = final_frame({"chart_type": "pie"})

    frame_base = renderer.render_frame_rgba(base, d, final, 320, 240)
    frame_stroked = renderer.render_frame_rgba(stroked, d, final, 320, 240)

    def near_stroke_color(frame):
        # tight match against the exact stroke colour #fbbf24 = (251, 191, 36)
        rgb = frame[:, :, :3].astype(np.int32)
        dist = (np.abs(rgb[:, :, 0] - 251) + np.abs(rgb[:, :, 1] - 191)
                + np.abs(rgb[:, :, 2] - 36))
        return dist < 40

    yellow_stroked = near_stroke_color(frame_stroked)
    assert int(np.count_nonzero(yellow_stroked)) >= 50
    # the same pixels must not carry the stroke colour when the stroke is off
    assert not np.any(yellow_stroked & near_stroke_color(frame_base))


def test_rgba_to_png_magic():
    rgba = np.zeros((8, 6, 4), dtype=np.uint8)
    rgba[:, :, 3] = 255
    png = renderer.rgba_to_png(rgba)
    assert isinstance(png, bytes)
    assert png.startswith(PNG_MAGIC)


def test_render_frame_rgba_shape_and_dtype():
    d = sample()
    spec = make_spec(animation_overrides={"chart_type": "pie"})
    frame = renderer.render_frame_rgba(spec, d, final_frame({"chart_type": "pie"}),
                                       320, 240)
    assert frame.shape == (240, 320, 4)
    assert frame.dtype == np.uint8


def test_renderer_import_does_not_pull_in_gtk():
    assert "gi" not in sys.modules
