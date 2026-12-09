"""GTK4 user interface for the animated chart studio.

The window is a vertical layout: static preview + playback controls on top, the
Styling / Animation / Data / Export notebook below, and a status bar at the
bottom.  All slow work (matplotlib rendering, ffmpeg) happens in worker threads
and results are marshalled back with ``GLib.idle_add``.
"""

from __future__ import annotations

import copy
import os
import subprocess
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import (config, data as data_mod, exporter, functions, palettes, presets,  # noqa: E402
               project, renderer)
from .i18n import _  # noqa: E402

PREVIEW_WIDTH = 960
PREVIEW_HEIGHT = 540
PREVIEW_MAX_WIDTH = 1280
PREVIEW_MAX_HEIGHT = 1280
PREVIEW_DEBOUNCE_MS = 400
PLAYBACK_INTERVAL_MS = 33
RESIZE_DEBOUNCE_MS = 220
#: Window width from which the preview moves next to the notebook instead of
#: stacking above it (the UI is usable at the bare 700x900 minimum either way).
WIDE_LAYOUT_MIN_WIDTH = 1280


def _hex_to_rgba(value: str) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    if value and value.startswith("#") and len(value) == 7:
        try:
            rgba.red = int(value[1:3], 16) / 255.0
            rgba.green = int(value[3:5], 16) / 255.0
            rgba.blue = int(value[5:7], 16) / 255.0
            rgba.alpha = 1.0
            return rgba
        except ValueError:
            pass
    rgba.parse(value or "#808080")
    return rgba


def _rgba_to_hex(rgba: Gdk.RGBA) -> str:
    return "#{:02x}{:02x}{:02x}".format(
        int(round(rgba.red * 255)),
        int(round(rgba.green * 255)),
        int(round(rgba.blue * 255)),
    )


def _dropdown(labels: list[str], selected: int = 0) -> Gtk.DropDown:
    model = Gtk.StringList.new(labels)
    dropdown = Gtk.DropDown(model=model)
    if 0 <= selected < len(labels):
        dropdown.set_selected(selected)
    return dropdown


def _index_of(values: tuple[str, ...] | list[str], value: str, fallback: int = 0) -> int:
    try:
        return list(values).index(value)
    except ValueError:
        return fallback


