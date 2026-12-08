# Animated Charts v2 — worker contract

Extends SPEC.md. The Lead owns `app.py`, `renderer.py`, `config.py`, packaging and the
GUI smoke test; workers create **only the new files named in their task** plus their
test file, and must not modify any existing module.

Environment: venv `/home/vaniels/disks/ssd1/deepseek/animated-charts-venv/bin/python`
(matplotlib, numpy, pytest installed; `gi` available but **not importable in headless
contexts unless a display exists** — new pure modules must not import gi/GTK).

Acceptance for every task (run inside the isolated workspace):

```bash
/home/vaniels/disks/ssd1/deepseek/animated-charts-venv/bin/python -m pytest -q tests/<testfile>
```

Style: Python 3.10+, `from __future__ import annotations`, type hints, docstrings,
stdlib only unless stated. No new third-party dependencies.

---

## Task F1 — `animated_charts/functions.py` + `tests/test_functions.py`

Safe mathematical expression evaluation for the new **function graph** chart type.

```python
MAX_EXPRESSIONS = 3
MAX_MARKERS = 12
MIN_SAMPLES = 20
MAX_SAMPLES = 4000

class ExpressionError(ValueError):
    """Raised for an expression that cannot be parsed or is not allowed."""

def compile_expression(expression: str) -> Callable[[float], float]
    # Parse with ast.parse(expr, mode="eval") and validate the tree.
    # Allowed: ast.Expression, ast.Constant (int/float only), ast.Name
    #   ("x", "pi", "e", "tau"), ast.BinOp (+ - * / % **), ast.UnaryOp (+ -),
    #   ast.Call where func is a bare ast.Name in the whitelist below with the
    #   right arg count. Everything else (Attribute, Subscript, Lambda, Compare,
    #   BoolOp, comprehensions, strings, complex, huge exponents) raises
    #   ExpressionError with a short human-readable message.
    # The returned callable takes one float and returns float (or raises
    #   ExpressionError/ValueError for a domain error like log(-1) — callers use
    #   evaluate_point/evaluate_series which catch it).

ALLOWED_FUNCTIONS = {
    # 1 argument: sin cos tan asin acos atan sinh cosh tanh sqrt exp log log10
    #             abs floor ceil sign
    # 2 arguments: atan2 pow min max
}
```

```python
def expression_error(expression: str) -> str | None
    # None when valid, else the message from ExpressionError.

def evaluate_point(expression: str, x: float) -> float | None
    # Returns None for non-finite results / domain errors; otherwise float.
    # Compiles once per call is acceptable (used for a handful of markers).

def evaluate_series(expression: str, x_min: float, x_max: float,
                    samples: int) -> tuple[list[float], list[float | None]]
    # `samples` evenly spaced x values inclusive of both ends (samples >= 2).
    # ys[i] is None when the function is undefined/non-finite at xs[i].
    # Raises ValueError when x_min >= x_max or samples out of range.

def validate_function_settings(func: dict) -> list[tuple[str, str, str | None]]
    # (level, message, hint) triples; level "error" or "warning".
    # Rules: 1..MAX_EXPRESSIONS non-empty unique expressions, each must parse;
    #   x_min/x_max finite and x_min < x_max (span <= 2*pi*1000); samples int
    #   in [MIN_SAMPLES, MAX_SAMPLES]; markers list <= MAX_MARKERS, all finite
    #   and inside [x_min, x_max], unique (sorted copies allowed);
    #   warning when 2+ expressions are identical or when x_min/x_max are equal.
    # Empty/missing dict means "not a function chart" -> return [].
```

Tests (at least 18): parsing/whitelist rejection cases, operator precedence,
trig/log/sqrt, domain handling (`log(x)` with negative x -> None entries),
series endpoints/samples, marker/range/expression/sample validation rules,
`validate_function_settings({}) == []`, and expression messages non-empty.

---

## Task F2 — `animated_charts/formatting.py` + `tests/test_formatting.py`

Number formatting shared by the renderer and the UI (axis labels, values, legend).

```python
def format_number(value, decimals: int | None = None, prefix: str = "",
                  suffix: str = "", thousands: bool = True) -> str
    # decimals None -> compact ``%g`` (e.g. 24, 0.5, 1.2e+06); int 0..4 ->
    #   fixed decimals with thousands separators (24.0 -> "24", 1234.5 -> "1,234.5")
    # prefix/suffix wrap the number ("$", "%", " ms").
    # Non-finite / None / invalid -> "—" (single em dash) unless value is a bool
    #   (bools are formatted as 1/0 like Python %g does — document it).
    # Negative zero prints "0".

def format_value(value, style: dict) -> str
    # Convenience: picks decimals=style.get("number_decimals"),
    # prefix=style.get("number_prefix", ""), suffix=style.get("number_suffix", "").

def resolve_decimals(value: str | int | None) -> int | None
    # "" / "auto" / None -> None, ints 0..4 pass through, "2" -> 2, else None.
```

