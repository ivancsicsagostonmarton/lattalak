"""Szimulációs kísérletek egy paranccsal.

`adaptive-lighting --config config/simulation_large.toml experiment` lefuttat
mindent MQTT nélkül (ugyanazzal a ControllerCore-ral), és Markdown táblákba írja.

Másodpercenként hasonlítjuk a ground truthhoz. Mutatók:

- sötétben foglalt: bent van valaki, de nem ég (s)
- felesleges égés: ég, de üres (s és %)
- megvilágított belépés: belépés előtt már égett
- sötét idő belépéskor: átlag, mennyi idő múlva gyullad fel
- hamis lekapcsolás: kialszik, pedig bent van valaki
- hamis felkapcsolás: felgyullad, de 30 s-on belül senki nem jön
- előrevilágítás pontossága: hány előrevilágítás után jött belépés
- jóslási pontosság: minden jóslatot összevetünk azzal, hova ment tényleg a lakó.
  Külön belépéskor és crossingkor, és a véletlen tippeléshez (1/szomszédok) képest.

Több seeddel fut (alapból 5), átlag ± szórás. A futások párhuzamosak.
"""

from __future__ import annotations

import bisect
import dataclasses
import datetime as dt
import json
import statistics
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import AppConfig, RuleConfig, load_config
from .learning.controller_core import ControllerCore
from .sim_config import RouteStep, SimProfile, load_sim_profile
from .sim_engine import TRANSIT_PREFIX, SimEngine, SimStep, is_room
from .trainer import SimulationState, TrainReport, run_simulation

DAY_MS = 86_400_000
# Mérés: péntek 06:00-tól 36 óra.
WINDOW_START = dt.datetime(2026, 3, 20, 6, 0, tzinfo=dt.UTC)
WINDOW_SECONDS = 36 * 3600
FALSE_ON_LOOKAHEAD_S = 30
PRELIGHT_DETAILS_HIT = ("entered_and_stayed",)
PRELIGHT_DETAILS_MISS = (
    "window_expired_no_entry",
    "manual_off_on_prelight",
    "manual_off_after_entry",
)


# -- mérés --


@dataclass(slots=True)
class Timeline:
    """Foglaltság és lámpaszint szobánként, másodpercenként."""

    occupied: dict[str, list[bool]] = field(default_factory=dict)
    level: dict[str, list[int]] = field(default_factory=dict)
    # elég világos-e kint (akkor a lekapcsolt lámpa nem "sötét")
    bright: dict[str, list[bool]] = field(default_factory=dict)

    def record(self, step: SimStep, levels: dict[str, int], bright: dict[str, bool]) -> None:
        for room, lvl in levels.items():
            self.occupied.setdefault(room, []).append(step.occupant_count.get(room, 0) > 0)
            self.level.setdefault(room, []).append(lvl)
            self.bright.setdefault(room, []).append(bright.get(room, False))


def bright_rooms(engine: SimEngine, config: AppConfig, ts: int) -> dict[str, bool]:
    """Szobánként: elég-e a külső fény."""
    band = config.controller.lux_deadband
    return {
        room.id: engine.ambient_lux(room.id, ts) >= room.desired_lux - band
        for room in config.rooms
    }


@dataclass(slots=True)
class Metrics:
    false_off: int = 0
    false_on: int = 0
    dark_occupied_s: int = 0
    wasted_s: int = 0
    burn_s: int = 0
    entries: int = 0
    lit_entries: int = 0
    dark_at_entry_s: float = 0.0
    prelight_hits: int = 0
    prelight_total: int = 0
    button_presses: int = 0
    # jóslási pontosság
    pred_total: int = 0
    pred_hits: int = 0
    pred_entry_total: int = 0
    pred_entry_hits: int = 0
    pred_cross_total: int = 0
    pred_cross_hits: int = 0
    pred_acted_total: int = 0
    pred_acted_hits: int = 0
    pred_chance_sum: float = 0.0  # véletlen tippelés várható találata

    @property
    def pred_accuracy(self) -> float:
        return self.pred_hits / self.pred_total if self.pred_total else 0.0

    @property
    def pred_entry_accuracy(self) -> float:
        return self.pred_entry_hits / self.pred_entry_total if self.pred_entry_total else 0.0

    @property
    def pred_cross_accuracy(self) -> float:
        return self.pred_cross_hits / self.pred_cross_total if self.pred_cross_total else 0.0

    @property
    def pred_acted_accuracy(self) -> float:
        return self.pred_acted_hits / self.pred_acted_total if self.pred_acted_total else 0.0

    @property
    def pred_chance(self) -> float:
        return self.pred_chance_sum / self.pred_total if self.pred_total else 0.0

    @property
    def wasted_ratio(self) -> float:
        return self.wasted_s / self.burn_s if self.burn_s else 0.0

    @property
    def lit_ratio(self) -> float:
        return self.lit_entries / self.entries if self.entries else 0.0

    @property
    def avg_dark_at_entry(self) -> float:
        return self.dark_at_entry_s / self.entries if self.entries else 0.0

    @property
    def accuracy(self) -> float:
        return self.prelight_hits / self.prelight_total if self.prelight_total else 0.0


