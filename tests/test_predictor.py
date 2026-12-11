"""Predictor tesztek."""

from __future__ import annotations

import pytest

from adaptive_lighting.learning.predictor import Predictor
from adaptive_lighting.learning.sequence_model import Context, SequenceModel

CTX = Context(daypart="nappal", daytype="weekday")
HALF_LIFE = 1_000_000.0

# Topológia: dolgozo - kozlekedo - { mosdo, nappali }, és eloszoba - kozlekedo.
NEIGHBORS = {
    "eloszoba": ["kozlekedo"],
    "kozlekedo": ["eloszoba", "dolgozo", "mosdo", "nappali"],
    "dolgozo": ["kozlekedo"],
    "mosdo": ["kozlekedo"],
    "nappali": ["kozlekedo"],
}


def make_model() -> SequenceModel:
    return SequenceModel(
        half_life_ms=HALF_LIFE,
        max_pattern_len=4,
        specific_trust_k=4.0,
        weight_min=0.01,
    )


def make_predictor(model: SequenceModel, **overrides: object) -> Predictor:
    params: dict[str, object] = {
        "confidence_threshold": 0.6,
        "min_effective_mass": 2.0,
        "return_bonus_s": 10.0,
        "return_lookahead": 4,
        "return_min_probability": 0.5,
    }
    params.update(overrides)
    return Predictor(model, NEIGHBORS, **params)  # type: ignore[arg-type]


def _train(model: SequenceModel, path: list[str], times: int, start_ms: int = 0) -> None:
    """A szobasort times-szor bejárja, ahogy az EventStream is tanítaná."""
    for _ in range(times):
        tokens: list[str] = []
        for i in range(len(path) - 1):
            tokens.append(f"{path[i]}:presence_on")
            model.observe_chain(tokens, path[i + 1], CTX, now_ms=start_ms, travel_ms=2000.0)


# -- előrevilágítás --


def test_confident_prediction_returned() -> None:
    model = make_model()
    _train(model, ["eloszoba", "kozlekedo", "nappali"], times=10)
    predictor = make_predictor(model)
    # kozlekedoben, eloszoba felől: nappali jön
    pred = predictor.predict_next(
        ["eloszoba:presence_on", "kozlekedo:presence_on"], "kozlekedo", CTX, now_ms=0
    )
    assert pred is not None
    assert pred.next_room == "nappali"


def test_weak_prediction_suppressed_by_threshold() -> None:
    model = make_model()
    # 1 megfigyelés kevés, kiszűri
    _train(model, ["eloszoba", "kozlekedo", "nappali"], times=1)
    predictor = make_predictor(model, min_effective_mass=5.0)
    pred = predictor.predict_next(
        ["eloszoba:presence_on", "kozlekedo:presence_on"], "kozlekedo", CTX, now_ms=0
    )
    assert pred is None


def test_no_candidates_returns_none() -> None:
    model = make_model()
    predictor = make_predictor(model)
    # ismeretlen szoba, nincs szomszéd
    assert predictor.predict_next([], "ismeretlen", CTX, now_ms=0) is None


def test_prediction_never_leaves_neighborhood() -> None:
    model = make_model()
    _train(model, ["eloszoba", "kozlekedo", "nappali"], times=10)
    predictor = make_predictor(model)
    # dolgozoból csak kozlekedo lehet
    pred = predictor.predict_next(["dolgozo:presence_on"], "dolgozo", CTX, now_ms=0)
    if pred is not None:
        assert pred.next_room == "kozlekedo"


# -- ideiglenes távozás --


def test_return_probability_three_step_bathroom_case() -> None:
    # dolgozo -> kozlekedo -> mosdo, aztán vissza mosdo -> kozlekedo -> dolgozo.
    # A folyosó külön szoba, ezért három lépés a visszaút.
    model = make_model()
    # mindkét irányt sokszor
    _train(model, ["dolgozo", "kozlekedo", "mosdo"], times=15)
    _train(model, ["mosdo", "kozlekedo", "dolgozo"], times=15)
    predictor = make_predictor(model)

    # dolgozo kiürült, átment a kozlekedobe
    p_return = predictor.return_probability(
        exit_chain_tokens=["dolgozo:presence_on"],
        vacated_room="dolgozo",
        first_step_room="kozlekedo",
        context=CTX,
        now_ms=0,
    )
    assert p_return > 0.0  # visszatalál a dolgozoba


def test_no_return_when_pattern_leads_elsewhere() -> None:
    # Ha a minta a nappaliba visz, kicsi a visszatérés esélye.
    model = make_model()
    _train(model, ["dolgozo", "kozlekedo", "nappali"], times=15)
    predictor = make_predictor(model)
    p_return = predictor.return_probability(
        exit_chain_tokens=["dolgozo:presence_on"],
        vacated_room="dolgozo",
        first_step_room="kozlekedo",
        context=CTX,
        now_ms=0,
    )
    assert p_return == 0.0


def test_dynamic_off_delay_extends_on_likely_return() -> None:
    model = make_model()
    _train(model, ["dolgozo", "kozlekedo", "mosdo"], times=15)
    _train(model, ["mosdo", "kozlekedo", "dolgozo"], times=15)
    predictor = make_predictor(model, return_bonus_s=10.0)
    base = 8.0
    delay = predictor.dynamic_off_delay_s(
        base_off_delay_s=base,
        exit_chain_tokens=["dolgozo:presence_on"],
        vacated_room="dolgozo",
        first_step_room="kozlekedo",
        context=CTX,
        now_ms=0,
    )
    assert delay > base  # hosszabb lesz
    assert delay <= base + 10.0  # de max a bónusszal


def test_dynamic_off_delay_unchanged_without_return() -> None:
    model = make_model()
    _train(model, ["dolgozo", "kozlekedo", "nappali"], times=15)
    predictor = make_predictor(model, return_bonus_s=10.0)
    base = 8.0
    delay = predictor.dynamic_off_delay_s(
        base_off_delay_s=base,
        exit_chain_tokens=["dolgozo:presence_on"],
        vacated_room="dolgozo",
        first_step_room="kozlekedo",
        context=CTX,
        now_ms=0,
    )
    assert delay == pytest.approx(base)