Tests (at least 12): compact vs fixed, thousands separators, negatives, zero,
`-0.0`, prefix/suffix, non-finite -> em dash, bools, resolve_decimals,
format_value with a style dict.

---

## Task F3 — `animated_charts/project.py` + `tests/test_project.py`

Full project files (`.chartproj`) and the recent-projects list. A project bundles all
settings sections so the whole scene can be saved/opened.

```python
PROJECT_VERSION = 1
PROJECT_SUFFIX = ".chartproj"
MAX_RECENT_PROJECTS = 8

def build_project(settings: dict) -> dict
    # {"app": "animated-charts", "kind": "project", "version": PROJECT_VERSION,
    #  "data": ..., "styling": ..., "animation": ..., "function": ..., "export": ...}
    # Deep copies; never mutates settings; export output path is kept.

def save_project(path, settings: dict) -> Path
    # Atomic write (mkstemp + os.replace), ensure_ascii=False, indent=2,
    # trailing newline; appends PROJECT_SUFFIX when the path has no suffix.
    # Returns the final path. Raises OSError on write failure.

def load_project(path) -> dict
    # Reads JSON, requires dict with app=="animated-charts"; accepts files that
    # only contain the sections (no app/version wrapper) as legacy input.
    # Validates version <= PROJECT_VERSION (newer -> ValueError with message).
    # Returns a *complete* settings dict: config.normalize_settings(sections),
    # i.e. missing sections are filled from defaults. Raises ValueError for
    # malformed JSON/shape with a clear message, OSError when unreadable.

def recent_store_path() -> Path      # config.config_dir() / "recent_projects.json"
def recent_paths() -> list[str]      # existing normalised absolute paths, newest first
def add_recent(path) -> list[str]    # dedupe, newest first, capped at MAX_RECENT
def remove_recent(path) -> list[str]
def clear_recent() -> None
```

Tests (at least 14, use a tmp config dir via `monkeypatch.setenv("ANIMATED_CHARTS_CONFIG_DIR", …)`):
build_project shape/deep-copy, save→load round-trip (data/styling/animation/
function/export), suffix appending, atomic overwrite, malformed JSON raises,
wrong app id raises, newer version raises, legacy files without wrapper load,
defaults filled for missing sections, recent list add/dedupe/order/limit/remove/
clear, relative path normalisation.

---

## Task F4 — `animated_charts/cli.py` + `tests/test_cli.py`

Headless rendering entry point (`python -m animated_charts --render project.json
--out video.mp4`). **Must not import gi/GTK/app.py at module import time.**

```python
def build_parser() -> argparse.ArgumentParser
def run(argv: list[str] | None = None) -> int   # CLI entry, returns exit code
```

CLI:

```
python -m animated_charts                 # GUI (handled by __main__, not here)
--render PROJECT              # load .chartproj and export an animation
--out PATH                    # output file (video) or directory (png_sequence)
--format {mp4,webm,gif,png_sequence,apng}   default from project export section
--width N --height N --fps N  default from project export section
--frame N --png PATH          # instead of animation: save one frame (N or last frame)
--project-save PATH --project-from PATH     (optional convenience, not required)
--version
```

Behaviour:
- no/blank args -> print a short usage hint and return 2 (GUI is `__main__`'s job).
- `--render`: `project.load_project`, `config.normalize_settings`, build spec dict
  `{"styling": settings["styling"], "animation": settings["animation"],
   "function": settings["function"]}`, validate data via `data.validate(...)` and
  `functions.validate_function_settings(...)`; on any `error` level print the
  issues to stderr and return 1 without writing output. Export synchronously by
  using `exporter.ExportJob` + a `threading.Event` (wait for on_done), printing
  one line per progress callback (`stage percent% eta`) to stderr and the final
  path on stdout. KeyboardInterrupt -> `job.cancel()`, return 130.
- `--frame N --png PATH`: render with `renderer.render_preview_png` semantics but
  at frame N: use `renderer.render_frame_rgba(..., frame)` + `renderer.rgba_to_png`
  at width/height (defaults 1920x1080) and write the file (create parent dirs).
  Frame N clamped to `0..frame_count-1`; negative -> last frame.
- `--version`: print `animated_charts <__version__>` from the package.
- ffmpeg missing during a video export -> clear stderr message, return 1.

Tests (at least 10, no GTK; use `--png` for speed and one tiny mp4/webm export):
`--version`, help, missing project error, malformed project error, invalid data
returns 1 without creating output, frame PNG export produces a real PNG of the
requested size (use `--width 320 --height 180`), frame clamping, output directory
creation for png_sequence, a 0.4 s mp4 export via a minimal project (assert the
file exists and starts with `ftyp`/is >1 KiB), ffmpeg-missing path (monkeypatch
`exporter.ffmpeg_available`).
Build minimal project files with `project.save_project` + `config.default_settings()`
inside tmp dirs; do not use the network.