class MainWindow(Gtk.ApplicationWindow):
    """Main application window and controller."""

    def __init__(self, application: Gtk.Application, settings: dict):
        super().__init__(application=application)
        self.settings = settings
        self._preview_generation = 0
        self._preview_timeout_id = 0
        self._save_timeout_id = 0
        self._play_source_id = 0
        self._playing = False
        self._preview_busy = False
        self._closing = False
        self._export_job: exporter.ExportJob | None = None
        self._export_path_user_set = False
        self._suppress_slider = False
        self._suppress_language = False
        self._marker_pick_mode = False
        self._batch_state: dict | None = None
        self._key_controller_installed = False
        self._undo_stack: list[dict] = []
        self._redo_stack: list[dict] = []
        self._undo_suppressed = False
        self._undo_snapshot = copy.deepcopy(settings)
        self._undo_last_time = 0.0
        self._layout_mode: str | None = None
        self._layout_timeout_id = 0
        self._resize_timeout_id = 0
        self._last_preview_size = (PREVIEW_WIDTH, PREVIEW_HEIGHT)
        self._install_system_theme_watch()
        self._build_ui()
        # Start in the stacked layout; the notify::width/height handlers switch
        # to side-by-side as soon as a wide window is allocated.
        self._layout_mode = "stacked"
        self._set_layout_mode("stacked")
        self.connect("close-request", self._on_close_request)
        self._check_ffmpeg(initial=True)
        self._schedule_preview(delay_ms=250)

    # ------------------------------------------------------------------ build

    def _build_ui(self) -> None:
        self.set_title(config.APP_NAME)
        try:
            width = int(self.settings.get("window_width", 1180))
            height = int(self.settings.get("window_height", 1000))
        except (TypeError, ValueError):
            width, height = 1180, 1000
        self.set_default_size(max(700, width), max(900, height))
        self.set_size_request(700, 900)

        header = Gtk.HeaderBar()
        title_label = Gtk.Label(label=_("AniGraph"))
        title_label.add_css_class("title")
        header.set_title_widget(title_label)
        self.language_dropdown = self._build_language_dropdown()
        header.pack_start(self.language_dropdown)

        self.undo_button = Gtk.Button.new_from_icon_name("edit-undo-symbolic")
        self.undo_button.set_tooltip_text(_("Undo (Ctrl+Z)"))
        self.undo_button.set_sensitive(False)
        self.undo_button.connect("clicked", self._on_undo_clicked)
        header.pack_end(self.undo_button)
        self.redo_button = Gtk.Button.new_from_icon_name("edit-redo-symbolic")
        self.redo_button.set_tooltip_text(_("Redo (Ctrl+Shift+Z)"))
        self.redo_button.set_sensitive(False)
        self.redo_button.connect("clicked", self._on_redo_clicked)
        header.pack_end(self.redo_button)

        self.presets_button = self._build_presets_button()
        header.pack_end(self.presets_button)
        self.projects_button = self._build_projects_button()
        header.pack_end(self.projects_button)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.ffmpeg_banner = Adw.Banner(
            title=_("ffmpeg was not found. Export is disabled until it is installed."))
        self.ffmpeg_banner.set_button_label(_("Re-check"))
        self.ffmpeg_banner.set_revealed(False)
        self.ffmpeg_banner.connect("button-clicked", self._on_recheck_ffmpeg)
        root.append(self.ffmpeg_banner)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        content.set_margin_top(6)
        content.set_margin_bottom(4)
        content.set_margin_start(8)
        content.set_margin_end(8)

        # Preview and controls live in separate columns so the window can stack
        # them vertically (tall/narrow) or put them side by side (16:9 screens).
        self.preview_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.preview_column.set_hexpand(True)
        self.preview_column.append(self._build_preview_area())
        self.preview_column.append(self._build_playback_bar())

        self.controls_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.controls_column.set_vexpand(True)
        self.controls_column.set_hexpand(True)
        self.notebook = Gtk.Notebook()
        self.notebook.set_vexpand(True)
        self.notebook.set_hexpand(True)
        self.notebook.append_page(self._build_styling_page(), Gtk.Label(label=_("Styling")))
        self.notebook.append_page(self._build_animation_page(), Gtk.Label(label=_("Animation")))
        self.notebook.append_page(self._build_data_page(), Gtk.Label(label=_("Data")))
        self.notebook.append_page(self._build_export_page(), Gtk.Label(label=_("Export")))
        self.notebook.append_page(self._build_function_page(), Gtk.Label(label=_("Function")))
        self.controls_column.append(self.notebook)

        self.status_label = Gtk.Label(label="", xalign=0.0)
        self.status_label.add_css_class("dim-label")
        self.status_label.set_margin_start(4)
        self.controls_column.append(self.status_label)

        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.content_box.set_vexpand(True)
        self.content_box.set_hexpand(True)
        self.content_box.append(self.preview_column)
        self.content_box.append(self.controls_column)
        content.append(self.content_box)

        # Everything below the header bar scrolls as one piece, so the full UI
        # (preview, controls, all notebook pages) is reachable at any window
        # size -- including the 700x900 minimum.
        self.root_scroller = Gtk.ScrolledWindow()
        self.root_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.root_scroller.set_hexpand(True)
        self.root_scroller.set_vexpand(True)
        self.root_scroller.set_child(content)
        root.append(self.root_scroller)

        self.set_titlebar(header)
        self.set_child(root)
        self._install_key_controller()
        self.connect("notify::width", self._on_window_metrics_changed)
        self.connect("notify::height", self._on_window_metrics_changed)
        self._install_css()
        self._install_drop_target()
        self._update_validation()
        self._update_frame_range(reset_value=True)
        self._sync_widgets_from_settings()

    def _install_css(self) -> None:
        css = """
        .ac-error { color: #e5484d; font-weight: bold; }
        .ac-success { color: #2f9e44; font-weight: bold; }
        .ac-warning { color: #e8a33d; }
        .ac-preview { background-color: #1a1f2b; border-radius: 8px; }
        .ac-statusbar { padding: 2px 6px; }
        .ac-section-title { font-weight: bold; margin-top: 4px; }
        .ac-language { min-width: 210px; }
        .ac-language button { padding-left: 16px; padding-right: 22px; }
        .ac-language button > box > arrow { margin-left: 12px; }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css.encode("utf-8"))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def _scroll(self, child: Gtk.Widget) -> Gtk.ScrolledWindow:
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(child)
        return scroller

    def _build_language_dropdown(self) -> Gtk.DropDown:
        self._language_codes = list(config.LANGUAGES.keys())
        labels = list(config.LANGUAGES.values())
        current = str(self.settings.get("language", "en"))
        dropdown = _dropdown(labels, _index_of(self._language_codes, current))
        dropdown.set_size_request(210, -1)
        dropdown.add_css_class("ac-language")
        dropdown.set_tooltip_text(_("Language"))
        dropdown.connect("notify::selected", self._on_language_changed)
        return dropdown

    def _build_presets_button(self) -> Gtk.MenuButton:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(8)
        box.set_margin_end(8)
        popover.set_child(box)
        button = Gtk.MenuButton()
        button.set_icon_name("document-open-symbolic")
        button.set_tooltip_text(_("Presets"))
        button.set_popover(popover)
        popover.connect("show", lambda *_: self._rebuild_presets_popover(box))
        self._presets_popover_box = box
        return button

    def _rebuild_presets_popover(self, box: Gtk.Box) -> None:
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        save_btn = Gtk.Button(label=_("Save preset…"))
        save_btn.connect("clicked", self._on_save_preset)
        load_btn = Gtk.Button(label=_("Load preset…"))
        load_btn.connect("clicked", self._on_load_preset)
        reset_btn = Gtk.Button(label=_("Reset to defaults"))
        reset_btn.connect("clicked", self._on_reset_defaults)
        box.append(save_btn)
        box.append(load_btn)
        recent = presets.recent_paths()
        recent_header = Gtk.Label(label=_("Recent"), xalign=0.0)
        recent_header.add_css_class("ac-section-title")
        box.append(Gtk.Separator())
        box.append(recent_header)
        if recent:
            for path in recent:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                item = Gtk.Button(label=Path(path).name, hexpand=True)
                item.set_tooltip_text(path)
                item.connect("clicked", self._on_load_recent, path)
                remove = Gtk.Button.new_from_icon_name("window-close-symbolic")
                remove.set_tooltip_text(_("Remove from recent"))
                remove.connect("clicked", self._on_remove_recent, path)
                row.append(item)
                row.append(remove)
                box.append(row)
        else:
            empty = Gtk.Label(label=_("No recent presets"))
            empty.add_css_class("dim-label")
            box.append(empty)

    # -------------------------------------------------------------- preview UI

    def _build_preview_area(self) -> Gtk.Widget:
        self.picture = Gtk.Picture()
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.picture.set_can_shrink(True)
        self.picture.add_css_class("ac-preview")
        self.picture.set_hexpand(True)
        self.picture.set_vexpand(True)

        self.placeholder_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.placeholder_box.set_halign(Gtk.Align.CENTER)
        self.placeholder_box.set_valign(Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_icon_name("image-x-generic-symbolic")
        icon.set_pixel_size(48)
        self.placeholder_label = Gtk.Label(label=_("Add at least one item to see a preview"))
        self.placeholder_label.add_css_class("dim-label")
        self.placeholder_box.append(icon)
        self.placeholder_box.append(self.placeholder_label)
        self.placeholder_box.set_visible(False)

        click = Gtk.GestureClick()
        click.connect("pressed", self._on_preview_clicked)
        self.picture.add_controller(click)

        self.preview_overlay = Gtk.Overlay()
        self.preview_overlay.set_child(self.picture)
        self.preview_overlay.add_overlay(self.placeholder_box)
        self.preview_overlay.set_hexpand(True)
        self.preview_overlay.set_vexpand(True)
        self.preview_overlay.connect("notify::width", self._on_preview_allocation_changed)
        self.preview_overlay.connect("notify::height", self._on_preview_allocation_changed)

        # Keep the preview at the output aspect ratio at every window size.
        self.aspect_frame = Gtk.AspectFrame()
        self.aspect_frame.set_obey_child(False)
        self.aspect_frame.set_ratio(self._preview_aspect())
        self.aspect_frame.set_child(self.preview_overlay)
        self.aspect_frame.set_hexpand(True)
        self.aspect_frame.set_vexpand(True)

        frame = Gtk.Frame()
        frame.set_child(self.aspect_frame)
        frame.set_vexpand(True)
        frame.set_size_request(-1, 300)
        return frame

    def _build_playback_bar(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.play_button = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        self.play_button.set_tooltip_text(_("Play / pause"))
        self.play_button.connect("clicked", self._on_play_clicked)
        self.frame_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.frame_scale.set_draw_value(False)
        self.frame_scale.set_hexpand(True)
        self.frame_scale.set_tooltip_text(_("Scrub animation frames"))
        self.frame_scale.connect("value-changed", self._on_frame_scale_changed)
        self.frame_label = Gtk.Label(label="0 / 0")
        self.frame_label.set_width_chars(9)
        bar.append(self.play_button)
        bar.append(self.frame_scale)
        bar.append(self.frame_label)
        return bar

    # ------------------------------------------------------------- styling page

    def _section_label(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0.0)
        label.add_css_class("ac-section-title")
        return label

    def _row(self, label_text: str, widget: Gtk.Widget) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        label = Gtk.Label(label=label_text, xalign=0.0)
        label.set_size_request(150, -1)
        widget.set_hexpand(True)
        row.append(label)
        row.append(widget)
        return row

    def _build_styling_page(self) -> Gtk.Widget:
        styling = self.settings["styling"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        box.append(self._section_label(_("Colors")))
        self.palette_dropdown = _dropdown(
            list(palettes.PALETTE_NAMES),
            _index_of(list(palettes.PALETTE_NAMES), str(styling.get("palette", "Vivid"))))
        self.palette_dropdown.connect("notify::selected", self._on_palette_changed)
        box.append(self._row(_("Palette"), self.palette_dropdown))

        self.styling_items_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._rebuild_styling_items()
        box.append(self.styling_items_box)

        self.transparent_switch = Gtk.Switch(active=bool(styling.get("background_transparent")))
        self.transparent_switch.connect("notify::active", self._on_transparent_toggled)
        box.append(self._row(_("Transparent background"), self.transparent_switch))

        self.background_button = Gtk.ColorDialogButton.new(Gtk.ColorDialog.new())
        self.background_button.set_rgba(_hex_to_rgba(str(styling.get("background", "#101828"))))
        self.background_button.connect("notify::rgba", self._on_background_changed)
        box.append(self._row(_("Background color"), self.background_button))

        box.append(self._section_label(_("Typography")))
        self.font_dropdown = _dropdown(
            list(config.FONT_FAMILIES),
            _index_of(list(config.FONT_FAMILIES), str(styling.get("font_family", "DejaVu Sans"))))
        self.font_dropdown.connect("notify::selected", self._on_font_changed)
        box.append(self._row(_("Font family"), self.font_dropdown))

        self.title_size_spin = self._spin(8, 60, 1, float(styling.get("title_size", 20)))
        self.title_size_spin.connect("value-changed", self._on_size_changed, "title_size")
        box.append(self._row(_("Title size"), self.title_size_spin))
        self.label_size_spin = self._spin(6, 40, 1, float(styling.get("label_size", 12)))
        self.label_size_spin.connect("value-changed", self._on_size_changed, "label_size")
        box.append(self._row(_("Label size"), self.label_size_spin))
        self.value_size_spin = self._spin(6, 40, 1, float(styling.get("value_size", 11)))
        self.value_size_spin.connect("value-changed", self._on_size_changed, "value_size")
        box.append(self._row(_("Value size"), self.value_size_spin))
        self.subtitle_size_spin = self._spin(
            6, 40, 1, float(styling.get("subtitle_size", 13)))
        self.subtitle_size_spin.connect("value-changed", self._on_size_changed,
                                        "subtitle_size")
        box.append(self._row(_("Subtitle size"), self.subtitle_size_spin))
        self.legend_size_spin = self._spin(6, 40, 1, float(styling.get("legend_size", 11)))
        self.legend_size_spin.connect("value-changed", self._on_size_changed, "legend_size")
        box.append(self._row(_("Legend size"), self.legend_size_spin))

        title_fonts = [_("Inherit")] + list(config.FONT_FAMILIES)
        title_font = str(styling.get("title_font_family", ""))
        title_font_index = 0
        if title_font and title_font in config.FONT_FAMILIES:
            title_font_index = config.FONT_FAMILIES.index(title_font) + 1
        self.title_font_dropdown = _dropdown(title_fonts, title_font_index)
        self.title_font_dropdown.connect("notify::selected", self._on_title_font_changed)
        box.append(self._row(_("Title font"), self.title_font_dropdown))

        self.title_bold_switch = Gtk.Switch(active=bool(styling.get("title_bold", True)))
        self.title_bold_switch.connect("notify::active", self._on_title_bold_toggled)
        box.append(self._row(_("Bold title"), self.title_bold_switch))
        self.value_bold_switch = Gtk.Switch(active=bool(styling.get("value_bold", False)))
        self.value_bold_switch.connect("notify::active", self._on_value_bold_toggled)
        box.append(self._row(_("Bold value labels"), self.value_bold_switch))

        box.append(self._section_label(_("Layout")))
        self.show_values_switch = Gtk.Switch(active=bool(styling.get("show_values", True)))
        self.show_values_switch.connect("notify::active", self._on_show_values_toggled)
        box.append(self._row(_("Show values"), self.show_values_switch))
        self.show_legend_switch = Gtk.Switch(active=bool(styling.get("show_legend", True)))
        self.show_legend_switch.connect("notify::active", self._on_show_legend_toggled)
        box.append(self._row(_("Show legend"), self.show_legend_switch))
        self.legend_dropdown = _dropdown(
            [_(config.LEGEND_POSITION_LABELS[p]) for p in config.LEGEND_POSITIONS],
            _index_of(list(config.LEGEND_POSITIONS), str(styling.get("legend_position", "right"))))
        self.legend_dropdown.connect("notify::selected", self._on_legend_position_changed)
        box.append(self._row(_("Legend position"), self.legend_dropdown))

        self.theme_dropdown = _dropdown(
            [_(config.THEME_LABELS[t]) for t in config.THEMES],
            _index_of(list(config.THEMES), str(styling.get("theme", "dark"))))
        self.theme_dropdown.connect("notify::selected", self._on_theme_changed)
        box.append(self._row(_("Chart theme"), self.theme_dropdown))

        box.append(self._section_label(_("Axes & annotations")))
        self.subtitle_entry = Gtk.Entry()
        self.subtitle_entry.set_text(str(styling.get("subtitle", "")))
        self.subtitle_entry.set_placeholder_text(_("Subtitle"))
        self.subtitle_entry.connect("changed", self._on_subtitle_changed)
        box.append(self._row(_("Subtitle"), self.subtitle_entry))
        self.x_axis_entry = Gtk.Entry()
        self.x_axis_entry.set_text(str(styling.get("x_axis_label", "")))
        self.x_axis_entry.set_placeholder_text(_("X axis title"))
        self.x_axis_entry.connect("changed", self._on_axis_label_changed, "x_axis_label")
        box.append(self._row(_("X axis title"), self.x_axis_entry))
        self.y_axis_entry = Gtk.Entry()
        self.y_axis_entry.set_text(str(styling.get("y_axis_label", "")))
        self.y_axis_entry.set_placeholder_text(_("Y axis title"))
        self.y_axis_entry.connect("changed", self._on_axis_label_changed, "y_axis_label")
        box.append(self._row(_("Y axis title"), self.y_axis_entry))

        decimals_choices = [_("Auto"), "0", "1", "2", "3", "4"]
        raw_decimals = styling.get("number_decimals")
        decimals_index = 0
        if raw_decimals is not None:
            try:
                decimals_index = max(0, min(4, int(raw_decimals))) + 1
            except (TypeError, ValueError):
                decimals_index = 0
        self.decimals_dropdown = _dropdown(decimals_choices, decimals_index)
        self.decimals_dropdown.connect("notify::selected", self._on_decimals_changed)
        box.append(self._row(_("Value decimals"), self.decimals_dropdown))

        self.prefix_entry = Gtk.Entry()
        self.prefix_entry.set_text(str(styling.get("number_prefix", "")))
        self.prefix_entry.set_placeholder_text(_("Prefix, e.g. $"))
        self.prefix_entry.connect("changed", self._on_number_affix_changed, "number_prefix")
        box.append(self._row(_("Value prefix"), self.prefix_entry))
        self.suffix_entry = Gtk.Entry()
        self.suffix_entry.set_text(str(styling.get("number_suffix", "")))
        self.suffix_entry.set_placeholder_text(_("Suffix, e.g. %"))
        self.suffix_entry.connect("changed", self._on_number_affix_changed, "number_suffix")
        box.append(self._row(_("Value suffix"), self.suffix_entry))

        box.append(self._section_label(_("Strokes")))
        self.slice_stroke_width_spin = self._spin(
            0.0, 20.0, 0.5, float(styling.get("slice_stroke_width", 1.0)), 1)
        self.slice_stroke_width_spin.connect(
            "value-changed", self._on_stroke_width_changed, "slice_stroke_width")
        box.append(self._row(_("Slice stroke width"), self.slice_stroke_width_spin))
        self.slice_stroke_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.slice_stroke_button = Gtk.ColorDialogButton.new(Gtk.ColorDialog.new())
        slice_color = str(styling.get("slice_stroke_color") or "")
        self.slice_stroke_button.set_rgba(_hex_to_rgba(slice_color or "#101828"))
        self.slice_stroke_button.set_hexpand(True)
        self.slice_stroke_button.set_tooltip_text(_("Slice outline color"))
        self.slice_stroke_button.connect(
            "notify::rgba", self._on_stroke_color_changed, "slice_stroke_color")
        reset_slice = Gtk.Button.new_from_icon_name("edit-clear-symbolic")
        reset_slice.set_tooltip_text(_("Automatic color"))
        reset_slice.connect("clicked", self._on_stroke_color_reset,
                            "slice_stroke_color", "slice_stroke_button")
        self.slice_stroke_row.append(self.slice_stroke_button)
        self.slice_stroke_row.append(reset_slice)
        box.append(self._row(_("Slice stroke color"), self.slice_stroke_row))

        self.chart_stroke_width_spin = self._spin(
            0.0, 20.0, 0.5, float(styling.get("chart_stroke_width", 0.0)), 1)
        self.chart_stroke_width_spin.connect(
            "value-changed", self._on_stroke_width_changed, "chart_stroke_width")
        box.append(self._row(_("Chart outline width"), self.chart_stroke_width_spin))
        self.chart_stroke_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.chart_stroke_button = Gtk.ColorDialogButton.new(Gtk.ColorDialog.new())
        chart_color = str(styling.get("chart_stroke_color") or "")
        self.chart_stroke_button.set_rgba(_hex_to_rgba(chart_color or "#f8fafc"))
        self.chart_stroke_button.set_hexpand(True)
        self.chart_stroke_button.set_tooltip_text(_("Whole chart outline color"))
        self.chart_stroke_button.connect(
            "notify::rgba", self._on_stroke_color_changed, "chart_stroke_color")
        reset_chart = Gtk.Button.new_from_icon_name("edit-clear-symbolic")
        reset_chart.set_tooltip_text(_("Automatic color"))
        reset_chart.connect("clicked", self._on_stroke_color_reset,
                            "chart_stroke_color", "chart_stroke_button")
        self.chart_stroke_row.append(self.chart_stroke_button)
        self.chart_stroke_row.append(reset_chart)
        box.append(self._row(_("Chart outline color"), self.chart_stroke_row))
        return box

    def _rebuild_styling_items(self) -> None:
        box = self.styling_items_box
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        colors = self.settings["styling"].setdefault("colors", {})
        items = self.settings["data"].get("items", [])
        if not items:
            hint = Gtk.Label(label=_("No items yet"), xalign=0.0)
            hint.add_css_class("dim-label")
            box.append(hint)
            return
        for index, item in enumerate(items):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            label = Gtk.Label(label=str(item.get("label", "")) or _("Item %d") % (index + 1),
                              xalign=0.0)
            label.set_size_request(150, -1)
            color = colors.get(str(index)) or palettes.get_palette(
                str(self.settings["styling"].get("palette", "Vivid")))[index % 6]
            button = Gtk.ColorDialogButton.new(Gtk.ColorDialog.new())
            button.set_rgba(_hex_to_rgba(str(color)))
            button.connect("notify::rgba", self._on_item_color_changed, index)
            reset = Gtk.Button.new_from_icon_name("edit-clear-symbolic")
            reset.set_tooltip_text(_("Use palette color"))
            reset.connect("clicked", self._on_item_color_reset, index)
            row.append(label)
            row.append(button)
            row.append(reset)
            box.append(row)

    def _spin(self, lower: float, upper: float, step: float, value: float,
              digits: int = 0) -> Gtk.SpinButton:
        spin = Gtk.SpinButton.new_with_range(lower, upper, step)
        spin.set_digits(digits)
        spin.set_value(value)
        spin.set_width_chars(8)
        return spin

    # ----------------------------------------------------------- animation page

    def _build_animation_page(self) -> Gtk.Widget:
        animation = self.settings["animation"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        box.append(self._section_label(_("Chart")))
        self.chart_type_dropdown = _dropdown(
            [_(config.CHART_TYPE_LABELS[c]) for c in config.CHART_TYPES],
            _index_of(list(config.CHART_TYPES), str(animation.get("chart_type", "bar"))))
        self.chart_type_dropdown.connect("notify::selected", self._on_chart_type_changed)
        box.append(self._row(_("Chart type"), self.chart_type_dropdown))

        self.easing_dropdown = _dropdown(
            [_(config.EASING_LABELS[e]) for e in config.EASINGS],
            _index_of(list(config.EASINGS), str(animation.get("easing", "ease_in_out"))))
        self.easing_dropdown.connect("notify::selected", self._on_easing_changed)
        box.append(self._row(_("Easing"), self.easing_dropdown))

        box.append(self._section_label(_("Timing")))
        self.duration_spin = self._spin(0.1, 30.0, 0.1, float(animation.get("duration", 2.0)), 1)
        self.duration_spin.connect("value-changed", self._on_duration_changed)
        box.append(self._row(_("Animation duration (s)"), self.duration_spin))
        self.hold_spin = self._spin(0.0, 30.0, 0.1, float(animation.get("hold", 1.0)), 1)
        self.hold_spin.connect("value-changed", self._on_hold_changed)
        box.append(self._row(_("Hold time (s)"), self.hold_spin))
        self.loop_switch = Gtk.Switch(active=bool(animation.get("loop")))
        self.loop_switch.connect("notify::active", self._on_loop_toggled)
        box.append(self._row(_("Loop playback"), self.loop_switch))
        self.stagger_spin = self._spin(0.0, 5.0, 0.1, float(animation.get("stagger", 0.0)), 1)
        self.stagger_spin.set_tooltip_text(
            _("Delay between consecutive bars or slices"))
        self.stagger_spin.connect("value-changed", self._on_stagger_changed)
        box.append(self._row(_("Stagger (s)"), self.stagger_spin))

        box.append(self._section_label(_("Pie options")))
        self.pie_direction_dropdown = _dropdown(
            [_(config.PIE_DIRECTION_LABELS[d]) for d in config.PIE_DIRECTIONS],
            _index_of(list(config.PIE_DIRECTIONS),
                      str(animation.get("pie_direction", "cw"))))
        self.pie_direction_dropdown.connect("notify::selected",
                                            self._on_pie_direction_changed)
        box.append(self._row(_("Rotation direction"), self.pie_direction_dropdown))
        self.start_angle_spin = self._spin(0, 360, 1, float(animation.get("start_angle", 90)))
        self.start_angle_spin.connect("value-changed", self._on_start_angle_changed)
        box.append(self._row(_("Start angle (deg)"), self.start_angle_spin))
        self.explode_switch = Gtk.Switch(active=bool(animation.get("explode", True)))
        self.explode_switch.connect("notify::active", self._on_explode_toggled)
        box.append(self._row(_("Explode on finish"), self.explode_switch))
        self.pie_reveal_dropdown = _dropdown(
            [_(config.PIE_REVEAL_LABELS[r]) for r in config.PIE_REVEALS],
            _index_of(list(config.PIE_REVEALS), str(animation.get("pie_reveal", "sweep"))))
        self.pie_reveal_dropdown.connect("notify::selected", self._on_pie_reveal_changed)
        box.append(self._row(_("Reveal style"), self.pie_reveal_dropdown))
        return box

    # ---------------------------------------------------------------- data page

    def _build_data_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        box.append(self._section_label(_("Chart title")))
        self.title_entry = Gtk.Entry()
        self.title_entry.set_text(str(self.settings["data"].get("title", "")))
        self.title_entry.set_placeholder_text(_("Chart title"))
        self.title_entry.connect("changed", self._on_title_changed)
        box.append(self.title_entry)

        # Quick font options for the title, next to the title editor.
        data_font_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        data_title_fonts = [_("Inherit")] + list(config.FONT_FAMILIES)
        current_title_font = str(self.settings["styling"].get("title_font_family", ""))
        data_font_index = 0
        if current_title_font and current_title_font in config.FONT_FAMILIES:
            data_font_index = config.FONT_FAMILIES.index(current_title_font) + 1
        self.data_title_font_dropdown = _dropdown(data_title_fonts, data_font_index)
        self.data_title_font_dropdown.connect("notify::selected", self._on_title_font_changed)
        data_font_row.append(self.data_title_font_dropdown)
        self.data_title_size_spin = self._spin(
            8, 60, 1, float(self.settings["styling"].get("title_size", 20)))
        self.data_title_size_spin.connect("value-changed", self._on_size_changed, "title_size")
        self.data_title_size_spin.set_tooltip_text(_("Title size"))
        data_font_row.append(self.data_title_size_spin)
        self.data_title_bold_switch = Gtk.Switch(
            active=bool(self.settings["styling"].get("title_bold", True)))
        self.data_title_bold_switch.set_tooltip_text(_("Bold title"))
        self.data_title_bold_switch.connect("notify::active", self._on_title_bold_toggled)
        data_font_row.append(self.data_title_bold_switch)
        self.data_font_row = data_font_row
        box.append(data_font_row)

        self.data_mode_hint = Gtk.Label(
            label=_("Function graphs use the Function tab; data rows are ignored."),
            xalign=0.0)
        self.data_mode_hint.set_wrap(True)
        self.data_mode_hint.add_css_class("dim-label")
        self.data_mode_hint.set_visible(False)
        box.append(self.data_mode_hint)

        self.data_items_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        import_btn = Gtk.Button(label=_("Import CSV / JSON…"))
        import_btn.connect("clicked", self._on_import_data)
        clear_btn = Gtk.Button(label=_("Clear all"))
        clear_btn.connect("clicked", self._on_clear_items)
        buttons.append(import_btn)
        buttons.append(clear_btn)
        self.data_items_container.append(buttons)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        label_header = Gtk.Label(label=_("Label"), xalign=0.0, hexpand=True)
        value_header = Gtk.Label(label=_("Value"), xalign=0.0)
        value_header.set_size_request(120, -1)
        header.append(label_header)
        header.append(value_header)
        header.append(Gtk.Label(label="", width_chars=3))
        for widget in (label_header, value_header):
            widget.add_css_class("dim-label")
        self.data_items_container.append(header)

        self.items_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._rebuild_items_editor()
        self.data_items_container.append(self.items_box)

        # "Add item" sits below the rows it appends to.
        self.add_item_button = Gtk.Button(label=_("Add item"))
        self.add_item_button.set_halign(Gtk.Align.START)
        self.add_item_button.connect("clicked", self._on_add_item)
        self.data_items_container.append(self.add_item_button)
        box.append(self.data_items_container)

        self.validation_label = Gtk.Label(label="", xalign=0.0)
        self.hint_label = Gtk.Label(label="", xalign=0.0)
        self.hint_label.set_wrap(True)
        self.hint_label.add_css_class("dim-label")
        box.append(self.validation_label)
        box.append(self.hint_label)
        return box

    def _rebuild_items_editor(self) -> None:
        box = self.items_box
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        items = self.settings["data"].setdefault("items", [])
        for index, item in enumerate(items):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            label_entry = Gtk.Entry()
            label_entry.set_text(str(item.get("label", "")))
            label_entry.set_placeholder_text(_("Label"))
            label_entry.set_hexpand(True)
            label_entry.connect("changed", self._on_item_label_changed, index)
            value_spin = self._spin(-1000000, 1000000, 0.5,
                                    float(item.get("value", 0.0)), 2)
            value_spin.connect("value-changed", self._on_item_value_changed, index)
            remove_btn = Gtk.Button.new_from_icon_name("list-remove-symbolic")
            remove_btn.set_tooltip_text(_("Remove item"))
            remove_btn.connect("clicked", self._on_remove_item, index)
            row.append(label_entry)
            row.append(value_spin)
            row.append(remove_btn)
            box.append(row)

    # -------------------------------------------------------------- export page

    def _build_export_page(self) -> Gtk.Widget:
        export = self.settings["export"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        frame_label = self._section_label(_("Output format"))
        box.append(frame_label)
        self.format_dropdown = _dropdown(
            [_(config.FORMAT_LABELS[f]) for f in config.EXPORT_FORMATS],
            _index_of(list(config.EXPORT_FORMATS), str(export.get("format", "mp4"))))
        self.format_dropdown.connect("notify::selected", self._on_format_changed)
        box.append(self._row(_("Format"), self.format_dropdown))

        self.resolution_dropdown = _dropdown(
            list(palettes.RESOLUTIONS.keys()) + [_("Custom")],
            _index_of(list(palettes.RESOLUTIONS.keys()),
                      str(export.get("resolution", "1080p"))))
        self.resolution_dropdown.connect("notify::selected", self._on_resolution_changed)
        box.append(self._row(_("Resolution"), self.resolution_dropdown))

        size_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.width_spin = self._spin(320, 7680, 2, float(export.get("width", 1920)))
        self.height_spin = self._spin(240, 4320, 2, float(export.get("height", 1080)))
        self.width_spin.connect("value-changed", self._on_custom_size_changed)
        self.height_spin.connect("value-changed", self._on_custom_size_changed)
        size_row.append(self.width_spin)
        size_row.append(Gtk.Label(label="×"))
        size_row.append(self.height_spin)
        box.append(self._row(_("Size (px)"), size_row))

        self.fps_spin = self._spin(10, 60, 1, float(export.get("fps", 30)))
        self.fps_spin.connect("value-changed", self._on_fps_changed)
        box.append(self._row(_("FPS"), self.fps_spin))

        self.transparent_export_switch = Gtk.Switch(active=bool(export.get("transparent")))
        self.transparent_export_switch.connect("notify::active", self._on_export_transparent)
        box.append(self._row(_("Transparent background"), self.transparent_export_switch))

        box.append(self._section_label(_("Destination")))
        path_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.output_entry = Gtk.Entry()
        self.output_entry.set_hexpand(True)
        self.output_entry.set_editable(False)
        self.output_entry.set_text(str(self._default_output_path()))
        self.output_entry.connect("changed", self._on_output_path_edited)
        choose_btn = Gtk.Button(label=_("Choose…"))
        choose_btn.connect("clicked", self._on_choose_output)
        path_row.append(self.output_entry)
        path_row.append(choose_btn)
        box.append(path_row)

        self.open_folder_switch = Gtk.Switch(active=bool(export.get("open_folder", True)))
        self.open_folder_switch.connect("notify::active", self._on_open_folder_toggled)
        box.append(self._row(_("Open folder after export"), self.open_folder_switch))

        box.append(self._section_label(_("Extras")))
        self.current_frame_button = Gtk.Button(label=_("Export current frame as PNG…"))
        self.current_frame_button.connect("clicked", self._on_export_current_frame)
        box.append(self.current_frame_button)

        self.batch_switch = Gtk.Switch(active=bool(export.get("batch_resolutions")))
        self.batch_switch.connect("notify::active", self._on_batch_toggled)
        box.append(self._row(_("Batch export resolutions"), self.batch_switch))
        batch_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        batch_sizes = list(export.get("batch_sizes") or ["1080p"])
        self.batch_checks: dict[str, Gtk.CheckButton] = {}
        for name in palettes.RESOLUTIONS:
            check = Gtk.CheckButton(label=name)
            check.set_active(name in batch_sizes)
            check.connect("toggled", self._on_batch_size_toggled, name)
            self.batch_checks[name] = check
            batch_box.append(check)
        self.batch_box = batch_box
        box.append(batch_box)

        action_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.export_button = Gtk.Button(label=_("Export animation"))
        self.export_button.add_css_class("suggested-action")
        self.export_button.connect("clicked", self._on_export_clicked)
        self.cancel_button = Gtk.Button(label=_("Cancel"))
        self.cancel_button.set_sensitive(False)
        self.cancel_button.connect("clicked", self._on_cancel_export)
        action_row.append(self.export_button)
        action_row.append(self.cancel_button)
        box.append(action_row)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_show_text(False)
        box.append(self.progress_bar)
        progress_labels = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.stage_label = Gtk.Label(label="", xalign=0.0, hexpand=True)
        self.eta_label = Gtk.Label(label="", xalign=1.0)
        self.eta_label.add_css_class("dim-label")
        progress_labels.append(self.stage_label)
        progress_labels.append(self.eta_label)
        box.append(progress_labels)
        return box

    # ------------------------------------------------------------ state helpers

    def _current_data(self) -> data_mod.ChartData:
        return data_mod.data_from_dict(self.settings.get("data", {}))

    def _spec(self) -> dict:
        styling = dict(self.settings.get("styling", {}))
        if str(styling.get("theme", "dark")) == "system":
            styling["theme"] = "dark" if self._system_dark() else "light"
        return {
            "styling": styling,
            "animation": self.settings.get("animation", {}),
            "function": self.settings.get("function", {}),
        }

    def _current_frame(self) -> int:
        if getattr(self, "frame_scale", None) is None:
            return 0
        return int(round(self.frame_scale.get_value()))

    def _animation(self) -> dict:
        return self.settings.setdefault("animation", {})

    def _default_output_path(self) -> Path:
        export = self.settings.get("export", {})
        directory = Path(str(export.get("output_dir") or Path.home() / "Videos"))
        fmt = str(export.get("format", "mp4"))
        extension = palettes.default_output_extension(fmt)
        return directory / f"animated_chart{extension}"

    def _current_export_path(self) -> Path:
        text = self.output_entry.get_text().strip()
        return Path(text).expanduser() if text else self._default_output_path()

    def _update_frame_range(self, reset_value: bool = False) -> None:
        frames = renderer.frame_count(self._animation())
        last = max(0, frames - 1)
        self._suppress_slider = True
        self.frame_scale.set_range(0, max(1, last))
        if reset_value or self.frame_scale.get_value() > last:
            self.frame_scale.set_value(last)
        self._suppress_slider = False
        current = int(round(self.frame_scale.get_value()))
        self.frame_label.set_text(f"{current + 1} / {frames}")

    # --------------------------------------------------------------- preview

    def _output_size(self) -> tuple[int, int]:
        export = self.settings.get("export") or {}
        try:
            width = max(16, int(export.get("width", 1280)))
            height = max(16, int(export.get("height", 720)))
        except (TypeError, ValueError):
            width, height = 1280, 720
        return width, height

    def _preview_aspect(self) -> float:
        width, height = self._output_size()
        return width / float(height) if height else 16.0 / 9.0

    def _preview_render_size(self) -> tuple[int, int]:
        """Rendered pixel size for the live preview; follows the widget size."""

        width, height = PREVIEW_WIDTH, PREVIEW_HEIGHT
        overlay = getattr(self, "preview_overlay", None)
        if overlay is not None:
            alloc_w = overlay.get_width()
            alloc_h = overlay.get_height()
            if alloc_w >= 160 and alloc_h >= 90:
                width, height = alloc_w, alloc_h
        aspect = self._preview_aspect()
        if width / float(height) > aspect:
            width = max(160, int(round(height * aspect)))
        else:
            height = max(90, int(round(width / aspect)))
        scale = min(1.0, PREVIEW_MAX_WIDTH / float(width),
                    PREVIEW_MAX_HEIGHT / float(height))
        if scale < 1.0:
            width = int(round(width * scale))
            height = int(round(height * scale))
        return max(160, (width // 2) * 2), max(90, (height // 2) * 2)

    def _sync_preview_aspect(self) -> None:
        if hasattr(self, "aspect_frame"):
            self.aspect_frame.set_ratio(self._preview_aspect())
        if not self._closing:
            self._schedule_preview(delay_ms=150)

    def _on_preview_allocation_changed(self, *_args) -> None:
        if self._closing:
            return
        if self._resize_timeout_id:
            GLib.source_remove(self._resize_timeout_id)
        self._resize_timeout_id = GLib.timeout_add(
            RESIZE_DEBOUNCE_MS, self._after_preview_resize)

    def _after_preview_resize(self) -> bool:
        self._resize_timeout_id = 0
        self._schedule_preview(delay_ms=60)
        return False

    def _on_window_metrics_changed(self, *_args) -> None:
        if self._closing:
            return
        if self._layout_timeout_id:
            GLib.source_remove(self._layout_timeout_id)
        self._layout_timeout_id = GLib.timeout_add(120, self._apply_responsive_layout)

    def _apply_responsive_layout(self) -> bool:
        self._layout_timeout_id = 0
        width = self.get_width()
        height = self.get_height()
        if width <= 0 or height <= 0:
            return False
        mode = ("wide" if width >= WIDE_LAYOUT_MIN_WIDTH and width >= height * 1.2
                else "stacked")
        if mode != self._layout_mode:
            self._layout_mode = mode
            self._set_layout_mode(mode)
        return False

    def _set_layout_mode(self, mode: str) -> None:
        if not hasattr(self, "content_box"):
            return
        if mode == "wide":
            self.content_box.set_orientation(Gtk.Orientation.HORIZONTAL)
            self.preview_column.set_vexpand(True)
            self.preview_column.set_hexpand(True)
            self.aspect_frame.set_size_request(-1, -1)
            self.aspect_frame.set_vexpand(True)
            self.controls_column.set_size_request(520, -1)
            self.controls_column.set_vexpand(True)
            self.controls_column.set_hexpand(False)
        else:
            self.content_box.set_orientation(Gtk.Orientation.VERTICAL)
            self.preview_column.set_vexpand(False)
            self.preview_column.set_hexpand(True)
            self.aspect_frame.set_size_request(-1, 320)
            self.aspect_frame.set_vexpand(False)
            self.controls_column.set_size_request(-1, -1)
            self.controls_column.set_vexpand(True)
            self.controls_column.set_hexpand(True)

    def _schedule_preview(self, delay_ms: int = PREVIEW_DEBOUNCE_MS) -> None:
        if self._closing:
            return
        if self._preview_timeout_id:
            GLib.source_remove(self._preview_timeout_id)
            self._preview_timeout_id = 0
        self._preview_timeout_id = GLib.timeout_add(max(0, delay_ms), self._kick_preview)

    def _kick_preview(self) -> bool:
        self._preview_timeout_id = 0
        chart_data = self._current_data()
        if not self._preview_ready():
            self._show_placeholder(True)
            return False
        self._preview_generation += 1
        generation = self._preview_generation
        spec = self._spec()
        frame = self._current_frame()
        if self._preview_busy:
            return False
        self._preview_busy = True
        width, height = self._preview_render_size()
        self._last_preview_size = (width, height)

        def worker() -> None:
            try:
                rgba = renderer.render_frame_rgba(spec, chart_data, frame, width, height)
                png = renderer.rgba_to_png(rgba)
            except Exception as exc:  # noqa: BLE001 - shown in the status bar
                GLib.idle_add(self._preview_failed, generation, str(exc))
                return
            GLib.idle_add(self._apply_preview, generation, png)

        threading.Thread(target=worker, name="preview-render", daemon=True).start()
        return False

    def _preview_failed(self, generation: int, message: str) -> bool:
        self._preview_busy = False
        if generation == self._preview_generation:
            self._set_status(_("Preview error: %s") % message, error=True)
        return False

    def _apply_preview(self, generation: int, png: bytes) -> bool:
        self._preview_busy = False
        if self._closing:
            return False
        if generation != self._preview_generation:
            # A newer request arrived while this render was in flight; make sure
            # the canvas catches up instead of keeping the stale frame.
            self._schedule_preview(delay_ms=40)
            return False
        try:
            texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(png))
        except Exception as exc:  # noqa: BLE001
            self._set_status(_("Preview error: %s") % exc, error=True)
            return False
        self.picture.set_paintable(texture)
        self._show_placeholder(False)
        return False

    def _preview_ready(self) -> bool:
        """True when the current chart type has something to render."""

        if str(self._animation().get("chart_type", "bar")) == "function":
            ok, _hints = self._validation_issues()
            return ok
        return bool(self._current_data().items)

    def _refresh_placeholder_text(self) -> None:
        if not hasattr(self, "placeholder_label"):
            return
        if str(self._animation().get("chart_type", "bar")) == "function":
            text = _("Add a valid expression to see a preview")
        else:
            text = _("Add at least one item to see a preview")
        self.placeholder_label.set_text(text)

    def _show_placeholder(self, visible: bool) -> None:
        self._refresh_placeholder_text()
        self.placeholder_box.set_visible(visible)
        self.picture.set_visible(not visible)

    # --------------------------------------------------------------- playback

    def _on_play_clicked(self, _button) -> None:
        if self._playing:
            self._stop_playback()
        else:
            self._playing = True
            self.play_button.set_icon_name("media-playback-pause-symbolic")
            if int(round(self.frame_scale.get_value())) >= renderer.frame_count(self._animation()) - 1:
                self._set_frame(0)
            self._play_source_id = GLib.timeout_add(PLAYBACK_INTERVAL_MS, self._play_tick)
            self._render_current_frame()

    def _stop_playback(self) -> None:
        self._playing = False
        self.play_button.set_icon_name("media-playback-start-symbolic")
        if self._play_source_id:
            GLib.source_remove(self._play_source_id)
            self._play_source_id = 0

    def _play_tick(self) -> bool:
        if not self._playing:
            return False
        frames = renderer.frame_count(self._animation())
        last = max(0, frames - 1)
        current = int(round(self.frame_scale.get_value()))
        nxt = current + 1
        if nxt > last:
            if bool(self._animation().get("loop")):
                nxt = 0
            else:
                self._stop_playback()
                return False
        self._set_frame(nxt, from_playback=True)
        self._render_current_frame()
        return True

    def _set_frame(self, frame: int, from_playback: bool = False) -> None:
        frames = renderer.frame_count(self._animation())
        last = max(0, frames - 1)
        frame = max(0, min(last, frame))
        self._suppress_slider = True
        self.frame_scale.set_value(frame)
        self._suppress_slider = False
        self.frame_label.set_text(f"{frame + 1} / {frames}")

    def _render_current_frame(self) -> None:
        if self._preview_busy or self._closing:
            return
        chart_data = self._current_data()
        if not self._preview_ready():
            self._show_placeholder(True)
            return
        self._preview_generation += 1
        generation = self._preview_generation
        spec = self._spec()
        frame = self._current_frame()
        self._preview_busy = True
        width, height = self._preview_render_size()
        self._last_preview_size = (width, height)

        def worker() -> None:
            try:
                rgba = renderer.render_frame_rgba(spec, chart_data, frame, width, height)
                png = renderer.rgba_to_png(rgba)
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(self._preview_failed, generation, str(exc))
                return
            GLib.idle_add(self._apply_preview, generation, png)

        threading.Thread(target=worker, name="preview-scrub", daemon=True).start()

    def _on_frame_scale_changed(self, scale: Gtk.Scale) -> None:
        if self._suppress_slider:
            return
        frames = renderer.frame_count(self._animation())
        current = int(round(scale.get_value()))
        self.frame_label.set_text(f"{current + 1} / {frames}")
        if self._playing:
            return
        self._schedule_preview(delay_ms=80)

    # --------------------------------------------------------------- callbacks

    def _on_language_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        if self._suppress_language:
            return
        index = dropdown.get_selected()
        if index < 0 or index >= len(self._language_codes):
            return
        code = self._language_codes[index]
        if code == str(self.settings.get("language", "en")):
            return
        self.settings["language"] = code
        from . import i18n

        i18n.setup(code)
        self._save_now()
        self._rebuild_ui()

    def _rebuild_ui(self) -> None:
        self._preview_generation += 1
        self._stop_playback()
        if self._preview_timeout_id:
            GLib.source_remove(self._preview_timeout_id)
            self._preview_timeout_id = 0
        self._suppress_language = True
        self._build_ui()
        self._suppress_language = False
        self._schedule_preview(delay_ms=80)

    def _sync_widgets_from_settings(self) -> None:
        """Reflect current settings in widgets that were built from defaults."""

        animation = self._animation()
        chart_type = str(animation.get("chart_type", "bar"))
        is_pie = chart_type in ("pie", "donut")
        self.pie_direction_dropdown.set_sensitive(is_pie)
        self.start_angle_spin.set_sensitive(is_pie)
        self.explode_switch.set_sensitive(is_pie)
        if hasattr(self, "pie_reveal_dropdown"):
            self.pie_reveal_dropdown.set_sensitive(is_pie)
        is_function = chart_type == "function"
        if hasattr(self, "function_box"):
            self.function_box.set_sensitive(is_function)
            self.function_hint.set_visible(not is_function)
        if hasattr(self, "data_items_container"):
            self.data_items_container.set_visible(not is_function)
            self.data_mode_hint.set_visible(is_function)
        show_legend = bool(self.settings["styling"].get("show_legend", True))
        self.legend_dropdown.set_sensitive(show_legend)
        self.transparent_switch.set_sensitive(True)
        self.background_button.set_sensitive(
            not bool(self.settings["styling"].get("background_transparent")))
        if hasattr(self, "marker_pick_button"):
            self.marker_pick_button.set_sensitive(is_function)
        self._sync_batch_controls()
        self._sync_export_controls()

    def _sync_export_controls(self) -> None:
        export = self.settings["export"]
        fmt = str(export.get("format", "mp4"))
        transparent_supported = palettes.is_transparent_supported(fmt)
        self.transparent_export_switch.set_sensitive(transparent_supported)
        if not transparent_supported:
            prev = bool(export.get("transparent"))
            self.transparent_export_switch.set_active(False)
            export["transparent"] = False
            if prev:
                pass
        resolution = str(export.get("resolution", "1080p"))
        is_custom = resolution not in palettes.RESOLUTIONS
        self.width_spin.set_sensitive(is_custom)
        self.height_spin.set_sensitive(is_custom)
        self.output_entry.set_text(str(self._export_display_path()))
        self._update_validation()

    def _export_display_path(self) -> Path:
        export = self.settings["export"]
        explicit = export.get("path")
        if explicit:
            return Path(str(explicit)).expanduser()
        return self._default_output_path()

    # --------------------------------------------------------------- validation

    def _validation_issues(self) -> tuple[bool, list]:
        return self._collect_issues()

    def _collect_issues(self) -> tuple[bool, list]:
        chart_type = str(self._animation().get("chart_type", "bar"))
        if chart_type == "function":
            func = self.settings.get("function")
            raw = functions.validate_function_settings(func if func else {})
            issues = [data_mod.ValidationIssue(level, "function", message, hint or "")
                      for level, message, hint in raw]
        else:
            issues = data_mod.validate(self._current_data(), chart_type)
        return (not data_mod.has_errors(issues)), issues

    def _update_validation(self) -> tuple[bool, list[str]]:
        ok, issues = self._collect_issues()
        status_text = data_mod.format_status(issues)
        if hasattr(self, "validation_label"):
            self.validation_label.set_text(status_text)
            for css in ("ac-error", "ac-success", "ac-warning"):
                self.validation_label.remove_css_class(css)
            self.validation_label.add_css_class("ac-success" if ok else "ac-error")
        hints = []
        for issue in issues:
            text = issue.message
            if issue.hint:
                text = f"{text} — {issue.hint}"
            hints.append(f"• {text}")
        if hasattr(self, "hint_label"):
            self.hint_label.set_text("\n".join(hints))
        if hasattr(self, "export_button"):
            self.export_button.set_sensitive(ok and exporter.ffmpeg_available())
        return ok, hints

    # -------------------------------------------------------------- shortcuts

    def _install_key_controller(self) -> None:
        if self._key_controller_installed:
            return
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self._on_global_key_pressed)
        self.add_controller(controller)
        self._key_controller_installed = True

    def _on_global_key_pressed(self, _controller, keyval, _keycode, state) -> bool:
        control = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if not control:
            return False
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if keyval in (Gdk.KEY_z, Gdk.KEY_Z):
            if shift:
                self._redo()
            else:
                self._undo()
            return True
        if keyval in (Gdk.KEY_y, Gdk.KEY_Y):
            self._redo()
            return True
        return False

    # ---------------------------------------------------------------- undo/redo

    def _on_undo_clicked(self, _button=None) -> None:
        self._undo()

    def _on_redo_clicked(self, _button=None) -> None:
        self._redo()

    def _update_undo_buttons(self) -> None:
        if hasattr(self, "undo_button"):
            self.undo_button.set_sensitive(bool(self._undo_stack))
            self.redo_button.set_sensitive(bool(self._redo_stack))

    def _record_undo(self) -> None:
        """Remember the settings state before the change that is being saved."""

        if self._undo_suppressed:
            return
        current = copy.deepcopy(self.settings)
        if current == self._undo_snapshot:
            return
        now = time.monotonic()
        # Coalesce rapid edits (typing, dragging a spin button) into one step.
        if not (self._undo_stack and now - self._undo_last_time < 0.8):
            self._undo_stack.append(self._undo_snapshot)
            if len(self._undo_stack) > 60:
                del self._undo_stack[0]
        self._undo_snapshot = current
        self._undo_last_time = now
        self._redo_stack.clear()
        self._update_undo_buttons()

    def _undo(self) -> None:
        if not self._undo_stack:
            return
        current = copy.deepcopy(self.settings)
        snapshot = self._undo_stack.pop()
        self._redo_stack.append(current)
        self._apply_history_snapshot(snapshot)
        self._set_status(_("Undone"))

    def _redo(self) -> None:
        if not self._redo_stack:
            return
        current = copy.deepcopy(self.settings)
        snapshot = self._redo_stack.pop()
        self._undo_stack.append(current)
        self._apply_history_snapshot(snapshot)
        self._set_status(_("Redone"))

    def _apply_history_snapshot(self, snapshot: dict) -> None:
        page = self.notebook.get_current_page() if hasattr(self, "notebook") else 0
        self._undo_suppressed = True
        try:
            self.settings.clear()
            self.settings.update(copy.deepcopy(snapshot))
            self._undo_snapshot = copy.deepcopy(self.settings)
            self._undo_last_time = 0.0
            self._rebuild_ui()
            if hasattr(self, "notebook") and page >= 0:
                self.notebook.set_current_page(
                    min(page, max(0, self.notebook.get_n_pages() - 1)))
        finally:
            self._undo_suppressed = False
        self._update_undo_buttons()
        self._update_validation()
        self._save_now()
        self._schedule_preview(delay_ms=80)

    # --------------------------------------------------------------- settings

    def _schedule_save(self) -> None:
        self._record_undo()
        if self._save_timeout_id:
            GLib.source_remove(self._save_timeout_id)
        self._save_timeout_id = GLib.timeout_add(600, self._save_from_timeout)

    def _save_from_timeout(self) -> bool:
        self._save_timeout_id = 0
        self._save_now()
        return False

    def _save_now(self) -> None:
        self.settings["window_width"] = self.get_width()
        self.settings["window_height"] = self.get_height()
        try:
            config.save_settings(self.settings)
        except OSError as exc:
            self._set_status(_("Settings not saved: %s") % exc, error=True)

    def _on_close_request(self, _window) -> bool:
        self._closing = True
        self._preview_generation += 1
        if self._export_job is not None:
            self._export_job.cancel()
        self._stop_playback()
        self._save_now()
        return False

    def _set_status(self, message: str, error: bool = False) -> None:
        label = getattr(self, "status_label", None)
        if label is None:
            return
        label.set_text(str(message))
        for css in ("ac-error", "ac-warning"):
            label.remove_css_class(css)
        if error:
            label.add_css_class("ac-error")

    # ----------------------------------------------------------- shared updates

    def _on_style_changed(self) -> None:
        self._update_validation()
        self._schedule_preview()
        self._schedule_save()

    def _on_animation_changed(self, redraw: bool = True) -> None:
        self._update_frame_range(reset_value=False)
        self._sync_widgets_from_settings()
        self._update_validation()
        if redraw:
            self._schedule_preview()
        self._schedule_save()

    # styling callbacks

    def _on_palette_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(palettes.PALETTE_NAMES):
            self.settings["styling"]["palette"] = palettes.PALETTE_NAMES[index]
            self.settings["styling"]["colors"] = {}
            self._rebuild_styling_items()
            self._on_style_changed()

    def _on_item_color_changed(self, button: Gtk.ColorDialogButton, _pspec, index: int) -> None:
        color = _rgba_to_hex(button.get_rgba())
        self.settings["styling"].setdefault("colors", {})[str(index)] = color
        self._on_style_changed()

    def _on_item_color_reset(self, _button, index: int) -> None:
        self.settings["styling"].setdefault("colors", {}).pop(str(index), None)
        self._rebuild_styling_items()
        self._on_style_changed()

    def _on_transparent_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["styling"]["background_transparent"] = switch.get_active()
        self.background_button.set_sensitive(not switch.get_active())
        self._on_style_changed()

    def _on_background_changed(self, button: Gtk.ColorDialogButton, _pspec) -> None:
        self.settings["styling"]["background"] = _rgba_to_hex(button.get_rgba())
        self._on_style_changed()

    def _on_font_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(config.FONT_FAMILIES):
            self.settings["styling"]["font_family"] = config.FONT_FAMILIES[index]
            self._on_style_changed()

    def _on_size_changed(self, spin: Gtk.SpinButton, key: str) -> None:
        self.settings["styling"][key] = int(spin.get_value())
        self._on_style_changed()

    def _on_show_values_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["styling"]["show_values"] = switch.get_active()
        self._on_style_changed()

    def _on_show_legend_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["styling"]["show_legend"] = switch.get_active()
        self.legend_dropdown.set_sensitive(switch.get_active())
        self._on_style_changed()

    def _on_legend_position_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(config.LEGEND_POSITIONS):
            self.settings["styling"]["legend_position"] = config.LEGEND_POSITIONS[index]
            self._on_style_changed()

    def _on_theme_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(config.THEMES):
            self.settings["styling"]["theme"] = config.THEMES[index]
            self._on_style_changed()

    def _on_title_font_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if index <= 0:
            self.settings["styling"]["title_font_family"] = ""
        elif index - 1 < len(config.FONT_FAMILIES):
            self.settings["styling"]["title_font_family"] = config.FONT_FAMILIES[index - 1]
        self._on_style_changed()

    def _on_title_bold_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["styling"]["title_bold"] = switch.get_active()
        self._on_style_changed()

    def _on_value_bold_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["styling"]["value_bold"] = switch.get_active()
        self._on_style_changed()

    def _on_stroke_width_changed(self, spin: Gtk.SpinButton, key: str) -> None:
        self.settings["styling"][key] = max(0.0, float(spin.get_value()))
        self._on_style_changed()

    def _on_stroke_color_changed(self, button: Gtk.ColorDialogButton, _pspec,
                                 key: str) -> None:
        self.settings["styling"][key] = _rgba_to_hex(button.get_rgba())
        self._on_style_changed()

    def _on_stroke_color_reset(self, _button, key: str, attr: str) -> None:
        self.settings["styling"][key] = ""
        widget = getattr(self, attr, None)
        if widget is not None:
            widget.set_rgba(_hex_to_rgba("#101828"))
        self._on_style_changed()

    # animation callbacks

    def _on_chart_type_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(config.CHART_TYPES):
            self.settings["animation"]["chart_type"] = config.CHART_TYPES[index]
            if config.CHART_TYPES[index] != "function":
                self._marker_pick_mode = False
                if hasattr(self, "marker_pick_button"):
                    self.marker_pick_button.set_active(False)
            self._on_animation_changed()

    def _on_easing_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(config.EASINGS):
            self.settings["animation"]["easing"] = config.EASINGS[index]
            self._on_animation_changed()

    def _on_duration_changed(self, spin: Gtk.SpinButton) -> None:
        self.settings["animation"]["duration"] = max(0.1, float(spin.get_value()))
        self._on_animation_changed()

    def _on_hold_changed(self, spin: Gtk.SpinButton) -> None:
        self.settings["animation"]["hold"] = max(0.0, float(spin.get_value()))
        self._on_animation_changed()

    def _on_loop_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["animation"]["loop"] = switch.get_active()
        self._on_animation_changed(redraw=False)

    def _on_pie_direction_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(config.PIE_DIRECTIONS):
            self.settings["animation"]["pie_direction"] = config.PIE_DIRECTIONS[index]
            self._on_animation_changed()

    def _on_start_angle_changed(self, spin: Gtk.SpinButton) -> None:
        self.settings["animation"]["start_angle"] = float(spin.get_value())
        self._on_animation_changed()

    def _on_explode_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["animation"]["explode"] = switch.get_active()
        self._on_animation_changed()

    def _on_pie_reveal_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(config.PIE_REVEALS):
            self.settings["animation"]["pie_reveal"] = config.PIE_REVEALS[index]
            self._on_animation_changed()

    def _on_stagger_changed(self, spin: Gtk.SpinButton) -> None:
        self.settings["animation"]["stagger"] = max(0.0, float(spin.get_value()))
        self._on_animation_changed()

    # data callbacks

    def _on_title_changed(self, entry: Gtk.Entry) -> None:
        self.settings["data"]["title"] = entry.get_text()
        self._on_data_changed(redraw=True)

    def _on_item_label_changed(self, entry: Gtk.Entry, index: int) -> None:
        items = self.settings["data"].setdefault("items", [])
        if 0 <= index < len(items):
            items[index]["label"] = entry.get_text()
            self._on_data_changed(redraw=True)

    def _on_item_value_changed(self, spin: Gtk.SpinButton, index: int) -> None:
        items = self.settings["data"].setdefault("items", [])
        if 0 <= index < len(items):
            items[index]["value"] = float(spin.get_value())
            self._on_data_changed(redraw=True)

    def _on_data_changed(self, redraw: bool = True) -> None:
        self._update_validation()
        if redraw:
            self._schedule_preview()
        self._schedule_save()
        if hasattr(self, "styling_items_box"):
            self._schedule_styling_rebuild()

    def _schedule_styling_rebuild(self) -> None:
        if getattr(self, "_styling_rebuild_id", 0):
            GLib.source_remove(self._styling_rebuild_id)
        self._styling_rebuild_id = GLib.timeout_add(500, self._do_styling_rebuild)

    def _do_styling_rebuild(self) -> bool:
        self._styling_rebuild_id = 0
        if hasattr(self, "styling_items_box"):
            self._rebuild_styling_items()
        return False

    def _on_add_item(self, _button) -> None:
        items = self.settings["data"].setdefault("items", [])
        items.append({"label": _("Item %d") % (len(items) + 1), "value": 10.0, "color": None})
        self._rebuild_items_editor()
        self._on_data_changed()

    def _on_remove_item(self, _button, index: int) -> None:
        items = self.settings["data"].setdefault("items", [])
        if 0 <= index < len(items):
            items.pop(index)
            self._rebuild_items_editor()
            self._rebuild_styling_items()
            self._on_data_changed()

    def _on_import_data(self, _button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Import chart data"))
        file_filter = Gtk.FileFilter()
        file_filter.set_name(_("CSV and JSON files"))
        file_filter.add_pattern("*.csv")
        file_filter.add_pattern("*.json")
        file_filter.add_pattern("*.txt")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(file_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(file_filter)
        dialog.open(self, None, self._on_import_data_done)

    def _on_import_data_done(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return
        if gfile is None or gfile.get_path() is None:
            return
        self._load_data_path(Path(gfile.get_path()))

    def _load_data_path(self, path: Path) -> None:
        try:
            chart = data_mod.load_data_file(path)
        except (ValueError, OSError) as exc:
            self._set_status(_("Import failed: %s") % exc, error=True)
            return
        self.settings["data"] = data_mod.data_to_dict(chart)
        if str(self._animation().get("chart_type", "bar")) == "function":
            self.settings["animation"]["chart_type"] = "bar"
        self._rebuild_ui()
        self._set_status(_("Imported %d items from %s") % (len(chart.items), path.name))

    # export callbacks

    def _on_format_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if not (0 <= index < len(config.EXPORT_FORMATS)):
            return
        fmt = config.EXPORT_FORMATS[index]
        self.settings["export"]["format"] = fmt
        if not self._export_path_user_set:
            current = self._current_export_path()
            extension = palettes.default_output_extension(fmt)
            new_path = current.with_suffix(extension) if extension else current
            self.settings["export"]["path"] = str(new_path)
            self.output_entry.set_text(str(new_path))
        self._sync_export_controls()
        self._schedule_save()

    def _on_resolution_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        keys = list(palettes.RESOLUTIONS.keys())
        if 0 <= index < len(keys):
            name = keys[index]
            self.settings["export"]["resolution"] = name
            width, height = palettes.RESOLUTIONS[name]
            self.settings["export"]["width"] = width
            self.settings["export"]["height"] = height
            self.width_spin.set_value(width)
            self.height_spin.set_value(height)
        else:
            self.settings["export"]["resolution"] = "custom"
        self._sync_export_controls()
        self._sync_preview_aspect()
        self._schedule_save()

    def _on_custom_size_changed(self, _spin: Gtk.SpinButton) -> None:
        self.settings["export"]["width"] = int(self.width_spin.get_value())
        self.settings["export"]["height"] = int(self.height_spin.get_value())
        self.settings["export"]["resolution"] = "custom"
        self._sync_preview_aspect()
        self._schedule_save()

    def _on_fps_changed(self, spin: Gtk.SpinButton) -> None:
        self.settings["export"]["fps"] = int(spin.get_value())
        self._schedule_save()

    def _on_export_transparent(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["export"]["transparent"] = switch.get_active()
        self._schedule_save()

    def _on_output_path_edited(self, entry: Gtk.Entry) -> None:
        self._export_path_user_set = True
        self.settings["export"]["path"] = entry.get_text()
        self._schedule_save()

    def _on_choose_output(self, _button) -> None:
        fmt = str(self.settings["export"].get("format", "mp4"))
        extension = palettes.default_output_extension(fmt)
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Choose output file"))
        dialog.set_initial_name(f"animated_chart{extension}")
        current = self._current_export_path()
        if current.parent.exists():
            dialog.set_initial_folder(Gio.File.new_for_path(str(current.parent)))
        dialog.save(self, None, self._on_choose_output_done)

    def _on_choose_output_done(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return
        if gfile is None or gfile.get_path() is None:
            return
        path = Path(gfile.get_path())
        self._export_path_user_set = True
        self.settings["export"]["path"] = str(path)
        self.settings["export"]["output_dir"] = str(path.parent)
        self.output_entry.set_text(str(path))
        self._schedule_save()

    def _on_open_folder_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["export"]["open_folder"] = switch.get_active()
        self._schedule_save()

    def _on_export_clicked(self, _button) -> None:
        ok, _hints = self._update_validation()
        if not ok:
            self._set_status(_("Fix the data issues before exporting"), error=True)
            self.notebook.set_current_page(2)
            return
        if not exporter.ffmpeg_available():
            self._set_status(_("ffmpeg is not available"), error=True)
            return
        if bool(self.settings["export"].get("batch_resolutions")):
            sizes = self._selected_batch_sizes()
            if not sizes:
                self._set_status(_("Select at least one batch resolution"), error=True)
                self.notebook.set_current_page(3)
                return
            base = self._current_export_path()
            paths = [(name, self._batch_path(base, name)) for name in sizes]
            existing = [path for _name, path in paths if path.exists()]
            if existing:
                dialog = Gtk.AlertDialog()
                dialog.set_message(_("Overwrite existing outputs?"))
                dialog.set_detail("\n".join(str(path) for path in existing))
                dialog.set_buttons([_("Cancel"), _("Overwrite")])
                dialog.set_cancel_button(0)
                dialog.set_default_button(0)
                dialog.choose(self, None, self._on_batch_overwrite_answered, paths)
                return
            self._start_batch_export(paths)
            return
        fmt = str(self.settings["export"].get("format", "mp4"))
        path = self._current_export_path()
        if fmt != "png_sequence" and path.exists():
            self._confirm_overwrite(path)
            return
        if fmt == "png_sequence" and path.with_suffix("").exists():
            self._confirm_overwrite(path.with_suffix(""))
            return
        self._start_export(path)

    def _confirm_overwrite(self, path: Path) -> None:
        dialog = Gtk.AlertDialog()
        dialog.set_message(_("Overwrite existing output?"))
        dialog.set_detail(str(path))
        dialog.set_buttons([_("Cancel"), _("Overwrite")])
        dialog.set_cancel_button(0)
        dialog.set_default_button(0)
        dialog.choose(self, None, self._on_overwrite_answered, path)

    def _on_overwrite_answered(self, dialog: Gtk.AlertDialog, result, path: Path) -> None:
        try:
            choice = dialog.choose_finish(result)
        except GLib.Error:
            return
        if choice == 1:
            self._start_export(path)

    def _start_export(self, path: Path) -> None:
        self._stop_playback()
        export = self.settings["export"]
        options = exporter.ExportOptions(
            format=str(export.get("format", "mp4")),
            path=path,
            width=int(export.get("width", 1920)),
            height=int(export.get("height", 1080)),
            fps=int(export.get("fps", 30)),
            transparent=bool(export.get("transparent", False)),
        )
        self.progress_bar.set_fraction(0.0)
        self.stage_label.set_text(_("Starting export…"))
        self.eta_label.set_text("")
        self.export_button.set_sensitive(False)
        self.cancel_button.set_sensitive(True)
        self._set_status(_("Export started: %s") % path.name)

        def on_progress(percent: float, stage: str, eta: str) -> None:
            GLib.idle_add(self._update_export_progress, percent, stage, eta)

        def on_done(ok: bool, message: str) -> None:
            GLib.idle_add(self._export_finished, ok, message, path)

        self._export_job = exporter.ExportJob(
            self._spec(), self._current_data(), options,
            on_progress=on_progress, on_done=on_done)
        self._export_job.start()

    def _update_export_progress(self, percent: float, stage: str, eta: str) -> bool:
        self.progress_bar.set_fraction(max(0.0, min(1.0, percent / 100.0)))
        self.stage_label.set_text(stage)
        self.eta_label.set_text(eta or "")
        return False

    def _export_finished(self, ok: bool, message: str, path: Path) -> bool:
        self._export_job = None
        self.cancel_button.set_sensitive(False)
        self._sync_export_controls()
        if ok:
            self.progress_bar.set_fraction(1.0)
            self.stage_label.set_text(_("Export complete"))
            self.eta_label.set_text("")
            self._set_status(message)
            if bool(self.settings["export"].get("open_folder")):
                folder = path if path.suffix == "" else path.parent
                self._open_folder(folder)
        else:
            self.progress_bar.set_fraction(0.0)
            self.stage_label.set_text(_("Export failed"))
            self._set_status(message, error=True)
        return False

    def _on_cancel_export(self, _button) -> None:
        if self._batch_state is not None:
            self._batch_state["cancelled"] = True
        if self._export_job is not None:
            self._export_job.cancel()
            self._set_status(_("Cancelling export…"))

    def _open_folder(self, folder: Path) -> None:
        try:
            subprocess.Popen(["xdg-open", str(folder)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    # --------------------------------------------------------------- presets

    def _on_save_preset(self, _button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Save preset"))
        dialog.set_initial_name("preset.json")
        dialog.save(self, None, self._on_save_preset_done)

    def _on_save_preset_done(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return
        if gfile is None or gfile.get_path() is None:
            return
        path = Path(gfile.get_path())
        chart = self._current_data()
        preset = presets.build_preset(path.stem, chart,
                                      self.settings["styling"],
                                      self.settings["animation"])
        preset["function"] = dict(self.settings.get("function") or {})
        try:
            presets.save_preset(path, preset)
        except (OSError, ValueError) as exc:
            self._set_status(_("Could not save preset: %s") % exc, error=True)
            return
        presets.add_recent(str(path))
        self._set_status(_("Preset saved: %s") % path.name)

    def _on_load_preset(self, _button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Load preset"))
        file_filter = Gtk.FileFilter()
        file_filter.set_name(_("Preset files"))
        file_filter.add_pattern("*.json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(file_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(file_filter)
        dialog.open(self, None, self._on_load_preset_done)

    def _on_load_preset_done(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return
        if gfile is None or gfile.get_path() is None:
            return
        self._apply_preset_path(Path(gfile.get_path()))

    def _apply_preset_path(self, path: Path) -> None:
        try:
            preset = presets.load_preset(path)
        except (OSError, ValueError) as exc:
            self._set_status(_("Could not load preset: %s") % exc, error=True)
            return
        self.settings["data"] = preset.get("data", self.settings["data"])
        self.settings["styling"] = preset.get("styling", self.settings["styling"])
        self.settings["animation"] = preset.get("animation", self.settings["animation"])
        if isinstance(preset.get("function"), dict):
            self.settings["function"] = preset["function"]
        presets.add_recent(str(path))
        self._rebuild_ui()
        self._set_status(_("Preset loaded: %s") % path.name)

    def _on_load_recent(self, _button, path: str) -> None:
        self._apply_preset_path(Path(path))

    def _on_remove_recent(self, _button, path: str) -> None:
        presets.remove_recent(str(path))
        if hasattr(self, "_presets_popover_box"):
            self._rebuild_presets_popover(self._presets_popover_box)

    def _on_reset_defaults(self, _button) -> None:
        preset = presets.default_preset()
        self.settings["data"] = preset["data"]
        self.settings["styling"] = preset["styling"]
        self.settings["animation"] = preset["animation"]
        self._rebuild_ui()
        self._set_status(_("Settings reset to defaults"))

    # --------------------------------------------------------------- ffmpeg

    def _check_ffmpeg(self, initial: bool = False) -> None:
        available = exporter.ffmpeg_available()
        if hasattr(self, "ffmpeg_banner"):
            self.ffmpeg_banner.set_revealed(not available)
        if available:
            version = exporter.ffmpeg_version()
            if initial:
                self._set_status(version or _("ffmpeg is available"))
        else:
            self._set_status(_("ffmpeg was not found in PATH"), error=True)
        self._update_validation()

    def _on_recheck_ffmpeg(self, _banner) -> None:
        self._check_ffmpeg(initial=True)
        if exporter.ffmpeg_available():
            self._set_status(_("ffmpeg found: %s") % exporter.ffmpeg_version())


    # ----------------------------------------------------- function chart tab

    def _function_settings(self) -> dict:
        func = self.settings.setdefault("function", copy.deepcopy(config.DEFAULT_FUNCTION))
        for key, value in config.DEFAULT_FUNCTION.items():
            func.setdefault(key, copy.deepcopy(value))
        return func

    def _build_function_page(self) -> Gtk.Widget:
        func = self._function_settings()
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.set_margin_top(10)
        outer.set_margin_bottom(10)
        outer.set_margin_start(12)
        outer.set_margin_end(12)

        self.function_hint = Gtk.Label(
            label=_("Choose the Function graph chart type to use these settings."),
            xalign=0.0)
        self.function_hint.set_wrap(True)
        self.function_hint.add_css_class("dim-label")
        outer.append(self.function_hint)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.function_box = box
        outer.append(box)

        box.append(self._section_label(_("Expressions")))
        expressions = list(func.get("expressions") or [])
        self.function_expression_entries = []
        for index in range(functions.MAX_EXPRESSIONS):
            entry = Gtk.Entry()
            if index == 0:
                entry.set_placeholder_text(_("Expression, e.g. sin(x)"))
            else:
                entry.set_placeholder_text(_("Optional expression %d") % (index + 1))
            if index < len(expressions):
                entry.set_text(str(expressions[index]))
            entry.connect("changed", self._on_function_expression_changed, index)
            self.function_expression_entries.append(entry)
            box.append(self._row(_("Expression %d") % (index + 1), entry))

        box.append(self._section_label(_("X range")))
        self.function_x_min_spin = self._spin(
            -1000000.0, 1000000.0, 0.1, float(func.get("x_min", -6.2832)), 3)
        self.function_x_min_spin.connect(
            "value-changed", self._on_function_range_changed, "x_min")
        box.append(self._row(_("Minimum X"), self.function_x_min_spin))
        self.function_x_max_spin = self._spin(
            -1000000.0, 1000000.0, 0.1, float(func.get("x_max", 6.2832)), 3)
        self.function_x_max_spin.connect(
            "value-changed", self._on_function_range_changed, "x_max")
        box.append(self._row(_("Maximum X"), self.function_x_max_spin))
        self.function_samples_spin = self._spin(
            float(functions.MIN_SAMPLES), float(functions.MAX_SAMPLES), 10.0,
            float(func.get("samples", 400)))
        self.function_samples_spin.connect(
            "value-changed", self._on_function_samples_changed)
        box.append(self._row(_("Samples"), self.function_samples_spin))
        reset_range = Gtk.Button(label=_("Reset range"))
        reset_range.connect("clicked", self._on_reset_function_range)
        box.append(reset_range)

        box.append(self._section_label(_("Curve")))
        self.function_area_switch = Gtk.Switch(active=bool(func.get("area_fill")))
        self.function_area_switch.connect(
            "notify::active", self._on_function_option_toggled, "area_fill")
        box.append(self._row(_("Fill area under curve"), self.function_area_switch))

        box.append(self._section_label(_("Marked points")))
        marker_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.marker_entry = Gtk.Entry()
        self.marker_entry.set_placeholder_text(_("x values, comma separated"))
        self.marker_entry.set_hexpand(True)
        self.marker_entry.connect("activate", self._on_add_markers)
        add_marker = Gtk.Button(label=_("Add"))
        add_marker.connect("clicked", self._on_add_markers)
        marker_row.append(self.marker_entry)
        marker_row.append(add_marker)
        box.append(marker_row)

        self.marker_pick_button = Gtk.ToggleButton(label=_("Pick on preview"))
        self.marker_pick_button.set_tooltip_text(
            _("Click a point on the preview to mark it"))
        self.marker_pick_button.connect("toggled", self._on_marker_pick_toggled)
        box.append(self.marker_pick_button)

        self.markers_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._rebuild_markers()
        box.append(self.markers_box)

        self.function_markers_switch = Gtk.Switch(
            active=bool(func.get("markers_enabled", True)))
        self.function_markers_switch.connect(
            "notify::active", self._on_function_option_toggled, "markers_enabled")
        box.append(self._row(_("Show marked points"), self.function_markers_switch))
        self.function_guides_switch = Gtk.Switch(active=bool(func.get("guide_lines")))
        self.function_guides_switch.connect(
            "notify::active", self._on_function_option_toggled, "guide_lines")
        box.append(self._row(_("Dash-dotted guide lines"), self.function_guides_switch))
        self.function_point_labels_switch = Gtk.Switch(
            active=bool(func.get("show_point_labels")))
        self.function_point_labels_switch.connect(
            "notify::active", self._on_function_option_toggled, "show_point_labels")
        box.append(self._row(_("Show point labels"), self.function_point_labels_switch))
        return outer

    def _rebuild_markers(self) -> None:
        box = getattr(self, "markers_box", None)
        if box is None:
            return
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        markers = list(self._function_settings().get("markers") or [])
        if not markers:
            hint = Gtk.Label(label=_("No marked points"), xalign=0.0)
            hint.add_css_class("dim-label")
            box.append(hint)
            return
        for index, value in enumerate(markers):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            label = Gtk.Label(label=f"x = {float(value):g}", xalign=0.0, hexpand=True)
            remove = Gtk.Button.new_from_icon_name("list-remove-symbolic")
            remove.set_tooltip_text(_("Remove marked point"))
            remove.connect("clicked", self._on_remove_marker, index)
            row.append(label)
            row.append(remove)
            box.append(row)

    def _on_function_expression_changed(self, _entry, index: int) -> None:
        entries = getattr(self, "function_expression_entries", [])
        if not (0 <= index < len(entries)):
            return
        exprs = [entry.get_text().strip() for entry in entries]
        func = self._function_settings()
        func["expressions"] = [text for text in exprs if text]
        self._on_function_changed()

    def _on_function_changed(self) -> None:
        self._update_validation()
        self._schedule_preview()
        self._schedule_save()

    def _on_function_range_changed(self, _spin, key: str) -> None:
        func = self._function_settings()
        if key == "x_min":
            func["x_min"] = float(self.function_x_min_spin.get_value())
        else:
            func["x_max"] = float(self.function_x_max_spin.get_value())
        self._on_function_changed()

    def _on_function_samples_changed(self, _spin) -> None:
        func = self._function_settings()
        func["samples"] = max(functions.MIN_SAMPLES,
                              min(functions.MAX_SAMPLES,
                                  int(self.function_samples_spin.get_value())))
        self._on_function_changed()

    def _on_function_option_toggled(self, switch: Gtk.Switch, _pspec, key: str) -> None:
        func = self._function_settings()
        func[key] = bool(switch.get_active())
        self._on_function_changed()

    def _on_reset_function_range(self, _button) -> None:
        func = self._function_settings()
        func["x_min"] = -6.283185307179586
        func["x_max"] = 6.283185307179586
        func["samples"] = 400
        self.function_x_min_spin.set_value(func["x_min"])
        self.function_x_max_spin.set_value(func["x_max"])
        self.function_samples_spin.set_value(func["samples"])
        self._on_function_changed()

    def _on_marker_pick_toggled(self, button: Gtk.ToggleButton) -> None:
        self._marker_pick_mode = bool(button.get_active())
        if self._marker_pick_mode:
            self._set_status(_("Click the preview to mark a point"))

    def _on_add_markers(self, _widget=None) -> None:
        func = self._function_settings()
        markers = list(func.get("markers") or [])
        values: list[float] = []
        for chunk in self.marker_entry.get_text().replace(";", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                values.append(float(chunk))
            except ValueError:
                self._set_status(_("Invalid x value: %s") % chunk, error=True)
                return
        if not values:
            self._set_status(_("Enter at least one x value"), error=True)
            return
        added = 0
        for value in values:
            if len(markers) >= functions.MAX_MARKERS:
                self._set_status(
                    _("At most %d marked points") % functions.MAX_MARKERS, error=True)
                break
            markers.append(value)
            added += 1
        func["markers"] = markers
        self.marker_entry.set_text("")
        self._rebuild_markers()
        if added:
            self._on_function_changed()
            self._set_status(_("Added %d marked point(s)") % added)

    def _on_remove_marker(self, _button, index: int) -> None:
        func = self._function_settings()
        markers = list(func.get("markers") or [])
        if 0 <= index < len(markers):
            markers.pop(index)
            func["markers"] = markers
        self._rebuild_markers()
        self._on_function_changed()

    def _on_preview_clicked(self, _gesture, _n_press, x: float, y: float) -> None:
        if not self._marker_pick_mode:
            return
        if str(self._animation().get("chart_type", "bar")) != "function":
            return
        width = self.picture.get_width()
        height = self.picture.get_height()
        if width <= 0 or height <= 0:
            return
        render_width, render_height = self._last_preview_size
        if render_width <= 0 or render_height <= 0:
            render_width, render_height = PREVIEW_WIDTH, PREVIEW_HEIGHT
        scale = min(width / render_width, height / render_height)
        content_width = render_width * scale
        content_height = render_height * scale
        origin_x = (width - content_width) / 2.0
        origin_y = (height - content_height) / 2.0
        if not (origin_x <= x <= origin_x + content_width
                and origin_y <= y <= origin_y + content_height):
            return
        fraction = (x - origin_x) / content_width
        func = self._function_settings()
        x_min = float(func.get("x_min", -6.2832))
        x_max = float(func.get("x_max", 6.2832))
        value = x_min + fraction * (x_max - x_min)
        self._add_function_marker(round(value, 3))
        if hasattr(self, "marker_pick_button"):
            self.marker_pick_button.set_active(False)
        self._marker_pick_mode = False

    def _add_function_marker(self, value: float) -> None:
        func = self._function_settings()
        markers = list(func.get("markers") or [])
        if len(markers) >= functions.MAX_MARKERS:
            self._set_status(_("At most %d marked points") % functions.MAX_MARKERS, error=True)
            return
        markers.append(float(value))
        func["markers"] = markers
        self._rebuild_markers()
        self._on_function_changed()
        self._set_status(_("Added marked point at x = %s") % f"{float(value):g}")

    # ------------------------------------------------------ axes & annotations

    def _on_subtitle_changed(self, entry: Gtk.Entry) -> None:
        self.settings["styling"]["subtitle"] = entry.get_text()
        self._on_style_changed()

    def _on_axis_label_changed(self, entry: Gtk.Entry, key: str) -> None:
        self.settings["styling"][key] = entry.get_text()
        self._on_style_changed()

    def _on_decimals_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if index == 0:
            self.settings["styling"]["number_decimals"] = None
        else:
            self.settings["styling"]["number_decimals"] = max(0, min(4, index - 1))
        self._on_style_changed()

    def _on_number_affix_changed(self, entry: Gtk.Entry, key: str) -> None:
        self.settings["styling"][key] = entry.get_text()
        self._on_style_changed()

    def _on_clear_items(self, _button) -> None:
        self.settings["data"]["items"] = []
        self._rebuild_items_editor()
        self._rebuild_styling_items()
        self._on_data_changed()

    # -------------------------------------------------------------- projects

    def _build_projects_button(self) -> Gtk.MenuButton:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(8)
        box.set_margin_end(8)
        popover.set_child(box)
        button = Gtk.MenuButton()
        button.set_icon_name("folder-symbolic")
        button.set_tooltip_text(_("Projects"))
        button.set_popover(popover)
        popover.connect("show", lambda *_: self._rebuild_projects_popover(box))
        self._projects_popover_box = box
        return button

    def _rebuild_projects_popover(self, box: Gtk.Box) -> None:
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        save_btn = Gtk.Button(label=_("Save project…"))
        save_btn.connect("clicked", self._on_save_project)
        open_btn = Gtk.Button(label=_("Open project…"))
        open_btn.connect("clicked", self._on_open_project)
        box.append(save_btn)
        box.append(open_btn)
        box.append(Gtk.Separator())
        header = Gtk.Label(label=_("Recent projects"), xalign=0.0)
        header.add_css_class("ac-section-title")
        box.append(header)
        recent = project.recent_paths()
        if recent:
            for path in recent:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                item = Gtk.Button(label=Path(path).name, hexpand=True)
                item.set_tooltip_text(path)
                item.connect("clicked", self._on_open_recent_project, path)
                remove = Gtk.Button.new_from_icon_name("window-close-symbolic")
                remove.set_tooltip_text(_("Remove from recent"))
                remove.connect("clicked", self._on_remove_recent_project, path)
                row.append(item)
                row.append(remove)
                box.append(row)
        else:
            empty = Gtk.Label(label=_("No recent projects"))
            empty.add_css_class("dim-label")
            box.append(empty)

    def _on_save_project(self, _button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Save project"))
        dialog.set_initial_name("animated_chart" + project.PROJECT_SUFFIX)
        dialog.save(self, None, self._on_save_project_done)

    def _on_save_project_done(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return
        if gfile is None or gfile.get_path() is None:
            return
        path = Path(gfile.get_path())
        if path.suffix.lower() != project.PROJECT_SUFFIX:
            path = path.with_suffix(project.PROJECT_SUFFIX)
        try:
            project.save_project(path, self.settings)
        except (OSError, ValueError) as exc:
            self._set_status(_("Could not save project: %s") % exc, error=True)
            return
        project.add_recent(str(path))
        self._set_status(_("Project saved: %s") % path.name)

    def _on_open_project(self, _button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Open project"))
        file_filter = Gtk.FileFilter()
        file_filter.set_name(_("Chart projects"))
        file_filter.add_pattern("*" + project.PROJECT_SUFFIX)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(file_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(file_filter)
        dialog.open(self, None, self._on_open_project_done)

    def _on_open_project_done(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return
        if gfile is None or gfile.get_path() is None:
            return
        self._load_project_path(Path(gfile.get_path()))

    def _on_open_recent_project(self, _button, path: str) -> None:
        self._load_project_path(Path(path))

    def _on_remove_recent_project(self, _button, path: str) -> None:
        project.remove_recent(str(path))
        if hasattr(self, "_projects_popover_box"):
            self._rebuild_projects_popover(self._projects_popover_box)

    def _load_project_path(self, path: Path) -> None:
        try:
            loaded = project.load_project(path)
        except (OSError, ValueError) as exc:
            self._set_status(_("Could not open project: %s") % exc, error=True)
            return
        preserve = {key: self.settings.get(key)
                    for key in ("window_width", "window_height", "language")}
        for section in ("data", "styling", "animation", "function", "export"):
            if section in loaded:
                self.settings[section] = loaded[section]
        for key, value in preserve.items():
            if value is not None:
                self.settings[key] = value
        project.add_recent(str(path))
        self._rebuild_ui()
        self._set_status(_("Project loaded: %s") % path.name)

    # ----------------------------------------------------------- drag & drop

    def _install_drop_target(self) -> None:
        if getattr(self, "_drop_target_installed", False):
            return
        target = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        target.connect("drop", self._on_drop_file)
        self.add_controller(target)
        self._drop_target_installed = True

    def _on_drop_file(self, _target, value, _x, _y) -> bool:
        try:
            path_text = value.get_path()
        except AttributeError:
            path_text = None
        if not path_text:
            return False
        path = Path(path_text)
        suffix = path.suffix.lower()
        if suffix == project.PROJECT_SUFFIX:
            self._load_project_path(path)
        elif suffix in (".csv", ".json", ".txt"):
            self._load_data_path(path)
        else:
            self._set_status(_("Unsupported file type: %s") % suffix, error=True)
            return False
        return True

    # ---------------------------------------------------- batch / frame export

    def _on_batch_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        self.settings["export"]["batch_resolutions"] = bool(switch.get_active())
        self._sync_batch_controls()
        self._schedule_save()

    def _on_batch_size_toggled(self, _check, name: str) -> None:
        self.settings["export"]["batch_sizes"] = self._selected_batch_sizes()
        self._schedule_save()

    def _selected_batch_sizes(self) -> list[str]:
        return [name for name, check in getattr(self, "batch_checks", {}).items()
                if check.get_active()]

    def _sync_batch_controls(self) -> None:
        if not hasattr(self, "batch_box"):
            return
        self.batch_box.set_sensitive(bool(self.batch_switch.get_active()))

    def _batch_path(self, path: Path, name: str) -> Path:
        path = Path(path).expanduser()
        if path.suffix == "":
            return path.with_name(f"{path.name}_{name}")
        return path.with_name(f"{path.stem}_{name}{path.suffix}")

    def _on_batch_overwrite_answered(self, dialog: Gtk.AlertDialog, result, paths: list) -> None:
        try:
            choice = dialog.choose_finish(result)
        except GLib.Error:
            return
        if choice == 1:
            self._start_batch_export(paths)

    def _start_batch_export(self, paths: list[tuple[str, Path]]) -> None:
        self._stop_playback()
        self._batch_state = {"paths": list(paths), "index": 0, "cancelled": False}
        self.progress_bar.set_fraction(0.0)
        self.stage_label.set_text(_("Starting batch export…"))
        self.eta_label.set_text("")
        self.export_button.set_sensitive(False)
        self.cancel_button.set_sensitive(True)
        self._set_status(_("Batch export started: %d files") % len(paths))
        self._start_next_batch_item()

    def _start_next_batch_item(self) -> None:
        state = self._batch_state
        if state is None:
            return
        if state["cancelled"] or state["index"] >= len(state["paths"]):
            self._finish_batch_export()
            return
        size_name, path = state["paths"][state["index"]]
        width, height = palettes.RESOLUTIONS[size_name]
        export = self.settings["export"]
        options = exporter.ExportOptions(
            format=str(export.get("format", "mp4")),
            path=path,
            width=int(width),
            height=int(height),
            fps=int(export.get("fps", 30)),
            transparent=bool(export.get("transparent")),
        )
        total = len(state["paths"])
        index = state["index"]

        def on_progress(percent: float, stage: str, eta: str) -> None:
            overall = (index + max(0.0, min(1.0, percent / 100.0))) / total * 100.0
            GLib.idle_add(self._update_export_progress, overall,
                          f"{size_name} ({index + 1}/{total}): {stage}", eta)

        def on_done(ok: bool, message: str) -> None:
            GLib.idle_add(self._batch_item_done, ok, message, path)

        self._export_job = exporter.ExportJob(
            self._spec(), self._current_data(), options,
            on_progress=on_progress, on_done=on_done)
        self._export_job.start()

    def _batch_item_done(self, ok: bool, message: str, _path) -> bool:
        self._export_job = None
        state = self._batch_state
        if state is None:
            return False
        if not ok:
            state["cancelled"] = True
            self.progress_bar.set_fraction(0.0)
            self.stage_label.set_text(_("Export failed"))
            self._set_status(message or _("Batch export failed"), error=True)
            self._finish_batch_export()
            return False
        state["index"] += 1
        if state["index"] >= len(state["paths"]):
            self._finish_batch_export()
        else:
            self._start_next_batch_item()
        return False

    def _finish_batch_export(self) -> None:
        state = self._batch_state
        self._batch_state = None
        self.cancel_button.set_sensitive(False)
        self._sync_export_controls()
        if state is None:
            return
        if state["cancelled"]:
            self.progress_bar.set_fraction(0.0)
            self.stage_label.set_text(_("Export cancelled"))
            self._set_status(_("Batch export cancelled"))
            return
        self.progress_bar.set_fraction(1.0)
        self.stage_label.set_text(_("Export complete"))
        self.eta_label.set_text("")
        self._set_status(_("Batch export complete: %d files") % len(state["paths"]))
        if bool(self.settings["export"].get("open_folder")) and state["paths"]:
            self._open_folder(state["paths"][0][1].parent)

    def _on_export_current_frame(self, _button) -> None:
        ok, _hints = self._update_validation()
        if not ok:
            self._set_status(_("Fix the data issues before exporting"), error=True)
            return
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Export current frame"))
        dialog.set_initial_name(f"frame_{self._current_frame() + 1:04d}.png")
        dialog.save(self, None, self._on_export_frame_path_done)

    def _on_export_frame_path_done(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return
        if gfile is None or gfile.get_path() is None:
            return
        path = Path(gfile.get_path())
        if path.suffix.lower() != ".png":
            path = path.with_suffix(".png")
        self._render_current_frame_to(path)

    def _render_current_frame_to(self, path: Path) -> None:
        export = self.settings["export"]
        width = int(export.get("width", 1920))
        height = int(export.get("height", 1080))
        transparent = bool(export.get("transparent"))
        frame = self._current_frame()
        spec = self._spec()
        chart_data = self._current_data()
        self._set_status(_("Rendering frame %d…") % (frame + 1))

        def worker() -> None:
            try:
                rgba = renderer.render_frame_rgba(
                    spec, chart_data, frame, width, height, transparent=transparent)
                path.write_bytes(renderer.rgba_to_png(rgba))
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(self._frame_export_failed, str(exc))
                return
            GLib.idle_add(self._frame_export_done, str(path))

        threading.Thread(target=worker, name="frame-export", daemon=True).start()

    def _frame_export_done(self, path_text: str) -> bool:
        self._set_status(_("Frame exported: %s") % Path(path_text).name)
        return False

    def _frame_export_failed(self, message: str) -> bool:
        self._set_status(_("Frame export failed: %s") % message, error=True)
        return False

    # ---------------------------------------------------------- system theme

    def _install_system_theme_watch(self) -> None:
        try:
            manager = Adw.StyleManager.get_default()
        except Exception:  # noqa: BLE001 - libadwaita unavailable in tests
            return
        if manager is not None:
            manager.connect("notify::dark", self._on_system_theme_changed)

    def _system_dark(self) -> bool:
        try:
            manager = Adw.StyleManager.get_default()
        except Exception:  # noqa: BLE001
            return True
        if manager is None:
            return True
        return bool(manager.get_dark())

    def _on_system_theme_changed(self, _manager, _pspec) -> None:
        if str(self.settings["styling"].get("theme", "dark")) == "system":
            self._schedule_preview()


class AniGraphApp(Gtk.Application):
    """Gtk.Application with a single main window."""

    def __init__(self):
        flags = Gio.ApplicationFlags.DEFAULT_FLAGS
        # Headless test harnesses set this so a stale D-Bus name left behind by
        # a crashed previous run cannot turn this instance into a remote one.
        if os.environ.get("ANIMATED_CHARTS_NON_UNIQUE") == "1":
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=config.APP_ID, flags=flags)
        self.settings = config.load_settings()
        self.window: MainWindow | None = None

    def do_activate(self) -> None:
        from . import i18n

        i18n.setup(str(self.settings.get("language", "en")))
        if self.window is None:
            self.window = MainWindow(self, self.settings)
        self.window.present()


def run() -> int:
    Adw.init()
    app = AniGraphApp()
    return app.run(None)
