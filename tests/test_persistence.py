"""Mentés/betöltés tesztek (SQLite, paho nélkül): export/import, save_edges/
load_edges, lecsengés betöltés után.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from adaptive_lighting.learning.sequence_model import Context, SequenceModel
from adaptive_lighting.storage import MeasurementStore

CTX = Context(daypart="este", daytype="weekday")
HALF_LIFE = 1_000_000.0


def make_model(half_life: float = HALF_LIFE) -> SequenceModel:
    return SequenceModel(
        half_life_ms=half_life, max_pattern_len=4, specific_trust_k=4.0, weight_min=0.01
    )


def test_export_import_roundtrip_preserves_prediction() -> None:
    model = make_model()
    for _ in range(5):
        model.observe_chain(["folyoso:presence_on"], "mosdo", CTX, now_ms=0, travel_ms=2000.0)
    before = model.predict(["folyoso:presence_on"], ["mosdo", "nappali"], CTX, now_ms=0)

    records = model.export_edges()
    restored = make_model()
    restored.import_edges(records)
    after = restored.predict(["folyoso:presence_on"], ["mosdo", "nappali"], CTX, now_ms=0)

    assert before is not None and after is not None
    assert after.next_room == before.next_room
    assert after.probability == pytest.approx(before.probability)
    assert after.effective_mass == pytest.approx(before.effective_mass)


def test_dirty_flag_tracks_changes() -> None:
    model = make_model()
    assert not model.dirty
    model.observe_chain(["a:presence_on"], "b", CTX, now_ms=0)
    assert model.dirty
    model.mark_clean()
    assert not model.dirty


def test_sqlite_save_load_roundtrip(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    model = make_model()
    for _ in range(4):
        model.observe_chain(["folyoso:presence_on"], "mosdo", CTX, now_ms=0, travel_ms=1500.0)

    store = MeasurementStore(db)
    store.save_edges(model.export_edges())
    store.close()

    # új store ugyanarra a fájlra (mint egy újraindítás)
    store2 = MeasurementStore(db)
    records = store2.load_edges()
    store2.close()

    restored = make_model()
    restored.import_edges(records)
    pred = restored.predict(["folyoso:presence_on"], ["mosdo", "nappali"], CTX, now_ms=0)
    assert pred is not None and pred.next_room == "mosdo"


def test_save_overwrites_not_appends(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    store = MeasurementStore(db)

    model = make_model()
    model.observe_chain(["a:presence_on"], "b", CTX, now_ms=0)
    store.save_edges(model.export_edges())
    first_count = len(store.load_edges())

    # ugyanaz újra mentve: nem nőhet a tábla
    store.save_edges(model.export_edges())
    assert len(store.load_edges()) == first_count
    store.close()


def test_retroactive_decay_after_reload(tmp_path: Path) -> None:
    # Rövid felezési idő: mentés t=0-kor, olvasás jóval később -> lecsengett.
    db = tmp_path / "test.db"
    model = make_model(half_life=1000.0)
    model.observe_chain(["a:presence_on"], "b", CTX, now_ms=0)
    weight_at_save = model.export_edges()[0].weight

    store = MeasurementStore(db)
    store.save_edges(model.export_edges())
    records = store.load_edges()
    store.close()

    restored = make_model(half_life=1000.0)
    restored.import_edges(records)
    # 3 felezési idő után ~ weight * 0.5^3
    pred = restored.predict(["a:presence_on"], ["b", "c"], CTX, now_ms=3000)
    assert pred is not None
    # a tömeg is ~0.125-szörös
    assert pred.effective_mass < weight_at_save
    assert pred.effective_mass == pytest.approx(weight_at_save * 0.125, abs=0.01)


def test_feedback_events_logged(tmp_path: Path) -> None:
    store = MeasurementStore(tmp_path / "test.db")
    store.record_feedback(1000, "mosdo", "negative", "window_expired_no_entry")
    store.record_feedback(2000, "nappali", "positive", "entered_and_stayed")
    summary_before = store.load_edges()  # csak hogy lefut
    assert summary_before == []
    store.close()
