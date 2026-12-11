"""Offline tanítás MQTT nélkül, szimulált idővel, amilyen gyorsan csak megy.

A SimEngine telemetriáját egyből a ControllerCore-nak adja. Egy hét pár
másodperc alatt lefut.

A végén elmenti a modellt ugyanabba a DB-be, amit az élő vezérlő betölt, és a
ground truth-t, jóslatokat, feedbacket is a kiértékeléshez. Seed alapján
ismételhető.

A run_simulation-t az experiments is használja.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from .config import AppConfig
from .learning.controller_core import ControllerCore, LightCommand, TelemetryInput
from .sim_config import SimProfile
from .sim_engine import SimEngine, SimStep
from .storage import MeasurementStore

LOGGER = logging.getLogger(__name__)

# Ezek az indokok jelentenek előrevilágítást.
PRELIGHT_REASON_PREFIXES = ("predicted_", "prelight_hold", "rule_prelight")
# Ground truth változáskor és legalább ennyi időnként.
GROUND_TRUTH_KEEPALIVE_MS = 60_000


@dataclass(slots=True)
class TrainReport:
    """Tanítás összesítése."""

    days: int
    sim_seconds: int
    light_commands: int = 0
    predicted_commands: int = 0
    feedback_events: int = 0
    button_presses: int = 0
    learned_edges: int = 0
    reason_counts: Counter[str] = field(default_factory=Counter)

    def format_summary(self) -> str:
        lines = [
            "=== Offline betanítás kész ===",
            f"szimulált idő:          {self.days} nap ({self.sim_seconds} mp)",
            f"kiadott light/set:      {self.light_commands}",
            f"  ebből prediktív:      {self.predicted_commands}",
            f"szimulált gombnyomás:   {self.button_presses}",
            f"visszacsatolás-esemény: {self.feedback_events}",
            f"tanult modell-élek:     {self.learned_edges}",
            "parancs-indokok:",
        ]
        for reason, n in self.reason_counts.most_common():
            lines.append(f"  {reason:30s} {n}")
        return "\n".join(lines)


# Másodpercenkénti callback: (ts, lépés, lámpaszintek, foglaltság).
StepObserver = Callable[[int, SimStep, dict[str, int]], None]


@dataclass(slots=True)
class SimulationState:
    """A szimuláció állapota (folytatható, pl. tanítás után mérés)."""

    engine: SimEngine
    core: ControllerCore
    light_level: dict[str, int]
    last_reason: dict[str, str] = field(default_factory=dict)
    last_truth: dict[str, str] | None = None
    last_truth_ms: int = -GROUND_TRUTH_KEEPALIVE_MS


def new_simulation(
    config: AppConfig, profile: SimProfile, sim_start_ms: int, core: ControllerCore | None = None
) -> SimulationState:
    return SimulationState(
        engine=SimEngine(config, profile, sim_start_ms),
        core=core if core is not None else ControllerCore(config),
        light_level={room.id: 0 for room in config.rooms},
    )


def run_simulation(
    state: SimulationState,
    config: AppConfig,
    profile: SimProfile,
    *,
    from_ms: int,
    seconds: int,
    report: TrainReport,
    store: MeasurementStore | None = None,
    observer: StepObserver | None = None,
    on_predictions: Callable[[list], None] | None = None,
    verbose: bool = False,
) -> None:
    """seconds hosszú futás from_ms-től. Lépésenként: helyek és crossingok, tick,
    gombnyomások, telemetria. A parancsok rögtön hatnak a lámpákra.
    """
    tick_s = max(1, int(profile.tick_s))
    occupant_ids = [o.id for o in profile.occupants]
    engine, core = state.engine, state.core

    def consume(commands: list[LightCommand], feedback: list, ts: int) -> None:
        for c in commands:
            state.light_level[c.room_id] = c.level
            state.last_reason[c.room_id] = c.reason
            report.light_commands += 1
            report.reason_counts[c.reason] += 1
            if store is not None:
                store.record_light_command(ts, c.room_id, c.level, c.reason)
            if c.reason.startswith(PRELIGHT_REASON_PREFIXES):
                report.predicted_commands += 1
            if verbose:
                room = config.room_by_id.get(c.room_id)
                name = room.name if room is not None else c.room_id
                LOGGER.info("💡 %-14s → %3d%%  (%s)", name, c.level, c.reason)
        for ev in feedback:
            if ev is None:
                continue
            report.feedback_events += 1
            if store is not None:
                store.record_feedback(ev.timestamp_ms, ev.room_id, ev.kind, ev.detail)

    for sec in range(0, seconds, tick_s):
        ts = from_ms + sec * 1000
        step = engine.step(ts, occupant_ids)

        # Ground truth: változáskor és percenként.
        if store is not None and (
            step.locations != state.last_truth
            or ts - state.last_truth_ms >= GROUND_TRUTH_KEEPALIVE_MS
        ):
            store.record_ground_truth(ts, step.locations)
            state.last_truth = dict(step.locations)
            state.last_truth_ms = ts

        # tick szimulált időben
        tick_cmds, tick_fb = core.tick(ts)
        consume(tick_cmds, tick_fb, ts)

        # gombnyomások
        prelit = {
            room_id
            for room_id, reason in state.last_reason.items()
            if reason.startswith(PRELIGHT_REASON_PREFIXES) and state.light_level[room_id] > 0
        }
        for room_id in engine.button_presses(ts, step.locations, state.light_level, prelit):
            report.button_presses += 1
            cmds, event = core.button_pressed(room_id, ts)
            consume(cmds, [event], ts)

        for room in config.rooms:
            tel = engine.room_telemetry(
                room.id,
                step.occupant_count.get(room.id, 0),
                state.light_level[room.id],
                tuple(step.crossings_by_room.get(room.id, ())),
                dwell_s=step.dwell_s.get(room.id),
                timestamp_ms=ts,
                neighbor_occupied=engine.neighbor_occupied(room.id, step.occupant_count),
            )
            cmds, fb = core.process_telemetry(TelemetryInput(
                room_id=room.id, pir=tel.pir, radar_presence=tel.radar_presence,
                illuminance_lux=tel.illuminance_lux, timestamp_ms=ts,
                crossings=tel.crossings,
            ))
            consume(cmds, fb, ts)

        predictions = core.drain_predictions()
        if on_predictions is not None and predictions:
            on_predictions(predictions)
        if store is not None:
            for p in predictions:
                store.record_prediction(
                    p.timestamp_ms, p.current_room, p.predicted_room,
                    p.probability, p.sample_count,
                )
        if observer is not None:
            observer(ts, step, state.light_level)


def train_offline(
    config: AppConfig,
    profile: SimProfile,
    *,
    sim_start_ms: int,
    days: int | None = None,
    seconds: int | None = None,
    store: MeasurementStore | None = None,
    verbose: bool = False,
) -> TrainReport:
    """Teljes offline tanítás. days felülírja a profilt, seconds pontos hosszt ad.
    Ha store None, a config szerinti DB-t nyitjuk, és a végén mentünk + zárunk.
    """
    own_store = store is None
    if store is None:
        store = MeasurementStore(config.controller.database_path)

    if seconds is not None:
        sim_seconds = seconds
        run_days = max(1, seconds // 86_400)
    else:
        run_days = days if days is not None else profile.days
        sim_seconds = run_days * 86_400

    state = new_simulation(config, profile, sim_start_ms)
    # Ha már van tanult modell, arra építünk.
    restored = store.load_edges()
    if restored:
        state.core.import_model(restored)
        LOGGER.info("Meglévő modell visszatöltve: %d él.", len(restored))

    report = TrainReport(days=run_days, sim_seconds=sim_seconds)
    run_simulation(
        state, config, profile,
        from_ms=sim_start_ms, seconds=sim_seconds,
        report=report, store=store, verbose=verbose,
    )

    state.core.prune_model(sim_start_ms + sim_seconds * 1000)
    report.learned_edges = len(state.core.export_model())
    store.save_edges(state.core.export_model())
    LOGGER.info("A tanult modell elmentve (%d él).", report.learned_edges)
    if own_store:
        store.close()
    return report
