# Animated Charts — GTK4 chart animation studio

A PyGObject (GTK 4) desktop application that renders animated charts with
matplotlib and exports them with ffmpeg. This file is the single source of
truth for architecture, module interfaces and acceptance criteria.

## Environment (this machine)

- Python is the project venv: `/home/vaniels/disks/ssd1/deepseek/animated-charts-venv`
  (created with `--system-site-packages`, so `gi`/GTK4 comes from the system,
  `matplotlib` and `pytest` from the venv). Never `pip install` into the system
  interpreter.
- System: GTK 4.24 + libadwaita, ffmpeg 9.1 with `libx264`, `libvpx-vp9`,
  `gif`, `apng`, `libwebp_anim` encoders, `msgfmt`/`gettext` available.
- `$HOME` is read-only in this environment (`~/.config` is on a read-only mount).
  The app must target `~/.config/animated_charts/` as specified, but respect
  `XDG_CONFIG_HOME` when set and degrade gracefully (in-memory settings + a
  warning) when the directory is not writable. Tests set
  `XDG_CONFIG_HOME=/tmp/...` so persistence can be verified.
- Headless GUI testing uses `Xvfb` + `GDK_BACKEND=x11`; never require a physical
  display. `GDK_BACKEND=x11`, `GSETTINGS_BACKEND=memory`,
  `XDG_CACHE_HOME=/tmp/...` are the usual headless environment.

## Products / layout

```
animated-charts/
├── SPEC.md
├── README.md
├── requirements.txt
├── run.sh                       # launcher using ../animated-charts-venv
├── animated_charts/
│   ├── __init__.py
│   ├── __main__.py              # `python -m animated_charts`
│   ├── app.py                   # Gtk.Application + window + all panels (Lead)
│   ├── config.py                # defaults, settings load/save (Lead)
│   ├── palettes.py              # palettes, themes, resolutions, formats (worker)
│   ├── data.py                  # ChartData model, CSV/JSON import, validation (worker)
│   ├── renderer.py              # matplotlib frame renderer (Lead)
│   ├── ffmpeg_progress.py       # -progress parser + ETA math (worker)
│   ├── exporter.py              # two-stage render+encode job (Lead)
│   ├── presets.py               # save/load/recent/reset presets (worker)
│   └── i18n.py                  # gettext setup, RU catalog loader (worker)
├── locale/
│   ├── ru/LC_MESSAGES/animated_charts.po
│   └── ru/LC_MESSAGES/animated_charts.mo   # built by scripts/build_locale.py
├── scripts/build_locale.py      # msgfmt (or pure-python fallback) compiler
└── tests/
    ├── test_data.py
    ├── test_ffmpeg_progress.py
    ├── test_presets.py
    ├── test_palettes.py
    ├── test_renderer.py
    ├── test_exporter.py
    └── smoke_gui.py             # Xvfb end-to-end smoke (Lead)
```

## Feature requirements (numbered by the original task)

1. **Live static preview** — `Gtk.Picture` in a framed area, updated with a
   400 ms debounce, rendered on a worker thread, placeholder text/icon when the
   data set is empty. Never render matplotlib on the GTK main loop.
2. **Frame scrubbing** — horizontal `Gtk.Scale` over all animation frames, a
   play/pause toggle that advances frames on a `GLib.timeout_add` timer, and a
   generation counter so stale worker renders are discarded; playback updates
   the same picture.
3. **Styling panel** — preset palettes, per-item custom color buttons, chart
   background color or transparent, font family dropdown, title/label/value
   font sizes, show-values switch, show-legend switch + legend position,
   light/dark theme.
4. **Animation panel** — chart type, easing, animation duration (s), hold time
   (s), loop switch, pie rotation direction (cw/ccw), initial start angle
   (degrees), explode-on-finish switch.
5. **Data panel** — CSV/JSON import, validation of item count and pie sum,
   inline hints, a `Ready` / `Fix N issues` summary, export disabled while the
   data is invalid.
6. **Export panel** — MP4/WebM/GIF/PNG-sequence/APNG, 720p/1080p/1440p/2160p +
   custom size, transparent background for WebM/APNG, output path chooser,
   overwrite prompt, `Open folder after export` switch.
7. **Cancellable generation** — worker thread runs two stages: render frames to
   a temp dir (stage 1), encode with ffmpeg reading `-progress pipe:1`
   (stage 2); overall percent + ETA from the ffmpeg progress stream; cancel
   kills ffmpeg and cleans up.
8. **Presets** — save/load JSON preset files (data + styling + animation),
   recent list in a `Gtk.MenuButton`, reset to defaults.
9. **ffmpeg availability check** — on startup; `Adw.Banner`/infobar with a
   `Re-check` action when ffmpeg is missing.
10. **gettext i18n** — English source strings, Russian catalog, Language
    dropdown that reloads the UI in the selected language.