def measure(timeline: Timeline) -> Metrics:
    m = Metrics()
    for room, occ in timeline.occupied.items():
        lvl = timeline.level[room]
        bright = timeline.bright[room]
        n = len(occ)
        lit = [lvl[t] > 0 or bright[t] for t in range(n)]
        for t in range(n):
            on = lvl[t] > 0
            if on:
                m.burn_s += 1
                if not occ[t]:
                    m.wasted_s += 1
            elif occ[t] and not bright[t]:
                m.dark_occupied_s += 1
            if t == 0:
                continue
            was_on = lvl[t - 1] > 0
            if was_on and not on and occ[t] and not bright[t]:
                m.false_off += 1
            if on and not was_on and not any(occ[t : t + FALSE_ON_LOOKAHEAD_S]):
                m.false_on += 1
            if occ[t] and not occ[t - 1]:
                m.entries += 1
                if lit[t - 1]:
                    m.lit_entries += 1
                else:
                    # belépéstől felgyulladásig
                    k = t
                    while k < n and k - t < 60 and occ[k] and not lit[k]:
                        k += 1
                    m.dark_at_entry_s += k - t
    return m


class LocationHistory:
    """Lakónként a helyváltások."""

    def __init__(self) -> None:
        self._times: dict[str, list[int]] = {}
        self._locs: dict[str, list[str]] = {}

    def record(self, ts: int, locations: dict[str, str]) -> None:
        for occ, loc in locations.items():
            locs = self._locs.setdefault(occ, [])
            if not locs or locs[-1] != loc:
                locs.append(loc)
                self._times.setdefault(occ, []).append(ts)

    def location_at(self, occ: str, ts: int) -> str | None:
        times = self._times.get(occ, [])
        i = bisect.bisect_right(times, ts) - 1
        return self._locs[occ][i] if i >= 0 else None

    def next_room_after(self, occ: str, ts: int, origin: str) -> str | None:
        """Az első másik szoba, ahova ts után belép."""
        times = self._times.get(occ, [])
        i = bisect.bisect_right(times, ts)
        for loc in self._locs[occ][i:]:
            if is_room(loc) and loc != origin:
                return loc
            if not is_room(loc) and not loc.startswith(TRANSIT_PREFIX):
                return None  # kiment, nincs következő szoba
        return None

    def occupants(self) -> list[str]:
        return list(self._locs)


def score_predictions(
    metrics: Metrics,
    predictions: list,
    history: LocationHistory,
    neighbors: dict[str, tuple[str, ...]],
) -> None:
    """Jóslatok összevetése a valósággal."""
    for p in predictions:
        truths = []
        for occ in history.occupants():
            loc = history.location_at(occ, p.timestamp_ms)
            if loc is None:
                continue
            if loc == p.current_room or loc.startswith(f"{TRANSIT_PREFIX}{p.current_room}>"):
                nxt = history.next_room_after(occ, p.timestamp_ms, p.current_room)
                if nxt is not None:
                    truths.append(nxt)
        if not truths:
            continue  # nincs ott senki, vagy túl késő
        hit = p.predicted_room in truths
        metrics.pred_total += 1
        metrics.pred_hits += hit
        metrics.pred_chance_sum += 1.0 / max(1, len(neighbors.get(p.current_room, ())))
        if p.trigger == "crossing":
            metrics.pred_cross_total += 1
            metrics.pred_cross_hits += hit
        else:
            metrics.pred_entry_total += 1
            metrics.pred_entry_hits += hit
        if p.acted:
            metrics.pred_acted_total += 1
            metrics.pred_acted_hits += hit


# -- egy futás --


