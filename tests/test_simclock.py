"""SimClock és --sim-start tesztek."""

from __future__ import annotations

import datetime as dt

import pytest

from adaptive_lighting.simclock import SimClock, parse_sim_start


class _FakeMono:
    """Kézzel léptethető óra a tesztekhez."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_local_mode_uses_wall_clock() -> None:
    wall = {"ms": 1_700_000_000_000}
    clock = SimClock(wall_ms=lambda: wall["ms"])
    assert clock.simulated is False
    assert clock.now_ms() == 1_700_000_000_000
    wall["ms"] += 5_000
    assert clock.now_ms() == 1_700_000_005_000


def test_simulated_mode_scales_time() -> None:
    mono = _FakeMono()
    start = 1_000_000_000_000
    clock = SimClock(sim_start_ms=start, time_scale=10.0, monotonic=mono)
    assert clock.simulated is True
    # induláskor a sim_start
    assert clock.now_ms() == start
    # 2 valós s -> 20 szimulált s (10x)
    mono.t += 2.0
    assert clock.now_ms() == start + 20_000
    # az eltelt idő is 10x
    assert clock.since_start_s() == pytest.approx(20.0)


def test_simulated_mode_scale_one_is_realtime() -> None:
    mono = _FakeMono()
    start = 500_000
    clock = SimClock(sim_start_ms=start, time_scale=1.0, monotonic=mono)
    mono.t += 3.0
    assert clock.now_ms() == start + 3_000


def test_time_scale_must_be_positive() -> None:
    with pytest.raises(ValueError, match="time_scale"):
        SimClock(sim_start_ms=0, time_scale=0.0)


def test_parse_sim_start_time_only() -> None:
    ms = parse_sim_start("07:30")
    moment = dt.datetime.fromtimestamp(ms / 1000.0)
    assert (moment.hour, moment.minute) == (7, 30)
    assert moment.date() == dt.date.today()


def test_parse_sim_start_full_datetime() -> None:
    ms = parse_sim_start("2026-11-30 18:05:00")
    moment = dt.datetime.fromtimestamp(ms / 1000.0)
    assert (moment.year, moment.month, moment.day) == (2026, 11, 30)
    assert (moment.hour, moment.minute) == (18, 5)


def test_parse_sim_start_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="Értelmezhetetlen"):
        parse_sim_start("tegnap este")


def test_parse_duration_units() -> None:
    from adaptive_lighting.simclock import parse_duration_s

    assert parse_duration_s("45s") == 45
    assert parse_duration_s("90m") == 90 * 60
    assert parse_duration_s("2h") == 2 * 3600
    assert parse_duration_s("3d") == 3 * 86_400
    assert parse_duration_s("120") == 120  # sima szám = s


def test_parse_duration_rejects_bad() -> None:
    from adaptive_lighting.simclock import parse_duration_s

    with pytest.raises(ValueError):
        parse_duration_s("sok")
    with pytest.raises(ValueError):
        parse_duration_s("0h")
