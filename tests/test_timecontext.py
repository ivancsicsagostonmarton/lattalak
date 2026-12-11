"""Napszak/naptípus tesztek."""

from __future__ import annotations

import datetime as dt

from adaptive_lighting.config import DaypartBand, DaypartConfig
from adaptive_lighting.timecontext import classify

UTC = dt.UTC

DAYPARTS = DaypartConfig(
    bands=(
        DaypartBand("ejjel", 0.0),
        DaypartBand("reggel", 6.0),
        DaypartBand("nappal", 10.0),
        DaypartBand("este", 18.0),
    ),
    daypart_drift=0.0,
    weekend_days=(5, 6),
)


def _ts(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    moment = dt.datetime(year, month, day, hour, minute, tzinfo=UTC)
    return int(moment.timestamp() * 1000)


def test_daypart_boundaries() -> None:
    # 2026-11-16 hétfő
    assert classify(_ts(2026, 11, 16, 0), DAYPARTS, tz=UTC).daypart == "ejjel"
    assert classify(_ts(2026, 11, 16, 5, 59), DAYPARTS, tz=UTC).daypart == "ejjel"
    assert classify(_ts(2026, 11, 16, 6), DAYPARTS, tz=UTC).daypart == "reggel"
    assert classify(_ts(2026, 11, 16, 9, 59), DAYPARTS, tz=UTC).daypart == "reggel"
    assert classify(_ts(2026, 11, 16, 10), DAYPARTS, tz=UTC).daypart == "nappal"
    assert classify(_ts(2026, 11, 16, 17, 59), DAYPARTS, tz=UTC).daypart == "nappal"
    assert classify(_ts(2026, 11, 16, 18), DAYPARTS, tz=UTC).daypart == "este"
    assert classify(_ts(2026, 11, 16, 23, 59), DAYPARTS, tz=UTC).daypart == "este"


def test_daytype_weekday_vs_weekend() -> None:
    # 2026-11-16 hétfő .. 2026-11-22 vasárnap
    assert classify(_ts(2026, 11, 16, 12), DAYPARTS, tz=UTC).daytype == "weekday"
    assert classify(_ts(2026, 11, 20, 12), DAYPARTS, tz=UTC).daytype == "weekday"  # péntek
    assert classify(_ts(2026, 11, 21, 12), DAYPARTS, tz=UTC).daytype == "weekend"  # szombat
    assert classify(_ts(2026, 11, 22, 12), DAYPARTS, tz=UTC).daytype == "weekend"  # vasárnap


def test_daypart_at_helper() -> None:
    assert DAYPARTS.daypart_at(0.0) == "ejjel"
    assert DAYPARTS.daypart_at(6.0) == "reggel"
    assert DAYPARTS.daypart_at(23.9) == "este"
