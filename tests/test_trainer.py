"""train_offline tesztek MQTT nélkül. A demó profillal és rövid futással, hogy
gyors legyen (a mozgás rögtön indul).
"""

from __future__ import annotations

from pathlib import Path

from adaptive_lighting.config import load_config
from adaptive_lighting.sim_config import load_sim_profile
from adaptive_lighting.simclock import parse_sim_start
from adaptive_lighting.storage import MeasurementStore
from adaptive_lighting.trainer import train_offline

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG = REPO_ROOT / "config" / "simulation_large.toml"
DEMO = REPO_ROOT / "config" / "routines_demo.toml"

START = parse_sim_start("2026-01-05 00:00")  # hétfő éjfél


def _train(db_dir: Path, seconds: int):
    config = load_config(CONFIG)
    profile = load_sim_profile(DEMO)
    store = MeasurementStore(db_dir / "train.db")
    report = train_offline(
        config, profile, sim_start_ms=START, seconds=seconds, store=store
    )
    return report, store


def test_train_produces_commands_and_learns(tmp_path: Path) -> None:
    report, store = _train(tmp_path, seconds=900)  # 15 szimulált perc
    try:
        assert report.light_commands > 0
        assert report.learned_edges > 0
        assert report.sim_seconds == 900
    finally:
        store.close()


def test_train_persists_model_to_store(tmp_path: Path) -> None:
    report, store = _train(tmp_path, seconds=900)
    try:
        edges = store.load_edges()
        assert len(edges) == report.learned_edges
        counts = store.summary()
        assert counts["ground_truth"] > 0
        assert counts["light_commands"] == report.light_commands
    finally:
        store.close()


def test_train_is_deterministic(tmp_path: Path) -> None:
    r1, s1 = _train(tmp_path / "a", seconds=900)
    r2, s2 = _train(tmp_path / "b", seconds=900)
    try:
        assert r1.light_commands == r2.light_commands
        assert r1.learned_edges == r2.learned_edges
        assert r1.predicted_commands == r2.predicted_commands
    finally:
        s1.close()
        s2.close()


def test_train_predicts_after_repeated_rounds(tmp_path: Path) -> None:
    # pár kör után (kb. 430 s/kör) kell lennie prediktív parancsnak
    report, store = _train(tmp_path, seconds=3600)  # 1 óra kb. 8 kör
    try:
        assert report.predicted_commands > 0
    finally:
        store.close()
