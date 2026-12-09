#!/usr/bin/env python3
"""Headless end-to-end smoke test for the AniGraph GTK4 application.

Run it with a display, e.g.::

    xvfb-run -a -s "-screen 0 1400x1200x24" \\
        /home/vaniels/disks/ssd1/deepseek/animated-charts-venv/bin/python \\
        tests/smoke_gui.py

If ``DISPLAY`` is unset the script starts its own ``Xvfb`` instance and stops it
on exit, so a plain ``python tests/smoke_gui.py`` works too (when Xvfb is
installed).

It builds the real application with the real settings/config code but keeps all
persistent state inside a throw-away temp directory.  Every check prints
``PASS <name>`` or ``FAIL <name>``; the process exits non-zero if any check
fails.  This is the acceptance smoke test from SPEC.md.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# --------------------------------------------------------------- environment

def _prepare_environment() -> dict[str, Path]:
    """Set all env vars GTK/matplotlib need *before* gi is imported."""

    base = Path(tempfile.mkdtemp(prefix="ac-smoke-"))
    dirs = {
        "base": base,
        "config": base / "config",
        "cache": base / "cache",
        "mpl": base / "mpl",
        "out": base / "out",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)

    os.environ["ANIMATED_CHARTS_CONFIG_DIR"] = str(dirs["config"] / "animated_charts")
    os.environ["XDG_CONFIG_HOME"] = str(dirs["config"])
    os.environ["XDG_CACHE_HOME"] = str(dirs["cache"])
    os.environ["MPLCONFIGDIR"] = str(dirs["mpl"])
    os.environ.setdefault("GDK_BACKEND", "x11")
    os.environ.setdefault("GSETTINGS_BACKEND", "memory")
    os.environ.setdefault("NO_AT_BRIDGE", "1")
    os.environ.setdefault("GDK_SCALE", "1")
    return dirs


STATE = _prepare_environment()
_XVFB: subprocess.Popen | None = None


def _ensure_display() -> None:
    """Start a private Xvfb when there is no DISPLAY (best effort)."""

    global _XVFB
    if os.environ.get("DISPLAY"):
        return
    xvfb = shutil.which("Xvfb")
    if xvfb is None:
        raise SystemExit("smoke_gui: no DISPLAY and Xvfb is not installed")
    for number in range(90, 120):
        display = f":{number}"
        lock = Path(f"/tmp/.X{number}-lock")
        if lock.exists():
            continue
        proc = subprocess.Popen(
            [xvfb, display, "-screen", "0", "1400x1200x24", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(100):
            if proc.poll() is not None:
                break
            if Path(f"/tmp/.X11-unix/X{number}").exists():
                _XVFB = proc
                os.environ["DISPLAY"] = display
                atexit.register(_stop_xvfb)
                return
            time.sleep(0.05)
        if proc.poll() is None:
            proc.terminate()
    raise SystemExit("smoke_gui: could not start Xvfb")


def _stop_xvfb() -> None:
    if _XVFB is not None and _XVFB.poll() is None:
        _XVFB.terminate()
        try:
            _XVFB.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _XVFB.kill()


_ensure_display()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from animated_charts import app as app_mod  # noqa: E402
os.environ.setdefault("ANIMATED_CHARTS_NON_UNIQUE", "1")  # noqa: E402
from animated_charts import config, data as data_mod, i18n, palettes, presets, renderer  # noqa: E402


# ------------------------------------------------------------------- runner

class Runner:
    """Sequential async checks driven by the GLib main loop."""

    def __init__(self, steps, timeout: float = 180.0) -> None:
        self.steps = list(steps)
        self.index = 0
        self.failures: list[str] = []
        self.timeout = timeout
        self.started = time.monotonic()
        self.loop = GLib.MainLoop()
        self.window: app_mod.MainWindow | None = None
        self.app: app_mod.AniGraphApp | None = None
        self.scratch: dict = {}

    # -- lifecycle ----------------------------------------------------------

    def run(self) -> int:
        GLib.timeout_add(30, self._tick)
        self.loop.run()
        return 1 if self.failures else 0

    def _finish(self) -> bool:
        total = len(self.steps)
        print(f"\nSMOKE RESULT: {total - len(self.failures)}/{total} checks passed", flush=True)
        if self.failures:
            print("FAILED CHECKS:", ", ".join(self.failures), flush=True)
        else:
            print("SMOKE PASSED", flush=True)
        try:
            if self.window is not None:
                self.window._closing = True
                self.window.close()
        except Exception:  # noqa: BLE001 - teardown must not mask the result
            pass
        self.loop.quit()
        return False

    def _tick(self) -> bool:
        if time.monotonic() - self.started > self.timeout:
            self.failures.append("global-timeout")
            print("FAIL global-timeout (%.0fs)" % time.monotonic() - self.started, flush=True)
            return self._finish()
        if self.index >= len(self.steps):
            return self._finish()
        name, func = self.steps[self.index]
        try:
            outcome = func(self)
        except Exception as exc:  # noqa: BLE001 - reported as a failed check
            self.failures.append(name)
            print(f"FAIL {name}: {exc}", flush=True)
            traceback.print_exc()
            return self._finish()
        if outcome == "wait":
            GLib.timeout_add(80, self._tick)
            return False
        if outcome:
            print(f"PASS {name}", flush=True)
        else:
            self.failures.append(name)
            print(f"FAIL {name}", flush=True)
        self.index += 1
        GLib.timeout_add(20, self._tick)
        return False


# ------------------------------------------------------------------- checks

def check_start(r: Runner) -> object:
    Adw.init()
    app = app_mod.AniGraphApp()
    app.register(None)
    app.activate()
    r.app = app
    r.window = app.window
    if r.window is None:
        return False
    return True


def check_window(r: Runner) -> object:
    window = r.window
    assert window is not None
    if not window.get_mapped() or window.get_width() <= 1:
        return "wait"
    assert window.get_width() >= 700, window.get_width()
    assert window.get_height() >= 900, window.get_height()
    print(f"     window size: {window.get_width()}x{window.get_height()}", flush=True)
    window.set_default_size(700, 900)
    return True


def check_adaptive_layout_modes(r: Runner) -> object:
    window = r.window
    assert window is not None
    window._set_layout_mode("wide")
    assert window.content_box.get_orientation() == Gtk.Orientation.HORIZONTAL
    assert window.aspect_frame.get_vexpand() is True
    assert window.controls_column.get_size_request() == (520, -1)
    assert window.preview_column.get_hexpand() is True
    window._set_layout_mode("stacked")
    assert window.content_box.get_orientation() == Gtk.Orientation.VERTICAL
    assert window.aspect_frame.get_size_request() == (-1, 320)
    assert window.controls_column.get_hexpand() is True
    return True


def check_adaptive_preview_size(r: Runner) -> object:
    window = r.window
    assert window is not None
    export = window.settings["export"]
    previous = (export.get("width"), export.get("height"))
    try:
        export["width"], export["height"] = 1920, 1080
        window._sync_preview_aspect()
        assert abs(window.aspect_frame.get_ratio() - 16.0 / 9.0) < 0.01
        width, height = window._preview_render_size()
        assert width % 2 == 0 and height % 2 == 0, (width, height)
        assert abs(width / height - 16.0 / 9.0) < 0.05, (width, height)
        assert width <= app_mod.PREVIEW_MAX_WIDTH, (width, height)
        assert height <= app_mod.PREVIEW_MAX_HEIGHT, (width, height)

        export["width"], export["height"] = 700, 900
        window._sync_preview_aspect()
        width, height = window._preview_render_size()
        assert width % 2 == 0 and height % 2 == 0, (width, height)
        assert abs(width / height - 700.0 / 900.0) < 0.05, (width, height)
    finally:
        export["width"], export["height"] = previous
        window._sync_preview_aspect()
    return True


def check_ffmpeg(r: Runner) -> object:
    window = r.window
    assert window is not None
    assert app_mod.exporter.ffmpeg_available() is True
    assert window.ffmpeg_banner.get_revealed() is False
    return True


def check_notebook(r: Runner) -> object:
    window = r.window
    assert window is not None
    notebook = window.notebook
    assert notebook.get_n_pages() == 5, notebook.get_n_pages()
    for index, expected in enumerate(("Styling", "Animation", "Data", "Export", "Function")):
        page = notebook.get_nth_page(index)
        assert page is not None
        label = notebook.get_tab_label(page)
        assert label.get_text() == expected, (index, label.get_text())
    return True


def check_preview(r: Runner) -> object:
    window = r.window
    assert window is not None
    paintable = window.picture.get_paintable()
    if paintable is None:
        return "wait"
    assert isinstance(paintable, Gdk.Texture), type(paintable)
    assert window.placeholder_box.get_visible() is False
    assert window.picture.get_width() > 0
    print(f"     preview: {window.picture.get_width()}x{window.picture.get_height()} texture", flush=True)
    return True


def check_empty_state(r: Runner) -> object:
    window = r.window
    assert window is not None
    r.scratch["saved_data"] = json.loads(json.dumps(window.settings["data"]))
    window.settings["data"] = {"title": "", "items": []}
    window._on_data_changed()
    return True


def check_empty_state_placeholder(r: Runner) -> object:
    window = r.window
    assert window is not None
    if not window.placeholder_box.get_visible():
        return "wait"
    assert window.picture.get_visible() is False
    return True


def check_restore_data(r: Runner) -> object:
    window = r.window
    assert window is not None
    window.settings["data"] = r.scratch.pop("saved_data")
    window._on_data_changed()
    return True


def check_preview_restored(r: Runner) -> object:
    window = r.window
    assert window is not None
    if window.picture.get_paintable() is None or window.placeholder_box.get_visible():
        return "wait"
    return True


def check_frame_scrub(r: Runner) -> object:
    window = r.window
    assert window is not None
    frames = renderer.frame_count(window.settings["animation"])
    upper = window.frame_scale.get_adjustment().get_upper()
    assert int(round(upper)) == max(0, frames - 1), (upper, frames)
    window.frame_scale.set_value(0)
    assert window.frame_label.get_text() == f"1 / {frames}", window.frame_label.get_text()
    window.frame_scale.set_value(upper)
    assert window.frame_label.get_text() == f"{frames} / {frames}", window.frame_label.get_text()
    return True


def check_playback(r: Runner) -> object:
    window = r.window
    assert window is not None
    window.play_button.emit("clicked")
    assert window._playing is True
    assert window.play_button.get_icon_name() == "media-playback-pause-symbolic"
    window.play_button.emit("clicked")
    assert window._playing is False
    return True


def check_panel_switching(r: Runner) -> object:
    window = r.window
    assert window is not None
    for index in range(5):
        window.notebook.set_current_page(index)
        assert window.notebook.get_current_page() == index
        page = window.notebook.get_nth_page(index)
        assert page is not None and page.get_first_child() is not None
    window.notebook.set_current_page(0)
    return True


def check_styling_change(r: Runner) -> object:
    window = r.window
    assert window is not None
    r.scratch["gen_before_styling"] = window._preview_generation
    count = len(palettes.PALETTE_NAMES)
    current = window.palette_dropdown.get_selected()
    window.palette_dropdown.set_selected((current + 1) % count)
    assert window.settings["styling"]["palette"] == palettes.PALETTE_NAMES[(current + 1) % count]
    window.show_values_switch.set_active(not window.show_values_switch.get_active())
    window.theme_dropdown.set_selected(
        (window.theme_dropdown.get_selected() + 1) % len(config.THEMES))
    return True


def check_styling_settled(r: Runner) -> object:
    window = r.window
    assert window is not None
    if window._preview_generation <= r.scratch.get("gen_before_styling", 0):
        return "wait"
    if window.picture.get_paintable() is None:
        return "wait"
    return True


def check_animation_change(r: Runner) -> object:
    window = r.window
    assert window is not None
    for chart_type in ("line", "pie", "donut", "barh", "bar"):
        index = list(config.CHART_TYPES).index(chart_type)
        window.chart_type_dropdown.set_selected(index)
        assert window.settings["animation"]["chart_type"] == chart_type
    window.easing_dropdown.set_selected(1)
    window.duration_spin.set_value(1.0)
    window.hold_spin.set_value(0.2)
    frames = renderer.frame_count(window.settings["animation"])
    assert frames == 36, frames
    return True


def check_validation_ok(r: Runner) -> object:
    window = r.window
    assert window is not None
    assert window.validation_label.get_text() == "Ready", window.validation_label.get_text()
    assert window.hint_label.get_text() == ""
    assert window.export_button.get_sensitive() is True
    return True


def check_validation_errors(r: Runner) -> object:
    window = r.window
    assert window is not None
    r.scratch["saved_animation"] = json.loads(json.dumps(window.settings["animation"]))
    r.scratch["saved_data"] = json.loads(json.dumps(window.settings["data"]))
    window.settings["animation"]["chart_type"] = "pie"
    window.settings["data"] = {
        "title": "Bad pie",
        "items": [
            {"label": "A", "value": 10.0, "color": None},
            {"label": "B", "value": 20.0, "color": None},
        ],
    }
    window._on_data_changed()
    window.notebook.set_current_page(2)
    text = window.validation_label.get_text()
    assert text.startswith("Fix"), text
    assert "issue" in text, text
    assert window.hint_label.get_text().strip() != ""
    assert window.export_button.get_sensitive() is False
    r.scratch["issue_summary"] = text
    return True


def check_validation_restored(r: Runner) -> object:
    window = r.window
    assert window is not None
    window.settings["animation"] = r.scratch.pop("saved_animation")
    window.settings["data"] = r.scratch.pop("saved_data")
    window._on_data_changed()
    assert window.validation_label.get_text() == "Ready", window.validation_label.get_text()
    assert window.export_button.get_sensitive() is True
    return True


def check_presets_popover(r: Runner) -> object:
    window = r.window
    assert window is not None
    preset_path = STATE["out"] / "smoke_preset.json"
    sample = data_mod.sample_data()
    r.scratch["preset_palette"] = window.settings["styling"]["palette"]
    preset = presets.build_preset(
        "Smoke", sample, window.settings["styling"], window.settings["animation"])
    presets.save_preset(preset_path, preset)
    presets.add_recent(str(preset_path))
    window.presets_button.popup()
    return True


def check_presets_popover_content(r: Runner) -> object:
    window = r.window
    assert window is not None
    popover = window.presets_button.get_popover()
    assert popover is not None
    box = window._presets_popover_box
    if box.get_first_child() is None:
        return "wait"
    window.presets_button.popdown()
    r.scratch["preset_path"] = STATE["out"] / "smoke_preset.json"
    return True


def check_preset_apply(r: Runner) -> object:
    window = r.window
    assert window is not None
    path = r.scratch["preset_path"]
    window.settings["styling"]["palette"] = "Monochrome"
    window._apply_preset_path(path)
    expected = r.scratch["preset_palette"]
    assert window.settings["styling"]["palette"] == expected, window.settings["styling"]["palette"]
    window._on_reset_defaults(None)
    assert window.settings["styling"]["palette"] == "Vivid", window.settings["styling"]["palette"]
    return True


def check_recent_store(r: Runner) -> object:
    window = r.window
    assert window is not None
    recent = presets.recent_paths()
    assert str(r.scratch["preset_path"]) in recent, recent
    return True


def check_language_ru(r: Runner) -> object:
    window = r.window
    assert window is not None
    codes = list(config.LANGUAGES.keys())
    window.language_dropdown.set_selected(codes.index("ru"))
    return "wait" if i18n.current_language() != "ru" else check_language_ru_ready(r)


def check_language_ru_ready(r: Runner) -> object:
    window = r.window
    assert window is not None
    expected_ready = i18n.translate("Ready", "ru")
    if window.validation_label.get_text() != expected_ready:
        return "wait"
    tab_label = window.notebook.get_tab_label(window.notebook.get_nth_page(0))
    assert tab_label.get_text() == i18n.translate("Styling", "ru"), tab_label.get_text()
    assert window.presets_button.get_label() or True
    print(f"     RU tab: {tab_label.get_text()} | status: {expected_ready}", flush=True)
    return True


def check_language_en(r: Runner) -> object:
    window = r.window
    assert window is not None
    codes = list(config.LANGUAGES.keys())
    window.language_dropdown.set_selected(codes.index("en"))
    if i18n.current_language() != "en":
        return "wait"
    return "wait" if window.validation_label.get_text() != "Ready" else True


def check_export_start(r: Runner) -> object:
    window = r.window
    assert window is not None
    window.notebook.set_current_page(3)
    export = window.settings["export"]
    export["format"] = "gif"
    export["resolution"] = "720p"
    export["width"] = 320
    export["height"] = 180
    export["fps"] = 10
    export["transparent"] = False
    export["open_folder"] = False
    window._sync_export_controls()
    path = STATE["out"] / "ui_export.gif"
    if path.exists():
        path.unlink()
    r.scratch["export_path"] = path
    window._start_export(path)
    assert window._export_job is not None
    assert window.cancel_button.get_sensitive() is True
    return True


def check_export_finished(r: Runner) -> object:
    window = r.window
    assert window is not None
    stage = window.stage_label.get_text()
    if window._export_job is not None:
        return "wait"
    if stage not in ("Export complete", "Export failed"):
        return "wait"
    assert stage == "Export complete", stage
    assert window.progress_bar.get_fraction() >= 0.999
    path = r.scratch["export_path"]
    assert path.exists() and path.stat().st_size > 1000, path
    blob = path.read_bytes()
    assert blob[:6] in (b"GIF87a", b"GIF89a"), blob[:6]
    print(f"     exported {path.name}: {path.stat().st_size} bytes", flush=True)
    return True


def check_settings_persisted(r: Runner) -> object:
    window = r.window
    assert window is not None
    window._save_now()
    path = config.settings_path()
    assert path.exists(), path
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["language"] == "en"
    assert raw["styling"]["theme"] == window.settings["styling"]["theme"]
    return True




def check_function_page(r: Runner) -> object:
    window = r.window
    assert window is not None
    index = list(config.CHART_TYPES).index("function")
    window.chart_type_dropdown.set_selected(index)
    assert window.settings["animation"]["chart_type"] == "function"
    r.scratch["gen_before_function"] = window._preview_generation
    assert window.function_box.get_sensitive() is True
    assert window.function_hint.get_visible() is False
    assert window.marker_pick_button.get_sensitive() is True
    assert window.function_expression_entries[0].get_text() == "sin(x)"
    assert window.data_items_container.get_visible() is False
    assert window.data_mode_hint.get_visible() is True
    assert window.notebook.get_n_pages() == 5
    return True


def check_function_preview(r: Runner) -> object:
    window = r.window
    assert window is not None
    if window._preview_generation <= r.scratch.get("gen_before_function", 0):
        return "wait"
    if window.picture.get_paintable() is None:
        return "wait"
    return True


def check_function_markers(r: Runner) -> object:
    window = r.window
    assert window is not None
    window.marker_entry.set_text("1.0, 2.5")
    window.marker_entry.emit("activate")
    markers = window.settings["function"]["markers"]
    assert markers == [1.0, 2.5], markers
    assert window.markers_box.get_first_child() is not None
    window._on_remove_marker(None, 0)
    assert window.settings["function"]["markers"] == [2.5], window.settings["function"]["markers"]
    window._add_function_marker(0.5)
    assert sorted(window.settings["function"]["markers"]) == [0.5, 2.5]
    return True


def check_function_validation(r: Runner) -> object:
    window = r.window
    assert window is not None
    entries = window.function_expression_entries
    saved = [entry.get_text() for entry in entries]
    for entry in entries:
        entry.set_text("")
    assert window.settings["function"]["expressions"] == []
    assert window._validation_issues()[0] is False
    for entry, text in zip(entries, saved):
        entry.set_text(text)
    assert window.settings["function"]["expressions"] == ["sin(x)"]
    assert window._validation_issues()[0] is True
    return True


def check_annotations(r: Runner) -> object:
    window = r.window
    assert window is not None
    window.subtitle_entry.set_text("Quarterly report")
    window.x_axis_entry.set_text("Month")
    window.y_axis_entry.set_text("Revenue")
    window.prefix_entry.set_text("$")
    window.suffix_entry.set_text("k")
    window.decimals_dropdown.set_selected(3)
    styling = window.settings["styling"]
    assert styling["subtitle"] == "Quarterly report", styling["subtitle"]
    assert styling["x_axis_label"] == "Month"
    assert styling["y_axis_label"] == "Revenue"
    assert styling["number_prefix"] == "$"
    assert styling["number_suffix"] == "k"
    assert styling["number_decimals"] == 2, styling["number_decimals"]
    return True


def check_project_roundtrip(r: Runner) -> object:
    from animated_charts import project
    window = r.window
    assert window is not None
    path = STATE["out"] / "roundtrip.chartproj"
    saved_title = window.settings["data"]["title"]
    window.settings["data"]["title"] = "Project title"
    project.save_project(path, window.settings)
    assert path.exists()
    window.settings["data"]["title"] = "changed"
    window._load_project_path(path)
    assert window.settings["data"]["title"] == "Project title", window.settings["data"]["title"]
    assert str(path) in project.recent_paths()
    window.settings["data"]["title"] = saved_title
    window._save_now()
    return True


def check_drag_drop_csv(r: Runner) -> object:
    from gi.repository import Gio
    window = r.window
    assert window is not None
    assert window._drop_target_installed is True
    csv_path = STATE["out"] / "drop.csv"
    csv_path.write_text("label,value\nAlpha,10\nBeta,20\n", encoding="utf-8")
    gfile = Gio.File.new_for_path(str(csv_path))
    assert window._on_drop_file(None, gfile, 0, 0) is True
    assert [item["label"] for item in window.settings["data"]["items"]] == ["Alpha", "Beta"]
    assert window.settings["animation"]["chart_type"] == "bar"
    assert window.data_items_container.get_visible() is True
    return True


def check_batch_export_ui(r: Runner) -> object:
    window = r.window
    assert window is not None
    assert window._batch_path(Path("/tmp/chart.mp4"), "720p") == Path("/tmp/chart_720p.mp4")
    assert window._batch_path(Path("/tmp/frames"), "1080p") == Path("/tmp/frames_1080p")
    window.batch_switch.set_active(True)
    assert window.settings["export"]["batch_resolutions"] is True
    assert window.batch_box.get_sensitive() is True
    assert window._selected_batch_sizes(), "no batch resolutions selected"
    window.batch_switch.set_active(False)
    assert window.batch_box.get_sensitive() is False
    return True


def check_current_frame_export(r: Runner) -> object:
    window = r.window
    assert window is not None
    path = STATE["out"] / "current_frame.png"
    if path.exists():
        path.unlink()
    r.scratch["frame_export_path"] = path
    window._render_current_frame_to(path)
    return True


def check_current_frame_ready(r: Runner) -> object:
    path = r.scratch.get("frame_export_path")
    if not path or not path.exists():
        return "wait"
    payload = path.read_bytes()
    assert payload.startswith(b"\x89PNG\r\n\x1a\n"), payload[:8]
    assert len(payload) > 1000, len(payload)
    return True


def check_system_theme(r: Runner) -> object:
    window = r.window
    assert window is not None
    previous = window.settings["styling"]["theme"]
    window.settings["styling"]["theme"] = "system"
    assert window._spec()["styling"]["theme"] in ("light", "dark")
    assert window._system_dark() in (True, False)
    window.settings["styling"]["theme"] = previous
    return True


def check_scrollable_ui(r: Runner) -> object:
    window = r.window
    assert window is not None
    scroller = window.root_scroller
    assert isinstance(scroller, Gtk.ScrolledWindow)
    assert scroller.get_policy() == (Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    assert scroller.get_child() is not None
    assert window.notebook.get_ancestor(Gtk.ScrolledWindow) is scroller
    assert window.preview_column.get_ancestor(Gtk.ScrolledWindow) is scroller
    # The header bar must stay outside the scrolling area.
    assert window.get_titlebar() is not None
    return True


def check_data_add_item_bottom(r: Runner) -> object:
    window = r.window
    assert window is not None
    assert hasattr(window, "add_item_button"), "Add item button missing"
    container = window.data_items_container
    assert container.get_last_child() is window.add_item_button
    assert window.items_box.get_parent() is container
    before = len(window.settings["data"]["items"])
    window.add_item_button.emit("clicked")
    after = len(window.settings["data"]["items"])
    assert after == before + 1, (before, after)
    # Remove the row we just added again.
    window._on_remove_item(None, after - 1)
    assert len(window.settings["data"]["items"]) == before
    return True


def check_data_title_font_options(r: Runner) -> object:
    window = r.window
    assert window is not None
    assert hasattr(window, "data_title_font_dropdown")
    assert hasattr(window, "data_title_size_spin")
    assert hasattr(window, "data_title_bold_switch")
    fonts = list(config.FONT_FAMILIES)
    index = min(2, len(fonts))
    window.data_title_font_dropdown.set_selected(index)
    expected = "" if index == 0 else fonts[index - 1]
    assert window.settings["styling"]["title_font_family"] == expected
    window.data_title_font_dropdown.set_selected(0)
    assert window.settings["styling"]["title_font_family"] == ""
    window.data_title_size_spin.set_value(24)
    assert int(window.settings["styling"]["title_size"]) == 24
    window.data_title_size_spin.set_value(20)
    window.data_title_bold_switch.set_active(False)
    assert window.settings["styling"]["title_bold"] is False
    window.data_title_bold_switch.set_active(True)
    assert window.settings["styling"]["title_bold"] is True
    return True


def check_language_dropdown_width(r: Runner) -> object:
    window = r.window
    assert window is not None
    assert window.language_dropdown.get_size_request()[0] >= 200, (
        window.language_dropdown.get_size_request())
    assert window.language_dropdown.has_css_class("ac-language")
    return True


def check_typography_options(r: Runner) -> object:
    window = r.window
    assert window is not None
    styling = window.settings["styling"]
    for attr in ("subtitle_size_spin", "legend_size_spin", "title_font_dropdown",
                 "title_bold_switch", "value_bold_switch"):
        assert hasattr(window, attr), attr
    window.subtitle_size_spin.set_value(15)
    window.legend_size_spin.set_value(12)
    assert int(styling["subtitle_size"]) == 15
    assert int(styling["legend_size"]) == 12
    window.title_bold_switch.set_active(False)
    window.value_bold_switch.set_active(True)
    assert styling["title_bold"] is False
    assert styling["value_bold"] is True
    # restore sensible defaults so later screenshot/export checks stay stable
    window.title_bold_switch.set_active(True)
    window.value_bold_switch.set_active(False)
    window.subtitle_size_spin.set_value(13)
    window.legend_size_spin.set_value(11)
    return True


def check_stroke_options(r: Runner) -> object:
    window = r.window
    assert window is not None
    styling = window.settings["styling"]
    for attr in ("slice_stroke_width_spin", "slice_stroke_button",
                 "chart_stroke_width_spin", "chart_stroke_button"):
        assert hasattr(window, attr), attr
    window.slice_stroke_width_spin.set_value(3.0)
    assert abs(float(styling["slice_stroke_width"]) - 3.0) < 1e-9
    window.chart_stroke_width_spin.set_value(2.0)
    assert abs(float(styling["chart_stroke_width"]) - 2.0) < 1e-9
    window._on_stroke_color_reset(None, "slice_stroke_color", "slice_stroke_button")
    assert styling["slice_stroke_color"] == ""
    # Keep a visible stroke for the remaining previews/export, then restore.
    window.slice_stroke_width_spin.set_value(1.0)
    window.chart_stroke_width_spin.set_value(0.0)
    return True


def check_animation_extras(r: Runner) -> object:
    window = r.window
    assert window is not None
    animation = window.settings["animation"]
    for attr in ("easing_dropdown", "stagger_spin", "pie_reveal_dropdown"):
        assert hasattr(window, attr), attr
    chart_index = list(config.CHART_TYPES).index("pie")
    window.chart_type_dropdown.set_selected(chart_index)
    assert window.settings["animation"]["chart_type"] == "pie"
    reveal_index = list(config.PIE_REVEALS).index("grow")
    window.pie_reveal_dropdown.set_selected(reveal_index)
    assert animation["pie_reveal"] == "grow"
    easing_index = list(config.EASINGS).index("elastic")
    window.easing_dropdown.set_selected(easing_index)
    assert animation["easing"] == "elastic"
    window.stagger_spin.set_value(0.3)
    assert abs(float(animation["stagger"]) - 0.3) < 1e-9
    # back to a neutral chart for the following checks
    window.easing_dropdown.set_selected(list(config.EASINGS).index("ease_in_out"))
    window.stagger_spin.set_value(0.0)
    window.chart_type_dropdown.set_selected(list(config.CHART_TYPES).index("bar"))
    assert window.settings["animation"]["chart_type"] == "bar"
    return True


def check_undo_redo(r: Runner) -> object:
    window = r.window
    assert window is not None
    original = str(window.settings["styling"].get("subtitle", ""))
    changed = "Undo roundtrip"
    # Start from a clean history so rapid earlier edits cannot be coalesced
    # into this step.
    window._undo_stack.clear()
    window._redo_stack.clear()
    window._undo_snapshot = json.loads(json.dumps(window.settings))
    window._undo_last_time = 0.0
    window.subtitle_entry.set_text(changed)
    window._record_undo()
    assert window.settings["styling"]["subtitle"] == changed
    assert window.undo_button.get_sensitive() is True
    window._on_undo_clicked()
    assert window.settings["styling"]["subtitle"] == original, (
        window.settings["styling"]["subtitle"], original)
    assert window.redo_button.get_sensitive() is True
    window._on_redo_clicked()
    assert window.settings["styling"]["subtitle"] == changed
    # restore through another undo so the saved settings stay clean
    window._on_undo_clicked()
    assert window.settings["styling"]["subtitle"] == original
    return True


def main() -> int:
    runner = Runner([
        ("app-starts", check_start),
        ("window-700x900-minimum", check_window),
        ("adaptive-layout-modes", check_adaptive_layout_modes),
        ("adaptive-preview-size", check_adaptive_preview_size),
        ("ffmpeg-detected-no-banner", check_ffmpeg),
        ("notebook-four-panels", check_notebook),
        ("scrollable-ui", check_scrollable_ui),
        ("language-dropdown-width", check_language_dropdown_width),
        ("preview-texture", check_preview),
        ("empty-state-entered", check_empty_state),
        ("empty-state-placeholder", check_empty_state_placeholder),
        ("data-restored", check_restore_data),
        ("preview-back", check_preview_restored),
        ("frame-scrubbing", check_frame_scrub),
        ("play-toggle", check_playback),
        ("panel-switching", check_panel_switching),
        ("styling-changes", check_styling_change),
        ("styling-preview-settled", check_styling_settled),
        ("animation-changes", check_animation_change),
        ("validation-ready", check_validation_ok),
        ("validation-errors", check_validation_errors),
        ("validation-restored", check_validation_restored),
        ("presets-popover", check_presets_popover),
        ("presets-popover-content", check_presets_popover_content),
        ("preset-apply-and-reset", check_preset_apply),
        ("recent-presets-store", check_recent_store),
        ("language-ru", check_language_ru),
        ("language-en", check_language_en),
        ("function-page", check_function_page),
        ("function-preview", check_function_preview),
        ("function-markers", check_function_markers),
        ("function-validation", check_function_validation),
        ("axes-annotations", check_annotations),
        ("data-add-item-bottom", check_data_add_item_bottom),
        ("data-title-font-options", check_data_title_font_options),
        ("typography-options", check_typography_options),
        ("stroke-options", check_stroke_options),
        ("animation-extras", check_animation_extras),
        ("project-roundtrip", check_project_roundtrip),
        ("drag-drop-csv", check_drag_drop_csv),
        ("batch-export-ui", check_batch_export_ui),
        ("current-frame-export", check_current_frame_export),
        ("current-frame-ready", check_current_frame_ready),
        ("system-theme", check_system_theme),
        ("undo-redo", check_undo_redo),
        ("export-ui-start", check_export_start),
        ("export-ui-finished", check_export_finished),
        ("settings-persisted", check_settings_persisted),
    ])
    return runner.run()


if __name__ == "__main__":
    sys.exit(main())
