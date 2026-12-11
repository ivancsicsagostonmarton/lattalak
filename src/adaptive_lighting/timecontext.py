"""Napszak és naptípus egy időponthoz.

A DaypartConfig fix határait használja. A daypart_drift még nincs használva.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from functools import cache

from .config import DaypartConfig


@dataclass(frozen=True, slots=True)
class TimeContext:
    daypart: str
    daytype: str  # 'weekday' vagy 'weekend'


@cache
def resolve_timezone(name: str | None) -> tzinfo | None:
    """Időzóna név -> tzinfo. None = helyi idő. Az "UTC" mindig megy, a többihez
    Windowson kell a tzdata.
    """
    if name is None:
        return None
    if name.upper() == "UTC":
        return UTC
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(
            f"Ismeretlen időzóna: {name!r} (Windows alatt: pip install tzdata)"
        ) from exc


def classify(
    timestamp_ms: int,
    dayparts: DaypartConfig,
    tz: tzinfo | None = None,
) -> TimeContext:
    """(daypart, daytype) egy ms időbélyegre. tz None = helyi időzóna."""
    moment = datetime.fromtimestamp(timestamp_ms / 1000.0, tz=tz)
    hour = moment.hour + moment.minute / 60.0 + moment.second / 3600.0
    daypart = dayparts.daypart_at(hour)
    daytype = "weekend" if moment.weekday() in dayparts.weekend_days else "weekday"
    return TimeContext(daypart=daypart, daytype=daytype)
