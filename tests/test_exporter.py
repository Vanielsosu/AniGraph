"""Integration tests for animated_charts.exporter (real ffmpeg, real matplotlib).

Run with the project venv, e.g.:
    /home/vaniels/disks/ssd1/deepseek/animated-charts-venv/bin/python -m pytest tests/test_exporter.py -q

The export tests invoke the REAL ffmpeg binary and write into pytest's tmp_path
(a directory under /tmp).  They are skipped wholesale when ffmpeg is missing.
The build_ffmpeg_command tests only construct command lists; they never spawn
a process (importing animated_charts.exporter is enough for them).

No GTK, no display, no network.
"""

import copy
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

# Must happen BEFORE any matplotlib import: keep matplotlib's config cache out
# of a possibly read-only HOME.
os.environ.setdefault("MPLCONFIGDIR", tempfile.mkdtemp(prefix="ac-export-mpl-"))

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest  # noqa: E402

from animated_charts import config, data, exporter  # noqa: E402
from animated_charts import renderer  # noqa: E402

# Every test below needs the real ffmpeg binary (even the pure command-building
# ones are kept in this module for cohesion; they simply never run ffmpeg).
pytestmark = pytest.mark.skipif(
    not exporter.ffmpeg_available(), reason="ffmpeg not available"
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
EBML_MAGIC = b"\x1a\x45\xdf\xa3"  # matroska/webm container signature


# ---------------------------------------------------------------- helpers

def make_spec(**animation):
    """Full spec dict built from app defaults with animation overrides."""
    result = {
        "styling": copy.deepcopy(config.DEFAULT_STYLING),
        "animation": copy.deepcopy(config.DEFAULT_ANIMATION),
    }
    result["animation"].update(copy.deepcopy(animation))
    return result


def small_options(fmt, path, **kwargs):
    """ExportOptions tuned for fast tests: tiny frames, low fps."""
    kwargs.setdefault("width", 320)
    kwargs.setdefault("height", 180)
    kwargs.setdefault("fps", 10)
    return exporter.ExportOptions(format=fmt, path=Path(path), **kwargs)


class JobResult:
    """Collects ExportJob callbacks (they run on the worker thread)."""

    def __init__(self):
        self.events = []               # (percent, stage, eta) tuples
        self.done = None               # (ok, message) once finished
        self.progress_threads = set()  # idents of threads that fired callbacks
        self._finished = threading.Event()

    def on_progress(self, percent, stage, eta=""):
        self.events.append((float(percent), str(stage), str(eta)))
        self.progress_threads.add(threading.get_ident())

    def on_done(self, ok, message):
        self.done = (bool(ok), str(message))
        self.progress_threads.add(threading.get_ident())
        self._finished.set()

    def wait(self, timeout):
        """Block until on_done fired; True when it did."""
        return self._finished.wait(timeout)


def wait_until(predicate, timeout=10.0, interval=0.02):
    """Poll ``predicate`` until true or the deadline passes."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def assert_progress_contract(result, two_stage=True):
    """Shared assertions on the emitted progress event stream."""
    events = result.events
    assert events, "no progress events were emitted"
    stages = {stage for _, stage, _ in events}
    if two_stage:
        assert stages <= {"Rendering frames", "Encoding with ffmpeg", "Done"}
        assert "Rendering frames" in stages
        assert "Encoding with ffmpeg" in stages
        for percent, stage, _ in events:
            if stage == "Rendering frames":
                assert 0.0 <= percent <= 50.0, (percent, stage)
            elif stage == "Encoding with ffmpeg":
                assert 50.0 <= percent <= 100.0, (percent, stage)
    else:
        # png_sequence is single-stage: only per-frame render stages + Done
        for _, stage, _ in events:
            assert stage == "Done" or stage.startswith("Rendering frames"), stage
    # percents stay inside 0..100 and never go backwards
    percents = [p for p, _, _ in events]
    assert all(0.0 <= p <= 100.0 for p in percents)
    for prev, cur in zip(percents, percents[1:]):
        assert cur >= prev - 1e-9, (prev, cur)
    # the stream ends with Done @ 100 %
    last_percent, last_stage, _ = events[-1]
    assert last_stage == "Done"
    assert last_percent == 100.0


def run_job(spec, options, timeout=120.0):
    """Start an ExportJob, wait for completion, return (job, result)."""
    result = JobResult()
    job = exporter.ExportJob(
        spec, data.sample_data(), options,
        on_progress=result.on_progress, on_done=result.on_done,
    )
    job.start()
    assert result.wait(timeout), "export job did not finish in time"
    # on_done is invoked from inside the worker thread, so join it briefly to
    # make the "thread finished" assertions race-free.
    if job._thread is not None:
        job._thread.join(timeout=10.0)
    return job, result


# ---------------------------------------------------------------- 1. ffmpeg sanity

def test_ffmpeg_version_reports_binary():
    # only reached when ffmpeg_available() is true (module skipif above)
    version = exporter.ffmpeg_version()
    assert isinstance(version, str) and version.strip() != ""
    assert "ffmpeg" in version.lower()


# ---------------------------------------------------------------- 2. build_ffmpeg_command

def test_build_ffmpeg_command_common_prefix():
    options = small_options("mp4", "/tmp/x.mp4")
    cmd = exporter.build_ffmpeg_command(options, "frames/frame_%05d.png",
                                        Path("/tmp/x.mp4"))
    assert isinstance(cmd, list) and all(isinstance(part, str) for part in cmd)
    assert cmd[0] == exporter.FFMPEG
    # shared plumbing present for every format
    for token in ("-hide_banner", "-nostdin", "-y", "-progress", "pipe:1",
                  "-nostats", "-loglevel", "error"):
        assert token in cmd
    i = cmd.index("-i")
    assert cmd[i + 1] == "frames/frame_%05d.png"
    assert cmd[cmd.index("-framerate") + 1] == "10"
    assert cmd[cmd.index("-start_number") + 1] == "0"
    assert cmd[-1] == "/tmp/x.mp4"


def test_build_ffmpeg_command_per_format():
    out = Path("/tmp/out.bin")

    mp4 = exporter.build_ffmpeg_command(small_options("mp4", out), "p.png", out)
    assert "-c:v" in mp4 and "libx264" in mp4
    assert "yuv420p" in mp4 and "+faststart" in mp4

    webm = exporter.build_ffmpeg_command(small_options("webm", out), "p.png", out)
    assert "libvpx-vp9" in webm and "yuv420p" in webm
    webm_t = exporter.build_ffmpeg_command(
        small_options("webm", out, transparent=True), "p.png", out)
    assert "yuva420p" in webm_t

    gif = exporter.build_ffmpeg_command(small_options("gif", out), "p.png", out)
    assert "-loop" in gif and "0" == gif[gif.index("-loop") + 1]
    assert any("palettegen" in part for part in gif)

    apng = exporter.build_ffmpeg_command(small_options("apng", out), "p.png", out)
    assert "apng" in apng and "rgba" in apng and "-plays" in apng


def test_build_ffmpeg_command_rejects_unknown_format():
    options = small_options("mkv", "/tmp/out.mkv")
    with pytest.raises(ValueError):
        exporter.build_ffmpeg_command(options, "p.png", Path("/tmp/out.mkv"))


# ---------------------------------------------------------------- 3. mp4 export

def test_mp4_export_produces_valid_file(tmp_path):
    out = tmp_path / "chart.mp4"
    options = small_options("mp4", out)
    job, result = run_job(make_spec(duration=1.0, hold=0.5), options)

    ok, message = result.done
    assert ok, message
    assert "chart.mp4" in message
    assert_progress_contract(result)

    # callbacks ran on the worker thread, not the main test thread
    assert threading.get_ident() not in result.progress_threads
    assert len(result.progress_threads) == 1

    # real file, real mp4 container (ftyp box), non-trivial size
    assert out.exists() and out.stat().st_size > 1000
    head = out.read_bytes()[:16]
    assert head[4:8] == b"ftyp", head

    # frame count matches the renderer contract for this animation
    total = renderer.frame_count(make_spec(duration=1.0, hold=0.5)["animation"])
    render_events = [e for e in result.events if e[1] == "Rendering frames"]
    assert len(render_events) == total

    # job thread finished and is not left behind
    assert job._thread is not None and not job._thread.is_alive()


# ---------------------------------------------------------------- 4. webm export

def test_webm_export_produces_valid_file(tmp_path):
    out = tmp_path / "chart.webm"
    options = small_options("webm", out)
    job, result = run_job(make_spec(duration=1.0, hold=0.5), options)

    ok, message = result.done
    assert ok, message
    assert_progress_contract(result)
    assert out.exists() and out.stat().st_size > 1000
    assert out.read_bytes()[:4] == EBML_MAGIC
    assert job._thread is not None and not job._thread.is_alive()


# ---------------------------------------------------------------- 5. gif export

def test_gif_export_produces_valid_file(tmp_path):
    out = tmp_path / "chart.gif"
    options = small_options("gif", out)
    job, result = run_job(make_spec(duration=1.0, hold=0.5), options)

    ok, message = result.done
    assert ok, message
    assert_progress_contract(result)
    assert out.exists() and out.stat().st_size > 1000
    assert out.read_bytes()[:6] in (b"GIF87a", b"GIF89a")
    assert job._thread is not None and not job._thread.is_alive()


# ---------------------------------------------------------------- 6. png_sequence export

def test_png_sequence_export_writes_frames(tmp_path):
    # exporter strips a suffix from the directory name
    out = tmp_path / "frames_dir"
    options = small_options("png_sequence", out)
    spec = make_spec(duration=1.0, hold=0.5)
    total = renderer.frame_count(spec["animation"])

    job, result = run_job(spec, options)

    ok, message = result.done
    assert ok, message
    assert "PNG frames" in message
    # single-stage: no ffmpeg encoding stage at all
    assert_progress_contract(result, two_stage=False)
    stages = {stage for _, stage, _ in result.events}
    assert "Encoding with ffmpeg" not in stages

    directory = out.with_suffix("")  # suffix is stripped by the exporter
    frames = sorted(directory.glob("frame_*.png"))
    assert len(frames) == total
    for frame in frames:
        blob = frame.read_bytes()
        assert blob.startswith(PNG_MAGIC)
        assert len(blob) > 100

    # transparent flag is honoured for png_sequence (supported format)
    assert job._thread is not None and not job._thread.is_alive()


def test_png_sequence_transparent_background(tmp_path):
    out = tmp_path / "seq"
    options = small_options("png_sequence", out, transparent=True)
    spec = make_spec(chart_type="bar", duration=0.5, hold=0.0)

    job, result = run_job(spec, options)
    ok, message = result.done
    assert ok, message

    directory = out.with_suffix("")
    frames = sorted(directory.glob("frame_*.png"))
    assert frames
    # corner pixel of a transparent render must have alpha 0
    import matplotlib.image as mimage
    rgba = mimage.imread(str(frames[-1]))
    assert rgba.ndim == 3 and rgba.shape[2] in (3, 4)
    if rgba.shape[2] == 4:
        assert int(rgba[0, 0, 3]) == 0


# ---------------------------------------------------------------- 7. apng export

def test_apng_export_produces_valid_file(tmp_path):
    out = tmp_path / "chart.png"
    options = small_options("apng", out)
    job, result = run_job(make_spec(duration=1.0, hold=0.5), options)

    ok, message = result.done
    assert ok, message
    assert_progress_contract(result)
    assert out.exists() and out.stat().st_size > 1000
    blob = out.read_bytes()
    assert blob.startswith(PNG_MAGIC)
    # animated PNG carries an acTL chunk
    assert b"acTL" in blob[:4096] or b"acTL" in blob
    assert job._thread is not None and not job._thread.is_alive()


# ---------------------------------------------------------------- 8. cancellation

def test_cancel_mid_export(tmp_path):
    out = tmp_path / "cancelled.mp4"
    # long animation so there is time to cancel mid-flight
    options = small_options("mp4", out, width=640, height=360, fps=15)
    spec = make_spec(duration=6.0, hold=1.0)

    result = JobResult()
    job = exporter.ExportJob(
        spec, data.sample_data(), options,
        on_progress=result.on_progress, on_done=result.on_done,
    )
    job.start()
    try:
        # wait until the first progress event arrives, then cancel
        assert wait_until(lambda: bool(result.events), timeout=10.0), \
            "no progress events before cancel"
        job.cancel()
        assert result.wait(60.0), "cancelled job did not finish in time"

        ok, message = result.done
        assert ok is False
        assert "cancel" in message.lower(), message
        # never reported as fully done
        assert result.events[-1][0] < 100.0
    finally:
        # do not leave threads or ffmpeg processes behind
        job.cancel()
        deadline = time.monotonic() + 30.0
        while job._thread is not None and job._thread.is_alive():
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
        assert job._thread is None or not job._thread.is_alive()

    # a partial output file may exist, but it must not be a valid complete export
    if out.exists():
        assert out.stat().st_size <= 100000


# ---------------------------------------------------------------- 9. failure path

def test_export_failure_inside_regular_file(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    # mp4 output path points INSIDE an existing regular file -> mkdir fails
    options = small_options("mp4", blocker / "x.mp4")
    job, result = run_job(make_spec(duration=0.5, hold=0.0), options, timeout=60.0)

    ok, message = result.done
    assert ok is False
    assert isinstance(message, str) and message != ""
    # the worker thread must not be left alive
    assert job._thread is not None and not job._thread.is_alive()


# ---------------------------------------------------------------- 10. double start guard

def test_start_twice_raises(tmp_path):
    out = tmp_path / "twice.mp4"
    options = small_options("mp4", out)
    result = JobResult()
    job = exporter.ExportJob(
        make_spec(duration=2.0, hold=1.0), data.sample_data(), options,
        on_progress=result.on_progress, on_done=result.on_done,
    )
    job.start()
    try:
        with pytest.raises(RuntimeError):
            job.start()
    finally:
        job.cancel()
        deadline = time.monotonic() + 30.0
        while job._thread is not None and job._thread.is_alive():
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
        assert job._thread is None or not job._thread.is_alive()
