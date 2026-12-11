"""Config betöltés és validálás tesztjei."""

from __future__ import annotations

from pathlib import Path

import pytest

from adaptive_lighting.config import load_config

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config" / "system.toml"


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "system.toml"
    path.write_text(body, encoding="utf-8")
    return path


BASE = """
[mqtt]
host = "127.0.0.1"
port = 1883
keepalive_s = 60
base_topic = "lattalak"

[controller]
database_path = "data/test.db"
confirmation_window_s = 2.0
prelight_ttl_s = 12.0
lux_deadband = 20.0
brightness_gain = 0.6
half_life_ms = 1000000
confidence_threshold = 0.6
max_pattern_len = 3
chain_gap_max_ms = 30000
return_bonus = 10.0
specific_trust_k = 8.0
weight_min = 0.01
feedback_decay = 0.5
light_transition_ms = 800
heartbeat_s = 5.0
model_save_s = 60.0

[dayparts]
daypart_drift = 0.0
weekend_days = [5, 6]
bands = [
    { name = "ejjel", start_hour = 0.0 },
    { name = "reggel", start_hour = 6.0 },
    { name = "este", start_hour = 18.0 },
]

[[rooms]]
id = "room-1"
name = "Előszoba"
neighbors = ["room-2"]
desired_lux = 180.0
ambient_lux = 18.0
led_max_lux = 220.0
off_delay_s = 8.0

[[rooms]]
id = "room-2"
name = "Nappali"
neighbors = ["room-1", "room-3"]
desired_lux = 150.0
ambient_lux = 12.0
led_max_lux = 200.0
off_delay_s = 8.0
crossing_sides = { west = "room-1", east = "room-3" }

[[rooms]]
id = "room-3"
name = "Konyha"
neighbors = ["room-2"]
desired_lux = 300.0
ambient_lux = 55.0
led_max_lux = 320.0
off_delay_s = 15.0
"""


def test_default_config_loads() -> None:
    config = load_config(DEFAULT_CONFIG)
    assert config.controller.max_pattern_len == 12
    assert config.controller.chain_gap_max_ms == 180_000
    assert config.dayparts.bands[0].start_hour == 0.0
    assert config.dayparts.weekend_days == (5, 6)


def test_new_controller_fields(tmp_path: Path) -> None:
    config = load_config(_write(tmp_path, BASE))
    c = config.controller
    assert c.half_life_ms == 1_000_000
    assert c.confidence_threshold == 0.6
    assert c.chain_gap_max_ms == 30_000
    assert c.feedback_decay == 0.5


def test_crossing_sides_parsed(tmp_path: Path) -> None:
    config = load_config(_write(tmp_path, BASE))
    room2 = config.room_by_id["room-2"]
    assert dict(room2.crossing_sides) == {"west": "room-1", "east": "room-3"}


def test_crossing_side_must_point_to_neighbor(tmp_path: Path) -> None:
    body = BASE.replace('{ west = "room-1", east = "room-3" }', '{ west = "room-3" }')
    # room-2 és room-3 szomszédok, ez jó, most egy nem-szomszéd:
    body = body.replace('{ west = "room-3" }', '{ north = "nincs-ilyen" }')
    with pytest.raises(ValueError, match="áthaladás-oldala"):
        load_config(_write(tmp_path, body))


def test_dayparts_must_start_at_midnight(tmp_path: Path) -> None:
    body = BASE.replace('{ name = "ejjel", start_hour = 0.0 },', "")
    with pytest.raises(ValueError, match="0:00"):
        load_config(_write(tmp_path, body))


def test_rules_optional_and_validated(tmp_path: Path) -> None:
    config = load_config(_write(tmp_path, BASE))
    assert config.rules == ()

    body = BASE + """
[[rules]]
origin = "room-2"
target = "room-3"
daypart = "este"
"""
    config = load_config(_write(tmp_path, body))
    assert len(config.rules) == 1
    assert config.rules[0].origin == "room-2"
    assert config.rules[0].target == "room-3"
    assert config.rules[0].daypart == "este"


def test_rule_unknown_room_rejected(tmp_path: Path) -> None:
    body = BASE + """
[[rules]]
origin = "room-2"
target = "nincs-ilyen"
"""
    with pytest.raises(ValueError, match="ismeretlen target"):
        load_config(_write(tmp_path, body))
