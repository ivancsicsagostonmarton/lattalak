"""Telemetria v2 (crossings) tesztek."""

from __future__ import annotations

import json

import pytest

from adaptive_lighting.models import Telemetry, ValidationError


def _payload(**overrides: object) -> str:
    base = {
        "schema_version": 2,
        "timestamp_ms": 1000,
        "node_id": "living",
        "pir": True,
        "radar_presence": False,
        "radar_motion": 10.0,
        "illuminance_lux": 50.0,
        "light_level": 0,
        "source": "simulator",
    }
    base.update(overrides)
    return json.dumps(base)


def test_v1_without_crossings_is_backward_compatible() -> None:
    telemetry = Telemetry.from_payload(_payload(schema_version=1))
    assert telemetry.crossings == ()


def test_v2_parses_crossings() -> None:
    payload = _payload(
        crossings=[{"side": "west", "ts_ms": 990}, {"side": "east", "ts_ms": 995}]
    )
    telemetry = Telemetry.from_payload(payload)
    assert [(c.side, c.ts_ms) for c in telemetry.crossings] == [
        ("west", 990),
        ("east", 995),
    ]


def test_crossings_roundtrip_as_dict() -> None:
    payload = _payload(crossings=[{"side": "west", "ts_ms": 990}])
    telemetry = Telemetry.from_payload(payload)
    restored = Telemetry.from_payload(json.dumps(telemetry.as_dict()))
    assert restored.crossings == telemetry.crossings


def test_as_dict_omits_empty_crossings() -> None:
    telemetry = Telemetry.from_payload(_payload(schema_version=1))
    assert "crossings" not in telemetry.as_dict()


def test_unsupported_schema_rejected() -> None:
    with pytest.raises(ValidationError, match="Nem támogatott séma"):
        Telemetry.from_payload(_payload(schema_version=3))


def test_crossings_must_be_list() -> None:
    with pytest.raises(ValidationError, match="listának"):
        Telemetry.from_payload(_payload(crossings="west"))


def test_crossing_missing_field_rejected() -> None:
    with pytest.raises(ValidationError, match="crossing"):
        Telemetry.from_payload(_payload(crossings=[{"side": "west"}]))


def test_crossing_negative_ts_rejected() -> None:
    with pytest.raises(ValidationError, match="ts_ms"):
        Telemetry.from_payload(_payload(crossings=[{"side": "west", "ts_ms": -1}]))
