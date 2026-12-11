"""Regressziós tesztek javított hibákra."""

from __future__ import annotations

import dataclasses
import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

from adaptive_lighting.config import load_config
from adaptive_lighting.evaluator import evaluate
from adaptive_lighting.learning.controller_core import ControllerCore, TelemetryInput
from adaptive_lighting.learning.decay import DecayingStats, DecayingWeight
from adaptive_lighting.learning.predictor import Predictor
from adaptive_lighting.learning.room_fusion import FusionInput, RoomFusion, RoomState
from adaptive_lighting.learning.sequence_model import Context, SequenceModel
from adaptive_lighting.sim_config import load_sim_profile
from adaptive_lighting.sim_engine import TRANSIT_PREFIX, SimEngine
from adaptive_lighting.storage import MeasurementStore

REPO = Path(__file__).resolve().parent.parent
SYSTEM = load_config(REPO / "config" / "system.toml")
LARGE = load_config(REPO / "config" / "simulation_large.toml")
ROUTINES = REPO / "config" / "routines_large.toml"
BASE_MS = int(dt.datetime(2026, 11, 16, 12, 0, tzinfo=dt.UTC).timestamp() * 1000)
CTX = Context(daypart="nappal", daytype="weekday")


def tel(room: str, pir: bool, radar: bool, offset_ms: int, lux: float = 0.0, crossings=()):
    return TelemetryInput(
        room_id=room, pir=pir, radar_presence=radar, illuminance_lux=lux,
        timestamp_ms=BASE_MS + offset_ms, crossings=tuple(crossings),
    )


# -- felejtés: régi lekérdezés nem írja vissza az időt --


def test_query_in_the_past_does_not_reset_t_last() -> None:
    w = DecayingWeight()
    for t in range(5):
        w.observe(1_000_000 + t, half_life_ms=1e9)
    w.value_at(0, half_life_ms=1e9)  # régi időpont (ez volt a hiba)
    w.observe(1_000_010, half_life_ms=1e9)
    assert w.weight > 5.9  # nem csengett le

    s = DecayingStats()
    for t in range(5):
        s.observe(1_000_000 + t, 1e9, 2000.0)
    s.mean(0, 1e9)
    s.observe(1_000_010, 1e9, 2000.0)
    assert s.effective_count > 5.9


# -- fúzió: külön jövő jelek, időalapú léptetés --


def test_sequential_signals_within_window_switch_on() -> None:
    f = RoomFusion(confirmation_window_ms=2000.0)
    f.process(FusionInput(pir=False, radar_presence=True, timestamp_ms=0), 8000.0)
    f.process(FusionInput(pir=False, radar_presence=False, timestamp_ms=500), 8000.0)
    r = f.process(FusionInput(pir=True, radar_presence=False, timestamp_ms=1500), 8000.0)
    assert r.state is RoomState.OCCUPIED


def test_signals_too_far_apart_do_not_switch_on() -> None:
    f = RoomFusion(confirmation_window_ms=2000.0)
    f.process(FusionInput(pir=False, radar_presence=True, timestamp_ms=0), 8000.0)
    f.process(FusionInput(pir=False, radar_presence=False, timestamp_ms=500), 8000.0)
    r = f.process(FusionInput(pir=True, radar_presence=False, timestamp_ms=5000), 8000.0)
    assert r.state is RoomState.MOTION_DETECTED


def test_tick_expires_vacancy_without_new_telemetry() -> None:
    core = ControllerCore(SYSTEM)
    core.process_telemetry(tel("furdo", True, True, 0))
    core.process_telemetry(tel("furdo", False, False, 1000))
    assert core.room_state("furdo") is RoomState.VACANCY_PENDING
    cmds, _ = core.tick(BASE_MS + 1000 + 8100)  # nincs új telemetria
    assert core.room_state("furdo") is RoomState.EMPTY
    assert any(c.room_id == "furdo" and c.level == 0 for c in cmds)


# -- lánc eleje hosszú ülés után is megvan --


def test_long_stay_keeps_origin_in_chain() -> None:
    core = ControllerCore(SYSTEM)
    core.process_telemetry(tel("dolgozo", True, True, 0))
    # 10 percig ül (csak radar), a régi lánc 180 s-nál lezárul
    for t in range(10_000, 600_000, 10_000):
        core.process_telemetry(tel("dolgozo", False, True, t))
    core.process_telemetry(tel("dolgozo", False, False, 600_500))  # kiürül
    core.process_telemetry(tel("folyoso", True, True, 602_000))  # folyosó
    pred = core.model.predict(
        ["dolgozo:presence_on"], ["furdo", "folyoso"], CTX, BASE_MS + 602_000
    )
    assert pred is not None and pred.next_room == "folyoso" and pred.effective_mass >= 1.0


