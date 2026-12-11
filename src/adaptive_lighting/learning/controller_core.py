"""A vezérlő magja, MQTT nélkül.

Folyamat:
    telemetria -> RoomFusion -> EventStream -> SequenceModel
              -> Predictor -> LightingPolicy
              + FeedbackTracker

A kimenetet (parancsok, feedback, jóslatok) csak visszaadja, a küldés a hívó dolga.

Idő: a telemetria és a tick/gomb ugyanabból az órából jöjjön. A node ritkán küld,
ezért a lejáratokat a tick lépteti.

Előrevilágítás: ha a Predictor elég biztos, a következő szobát felkapcsoljuk.
Alapból azonnal (prelight_ttl_s-ig), prelight_learned_timing mellett a tanult
idő alapján később. Crossingnál mindig azonnal.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..config import AppConfig, RuleConfig
from ..timecontext import classify, resolve_timezone
from .event_stream import EVENT_CROSSING, EventStream, SensorEvent
from .feedback import FeedbackEvent, FeedbackTracker
from .lighting_policy import PolicyParams, RoomLightingConfig, decide, required_level
from .predictor import Predictor
from .room_fusion import (
    EMIT_PRESENCE_ON,
    FusionInput,
    RoomFusion,
    RoomState,
)
from .sequence_model import Context, Prediction, SequenceModel

# Ennél nagyobb visszaugrás az időben = a node újraindult, nem sorrendcsere.
CLOCK_RESET_MS = 10_000
# Ilyen gyakran takarítjuk a modellt.
PRUNE_INTERVAL_MS = 6 * 3600 * 1000
# Kiürülés után eddig számít ez a szoba a mozgás kiindulópontjának.
ANCHOR_WINDOW_MS = 90_000


@dataclass(frozen=True, slots=True)
class LightCommand:
    """Lámpaparancs egy szobára."""

    room_id: str
    level: int
    reason: str


@dataclass(frozen=True, slots=True)
class TelemetryInput:
    """Validált telemetria."""

    room_id: str
    pir: bool
    radar_presence: bool
    illuminance_lux: float
    timestamp_ms: int
    crossings: tuple[tuple[str, int], ...] = ()  # (side, ts_ms)


@dataclass(frozen=True, slots=True)
class PredictionRecord:
    """Egy jóslat a naplóhoz."""

    timestamp_ms: int
    current_room: str
    predicted_room: str
    probability: float
    sample_count: int
    acted: bool  # lett-e belőle előrevilágítás
    trigger: str = "entry"  # "entry" vagy "crossing"


@dataclass(slots=True)
class _ScheduledPrelight:
    start_ms: int
    end_ms: int
    origin_room: str
    chain: tuple[str, ...]
    context: Context


@dataclass(slots=True)
class _RoomRuntime:
    fusion: RoomFusion
    base_off_delay_ms: float
    state: RoomState = RoomState.EMPTY
    # Utoljára kiküldött szint, -1 = még nem tudjuk. Így indulás után az első
    # döntés mindenképp kimegy.
    commanded_level: int = -1
    prelight_until_ms: int | None = None  # eddig él az előrevilágítás
    prelight_by_rule: bool = False  # kézi szabály kapcsolta-e
    scheduled: _ScheduledPrelight | None = None
    manual_override_off: bool = False  # bent van, de lekapcsolta
    manual_on_until_ms: int | None = None  # üres, de felkapcsolta
    last_telemetry_ms: int = -1
    last_lux: float | None = None  # utolsó mért lux
    lux_at_level: int = 0  # lámpa szintje a méréskor
    off_delay_ms: float = 0.0  # dinamikus türelmi idő
    vacated_at_ms: int | None = None  # mikor ürült ki
    # Kiürülés után átment-e valaki egy szomszéd szobába (akkor a visszajövetel
    # valódi visszatérés).
    departed: bool = False
    last_presence_on_ms: int | None = None


class ControllerCore:
    def __init__(self, config: AppConfig) -> None:
        self._config = config
        c = config.controller
        self._rooms = config.room_by_id
        self._neighbors: Mapping[str, Sequence[str]] = {
            room.id: room.neighbors for room in config.rooms
        }
        self._dayparts = config.dayparts
        self._tz = resolve_timezone(c.timezone)
        self._ctx_minute: int | None = None
        self._ctx_value = Context(daypart="", daytype="")
        self._rules: tuple[RuleConfig, ...] = config.rules
        self._level_caps = dict(c.level_caps)

        self._model = SequenceModel(
            half_life_ms=c.half_life_ms,
            max_pattern_len=c.max_pattern_len,
            specific_trust_k=c.specific_trust_k,
            weight_min=c.weight_min,
            room_half_life_ms={
                room.id: room.half_life_ms
                for room in config.rooms
                if room.half_life_ms is not None
            },
        )
        self._predictor = Predictor(
            self._model,
            self._neighbors,
            confidence_threshold=c.confidence_threshold,
            min_effective_mass=1.0,
            return_bonus_s=c.return_bonus,
            return_lookahead=c.max_pattern_len,
            return_min_probability=c.confidence_threshold,
            backoff_min_mass=c.backoff_min_mass,
        )
        self._feedback = FeedbackTracker(self._model, feedback_decay=c.feedback_decay)
        self._events = EventStream(
            self._neighbors,
            chain_gap_max_ms=c.chain_gap_max_ms,
            observe=self._on_chain_step,
            travel_lookup=self._travel_lookup,
            anchor_lookup=self._anchor_lookup,
        )
        self._policy = PolicyParams(
            lux_deadband=c.lux_deadband, brightness_gain=c.brightness_gain
        )
        confirm_ms = c.confirmation_window_s * 1000.0
        self._runtime: dict[str, _RoomRuntime] = {
            room.id: _RoomRuntime(
                fusion=RoomFusion(confirmation_window_ms=confirm_ms),
                base_off_delay_ms=room.off_delay_s * 1000.0,
                off_delay_ms=room.off_delay_s * 1000.0,
            )
            for room in config.rooms
        }
        self._prelight_ttl_ms = int(c.prelight_ttl_s * 1000)
        self._learned_timing = c.prelight_learned_timing
        self._prelight_lead_ms = c.prelight_lead_s * 1000.0
        self._prelight_max_ms = c.prelight_max_s * 1000.0
        self._entry_window_ms = c.entry_feedback_window_s * 1000.0
        self._manual_on_hold_ms = int(c.manual_on_hold_s * 1000)
        self._now_ms = 0
        self._last_prune_ms: int | None = None
        self._predictions: list[PredictionRecord] = []

    # -- EventStream segédek --

    def _travel_lookup(self, from_room: str, to_room: str) -> float | None:
        # Tanult átmeneti idő from->to, ha van.
        stats = self._model.travel_stats(
            [f"{from_room}:{EMIT_PRESENCE_ON}"],
            to_room,
            self._ctx(self._now_ms),
            now_ms=self._now_ms,
        )
        return stats[0] if stats else None

    def _anchor_lookup(self, event: SensorEvent) -> str | None:
        """Honnan indult a mozgás, amikor új lánc kezdődik?

        - crossing foglalt/ürülő szobában: maga a szoba
        - belépés: az utoljára kiürült szomszéd, ha nincs, a még foglalt szomszéd
        """
        if event.kind == EVENT_CROSSING:
            rt = self._runtime.get(event.room)
            if rt is not None and rt.state in (
                RoomState.OCCUPIED,
                RoomState.VACANCY_PENDING,
            ):
                return f"{event.room}:{EMIT_PRESENCE_ON}"
            return None
        if event.kind != EMIT_PRESENCE_ON:
            return None
        best: tuple[int, int, str] | None = None
        for neighbor in self._neighbors.get(event.room, ()):
            rt = self._runtime.get(neighbor)
            if rt is None:
                continue
            candidate: tuple[int, int, str] | None = None
            if rt.vacated_at_ms is not None and (
                rt.state is RoomState.VACANCY_PENDING
                or (
                    rt.state is RoomState.EMPTY
                    and event.timestamp_ms - rt.vacated_at_ms <= ANCHOR_WINDOW_MS
                )
            ):
                candidate = (2, rt.vacated_at_ms, neighbor)
            elif rt.state is RoomState.OCCUPIED and rt.last_presence_on_ms is not None:
                candidate = (1, rt.last_presence_on_ms, neighbor)
            if candidate is not None and (best is None or candidate > best):
                best = candidate
        return f"{best[2]}:{EMIT_PRESENCE_ON}" if best else None

    def _on_chain_step(
        self,
        tokens: Sequence[str],
        next_room: str,
        context: Context,
        now_ms: int,
        travel_ms: float | None,
    ) -> None:
        """Lánc új szobába lépett: tanulás + a régi szoba türelmi ideje.

        Most már tudjuk, merre ment, így a Predictor meg tudja becsülni,
        visszajön-e.
        """
        self._model.observe_chain(tokens, next_room, context, now_ms, travel_ms)
        if not tokens:
            return
        vacated = tokens[-1].split(":", 1)[0]
        rt = self._runtime.get(vacated)
        if rt is None or vacated == next_room:
            return
        if rt.state not in (RoomState.OCCUPIED, RoomState.VACANCY_PENDING):
            return
        rt.departed = True
        bonus_s = self._predictor.dynamic_off_delay_s(
            0.0, tokens, vacated, next_room, context, now_ms
        )
        rt.off_delay_ms = rt.base_off_delay_ms + bonus_s * 1000.0

    def _ctx(self, timestamp_ms: int) -> Context:
        # Napszak-határok percre esnek, elég percenként számolni.
        minute = timestamp_ms // 60_000
        if minute != self._ctx_minute:
            tc = classify(minute * 60_000, self._dayparts, tz=self._tz)
            self._ctx_minute = minute
            self._ctx_value = Context(daypart=tc.daypart, daytype=tc.daytype)
        return self._ctx_value

    # -- telemetria feldolgozása --

    def process_telemetry(
        self, data: TelemetryInput
    ) -> tuple[list[LightCommand], list[FeedbackEvent]]:
        rt = self._runtime.get(data.room_id)
        if rt is None:
            return [], []  # ismeretlen szoba
        if (
            data.timestamp_ms <= rt.last_telemetry_ms
            and rt.last_telemetry_ms - data.timestamp_ms < CLOCK_RESET_MS
        ):
            return [], []  # régi üzenet (nagy visszaugrás = óra reset)
        rt.last_telemetry_ms = data.timestamp_ms
        self._now_ms = max(self._now_ms, data.timestamp_ms)
        rt.last_lux = data.illuminance_lux
        rt.lux_at_level = max(0, rt.commanded_level)
        ctx = self._ctx(data.timestamp_ms)

        commands: list[LightCommand] = []
        feedback: list[FeedbackEvent] = []

        # 1) fúzió
        result = rt.fusion.process(
            FusionInput(
                pir=data.pir,
                radar_presence=data.radar_presence,
                timestamp_ms=data.timestamp_ms,
            ),
            off_delay_ms=rt.off_delay_ms,
        )
        prev_state = rt.state
        returned = (
            prev_state is RoomState.VACANCY_PENDING
            and result.state is RoomState.OCCUPIED
            and rt.departed
        )
        self._on_state_change(data.room_id, rt, result.state, data.timestamp_ms)
        emitted = list(result.emitted)
        if returned:
            # Türelmi időn belül visszajött egy szomszéd szobából: a fúziónak végig
            # foglalt volt, de a láncnak ez belépés.
            emitted.append(EMIT_PRESENCE_ON)

        # 2) események az EventStreambe
        for kind in emitted:
            rt.last_presence_on_ms = data.timestamp_ms
            self._events.process(
                SensorEvent(room=data.room_id, kind=kind, timestamp_ms=data.timestamp_ms),
                ctx,
            )
        # crossingok is
        for side, ts in data.crossings:
            self._events.process(
                SensorEvent(room=data.room_id, kind=EVENT_CROSSING, timestamp_ms=ts, side=side),
                ctx,
            )

        # 3) előrevilágítás a következő szobára
        if EMIT_PRESENCE_ON in emitted or data.crossings:
            sides = tuple(side for side, _ in data.crossings)
            p_cmds, p_fb = self._maybe_prelight(
                data.room_id, ctx, data.timestamp_ms, crossing_sides=sides
            )
            commands += p_cmds
            feedback += p_fb

        # 4) a jelenlegi szoba lámpája
        commands += self._apply_policy(data.room_id, rt, data.timestamp_ms)
        return commands, feedback

    def _on_state_change(
        self, room_id: str, rt: _RoomRuntime, new_state: RoomState, now_ms: int
    ) -> None:
        prev = rt.state
        rt.state = new_state
        if prev is new_state:
            return
        if new_state is not RoomState.VACANCY_PENDING:
            rt.departed = False
        if new_state is RoomState.OCCUPIED:
            # Belépés: a reaktív rész kapcsol.
            rt.off_delay_ms = rt.base_off_delay_ms
            rt.manual_on_until_ms = None
            rt.prelight_until_ms = None
            rt.prelight_by_rule = False
            rt.scheduled = None
            rt.vacated_at_ms = None
            if prev is not RoomState.VACANCY_PENDING:
                # Belépett az előrevilágított szobába, hogy jó volt-e, az ablak végén derül ki.
                self._feedback.entry_detected(room_id, now_ms)
        elif new_state is RoomState.VACANCY_PENDING:
            rt.vacated_at_ms = now_ms
        elif new_state is RoomState.EMPTY:
            rt.manual_override_off = False
            rt.off_delay_ms = rt.base_off_delay_ms

    def _decide(self, room_id: str, rt: _RoomRuntime, now_ms: int) -> tuple[int, str]:
        """A szoba célfényereje (LightingPolicy + kézi felülbírálások)."""
        if rt.manual_override_off:
            # Bent van, de lekapcsolta: sötét marad.
            return 0, "manual_override_off"
        if (
            rt.manual_on_until_ms is not None
            and now_ms < rt.manual_on_until_ms
            and rt.state is not RoomState.OCCUPIED
        ):
            # Üres szobában kézzel felkapcsolva: égve marad, amíg le nem jár.
            return max(0, rt.commanded_level), "manual_on_hold"
        room_cfg = self._rooms[room_id]
        room_light = RoomLightingConfig(
            desired_lux=room_cfg.desired_lux, led_max_lux=room_cfg.led_max_lux
        )
        lux = rt.last_lux if rt.last_lux is not None else room_cfg.ambient_lux
        # Az élő előrevilágítás mindig nyer, ha a szoba nem foglalt (pl. ürülőben
        # se kapcsoljon le előtte).
        if self._prelight_active(rt, now_ms) and rt.state is not RoomState.OCCUPIED:
            decision = decide(
                RoomState.EMPTY,
                room_light,
                self._policy,
                illuminance_lux=lux,
                current_level=max(0, rt.commanded_level),
                manual_rule_active=rt.prelight_by_rule,
                prediction_active=not rt.prelight_by_rule,
            )
            level = self._cap(decision.level, now_ms)
            return level, f"prelight_hold_{decision.reason}"
        decision = decide(
            rt.state,
            room_light,
            self._policy,
            illuminance_lux=lux,
            current_level=max(0, rt.commanded_level),
            manual_rule_active=False,
            prediction_active=False,
        )
        level = decision.level
        if rt.state is RoomState.OCCUPIED:
            level = self._cap(level, now_ms)
        return level, decision.reason

    def _apply_policy(self, room_id: str, rt: _RoomRuntime, now_ms: int) -> list[LightCommand]:
        level, reason = self._decide(room_id, rt, now_ms)
        return self._emit(rt, room_id, level, reason)

    def _cap(self, level: int, now_ms: int) -> int:
        if not self._level_caps:
            return level
        cap = self._level_caps.get(self._ctx(now_ms).daypart)
        return level if cap is None else min(level, cap)

    def _estimated_ambient(self, room_id: str, rt: _RoomRuntime) -> float:
        """Külső fény a legutóbbi mérésből, a LED részét levonva. Ha nincs mérés,
        a configból.
        """
        room_cfg = self._rooms[room_id]
        if rt.last_lux is None:
            return room_cfg.ambient_lux
        return max(0.0, rt.last_lux - rt.lux_at_level / 100.0 * room_cfg.led_max_lux)

    # -- előrevilágítás --

    def _matching_rule(
        self, origin_room: str, ctx: Context, crossing_sides: tuple[str, ...]
    ) -> RuleConfig | None:
        """Az első illeszkedő kézi szabály. entry_side nélkül belépésre fut,
        azzal az adott oldali crossingra. Napszak/naptípus szűkíthet.
        """
        for rule in self._rules:
            if rule.origin != origin_room:
                continue
            if rule.entry_side is not None and rule.entry_side not in crossing_sides:
                continue
            if rule.entry_side is None and crossing_sides:
                continue
            if rule.daypart is not None and rule.daypart != ctx.daypart:
                continue
            if rule.daytype is not None and rule.daytype != ctx.daytype:
                continue
            return rule
        return None

    def _maybe_prelight(
        self,
        origin_room: str,
        ctx: Context,
        now_ms: int,
        *,
        crossing_sides: tuple[str, ...] = (),
    ) -> tuple[list[LightCommand], list[FeedbackEvent]]:
        # 1) kézi szabály, ez az első, adat nélkül is megy
        rule = self._matching_rule(origin_room, ctx, crossing_sides)
        if rule is not None:
            target_rt = self._runtime.get(rule.target)
            if target_rt is None or target_rt.state is RoomState.OCCUPIED:
                return [], []
            target_rt.prelight_until_ms = now_ms + self._prelight_ttl_ms
            target_rt.prelight_by_rule = True
            target_rt.scheduled = None
            level = self._prelight_level(rule.target, target_rt, now_ms)
            return self._emit(target_rt, rule.target, level, "rule_prelight"), []

        # 2) tanult jóslat
        chain = self._active_chain_tokens(origin_room)
        if not chain:
            return [], []
        pred = self._predictor.predict_next(chain, origin_room, ctx, now_ms)
        self._log_prediction(
            chain, origin_room, ctx, now_ms, pred,
            trigger="crossing" if crossing_sides else "entry",
        )
        if pred is None:
            return [], []
        target = pred.next_room
        target_rt = self._runtime.get(target)
        # Foglalt szobában nincs mit előrevilágítani.
        if target_rt is None or target_rt.state is RoomState.OCCUPIED:
            return [], []

        start_ms, end_ms = self._prelight_window(chain, target, ctx, now_ms, crossing_sides)
        if start_ms > now_ms:
            # Még messze van az érkezés, később kapcsolunk (tick).
            target_rt.scheduled = _ScheduledPrelight(
                start_ms=start_ms,
                end_ms=end_ms,
                origin_room=origin_room,
                chain=tuple(chain),
                context=ctx,
            )
            return [], []
        return self._activate_prelight(target, target_rt, chain, ctx, now_ms, end_ms)

    def _prelight_window(
        self,
        chain: Sequence[str],
        target: str,
        ctx: Context,
        now_ms: int,
        crossing_sides: tuple[str, ...],
    ) -> tuple[int, int]:
        """Előrevilágítás ablaka [kezdet, vég]. Crossingnál vagy tanult idő nélkül
        azonnal, prelight_ttl_s hosszan. Különben a tanult idő (átlag ± szórás)
        alapján, prelight_lead_s-sel előbb.
        """
        default = (now_ms, now_ms + self._prelight_ttl_ms)
        if not self._learned_timing or crossing_sides:
            return default
        stats = self._model.travel_stats(chain, target, ctx, now_ms)
        if stats is None:
            return default
        mean_ms, std_ms = stats
        earliest = now_ms + mean_ms - std_ms - self._prelight_lead_ms
        latest = now_ms + mean_ms + std_ms
        start = max(now_ms, int(earliest))
        end = max(start + self._prelight_ttl_ms, int(latest))
        end = min(end, start + int(self._prelight_max_ms))
        return start, end

    def _activate_prelight(
        self,
        target: str,
        target_rt: _RoomRuntime,
        chain: Sequence[str],
        ctx: Context,
        now_ms: int,
        end_ms: int,
    ) -> tuple[list[LightCommand], list[FeedbackEvent]]:
        target_rt.prelight_until_ms = end_ms
        target_rt.prelight_by_rule = False
        target_rt.scheduled = None
        feedback: list[FeedbackEvent] = []
        previous = self._feedback.prelight_issued(target, chain, target, ctx, now_ms)
        if previous is not None:
            feedback.append(previous)
        level = self._prelight_level(target, target_rt, now_ms)
        return self._emit(target_rt, target, level, f"predicted_{_reason(level)}"), feedback

    def _prelight_level(self, target: str, target_rt: _RoomRuntime, now_ms: int) -> int:
        """Célfényerő előrevilágításhoz a legutóbb mért külső fényből. Ha már ég,
        nem csökkentjük.
        """
        room_cfg = self._rooms[target]
        level = required_level(
            RoomLightingConfig(
                desired_lux=room_cfg.desired_lux, led_max_lux=room_cfg.led_max_lux
            ),
            self._estimated_ambient(target, target_rt),
        )
        if abs(
            self._estimated_ambient(target, target_rt) - room_cfg.desired_lux
        ) <= self._policy.lux_deadband:
            level = 0  # elég világos van
        level = max(level, target_rt.commanded_level, 0)
        return self._cap(level, now_ms)

    def _log_prediction(
        self,
        chain: Sequence[str],
        origin_room: str,
        ctx: Context,
        now_ms: int,
        pred: Prediction | None,
        trigger: str = "entry",
    ) -> None:
        raw = pred
        if raw is None:
            raw = self._model.predict(
                chain, list(self._neighbors.get(origin_room, ())), ctx, now_ms
            )
        if raw is None:
            return
        self._predictions.append(
            PredictionRecord(
                timestamp_ms=now_ms,
                current_room=origin_room,
                predicted_room=raw.next_room,
                probability=round(raw.probability, 4),
                sample_count=round(raw.effective_mass),
                acted=pred is not None,
                trigger=trigger,
            )
        )

    def drain_predictions(self) -> list[PredictionRecord]:
        """Új jóslatok az utolsó lekérés óta."""
        out, self._predictions = self._predictions, []
        return out

    # -- tick (kb. másodpercenként) --

    def tick(self, now_ms: int) -> tuple[list[LightCommand], list[FeedbackEvent]]:
        """Időalapú dolgok: fúziós lejáratok, előrevilágítások, feedback ablak, kézi tartás."""
        self._now_ms = max(self._now_ms, now_ms)
        commands: list[LightCommand] = []
        feedback: list[FeedbackEvent] = []
        for room_id, rt in self._runtime.items():
            changed = False
            # 1) fúzió lejáratai
            before = rt.state
            new_state = rt.fusion.advance(now_ms, rt.off_delay_ms)
            if new_state is not before:
                self._on_state_change(room_id, rt, new_state, now_ms)
                changed = True

            # 2) késleltetett előrevilágítás indítása
            sched = rt.scheduled
            if sched is not None and now_ms >= sched.start_ms:
                rt.scheduled = None
                still_there = (
                    tuple(self._active_chain_tokens(sched.origin_room)) == sched.chain
                )
                if still_there and rt.state is not RoomState.OCCUPIED and now_ms < sched.end_ms:
                    cmds, fb = self._activate_prelight(
                        room_id, rt, sched.chain, sched.context, now_ms, sched.end_ms
                    )
                    commands += cmds
                    feedback += fb

            # 3) lejárt előrevilágítás
            if rt.prelight_until_ms is not None and now_ms >= rt.prelight_until_ms:
                rt.prelight_until_ms = None
                by_rule = rt.prelight_by_rule
                rt.prelight_by_rule = False
                if rt.state is not RoomState.OCCUPIED and not by_rule:
                    event = self._feedback.prelight_resolved(room_id, now_ms)
                    if event is not None:
                        feedback.append(event)
                changed = True

            # 4) letelt az ablak lekapcsolás nélkül -> pozitív
            entered = self._feedback.entered_since(room_id)
            if entered is not None and now_ms - entered >= self._entry_window_ms:
                event = self._feedback.prelight_resolved(room_id, now_ms)
                if event is not None:
                    feedback.append(event)

            # 5) kézi felkapcsolás lejárt
            if rt.manual_on_until_ms is not None and now_ms >= rt.manual_on_until_ms:
                rt.manual_on_until_ms = None
                changed = True

            if changed:
                level, reason = self._decide(room_id, rt, now_ms)
                if level == 0 and rt.commanded_level > 0 and reason == "off":
                    reason = "expired_off"
                commands += self._emit(rt, room_id, level, reason)

        if self._last_prune_ms is None:
            self._last_prune_ms = now_ms
        elif now_ms - self._last_prune_ms >= PRUNE_INTERVAL_MS:
            self._model.prune(now_ms)
            self._last_prune_ms = now_ms
        return commands, feedback

    # -- gomb --

    def button_pressed(
        self, room_id: str, now_ms: int
    ) -> tuple[list[LightCommand], FeedbackEvent | None]:
        """Gombnyomás, a jelentése a szoba állapotától függ:

        - foglalt + ég: lekapcsolás, ha előrevilágítás volt és még az ablakban
          vagyunk, negatív
        - foglalt + sötét: visszakapcsolás
        - üres + előrevilágítva: negatív
        - üres + ég: lekapcsolás
        - üres + sötét: felkapcsolás, és ha jön ide lánc, pozitív
        """
        rt = self._runtime.get(room_id)
        if rt is None:
            return [], None
        self._now_ms = max(self._now_ms, now_ms)
        ctx = self._ctx(now_ms)

        if rt.state is RoomState.OCCUPIED:
            if rt.commanded_level > 0 and not rt.manual_override_off:
                rt.manual_override_off = True
                event = None
                entered = self._feedback.entered_since(room_id)
                if entered is not None and now_ms - entered < self._entry_window_ms:
                    event = self._feedback.manual_off(room_id, now_ms)
                return self._emit(rt, room_id, 0, "manual_override_off"), event
            # vissza
            rt.manual_override_off = False
            room_cfg = self._rooms[room_id]
            level = required_level(
                RoomLightingConfig(
                    desired_lux=room_cfg.desired_lux, led_max_lux=room_cfg.led_max_lux
                ),
                self._estimated_ambient(room_id, rt),
            )
            return self._emit(rt, room_id, max(level, 1), "manual_on"), None

        # üres szoba
        if self._feedback.has_pending(room_id) and self._feedback.entered_since(room_id) is None:
            # előrevilágítás lekapcsolva -> negatív
            event = self._feedback.manual_off(room_id, now_ms)
            rt.prelight_until_ms = None
            rt.scheduled = None
            return self._emit(rt, room_id, 0, "manual_off_prelight"), event
        if rt.commanded_level > 0:
            # sima lekapcsolás
            rt.manual_on_until_ms = None
            rt.prelight_until_ms = None
            return self._emit(rt, room_id, 0, "manual_off"), None
        # felkapcsolás, pozitív ha jön ide lánc
        rt.scheduled = None
        rt.manual_on_until_ms = now_ms + self._manual_on_hold_ms
        chain = self._events.latest_chain_tokens_toward(room_id)
        event = self._feedback.manual_on_unpredicted(room_id, chain, ctx, now_ms)
        return self._emit(rt, room_id, 100, "manual_on"), event

    # -- segédek --

    def _emit(
        self, rt: _RoomRuntime, room_id: str, level: int, reason: str
    ) -> list[LightCommand]:
        if rt.commanded_level == level:
            return []
        rt.commanded_level = level
        return [LightCommand(room_id=room_id, level=level, reason=reason)]

    def _prelight_active(self, rt: _RoomRuntime, now_ms: int) -> bool:
        return rt.prelight_until_ms is not None and now_ms < rt.prelight_until_ms

    def _active_chain_tokens(self, room_id: str) -> list[str]:
        """A szoba legfrissebb nyitott láncának tokenjei."""
        return self._events.latest_chain_tokens(room_id)

    # dashboardnak/naplónak
    def room_state(self, room_id: str) -> RoomState:
        return self._runtime[room_id].state

    def commanded_level(self, room_id: str) -> int:
        return max(0, self._runtime[room_id].commanded_level)

    def off_delay_s(self, room_id: str) -> float:
        """Aktuális türelmi idő (s)."""
        return self._runtime[room_id].off_delay_ms / 1000.0

    # -- mentés/betöltés --

    def export_model(self):
        """A modell élei mentéshez."""
        return self._model.export_edges()

    def import_model(self, records) -> None:
        """Modell betöltése induláskor."""
        self._model.import_edges(records)

    def prune_model(self, now_ms: int) -> int:
        """Elfelejtett élek törlése."""
        return self._model.prune(now_ms)

    @property
    def model(self) -> SequenceModel:
        return self._model

    @property
    def model_dirty(self) -> bool:
        """Változott-e a modell az utolsó mentés óta."""
        return self._model.dirty

    def mark_model_saved(self) -> None:
        self._model.mark_clean()


def _reason(level: int) -> str:
    return "lux_control" if level > 0 else "lux_deadband"
