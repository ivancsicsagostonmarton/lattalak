"""Vezérlő: MQTT réteg a ControllerCore körül.

Telemetriát és gombnyomást fogad, továbbadja a magnak, kiküldi a
lámpaparancsokat, másodpercenként tick, 5 mp-enként életjel. Naplózás SQLite-ba.

Az üzenetek összerakása külön függvényekben van, hogy MQTT nélkül is
tesztelhető legyen.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from typing import Any

from .config import AppConfig
from .learning.controller_core import ControllerCore, LightCommand, TelemetryInput
from .models import Telemetry, ValidationError
from .mqtt_client import MqttClient
from .simclock import SimClock
from .storage import MeasurementStore

LOGGER = logging.getLogger(__name__)


def telemetry_to_input(
    telemetry: Telemetry, received_at_ms: int | None = None
) -> TelemetryInput:
    """Telemetry -> a mag bemenete. Radar OUT = jelenlét, crossingok (side, ts) párok.

    Ha van received_at_ms, a beérkezés idejét használjuk, a crossingokat ugyanennyivel
    eltoljuk (egymáshoz képest nem változnak). Így nem számít, ha a node órája el van
    csúszva vagy újraindult.
    """
    offset = 0 if received_at_ms is None else received_at_ms - telemetry.timestamp_ms
    crossings = tuple((c.side, c.ts_ms + offset) for c in telemetry.crossings)
    return TelemetryInput(
        room_id=telemetry.node_id,
        pir=telemetry.pir,
        radar_presence=telemetry.radar_presence,
        illuminance_lux=telemetry.illuminance_lux,
        timestamp_ms=telemetry.timestamp_ms + offset,
        crossings=crossings,
    )


def light_command_payload(
    command: LightCommand, timestamp_ms: int, transition_ms: int
) -> dict[str, Any]:
    """Parancs -> light/set JSON (retained)."""
    return {
        "schema_version": 1,
        "timestamp_ms": timestamp_ms,
        "room_id": command.room_id,
        "level": command.level,
        "transition_ms": transition_ms,
        "reason": command.reason,
    }


class LightingController:
    def __init__(self, config: AppConfig, clock: SimClock | None = None) -> None:
        self._config = config
        # Óra: alapból valós idő, demónál/tanításnál a CLI ad egy gyorsított SimClockot.
        self._clock = clock if clock is not None else SimClock()
        self._core = ControllerCore(config)
        self._store = MeasurementStore(config.controller.database_path)
        self._mqtt = MqttClient(config.mqtt, client_id="adaptive-lighting-controller")
        self._transition_ms = config.controller.light_transition_ms
        self._heartbeat_s = config.controller.heartbeat_s
        self._model_save_s = config.controller.model_save_s
        self._lock = threading.RLock()
        # leállításhoz (demónál háttérszálon fut)
        self._stop = threading.Event()
        # Előző állapotok, hogy csak a változást naplózzuk.
        self._last_logged_state: dict[str, str] = {}
        # Node-onként: utolsó node-időbélyeg (sorrendcseréhez) és utolsó magnak adott idő.
        self._last_node_ts: dict[str, int] = {}
        self._last_core_ts: dict[str, int] = {}
        # Induláskor betöltjük a tanult modellt.
        restored = self._store.load_edges()
        if restored:
            self._core.import_model(restored)
            LOGGER.info("Tanult modell visszatöltve: %d él.", len(restored))

    def run(self) -> None:
        self._mqtt.subscribe(self._mqtt.topic("rooms/+/telemetry"), self._on_telemetry)
        self._mqtt.subscribe(self._mqtt.topic("rooms/+/button"), self._on_button)
        self._mqtt.subscribe(self._mqtt.topic("simulation/ground-truth"), self._on_ground_truth)
        self._mqtt.connect()
        self._publish_heartbeat()
        LOGGER.info("A vezérlő fut. Leállítás: Ctrl+C")
        last_heartbeat = time.monotonic()
        last_save = time.monotonic()
        try:
            while not self._stop.is_set():
                time.sleep(1.0)
                now_ms = self._clock.now_ms()
                with self._lock:
                    commands, feedback = self._core.tick(now_ms)
                    self._publish_commands(commands, now_ms)
                    self._log_feedback(feedback, now_ms)
                    for room_id in {c.room_id for c in commands}:
                        self._publish_state(room_id, now_ms)
                if time.monotonic() - last_heartbeat >= self._heartbeat_s:
                    self._publish_heartbeat()
                    last_heartbeat = time.monotonic()
                if time.monotonic() - last_save >= self._model_save_s:
                    self._save_model_if_changed()
                    last_save = time.monotonic()
        except KeyboardInterrupt:
            LOGGER.info("A vezérlő leáll.")
        finally:
            self.close()

    def request_stop(self) -> None:
        """Fő ciklus leállítása."""
        self._stop.set()

    def _save_model_if_changed(self) -> None:
        # Csak ha változott.
        with self._lock:
            self._core.prune_model(self._clock.now_ms())
            if not self._core.model_dirty:
                return
            self._store.save_edges(self._core.export_model())
            self._core.mark_model_saved()

    def _log_predictions(self) -> None:
        for p in self._core.drain_predictions():
            self._store.record_prediction(
                p.timestamp_ms, p.current_room, p.predicted_room, p.probability, p.sample_count
            )

    def _log_feedback(self, feedback: list, now_ms: int) -> None:
        for event in feedback:
            self._store.record_feedback(
                event.timestamp_ms, event.room_id, event.kind, event.detail
            )

    def close(self) -> None:
        # Leálláskor még egy mentés.
        with contextlib.suppress(Exception):
            self._save_model_if_changed()
        # Utolsó életjel, hogy a node-ok tudják, szándékosan álltunk le. MQTT hiba ne
        # akassza meg.
        with contextlib.suppress(Exception):
            self._mqtt.publish_json(
                self._mqtt.topic("controller/status"),
                {"schema_version": 1, "online": False},
                retain=True,
            )
        self._mqtt.close()
        self._store.close()

    # -- MQTT kezelők --

    def _on_telemetry(self, topic: str, payload: bytes) -> None:
        try:
            telemetry = Telemetry.from_payload(payload)
        except ValidationError as exc:
            LOGGER.warning("Érvénytelen telemetria (%s): %s", topic, exc)
            return
        expected = self._mqtt.topic(f"rooms/{telemetry.node_id}/telemetry")
        if topic != expected:
            LOGGER.warning("A node_id és a topic eltér: %s", topic)
            return
        now_ms = self._clock.now_ms()
        room = telemetry.node_id
        with self._lock:
            # Sorrendcsere-szűrés a node órája szerint (kis visszalépés = késő üzenet,
            # nagy = node újraindult).
            last_node = self._last_node_ts.get(room)
            if (
                last_node is not None
                and telemetry.timestamp_ms <= last_node
                and last_node - telemetry.timestamp_ms < 10_000
            ):
                return
            self._last_node_ts[room] = telemetry.timestamp_ms
            # A mag a vezérlő órájával megy, szobánként szigorúan növekvő időkkel.
            core_ts = max(now_ms, self._last_core_ts.get(room, -1) + 1)
            self._last_core_ts[room] = core_ts
            self._store.record_telemetry(telemetry, now_ms)
            commands, feedback = self._core.process_telemetry(
                telemetry_to_input(telemetry, received_at_ms=core_ts)
            )
            self._publish_commands(commands, core_ts)
            self._log_feedback(feedback, core_ts)
            self._log_predictions()
            self._publish_state(room, core_ts)

    def _on_button(self, topic: str, _payload: bytes) -> None:
        # Gombnyomás, a jelentéséről a vezérlő dönt.
        prefix = self._mqtt.topic("rooms/")
        if not topic.startswith(prefix) or not topic.endswith("/button"):
            return
        room_id = topic[len(prefix) : -len("/button")]
        now_ms = self._clock.now_ms()
        with self._lock:
            commands, feedback = self._core.button_pressed(room_id, now_ms)
            self._publish_commands(commands, now_ms)
            if room_id in self._config.room_by_id:
                self._publish_state(room_id, now_ms)
            if feedback is not None:
                self._store.record_feedback(
                    feedback.timestamp_ms, feedback.room_id, feedback.kind, feedback.detail
                )

    def _on_ground_truth(self, _topic: str, payload: bytes) -> None:
        try:
            raw: Any = json.loads(payload)
            timestamp_ms = raw["timestamp_ms"]
            occupants = raw["occupants"]
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or not isinstance(occupants, dict)
                or not all(
                    isinstance(k, str) and isinstance(v, str)
                    for k, v in occupants.items()
                )
            ):
                raise ValueError
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            LOGGER.warning("Érvénytelen ground-truth üzenet.")
            return
        with self._lock:
            self._store.record_ground_truth(timestamp_ms, occupants)

    # -- publikálás --

    def _publish_commands(self, commands: list[LightCommand], timestamp_ms: int) -> None:
        for command in commands:
            payload = light_command_payload(command, timestamp_ms, self._transition_ms)
            self._mqtt.publish_json(
                self._mqtt.topic(f"rooms/{command.room_id}/light/set"),
                payload,
                retain=True,
            )
            self._store.record_light_command(
                timestamp_ms, command.room_id, command.level, command.reason
            )
            # Minden kiküldött parancsot naplózunk.
            LOGGER.info(
                "💡 %-14s → %3d%%  (%s)",
                self._room_label(command.room_id),
                command.level,
                command.reason,
            )

    def _publish_state(self, room_id: str, timestamp_ms: int) -> None:
        state = self._core.room_state(room_id)
        # Minden állapotváltást naplózunk (a rövid motion_detected-et is).
        if self._last_logged_state.get(room_id) != state.value:
            self._last_logged_state[room_id] = state.value
            LOGGER.info("➜  %-14s állapot: %s", self._room_label(room_id), state.value)
        self._mqtt.publish_json(
            self._mqtt.topic(f"rooms/{room_id}/state"),
            {
                "schema_version": 1,
                "timestamp_ms": timestamp_ms,
                "room_id": room_id,
                "occupancy_state": state.value,
            },
            retain=True,
        )

    def _room_label(self, room_id: str) -> str:
        room = self._config.room_by_id.get(room_id)
        return room.name if room is not None else room_id

    def _publish_heartbeat(self) -> None:
        # Amíg ez jön, a node a vezérlőre hallgat.
        self._mqtt.publish_json(
            self._mqtt.topic("controller/status"),
            {"schema_version": 1, "online": True, "timestamp_ms": self._clock.now_ms()},
            retain=True,
        )