# -- dinamikus türelmi idő --


def test_dynamic_off_delay_wired_after_learned_return() -> None:
    core = ControllerCore(SYSTEM)
    t = 0
    for _ in range(6):  # dolgozó -> folyosó -> dolgozó tanítása
        core.process_telemetry(tel("dolgozo", True, True, t))
        core.process_telemetry(tel("dolgozo", False, False, t + 1000))
        core.process_telemetry(tel("folyoso", True, True, t + 2000))
        core.process_telemetry(tel("folyoso", False, False, t + 3000))
        core.process_telemetry(tel("dolgozo", True, True, t + 4000))
        core.process_telemetry(tel("dolgozo", False, False, t + 5000))
        core.tick(BASE_MS + t + 40_000)
        t += 400_000
    core.process_telemetry(tel("dolgozo", True, True, t))
    core.process_telemetry(tel("dolgozo", False, False, t + 1000))
    core.process_telemetry(tel("folyoso", True, True, t + 2000))
    assert core.off_delay_s("dolgozo") > 15.0  # 15 s + bónusz


# -- kézi felkapcsolás üres szobában --


def test_manual_on_in_empty_room_is_held() -> None:
    core = ControllerCore(SYSTEM)
    core.process_telemetry(tel("furdo", False, False, 0))
    cmds, _ = core.button_pressed("furdo", BASE_MS + 100)
    assert any(c.level > 0 for c in cmds)
    cmds, _ = core.process_telemetry(tel("furdo", False, False, 1000))
    assert not any(c.room_id == "furdo" and c.level == 0 for c in cmds)
    cmds, _ = core.tick(BASE_MS + 100 + 601_000)  # lejárt
    assert any(c.room_id == "furdo" and c.level == 0 for c in cmds)


def test_manual_on_learns_from_neighbor_chain_not_self_loop() -> None:
    core = ControllerCore(SYSTEM)
    core.process_telemetry(tel("furdo", True, True, 0))
    core.process_telemetry(tel("furdo", False, False, 1000))
    core.process_telemetry(tel("folyoso", True, True, 2000))
    _, event = core.button_pressed("dolgozo", BASE_MS + 3000)
    assert event is not None
    pred = core.model.predict(
        ["folyoso:presence_on"], ["furdo", "dolgozo"], CTX, BASE_MS + 3000
    )
    assert pred is not None and pred.next_room == "dolgozo"


# -- jóslat napló, kézi szabály, fényerő-plafon --


def test_predictions_are_logged() -> None:
    core = ControllerCore(SYSTEM)
    core.process_telemetry(tel("furdo", True, True, 0))
    core.process_telemetry(tel("furdo", False, False, 1000))
    core.process_telemetry(tel("folyoso", True, True, 2000))
    records = core.drain_predictions()
    assert records and records[-1].current_room == "folyoso"
    assert core.drain_predictions() == []


def test_manual_rule_prelights_without_learning() -> None:
    rule_cfg = dataclasses.replace(
        SYSTEM,
        rules=(
            dataclasses.replace(
                load_config(REPO / "config" / "system.toml").rules[0]
            )
            if SYSTEM.rules
            else _rule("furdo", "folyoso"),
        ),
    )
    core = ControllerCore(rule_cfg)
    cmds, _ = core.process_telemetry(tel("furdo", True, True, 0))
    assert any(c.room_id == "folyoso" and c.reason == "rule_prelight" for c in cmds)


def _rule(origin: str, target: str):
    from adaptive_lighting.config import RuleConfig

    return RuleConfig(origin=origin, entry_side=None, daypart=None, daytype=None, target=target)


def test_level_cap_at_night() -> None:
    night = int(dt.datetime(2026, 11, 16, 2, 0, tzinfo=dt.UTC).timestamp() * 1000)
    cfg = dataclasses.replace(
        SYSTEM, controller=dataclasses.replace(SYSTEM.controller, timezone="UTC")
    )
    core = ControllerCore(cfg)
    cmds, _ = core.process_telemetry(
        TelemetryInput("furdo", True, True, 0.0, night)
    )
    assert cmds and max(c.level for c in cmds) <= 30


# -- back-off --


