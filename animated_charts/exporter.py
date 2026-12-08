"""Two-stage cancellable export: render frames, then encode with ffmpeg.

Stage 1 renders every animation frame into a temporary PNG directory
(0-50 % of overall progress). Stage 2 runs ffmpeg over the sequence and parses
``-progress pipe:1`` (50-100 % plus ETA). PNG-sequence export is a single-stage
job that renders directly into the chosen directory.

Callbacks are invoked from the worker thread; the GTK layer must marshal them
onto the main loop with ``GLib.idle_add``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from . import ffmpeg_progress, palettes, renderer

FFMPEG = "ffmpeg"


def ffmpeg_available() -> bool:
    return shutil.which(FFMPEG) is not None


def ffmpeg_version() -> str:
    try:
        proc = subprocess.run(
            [FFMPEG, "-version"],
            capture_output=True, text=True, timeout=8, check=False,
        )
        first = (proc.stdout or "").splitlines()
        return first[0].strip() if first else ""
    except (OSError, subprocess.SubprocessError):
        return ""


@dataclass
class ExportOptions:
    format: str = "mp4"
    path: Path = Path("out.mp4")
    width: int = 1920
    height: int = 1080
    fps: int = 30
    transparent: bool = False

    def resolved_path(self) -> Path:
        return Path(self.path).expanduser()


def build_ffmpeg_command(options: ExportOptions, frame_pattern: str,
                         out_path: Path) -> list[str]:
    fmt = options.format
    fps = max(1, int(options.fps))
    cmd = [
        FFMPEG, "-hide_banner", "-nostdin", "-y",
        "-progress", "pipe:1", "-nostats", "-loglevel", "error",
        "-framerate", str(fps),
        "-start_number", "0",
        "-i", frame_pattern,
    ]
    if fmt == "mp4":
        cmd += [
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(out_path),
        ]
    elif fmt == "webm":
        pix = "yuva420p" if options.transparent else "yuv420p"
        cmd += [
            "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "32",
            "-pix_fmt", pix, "-auto-alt-ref", "0",
            str(out_path),
        ]
    elif fmt == "gif":
        cmd += [
            "-vf",
            "split[s0][s1];[s0]palettegen=stats_mode=full[p];"
            "[s1][p]paletteuse=dither=bayer:bayer_scale=3",
            "-loop", "0",
            str(out_path),
        ]
    elif fmt == "apng":
        cmd += ["-c:v", "apng", "-pix_fmt", "rgba", "-plays", "0",
                "-f", "apng", str(out_path)]
    else:
        raise ValueError(f"unsupported video format: {fmt}")
    return cmd


class ExportJob:
    """Render and encode one chart animation in a background thread."""

    def __init__(self, spec: dict, data, options: ExportOptions,
                 on_progress=None, on_done=None):
        self.spec = spec
        self.data = data
        self.options = options
        self.on_progress = on_progress
        self.on_done = on_done
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._process: subprocess.Popen | None = None
        self._process_lock = threading.Lock()

    # -- public API ---------------------------------------------------------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            raise RuntimeError("export already running")
        self._thread = threading.Thread(target=self._run, name="export-job", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._cancel.set()
        self._kill_process()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # -- internals ----------------------------------------------------------

    def _emit(self, percent: float, stage: str, eta: str = "") -> None:
        if self.on_progress is not None:
            try:
                self.on_progress(max(0.0, min(100.0, float(percent))), stage, eta)
            except Exception:  # callbacks must never kill the job
                pass

    def _finish(self, ok: bool, message: str) -> None:
        if self.on_done is not None:
            try:
                self.on_done(bool(ok), str(message))
            except Exception:
                pass

    def _kill_process(self) -> None:
        with self._process_lock:
            proc = self._process
        if proc is None:
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        except OSError:
            pass

    def _set_process(self, proc: subprocess.Popen) -> None:
        with self._process_lock:
            self._process = proc

    def _check_cancelled(self) -> bool:
        return self._cancel.is_set()

    def _run(self) -> None:
        tmpdir = None
        try:
            options = self.options
            fmt = options.format
            animation = dict(self.spec.get("animation") or {})
            total = renderer.frame_count(animation)
            out_path = options.resolved_path()
            fps = max(1, int(options.fps))
            transparent = bool(options.transparent) and palettes.is_transparent_supported(fmt)

            if fmt == "png_sequence":
                self._export_png_sequence(out_path, total)
                return

            tmpdir = tempfile.mkdtemp(prefix="animated-charts-")
            frame_dir = Path(tmpdir) / "frames"
            frame_dir.mkdir(parents=True, exist_ok=True)

            # ---- stage 1: render frames
            for index in range(total):
                if self._check_cancelled():
                    self._finish(False, "Export cancelled")
                    return
                rgba = renderer.render_frame_rgba(
                    self.spec, self.data, index,
                    options.width, options.height, transparent=transparent)
                self._save_png(rgba, frame_dir / f"frame_{index:05d}.png")
                percent = (index + 1) / max(1, total) * 50.0
                self._emit(percent, "Rendering frames", f"{index + 1}/{total}")

            out_path.parent.mkdir(parents=True, exist_ok=True)
            pattern = str(frame_dir / "frame_%05d.png")
            cmd = build_ffmpeg_command(options, pattern, out_path)

            # ---- stage 2: encode with progress stream
            try:
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, bufsize=1,
                )
            except OSError as exc:
                self._finish(False, f"Could not start ffmpeg: {exc}")
                return
            self._set_process(proc)
            tracker = ffmpeg_progress.FfmpegProgress(total, fps)
            stderr_lines: list[str] = []
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    if self._check_cancelled():
                        self._kill_process()
                        break
                    state = tracker.update(line)
                    overall = 50.0 + state.percent * 0.5
                    self._emit(overall, "Encoding with ffmpeg",
                               ffmpeg_progress.format_eta(state.eta_seconds))
                if self._check_cancelled():
                    self._finish(False, "Export cancelled")
                    return
                assert proc.stderr is not None
                stderr_lines.append(proc.stderr.read() or "")
                code = proc.wait(timeout=1800)
            finally:
                self._set_process(None)
            if code != 0:
                detail = " ".join("".join(stderr_lines).split())
                self._finish(False, f"ffmpeg failed (exit {code}): {detail[:400]}")
                return
            if self._check_cancelled():
                self._finish(False, "Export cancelled")
                return
            self._emit(100.0, "Done", "0:00")
            self._finish(True, f"Exported {out_path.name}")
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            self._finish(False, f"Export error: {exc}")
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)

    def _save_png(self, rgba, path: Path) -> None:
        import matplotlib.image as mimage

        mimage.imsave(path, rgba, format="png")

    def _export_png_sequence(self, out_path: Path, total: int) -> None:
        directory = Path(out_path)
        if directory.suffix:
            directory = directory.with_suffix("")
        directory.mkdir(parents=True, exist_ok=True)
        animation = dict(self.spec.get("animation") or {})
        for index in range(total):
            if self._check_cancelled():
                self._finish(False, "Export cancelled")
                return
            rgba = renderer.render_frame_rgba(
                self.spec, self.data, index,
                self.options.width, self.options.height,
                transparent=bool(self.options.transparent))
            self._save_png(rgba, directory / f"frame_{index:05d}.png")
            self._emit((index + 1) / max(1, total) * 100.0,
                       f"Rendering frames ({index + 1}/{total})", "")
        self._emit(100.0, "Done", "0:00")
        self._finish(True, f"Exported {total} PNG frames to {directory.name}")
