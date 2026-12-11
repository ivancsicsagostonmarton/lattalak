"""LightingPolicy: a szoba végső fényereje.

Sorrend:
  1. OCCUPIED: lux alapján
  2. VACANCY_PENDING: marad a mostani szint
  3. üres + kézi szabály: a szabály szerint
  4. üres + előrevilágítás: lux alapján
  5. különben 0

Mindig a célfényerőt adjuk. Lux: mért fény mínusz a LED része, ebből mennyi
kell a desired_lux-hoz. Holtsáv a vibrálás ellen, simítás.
"""

from __future__ import annotations

from dataclasses import dataclass

from .room_fusion import RoomState


@dataclass(frozen=True, slots=True)
class RoomLightingConfig:
    """Szoba paraméterek a RoomConfigból."""

    desired_lux: float
    led_max_lux: float


@dataclass(frozen=True, slots=True)
class PolicyParams:
    """Globális paraméterek a ControllerConfigból."""

    lux_deadband: float
    brightness_gain: float


@dataclass(frozen=True, slots=True)
class LightDecision:
    level: int
    reason: str


def _lux_target_level(
    room: RoomLightingConfig,
    params: PolicyParams,
    illuminance_lux: float,
    current_level: int,
) -> tuple[int, str]:
    """Célfényerő lux alapján.

    1. mért lux - LED része = külső fény
    2. ebből a kellő LED szint (0..100)
    3. holtsáv: ha közel van, nem változtatunk
    4. ha már ég, brightness_gain-nel lépünk a cél felé; ha nem ég, egyből a célra
    """
    estimated_ambient = max(
        0.0, illuminance_lux - (current_level / 100.0) * room.led_max_lux
    )
    required = max(
        0.0,
        min(100.0, (room.desired_lux - estimated_ambient) / room.led_max_lux * 100.0),
    )
    if abs(illuminance_lux - room.desired_lux) <= params.lux_deadband:
        return current_level, "lux_deadband"
    if current_level <= 0:
        return max(0, min(100, round(required))), "lux_control"
    smoothed = round(current_level + params.brightness_gain * (required - current_level))
    return max(0, min(100, smoothed)), "lux_control"


def required_level(room: RoomLightingConfig, ambient_lux: float) -> int:
    """Kellő LED szint ismert külső fénynél, holtsáv és simítás nélkül
    (előrevilágításhoz).
    """
    need = (room.desired_lux - max(0.0, ambient_lux)) / room.led_max_lux * 100.0
    return max(0, min(100, round(need)))


def decide(
    state: RoomState,
    room: RoomLightingConfig,
    params: PolicyParams,
    *,
    illuminance_lux: float,
    current_level: int,
    manual_rule_active: bool,
    prediction_active: bool,
) -> LightDecision:
    """Végső fényerő és indok."""
    # Csak OCCUPIED-ben ég. MOTION_DETECTED még vár, ott 0.
    if state is RoomState.OCCUPIED:
        level, why = _lux_target_level(room, params, illuminance_lux, current_level)
        return LightDecision(level=level, reason=f"occupied_{why}")

    if state is RoomState.VACANCY_PENDING:
        # Ürülőben marad a szint, a lekapcsolás a türelmi idő végén jön.
        return LightDecision(level=current_level, reason="vacancy_hold")

    if state is RoomState.EMPTY:
        if manual_rule_active:
            level, why = _lux_target_level(room, params, illuminance_lux, current_level)
            return LightDecision(level=level, reason=f"manual_rule_{why}")
        if prediction_active:
            level, why = _lux_target_level(room, params, illuminance_lux, current_level)
            return LightDecision(level=level, reason=f"prelight_{why}")

    return LightDecision(level=0, reason="off")
