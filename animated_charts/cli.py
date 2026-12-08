"""Headless command-line interface for animated charts.

This module must never import ``gi``/GTK or :mod:`animated_charts.app` at
import time so it can run on machines without a display server.  Rendering
uses the matplotlib Agg backend through :mod:`animated_charts.renderer`.

Usage examples::

    python -m animated_charts.cli --render scene.chartproj --out video.mp4
    python -m animated_charts.cli --render scene.chartproj --frame 12 --png frame.png
    python -m animated_charts.cli --version
"""

from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

from . import __version__, config, data, exporter, functions, project, renderer

VIDEO_FORMATS = ("mp4", "webm", "gif", "apng")

USAGE_HINT = (
    "animated-charts: headless rendering CLI.\n"
    "  --render PROJECT --out PATH [--format mp4|webm|gif|png_sequence|apng]\n"
    "                   [--width N] [--height N] [--fps N]\n"
    "  --render PROJECT --frame N --png PATH   (single frame)\n"
    "  --version\n"
    "Run the GUI with `python -m animated_charts` (no arguments)."
)


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser for the headless CLI."""

    parser = argparse.ArgumentParser(
        prog="animated_charts",
        description="Headless rendering for animated charts projects.",
        add_help=True,
    )
    parser.add_argument(
        "--render", metavar="PROJECT", default=None,
        help="load a .chartproj project and export/render it",
    )
    parser.add_argument(
        "--out", metavar="PATH", default=None,
        help="output file (video) or directory (png_sequence)",
    )
    parser.add_argument(
        "--format", choices=config.EXPORT_FORMATS, default=None,
        help="export format (default: from the project export section)",
    )
    parser.add_argument("--width", type=int, default=None, metavar="N")
    parser.add_argument("--height", type=int, default=None, metavar="N")
    parser.add_argument("--fps", type=int, default=None, metavar="N")
    parser.add_argument(
        "--frame", type=int, default=None, metavar="N",
        help="frame index for --png (negative means the last frame)",
    )
    parser.add_argument(
        "--png", metavar="PATH", default=None,
        help="write a single rendered frame to this PNG path",
    )
    parser.add_argument(
        "--version", action="store_true",
        help="print the package version and exit",
    )
    return parser


# --------------------------------------------------------------------- helpers

def _err(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)


def _load_project(path: str):
    """Load a project file; returns ``(settings, None)`` or ``(None, message)``."""

    try:
        return project.load_project(path), None
    except (ValueError, OSError) as exc:
        return None, str(exc)


def _collect_errors(settings: dict) -> list[str]:
    """Return error-level messages from data + function validation."""

    messages: list[str] = []
    chart_type = str(
        (settings.get("animation") or {}).get("chart_type", "bar")
    )
    try:
        chart = data.data_from_dict(settings.get("data") or {})
    except ValueError as exc:
        return [f"invalid chart data: {exc}"]
    for issue in data.validate(chart, chart_type):
        if getattr(issue, "level", None) == "error":
            messages.append(issue.message)
    for level, message, _hint in functions.validate_function_settings(
        settings.get("function") or {}
    ):
        if level == "error":
            messages.append(message)
    return messages


def _export_options(settings: dict, args) -> exporter.ExportOptions:
    export = settings.setdefault("export", {})
    if args.format is not None:
        export["format"] = args.format
    if args.width is not None:
        export["width"] = args.width
    if args.height is not None:
        export["height"] = args.height
    if args.fps is not None:
        export["fps"] = args.fps

    fmt = str(export.get("format", "mp4"))
    width = int(export.get("width", 1920))
    height = int(export.get("height", 1080))
    fps = int(export.get("fps", 30))

    out = args.out or export.get("path")
    if out:
        out_path = Path(str(out)).expanduser()
    elif fmt == "png_sequence":
        out_path = Path("frames")
    else:
        out_path = Path(f"animated_charts_out.{fmt}")

    return exporter.ExportOptions(
        format=fmt,
        path=out_path,
        width=max(1, width),
        height=max(1, height),
        fps=max(1, fps),
        transparent=bool((settings.get("styling") or {}).get(
            "background_transparent", False)),
    )


# ---------------------------------------------------------------------- actions

def _run_render(settings: dict, args) -> int:
    errors = _collect_errors(settings)
    if errors:
        for message in errors:
            _err(message)
        return 1

    options = _export_options(settings, args)

    if options.format in VIDEO_FORMATS and not exporter.ffmpeg_available():
        _err(
            "ffmpeg is not available; install ffmpeg to export "
            f"{options.format} videos (or use --format png_sequence)"
        )
        return 1

    spec = {
        "styling": settings.get("styling") or {},
        "animation": settings.get("animation") or {},
        "function": settings.get("function") or {},
    }
    chart = data.data_from_dict(settings.get("data") or {})

    done = threading.Event()
    result: dict = {}

    def on_progress(percent: float, stage: str, eta: str = "") -> None:
        print(f"{stage} {percent:.0f}% eta {eta}", file=sys.stderr)

    def on_done(ok: bool, message: str) -> None:
        result["ok"] = bool(ok)
        result["message"] = str(message)
        done.set()

    job = exporter.ExportJob(
        spec, chart, options, on_progress=on_progress, on_done=on_done,
    )
    job.start()
    try:
        done.wait()
    except KeyboardInterrupt:
        job.cancel()
        return 130

    if not result.get("ok"):
        _err(result.get("message") or "export failed")
        return 1
    print(options.resolved_path())
    return 0


def _run_frame(settings: dict, args) -> int:
    errors = _collect_errors(settings)
    if errors:
        for message in errors:
            _err(message)
        return 1

    spec = {
        "styling": settings.get("styling") or {},
        "animation": settings.get("animation") or {},
        "function": settings.get("function") or {},
    }
    try:
        chart = data.data_from_dict(settings.get("data") or {})
    except ValueError as exc:
        _err(f"invalid chart data: {exc}")
        return 1

    animation = dict(settings.get("animation") or {})
    total = renderer.frame_count(animation)
    frame = int(args.frame if args.frame is not None else total - 1)
    if frame < 0:
        frame = total - 1
    frame = max(0, min(total - 1, frame))

    width = int(args.width if args.width is not None else 1920)
    height = int(args.height if args.height is not None else 1080)

    rgba = renderer.render_frame_rgba(spec, chart, frame, width, height)
    png_bytes = renderer.rgba_to_png(rgba)

    target = Path(str(args.png)).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(png_bytes)
    print(target)
    return 0


# ------------------------------------------------------------------------ entry

def run(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the process exit code."""

    args_list = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()

    if not args_list:
        print(USAGE_HINT, file=sys.stderr)
        return 2

    args = parser.parse_args(args_list)

    if args.version:
        print(f"animated_charts {__version__}")
        return 0

    if not args.render or (not args.png and not args.out):
        _err("--render PROJECT with --out PATH or --png PATH is required "
             "(or use --version)")
        print(USAGE_HINT, file=sys.stderr)
        return 2

    settings, load_error = _load_project(args.render)
    if settings is None:
        _err(f"cannot load project: {load_error}")
        return 1

    try:
        if args.png:
            return _run_frame(settings, args)
        return _run_render(settings, args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(run())