def test_predictor_backs_off_from_sparse_long_prefix() -> None:
    model = SequenceModel(
        half_life_ms=1e12, max_pattern_len=4, specific_trust_k=4.0, weight_min=0.01
    )
    neighbors = {"a": ["b", "c", "d"], "b": ["a"], "c": ["a"], "d": ["a"], "x": ["a"]}
    for _ in range(10):
        model.observe_chain(["a:presence_on"], "b", CTX, 0)
    model.observe_chain(["x:presence_on", "a:presence_on"], "c", CTX, 0)  # ritka
    strict = Predictor(model, neighbors, confidence_threshold=0.6, min_effective_mass=1.0,
                       return_bonus_s=0, return_lookahead=2, return_min_probability=0.6)
    backoff = Predictor(model, neighbors, confidence_threshold=0.6, min_effective_mass=1.0,
                        return_bonus_s=0, return_lookahead=2, return_min_probability=0.6,
                        backoff_min_mass=3.0)
    chain = ["x:presence_on", "a:presence_on"]
    assert strict.predict_next(chain, "a", CTX, 0) is None
    pred = backoff.predict_next(chain, "a", CTX, 0)
    assert pred is not None and pred.next_room == "b"


def test_per_room_half_life_override() -> None:
    model = SequenceModel(
        half_life_ms=1000.0, max_pattern_len=2, specific_trust_k=4.0, weight_min=0.0001,
        room_half_life_ms={"slow": 1e9},
    )
    model.observe_chain(["slow:presence_on"], "x", CTX, 0)
    model.observe_chain(["fast:presence_on"], "x", CTX, 0)
    slow = model.predict(["slow:presence_on"], ["x", "y"], CTX, 10_000)
    fast = model.predict(["fast:presence_on"], ["x", "y"], CTX, 10_000)
    assert slow.effective_mass > 0.99 and fast.effective_mass < 0.01


# -- pozitív feedback: nincs dupla tanulás --


def test_positive_feedback_resolved_after_window_without_double_count() -> None:
    core = ControllerCore(SYSTEM)
    t = 0
    for _ in range(8):
        core.process_telemetry(tel("furdo", True, True, t))
        core.process_telemetry(tel("furdo", False, False, t + 1000))
        core.process_telemetry(tel("folyoso", True, True, t + 2000))
        core.process_telemetry(tel("folyoso", False, False, t + 3000))
        core.tick(BASE_MS + t + 60_000)
        t += 400_000
    core.process_telemetry(tel("furdo", True, True, t))  # folyoso előrevilágítva
    core.process_telemetry(tel("furdo", False, False, t + 1000))
    core.process_telemetry(tel("folyoso", True, True, t + 2000))  # belép
    _, fb_early = core.tick(BASE_MS + t + 3000)
    assert not any(f.detail == "entered_and_stayed" for f in fb_early)
    _, fb = core.tick(BASE_MS + t + 2000 + 31_000)
    assert any(f.detail == "entered_and_stayed" for f in fb)


def test_manual_off_right_after_entry_is_negative() -> None:
    core = ControllerCore(SYSTEM)
    t = 0
    for _ in range(8):
        core.process_telemetry(tel("furdo", True, True, t))
        core.process_telemetry(tel("furdo", False, False, t + 1000))
        core.process_telemetry(tel("folyoso", True, True, t + 2000))
        core.process_telemetry(tel("folyoso", False, False, t + 3000))
        core.tick(BASE_MS + t + 60_000)
        t += 400_000
    core.process_telemetry(tel("furdo", True, True, t))
    core.process_telemetry(tel("folyoso", True, True, t + 2000))
    _, event = core.button_pressed("folyoso", BASE_MS + t + 5000)
    assert event is not None and event.detail == "manual_off_after_entry"


# -- óra: a vezérlő saját ideje --


def test_node_clock_reset_is_not_treated_as_stale() -> None:
    core = ControllerCore(SYSTEM)
    core.process_telemetry(tel("furdo", True, True, 100_000))
    cmds, _ = core.process_telemetry(tel("furdo", False, False, 0))  # óra reset
    assert core.room_state("furdo") is RoomState.VACANCY_PENDING or cmds is not None


# -- szimulátor: determinizmus, járás, ülés, gomb --


def _engine(**overrides) -> SimEngine:
    profile = dataclasses.replace(load_sim_profile(ROUTINES), **overrides)
    start = int(dt.datetime(2026, 11, 23, tzinfo=dt.UTC).timestamp() * 1000)
    return SimEngine(LARGE, profile, start)


def _at(hour: float) -> int:
    base = dt.datetime(2026, 11, 23, tzinfo=dt.UTC)
    return int((base + dt.timedelta(hours=hour)).timestamp() * 1000)


def test_jitter_is_stable_across_processes() -> None:
    code = (
        "import datetime as dt;"
        "from adaptive_lighting.config import load_config;"
        "from adaptive_lighting.sim_config import load_sim_profile;"
        "from adaptive_lighting.sim_engine import SimEngine;"
        f"c=load_config(r'{REPO / 'config' / 'simulation_large.toml'}');"
        f"p=load_sim_profile(r'{ROUTINES}');"
        "e=SimEngine(c,p,0);"
        "print(e._jittered_routine('lako-1', p.occupants[0].routines[0], 739000))"
    )
    outs = set()
    for seed in ("1", "2", "3"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH=str(REPO / "src"))
        outs.add(subprocess.run([sys.executable, "-c", code], env=env,
                                capture_output=True, text=True, check=True).stdout)
    assert len(outs) == 1


