"""Kiértékelés tesztek kézzel összerakott naplóval."""

from __future__ import annotations

from pathlib import Path

from adaptive_lighting.evaluator import evaluate
from adaptive_lighting.storage import MeasurementStore


def _store(tmp_path: Path) -> MeasurementStore:
    return MeasurementStore(tmp_path / "eval.db")


def test_prediction_accuracy_from_feedback(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        # 3 találat, 1 téves, 1 elutasított -> 3/5 = 60%
        store.record_feedback(1000, "halo", "positive", "entered_and_stayed")
        store.record_feedback(2000, "furdo", "positive", "entered_and_stayed")
        store.record_feedback(3000, "nappali", "positive", "entered_and_stayed")
        store.record_feedback(4000, "konyha", "negative", "window_expired_no_entry")
        store.record_feedback(5000, "halo", "negative", "manual_off_on_prelight")
        # manual_on_unpredicted nem számít bele
        store.record_feedback(6000, "dolgozo", "positive", "manual_on_unpredicted")
        report = evaluate(store)
        assert report.prelight_hits == 3
        assert report.prelight_misses_no_entry == 1
        assert report.prelight_rejected == 1
        assert report.prelight_total == 5
        assert abs(report.prediction_accuracy - 0.6) < 1e-9
    finally:
        store.close()


def test_predictive_command_count(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        store.record_light_command(1000, "halo", 60, "occupied_lux_control")
        store.record_light_command(2000, "konyha", 80, "predicted_prelight_lux_control")
        store.record_light_command(3000, "konyha", 80, "prelight_hold_prelight_lux_control")
        store.record_light_command(4000, "halo", 0, "off")
        report = evaluate(store)
        assert report.light_commands == 4
        assert report.predictive_commands == 2
    finally:
        store.close()


def test_wasted_on_time_from_timelines(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        # háló lámpa 0 s-kor fel (100%), 30 s-kor le
        store.record_light_command(0, "halo", 100, "occupied_lux_control")
        store.record_light_command(30_000, "halo", 0, "off")
        # ground truth 10 s-enként: 0-10 bent, 10-30 üres
        store.record_ground_truth(0, {"lako-1": "halo"})
        store.record_ground_truth(10_000, {"lako-1": "outside"})
        store.record_ground_truth(20_000, {"lako-1": "outside"})
        store.record_ground_truth(30_000, {"lako-1": "outside"})
        report = evaluate(store)
        # 0..30 s-ig égett: [0,10) bent, [10,20) üres, [20,30) üres
        assert report.lamp_on_seconds == 30.0
        # feleslegesen 20 s
        assert report.wasted_on_seconds == 20.0
        assert abs(report.wasted_ratio - (20.0 / 30.0)) < 1e-9
        assert report.per_room_wasted.get("halo") == 20.0
    finally:
        store.close()


def test_empty_log_is_safe(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        report = evaluate(store)
        assert report.light_commands == 0
        assert report.prelight_total == 0
        assert report.prediction_accuracy == 0.0
        assert report.lamp_on_seconds == 0.0
        assert report.wasted_ratio == 0.0
    finally:
        store.close()