@dataclass(frozen=True, slots=True)
class RunSpec:
    """Egy futás leírása (picklelhető a párhuzamos futtatáshoz)."""

    label: str
    config_path: str
    routines_path: str
    train_days: int = 0
    controller: dict[str, Any] = field(default_factory=dict)  # ControllerConfig felülírás
    profile: dict[str, Any] = field(default_factory=dict)  # SimProfile felülírás
    mode: str = "learning"  # "learning" | "pir_only" | "radar_only"
    pir_hold_s: int = 0  # tartási idő a csak-PIR / csak-radar módhoz
    seed: int | None = None  # seed (None: a profilé)
    crossing_rule: bool = False  # minden ToF a túloldali szobát kapcsolja
    occupants: tuple[str, ...] = ()  # ha nem üres, csak ezek a lakók


def _load(spec: RunSpec) -> tuple[AppConfig, SimProfile]:
    config = load_config(spec.config_path)
    if spec.controller:
        config = dataclasses.replace(
            config, controller=dataclasses.replace(config.controller, **spec.controller)
        )
    profile = load_sim_profile(spec.routines_path)
    if spec.profile:
        profile = dataclasses.replace(profile, **spec.profile)
    if spec.seed is not None:
        profile = dataclasses.replace(profile, seed=spec.seed)
    if spec.occupants:
        profile = dataclasses.replace(
            profile,
            occupants=tuple(o for o in profile.occupants if o.id in spec.occupants),
        )
    if spec.crossing_rule:
        # Egyszerű szabály tanulás nélkül: ToF jelzésre a túloldali szoba kapcsol.
        rules = tuple(
            RuleConfig(origin=room.id, entry_side=side, daypart=None, daytype=None,
                       target=target)
            for room in config.rooms
            for side, target in room.crossing_sides
        )
        config = dataclasses.replace(config, rules=rules)
    return config, profile


def run_spec(spec: RunSpec) -> tuple[str, Metrics]:
    config, profile = _load(spec)
    window_ms = int(WINDOW_START.timestamp() * 1000)
    if spec.mode in ("pir_only", "radar_only"):
        sensor = "pir" if spec.mode == "pir_only" else "radar"
        return spec.label, _run_timer_only(config, profile, window_ms, spec.pir_hold_s, sensor)

    start_ms = window_ms - spec.train_days * DAY_MS
    state = SimulationState(
        engine=SimEngine(config, profile, start_ms),
        core=ControllerCore(config),
        light_level={room.id: 0 for room in config.rooms},
    )
    if spec.train_days:
        run_simulation(
            state, config, profile, from_ms=start_ms,
            seconds=spec.train_days * 86_400, report=TrainReport(spec.train_days, 0),
        )
    timeline = Timeline()
    history = LocationHistory()
    predictions: list = []
    feedback: Counter[str] = Counter()
    report = TrainReport(0, WINDOW_SECONDS)

    def observe(ts: int, step: SimStep, levels: dict[str, int]) -> None:
        timeline.record(step, levels, bright_rooms(state.engine, config, ts))
        history.record(ts, step.locations)

    class _FeedbackSink:
        """Feedback események gyűjtése a mérés alatt."""

        def record_feedback(self, _ts: int, _room: str, _kind: str, detail: str) -> None:
            feedback[detail] += 1

        def __getattr__(self, _name: str) -> Callable[..., None]:
            return lambda *a, **k: None

    run_simulation(
        state, config, profile, from_ms=window_ms, seconds=WINDOW_SECONDS,
        report=report, store=_FeedbackSink(),  # type: ignore[arg-type]
        observer=observe,
        on_predictions=predictions.extend,
    )
    metrics = measure(timeline)
    score_predictions(
        metrics, predictions, history, {r.id: r.neighbors for r in config.rooms}
    )
    metrics.prelight_hits = sum(feedback[d] for d in PRELIGHT_DETAILS_HIT)
    metrics.prelight_total = metrics.prelight_hits + sum(
        feedback[d] for d in PRELIGHT_DETAILS_MISS
    )
    metrics.button_presses = report.button_presses
    return spec.label, metrics


def _run_timer_only(
    config: AppConfig, profile: SimProfile, window_ms: int, hold_s: int, sensor: str = "pir"
) -> Metrics:
    """Egyszenzoros időzítős kapcsoló: jelre fel, utolsó jel után hold_s-ig ég.
    A csak-PIR olyan, mint egy bolti mozgásérzékelős kapcsoló.
    """
    profile = dataclasses.replace(
        profile, reject_wrong_prelight_prob=0.0, manual_on_dark_prob=0.0
    )
    engine = SimEngine(config, profile, window_ms)
    ids = [o.id for o in profile.occupants]
    last_pir: dict[str, int] = {}
    levels = {room.id: 0 for room in config.rooms}
    timeline = Timeline()
    for sec in range(WINDOW_SECONDS):
        ts = window_ms + sec * 1000
        step = engine.step(ts, ids)
        for room in config.rooms:
            tel = engine.room_telemetry(
                room.id, step.occupant_count.get(room.id, 0), levels[room.id],
                tuple(step.crossings_by_room.get(room.id, ())),
                dwell_s=step.dwell_s.get(room.id), timestamp_ms=ts,
                neighbor_occupied=engine.neighbor_occupied(room.id, step.occupant_count),
            )
            if (tel.pir if sensor == "pir" else tel.radar_presence):
                last_pir[room.id] = sec
            on = room.id in last_pir and sec - last_pir[room.id] < hold_s
            levels[room.id] = 100 if on else 0
        timeline.record(step, levels, bright_rooms(engine, config, ts))
    return measure(timeline)


