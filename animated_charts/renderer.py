"""Matplotlib frame renderer for animated charts (Agg backend, no GTK imports).

Every render call is self-contained: a fresh :class:`Figure` is created, drawn,
copied to a numpy RGBA array and released.  A module-level lock serialises
rendering so preview workers and export workers can share the process without
touching matplotlib from two threads at once.

``spec`` is a dict with two sub-dicts::

    {"styling": {...}, "animation": {...}}

``data`` is :class:`animated_charts.data.ChartData` (duck-typed: ``.title`` and
``.items`` with ``.label``/``.value``/``.color``).
"""

from __future__ import annotations

import io
import math
import threading

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Wedge

from . import palettes

FPS = 30
DPI = 100

_RENDER_LOCK = threading.Lock()


# ---------------------------------------------------------------- easing

def _ease(name: str, t: float) -> float:
    t = max(0.0, min(1.0, float(t)))
    if name == "ease_in":
        return t * t
    if name == "ease_out":
        return 1.0 - (1.0 - t) ** 2
    if name == "ease_in_out":
        return 3.0 * t * t - 2.0 * t * t * t
    if name == "cubic":
        return t ** 3
    if name == "bounce":
        n1, d1 = 7.5625, 2.75
        if t < 1 / d1:
            return n1 * t * t
        if t < 2 / d1:
            t -= 1.5 / d1
            return n1 * t * t + 0.75
        if t < 2.5 / d1:
            t -= 2.25 / d1
            return n1 * t * t + 0.9375
        t -= 2.625 / d1
        return n1 * t * t + 0.984375
    return t


def _duration(animation: dict) -> float:
    try:
        value = float(animation.get("duration", 2.0))
    except (TypeError, ValueError):
        value = 2.0
    return max(0.0, value)


def _hold(animation: dict) -> float:
    try:
        value = float(animation.get("hold", 1.0))
    except (TypeError, ValueError):
        value = 1.0
    return max(0.0, value)


def frame_count(animation: dict) -> int:
    """Total number of frames for one playback cycle."""

    total_seconds = _duration(animation) + _hold(animation)
    return max(1, int(round(total_seconds * FPS)))


def frame_progress(frame: int, animation: dict) -> float:
    """Eased animation progress (0..1) for a frame index, accounting for hold."""

    duration = _duration(animation)
    if duration <= 0:
        return 1.0
    raw = max(0.0, float(frame)) / FPS
    progress = min(1.0, raw / duration)
    return _ease(str(animation.get("easing", "linear")), progress)


def raw_progress(frame: int, animation: dict) -> float:
    duration = _duration(animation)
    if duration <= 0:
        return 1.0
    return min(1.0, max(0.0, float(frame)) / FPS / duration)


# ---------------------------------------------------------------- helpers

def _value_text(value: float) -> str:
    value = float(value)
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.1f}"


def _font_size(base, scale: float, minimum: float = 5.0) -> float:
    try:
        value = float(base)
    except (TypeError, ValueError):
        value = 12.0
    return max(minimum, value * scale)


def _set_tick_fonts(ax, family: str, size: float, color: str) -> None:
    ax.tick_params(axis="both", labelsize=size, colors=color)
    for label in list(ax.get_xticklabels()) + list(ax.get_yticklabels()):
        label.set_fontfamily(family)
        label.set_color(color)


def _legend(ax, style: dict, handles, labels, ncol: int = 1) -> None:
    if not style.get("show_legend", True) or not handles:
        return
    position = str(style.get("legend_position", "right"))
    anchors = {
        "right": dict(bbox_to_anchor=(1.02, 1.0), loc="upper left"),
        "left": dict(bbox_to_anchor=(-0.02, 1.0), loc="upper right"),
        "bottom": dict(bbox_to_anchor=(0.5, -0.16), loc="upper center"),
        "top": dict(bbox_to_anchor=(0.5, 1.02), loc="lower center"),
    }
    kwargs = dict(
        handles=handles,
        labels=labels,
        frameon=False,
        fontsize=_font_size(style.get("label_size", 12), 0.85, 6.0),
        ncol=ncol,
        labelcolor=style.get("fg", "#000000"),
    )
    kwargs.update(anchors.get(position, anchors["right"]))
    ax.legend(**kwargs)