Settings are persisted as JSON under `~/.config/animated_charts/settings.json`
(atomic write). The minimum usable window size is 700×900; the window should
open larger (1100×1000) but stay usable when shrunk to the minimum.

## Module interfaces (contracts — do not change)

### config.py (provided, do not modify)

```python
DEFAULT_STYLING: dict   # palette, colors {"0": "#rrggbb"}, background_transparent,
                        # background, font_family, title_size, label_size,
                        # value_size, show_values, show_legend, legend_position, theme
DEFAULT_ANIMATION: dict # chart_type, easing, duration, hold, loop, pie_direction,
                        # start_angle, explode
DEFAULT_DATA: dict      # title + items [{label,value,color}]
DEFAULT_EXPORT: dict    # format, resolution, width, height, fps, transparent,
                        # output_dir, open_folder
CHART_TYPES, EASINGS, LEGEND_POSITIONS, FONT_FAMILIES, FORMAT_LABELS,
RESOLUTIONS_UI, THEMES, LANGUAGES: option lists/dicts
def config_dir() -> Path
def settings_path() -> Path
def default_settings() -> dict
def load_settings() -> dict
def save_settings(settings: dict) -> None
```

### palettes.py (worker)

```python
PALETTES: dict[str, list[str]]      # at least: Vivid, Ocean, Sunset, Forest,
                                    # Monochrome, Pastel; each >= 6 hex colors
PALETTE_NAMES: list[str]
THEMES: dict[str, dict]             # "light"/"dark": {"fg","muted","grid",
                                    # "surface","surface_alt"}
LEGEND_POSITIONS = ("right", "bottom", "top", "left")
RESOLUTIONS: dict[str, tuple[int, int]]  # "720p":(1280,720), "1080p", "1440p", "2160p"
EXPORT_FORMATS: dict[str, dict]     # "mp4","webm","gif","png_sequence","apng"
    # each: {"label","extension","transparent","video"}  (video=False for png seq)
def get_palette(name: str) -> list[str]
def item_colors(items, styling: dict) -> list[str]
    # palette cycling + styling["colors"] per-index overrides; validates hex
def resolve_style(styling: dict) -> dict
    # returns {"palette": [...], "background": str|None (None = transparent),
    #          "fg","muted","grid","surface","font_family","title_size",
    #          "label_size","value_size","show_values","show_legend",
    #          "legend_position","theme","colors": list[str]}
def is_transparent_supported(fmt: str) -> bool
def default_output_extension(fmt: str) -> str
```

### data.py (worker)

```python
@dataclass
class ChartItem: label: str = ""; value: float = 0.0; color: str | None = None
@dataclass
class ChartData: title: str = ""; items: list[ChartItem] = field(default_factory=list)
@dataclass
class ValidationIssue: level: str; field: str; message: str; hint: str = ""
def chart_item_from_dict(obj: dict) -> ChartItem
def data_to_dict(data: ChartData) -> dict
def data_from_dict(obj: dict) -> ChartData
def data_to_json(data: ChartData) -> str
def sample_data() -> ChartData            # 4-6 sensible demo items
def validate(data: ChartData, chart_type: str = "bar") -> list[ValidationIssue]
def has_errors(issues) -> bool
def format_status(issues) -> str           # "Ready" | "Fix 3 issues" | "Fix 1 issue"
def status_hint(issues) -> str             # first error hint/message or ""
def parse_csv(text: str) -> ChartData      # label,value[,color]; header optional
def parse_json(text: str) -> ChartData     # list, {"items": [...]} or {"labels":[],"values":[]}
def load_data_file(path) -> ChartData      # dispatch .csv/.json/.txt, raise ValueError
```
Validation rules: empty data is an error; >50 items warning; blank label error;
duplicate labels warning; non-finite/negative values error; pie/donut require
positive values, `abs(sum - 100) <= 1.0` else error with a hint suggesting the
delta; pie >12 slices warning; all-zero bar/line warning; invalid hex color
(error). `format_status` counts error-level issues only.

### ffmpeg_progress.py (worker)

```python
@dataclass
class ProgressState:
    percent: float          # 0..100 encoding percent (stage-local)
    frame: int
    total_frames: int
    fps: float
    speed: float            # ffmpeg "-progress" speed, e.g. 1.35 (0 before known)
    eta_seconds: float | None
    done: bool
    raw: dict[str, str]
def parse_progress_line(line: str) -> dict[str, str]
    # "out_time_ms=123456\n" -> {"out_time_ms": "123456"}; ignores blanks/bad lines
def parse_out_time_ms(value: str) -> int
def parse_out_time_seconds(value: str) -> float   # "00:00:12.340000" -> 12.34
class FfmpegProgress:
    def __init__(self, total_frames: int, fps: float)
    def update(self, line: str) -> ProgressState
        # percent = out_time/frame_count*100 clamped; eta = remaining/speed when
        # speed>0; done on progress=end; remembers speed when absent
    @property state -> ProgressState
def estimate_eta(remaining_seconds: float, speed: float) -> float | None
def format_eta(seconds: float | None) -> str      # "ETA 0:12", "ETA 1:05", "ETA —"
def format_clock(seconds: float) -> str           # "1:05", "0:09"
def format_speed(speed: float) -> str             # "1.35×"
```

