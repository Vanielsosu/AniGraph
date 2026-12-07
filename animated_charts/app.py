"""GTK4 user interface for the animated chart studio.

The window is a vertical layout: static preview + playback controls on top, the
Styling / Animation / Data / Export notebook below, and a status bar at the
bottom.  All slow work (matplotlib rendering, ffmpeg) happens in worker threads
and results are marshalled back with ``GLib.idle_add``.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import config, data as data_mod, exporter, palettes, presets, renderer  # noqa: E402
from .i18n import _  # noqa: E402

PREVIEW_WIDTH = 960
PREVIEW_HEIGHT = 540
PREVIEW_DEBOUNCE_MS = 400
PLAYBACK_INTERVAL_MS = 33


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
        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self._check_ffmpeg(initial=True)
        self._schedule_preview(delay_ms=250)

    # ------------------------------------------------------------------ build

    def _build_ui(self) -> None:
        self.set_title("Animated Charts")
        try:
            width = int(self.settings.get("window_width", 1180))
            height = int(self.settings.get("window_height", 1000))
        except (TypeError, ValueError):
            width, height = 1180, 1000
        self.set_default_size(max(700, width), max(900, height))
        self.set_size_request(700, 900)

        header = Gtk.HeaderBar()
        title_label = Gtk.Label(label=_("Animated Charts"))
        title_label.add_css_class("title")
        header.set_title_widget(title_label)
        self.language_dropdown = self._build_language_dropdown()
        header.pack_start(self.language_dropdown)
        self.presets_button = self._build_presets_button()
        header.pack_end(self.presets_button)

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
        content.append(self._build_preview_area())
        content.append(self._build_playback_bar())

        self.notebook = Gtk.Notebook()
        self.notebook.set_vexpand(True)
        self.notebook.set_hexpand(True)
        self.notebook.append_page(self._scroll(self._build_styling_page()), Gtk.Label(label=_("Styling")))
        self.notebook.append_page(self._scroll(self._build_animation_page()), Gtk.Label(label=_("Animation")))
        self.notebook.append_page(self._scroll(self._build_data_page()), Gtk.Label(label=_("Data")))
        self.notebook.append_page(self._scroll(self._build_export_page()), Gtk.Label(label=_("Export")))
        content.append(self.notebook)

        self.status_label = Gtk.Label(label="", xalign=0.0)
        self.status_label.add_css_class("dim-label")
        self.status_label.set_margin_start(4)
        content.append(self.status_label)
        root.append(content)

        self.set_titlebar(header)
        self.set_child(root)
        self._install_css()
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
        self.picture.set_size_request(320, 240)

        self.placeholder_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.placeholder_box.set_halign(Gtk.Align.CENTER)
        self.placeholder_box.set_valign(Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_icon_name("image-x-generic-symbolic")
        icon.set_pixel_size(48)
        label = Gtk.Label(label=_("Add at least one item to see a preview"))
        label.add_css_class("dim-label")
        self.placeholder_box.append(icon)
        self.placeholder_box.append(label)
        self.placeholder_box.set_visible(False)

        overlay = Gtk.Overlay()
        overlay.set_child(self.picture)
        overlay.add_overlay(self.placeholder_box)
        overlay.set_vexpand(True)

        frame = Gtk.Frame()
        frame.set_child(overlay)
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

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        import_btn = Gtk.Button(label=_("Import CSV / JSON…"))
        import_btn.connect("clicked", self._on_import_data)
        add_btn = Gtk.Button(label=_("Add item"))
        add_btn.connect("clicked", self._on_add_item)
        buttons.append(import_btn)
        buttons.append(add_btn)
        box.append(buttons)

        self.items_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._rebuild_items_editor()
        box.append(self.items_box)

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
        return {
            "styling": self.settings.get("styling", {}),
            "animation": self.settings.get("animation", {}),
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
        if not chart_data.items:
            self._show_placeholder(True)
            return False
        self._preview_generation += 1
        generation = self._preview_generation
        spec = self._spec()
        frame = self._current_frame()
        if self._preview_busy:
            return False
        self._preview_busy = True

        def worker() -> None:
            try:
                rgba = renderer.render_frame_rgba(
                    spec, chart_data, frame, PREVIEW_WIDTH, PREVIEW_HEIGHT)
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
        if generation != self._preview_generation or self._closing:
            return False
        try:
            texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(png))
        except Exception as exc:  # noqa: BLE001
            self._set_status(_("Preview error: %s") % exc, error=True)
            return False
        self.picture.set_paintable(texture)
        self._show_placeholder(False)
        return False

    def _show_placeholder(self, visible: bool) -> None:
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
        if not chart_data.items:
            self._show_placeholder(True)
            return
        self._preview_generation += 1
        generation = self._preview_generation
        spec = self._spec()
        frame = self._current_frame()
        self._preview_busy = True

        def worker() -> None:
            try:
                rgba = renderer.render_frame_rgba(
                    spec, chart_data, frame, PREVIEW_WIDTH, PREVIEW_HEIGHT)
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
        self.pie_direction_dropdown.set_sensitive(chart_type in ("pie", "donut"))
        self.start_angle_spin.set_sensitive(chart_type in ("pie", "donut"))
        self.explode_switch.set_sensitive(chart_type in ("pie", "donut"))
        show_legend = bool(self.settings["styling"].get("show_legend", True))
        self.legend_dropdown.set_sensitive(show_legend)
        self.transparent_switch.set_sensitive(True)
        self.background_button.set_sensitive(
            not bool(self.settings["styling"].get("background_transparent")))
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

    def _update_validation(self) -> tuple[bool, list[str]]:
        chart = self._current_data()
        chart_type = str(self._animation().get("chart_type", "bar"))
        issues = data_mod.validate(chart, chart_type)
        ok = not data_mod.has_errors(issues)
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

    # --------------------------------------------------------------- settings

    def _schedule_save(self) -> None:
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

    # animation callbacks

    def _on_chart_type_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(config.CHART_TYPES):
            self.settings["animation"]["chart_type"] = config.CHART_TYPES[index]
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
        path = Path(gfile.get_path())
        try:
            chart = data_mod.load_data_file(path)
        except (ValueError, OSError) as exc:
            self._set_status(_("Import failed: %s") % exc, error=True)
            return
        self.settings["data"] = data_mod.data_to_dict(chart)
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
        self._schedule_save()

    def _on_custom_size_changed(self, _spin: Gtk.SpinButton) -> None:
        self.settings["export"]["width"] = int(self.width_spin.get_value())
        self.settings["export"]["height"] = int(self.height_spin.get_value())
        self.settings["export"]["resolution"] = "custom"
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


class AnimatedChartsApp(Gtk.Application):
    """Gtk.Application with a single main window."""

    def __init__(self):
        super().__init__(application_id=config.APP_ID,
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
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
    app = AnimatedChartsApp()
    return app.run(None)
