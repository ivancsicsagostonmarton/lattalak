"""Szimulátor: MQTT réteg a SimEngine körül.

A szobákat a vezérlő configjából veszi, a lakók rutinjait a SimProfile-ból.
Telemetriát, crossingot és ground truth-t küld, és figyeli a light/set
parancsokat, hogy a lux stimmeljen.

Csak teszteléshez/tanításhoz.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from .config import AppConfig
from .mqtt_client import MqttClient
from .sim_config import OUTSIDE, SimProfile
from .sim_engine import SimEngine
from .trainer import PRELIGHT_REASON_PREFIXES

LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class SimulatedLight:
    """Szimulált lámpa lágy átmenettel."""

    current_level: float = 0.0
    target_level: int = 0
    transition_remaining_s: float = 0.0

    def set_target(self, level: int, transition_ms: int) -> None:
        self.target_level = level
        self.transition_remaining_s = max(transition_ms / 1000.0, 0.001)

    def advance(self, elapsed_s: float) -> None:
        if self.current_level == self.target_level:
            self.transition_remaining_s = 0.0
            return
        if elapsed_s >= self.transition_remaining_s:
            self.current_level = float(self.target_level)
            self.transition_remaining_s = 0.0
            return
        ratio = elapsed_s / self.transition_remaining_s
        self.current_level += (self.target_level - self.current_level) * ratio
        self.transition_remaining_s -= elapsed_s


class SensorSimulator:
    def __init__(
        self,
        config: AppConfig,
        profile: SimProfile,
        *,
        time_scale: float,
        sim_start_ms: int | None = None,
        duration_s: float | None = None,
    ) -> None:
        if time_scale <= 0:
            raise ValueError("Az időskála legyen pozitív.")
        self._config = config
        self._profile = profile
        self._time_scale = time_scale
        self._tick_s = profile.tick_s
        # Futás hossza: duration_s, ha meg van adva, különben a profil napjai.
        self._duration_s = duration_s if duration_s is not None else profile.days * 86_400.0
        self._mqtt = MqttClient(config.mqtt, client_id="adaptive-lighting-simulator")
        self._lights = {room.id: SimulatedLight() for room in config.rooms}
        # Kezdő idő: --sim-start, ha van (hogy egyezzen a vezérlővel), különben most.
        self._start_ms = sim_start_ms if sim_start_ms is not None else int(time.time() * 1000)
        self._engine = SimEngine(config, profile, self._start_ms)
        self._prev_locations: dict[str, str] = {}
        # utolsó parancs indoka szobánként (látja, ha előrevilágítás miatt ég)
        self._last_reason: dict[str, str] = {}

    def run(self) -> None:
        self._mqtt.subscribe(self._mqtt.topic("rooms/+/light/set"), self._on_light_command)
        self._mqtt.connect()
        LOGGER.info(
            "Teszt-szimuláció indul: %d nap, %.1fx időskála, %d szoba, %d lakó.",
            self._profile.days,
            self._time_scale,
            len(self._config.rooms),
            len(self._profile.occupants),
        )
        elapsed_s = 0.0
        try:
            while elapsed_s <= self._duration_s:
                tick_started = time.monotonic()
                timestamp_ms = self._start_ms + round(elapsed_s * 1000)
                self._tick(timestamp_ms)
                elapsed_s += self._tick_s
                sleep_s = self._tick_s / self._time_scale
                spent = time.monotonic() - tick_started
                time.sleep(max(0.0, sleep_s - spent))
        except KeyboardInterrupt:
            LOGGER.info("A szimulációt a felhasználó megszakította.")
        finally:
            self._mqtt.close()
        LOGGER.info("A szimuláció befejeződött.")

    def _tick(self, timestamp_ms: int) -> None:
        for light in self._lights.values():
            light.advance(self._tick_s)

        # 1) lakók helye és crossingok
        step = self._engine.step(timestamp_ms, [o.id for o in self._profile.occupants])
        locations = step.locations
        for occ_id, current in locations.items():
            prev = self._prev_locations.get(occ_id, OUTSIDE)
            if prev != current:
                # szobaváltás naplózása
                LOGGER.info(
                    "🚶 %-8s %s → %s",
                    occ_id,
                    self._room_label(prev),
                    self._room_label(current),
                )
        self._prev_locations = dict(locations)

        # 2) gombnyomások
        levels = {rid: round(light.current_level) for rid, light in self._lights.items()}
        prelit = {
            rid
            for rid, reason in self._last_reason.items()
            if reason.startswith(PRELIGHT_REASON_PREFIXES) and levels.get(rid, 0) > 0
        }
        for room_id in self._engine.button_presses(timestamp_ms, locations, levels, prelit):
            LOGGER.info("👆 gombnyomás: %s", self._room_label(room_id))
            self._mqtt.publish_json(
                self._mqtt.topic(f"rooms/{room_id}/button"), {"schema_version": 1}
            )

        # 3) ground truth
        self._mqtt.publish_json(
            self._mqtt.topic("simulation/ground-truth"),
            {
                "schema_version": 1,
                "timestamp_ms": timestamp_ms,
                "occupants": locations,
            },
        )

        # 4) telemetria szobánként
        for room in self._config.rooms:
            level = round(self._lights[room.id].current_level)
            telemetry = self._engine.room_telemetry(
                room.id,
                occupant_count=step.occupant_count.get(room.id, 0),
                light_level=level,
                crossings=tuple(step.crossings_by_room.get(room.id, ())),
                dwell_s=step.dwell_s.get(room.id),
                timestamp_ms=timestamp_ms,
                neighbor_occupied=self._engine.neighbor_occupied(room.id, step.occupant_count),
            )
            self._mqtt.publish_json(
                self._mqtt.topic(f"rooms/{room.id}/telemetry"),
                _telemetry_payload(telemetry, timestamp_ms),
            )

    def _on_light_command(self, topic: str, payload: bytes) -> None:
        try:
            raw: Any = json.loads(payload)
            room_id = raw["room_id"]
            level = raw["level"]
            transition_ms = raw["transition_ms"]
            if (
                not isinstance(room_id, str)
                or isinstance(level, bool)
                or not isinstance(level, int)
                or not 0 <= level <= 100
                or isinstance(transition_ms, bool)
                or not isinstance(transition_ms, int)
                or not 0 <= transition_ms <= 60_000
            ):
                raise ValueError
            if topic != self._mqtt.topic(f"rooms/{room_id}/light/set") or (
                room_id not in self._lights
            ):
                raise ValueError
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            LOGGER.warning("Érvénytelen világítási parancs: %s", topic)
            return
        self._lights[room_id].set_target(level, transition_ms)
        reason = raw.get("reason")
        self._last_reason[room_id] = reason if isinstance(reason, str) else ""
        # kapott parancs naplózása
        LOGGER.info("💡 vezérlő parancs: %-14s → %3d%%", self._room_label(room_id), level)

    def _room_label(self, room_id: str) -> str:
        room = self._config.room_by_id.get(room_id)
        return room.name if room is not None else room_id


def _telemetry_payload(telemetry: Any, timestamp_ms: int) -> dict[str, Any]:
    """Telemetria JSON (v2, crossingokkal)."""
    payload: dict[str, Any] = {
        "schema_version": 2,
        "timestamp_ms": timestamp_ms,
        "node_id": telemetry.room_id,
        "pir": telemetry.pir,
        "radar_presence": telemetry.radar_presence,
        "radar_motion": 0.0,  # OUT módban nem kell
        "illuminance_lux": telemetry.illuminance_lux,
        "light_level": telemetry.light_level,
        "source": "simulator",
    }
    if telemetry.crossings:
        payload["crossings"] = [
            {"side": side, "ts_ms": ts} for side, ts in telemetry.crossings
        ]
    return payload
