"""LightingPolicy tesztek."""

from __future__ import annotations

from adaptive_lighting.learning.lighting_policy import (
    PolicyParams,
    RoomLightingConfig,
    decide,
)
from adaptive_lighting.learning.room_fusion import RoomState

ROOM = RoomLightingConfig(desired_lux=150.0, led_max_lux=200.0)
PARAMS = PolicyParams(lux_deadband=20.0, brightness_gain=1.0)  # gain=1: egyből a cél


def dec(state, *, lux=0.0, level=0, manual=False, pred=False):
    return decide(
        state,
        ROOM,
        PARAMS,
        illuminance_lux=lux,
        current_level=level,
        manual_rule_active=manual,
        prediction_active=pred,
    )


def test_occupied_computes_lux_target() -> None:
    # 0 lux, lámpa 0%, cél 150, led_max 200 -> ~75%
    d = dec(RoomState.OCCUPIED, lux=0.0, level=0)
    assert d.level == 75
    assert d.reason.startswith("occupied_")


def test_occupied_accounts_for_ambient_daylight() -> None:
    # 140 lux már van, cél 150, de a holtsáv (20) miatt nem változik.
    d = dec(RoomState.OCCUPIED, lux=140.0, level=0)
    assert d.level == 0
    assert d.reason == "occupied_lux_deadband"


def test_occupied_subtracts_own_led_contribution() -> None:
    # 50% = 100 lux a LED-ből, külső ~0 -> 150-hez ~75% kell
    d = dec(RoomState.OCCUPIED, lux=100.0, level=50)
    assert d.level == 75


def test_deadband_prevents_flicker() -> None:
    # holtsávon belül nem változik
    d = dec(RoomState.OCCUPIED, lux=155.0, level=42)
    assert d.level == 42
    assert d.reason == "occupied_lux_deadband"


def test_motion_detected_light_off() -> None:
    # MOTION_DETECTED-ben nem ég
    d = dec(RoomState.MOTION_DETECTED, lux=0.0, level=0)
    assert d.level == 0
    assert d.reason == "off"


def test_vacancy_holds_current_level() -> None:
    d = dec(RoomState.VACANCY_PENDING, lux=0.0, level=70)
    assert d.level == 70
    assert d.reason == "vacancy_hold"


def test_empty_off_by_default() -> None:
    d = dec(RoomState.EMPTY, lux=0.0, level=60)
    assert d.level == 0
    assert d.reason == "off"


def test_empty_with_prediction_lights_to_target() -> None:
    # előrevilágítás üres szobában: célfényerő lux alapján
    d = dec(RoomState.EMPTY, lux=0.0, level=0, pred=True)
    assert d.level == 75  # ugyanaz, mint foglaltnál
    assert d.reason.startswith("prelight_")


def test_empty_with_manual_rule_lights_to_target() -> None:
    d = dec(RoomState.EMPTY, lux=0.0, level=0, manual=True)
    assert d.level == 75
    assert d.reason.startswith("manual_rule_")


def test_manual_rule_takes_priority_over_prediction() -> None:
    # kézi szabály előbb van, mint a jóslat
    d = dec(RoomState.EMPTY, lux=0.0, level=0, manual=True, pred=True)
    assert d.reason.startswith("manual_rule_")


def test_prelight_uses_same_lux_math_as_occupied() -> None:
    # Nappal az előrevilágítás sem kapcsol fel feleslegesen (holtsáv).
    d = dec(RoomState.EMPTY, lux=145.0, level=0, pred=True)
    assert d.level == 0
    assert "deadband" in d.reason


def test_switch_on_from_off_goes_straight_to_target() -> None:
    # lekapcsolt lámpánál nincs simítás
    params = PolicyParams(lux_deadband=20.0, brightness_gain=0.5)
    d = decide(
        RoomState.OCCUPIED,
        ROOM,
        params,
        illuminance_lux=0.0,
        current_level=0,
        manual_rule_active=False,
        prediction_active=False,
    )
    assert d.level == 75


def test_smoothing_steps_toward_target() -> None:
    # gain=0.5: égő lámpánál félúton lép a cél felé
    params = PolicyParams(lux_deadband=20.0, brightness_gain=0.5)
    d = decide(
        RoomState.OCCUPIED,
        ROOM,
        params,
        illuminance_lux=40.0,  # ez a 20%-os LED fénye
        current_level=20,
        manual_rule_active=False,
        prediction_active=False,
    )
    # cél 75, most 20, fél lépés -> 47.5 -> 48
    assert d.level == 48