def test_walk_time_puts_occupant_in_transit_and_crossing_at_departure() -> None:
    eng = _engine(schedule_jitter_min=0.0, dwell_jitter_frac=0.0, skip_prob=0.0,
                  walk_time_s=3.0)
    # lako-1 reggel: halo (0 s) -> folyoso (60 s), 58 s-nál úton
    loc = eng.location_at("lako-1", _at(6.5) + 58_000)
    assert loc.startswith(TRANSIT_PREFIX) and loc.endswith(">folyoso")
    ids = ["lako-1", "lako-2"]
    crossings = {}
    for s in range(50, 62):
        step = eng.step(_at(6.5) + s * 1000, ids)
        for room, evs in step.crossings_by_room.items():
            crossings.setdefault(room, []).extend(evs)
    assert "halo" in crossings  # háló ToF induláskor jelez
    assert crossings["halo"][0][1] == _at(6.5) + 57_000


def test_pir_still_model_reduces_motion_after_long_stay() -> None:
    eng = _engine(pir_still_after_s=60.0, pir_still_motion_prob=0.0, dark_motion_prob=0.0)
    hits = sum(
        eng.room_telemetry("dolgozo", 1, 0, (), dwell_s=600.0).pir for _ in range(200)
    )
    assert hits == 0
    hits_active = sum(
        eng.room_telemetry("dolgozo", 1, 0, (), dwell_s=5.0).pir for _ in range(200)
    )
    assert hits_active > 50


def test_daylight_raises_ambient_at_noon() -> None:
    eng = _engine(daylight_peak_lux=(("nappali", 300.0),))
    assert eng.ambient_lux("nappali", _at(13.0)) > eng.ambient_lux("nappali", _at(2.0)) + 250


def test_button_model_rejects_wrong_prelight() -> None:
    eng = _engine(reject_wrong_prelight_prob=1.0, reject_delay_s=2.0)
    locations = {"lako-1": "folyoso", "lako-2": "outside"}
    ts = _at(3.0)  # éjjel senki nem mozdul
    assert eng.button_presses(ts, locations, {"furdo": 80}, {"furdo"}) == []
    assert eng.button_presses(ts + 3000, locations, {"furdo": 80}, {"furdo"}) == ["furdo"]
    # egyszer
    assert eng.button_presses(ts + 4000, locations, {"furdo": 80}, {"furdo"}) == []


# -- megvilágított belépések --


def test_evaluator_counts_lit_entries(tmp_path: Path) -> None:
    store = MeasurementStore(tmp_path / "e.db")
    try:
        store.record_ground_truth(0, {"a": "outside"})
        store.record_light_command(500, "halo", 60, "predicted_lux_control")
        store.record_ground_truth(1000, {"a": "halo"})        # belépés, ég
        store.record_ground_truth(2000, {"a": f"{TRANSIT_PREFIX}halo>furdo"})
        store.record_ground_truth(3000, {"a": "furdo"})       # belépés, sötét
        report = evaluate(store)
        assert report.entries == 2 and report.lit_entries == 1
        assert abs(report.lit_entry_ratio - 0.5) < 1e-9
    finally:
        store.close()


# -- belépéskor is van tanult minta, nem csak crossingnál --


def test_prediction_at_entry_learned_even_when_crossing_follows() -> None:
    core = ControllerCore(SYSTEM)
    t = 0
    for _ in range(6):
        core.process_telemetry(tel("furdo", True, True, t))
        core.process_telemetry(tel("furdo", False, False, t + 500))
        core.process_telemetry(tel("folyoso", True, True, t + 2000))
        # folyosón előbb crossing a dolgozó felé, aztán belépés
        cross = [("dolg", BASE_MS + t + 4000)]
        core.process_telemetry(tel("folyoso", True, True, t + 4000, crossings=cross))
        core.process_telemetry(tel("folyoso", False, False, t + 5000))
        core.process_telemetry(tel("dolgozo", True, True, t + 6000))
        core.process_telemetry(tel("dolgozo", False, False, t + 7000))
        core.tick(BASE_MS + t + 60_000)
        t += 400_000
    pred = core.model.predict(
        ["furdo:presence_on", "folyoso:presence_on"], ["furdo", "dolgozo"], CTX, BASE_MS + t
    )
    assert pred is not None and pred.next_room == "dolgozo" and pred.effective_mass >= 5.0