# -- szokásváltozás --


@dataclass(frozen=True, slots=True)
class AdaptSpec:
    label: str
    config_path: str
    routines_path: str
    half_life_days: float
    feedback: bool
    days_before: int = 21
    days_after: int = 21


# Az 1. lakó új reggeli útja: fürdő helyett egyből a dolgozóba, aztán reggeli,
# aztán munka.
NEW_MORNING = (
    RouteStep(at_s=0, room="halo"),
    RouteStep(at_s=60, room="folyoso"),
    RouteStep(at_s=75, room="dolgozo"),
    RouteStep(at_s=900, room="folyoso"),
    RouteStep(at_s=915, room="nappali"),
    RouteStep(at_s=930, room="konyha"),
    RouteStep(at_s=1500, room="nappali"),
    RouteStep(at_s=1515, room="folyoso"),
    RouteStep(at_s=1530, room="eloszoba"),
    RouteStep(at_s=1590, room="outside"),
)


def run_adaptation(spec: AdaptSpec) -> tuple[str, list[tuple[str, float]]]:
    """21 nap a régi rutinnal, aztán az 1. lakó reggel fürdő helyett a dolgozóba megy.
    Naponta megnézzük, mit jósol a "háló -> folyosó" láncra.
    """
    config = load_config(spec.config_path)
    config = dataclasses.replace(
        config,
        controller=dataclasses.replace(
            config.controller, half_life_ms=spec.half_life_days * DAY_MS
        ),
    )
    profile = load_sim_profile(spec.routines_path)
    if not spec.feedback:
        profile = dataclasses.replace(
            profile, reject_wrong_prelight_prob=0.0, manual_on_dark_prob=0.0
        )
    changed = dataclasses.replace(
        profile,
        occupants=tuple(
            dataclasses.replace(
                occ,
                routines=tuple(
                    dataclasses.replace(r, steps=NEW_MORNING)
                    if r.id == "lako1-reggel-hetkoznap"
                    else r
                    for r in occ.routines
                ),
            )
            for occ in profile.occupants
        ),
    )
    start = int(WINDOW_START.replace(hour=0).timestamp() * 1000) - spec.days_before * DAY_MS
    state = SimulationState(
        engine=SimEngine(config, profile, start),
        core=ControllerCore(config),
        light_level={room.id: 0 for room in config.rooms},
    )
    run_simulation(
        state, config, profile, from_ms=start, seconds=spec.days_before * 86_400,
        report=TrainReport(0, 0),
    )
    change_ms = start + spec.days_before * DAY_MS
    state.engine = SimEngine(config, changed, change_ms)
    # Naponta: mit jósolt a vezérlő, amikor reggel először kilépett a folyosóra.
    series: list[tuple[str, float]] = []
    for day in range(spec.days_after):
        day_ms = change_ms + day * DAY_MS
        weekday = dt.datetime.fromtimestamp(day_ms / 1000, tz=dt.UTC).weekday() < 5
        entry_ms: list[int] = []
        preds: list = []

        def observe(ts: int, step: SimStep, _levels: dict[str, int]) -> None:
            if (not entry_ms and step.locations.get("lako-1") == "folyoso"
                    and 5 * 3600_000 <= ts - day_ms <= 8 * 3600_000):
                entry_ms.append(ts)

        run_simulation(
            state, config, changed, from_ms=day_ms, seconds=86_400,
            report=TrainReport(0, 0), observer=observe, on_predictions=preds.extend,
        )
        if not weekday or not entry_ms:
            continue
        hit = [p for p in preds
               if p.current_room == "folyoso" and p.trigger == "entry"
               and abs(p.timestamp_ms - entry_ms[0]) <= 3000]
        if hit:
            series.append((hit[0].predicted_room, hit[0].probability))
        else:
            series.append(("-", 0.0))
    return spec.label, series