### presets.py (worker)

```python
PRESET_VERSION = 1
def default_preset() -> dict            # {"version":1,"name":"Default", "data":..., "styling":..., "animation":...}
def build_preset(name: str, data: ChartData, styling: dict, animation: dict) -> dict
def save_preset(path, preset: dict) -> None      # atomic, raises ValueError on bad
def load_preset(path) -> dict                    # validates version+keys, fills defaults
def recent_paths() -> list[str]                  # from config dir recent_presets.json
def add_recent(path: str, limit: int = 8) -> list[str]
def remove_recent(path: str) -> list[str]
def clear_recent() -> None
def recent_store_path() -> Path
```
Recent list is stored as `{"paths": [...]}` next to settings. Missing/corrupt
files never raise from `recent_paths`; they return `[]`.

### i18n.py (worker)

```python
LANGUAGES: dict[str, str] = {"en": "English", "ru": "Русский"}
def setup(language: str) -> None    # installs gettext translation for "animated_charts"
def _(message: str) -> str          # module-level gettext lookup, safe if not set up
def gettext(message: str) -> str
def current_language() -> str
def translate(message: str, language: str | None = None) -> str
```
Implementation: standard `gettext.translation("animated_charts", localedir=<project>/locale,
languages=[language], fallback=True)`; English falls back to the source string.
The RU `.po` catalog must cover every user-visible `_("…")` string used by
`app.py` (extract with `grep -o '_("' app.py`); compile the `.mo` with
`scripts/build_locale.py` (subprocess `msgfmt -o <mo> <po>`; if msgfmt is
absent, implement the binary .mo writer in Python — do not skip compilation).
`setup()` must be idempotent and must not crash when the catalog is missing.

## renderer.py (provided, do not modify)

Pure matplotlib Agg renderer. No GTK imports. All functions thread-safe for
one figure at a time (each call creates/destroys its own Figure).

```python
def frame_count(animation: dict) -> int
    # max(1, round((duration + hold) * 30)) with duration/hold >= 0
def frame_progress(frame: int, animation: dict) -> float   # 0..1 eased progress
def render_frame_rgba(spec, data, frame: int, width: int, height: int) -> np.ndarray
    # spec = {"styling": dict, "animation": dict}; returns HxWx4 uint8 RGBA
def render_preview_png(spec, data, width: int, height: int,
                       transparent: bool | None = None) -> bytes
```

## exporter.py (provided, do not modify)

```python
class ExportOptions:  # format, path (Path), width, height, fps, transparent
class ExportJob:
    def __init__(self, spec, data, options)
    def start(self) -> None           # spawns worker thread
    def cancel(self) -> None          # cancels generation / kills ffmpeg
    progress_cb(percent: float, stage: str, eta: str)
    done_cb(ok: bool, message: str)
```

## app.py (provided, do not modify)

GTK application with preview, playback, Styling/Animation/Data/Export panels,
header presets menu, language dropdown, ffmpeg infobar. Calls the worker modules
above and must never block the main loop.

## Worker rules

- Implement **only** the module(s) named in the delegation; do not touch
  `app.py`, `renderer.py`, `exporter.py`, `config.py`, `SPEC.md` or other
  modules. Do not reorganize the project.
- Add/update the module's own test file under `tests/` when the delegation asks
  for tests. Tests must run with the project venv:
  `/home/vaniels/disks/ssd1/deepseek/animated-charts-venv/bin/python -m pytest tests/test_<module>.py -q`
  (inside the isolated run workspace this venv path may not resolve; in that
  case use the same relative invocation with `python3` and skip if matplotlib is
  unavailable — but pure modules must still be import-tested at least).
- Python 3.10+ syntax, no third-party imports beyond stdlib for the pure
  modules (`palettes`, `data`, `ffmpeg_progress`, `presets`, `i18n`).
- Do not use network, do not try to write outside the run workspace.
- Keep code small, readable and covered by the module's tests.
- End with a short report: files changed, how you verified, remaining risks.

## Acceptance (Lead runs these on the host after integration)

```bash
# static checks / unit tests
python -m compileall animated_charts
python -m pytest tests/ -q
# headless GUI smoke: window maps at 1100x1000, preview renders, panels exist
xvfb-run -a -s "-screen 0 1400x1200x24" python tests/smoke_gui.py
# export smoke: 1 s 720p GIF + WebM + APNG + MP4 + PNG sequence
python tests/test_exporter.py
```
