"""Matplotlib frame renderer for animated charts (Agg backend, no GTK imports).

Every render call is self-contained: a fresh :class:`Figure` is created, drawn,
copied to a numpy RGBA array and released.  A module-level lock serialises
rendering so preview workers and export workers can share the process without
touching matplotlib from two threads at once.

``spec`` is a dict with three sub-dicts::

    {"styling": {...}, "animation": {...}, "function": {...}}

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
from matplotlib.patches import Circle, Patch, Wedge
from matplotlib.ticker import FuncFormatter

from . import formatting, functions, palettes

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
    if name in ("elastic", "spring", "back"):
        if t <= 0.0:
            return 0.0
        if t >= 1.0:
            return 1.0
        if name == "elastic":
            # classic ease-out elastic: a few decaying overshoots
            c4 = (2.0 * math.pi) / 3.0
            return math.pow(2.0, -10.0 * t) * math.sin((t * 10.0 - 0.75) * c4) + 1.0
        if name == "spring":
            # damped spring settling on 1, with a couple of small bounces
            return 1.0 - math.exp(-5.5 * t) * math.cos(11.0 * t)
        # back easing: overshoot first, then settle
        c1 = 1.70158
        c3 = c1 + 1.0
        return 1.0 + c3 * (t - 1.0) ** 3 + c1 * (t - 1.0) ** 2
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


def _stagger_seconds(animation: dict) -> float:
    """Configured delay between two consecutive elements (0 = all together)."""

    try:
        value = float(animation.get("stagger", 0.0))
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(5.0, value))


def element_progress(progress: float, index: int, count: int,
                     animation: dict) -> float:
    """Progress of element ``index`` when elements start one after another.

    ``progress`` is the global eased progress.  With a stagger delay of ``d``
    seconds every element starts ``d`` seconds after the previous one, so the
    individual element curves still fit into the configured duration (the last
    elements animate faster instead of extending the clip).
    """

    if count <= 1:
        return progress
    stagger = _stagger_seconds(animation)
    if stagger <= 0.0:
        return progress
    duration = max(_duration(animation), 0.1)
    # Never spend more than 95% of the animation on the delays.
    stagger = min(stagger, duration * 0.95 / (count - 1))
    offset = index * stagger / duration
    span = max(0.05, 1.0 - (count - 1) * stagger / duration)
    local = (float(progress) - offset) / span
    return max(0.0, min(1.0, local))


# ---------------------------------------------------------------- helpers

def _value_text(value: float, style: dict) -> str:
    """Format a data value according to the styling settings."""

    return formatting.format_value(value, style)


def _font_family(style: dict) -> str:
    """Concrete font family for matplotlib (``System`` -> matplotlib default)."""

    family = str(style.get("font_family") or "DejaVu Sans").strip()
    if not family or family.lower() == "system":
        return "DejaVu Sans"
    return family


def _title_font_family(style: dict) -> str:
    """Title font family override (empty setting = inherit the base family)."""

    override = str(style.get("title_font_family") or "").strip()
    if not override:
        return _font_family(style)
    if override.lower() == "system":
        return "DejaVu Sans"
    return override


def _value_weight(style: dict) -> str:
    return "bold" if bool(style.get("value_bold", False)) else "normal"


def _safe_float(value, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return float(default)
    return result if math.isfinite(result) else float(default)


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


def _legend(ax, style: dict, handles, labels, ncol: int = 1,
            scale: float = 1.0) -> None:
    if not style.get("show_legend", True) or not handles:
        return
    position = str(style.get("legend_position", "right"))
    anchors = {
        "right": dict(bbox_to_anchor=(1.02, 1.0), loc="upper left"),
        "left": dict(bbox_to_anchor=(-0.02, 1.0), loc="upper right"),
        "bottom": dict(bbox_to_anchor=(0.5, -0.10), loc="upper center"),
        "top": dict(bbox_to_anchor=(0.5, 1.02), loc="lower center"),
    }
    legend_base = style.get("legend_size", style.get("label_size", 12))
    fontsize = max(6.0, _font_size(legend_base, scale, 6.0) * 0.9)
    kwargs = dict(
        handles=handles,
        labels=labels,
        frameon=False,
        fontsize=fontsize,
        ncol=ncol,
        labelcolor=style.get("fg", "#000000"),
        borderaxespad=0.6,
    )
    kwargs.update(anchors.get(position, anchors["right"]))
    ax.legend(**kwargs)


def _layout(fig, style: dict, chart_type: str, has_title: bool,
            has_subtitle: bool = False) -> None:
    legend_position = str(style.get("legend_position", "right"))
    show_legend = bool(style.get("show_legend", True))
    left, right = 0.10, 0.97
    top = 0.86 if has_title else 0.95
    if has_subtitle:
        top = max(0.72, top - 0.06)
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
    elif chart_type == "function":
        left = max(left, 0.13)
        if style.get("x_axis_label") or style.get("y_axis_label"):
            left = max(left, 0.15)
            bottom = max(bottom, 0.18)
    fig.subplots_adjust(left=left, right=right, top=top, bottom=bottom)


def _pie_legend_position(style: dict, fig) -> str:
    """Pick a legend anchor that fits the current figure aspect.

    A left/right legend needs a wide side band; on near-square or portrait
    canvases (e.g. the 700x900 minimum window) it would be clipped, so pie and
    donut charts move it below the circle instead.
    """

    position = str(style.get("legend_position", "right"))
    if position in ("left", "right"):
        try:
            fig_w, fig_h = fig.get_size_inches()
        except Exception:
            return position
        if fig_h and fig_w / fig_h < 1.35:
            return "bottom"
    return position


def _layout_pie(fig, style: dict, has_title: bool,
                has_subtitle: bool = False) -> None:
    """Place a square, centred axes for pie/donut leaving room for the legend.

    Unlike :func:`_layout` this does not start from fixed ``subplots_adjust``
    fractions of the whole figure: pies are square, so on wide 16:9 canvases the
    old margins wasted most of the width and left the pie tiny and off-centre.
    """

    fig_w, fig_h = fig.get_size_inches()
    legend_position = _pie_legend_position(style, fig)
    show_legend = bool(style.get("show_legend", True))
    top = 0.10 if has_title else 0.03
    if has_title and has_subtitle:
        top = 0.15
    elif has_subtitle:
        top = 0.06
    bottom = 0.04
    if show_legend:
        if legend_position == "bottom":
            bottom = 0.16
        elif legend_position == "top":
            top = max(top, 0.12) + 0.05
    # Square that fits into the remaining band after title/legend reserves.
    avail_w = max(0.05, 0.96) * fig_w
    avail_h = max(0.05, 1.0 - top - bottom) * fig_h
    side = min(avail_w, avail_h)
    width_frac = side / fig_w
    height_frac = side / fig_h
    x0 = (1.0 - width_frac) / 2.0
    y0 = bottom + (1.0 - top - bottom - height_frac) / 2.0
    ax = fig.gca()
    ax.set_position([x0, y0, width_frac, height_frac])
    ax.set_axis_off()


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


def _title(ax, data, style: dict, scale: float, alpha: float = 1.0,
           has_subtitle: bool = False) -> None:
    title = getattr(data, "title", "") or ""
    if title:
        ax.set_title(
            title,
            fontsize=_font_size(style.get("title_size", 20), scale),
            color=style.get("fg", "#ffffff"),
            fontfamily=_title_font_family(style),
            fontweight="bold" if bool(style.get("title_bold", True)) else "normal",
            pad=26 if has_subtitle else 14,
            alpha=alpha,
        )


def _subtitle(ax, style: dict, scale: float) -> None:
    subtitle = str(style.get("subtitle") or "")
    if not subtitle:
        return
    ax.annotate(
        subtitle,
        xy=(0.5, 1.0), xycoords="axes fraction", xytext=(0, 6),
        textcoords="offset points", ha="center", va="bottom",
        fontsize=_font_size(style.get("subtitle_size", 13), scale, 6.0),
        color=style.get("muted", "#9ca3af"), fontfamily=_font_family(style),
    )


def _axis_labels(ax, style: dict, scale: float) -> None:
    family = _font_family(style)
    size = _font_size(style.get("label_size", 12), scale, 6.0)
    color = style.get("muted", "#9ca3af")
    x_label = str(style.get("x_axis_label") or "")
    y_label = str(style.get("y_axis_label") or "")
    if x_label:
        ax.set_xlabel(x_label, fontsize=size, color=color, fontfamily=family)
    if y_label:
        ax.set_ylabel(y_label, fontsize=size, color=color, fontfamily=family)


# ---------------------------------------------------------------- chart types

def _draw_bar(ax, data, style, animation, progress, scale) -> None:
    colors = palettes.item_colors(data.items, style)
    labels = [item.label for item in data.items]
    values = [max(0.0, float(item.value)) for item in data.items]
    positions = np.arange(len(values))
    heights = [value * element_progress(progress, index, len(values), animation)
               for index, value in enumerate(values)]
    bars = ax.bar(positions, heights, color=colors, width=0.62, zorder=3)
    ax.set_xticks(positions)
    ax.set_xticklabels(labels, rotation=0)
    fg = style.get("fg", "#ffffff")
    _set_tick_fonts(ax, _font_family(style),
                    _font_size(style.get("label_size", 12), scale), fg)
    ymax = max(values) * 1.22 if values else 1.0
    ax.set_ylim(0, max(ymax, 1.0))
    ax.tick_params(axis="y", colors=style.get("muted", "#9ca3af"))
    if style.get("show_values", True):
        alpha = max(0.0, min(1.0, (progress - 0.25) / 0.75))
        ax.bar_label(
            bars,
            labels=[_value_text(value, style) for value in values],
            padding=3,
            fontsize=_font_size(style.get("value_size", 11), scale),
            color=fg,
            fontweight=_value_weight(style),
            alpha=alpha,
        )
    _legend(ax, style, bars, labels, ncol=_side_legend_ncol(style, labels), scale=scale)


def _side_legend_ncol(style: dict, labels) -> int:
    """Side legends stack vertically; top/bottom legends use columns."""

    if str(style.get("legend_position", "right")) in ("left", "right"):
        return 1
    return min(3, max(1, len(labels)))


def _draw_barh(ax, data, style, animation, progress, scale) -> None:
    colors = palettes.item_colors(data.items, style)
    labels = [item.label for item in data.items]
    values = [max(0.0, float(item.value)) for item in data.items]
    positions = np.arange(len(values))
    widths = [value * element_progress(progress, index, len(values), animation)
              for index, value in enumerate(values)]
    bars = ax.barh(positions, widths, color=colors, height=0.62, zorder=3)
    ax.set_yticks(positions)
    ax.set_yticklabels(labels)
    fg = style.get("fg", "#ffffff")
    _set_tick_fonts(ax, _font_family(style),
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
            labels=[_value_text(value, style) for value in values],
            padding=3,
            fontsize=_font_size(style.get("value_size", 11), scale),
            color=fg,
            fontweight=_value_weight(style),
            alpha=alpha,
        )
    _legend(ax, style, bars, labels, ncol=_side_legend_ncol(style, labels),
            scale=scale)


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
    _set_tick_fonts(ax, _font_family(style),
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
            ax.annotate(_value_text(value, style), (x, y), textcoords="offset points",
                        xytext=(0, 10), ha="center",
                        fontsize=_font_size(style.get("value_size", 11), scale),
                        color=fg, fontweight=_value_weight(style), alpha=alpha)
    _legend(ax, style, [line], [labels[0]] if labels else [],
            ncol=_side_legend_ncol(style, labels), scale=scale)


def _tick_formatter(style: dict):
    decimals = style.get("number_decimals")

    def _format(value, _position):
        return formatting.format_number(value, decimals)

    return FuncFormatter(_format)


def _draw_function_markers(ax, func: dict, style: dict, expression: str,
                           x_min: float, x_max: float, samples: int,
                           scale: float) -> None:
    """Scatter marked points and their faint dash-dotted projection lines."""

    markers = func.get("markers") or []
    if not markers:
        return
    fg = style.get("fg", "#ffffff")
    family = _font_family(style)
    size = _font_size(style.get("value_size", 11), scale, 6.0)
    palette = style.get("palette") or palettes.get_palette("Vivid")
    point_color = palette[0] if palette else fg
    y_low = float(ax.get_ylim()[0])
    guide_lines = bool(func.get("guide_lines", True))
    show_labels = bool(func.get("show_point_labels", True))
    for index, marker in enumerate(list(markers)[:functions.MAX_MARKERS]):
        try:
            x_value = float(marker)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(x_value):
            continue
        try:
            y_value = functions.evaluate_point(expression, x_value)
        except Exception:
            continue
        if y_value is None:
            continue
        if guide_lines:
            # barely visible dash-dotted guides from the point down to the
            # x axis and across to the y axis
            ax.plot([x_value, x_value], [y_value, y_low], linestyle="-.",
                    linewidth=0.8, color=fg, alpha=0.18, zorder=2)
            ax.plot([x_min, x_value], [y_value, y_value], linestyle="-.",
                    linewidth=0.8, color=fg, alpha=0.18, zorder=2)
        ax.scatter([x_value], [y_value], s=max(30.0, 90.0 * scale), color=fg,
                   edgecolors=point_color, linewidths=1.6, zorder=5)
        if show_labels:
            ax.annotate("ABCDEFGHIJKL"[index % 12], (x_value, y_value),
                        textcoords="offset points", xytext=(7, 7),
                        fontsize=size, color=fg, fontfamily=family,
                        fontweight="bold", zorder=6)


def _draw_function(ax, data, style, animation, func: dict, progress: float,
                   scale: float) -> None:
    """Draw one or more y=f(x) curves with optional markers and area fill."""

    fg = style.get("fg", "#ffffff")
    muted = style.get("muted", "#9ca3af")
    family = _font_family(style)
    value_size = _font_size(style.get("value_size", 11), scale, 6.0)
    expressions = [str(expression).strip()
                   for expression in (func.get("expressions") or [])]
    expressions = [expression for expression in expressions
                   if expression][:functions.MAX_EXPRESSIONS]
    if not expressions:
        ax.set_axis_off()
        ax.text(0.5, 0.5, "No expression", transform=ax.transAxes,
                ha="center", va="center", color=muted, fontfamily=family,
                fontsize=_font_size(style.get("title_size", 20), scale, 8.0))
        return
    x_min = _safe_float(func.get("x_min"), -2.0 * math.pi)
    x_max = _safe_float(func.get("x_max"), 2.0 * math.pi)
    if x_max <= x_min:
        x_min, x_max = -2.0 * math.pi, 2.0 * math.pi
    samples = int(_safe_float(func.get("samples"), 400.0))
    samples = max(functions.MIN_SAMPLES, min(functions.MAX_SAMPLES, samples))
    palette = style.get("palette") or palettes.get_palette("Vivid")
    overrides = style.get("colors") or []
    area_fill = bool(func.get("area_fill", False))
    visible_x = x_min + (x_max - x_min) * max(0.0, min(1.0, progress))

    def _series_color(index: int) -> str:
        if index < len(overrides) and overrides[index]:
            return str(overrides[index])
        return palette[index % len(palette)]

    handles, labels, finite = [], [], []
    for index, expression in enumerate(expressions):
        try:
            xs, ys = functions.evaluate_series(expression, x_min, x_max, samples)
        except Exception:
            continue
        if not xs:
            continue
        color = _series_color(index)
        x_values = np.asarray(xs, dtype=float)
        y_values = np.asarray(
            [np.nan if value is None else value for value in ys], dtype=float)
        revealed = np.where(x_values <= visible_x + 1e-12, y_values, np.nan)
        line, = ax.plot(x_values, revealed, color=color, linewidth=2.6,
                        zorder=3, label=expression)
        if area_fill:
            ax.fill_between(x_values, revealed, 0.0, color=color, alpha=0.15,
                            zorder=2)
        handles.append(line)
        labels.append(expression)
        finite.extend(value for value in y_values if np.isfinite(value))
    if not handles:
        ax.set_axis_off()
        ax.text(0.5, 0.5, "No valid expression", transform=ax.transAxes,
                ha="center", va="center", color=muted, fontfamily=family,
                fontsize=_font_size(style.get("title_size", 20), scale, 8.0))
        return

    ax.set_xlim(x_min, x_max)
    finite = finite or [0.0, 1.0]
    low, high = min(finite), max(finite)
    if math.isclose(low, high):
        low -= 1.0
        high += 1.0
    padding = (high - low) * 0.12
    ax.set_ylim(low - padding, high + padding)
    if low - padding < 0.0 < high + padding:
        ax.axhline(0.0, color=style.get("grid", "#374151"), linewidth=0.8,
                   alpha=0.45, zorder=1)
    ax.xaxis.set_major_formatter(_tick_formatter(style))
    ax.yaxis.set_major_formatter(_tick_formatter(style))
    _set_tick_fonts(ax, family,
                    _font_size(style.get("label_size", 12), scale), fg)
    ax.tick_params(axis="y", colors=muted)

    if bool(func.get("markers_enabled", True)):
        _draw_function_markers(ax, func, style, expressions[0], x_min, x_max,
                               samples, scale)
    _legend(ax, style, handles, labels, ncol=_side_legend_ncol(style, labels),
            scale=scale)


def _pie_reveal(animation: dict) -> str:
    mode = str(animation.get("pie_reveal", "sweep"))
    return mode if mode in ("sweep", "grow") else "sweep"


def _pie_geometry(animation: dict) -> tuple[float, float]:
    start = _safe_float(animation.get("start_angle", 90.0), 90.0)
    direction = str(animation.get("pie_direction", "cw"))
    return start, (-1.0 if direction == "cw" else 1.0)


def _stroke_settings(style: dict) -> tuple[str, float]:
    """Resolved slice edge color/width; an empty color means "automatic"."""

    width = max(0.0, _safe_float(style.get("slice_stroke_width"), 1.0))
    color = str(style.get("slice_stroke_color") or "").strip()
    transparent = bool(style.get("background_transparent", False))
    if width <= 0.0:
        return "none", 0.0
    if color:
        return color, width
    if transparent:
        # Nothing to separate the slices against on a transparent canvas.
        return "none", 0.0
    return str(style.get("background") or "none"), width


def _draw_pie(ax, data, style, animation, progress, scale, donut: bool) -> None:
    colors = palettes.item_colors(data.items, style)
    values = [max(0.0, float(item.value)) for item in data.items]
    total = sum(values)
    if total <= 0.0:
        total = 1.0
    fg = style.get("fg", "#ffffff")
    edge, edge_width = _stroke_settings(style)
    edge_width *= max(1.0, float(scale))
    start, sign = _pie_geometry(animation)
    progress = max(0.0, min(1.0, float(progress)))
    reveal = _pie_reveal(animation)
    count = len(values)
    # "Explode on finish": the slices push out smoothly over the last 20%.
    explode_amount = 0.0
    if bool(animation.get("explode", False)) and progress > 0.8:
        tail = min(1.0, (progress - 0.8) / 0.2)
        explode_amount = 0.07 * (tail * tail * (3.0 - 2.0 * tail))

    wedges: list[Wedge] = []
    handles: list[Patch] = []
    labels: list[str] = []
    label_spans: list[tuple[float, float, float, float, float]] = []
    cumulative = 0.0
    for index, (value, item, color) in enumerate(zip(values, data.items, colors)):
        fraction = value / total if total > 0 else 0.0
        a0 = start + sign * 360.0 * cumulative
        cumulative += fraction
        if value <= 0.0:
            continue
        local = element_progress(progress, index, count, animation)
        if reveal == "grow":
            # The full circle is there from the start; each slice grows out of
            # its own center.
            visible_span = 360.0 * fraction
            radius = local
        else:
            visible_span = 360.0 * fraction * local
            radius = 1.0
        if visible_span <= 1e-4 or radius <= 1e-4:
            continue
        mid = math.radians(a0 + sign * visible_span / 2.0)
        centre = (math.cos(mid) * explode_amount, math.sin(mid) * explode_amount)
        if sign < 0:
            theta1, theta2 = a0 - visible_span, a0
        else:
            theta1, theta2 = a0, a0 + visible_span
        wedge = Wedge(
            centre,
            radius,
            theta1,
            theta2,
            width=(0.42 * radius) if donut else None,
            facecolor=color,
            edgecolor=edge,
            linewidth=edge_width,
            zorder=3,
        )
        ax.add_patch(wedge)
        wedges.append(wedge)
        handles.append(Patch(facecolor=color, edgecolor=edge,
                             linewidth=edge_width))
        labels.append(item.label)
        label_spans.append((mid, visible_span, value, local, radius))

    # Keep the limits fixed for the whole animation: growing them only when the
    # explode tween starts would visibly shrink the pie at the end.
    limit = 1.2 if bool(animation.get("explode", False)) else 1.08
    ax.set_xlim(-limit, limit)
    ax.set_ylim(-limit, limit)
    ax.set_aspect("equal")
    ax.set_axis_off()

    # Optional stroke around the whole chart (outer circle + the donut hole).
    # It only appears once the slices fill the ring so a growing pie never has
    # a hollow full-size outline floating around it.
    chart_width = max(0.0, _safe_float(style.get("chart_stroke_width"), 0.0))
    if chart_width > 0.0 and progress > 0.995:
        chart_color = str(style.get("chart_stroke_color") or "").strip() or fg
        chart_width = chart_width * max(1.0, float(scale))
        outer_radius = 1.0 + explode_amount
        ax.add_patch(Circle((0.0, 0.0), outer_radius, fill=False,
                            edgecolor=chart_color, linewidth=chart_width,
                            zorder=4))
        if donut:
            ax.add_patch(Circle((0.0, 0.0), 0.58 + explode_amount, fill=False,
                                edgecolor=chart_color, linewidth=chart_width,
                                zorder=4))

    if style.get("show_values", True) and progress > 0.2:
        alpha = max(0.0, min(1.0, (progress - 0.2) / 0.8))
        radius = 0.79 if donut else 0.70
        for mid, visible_span, value, local, element_radius in label_spans:
            # Tiny slices get no inline label: on a pie it would overlap the
            # neighbouring values and the slice border.
            if local < 0.45 or visible_span < 8.0:
                continue
            label_radius = radius * min(1.0, element_radius)
            ax.text(
                label_radius * math.cos(mid),
                label_radius * math.sin(mid),
                _value_text(value, style),
                ha="center",
                va="center",
                fontsize=_font_size(style.get("value_size", 11), scale),
                color=fg,
                fontweight=_value_weight(style),
                alpha=alpha,
            )

    legend_style = style
    position = _pie_legend_position(style, ax.figure)
    if position != str(style.get("legend_position", "right")):
        legend_style = dict(style, legend_position=position)
    ncol = 2 if str(legend_style.get("legend_position", "right")) == "bottom" else 1
    _legend(ax, legend_style, handles, labels, ncol=ncol, scale=scale)


# ---------------------------------------------------------------- public API

def render_frame_rgba(spec: dict, data, frame: int, width: int, height: int,
                      transparent: bool | None = None) -> np.ndarray:
    """Render one animation frame and return an ``(H, W, 4)`` uint8 RGBA array."""

    styling = dict(spec.get("styling") or {})
    animation = dict(spec.get("animation") or {})
    func = dict(spec.get("function") or {})
    style = palettes.resolve_style(styling)
    chart_type = str(animation.get("chart_type", "bar"))
    progress = frame_progress(int(frame), animation)
    scale = max(0.6, float(height) / 720.0)

    with _RENDER_LOCK:
        fig, canvas, ax = _new_figure(width, height, style, transparent)
        try:
            has_title = bool(getattr(data, "title", ""))
            has_subtitle = bool(style.get("subtitle"))
            if chart_type == "function":
                _layout(fig, style, chart_type, has_title, has_subtitle)
                _draw_function(ax, data, style, animation, func, progress, scale)
            elif chart_type == "barh":
                _layout(fig, style, chart_type, has_title, has_subtitle)
                _draw_barh(ax, data, style, animation, progress, scale)
            elif chart_type == "line":
                _layout(fig, style, chart_type, has_title, has_subtitle)
                _draw_line(ax, data, style, animation, progress, scale)
            elif chart_type in ("pie", "donut"):
                _layout_pie(fig, style, has_title, has_subtitle)
                _draw_pie(ax, data, style, animation, progress, scale,
                          donut=(chart_type == "donut"))
            else:
                _layout(fig, style, chart_type, has_title, has_subtitle)
                _draw_bar(ax, data, style, animation, progress, scale)
            _title(ax, data, style, scale, has_subtitle=has_subtitle)
            _subtitle(ax, style, scale)
            if chart_type not in ("pie", "donut"):
                _axis_labels(ax, style, scale)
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
