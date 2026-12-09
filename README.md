# AniGraph

AniGraph is a GTK4 desktop app for building animated charts with **matplotlib** and encoding
them with **ffmpeg** — bar, horizontal bar, line, pie, donut and function graphs
with styling, validated data, presets, projects, batch export and one-click
export to video, GIF or images.

![format](https://img.shields.io/badge/UI-GTK4%20%2B%20libadwaita-blue)
![renderer](https://img.shields.io/badge/renderer-matplotlib-11557c)
![encoder](https://img.shields.io/badge/encoder-ffmpeg-2f8d46)
![version](https://img.shields.io/badge/version-0.4.0%20beta-informational)
![license](https://img.shields.io/badge/license-MIT-blue)

## Features

- **Live static preview** — `Gtk.Picture` re-rendered 400 ms after the last edit
  on a worker thread (`GLib.idle_add` back to the main loop), with a placeholder
  when there is no data.
- **Frame scrubbing preview** — frame slider plus a play/pause toggle; stale
  worker results are discarded with a generation counter.
- **Styling panel** — six preset palettes and per-item custom colors,
  transparent background; font family plus separate title font, title/subtitle/
  label/value/legend sizes and bold toggles; show values, show legend with four
  legend positions, light/dark/system theme.
- **Animation panel** — chart type, nine easings (including elastic, spring and
  back overshoot), animation duration, hold time, loop, per-element stagger,
  pie/donut rotation direction, start angle, reveal style (sweep or grow from
  center) and explode-on-finish.
- **Pie/donut strokes** — optional outline for individual slices (width and
  colour) and a separate outline for the whole chart, including donut holes.
- **Undo / redo** — `Ctrl+Z` / `Ctrl+Shift+Z` (or `Ctrl+Y`) and header-bar
  buttons for the last 60 styling, animation and data changes, with rapid
  edits coalesced into single steps.
- **Fully scrollable window** — the preview, playback bar, all five panels and
  the status bar live in one scrollable area, so every control stays reachable
  even below the 700×900 minimum or with the on-screen keyboard open.
- **Clean pie / donut charts** — every slice is its own explicit wedge, so slice
  angles and colours always match, zero-value slices are skipped instead of
  leaving labels or hairlines, tiny-slice value labels are omitted, and the
  explode-on-finish effect is a smooth tween.
- **Adaptive layout** — the live preview follows the export aspect ratio and
  re-renders to the widget size; at 1280 px and wider the window switches to a
  side-by-side preview/controls layout, and pie/donut charts fill 16:9 canvases
  with the legend moving below the circle on narrow or portrait windows.
- **Function graphs** — up to three `f(x)` expressions (`np` names available),
  custom x-range and sample count, optional area fill, dashed axis guide lines
  for marked points and values shown next to every point. Mark points by typing
  x-values or by clicking the live preview.
- **Axes & annotations** — optional subtitle, custom x/y axis labels and number
  formatting (decimals, prefix, suffix).
- **Data editor** — add/remove rows inline, drag & drop CSV/JSON/`.chartproj`
  files onto the window, and clear the sample data in one click.
- **Projects** — save/open `.chartproj` project files with a recent-projects
  menu in the header bar.
- **Export extras** — export the current frame as PNG or batch-export the same
  animation at several resolutions in one go.
- **Data panel** — CSV/JSON import, item count and pie-sum validation with
  inline hints, a *Ready / Fix N issues* summary, and export disabled while the
  data is invalid.
- **Export panel** — MP4 (H.264), WebM (VP9), animated GIF, PNG sequence and
  APNG; 720p/1080p/1440p/2160p or a custom size; transparent background for
  WebM/APNG; output path chooser, overwrite confirmation and *Open folder after
  export*.
- **Cancellable generation** — two-stage progress (frames rendered, then ffmpeg
  encoding) with an ETA parsed from `ffmpeg -progress pipe:1`.
- **Presets** — save/load JSON presets, a recent-presets list in a menu button,
  and reset to defaults.
- **ffmpeg availability check** at startup with an `Adw.Banner` and a re-check
  button; export stays disabled when ffmpeg is missing.
- **i18n** — gettext catalogs for English and Russian with a Language dropdown
  in the header bar.
- **System theme** — follow the desktop light/dark preference automatically.
- **Headless CLI** — render a project to video/PNG without a display, see below.
- **Persistent settings** in `~/.config/animated_charts/` (respects
  `XDG_CONFIG_HOME`), saved atomically and debounced while editing.
- The window stays usable at the 700×900 minimum size (default 1180×1000).

## Requirements

- Linux with GTK 4 and libadwaita (PyGObject, system packages)
- Python 3.10+
- `matplotlib` and `numpy`
- `ffmpeg`/`ffprobe` with the `libx264`, `libvpx-vp9`, `gif` and `apng`
  encoders (for MP4/WebM/GIF/APNG export)
- optionally `msgfmt` (gettext) to rebuild the RU catalog

The repository is set up to use a sibling virtualenv with
`--system-site-packages` so `gi` comes from the distribution while matplotlib
lives in the venv:

```bash
python3 -m venv --system-site-packages ../animated-charts-venv
../animated-charts-venv/bin/pip install 'matplotlib>=3.6' 'numpy>=1.21' pytest
```

Alternatively install `requirements.txt` into any interpreter that can already
`import gi`.

## Run

```bash
./run.sh                 # uses ../animated-charts-venv when present
# or
python3 -m animated_charts
```

`run.sh` compiles the Russian catalog automatically when `msgfmt` is available
and the compiled `.mo` file is missing.

Headless (no physical display):

```bash
xvfb-run -a -s "-screen 0 1400x1200x24" ./run.sh
```

## Usage

1. **Data** — paste/import CSV (`label,value[,color]`, header optional) or JSON
   (`[{"label": …, "value": …}]`, `{"items": […]}`, or the app's full data
   object). Use *Load sample* to start from demo data. The status line reports
   *Ready* or *Fix N issues*; hints under the item list explain every problem.
2. **Styling / Animation** — tune the look and motion; the preview updates after
   a short debounce.
3. **Export** — choose format, resolution and output path, then *Export*.
   Progress is shown per stage with an ETA and can be cancelled at any time.
4. **Function** — for the *Function graph* chart type, enter up to three
   expressions, adjust the x-range and samples, toggle the area fill, and mark
   points by typing comma-separated x-values or by clicking the preview. Marked
   points get faint dash-dotted guide lines to the axes unless disabled.
5. **Projects** — save the whole scene as `.chartproj`; recent projects are one
   click away in the header bar menu. Files can also be dropped onto the window.
6. **Export** — besides videos, export the current frame as PNG or tick
   *batch export* to render several resolutions in sequence.
7. **Presets** — save the current data/style/animation as JSON; recent presets
   are one click away in the header bar menu.

### Data validation rules

- at least one item, non-empty unique labels, finite values
- values must be zero or positive
- pie/donut charts: all values positive and the sum must be 100 ± 1
- pie/donut: more than 12 slices is a warning
- colors must be `#rgb` / `#rrggbb`
- function graphs: 1–3 expressions, `x_max > x_min`, 20–4000 samples,
  at most 12 marked points; expression errors and non-finite values are reported
  inline before export is enabled

### Configuration

Settings and the recent-presets list are stored in
`~/.config/animated_charts/` (`settings.json`, `recent_presets.json`). Point
`ANIMATED_CHARTS_CONFIG_DIR` or `XDG_CONFIG_HOME` elsewhere to isolate a run;
when the directory is not writable the app keeps settings in memory and warns in
the status bar. Headless test harnesses set `ANIMATED_CHARTS_NON_UNIQUE=1` so a
stale D-Bus name from a crashed previous run cannot turn the instance into a
remote one.

## Tests

```bash
source ../animated-charts-venv/bin/activate
python -m pytest -q                                   # 286 unit/integration tests
xvfb-run -a -s "-screen 0 1400x1200x24" \
    python tests/smoke_gui.py                         # 48 end-to-end GUI checks
```

- `tests/test_palettes.py`, `test_data.py`, `test_ffmpeg_progress.py`,
  `test_presets.py`, `test_i18n.py`, `test_functions.py`,
  `test_formatting.py`, `test_project.py`, `test_cli.py` — pure-module and CLI
  unit tests.
- `tests/test_renderer.py` — matplotlib frame rendering (shapes, palettes,
  transparency, animation progress).
- `tests/test_renderer_pie.py` — pie/donut regressions: slice shares and
  colours, cw/ccw orientation, zero-slice skipping, 16:9 fill, portrait legend
  placement, transparent/opaque backgrounds and progress-to-area scaling.
- `tests/test_renderer_features.py` — new motion/styling features: overshooting
  easings, stagger ordering and clamping, grow-from-center reveal, slice and
  whole-chart stroke pixels, PNG output and the no-GTK import guarantee.
- `tests/test_exporter.py` — real ffmpeg exports (MP4/WebM/GIF/APNG/PNG
  sequence) verified with `ffprobe`, plus cancellation and failure paths.
- `tests/smoke_gui.py` — builds the real window under Xvfb and walks through
  preview, scrubbing, playback, all five panels, function markers, validation
  errors, presets, projects, drag & drop, batch and current-frame export,
  RU↔EN switching, system theme, adaptive layout modes and preview sizing,
  scrollable root, language-dropdown width, typography/stroke controls,
  undo/redo, a GIF export through the UI and settings persistence.

## Project layout

```
AniGraph/
├── run.sh                     # launcher (auto-builds the RU catalog)
├── requirements.txt
├── SPEC.md                    # architecture, module contracts, acceptance
├── SPEC_V2.md                 # v2 contracts: functions, formatting, projects, CLI
├── packaging/                 # AppImage builder, desktop entry and icon
├── animated_charts/
│   ├── app.py                 # Gtk.Application, window, panels, wiring
│   ├── config.py              # defaults + atomic settings persistence
│   ├── palettes.py            # palettes, themes, resolutions, formats
│   ├── data.py                # data model, CSV/JSON parsing, validation
│   ├── renderer.py            # matplotlib frame renderer
│   ├── ffmpeg_progress.py     # -progress parser + ETA math
│   ├── exporter.py            # frame pipeline + ffmpeg encoding jobs
│   ├── presets.py             # preset JSON save/load, recent list
│   ├── functions.py           # f(x) expressions, markers, x-range validation
│   ├── formatting.py          # number formatting (decimals, prefix, suffix)
│   ├── project.py             # .chartproj save/load and recent projects
│   ├── cli.py                 # headless renderer (no GTK import)
│   └── i18n.py                # gettext setup, late-binding `_`
├── locale/ru/LC_MESSAGES/     # Russian gettext catalog (.po source)
├── scripts/build_locale.py    # msgfmt wrapper with pure-Python fallback
└── tests/                     # unit, integration and GUI smoke tests
```

## Headless CLI

```bash
python -m animated_charts.cli --render scene.chartproj --out video.mp4
python -m animated_charts.cli --render scene.chartproj --frame 12 --png frame.png
python -m animated_charts.cli --render scene.chartproj --out frames/ --format png_sequence
python -m animated_charts.cli --version
```

The CLI never imports GTK, so it works on servers and in CI.  Use
`python -m animated_charts --check` to verify the runtime dependencies
(GTK, matplotlib, numpy, ffmpeg) and `--smoke` to open and close the GUI
window automatically.

## AppImages

Prebuilt AppImages are produced by `packaging/build_appimage.py`:

| Artifact | Size | Contents |
|---|---|---|
| `AniGraph-<version>-x86_64-light.AppImage` | ~1.0 MiB | app code; uses system Python 3 + GTK4/libadwaita + matplotlib |
| `AniGraph-<version>-x86_64-full.AppImage` | ~304 MiB | Python, GTK4/libadwaita, matplotlib, fonts, icons, static ffmpeg |
| `AniGraph-<version>-aarch64-light.AppImage` | ~0.3 MiB | same as x86_64 light, for arm64 |
| `AniGraph-<version>-aarch64-full.AppImage` | ~326 MiB | same as x86_64 full, for arm64 |

Build everything with:

```bash
python3 packaging/build_appimage.py            # both arches, both modes
python3 packaging/build_appimage.py --arch x86_64 --mode full
```

The builder downloads an AppImage runtime, static ffmpeg and (for full builds)
resolves the Arch Linux package closure, then verifies the native images with
`--check` and an Xvfb `--smoke` run.  Artifacts land in `dist/`.  The light
builds need GTK4, PyGObject and matplotlib on the target system; the full builds
only need glibc and a working display server.

The aarch64 runtime shipped with AppImageKit 13 cannot mount zstd squashfs
images, so the builder packages aarch64 with a gzip squashfs (and the
AppImageKit-13 `appimagetool`, whose mksquashfs supports it).  Cross-arch
verification can be reproduced without an arm64 board: extract the image with
`qemu-aarch64-static --appimage-extract -L <glibc sysroot>` and run the bundled
`usr/bin/python3.14 -m animated_charts --check` (and `--smoke` under Xvfb) the
same way; this is how the arm64 full image was validated in this workspace.

## How the animation pipeline works

1. A chart *spec* (data + styling + animation settings) is rendered frame by
   frame with matplotlib's Agg backend into RGBA buffers at the target
   resolution.
2. Frames are written as PNGs into a temporary directory (stage 1, 0–50%).
3. ffmpeg encodes them into the chosen container (stage 2, 50–100%);
   `-progress pipe:1` is parsed on the fly for speed and ETA.
4. Cancellation stops the render loop / kills the ffmpeg process and removes
   the temporary frames.

Heavy work always runs on Python threads and only touches GTK through
`GLib.idle_add`; the main loop is never blocked.

## License

MIT — see [LICENSE](LICENSE). The application bundles no third-party code in the
source tree; the self-contained AppImages bundle distro packages (Python, GTK4,
libadwaita, matplotlib, fonts, ffmpeg) under their respective licenses.
