"""SimEngine tesztek: lakók helye, crossingok szobaváltáskor, telemetria."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from adaptive_lighting.config import load_config
from adaptive_lighting.sim_config import OUTSIDE, load_sim_profile
from adaptive_lighting.sim_engine import SimEngine

UTC = dt.UTC
REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG = REPO_ROOT / "config" / "simulation_large.toml"
ROUTINES = REPO_ROOT / "config" / "routines_large.toml"


def _engine() -> SimEngine:
    from dataclasses import replace

    config = load_config(CONFIG)
    # Jitter nélkül, hogy a pontos időket lehessen nézni (a jitternek külön teszt van).
    profile = replace(
        load_sim_profile(ROUTINES),
        schedule_jitter_min=0.0, dwell_jitter_frac=0.0, skip_prob=0.0,
    )
    start = int(dt.datetime(2026, 11, 23, tzinfo=UTC).timestamp() * 1000)  # hétfő
    return SimEngine(config, profile, start)


def _at(hour: float) -> int:
    base = dt.datetime(2026, 11, 23, tzinfo=UTC)
    return int((base + dt.timedelta(hours=hour)).timestamp() * 1000)


# -- location_at --


def test_sleep_continues_past_midnight() -> None:
    eng = _engine()
    # hajnali 3: a hálóban alszik (az alvás éjfélen át megy)
    assert eng.location_at("lako-1", _at(3.0)) == "halo"
    assert eng.location_at("lako-2", _at(3.0)) == "halo"


def test_morning_routine_places_occupant() -> None:
    eng = _engine()
    # lako-1 reggel 6:30-kor indul a hálóból
    assert eng.location_at("lako-1", _at(6.5)) == "halo"
    # kb. 70 mp múlva a fürdőben (at_s=75)
    assert eng.location_at("lako-1", _at(6.5) + 80_000) == "furdo"


def test_linger_keeps_occupant_in_last_room() -> None:
    eng = _engine()
    # az alvás rutin (linger=true) a hálóban tartja
    assert eng.location_at("lako-1", _at(22.6)) == "halo"
    assert eng.location_at("lako-1", _at(23.9)) == "halo"


def test_occupant_stays_in_last_room_until_next_routine() -> None:
    eng = _engine()
    # lako-1 19:00-kor a nappaliba ér haza, ott marad 22:30-ig
    assert eng.location_at("lako-1", _at(20.5)) == "nappali"
    # lako-2 reggel a dolgozóban, délig ott marad
    assert eng.location_at("lako-2", _at(10.0)) == "dolgozo"


def test_leaving_and_arriving_only_through_entrance() -> None:
    eng = _engine()
    ids = ["lako-1", "lako-2"]
    neighbors = {r.id: set(r.neighbors) for r in load_config(CONFIG).rooms}
    prev = {o: eng.location_at(o, _at(0.0)) for o in ids}
    for s in range(0, 2 * 86_400, 1):
        for o in ids:
            loc = eng.location_at(o, _at(0.0) + s * 1000)
            old = prev[o]
            if loc != old and not loc.startswith("transit:") and not old.startswith("transit:"):
                if OUTSIDE in (loc, old):
                    assert "eloszoba" in (loc, old), (old, loc)
                else:
                    assert loc in neighbors[old], (old, loc)
            prev[o] = loc


def test_missing_link_is_walked_on_shortest_path() -> None:
    eng = _engine()
    # háló és nappali közt a legrövidebb út a folyosón át megy
    assert eng._shortest_path("halo", "nappali") == ["folyoso", "nappali"]
    assert eng._shortest_path("dolgozo", OUTSIDE) == ["folyoso", "eloszoba", OUTSIDE]


# -- loop_from_start (demó mód) --


def _demo_engine(start: int) -> SimEngine:
    config = load_config(CONFIG)
    profile = load_sim_profile(REPO_ROOT / "config" / "routines_demo.toml")
    return SimEngine(config, profile, start)


def test_loop_mode_moves_regardless_of_wall_clock() -> None:
    # Demó profil: bármikor indul, rögtön mozog (vasárnap este is).
    start = int(dt.datetime(2026, 11, 29, 18, 2, tzinfo=UTC).timestamp() * 1000)
    eng = _demo_engine(start)
    seen = {eng.location_at("lako-1", start + s * 1000) for s in range(0, 400, 5)}
    # több szobát is bejár
    assert len(seen - {OUTSIDE}) >= 4
    # 0 s-kor kint, 10 s-kor már az előszobában
    assert eng.location_at("lako-1", start) == OUTSIDE
    assert eng.location_at("lako-1", start + 15_000) == "eloszoba"


def test_loop_mode_cycles() -> None:
    start = int(dt.datetime(2026, 11, 29, 18, 2, tzinfo=UTC).timestamp() * 1000)
    eng = _demo_engine(start)
    # kör = 400 s + 30 s = 430 s, egy kör után ugyanott van
    assert eng.location_at("lako-1", start + 15_000) == eng.location_at(
        "lako-1", start + (15_000 + 430_000)
    )


# -- napi jitter --


def _jitter_engine() -> SimEngine:
    from dataclasses import replace

    config = load_config(CONFIG)
    base = load_sim_profile(ROUTINES)
    profile = replace(base, schedule_jitter_min=20.0, dwell_jitter_frac=0.3, skip_prob=0.0)
    start = int(dt.datetime(2026, 1, 5, tzinfo=UTC).timestamp() * 1000)  # hétfő
    return SimEngine(config, profile, start)


def _first_presence_hour(eng: SimEngine, occ: str, day_ordinal_offset: int) -> float | None:
    """Mikor lép be reggel a fürdőbe (ebből látszik a jitter)."""
    base = dt.datetime(2026, 1, 5, tzinfo=UTC) + dt.timedelta(days=day_ordinal_offset)
    start = int(base.timestamp() * 1000)
    for s in range(5 * 3600, 11 * 3600, 30):
        if eng.location_at(occ, start + s * 1000) == "furdo":
            return s / 3600.0
    return None


def test_jitter_is_deterministic() -> None:
    # Két engine ugyanazzal a profillal -> ugyanaz az eredmény.
    e1, e2 = _jitter_engine(), _jitter_engine()
    assert _first_presence_hour(e1, "lako-1", 0) == _first_presence_hour(e2, "lako-1", 0)


def test_jitter_varies_day_to_day() -> None:
    eng = _jitter_engine()
    hours = [_first_presence_hour(eng, "lako-1", d) for d in range(4)]  # hé..cs
    present = [h for h in hours if h is not None]
    # naponta más a kezdés
    assert len(set(present)) > 1


def test_jitter_off_matches_original() -> None:
    # jitter nélkül az eredeti időzítés
    from dataclasses import replace

    config = load_config(CONFIG)
    base = load_sim_profile(ROUTINES)
    plain = replace(base, schedule_jitter_min=0.0, dwell_jitter_frac=0.0, skip_prob=0.0)
    start = int(dt.datetime(2026, 1, 5, tzinfo=UTC).timestamp() * 1000)
    eng = SimEngine(config, plain, start)
    # lako-1 fixen 6:30-kor indul
    assert eng.location_at("lako-1", start + int(6.5 * 3600) * 1000) == "halo"


# -- crossings_for_move --


def test_crossing_fires_on_every_tof_of_the_doorway() -> None:
    eng = _engine()
    ts = _at(7.0)
    # folyoso <-> furdo: két ToF nézi az ajtót, mindkettő jelez bármelyik irányban
    there = eng.crossings_for_move("folyoso", "furdo", ts)
    back = eng.crossings_for_move("furdo", "folyoso", ts)
    expected = {("folyoso", ("furdo", ts)), ("furdo", ("folyoso", ts))}
    assert set(there) == expected
    assert set(back) == expected


def test_no_crossing_where_no_tof() -> None:
    eng = _engine()
    ts = _at(7.0)
    # eloszoba <-> folyoso: nincs ToF
    assert eng.crossings_for_move("eloszoba", "folyoso", ts) == []
    assert eng.crossings_for_move("folyoso", "eloszoba", ts) == []
    # konyha -> nappali: csak a nappaliban van ToF
    assert eng.crossings_for_move("konyha", "nappali", ts) == [("nappali", ("konyha", ts))]


def test_crossing_direction_matters() -> None:
    eng = _engine()
    ts = _at(7.0)
    # az irányt a szenzor nem tudja, mindkét irányban ugyanaz a két esemény
    assert eng.crossings_for_move("nappali", "konyha", ts) == [("nappali", ("konyha", ts))]
    assert eng.crossings_for_move("halo", "gardrob", ts) == []


# -- room_telemetry --


def test_occupied_room_has_radar_presence() -> None:
    eng = _engine()
    # kis hibaaránynál bent szinte mindig van radar
    radar_hits = 0
    for _ in range(200):
        t = eng.room_telemetry("halo", 1, 0, ())
        if t.radar_presence:
            radar_hits += 1
    assert radar_hits > 180  # radar_false_negative_rate ~0.02


def test_empty_room_rarely_triggers() -> None:
    eng = _engine()
    pir_hits = 0
    radar_hits = 0
    for _ in range(500):
        t = eng.room_telemetry("halo", 0, 0, ())
        pir_hits += t.pir
        radar_hits += t.radar_presence
    # ~0.01-es hiba -> jóval 10% alatt
    assert pir_hits < 50
    assert radar_hits < 50


def test_pir_varies_during_occupancy() -> None:
    eng = _engine()
    pir_values = {
        eng.room_telemetry("halo", 1, 0, ()).pir for _ in range(50)
    }
    # bent a PIR hol 1, hol 0
    assert pir_values == {True, False}


def test_lux_reflects_light_level() -> None:
    eng = _engine()
    config = load_config(CONFIG)
    room = config.room_by_id["dolgozo"]
    dark = eng.room_telemetry("dolgozo", 1, 0, ())
    bright = eng.room_telemetry("dolgozo", 1, 100, ())
    # 0% -> külső fény körül, 100% -> + led_max
    assert abs(dark.illuminance_lux - room.ambient_lux) < 20
    assert bright.illuminance_lux > room.ambient_lux + room.led_max_lux - 30


def test_telemetry_carries_crossings() -> None:
    eng = _engine()
    crossings = (("furdo", _at(7.0)),)
    t = eng.room_telemetry("folyoso", 0, 0, crossings)
    assert t.crossings == crossings
    assert t.room_id == "folyoso"


def test_radar_crosstalk_from_occupied_neighbor() -> None:
    from dataclasses import replace

    config = load_config(CONFIG)
    profile = replace(load_sim_profile(ROUTINES), radar_crosstalk_prob=0.5,
                      radar_false_positive_rate=0.0)
    eng = SimEngine(config, profile, _at(0.0))
    hits = sum(eng.room_telemetry("furdo", 0, 0, (), neighbor_occupied=True).radar_presence
               for _ in range(400))
    quiet = sum(eng.room_telemetry("furdo", 0, 0, (), neighbor_occupied=False).radar_presence
                for _ in range(400))
    assert 120 < hits < 280
    assert quiet == 0
    assert eng.neighbor_occupied("furdo", {"folyoso": 1})
    assert not eng.neighbor_occupied("furdo", {"nappali": 1})


def test_dark_motion_raises_pir_rate_when_still_in_dark() -> None:
    from dataclasses import replace

    config = load_config(CONFIG)
    profile = replace(load_sim_profile(ROUTINES), dark_motion_prob=0.9,
                      pir_still_after_s=10.0, pir_still_motion_prob=0.0)
    eng = SimEngine(config, profile, _at(0.0))
    night = _at(2.0)  # nincs napfény
    dark = sum(eng.room_telemetry("halo", 1, 0, (), dwell_s=600, timestamp_ms=night).pir
               for _ in range(300))
    lit = sum(eng.room_telemetry("halo", 1, 80, (), dwell_s=600, timestamp_ms=night).pir
              for _ in range(300))
    assert dark > 200
    assert lit == 0
