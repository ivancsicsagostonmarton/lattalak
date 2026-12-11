"""EventStream tesztek."""

from __future__ import annotations

from dataclasses import dataclass, field

from adaptive_lighting.learning.event_stream import (
    EVENT_CROSSING,
    EVENT_PRESENCE_ON,
    EventStream,
    SensorEvent,
)
from adaptive_lighting.learning.sequence_model import Context

CTX = Context(daypart="nappal", daytype="weekday")

# Teszt topológia:
#   eloszoba - folyoso - { nappali, furdo }
NEIGHBORS = {
    "eloszoba": ["folyoso"],
    "folyoso": ["eloszoba", "nappali", "furdo"],
    "nappali": ["folyoso"],
    "furdo": ["folyoso"],
}


@dataclass
class ObserveRecorder:
    """Elmenti a SequenceModelnek menő hívásokat."""

    calls: list[tuple[list[str], str, float | None]] = field(default_factory=list)

    def __call__(self, tokens, next_room, context, now_ms, travel_ms):  # noqa: ANN001
        self.calls.append((list(tokens), next_room, travel_ms))

    @property
    def transitions(self) -> list[tuple[str, str]]:
        """Átmenetek egyszerűsítve (prefix utolsó szobája -> next)."""
        result = []
        for tokens, next_room, _ in self.calls:
            last = tokens[-1].split(":")[0] if tokens else ""
            result.append((last, next_room))
        return result


def make_stream(recorder: ObserveRecorder, **overrides: object) -> EventStream:
    params: dict[str, object] = {
        "chain_gap_max_ms": 180_000,
        "observe": recorder,
    }
    params.update(overrides)
    return EventStream(NEIGHBORS, **params)  # type: ignore[arg-type]


def ev(room: str, kind: str, ts: int, side: str | None = None) -> SensorEvent:
    return SensorEvent(room=room, kind=kind, timestamp_ms=ts, side=side)


def test_single_room_event_opens_chain_no_transition() -> None:
    rec = ObserveRecorder()
    stream = make_stream(rec)
    stream.process(ev("eloszoba", EVENT_PRESENCE_ON, 1000), CTX)
    assert stream.open_chain_count == 1
    assert rec.calls == []  # egy szoba még nem átmenet


def test_neighbor_step_generates_transition() -> None:
    rec = ObserveRecorder()
    stream = make_stream(rec)
    stream.process(ev("eloszoba", EVENT_PRESENCE_ON, 1000), CTX)
    stream.process(ev("folyoso", EVENT_PRESENCE_ON, 3000), CTX)
    # eloszoba -> folyoso
    assert ("eloszoba", "folyoso") in rec.transitions
    assert stream.open_chain_count == 1  # ugyanaz a lánc megy tovább


def test_multi_step_chain_through_hallway() -> None:
    # eloszoba -> folyoso -> nappali: nő a prefix
    rec = ObserveRecorder()
    stream = make_stream(rec)
    stream.process(ev("eloszoba", EVENT_PRESENCE_ON, 1000), CTX)
    stream.process(ev("folyoso", EVENT_PRESENCE_ON, 3000), CTX)
    stream.process(ev("nappali", EVENT_PRESENCE_ON, 5000), CTX)
    assert ("eloszoba", "folyoso") in rec.transitions
    assert ("folyoso", "nappali") in rec.transitions
    # a nappali prefixében benne vannak az előző szobák
    nappali_call = next(c for c in rec.calls if c[1] == "nappali")
    prefix_rooms = [t.split(":")[0] for t in nappali_call[0]]
    assert "eloszoba" in prefix_rooms and "folyoso" in prefix_rooms


def test_two_simultaneous_opposite_movements_are_separate_chains() -> None:
    # Egyik ember a nappali, másik a fürdő felé megy, két külön lánc kell.
    rec = ObserveRecorder()
    stream = make_stream(rec)
    # 1. ember: folyoso -> nappali
    stream.process(ev("folyoso", EVENT_PRESENCE_ON, 1000), CTX)
    # 2. ember: eloszoba -> folyoso
    stream.process(ev("eloszoba", EVENT_PRESENCE_ON, 1100), CTX)
    stream.process(ev("nappali", EVENT_PRESENCE_ON, 3000), CTX)  # 1. ember tovább
    stream.process(ev("furdo", EVENT_PRESENCE_ON, 3200), CTX)  # eloszoba->furdo nem szomszéd
    # legalább két lánc
    assert stream.open_chain_count >= 2


def test_gap_beyond_safety_fence_starts_new_chain() -> None:
    rec = ObserveRecorder()
    stream = make_stream(rec, chain_gap_max_ms=10_000)
    stream.process(ev("eloszoba", EVENT_PRESENCE_ON, 1000), CTX)
    # Jóval 10 s után: új lánc, nem folytatás.
    stream.process(ev("folyoso", EVENT_PRESENCE_ON, 50_000), CTX)
    # nincs eloszoba->folyoso (lejárt a régi lánc)
    assert ("eloszoba", "folyoso") not in rec.transitions


def test_non_neighbor_jump_does_not_link() -> None:
    # eloszoba és nappali nem szomszédok, nem lesz egy lánc.
    rec = ObserveRecorder()
    stream = make_stream(rec)
    stream.process(ev("eloszoba", EVENT_PRESENCE_ON, 1000), CTX)
    stream.process(ev("nappali", EVENT_PRESENCE_ON, 2000), CTX)
    assert ("eloszoba", "nappali") not in rec.transitions
    assert stream.open_chain_count == 2


def test_travel_time_recorded() -> None:
    rec = ObserveRecorder()
    stream = make_stream(rec)
    stream.process(ev("eloszoba", EVENT_PRESENCE_ON, 1000), CTX)
    stream.process(ev("folyoso", EVENT_PRESENCE_ON, 4000), CTX)
    call = next(c for c in rec.calls if c[1] == "folyoso")
    assert call[2] == 3000.0  # 4000 - 1000


def test_crossing_event_token_includes_side() -> None:
    rec = ObserveRecorder()
    stream = make_stream(rec)
    stream.process(ev("folyoso", EVENT_PRESENCE_ON, 1000), CTX)
    stream.process(ev("nappali", EVENT_CROSSING, 2000, side="nappali_fele"), CTX)
    # folyoso->nappali megvan (crossing új szobába)
    assert ("folyoso", "nappali") in rec.transitions


def test_crossing_token_format() -> None:
    e = SensorEvent(room="nappali", kind=EVENT_CROSSING, timestamp_ms=0, side="konyha_fele")
    assert e.token() == "nappali:crossing:konyha_fele"
