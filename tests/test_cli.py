"""Tests for animated_charts.cli (headless CLI, no GTK, no display).

Run with the project venv, e.g.:
    .venv-test/bin/python -m pytest -q tests/test_cli.py

The mp4 export test invokes the REAL ffmpeg binary and is skipped when ffmpeg
is missing.  Everything else only uses matplotlib's Agg backend.
"""

import os
import sys
import tempfile
from pathlib import Path

# Must happen BEFORE any matplotlib import: keep matplotlib's config cache out
# of a possibly read-only HOME.
os.environ.setdefault("MPLCONFIGDIR", tempfile.mkdtemp(prefix="ac-cli-mpl-"))

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest  # noqa: E402

from animated_charts import cli, config, exporter, project  # noqa: E402


# --------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _isolated_config_dir(tmp_path, monkeypatch):
    """Keep settings/recent-list writes inside tmp_path."""

    monkeypatch.setenv("ANIMATED_CHARTS_CONFIG_DIR", str(tmp_path / "cfg"))


def make_project(path: Path, **overrides) -> Path:
    """Write a tiny 0.4 s project with two data items; returns its path."""

    settings = config.default_settings()
    settings["data"] = {
        "title": "Tiny",
        "items": [
            {"label": "A", "value": 1.0, "color": None},
            {"label": "B", "value": 2.0, "color": None},
        ],
    }
    settings["animation"]["duration"] = 0.4
    settings["animation"]["hold"] = 0.0
    for key, value in overrides.items():
        section, _, field = key.partition("__")
        if section:
            settings.setdefault(section, {})[field] = value
        else:
            settings[key] = value
    path.mkdir(parents=True, exist_ok=True)
    return project.save_project(path / "scene", settings)


# ------------------------------------------------------------------- basic CLI


def test_version(capsys):
    assert cli.run(["--version"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("animated_charts ")
    from animated_charts import __version__
    assert __version__ in out


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as excinfo:
        cli.run(["--help"])
    assert excinfo.value.code == 0
    text = capsys.readouterr().out
    for flag in ("--render", "--out", "--format", "--frame", "--png"):
        assert flag in text


def test_no_args_returns_2(capsys):
    assert cli.run([]) == 2
    err = capsys.readouterr().err
    assert "--render" in err


def test_render_without_out_or_png_returns_2(tmp_path, capsys):
    proj = make_project(tmp_path)
    # --render alone: no --out and no --png -> usage hint, exit 2
    assert cli.run(["--render", str(proj)]) == 2
    assert "--render" in capsys.readouterr().err


def test_missing_project_returns_1(tmp_path, capsys):
    code = cli.run(["--render", str(tmp_path / "nope.chartproj"),
                    "--out", str(tmp_path / "o.mp4")])
    assert code == 1
    assert "error:" in capsys.readouterr().err


def test_malformed_project_returns_1(tmp_path, capsys):
    bad = tmp_path / "bad.chartproj"
    bad.write_text("{not json", encoding="utf-8")
    code = cli.run(["--render", str(bad), "--out", str(tmp_path / "o.mp4")])
    assert code == 1
    assert "error:" in capsys.readouterr().err


# ----------------------------------------------------------------- validation


def test_invalid_data_returns_1_without_output(tmp_path, capsys):
    proj = make_project(tmp_path)
    # Corrupt the data section: items must be a list of mappings.
    raw = __import__("json").loads(proj.read_text(encoding="utf-8"))
    raw["data"]["items"] = "not-a-list"
    import json as _json
    proj.write_text(_json.dumps(raw), encoding="utf-8")

    out = tmp_path / "out.mp4"
    code = cli.run(["--render", str(proj), "--out", str(out)])
    assert code == 1
    assert "error:" in capsys.readouterr().err
    assert not out.exists()


# ----------------------------------------------------------------- frame PNGs


def test_frame_png_export(tmp_path, capsys):
    proj = make_project(tmp_path)
    png = tmp_path / "frames" / "deep" / "frame.png"
    code = cli.run(["--render", str(proj), "--frame", "0",
                    "--png", str(png), "--width", "320", "--height", "180"])
    assert code == 0
    assert str(png) in capsys.readouterr().out
    blob = png.read_bytes()
    assert blob.startswith(b"\x89PNG")
    assert len(blob) > 1024


def test_frame_clamping_huge_and_negative(tmp_path):
    proj = make_project(tmp_path)
    huge = tmp_path / "huge.png"
    assert cli.run(["--render", str(proj), "--frame", "99999",
                    "--png", str(huge), "--width", "64", "--height", "48"]) == 0
    assert huge.read_bytes().startswith(b"\x89PNG")

    negative = tmp_path / "neg.png"
    assert cli.run(["--render", str(proj), "--frame", "-5",
                    "--png", str(negative), "--width", "64", "--height", "48"]) == 0
    assert negative.read_bytes().startswith(b"\x89PNG")


# ------------------------------------------------------------------ png_sequence


def test_png_sequence_export(tmp_path, capsys):
    proj = make_project(tmp_path)
    outdir = tmp_path / "seq"
    code = cli.run(["--render", str(proj), "--out", str(outdir),
                    "--format", "png_sequence"])
    assert code == 0
    assert str(outdir) in capsys.readouterr().out
    pngs = sorted(outdir.glob("*.png"))
    assert len(pngs) >= 1
    assert all(p.read_bytes().startswith(b"\x89PNG") for p in pngs)


# ------------------------------------------------------------------------ mp4


def test_mp4_export(tmp_path, capsys):
    if not exporter.ffmpeg_available():
        pytest.skip("ffmpeg not available")
    proj = make_project(tmp_path)
    out = tmp_path / "tiny.mp4"
    code = cli.run(["--render", str(proj), "--out", str(out),
                    "--format", "mp4", "--width", "320", "--height", "180"])
    assert code == 0
    assert str(out) in capsys.readouterr().out
    blob = out.read_bytes()
    assert len(blob) > 1024 or blob[4:8] == b"ftyp"


# ------------------------------------------------------------- ffmpeg missing


def test_ffmpeg_missing_returns_1(tmp_path, monkeypatch, capsys):
    proj = make_project(tmp_path)
    monkeypatch.setattr(exporter, "ffmpeg_available", lambda: False)
    out = tmp_path / "nope.mp4"
    code = cli.run(["--render", str(proj), "--out", str(out), "--format", "mp4"])
    assert code == 1
    err = capsys.readouterr().err
    assert "ffmpeg" in err.lower()
    assert not out.exists()


# ----------------------------------------------------------------- no GTK import


def test_cli_module_does_not_import_gtk():
    import subprocess

    code = (
        "import sys; import animated_charts.cli;"
        "assert 'gi' not in sys.modules, 'gi imported';"
        "assert 'animated_charts.app' not in sys.modules, 'app imported';"
        "print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr


# --------------------------------------------------- python -m animated_charts


def test_main_version_flag():
    import subprocess

    result = subprocess.run(
        [sys.executable, "-m", "animated_charts", "--version"],
        cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0
    assert "animated-charts" in result.stdout


def test_main_check_flag_reports_dependencies():
    import subprocess

    env = dict(os.environ)
    env.setdefault("MPLCONFIGDIR", str(PROJECT_ROOT) + "/build/mpldir")
    result = subprocess.run(
        [sys.executable, "-m", "animated_charts", "--check"],
        cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=120, env=env,
    )
    assert result.returncode == 0, result.stderr
    for label in ("gtk", "libadwaita", "matplotlib", "numpy", "ffmpeg"):
        assert label in result.stdout
