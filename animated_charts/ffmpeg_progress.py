"""Parse ffmpeg ``-progress`` output and derive percent / ETA for the UI.

Pure stdlib, Python 3.10+.  The exporter feeds every stdout line of the
ffmpeg child process into :meth:`FfmpegProgress.update` and renders the
returned :class:`ProgressState`.

Conventions:
    * ``format_speed`` returns "—" for speeds <= 0 (unknown), otherwise
      e.g. "1.35×".
    * ``format_eta`` returns "ETA —" for None or negative values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class ProgressState:
    """Snapshot of the encoding progress derived from ffmpeg output."""

    percent: float          # 0..100 encoding percent (stage-local)
    frame: int
    total_frames: int
    fps: float
    speed: float            # ffmpeg "-progress" speed, e.g. 1.35 (0 before known)
    eta_seconds: float | None
    done: bool
    raw: dict[str, str] = field(default_factory=dict)


# --------------------------------------------------------------------- parsing

_TIME_RE = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")


def parse_progress_line(line: str) -> dict[str, str]:
    """Parse one ``key=value`` line of ffmpeg's ``-progress`` output.

    Returns an empty dict for blank or garbage lines.  Values may contain
    '=' characters; the split happens on the first '=' only.
    """
    if not isinstance(line, str):
        return {}
    text = line.strip()
    if not text or "=" not in text:
        return {}
    key, _, value = text.partition("=")
    key = key.strip()
    if not key:
        return {}
    return {key: value.strip()}


def parse_out_time_ms(value: str) -> int:
    """Parse a microsecond counter (ffmpeg's ``out_time_ms``) to int.

    Returns 0 for garbage input instead of raising.
    """
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def parse_out_time_seconds(value: str) -> float:
    """Parse "HH:MM:SS.microseconds" into seconds; 0.0 for garbage."""
    if not isinstance(value, str):
        return 0.0
    match = _TIME_RE.match(value.strip())
    if not match:
        return 0.0
    hours, minutes, rest = match.groups()
    try:
        seconds_part = float(rest)
    except ValueError:
        return 0.0
    return int(hours) * 3600 + int(minutes) * 60 + seconds_part


# ---------------------------------------------------------------------- ETA

def estimate_eta(remaining_seconds: float, speed: float) -> float | None:
    """ETA in seconds for ``remaining_seconds`` of work at ``speed``.

    Returns None when the speed is unknown (<= 0).  The result is clamped
    to >= 0.
    """
    if speed <= 0:
        return None
    try:
        remaining = float(remaining_seconds)
        rate = float(speed)
    except (TypeError, ValueError):
        return None
    if rate <= 0:
        return None
    return max(0.0, remaining / rate)


def format_clock(seconds: float) -> str:
    """Format a duration as "M:SS" or "H:MM:SS" (e.g. "1:05", "0:09")."""
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        total = 0
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_eta(seconds: float | None) -> str:
    """Format an ETA for the UI: "ETA 0:12", "ETA 1:05", "ETA —"."""
    if seconds is None:
        return "ETA —"
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return "ETA —"
    if value < 0:
        return "ETA —"
    return f"ETA {format_clock(value)}"


def format_speed(speed: float) -> str:
    """Format ffmpeg's speed factor: "1.35×"; "—" when unknown (<= 0)."""
    try:
        value = float(speed)
    except (TypeError, ValueError):
        return "—"
    if value <= 0:
        return "—"
    return f"{value:.2f}×"


# ------------------------------------------------------------------- tracker

class FfmpegProgress:
    """Incremental parser for ffmpeg's ``-progress`` key=value stream.

    Feed every stdout line via :meth:`update`; the latest :class:`ProgressState`
    is also available as the :attr:`state` property.  ``update`` never raises
    for weird input.
    """

    def __init__(self, total_frames: int, fps: float) -> None:
        try:
            self.total_frames = max(0, int(total_frames))
        except (TypeError, ValueError):
            self.total_frames = 0
        try:
            self.fps = max(0.0, float(fps))
        except (TypeError, ValueError):
            self.fps = 0.0
        self._raw: dict[str, str] = {}
        self._frame = 0
        self._speed = 0.0
        self._done = False
        self._state = ProgressState(
            percent=0.0,
            frame=0,
            total_frames=self.total_frames,
            fps=self.fps,
            speed=0.0,
            eta_seconds=None,
            done=False,
            raw={},
        )

    # -- public API ---------------------------------------------------------

    @property
    def state(self) -> ProgressState:
        """The most recent :class:`ProgressState`."""
        return self._state

    def update(self, line: str) -> ProgressState:
        """Consume one output line and return the fresh state.

        Never raises: garbage lines simply leave the state unchanged except
        for recomputation from remembered keys.
        """
        try:
            text = line if isinstance(line, str) else ""
            for chunk in text.splitlines() or [""]:
                pairs = parse_progress_line(chunk)
                if pairs:
                    self._raw.update(pairs)
        except Exception:  # pragma: no cover - defensive, parser is total
            pass

        frame = self._int_key("frame", self._frame)
        speed = self._speed_from_raw()
        percent = self._percent(frame)
        eta = self._eta(frame, speed)
        done = self._raw.get("progress", "").strip().lower() == "end"

        self._frame = frame
        self._speed = speed
        self._done = done
        self._state = ProgressState(
            percent=percent,
            frame=frame,
            total_frames=self.total_frames,
            fps=self.fps,
            speed=speed,
            eta_seconds=eta,
            done=done,
            raw=dict(self._raw),
        )
        return self._state

    # -- internals ----------------------------------------------------------

    def _int_key(self, key: str, default: int) -> int:
        value = self._raw.get(key)
        if value is None:
            return default
        try:
            return max(0, int(float(value.strip())))
        except (TypeError, ValueError):
            return default

    def _speed_from_raw(self) -> float:
        """Speed from the latest "speed=" key; remembered when absent.

        Tolerates ffmpeg's "1.35x" suffix and "N/A".
        """
        value = self._raw.get("speed")
        if value is None:
            return self._speed
        text = str(value).strip().lower()
        if not text or text in ("n/a", "na", "nan"):
            return self._speed
        text = text.rstrip("x")
        try:
            speed = float(text)
        except ValueError:
            return self._speed
        if speed != speed or speed < 0:  # NaN or negative -> keep old value
            return self._speed
        return speed

    def _out_time_seconds(self) -> float | None:
        """Encoded output time in seconds, or None when unavailable."""
        raw = self._raw
        for key in ("out_time_ms", "out_time_us"):
            value = raw.get(key)
            if value is not None:
                try:
                    return parse_out_time_ms(value) / 1_000_000.0
                except (TypeError, ValueError):
                    pass
        value = raw.get("out_time")
        if value is not None:
            try:
                return parse_out_time_seconds(value)
            except (TypeError, ValueError):
                pass
        return None

    def _percent(self, frame: int) -> float:
        """Stage-local 0..100 percent from frames, falling back to out_time.

        ffmpeg reports both ``frame=`` and ``out_time*`` in every progress
        block, and the two can disagree for a moment (out_time may lag behind
        or even step backwards while ``frame`` already reached the total).
        Take the larger of the two so the UI never jumps backwards and reaches
        100 % exactly when the last frame is encoded.
        """
        seconds = self._out_time_seconds()
        if seconds is not None and self.fps > 0:
            encoded_frames = seconds * self.fps
        else:
            encoded_frames = 0.0
        percent = max(float(frame), encoded_frames) / max(1, self.total_frames) * 100.0
        return max(0.0, min(100.0, percent))

    def _eta(self, frame: int, speed: float) -> float | None:
        if speed <= 0 or self.fps <= 0:
            return None
        remaining_frames = max(0, self.total_frames - frame)
        eta = remaining_frames / self.fps / speed
        return max(0.0, eta)