# -- összes kísérlet --


def all_specs(config_path: str, routines_path: str) -> list[RunSpec]:
    specs: list[RunSpec] = []
    # 1,01: ezt egy jóslat sem éri el (egyszomszédú szobában 1,0)
    no_pred = {"confidence_threshold": 1.01}
    for hold in (8, 30, 60, 300):
        specs.append(RunSpec(f"pir_{hold}", config_path, routines_path,
                             mode="pir_only", pir_hold_s=hold))
    specs.append(RunSpec("fusion_reactive", config_path, routines_path,
                         train_days=7, controller=no_pred))
    for days in (0, 1, 3, 7, 14, 28):
        specs.append(RunSpec(f"learn_{days}", config_path, routines_path, train_days=days))
    for thr in (0.4, 0.5, 0.6, 0.7, 0.8):
        specs.append(RunSpec(f"thr_{thr}", config_path, routines_path, train_days=7,
                             controller={"confidence_threshold": thr}))
    # Javítások hatása (14 nap tanulás után):
    specs.append(RunSpec("abl_immediate_timing", config_path, routines_path, train_days=14,
                         controller={"prelight_learned_timing": False}))
    specs.append(RunSpec("abl_no_return_bonus", config_path, routines_path, train_days=14,
                         controller={"return_bonus": 0.0}))
    specs.append(RunSpec("abl_backoff", config_path, routines_path, train_days=14,
                         controller={"backoff_min_mass": 3.0}))
    specs.append(RunSpec("abl_no_feedback_user", config_path, routines_path, train_days=14,
                         profile={"reject_wrong_prelight_prob": 0.0,
                                  "manual_on_dark_prob": 0.0}))
    specs.append(RunSpec("abl_reject_03", config_path, routines_path, train_days=14,
                         profile={"reject_wrong_prelight_prob": 0.3}))
    # Csak radaros időzítős kapcsoló (falon átjutó jellel).
    specs.append(RunSpec(f"radar_{RADAR_HOLD_S}", config_path, routines_path,
                         mode="radar_only", pir_hold_s=RADAR_HOLD_S))
    # Egyszerűbb jóslók (14 nap után, ugyanazon a mérésen):
    specs.append(RunSpec("base_crossing_rule", config_path, routines_path, train_days=0,
                         controller=no_pred, crossing_rule=True))
    specs.append(RunSpec("base_first_order", config_path, routines_path, train_days=14,
                         controller={"max_pattern_len": 1, "specific_trust_k": NO_CONTEXT_K}))
    specs.append(RunSpec("base_no_context", config_path, routines_path, train_days=14,
                         controller={"specific_trust_k": NO_CONTEXT_K}))
    # Hibrid: crossingra a szabály, belépésre a tanult modell.
    specs.append(RunSpec("hybrid_rule_learn", config_path, routines_path, train_days=14,
                         crossing_rule=True))
    # Lakók száma és alaprajz (14 nap után):
    for occ in ("lako-1", "lako-2"):
        specs.append(RunSpec(f"occ_{occ}", config_path, routines_path, train_days=14,
                             occupants=(occ,)))
    specs.append(RunSpec("occ_3", config_path, ROUTINES_3, train_days=14))
    specs.append(RunSpec("proto_learn_14", PROTO_CONFIG, PROTO_ROUTINES, train_days=14))
    specs.append(RunSpec("proto_reactive", PROTO_CONFIG, PROTO_ROUTINES, train_days=14,
                         controller=no_pred))
    # Érzékenység a szenzormodell paramétereire (7 nap után):
    for key, value in SENSITIVITY:
        specs.append(RunSpec(f"sens_{key}", config_path, routines_path, train_days=7,
                             profile={key: value}))
    return specs


RADAR_HOLD_S = 15
# Ekkora értéknél a specifikus szint gyakorlatilag kiesik, csak a közös marad.
NO_CONTEXT_K = 1e12
PROTO_CONFIG = str(Path(__file__).resolve().parents[2] / "config" / "simulation_proto.toml")
ROUTINES_3 = str(Path(__file__).resolve().parents[2] / "config" / "routines_large_3lako.toml")
PROTO_ROUTINES = str(Path(__file__).resolve().parents[2] / "config" / "routines_proto.toml")
# (profilmező, ötszörös érték), alapértékek a routines_large.toml-ban
SENSITIVITY = (
    ("pir_false_positive_rate", 0.0001665),
    ("radar_false_positive_rate", 0.0005),
    ("radar_false_negative_rate", 0.05),
    ("radar_crosstalk_prob", 0.04),
)



