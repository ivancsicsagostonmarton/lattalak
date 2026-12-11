"""Jóslási pontosság tesztek."""

from __future__ import annotations

from adaptive_lighting.experiments import (
    LocationHistory,
    Metrics,
    cell,
    score_predictions,
)
from adaptive_lighting.learning.controller_core import PredictionRecord

NEIGHBORS = {"halo": ("folyoso",), "folyoso": ("halo", "furdo", "dolgozo", "nappali")}


def _history() -> LocationHistory:
    h = LocationHistory()
    h.record(0, {"a": "halo", "b": "outside"})
    h.record(60_000, {"a": "transit:halo>folyoso", "b": "outside"})
    h.record(63_000, {"a": "folyoso", "b": "outside"})
    h.record(75_000, {"a": "transit:folyoso>furdo", "b": "outside"})
    h.record(78_000, {"a": "furdo", "b": "outside"})
    return h


def _pred(ts, room, predicted, trigger="entry", acted=False):
    return PredictionRecord(ts, room, predicted, 0.7, 5, acted, trigger)


def test_prediction_scored_against_actual_next_room() -> None:
    m = Metrics()
    preds = [
        _pred(63_000, "folyoso", "furdo"),                         # találat
        _pred(64_000, "folyoso", "dolgozo", acted=True),           # téves
        _pred(75_000, "folyoso", "furdo", trigger="crossing"),  # úton van: találat
        _pred(1_000, "nappali", "konyha"),  # senki: kimarad
    ]
    score_predictions(m, preds, _history(), NEIGHBORS)
    assert m.pred_total == 3 and m.pred_hits == 2
    assert m.pred_cross_total == 1 and m.pred_cross_hits == 1
    assert m.pred_acted_total == 1 and m.pred_acted_hits == 0
    assert abs(m.pred_chance - 0.25) < 1e-9


def test_leaving_home_has_no_next_room() -> None:
    h = LocationHistory()
    h.record(0, {"a": "eloszoba"})
    h.record(10_000, {"a": "outside"})
    m = Metrics()
    score_predictions(m, [_pred(1_000, "eloszoba", "folyoso")], h, {"eloszoba": ("folyoso",)})
    assert m.pred_total == 0


def test_cell_mean_and_sd() -> None:
    a, b = Metrics(), Metrics()
    a.wasted_s, b.wasted_s = 100, 200
    assert cell([a, b], "wasted") == "150 ± 71"
    assert cell([a], "wasted") == "100"
