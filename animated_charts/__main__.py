"""Command-line entry point for ``python -m animated_charts``.

Besides launching the GTK window this module supports two packaging helpers:

``--check``
    Import GTK, libadwaita, matplotlib and numpy and report whether ffmpeg is
    available.  Runs without a display, so AppImage smoke tests can use it.

``--smoke``
    Open the real application window, then quit automatically after a short
    delay.  Used by the packaging verification scripts under Xvfb.
"""

from __future__ import annotations

import sys

from . import __version__


def _check() -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk  # noqa: F401
    import matplotlib

    matplotlib.use("Agg")
    import numpy  # noqa: F401
    from . import exporter

    problems = []
    if not exporter.ffmpeg_available():
        problems.append("ffmpeg not found on PATH")
    print(f"animated-charts {__version__}")
    print(f"python      {sys.version.split()[0]} ({sys.executable})")
    print(
        "gtk         "
        f"{Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}"
    )
    print(
        "libadwaita  "
        f"{Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}"
    )
    print(f"matplotlib  {matplotlib.__version__}")
    print(f"numpy       {numpy.__version__}")
    print(f"ffmpeg      {'no' if problems else 'yes'}")
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    return 0 if not problems else 1


def _smoke(timeout_ms: int = 2500) -> int:
    from gi.repository import GLib

    from .app import AnimatedChartsApp

    app = AnimatedChartsApp()

    def _quit() -> bool:
        app.quit()
        return False

    GLib.timeout_add(timeout_ms, _quit)
    code = app.run(None)
    print(f"smoke: application exited with {code}")
    return code


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--version" in argv:
        print(f"animated-charts {__version__}")
        return 0
    if "--check" in argv:
        return _check()
    if "--smoke" in argv:
        return _smoke()
    from .app import run

    return run()


if __name__ == "__main__":
    sys.exit(main())
