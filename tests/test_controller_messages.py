"""A vezérlő üzenet-összerakó függvényeinek tesztjei.

A controller import behúzza a paho-t, ami itt nincs fent, ezért import előtt
egy üres paho stubot teszünk a sys.modules-ba.
"""

from __future__ import annotations

import sys
import types


def _install_paho_stub() -> None:
    if "paho.mqtt.client" in sys.modules:
        return
    paho = types.ModuleType("paho")
    mqtt = types.ModuleType("paho.mqtt")
    client = types.ModuleType("paho.mqtt.client")
    enums = types.ModuleType("paho.mqtt.enums")

    class _Client:  # stub, nem hívjuk
        def __init__(self, *a, **k) -> None: ...

    client.Client = _Client
    client.MQTTv311 = 4
    client.MQTT_ERR_SUCCESS = 0
    client.MQTTMessage = object
    client.topic_matches_sub = lambda *a, **k: False

    class _CallbackAPIVersion:
        VERSION2 = 2

    enums.CallbackAPIVersion = _CallbackAPIVersion

    mqtt.client = client
    mqtt.enums = enums
    paho.mqtt = mqtt
    sys.modules["paho"] = paho
    sys.modules["paho.mqtt"] = mqtt
    sys.modules["paho.mqtt.client"] = client
    sys.modules["paho.mqtt.enums"] = enums


_install_paho_stub()

from adaptive_lighting.controller import (  # noqa: E402
    light_command_payload,
    telemetry_to_input,
)
from adaptive_lighting.learning.controller_core import LightCommand  # noqa: E402
from adaptive_lighting.models import Telemetry  # noqa: E402


def test_telemetry_to_input_maps_fields() -> None:
    t = Telemetry.from_payload(
        '{"schema_version":2,"timestamp_ms":1000,"node_id":"folyoso",'
        '"pir":true,"radar_presence":false,"radar_motion":0,'
        '"illuminance_lux":42.5,"light_level":0,"source":"sim",'
        '"crossings":[{"side":"kijarat","ts_ms":990}]}'
    )
    inp = telemetry_to_input(t)
    assert inp.room_id == "folyoso"
    assert inp.pir is True
    assert inp.radar_presence is False
    assert inp.illuminance_lux == 42.5
    assert inp.timestamp_ms == 1000
    assert inp.crossings == (("kijarat", 990),)


def test_telemetry_to_input_without_crossings() -> None:
    t = Telemetry.from_payload(
        '{"schema_version":1,"timestamp_ms":5,"node_id":"eloszoba",'
        '"pir":false,"radar_presence":true,"radar_motion":0,'
        '"illuminance_lux":10,"light_level":0,"source":"sim"}'
    )
    inp = telemetry_to_input(t)
    assert inp.crossings == ()
    assert inp.radar_presence is True


def test_light_command_payload_schema() -> None:
    cmd = LightCommand(room_id="dolgozo", level=72, reason="occupied_lux_control")
    payload = light_command_payload(cmd, timestamp_ms=1234, transition_ms=800)
    assert payload == {
        "schema_version": 1,
        "timestamp_ms": 1234,
        "room_id": "dolgozo",
        "level": 72,
        "transition_ms": 800,
        "reason": "occupied_lux_control",
    }


def test_telemetry_to_input_uses_controller_clock() -> None:
    payload = (
        b'{"schema_version":2,"timestamp_ms":5000,"node_id":"eloszoba","pir":true,'
        b'"radar_presence":true,"radar_motion":0.0,"illuminance_lux":1.0,'
        b'"light_level":0,"source":"esp32","crossings":[{"side":"a","ts_ms":4500}]}'
    )
    t = Telemetry.from_payload(payload)
    data = telemetry_to_input(t, received_at_ms=1_000_000)
    assert data.timestamp_ms == 1_000_000
    assert data.crossings == (("a", 999_500),)
