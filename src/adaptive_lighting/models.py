"""Közös adatmodellek."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any


class ValidationError(ValueError):
    """Hibás bejövő üzenet."""


# A RoomState a learning.room_fusion-ben van.


SUPPORTED_SCHEMA_VERSIONS = (1, 2)
MAX_CROSSINGS = 16


@dataclass(frozen=True, slots=True)
class Crossing:
    """Egy ToF crossing esemény."""

    side: str
    ts_ms: int


@dataclass(frozen=True, slots=True)
class Telemetry:
    schema_version: int
    timestamp_ms: int
    node_id: str
    pir: bool
    radar_presence: bool
    radar_motion: float
    illuminance_lux: float
    light_level: int
    source: str
    crossings: tuple[Crossing, ...] = ()

    @classmethod
    def from_payload(cls, payload: bytes | str) -> Telemetry:
        try:
            raw = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValidationError("Az MQTT payload nem érvényes JSON.") from exc

        if not isinstance(raw, dict):
            raise ValidationError("Az MQTT payload gyökéreleme csak objektum lehet.")

        try:
            schema_version = _integer(raw, "schema_version")
            timestamp_ms = _integer(raw, "timestamp_ms")
            crossings = _parse_crossings(raw.get("crossings"), timestamp_ms)
            telemetry = cls(
                schema_version=schema_version,
                timestamp_ms=timestamp_ms,
                node_id=_short_string(raw, "node_id", 64),
                pir=_boolean(raw, "pir"),
                radar_presence=_boolean(raw, "radar_presence"),
                radar_motion=_finite_number(raw, "radar_motion"),
                illuminance_lux=_finite_number(raw, "illuminance_lux"),
                light_level=_integer(raw, "light_level"),
                source=_short_string(raw, "source", 32),
                crossings=crossings,
            )
        except KeyError as exc:
            raise ValidationError(f"Hiányzó mező: {exc.args[0]}") from exc

        if telemetry.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValidationError(f"Nem támogatott séma: {telemetry.schema_version}")
        if telemetry.timestamp_ms < 0:
            raise ValidationError("A timestamp_ms nem lehet negatív.")
        if not 0 <= telemetry.radar_motion <= 100:
            raise ValidationError("A radar_motion tartománya 0..100.")
        if not 0 <= telemetry.illuminance_lux <= 200_000:
            raise ValidationError("Az illuminance_lux kívül esik a megengedett tartományon.")
        if not 0 <= telemetry.light_level <= 100:
            raise ValidationError("A light_level tartománya 0..100.")
        return telemetry

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "timestamp_ms": self.timestamp_ms,
            "node_id": self.node_id,
            "pir": self.pir,
            "radar_presence": self.radar_presence,
            "radar_motion": round(self.radar_motion, 2),
            "illuminance_lux": round(self.illuminance_lux, 2),
            "light_level": self.light_level,
            "source": self.source,
        }
        if self.crossings:
            payload["crossings"] = [
                {"side": crossing.side, "ts_ms": crossing.ts_ms}
                for crossing in self.crossings
            ]
        return payload


def _parse_crossings(value: Any, telemetry_ts_ms: int) -> tuple[Crossing, ...]:
    """crossings ellenőrzése. Ha nincs vagy None, üres (v1 séma)."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValidationError("A crossings mezőnek listának kell lennie.")
    if len(value) > MAX_CROSSINGS:
        raise ValidationError(f"Túl sok crossing esemény (max {MAX_CROSSINGS}).")
    crossings: list[Crossing] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValidationError("Minden crossing elem objektum legyen.")
        try:
            side = _short_string(item, "side", 32)
            ts_ms = _integer(item, "ts_ms")
        except KeyError as exc:
            raise ValidationError(f"Hiányzó crossing mező: {exc.args[0]}") from exc
        if ts_ms < 0:
            raise ValidationError("A crossing ts_ms nem lehet negatív.")
        crossings.append(Crossing(side=side, ts_ms=ts_ms))
    return tuple(crossings)


def _integer(raw: dict[str, Any], key: str) -> int:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"A(z) {key} mezőnek egész számnak kell lennie.")
    return value


def _boolean(raw: dict[str, Any], key: str) -> bool:
    value = raw[key]
    if not isinstance(value, bool):
        raise ValidationError(f"A(z) {key} mezőnek logikai értéknek kell lennie.")
    return value


def _finite_number(raw: dict[str, Any], key: str) -> float:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"A(z) {key} mezőnek számnak kell lennie.")
    result = float(value)
    if not math.isfinite(result):
        raise ValidationError(f"A(z) {key} mezőnek véges számnak kell lennie.")
    return result


def _short_string(raw: dict[str, Any], key: str, max_length: int) -> str:
    value = raw[key]
    if not isinstance(value, str) or not value or len(value) > max_length:
        raise ValidationError(f"A(z) {key} mező érvénytelen szöveg.")
    return value