def adapt_specs(config_path: str, routines_path: str) -> list[AdaptSpec]:
    return [
        AdaptSpec(f"hl{hl}_{'fb' if fb else 'nofb'}", config_path, routines_path, hl, fb)
        for hl in (3.0, 14.0)
        for fb in (False, True)
    ]


DEFAULT_SEEDS = 5


def run_all(
    config_path: str,
    routines_path: str,
    out: Path,
    workers: int | None = None,
    seeds: int = DEFAULT_SEEDS,
) -> str:
    """Minden kísérlet `seeds` különböző seeddel, a szokásváltozás csak a profil
    seedjével. Kimenet: Markdown (átlag ± szórás) és JSON (nyers értékek).
    """
    base_seed = load_sim_profile(routines_path).seed
    specs = [
        dataclasses.replace(spec, seed=base_seed + k)
        for spec in all_specs(config_path, routines_path)
        for k in range(seeds)
    ]
    adapts = adapt_specs(config_path, routines_path)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        # A leghosszabbak indulnak először.
        adapt_futures = [pool.submit(run_adaptation, a) for a in adapts]
        spec_futures = [
            pool.submit(run_spec, sp) for sp in sorted(specs, key=lambda x: -x.train_days)
        ]
        results: dict[str, list[Metrics]] = {}
        for f in spec_futures:
            label, metrics = f.result()
            results.setdefault(label, []).append(metrics)
        adapt_results = dict(f.result() for f in adapt_futures)
    text = format_results(results, adapt_results, seeds)
    out.write_text(text, encoding="utf-8")
    raw = {
        "seeds": [base_seed + k for k in range(seeds)],
        "window_start": WINDOW_START.isoformat(),
        "runs": {
            label: [summary(m) for m in ms] for label, ms in sorted(results.items())
        },
        "adaptation": adapt_results,
    }
    out.with_suffix(".json").write_text(
        json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return text


def summary(m: Metrics) -> dict[str, float]:
    """Egy futás mutatói."""
    return {
        "false_off": m.false_off,
        "false_on": m.false_on,
        "dark": m.dark_occupied_s,
        "wasted": m.wasted_s,
        "ratio": m.wasted_ratio * 100,
        "burn_h": m.burn_s / 3600,
        "entries": m.entries,
        "lit": m.lit_ratio * 100,
        "dark_entry": m.avg_dark_at_entry,
        "pre_hits": m.prelight_hits,
        "pre_total": m.prelight_total,
        "acc": m.accuracy * 100,
        "buttons": m.button_presses,
        "pred_total": m.pred_total,
        "pred_acc": m.pred_accuracy * 100,
        "pred_entry_acc": m.pred_entry_accuracy * 100,
        "pred_cross_acc": m.pred_cross_accuracy * 100,
        "pred_acted_acc": m.pred_acted_accuracy * 100,
        "pred_chance": m.pred_chance * 100,
        "pred_entry_total": m.pred_entry_total,
        "pred_cross_total": m.pred_cross_total,
        "pred_acted_total": m.pred_acted_total,
    }


# oszlop -> (formátum, egység)
FORMATS = {
    "false_off": ("{:.0f}", ""), "false_on": ("{:.1f}", ""), "dark": ("{:.0f}", ""),
    "wasted": ("{:.0f}", ""), "ratio": ("{:.1f}", "%"), "burn_h": ("{:.2f}", ""),
    "lit": ("{:.1f}", "%"), "dark_entry": ("{:.2f}", ""), "acc": ("{:.0f}", "%"),
    "pre_total": ("{:.1f}", ""), "buttons": ("{:.1f}", ""),
    "pred_acc": ("{:.0f}", "%"), "pred_entry_acc": ("{:.0f}", "%"),
    "pred_cross_acc": ("{:.0f}", "%"), "pred_acted_acc": ("{:.0f}", "%"),
    "pred_chance": ("{:.0f}", "%"), "pred_total": ("{:.0f}", ""),
    "entries": ("{:.0f}", ""),
}


def cell(ms: list[Metrics], key: str) -> str:
    """Átlag ± szórás, egy futásnál csak az érték."""
    vals = [summary(m)[key] for m in ms]
    fmt, unit = FORMATS[key]
    mean = statistics.fmean(vals)
    if len(vals) < 2:
        return fmt.format(mean) + unit
    sd = statistics.stdev(vals)
    return f"{fmt.format(mean)} ± {fmt.format(sd)}{unit}"


def _row(label: str, ms: list[Metrics], *cols: str) -> str:
    return "| " + label + " | " + " | ".join(cell(ms, c) for c in cols) + " |"


def format_results(
    results: dict[str, list[Metrics]],
    adapt: dict[str, list[tuple[str, float]]],
    seeds: int,
) -> str:
    entries = statistics.fmean(m.entries for m in results["learn_14"])
    lines = [
        "# Szimulációs kísérletek eredménye",
        "",
        f"Mérőablak: {WINDOW_START:%Y-%m-%d %H:%M} UTC-től {WINDOW_SECONDS // 3600} óra, "
        "1 s felbontás. Alaprajz: simulation_large.toml, rutinok: routines_large.toml "
        "(járási idő, mozdulatlan ülés, napfény és szimulált gombnyomás bekapcsolva). "
        f"Minden érték {seeds} különböző véletlenmaggal futtatott szimuláció átlaga ± "
        f"szórása; egy futásban átlagosan {entries:.0f} belépés van üres szobába.",
        "",
        "## 1. Reaktív vezérlés és a fúzió hatása",
        "",
        "| Vezérlés | Hamis lekapcs. | Hamis felkapcs. | Sötétben foglalt (s) | "
        "Felesleges égés (s) | Felesleges arány | Égési idő (h) |",
        "|---|---|---|---|---|---|---|",
    ]
    cols = ("false_off", "false_on", "dark", "wasted", "ratio", "burn_h")
    for hold in (8, 30, 60, 300):
        lines.append(_row(f"Csak PIR, {hold} s", results[f"pir_{hold}"], *cols))
    lines.append(_row(f"Csak radar, {RADAR_HOLD_S} s", results[f"radar_{RADAR_HOLD_S}"], *cols))
    lines.append(_row("Fúzió, reaktív", results["fusion_reactive"], *cols))
    lines += [
        "",
        "## 2. Tanulási görbe",
        "",
        "| Betanítás | Megvilágított belépés | Átl. sötét idő belépéskor (s) | "
        "Sötétben foglalt (s) | Felesleges égés (s) | Hamis felkapcs. | "
        "Előrevilágítások száma | Előrevilágítás pontossága | Gombnyomás |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    cols2 = ("lit", "dark_entry", "dark", "wasted", "false_on", "pre_total", "acc", "buttons")
    lines.append(_row("reaktív", results["fusion_reactive"], *cols2))
    for days in (0, 1, 3, 7, 14, 28):
        lines.append(_row(f"{days} nap", results[f"learn_{days}"], *cols2))
    lines += [
        "",
        "## 3. A következő szoba jóslásának pontossága",
        "",
        "Minden kiszámolt jóslat, a referenciával összevetve (lásd a modul leírását).",
        "",
        "| Betanítás | Jóslatok száma | Pontosság (összes) | Belépéskor | Áthaladáskor | "
        "Előrevilágított jóslatok | Véletlen szint |",
        "|---|---|---|---|---|---|---|",
    ]
    cols_p = ("pred_total", "pred_acc", "pred_entry_acc", "pred_cross_acc",
              "pred_acted_acc", "pred_chance")
    for days in (0, 1, 3, 7, 14, 28):
        lines.append(_row(f"{days} nap", results[f"learn_{days}"], *cols_p))
    lines += [
        "",
        "## 4. A bizonyossági küszöb hatása, 7 nap után",
        "",
        "| Küszöb | Megvilágított belépés | Sötétben foglalt (s) | Felesleges égés (s) | "
        "Hamis felkapcs. | Előrevilágítások száma | Előrevilágítás pontossága |",
        "|---|---|---|---|---|---|---|",
    ]
    cols3 = ("lit", "dark", "wasted", "false_on", "pre_total", "acc")
    for thr in (0.4, 0.5, 0.6, 0.7, 0.8):
        lines.append(_row(f"{thr}", results[f"thr_{thr}"], *cols3))
    lines += [
        "",
        "## 5. A javítások hatása (ablációs vizsgálat, 14 nap után)",
        "",
        "| Változat | Megvilágított belépés | Átl. sötét idő belépéskor (s) | "
        "Felesleges égés (s) | Hamis felkapcs. | Előrevilágítások száma | Pontosság |",
        "|---|---|---|---|---|---|---|",
    ]
    cols4 = ("lit", "dark_entry", "wasted", "false_on", "pre_total", "acc")
    lines.append(_row("teljes rendszer", results["learn_14"], *cols4))
    for key, name in ABLATIONS:
        lines.append(_row(name, results[key], *cols4))
    lines += [
        "",
        "## 7. Egyszerűbb előrejelzők (14 nap után; az áthaladási szabály tanulás nélküli)",
        "",
        "| Előrejelző | Megvilágított belépés | Átl. sötét idő belépéskor (s) | "
        "Felesleges égés (s) | Hamis felkapcs. | Előrevilágítások száma | "
        "Előrevilágítás pontossága | Jóslás pontossága belépéskor |",
        "|---|---|---|---|---|---|---|---|",
    ]
    cols5 = ("lit", "dark_entry", "wasted", "false_on", "pre_total", "acc", "pred_entry_acc")
    lines.append(_row("reaktív (nincs előrejelzés)", results["fusion_reactive"], *cols5))
    for key, name in BASELINES:
        lines.append(_row(name, results[key], *cols5))
    lines.append(_row("a javasolt modell", results["learn_14"], *cols5))
    lines += [
        "",
        "## 8. A lakók száma és az alaprajz hatása (14 nap után)",
        "",
        "| Változat | Belépések | Megvilágított belépés | Felesleges égés (s) | "
        "Hamis felkapcs. | Előrevilágítás pontossága | Jóslás pontossága belépéskor | "
        "Véletlen szint |",
        "|---|---|---|---|---|---|---|---|",
    ]
    cols6 = ("entries", "lit", "wasted", "false_on", "acc", "pred_entry_acc", "pred_chance")
    for key, name in SCENARIOS:
        lines.append(_row(name, results[key], *cols6))
    lines += [
        "",
        "## 9. Érzékenység a szenzormodell paramétereire (7 nap után, ötszörös érték)",
        "",
        "| Változat | Hamis lekapcs. | Hamis felkapcs. | Sötétben foglalt (s) | "
        "Felesleges égés (s) | Megvilágított belépés | Jóslás pontossága belépéskor |",
        "|---|---|---|---|---|---|---|",
    ]
    cols7 = ("false_off", "false_on", "dark", "wasted", "lit", "pred_entry_acc")
    lines.append(_row("alapbeállítás", results["learn_7"], *cols7))
    for key, _value in SENSITIVITY:
        lines.append(_row(SENS_NAMES[key], results[f"sens_{key}"], *cols7))
    lines += [
        "",
        "## 6. Alkalmazkodás megváltozott szokáshoz",
        "",
        "Hétköznap reggelente az 1. lakó első folyosóra lépésekor a vezérlő által "
        "kiszámolt jóslat a változás után (a régi cél a fürdő, az új a dolgozószoba); "
        "a profil magjával.",
        "",
        "| Felezési idő | Gombnyomás | Jóslatok napról napra (szoba, valószínűség) |",
        "|---|---|---|",
    ]
    for label, series in adapt.items():
        hl, fb = label.split("_")
        cells = ", ".join(f"{room} {p:.2f}" for room, p in series)
        lines.append(f"| {hl[2:]} nap | {'igen' if fb == 'fb' else 'nem'} | {cells} |")
    lines.append("")
    return "\n".join(lines)


ABLATIONS = (
    ("abl_immediate_timing", "azonnali előrevilágítás (tanult időzítés nélkül)"),
    ("abl_no_return_bonus", "dinamikus türelmi idő nélkül (kikapcsolva)"),
    ("abl_backoff", "prefix-visszalépéssel (back-off, 3-as tömegküszöb)"),
    ("abl_no_feedback_user", "gombnyomás nélküli felhasználó"),
    ("abl_reject_03", "gyakori kézi lekapcsolás (0,3 valószínűség)"),
)

BASELINES = (
    ("base_crossing_rule", "áthaladási szabály (tanulás nélkül)"),
    ("base_first_order", "elsőrendű, kontextus nélkül"),
    ("base_no_context", "változó rendű, kontextus nélkül"),
    ("hybrid_rule_learn", "áthaladási szabály + tanult modell a belépésre"),
)

SCENARIOS = (
    ("learn_14", "8 szoba, 2 lakó (alap)"),
    ("occ_lako-1", "8 szoba, csak az 1. lakó"),
    ("occ_lako-2", "8 szoba, csak a 2. lakó"),
    ("occ_3", "8 szoba, 3 lakó"),
    ("proto_reactive", "3 szoba (prototípus), 2 lakó, reaktív"),
    ("proto_learn_14", "3 szoba (prototípus), 2 lakó"),
)

SENS_NAMES = {
    "pir_false_positive_rate": "PIR téves jelzés ×5",
    "radar_false_positive_rate": "radar téves jelzés ×5",
    "radar_false_negative_rate": "radar kimaradás ×5",
    "radar_crosstalk_prob": "radar áthallás ×5",
}
