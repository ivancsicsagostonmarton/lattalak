"""A szimulátor rutin-modellje és betöltője.

A lakókat rutinok írják le: szobák sorban, időzítéssel, napszakhoz és
naptípushoz kötve. A szimulátor az aktuális idő alapján választ rutint.

Csak tesztadat-generálás, a vezérlő nem használja.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

OUTSIDE = "outside"


@dataclass(frozen=True, slots=True)
class RouteStep:
    """Egy lépés: a rutin kezdete után ennyi mp-cel ebbe a szobába (vagy OUTSIDE)
    kerül a lakó.
    """

    at_s: float
    room: str


@dataclass(frozen=True, slots=True)
class Routine:
    """Egy rutin."""

    id: str
    dayparts: tuple[str, ...]  # melyik napszakokban (üres = bármikor)
    daytypes: tuple[str, ...]  # 'weekday' / 'weekend' (üres = bármikor)
    start_hour: float  # kezdés órája
    steps: tuple[RouteStep, ...]
    linger: bool = False  # csak jelölés (pl. alvás), a lakó a végén ott marad a következő rutinig


@dataclass(frozen=True, slots=True)
class SimOccupant:
    """Egy lakó és a rutinjai."""

    id: str
    routines: tuple[Routine, ...]


@dataclass(frozen=True, slots=True)
class SimProfile:
    """A teljes szimulációs profil."""

    tick_s: float
    seed: int
    days: int  # hány nap
    pir_active_motion_prob: float  # PIR jel valószínűsége, ha bent van
    pir_false_positive_rate: float  # téves PIR üres szobában
    radar_false_positive_rate: float
    radar_false_negative_rate: float
    lux_noise_stddev: float
    crossing_gap_ms: int  # átlagos idő két oldal közt
    occupants: tuple[SimOccupant, ...]
    # Demó mód: a rutinok az indulástól folyamatosan ismétlődnek, napszaktól
    # függetlenül, így azonnal van mozgás.
    loop_from_start: bool = False
    # Napi szórás (seedből, így ismételhető): kezdés és tartózkodások naponta kicsit
    # mások.
    schedule_jitter_min: float = 0.0  # kezdés szórása (± perc)
    dwell_jitter_frac: float = 0.0  # tartózkodások relatív szórása
    skip_prob: float = 0.0  # kihagyás esélye naponta
    # --- élethűség (0 = ki) ---
    # Ennyi mp ülés után a PIR esélye pir_still_motion_prob-ra esik. A radar látja.
    pir_still_after_s: float = 0.0
    pir_still_motion_prob: float = 0.0
    # Szobaváltás ideje (mp). A ToF induláskor jelez, a célszobába csak utána ér be.
    walk_time_s: float = 0.0
    # Napfény: szobánkénti délutáni csúcs (lux), 7 és 19 óra között szinusz.
    daylight_peak_lux: tuple[tuple[str, float], ...] = ()
    # Gombnyomások:
    # - téves előrevilágítást a szomszédban levő lakó ekkora eséllyel lekapcsol,
    #   reject_delay_s után
    # - ha dark_tolerance_s-nál tovább sötétben ül, ekkora eséllyel felkapcsol
    reject_wrong_prelight_prob: float = 0.0
    reject_delay_s: float = 4.0
    manual_on_dark_prob: float = 0.0
    dark_tolerance_s: float = 5.0
    # Radar áthallás falon: ha a szomszéd foglalt, ekkora eséllyel jelez (tickenként).
    radar_crosstalk_prob: float = 0.0
    # Integetés: sötétben ülve legalább ekkora eséllyel ad PIR-t, hogy felkapcsoljon.
    dark_motion_prob: float = 0.0


def load_sim_profile(path: str | Path) -> SimProfile:
    raw = _read_toml(path)
    sim = _table(raw, "simulation")
    occupants_raw = raw.get("occupants")
    if not isinstance(occupants_raw, list) or not occupants_raw:
        raise ValueError("Legalább egy [[occupants]] szükséges.")
    occupants = tuple(_parse_occupant(item) for item in occupants_raw)
    return SimProfile(
        tick_s=_positive(sim, "tick_s"),
        seed=_int(sim, "seed"),
        days=_positive_int(sim, "days"),
        pir_active_motion_prob=_prob(sim, "pir_active_motion_prob"),
        pir_false_positive_rate=_prob(sim, "pir_false_positive_rate"),
        radar_false_positive_rate=_prob(sim, "radar_false_positive_rate"),
        radar_false_negative_rate=_prob(sim, "radar_false_negative_rate"),
        lux_noise_stddev=_positive(sim, "lux_noise_stddev", allow_zero=True),
        crossing_gap_ms=_positive_int(sim, "crossing_gap_ms"),
        occupants=occupants,
        loop_from_start=_optional_bool(sim, "loop_from_start", default=False),
        schedule_jitter_min=_optional_nonneg(sim, "schedule_jitter_min"),
        dwell_jitter_frac=_optional_prob(sim, "dwell_jitter_frac"),
        skip_prob=_optional_prob(sim, "skip_prob"),
        pir_still_after_s=_optional_nonneg(sim, "pir_still_after_s"),
        pir_still_motion_prob=_optional_prob(sim, "pir_still_motion_prob"),
        walk_time_s=_optional_nonneg(sim, "walk_time_s"),
        daylight_peak_lux=_daylight(raw.get("daylight_peak_lux", {})),
        reject_wrong_prelight_prob=_optional_prob(sim, "reject_wrong_prelight_prob"),
        reject_delay_s=_optional_nonneg(sim, "reject_delay_s", default=4.0),
        manual_on_dark_prob=_optional_prob(sim, "manual_on_dark_prob"),
        dark_tolerance_s=_optional_nonneg(sim, "dark_tolerance_s", default=5.0),
        radar_crosstalk_prob=_optional_prob(sim, "radar_crosstalk_prob"),
        dark_motion_prob=_optional_prob(sim, "dark_motion_prob"),
    )


def _daylight(raw: Any) -> tuple[tuple[str, float], ...]:
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)
        and v >= 0
        for k, v in raw.items()
    ):
        raise ValueError("A [daylight_peak_lux] szoba -> nemnegatív lux tábla legyen.")
    return tuple(sorted((k, float(v)) for k, v in raw.items()))


def _parse_occupant(raw: Any) -> SimOccupant:
    if not isinstance(raw, dict):
        raise ValueError("Minden occupant bejegyzés tábla legyen.")
    routines_raw = raw.get("routines")
    if not isinstance(routines_raw, list) or not routines_raw:
        raise ValueError("Minden személyhez legalább egy rutin kell.")
    return SimOccupant(
        id=_str(raw, "id"),
        routines=tuple(_parse_routine(item) for item in routines_raw),
    )


def _parse_routine(raw: Any) -> Routine:
    if not isinstance(raw, dict):
        raise ValueError("Minden rutin tábla legyen.")
    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ValueError("Minden rutinhoz legalább egy lépés kell.")
    steps = []
    for item in steps_raw:
        if not isinstance(item, dict):
            raise ValueError("A rutin lépés tábla legyen.")
        steps.append(RouteStep(at_s=_number(item, "at_s"), room=_str(item, "room")))
    if steps[0].at_s != 0 or any(
        a.at_s >= b.at_s for a, b in zip(steps, steps[1:], strict=False)
    ):
        raise ValueError("A rutin lépéseinek 0-nál kell kezdődniük és növekvőnek lenniük.")
    daytypes = tuple(_str_list(raw, "daytypes"))
    for dt in daytypes:
        if dt not in ("weekday", "weekend"):
            raise ValueError("A daytypes csak 'weekday'/'weekend' lehet.")
    linger = raw.get("linger", False)
    if not isinstance(linger, bool):
        raise ValueError("A linger logikai érték legyen.")
    return Routine(
        id=_str(raw, "id"),
        dayparts=tuple(_str_list(raw, "dayparts")),
        daytypes=daytypes,
        start_hour=_number(raw, "start_hour"),
        steps=tuple(steps),
        linger=linger,
    )


# -- validátorok --


def _read_toml(path: str | Path) -> dict[str, Any]:
    with Path(path).expanduser().resolve().open("rb") as f:
        return tomllib.load(f)


def _table(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"Hiányzó vagy hibás [{key}] tábla.")
    return value


def _str(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"A(z) {key} nem üres szöveg legyen.")
    return value.strip()


def _str_list(raw: dict[str, Any], key: str) -> list[str]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ValueError(f"A(z) {key} szöveges lista legyen.")
    return list(value)


def _number(raw: dict[str, Any], key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"A(z) {key} szám legyen.")
    return float(value)


def _positive(raw: dict[str, Any], key: str, *, allow_zero: bool = False) -> float:
    v = _number(raw, key)
    if (v < 0) if allow_zero else (v <= 0):
        raise ValueError(f"A(z) {key} pozitív legyen.")
    return v


def _int(raw: dict[str, Any], key: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"A(z) {key} egész legyen.")
    return value


def _positive_int(raw: dict[str, Any], key: str) -> int:
    v = _int(raw, key)
    if v <= 0:
        raise ValueError(f"A(z) {key} pozitív egész legyen.")
    return v


def _prob(raw: dict[str, Any], key: str) -> float:
    v = _number(raw, key)
    if not 0 <= v <= 1:
        raise ValueError(f"A(z) {key} 0 és 1 közé essen.")
    return v


def _optional_bool(raw: dict[str, Any], key: str, *, default: bool) -> bool:
    if key not in raw:
        return default
    value = raw.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"A(z) {key} logikai érték legyen.")
    return value


def _optional_nonneg(raw: dict[str, Any], key: str, default: float = 0.0) -> float:
    if key not in raw:
        return default
    return _positive(raw, key, allow_zero=True)


def _optional_prob(raw: dict[str, Any], key: str) -> float:
    if key not in raw:
        return 0.0
    return _prob(raw, key)
