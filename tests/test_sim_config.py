"""SimProfile betöltés tesztek."""

from __future__ import annotations

from pathlib import Path

import pytest

from adaptive_lighting.sim_config import load_sim_profile

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROUTINES = REPO_ROOT / "config" / "routines_large.toml"


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "routines.toml"
    path.write_text(body, encoding="utf-8")
    return path


BASE = """
[simulation]
tick_s = 1.0
seed = 42
days = 2
pir_active_motion_prob = 0.5
pir_false_positive_rate = 0.01
radar_false_positive_rate = 0.01
radar_false_negative_rate = 0.02
lux_noise_stddev = 3.0
crossing_gap_ms = 400

[[occupants]]
id = "lako-1"

[[occupants.routines]]
id = "reggel"
dayparts = ["reggel"]
daytypes = ["weekday"]
start_hour = 6.5
steps = [
    { at_s = 0, room = "halo" },
    { at_s = 60, room = "folyoso" },
    { at_s = 120, room = "furdo" },
]
"""


def test_default_routines_load() -> None:
    profile = load_sim_profile(DEFAULT_ROUTINES)
    assert profile.days == 7
    assert len(profile.occupants) == 2
    ids = {o.id for o in profile.occupants}
    assert ids == {"lako-1", "lako-2"}
    # van legalább egy linger (alvás) rutin
    assert any(r.linger for o in profile.occupants for r in o.routines)


def test_base_profile_parses(tmp_path: Path) -> None:
    profile = load_sim_profile(_write(tmp_path, BASE))
    assert profile.tick_s == 1.0
    assert profile.seed == 42
    occ = profile.occupants[0]
    assert occ.id == "lako-1"
    routine = occ.routines[0]
    assert routine.start_hour == 6.5
    assert routine.linger is False
    assert [s.room for s in routine.steps] == ["halo", "folyoso", "furdo"]


def test_linger_flag_parsed(tmp_path: Path) -> None:
    body = BASE.replace('start_hour = 6.5', 'start_hour = 6.5\nlinger = true')
    profile = load_sim_profile(_write(tmp_path, body))
    assert profile.occupants[0].routines[0].linger is True


def test_steps_must_start_at_zero_and_increase(tmp_path: Path) -> None:
    body = BASE.replace("{ at_s = 0, room = \"halo\" },", "{ at_s = 10, room = \"halo\" },")
    with pytest.raises(ValueError, match="0-nál"):
        load_sim_profile(_write(tmp_path, body))


def test_steps_must_be_strictly_increasing(tmp_path: Path) -> None:
    body = BASE.replace("{ at_s = 60, room = \"folyoso\" },", "{ at_s = 0, room = \"folyoso\" },")
    with pytest.raises(ValueError, match="növekvő"):
        load_sim_profile(_write(tmp_path, body))


def test_requires_at_least_one_occupant(tmp_path: Path) -> None:
    body = "\n".join(
        line for line in BASE.splitlines() if "occupant" not in line and "routine" not in line
    )
    # az [[occupants]] és a rutinok eltűnnek, a [simulation] marad
    body = """
[simulation]
tick_s = 1.0
seed = 42
days = 2
pir_active_motion_prob = 0.5
pir_false_positive_rate = 0.01
radar_false_positive_rate = 0.01
radar_false_negative_rate = 0.02
lux_noise_stddev = 3.0
crossing_gap_ms = 400
"""
    with pytest.raises(ValueError, match="occupants"):
        load_sim_profile(_write(tmp_path, body))


def test_probability_rate_out_of_range_rejected(tmp_path: Path) -> None:
    body = BASE.replace("pir_active_motion_prob = 0.5", "pir_active_motion_prob = 1.5")
    with pytest.raises(ValueError, match="pir_active_motion_prob"):
        load_sim_profile(_write(tmp_path, body))


def test_daytype_validated(tmp_path: Path) -> None:
    body = BASE.replace('daytypes = ["weekday"]', 'daytypes = ["hetfo"]')
    with pytest.raises(ValueError, match="daytypes"):
        load_sim_profile(_write(tmp_path, body))
