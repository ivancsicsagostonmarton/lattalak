"""FeedbackTracker tesztek."""

from __future__ import annotations

from adaptive_lighting.learning.feedback import (
    FEEDBACK_NEGATIVE,
    FEEDBACK_POSITIVE,
    FeedbackTracker,
)
from adaptive_lighting.learning.sequence_model import Context, SequenceModel

CTX = Context(daypart="este", daytype="weekday")
PREFIX = ("folyoso:presence_on",)
TARGET = "mosdo"
CANDIDATES = ["mosdo", "nappali"]


def make() -> tuple[SequenceModel, FeedbackTracker]:
    model = SequenceModel(
        half_life_ms=1e12, max_pattern_len=4, specific_trust_k=4.0, weight_min=0.01
    )
    tracker = FeedbackTracker(model, feedback_decay=0.3)
    return model, tracker


def prob(model: SequenceModel) -> float:
    pred = model.predict(PREFIX, CANDIDATES, CTX, now_ms=0)
    return pred.probability if pred else 0.0


def test_entered_and_stayed_is_positive() -> None:
    model, tracker = make()
    # kis tanult adat előre
    for _ in range(3):
        model.observe_chain(PREFIX, TARGET, CTX, now_ms=0)
    before = prob(model)

    tracker.prelight_issued("mosdo", PREFIX, TARGET, CTX)
    tracker.entry_detected("mosdo")
    event = tracker.prelight_resolved("mosdo", now_ms=0)

    assert event is not None and event.kind == FEEDBACK_POSITIVE
    # A belépés már meg van tanulva, a pozitív lezárás nem ad még egyet.
    assert prob(model) == before


def test_entered_then_manual_off_is_negative() -> None:
    model, tracker = make()
    for _ in range(5):
        model.observe_chain(PREFIX, TARGET, CTX, now_ms=0)
    before = prob(model)

    tracker.prelight_issued("mosdo", PREFIX, TARGET, CTX)
    tracker.entry_detected("mosdo")  # belépett
    event = tracker.manual_off("mosdo", now_ms=0)  # de lekapcsolta

    assert event is not None and event.kind == FEEDBACK_NEGATIVE
    assert event.detail == "manual_off_after_entry"
    assert prob(model) < before  # gyengül


def test_no_entry_window_expired_is_negative() -> None:
    model, tracker = make()
    for _ in range(5):
        model.observe_chain(PREFIX, TARGET, CTX, now_ms=0)
    before = prob(model)

    tracker.prelight_issued("mosdo", PREFIX, TARGET, CTX)
    # nem lépett be, lejárt
    event = tracker.prelight_resolved("mosdo", now_ms=0)

    assert event is not None and event.kind == FEEDBACK_NEGATIVE
    assert prob(model) < before


def test_manual_off_overrides_entry_even_if_resolved_later() -> None:
    # Kézi lekapcsolás után a resolve már nem ad pozitívat.
    model, tracker = make()
    tracker.prelight_issued("mosdo", PREFIX, TARGET, CTX)
    tracker.entry_detected("mosdo")
    tracker.manual_off("mosdo", now_ms=0)
    # nincs mit lezárni -> None
    assert tracker.prelight_resolved("mosdo", now_ms=0) is None


def test_manual_on_unpredicted_with_chain_is_positive() -> None:
    model, tracker = make()
    chain = ("eloszoba:presence_on", "folyoso:presence_on")
    event = tracker.manual_on_unpredicted("nappali", chain, CTX, now_ms=0)
    assert event is not None and event.kind == FEEDBACK_POSITIVE
    # lánc -> nappali megvan
    pred = model.predict(chain, ["nappali", "mosdo"], CTX, now_ms=0)
    assert pred is not None and pred.next_room == "nappali"


def test_manual_on_without_chain_no_learning() -> None:
    model, tracker = make()
    event = tracker.manual_on_unpredicted("nappali", (), CTX, now_ms=0)
    assert event is None  # lánc nélkül nincs tanulás


def test_resolve_without_pending_returns_none() -> None:
    _model, tracker = make()
    assert tracker.prelight_resolved("ismeretlen", now_ms=0) is None
    assert tracker.manual_off("ismeretlen", now_ms=0) is None


def test_has_pending_tracks_state() -> None:
    _model, tracker = make()
    assert not tracker.has_pending("mosdo")
    tracker.prelight_issued("mosdo", PREFIX, TARGET, CTX)
    assert tracker.has_pending("mosdo")
    tracker.prelight_resolved("mosdo", now_ms=0)
    assert not tracker.has_pending("mosdo")
