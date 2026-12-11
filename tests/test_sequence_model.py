"""SequenceModel tesztek."""

from __future__ import annotations

import pytest

from adaptive_lighting.learning.sequence_model import (
    Context,
    SequenceModel,
    canonical_prefix,
)

WEEKDAY_EVE = Context(daypart="este", daytype="weekday")
WEEKEND_EVE = Context(daypart="este", daytype="weekend")
HALF_LIFE = 1_000_000.0  # hosszú, hogy ne zavarjon a felejtés


def make_model(**overrides: object) -> SequenceModel:
    params: dict[str, object] = {
        "half_life_ms": HALF_LIFE,
        "max_pattern_len": 3,
        "specific_trust_k": 8.0,
        "weight_min": 0.01,
    }
    params.update(overrides)
    return SequenceModel(**params)  # type: ignore[arg-type]


def test_canonical_prefix() -> None:
    assert canonical_prefix(["a", "b", "c"]) == "a|b|c"
    assert canonical_prefix(["x"]) == "x"


def test_learns_most_common_next_room() -> None:
    model = make_model()
    tokens = ["folyoso:motion"]
    # 5x folyoso -> konyha, 1x folyoso -> furdo
    for _ in range(5):
        model.observe_chain(tokens, "konyha", WEEKDAY_EVE, now_ms=0)
    model.observe_chain(tokens, "furdo", WEEKDAY_EVE, now_ms=0)

    pred = model.predict(tokens, ["konyha", "furdo"], WEEKDAY_EVE, now_ms=0)
    assert pred is not None
    assert pred.next_room == "konyha"
    assert pred.probability > 0.5
    assert pred.effective_mass == pytest.approx(6.0)


def test_prediction_restricted_to_candidates() -> None:
    # Szomszédságon kívüli szobát sosem jósol.
    model = make_model()
    tokens = ["nappali:motion"]
    for _ in range(10):
        model.observe_chain(tokens, "konyha", WEEKDAY_EVE, now_ms=0)
    pred = model.predict(tokens, ["furdo", "halo"], WEEKDAY_EVE, now_ms=0)
    assert pred is not None
    assert pred.next_room in ("furdo", "halo")  # konyha nincs a jelöltek közt


def test_empty_candidates_returns_none() -> None:
    model = make_model()
    assert model.predict(["a"], [], WEEKDAY_EVE, now_ms=0) is None


def test_no_data_gives_uniform_prediction() -> None:
    model = make_model()
    pred = model.predict(["ismeretlen"], ["a", "b"], WEEKDAY_EVE, now_ms=0)
    assert pred is not None
    assert pred.effective_mass == 0.0
    assert pred.probability == pytest.approx(0.5)  # 2 jelölt, egyenletes


def test_variable_length_prefix_extraction() -> None:
    # 3 elemű lánc 3 prefixet ment (1, 2, 3 hosszú).
    model = make_model()
    tokens = ["a:x", "b:y", "c:z"]
    model.observe_chain(tokens, "cel", WEEKDAY_EVE, now_ms=0)
    # 3 hosszúra is van jóslat
    pred3 = model.predict(tokens, ["cel", "mas"], WEEKDAY_EVE, now_ms=0)
    # 1 hosszúra (utolsó token) is
    pred1 = model.predict(["c:z"], ["cel", "mas"], WEEKDAY_EVE, now_ms=0)
    assert pred3 is not None and pred3.next_room == "cel"
    assert pred1 is not None and pred1.next_room == "cel"


def test_falls_back_to_shared_when_specific_sparse() -> None:
    # Közösben erős a konyha, hétvégén nincs specifikus adat -> a közös dönt.
    model = make_model()
    tokens = ["folyoso:motion"]
    for _ in range(20):
        model.observe_chain(tokens, "konyha", WEEKDAY_EVE, now_ms=0)
    # hétvégén még nincs adat -> konyha
    pred = model.predict(tokens, ["konyha", "furdo"], WEEKEND_EVE, now_ms=0)
    assert pred is not None
    assert pred.next_room == "konyha"


def test_specific_overrides_shared_with_enough_data() -> None:
    # Közösben konyha, de hétvégén sok furdo -> a specifikus nyer.
    model = make_model(specific_trust_k=4.0)
    tokens = ["folyoso:motion"]
    for _ in range(10):
        model.observe_chain(tokens, "konyha", WEEKDAY_EVE, now_ms=0)
    for _ in range(15):
        model.observe_chain(tokens, "furdo", WEEKEND_EVE, now_ms=0)
    pred = model.predict(tokens, ["konyha", "furdo"], WEEKEND_EVE, now_ms=0)
    assert pred is not None
    assert pred.next_room == "furdo"


def test_forgetting_lets_new_habit_win() -> None:
    # Rövid felezési idő: a régi szokás elhalványul.
    model = make_model(half_life_ms=1000.0)
    tokens = ["folyoso:motion"]
    # régen sok konyha
    for _ in range(10):
        model.observe_chain(tokens, "konyha", WEEKDAY_EVE, now_ms=0)
    # jóval később pár furdo
    later = 10_000
    for _ in range(4):
        model.observe_chain(tokens, "furdo", WEEKDAY_EVE, now_ms=later)
    pred = model.predict(tokens, ["konyha", "furdo"], WEEKDAY_EVE, now_ms=later)
    assert pred is not None
    assert pred.next_room == "furdo"


def test_negative_feedback_reduces_edge() -> None:
    model = make_model()
    tokens = ["folyoso:motion"]
    for _ in range(3):
        model.observe_chain(tokens, "konyha", WEEKDAY_EVE, now_ms=0)
    before = model.predict(tokens, ["konyha", "furdo"], WEEKDAY_EVE, now_ms=0)
    model.apply_feedback(tokens, "konyha", WEEKDAY_EVE, now_ms=0, factor=0.1)
    after = model.predict(tokens, ["konyha", "furdo"], WEEKDAY_EVE, now_ms=0)
    assert before is not None and after is not None
    assert after.probability < before.probability


def test_travel_stats_learned() -> None:
    model = make_model()
    tokens = ["folyoso:motion"]
    for dt in (3000.0, 3200.0, 2800.0):
        model.observe_chain(tokens, "konyha", WEEKDAY_EVE, now_ms=0, travel_ms=dt)
    stats = model.travel_stats(tokens, "konyha", WEEKDAY_EVE, now_ms=0)
    assert stats is not None
    mean, _std = stats
    assert mean == pytest.approx(3000.0, abs=50.0)


def test_prune_removes_faded_edges() -> None:
    model = make_model(half_life_ms=1000.0, weight_min=0.01)
    model.observe_chain(["a"], "b", WEEKDAY_EVE, now_ms=0)
    # sok felezési idő után weight_min alá esik
    removed = model.prune(now_ms=20_000)
    assert removed >= 1
    # utána sima Laplace, 0 tömeg
    pred = model.predict(["a"], ["b", "c"], WEEKDAY_EVE, now_ms=20_000)
    assert pred is not None and pred.effective_mass == 0.0
