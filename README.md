# Animated Charts

A GTK4 desktop app for building animated charts with **matplotlib** and encoding
them with **ffmpeg** — bar, horizontal bar, line, pie and donut charts with
styling, validated data, presets and one-click export.

![format](https://img.shields.io/badge/UI-GTK4%20%2B%20libadwaita-blue)
![renderer](https://img.shields.io/badge/renderer-matplotlib-11557c)
![encoder](https://img.shields.io/badge/encoder-ffmpeg-2f8d46)

## Features

- **Live static preview** — `Gtk.Picture` re-rendered 400 ms after the last edit
  on a worker thread (`GLib.idle_add` back to the main loop), with a placeholder
  when there is no data.
- **Frame scrubbing preview** — frame slider plus a play/pause toggle; stale
  worker results are discarded with a generation counter.
- **Styling panel** — six preset palettes and per-item custom colors,
  transparent background, font family and title/label/value sizes, show values,
  show legend with four legend positions, light/dark theme.
- **Animation panel** — chart type, six easings, animation duration, hold time,
  loop, pie/donut rotation direction, initial start angle and explode-on-finish.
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
4. **Presets** — save the current data/style/animation as JSON; recent presets
   are one click away in the header bar menu.

### Data validation rules

- at least one item, non-empty unique labels, finite values
- values must be zero or positive
- pie/donut charts: all values positive and the sum must be 100 ± 1
- pie/donut: more than 12 slices is a warning
- colors must be `#rgb` / `#rrggbb`

### Configuration

Settings and the recent-presets list are stored in
`~/.config/animated_charts/` (`settings.json`, `recent_presets.json`). Point
`ANIMATED_CHARTS_CONFIG_DIR` or `XDG_CONFIG_HOME` elsewhere to isolate a run;
when the directory is not writable the app keeps settings in memory and warns in
the status bar.

## Tests

```bash
source ../animated-charts-venv/bin/activate
python -m pytest -q                                   # 142 unit/integration tests
xvfb-run -a -s "-screen 0 1400x1200x24" \
    python tests/smoke_gui.py                         # 27 end-to-end GUI checks
```

- `tests/test_palettes.py`, `test_data.py`, `test_ffmpeg_progress.py`,
  `test_presets.py`, `test_i18n.py` — pure-module unit tests.
- `tests/test_renderer.py` — matplotlib frame rendering (shapes, palettes,
  transparency, animation progress).
- `tests/test_exporter.py` — real ffmpeg exports (MP4/WebM/GIF/APNG/PNG
  sequence) verified with `ffprobe`, plus cancellation and failure paths.
- `tests/smoke_gui.py` — builds the real window under Xvfb and walks through
  preview, scrubbing, playback, all four panels, validation errors, presets,
  RU↔EN switching, a GIF export through the UI and settings persistence.

## Project layout

```
animated-charts/
├── run.sh                     # launcher (auto-builds the RU catalog)
├── requirements.txt
├── SPEC.md                    # architecture, module contracts, acceptance
├── animated_charts/
│   ├── app.py                 # Gtk.Application, window, panels, wiring
│   ├── config.py              # defaults + atomic settings persistence
│   ├── palettes.py            # palettes, themes, resolutions, formats
│   ├── data.py                # data model, CSV/JSON parsing, validation
│   ├── renderer.py            # matplotlib frame renderer
│   ├── ffmpeg_progress.py     # -progress parser + ETA math
│   ├── exporter.py            # frame pipeline + ffmpeg encoding jobs
│   ├── presets.py             # preset JSON save/load, recent list
│   └── i18n.py                # gettext setup, late-binding `_`
├── locale/ru/LC_MESSAGES/     # Russian gettext catalog (.po source)
├── scripts/build_locale.py    # msgfmt wrapper with pure-Python fallback
└── tests/                     # unit, integration and GUI smoke tests
```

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