def _layout(fig, style: dict, chart_type: str, has_title: bool) -> None:
    legend_position = str(style.get("legend_position", "right"))
    show_legend = bool(style.get("show_legend", True))
    left, right = 0.10, 0.97
    top = 0.86 if has_title else 0.95
    bottom = 0.14
    if show_legend:
        if legend_position == "right":
            right = 0.80
        elif legend_position == "left":
            left = 0.24
        elif legend_position == "bottom":
            bottom = 0.26
        elif legend_position == "top":
            top -= 0.10
    if chart_type == "barh":
        left = max(left, 0.16)
    fig.subplots_adjust(left=left, right=right, top=top, bottom=bottom)


def _new_figure(width: int, height: int, style: dict, transparent: bool | None):
    width = max(80, int(width))
    height = max(60, int(height))
    fig = Figure(figsize=(width / DPI, height / DPI), dpi=DPI)
    fig.patch.set_alpha(0.0)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    if transparent is None:
        transparent = bool(style.get("background_transparent", False))
    if transparent:
        fig.patch.set_facecolor((0, 0, 0, 0))
        ax.set_facecolor((0, 0, 0, 0))
    else:
        background = style.get("background") or "#101828"
        fig.patch.set_facecolor(background)
        fig.patch.set_alpha(1.0)
        ax.set_facecolor(background)
        ax.patch.set_alpha(1.0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color(style.get("grid", "#374151"))
    ax.spines["bottom"].set_color(style.get("grid", "#374151"))
    ax.grid(True, color=style.get("grid", "#374151"), linewidth=0.6, alpha=0.35)
    ax.set_axisbelow(True)
    return fig, canvas, ax


def _title(ax, data, style: dict, scale: float, alpha: float = 1.0) -> None:
    title = getattr(data, "title", "") or ""
    if title:
        ax.set_title(
            title,
            fontsize=_font_size(style.get("title_size", 20), scale),
            color=style.get("fg", "#ffffff"),
            fontfamily=style.get("font_family", "DejaVu Sans"),
            pad=14,
            alpha=alpha,
        )


# ---------------------------------------------------------------- chart types

def _draw_bar(ax, data, style, animation, progress, scale) -> None:
    colors = palettes.item_colors(data.items, style)
    labels = [item.label for item in data.items]
    values = [max(0.0, float(item.value)) for item in data.items]
    positions = np.arange(len(values))
    heights = [value * progress for value in values]
    bars = ax.bar(positions, heights, color=colors, width=0.62, zorder=3)
    ax.set_xticks(positions)
    ax.set_xticklabels(labels, rotation=0)
    fg = style.get("fg", "#ffffff")
    _set_tick_fonts(ax, style.get("font_family", "DejaVu Sans"),
                    _font_size(style.get("label_size", 12), scale), fg)
    ymax = max(values) * 1.22 if values else 1.0
    ax.set_ylim(0, max(ymax, 1.0))
    ax.tick_params(axis="y", colors=style.get("muted", "#9ca3af"))
    if style.get("show_values", True):
        alpha = max(0.0, min(1.0, (progress - 0.25) / 0.75))
        ax.bar_label(
            bars,
            labels=[_value_text(value) for value in values],
            padding=3,
            fontsize=_font_size(style.get("value_size", 11), scale),
            color=fg,
            alpha=alpha,
        )
    _legend(ax, style, bars, labels, ncol=min(3, max(1, len(labels))))


def _draw_barh(ax, data, style, animation, progress, scale) -> None:
    colors = palettes.item_colors(data.items, style)
    labels = [item.label for item in data.items]
    values = [max(0.0, float(item.value)) for item in data.items]
    positions = np.arange(len(values))
    widths = [value * progress for value in values]
    bars = ax.barh(positions, widths, color=colors, height=0.62, zorder=3)
    ax.set_yticks(positions)
    ax.set_yticklabels(labels)
    fg = style.get("fg", "#ffffff")
    _set_tick_fonts(ax, style.get("font_family", "DejaVu Sans"),
                    _font_size(style.get("label_size", 12), scale), fg)
    xmax = max(values) * 1.22 if values else 1.0
    ax.set_xlim(0, max(xmax, 1.0))
    ax.tick_params(axis="x", colors=style.get("muted", "#9ca3af"))
    ax.grid(True, axis="x", color=style.get("grid", "#374151"), linewidth=0.6, alpha=0.35)
    ax.grid(False, axis="y")
    if style.get("show_values", True):
        alpha = max(0.0, min(1.0, (progress - 0.25) / 0.75))
        ax.bar_label(
            bars,
            labels=[_value_text(value) for value in values],
            padding=3,
            fontsize=_font_size(style.get("value_size", 11), scale),
            color=fg,
            alpha=alpha,
        )
    _legend(ax, style, bars, labels, ncol=1)


def _draw_line(ax, data, style, animation, progress, scale) -> None:
    colors = palettes.item_colors(data.items, style)
    labels = [item.label for item in data.items]
    values = [max(0.0, float(item.value)) for item in data.items]
    xs = np.arange(len(values), dtype=float)
    ys = np.asarray(values, dtype=float)
    ymax = float(ys.max()) if len(ys) else 1.0
    ax.set_ylim(0, max(ymax * 1.22, 1.0))
    ax.set_xlim(-0.4, max(len(values) - 0.6, 0.6))
    ax.set_xticks(xs)
    ax.set_xticklabels(labels)
    fg = style.get("fg", "#ffffff")
    _set_tick_fonts(ax, style.get("font_family", "DejaVu Sans"),
                    _font_size(style.get("label_size", 12), scale), fg)
    ax.tick_params(axis="y", colors=style.get("muted", "#9ca3af"))
    if len(values) == 0:
        return
    color = colors[0] if colors else "#38bdf8"
    # partial polyline: reveal ``progress`` of the path length
    visible = progress * (len(values) - 1)
    last = int(math.floor(visible))
    remainder = visible - last
    plot_x = list(xs[: last + 1])
    plot_y = list(ys[: last + 1])
    if last < len(values) - 1:
        plot_x.append(xs[last] + remainder)
        plot_y.append(ys[last] + (ys[last + 1] - ys[last]) * remainder)
    line, = ax.plot(plot_x, plot_y, color=color, linewidth=2.6,
                    marker="o", markersize=5.5, zorder=3, label=labels[0] if labels else "")
    # fill under the revealed path
    if len(plot_x) > 1:
        ax.fill_between(plot_x, plot_y, color=color, alpha=0.14, zorder=2)
    if style.get("show_values", True):
        alpha = max(0.0, min(1.0, (progress - 0.4) / 0.6))
        for x, y, value in zip(xs, ys, values):
            ax.annotate(_value_text(value), (x, y), textcoords="offset points",
                        xytext=(0, 10), ha="center",
                        fontsize=_font_size(style.get("value_size", 11), scale),
                        color=fg, alpha=alpha)
    _legend(ax, style, [line], [labels[0]] if labels else [])


def _pie_geometry(animation: dict, progress: float):
    start = float(animation.get("start_angle", 90.0))
    sweep = 360.0 * progress
    direction = str(animation.get("pie_direction", "cw"))
    delta = -sweep if direction == "cw" else sweep
    return start, delta


def _draw_pie(ax, data, style, animation, progress, scale, donut: bool) -> None:
    colors = palettes.item_colors(data.items, style)
    values = [max(0.0, float(item.value)) for item in data.items]
    total = sum(values) or 1.0
    fg = style.get("fg", "#ffffff")
    start, delta = _pie_geometry(animation, progress)
    explode = []
    if animation.get("explode", False) and progress >= 0.995:
        explode = [0.06] * len(values)
    else:
        explode = [0.0] * len(values)
    wedges, _texts = ax.pie(
        values,
        colors=colors,
        startangle=start,
        counterclock=(delta >= 0),
        explode=explode,
        wedgeprops={"width": 0.42, "edgecolor": style.get("background") or "none",
                    "linewidth": 1.0} if donut else {"linewidth": 0.6,
                                                     "edgecolor": style.get("background") or "none"},
        radius=1.0,
        normalize=True,
    )
    ax.set_aspect("equal")
    # wedge sweep is controlled by drawing only the animated fraction:
    # ``ax.pie`` draws full circles, so re-angle each wedge afterwards.
    angle = start
    for wedge, value in zip(wedges, values):
        span = 360.0 * (value / total) * (1.0 if progress >= 1.0 else progress)
        wedge.set_theta1(angle)
        wedge.set_theta2(angle + (-span if delta < 0 else span))
        if donut:
            wedge.set_width(0.42)
        angle += -span if delta < 0 else span
    ax.set_axis_off()
    if style.get("show_values", True):
        alpha = max(0.0, min(1.0, (progress - 0.25) / 0.75))
        angle = start
        for value in values:
            span = 360.0 * (value / total) * (1.0 if progress >= 1.0 else progress)
            mid = math.radians(angle + (-span / 2.0 if delta < 0 else span / 2.0))
            radius = 0.62 if donut else 0.70
            ax.text(radius * math.cos(mid), radius * math.sin(mid), _value_text(value),
                    ha="center", va="center",
                    fontsize=_font_size(style.get("value_size", 11), scale),
                    color=fg, alpha=alpha)
            angle += -span if delta < 0 else span
    _legend(ax, style, wedges, [item.label for item in data.items],
            ncol=1 if str(style.get("legend_position", "right")) != "bottom" else 2)


# ---------------------------------------------------------------- public API

def render_frame_rgba(spec: dict, data, frame: int, width: int, height: int,
                      transparent: bool | None = None) -> np.ndarray:
    """Render one animation frame and return an ``(H, W, 4)`` uint8 RGBA array."""

    styling = dict(spec.get("styling") or {})
    animation = dict(spec.get("animation") or {})
    style = palettes.resolve_style(styling)
    chart_type = str(animation.get("chart_type", "bar"))
    progress = frame_progress(int(frame), animation)
    scale = max(0.6, float(height) / 720.0)

    with _RENDER_LOCK:
        fig, canvas, ax = _new_figure(width, height, style, transparent)
        try:
            has_title = bool(getattr(data, "title", ""))
            if chart_type == "barh":
                _layout(fig, style, chart_type, has_title)
                _draw_barh(ax, data, style, animation, progress, scale)
            elif chart_type == "line":
                _layout(fig, style, chart_type, has_title)
                _draw_line(ax, data, style, animation, progress, scale)
            elif chart_type in ("pie", "donut"):
                _layout(fig, style, chart_type, has_title)
                _draw_pie(ax, data, style, animation, progress, scale,
                          donut=(chart_type == "donut"))
            else:
                _layout(fig, style, chart_type, has_title)
                _draw_bar(ax, data, style, animation, progress, scale)
            _title(ax, data, style, scale)
            canvas.draw()
            rgba = np.asarray(canvas.buffer_rgba()).copy()
        finally:
            fig.clear()
    return rgba


def render_preview_png(spec: dict, data, width: int, height: int,
                       transparent: bool | None = None) -> bytes:
    """Render the final frame as PNG bytes (for the GTK static preview)."""

    animation = dict(spec.get("animation") or {})
    frame = max(0, frame_count(animation) - 1)
    rgba = render_frame_rgba(spec, data, frame, width, height, transparent=transparent)
    return rgba_to_png(rgba)


def rgba_to_png(rgba: np.ndarray) -> bytes:
    """Encode an RGBA numpy array as PNG using matplotlib's image writer."""

    import matplotlib.image as mimage

    buffer = io.BytesIO()
    mimage.imsave(buffer, np.asarray(rgba), format="png")
    return buffer.getvalue()
