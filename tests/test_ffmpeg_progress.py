"""Tests for animated_charts.ffmpeg_progress (pure stdlib, pytest-compatible)."""

import math

from animated_charts import ffmpeg_progress as fp


# ------------------------------------------------------------- line parsing


def test_parse_progress_line_basic():
    assert fp.parse_progress_line("out_time_ms=123456\n") == {"out_time_ms": "123456"}
    assert fp.parse_progress_line("frame=  42") == {"frame": "42"}


def test_parse_progress_line_equals_in_value():
    # split on the first '=' only; value keeps its own '='
    assert fp.parse_progress_line("foo=a=b=c\n") == {"foo": "a=b=c"}


def test_parse_progress_line_garbage_and_blank():
    assert fp.parse_progress_line("") == {}
    assert fp.parse_progress_line("   \n") == {}
    # no '=' at all -> garbage, ignored
    assert fp.parse_progress_line("frame 42 progress continue") == {}
    assert fp.parse_progress_line("no equals here") == {}
    assert fp.parse_progress_line("=novalue") == {}


# ------------------------------------------------------------ time parsers


def test_parse_out_time_ms():
    assert fp.parse_out_time_ms("123456") == 123456
    assert fp.parse_out_time_ms("  0  ") == 0
    assert fp.parse_out_time_ms("garbage") == 0
    assert fp.parse_out_time_ms("-5") == 0


def test_parse_out_time_seconds():
    assert fp.parse_out_time_seconds("00:00:12.340000") == 12.34
    assert fp.parse_out_time_seconds("00:01:05.000000") == 65.0
    assert fp.parse_out_time_seconds("01:02:03.500000") == 3723.5
    assert fp.parse_out_time_seconds("junk") == 0.0
    assert fp.parse_out_time_seconds("") == 0.0


# ------------------------------------------------------------- tracker math


def test_percent_from_out_time_and_frame_fallback():
    p = fp.FfmpegProgress(90, 30)
    # out_time_ms=1000000 -> 1 s * 30 fps = 30 frames of 90 -> 33.33%
    s = p.update("frame=30\nout_time_ms=1000000\nspeed=2.0x\n")
    assert s.frame == 30
    assert math.isclose(s.percent, 100.0 / 3.0, rel_tol=1e-9)
    assert s.speed == 2.0
    assert s.done is False

    # without out_time: falls back to frame/total_frames
    p2 = fp.FfmpegProgress(90, 30)
    s2 = p2.update("frame=45\n")
    assert math.isclose(s2.percent, 50.0)


def test_percent_clamped():
    p = fp.FfmpegProgress(10, 30)
    s = p.update("out_time_ms=9999999999\nframe=999\n")
    assert s.percent == 100.0


def test_synthetic_stream_ten_updates():
    p = fp.FfmpegProgress(90, 30)
    states = []
    for i in range(1, 11):
        line = (
            f"frame={i * 9}\n"
            f"out_time_ms={i * 300000}\n"  # i*0.3 s -> i*9 frames at 30 fps
            f"speed=1.5x\n"
        )
        states.append(p.update(line))
    assert len(states) == 10
    last = states[-1]
    assert last.frame == 90
    assert math.isclose(last.percent, 100.0)
    assert last.speed == 1.5
    # eta = (90-90)/30/1.5 = 0
    assert last.eta_seconds == 0.0
    # monotonic percent
    percents = [s.percent for s in states]
    assert percents == sorted(percents)
    # mid-stream eta: frame=45 -> (90-45)/30/1.5 = 1.0 s
    mid = states[4]
    assert math.isclose(mid.eta_seconds, 1.0)


def test_speed_persistence_when_missing():
    p = fp.FfmpegProgress(60, 30)
    p.update("frame=10\nspeed=2.0x\n")
    s = p.update("frame=20\n")  # no speed key -> remembered
    assert s.speed == 2.0
    assert math.isclose(s.eta_seconds, (60 - 20) / 30 / 2.0)


def test_speed_na_tolerated():
    p = fp.FfmpegProgress(60, 30)
    s = p.update("frame=10\nspeed=N/A\n")
    assert s.speed == 0.0
    assert s.eta_seconds is None


def test_done_on_progress_end():
    p = fp.FfmpegProgress(90, 30)
    s = p.update("progress=end\n")
    assert s.done is True
    # stays done on later garbage
    assert p.update("junk").done is True


def test_update_never_raises_on_weird_input():
    p = fp.FfmpegProgress(90, 30)
    for line in ["", "\n", "   ", "frame=abc", "out_time_ms=zzz",
                 "out_time=not-a-time", "speed=x", "speed=-3", "=v",
                 "frame=", None]:  # type: ignore[arg-type]
        state = p.update(line)
        assert isinstance(state, fp.ProgressState)
    assert p.state is not None


def test_state_property():
    p = fp.FfmpegProgress(10, 5)
    s = p.update("frame=5\n")
    assert p.state is s or p.state == s
    assert p.state.frame == 5


# ------------------------------------------------------------------ formatters


def test_format_eta():
    assert fp.format_eta(12) == "ETA 0:12"
    assert fp.format_eta(65) == "ETA 1:05"
    assert fp.format_eta(3723) == "ETA 1:02:03"
    assert fp.format_eta(None) == "ETA —"
    assert fp.format_eta(-5) == "ETA —"


def test_format_clock():
    assert fp.format_clock(65) == "1:05"
    assert fp.format_clock(9) == "0:09"
    assert fp.format_clock(3723) == "1:02:03"
    assert fp.format_clock(-1) == "0:00"


def test_format_speed():
    assert fp.format_speed(1.35) == "1.35×"
    assert fp.format_speed(0) == "—"
    assert fp.format_speed(-2) == "—"


def test_estimate_eta():
    assert math.isclose(fp.estimate_eta(60, 2.0), 30.0)
    assert fp.estimate_eta(60, 0) is None
    assert fp.estimate_eta(60, -1) is None
    assert fp.estimate_eta(-10, 2.0) == 0.0
