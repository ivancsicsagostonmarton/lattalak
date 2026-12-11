"""FeedbackTracker: tanulás abból, mi lett az előrevilágításokkal.

- belépett és nem kapcsolta le az ablakon belül: pozitív. A modellt nem
  erősítjük újra, mert a belépést az EventStream már megtanulta, ez csak
  naplózás.
- belépett, de lekapcsolta: negatív
- nem lépett be, lejárt: negatív (gyengítjük)

Kézi felkapcsolás nem jósolt szobában (ha van lánc): pozitív.

Az eseményeket a vezérlő adja. A bent ülő ember kézi lekapcsolása nem itt van.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .sequence_model import Context, SequenceModel

FEEDBACK_POSITIVE = "positive"
FEEDBACK_NEGATIVE = "negative"


@dataclass(frozen=True, slots=True)
class FeedbackEvent:
    """Feedback esemény a naplóhoz."""

    timestamp_ms: int
    room_id: str
    kind: str  # FEEDBACK_POSITIVE vagy FEEDBACK_NEGATIVE
    detail: str


@dataclass(slots=True)
class _PendingPrelight:
    """Egy előrevilágítás, aminek még nem tudjuk a sorsát."""

    prefix_tokens: tuple[str, ...]
    target_room: str
    context: Context
    entered: bool = False  # belépett-e már
    entered_at_ms: int | None = None


class FeedbackTracker:
    def __init__(self, model: SequenceModel, *, feedback_decay: float) -> None:
        self._model = model
        self._feedback_decay = feedback_decay
        # szobánként a nyitott előrevilágítás
        self._pending: dict[str, _PendingPrelight] = {}

    # -- előrevilágítás életciklusa --

    def prelight_issued(
        self,
        room_id: str,
        prefix_tokens: Sequence[str],
        target_room: str,
        context: Context,
        now_ms: int = 0,
    ) -> FeedbackEvent | None:
        """Előrevilágítottunk egy szobát. Ha volt ott egy régebbi, már belépéssel
        igazolt, azt lezárjuk pozitívként és visszaadjuk.
        """
        previous = None
        old = self._pending.get(room_id)
        if old is not None and old.entered:
            previous = self.prelight_resolved(room_id, now_ms)
        self._pending[room_id] = _PendingPrelight(
            prefix_tokens=tuple(prefix_tokens),
            target_room=target_room,
            context=context,
        )
        return previous

    def entry_detected(self, room_id: str, now_ms: int = 0) -> None:
        """Belépett az előrevilágított szobába. Még nem pozitív, csak megjelöljük,
        a prelight_resolved zárja le.
        """
        pending = self._pending.get(room_id)
        if pending is not None and not pending.entered:
            pending.entered = True
            pending.entered_at_ms = now_ms

    def entered_since(self, room_id: str) -> int | None:
        """Belépés ideje, ha belépett, de még nincs lezárva, különben None."""
        pending = self._pending.get(room_id)
        if pending is None or not pending.entered:
            return None
        return pending.entered_at_ms

    def manual_off(self, room_id: str, now_ms: int) -> FeedbackEvent | None:
        """Kézi lekapcsolás előrevilágított szobában: negatív. None, ha nem volt ott
        előrevilágítás.
        """
        pending = self._pending.pop(room_id, None)
        if pending is None:
            return None
        self._apply_negative(pending, now_ms)
        return FeedbackEvent(
            timestamp_ms=now_ms,
            room_id=room_id,
            kind=FEEDBACK_NEGATIVE,
            detail="manual_off_after_entry" if pending.entered else "manual_off_on_prelight",
        )

    def prelight_resolved(self, room_id: str, now_ms: int) -> FeedbackEvent | None:
        """Előrevilágítás lezárása:

        - belépett és nem kapcsolta le: pozitív
        - nem lépett be: negatív
        """
        pending = self._pending.pop(room_id, None)
        if pending is None:
            return None
        if pending.entered:
            # Modellt nem erősítünk, a belépés már meg van tanulva.
            return FeedbackEvent(
                timestamp_ms=now_ms,
                room_id=room_id,
                kind=FEEDBACK_POSITIVE,
                detail="entered_and_stayed",
            )
        self._apply_negative(pending, now_ms)
        return FeedbackEvent(
            timestamp_ms=now_ms,
            room_id=room_id,
            kind=FEEDBACK_NEGATIVE,
            detail="window_expired_no_entry",
        )

    # -- kézi felkapcsolás --

    def manual_on_unpredicted(
        self,
        room_id: str,
        chain_tokens: Sequence[str],
        context: Context,
        now_ms: int,
    ) -> FeedbackEvent | None:
        """Kézi felkapcsolás nem előrevilágított szobában. Ha van lánc, pozitívként
        tanuljuk, ha nincs, semmi.
        """
        if not chain_tokens:
            return None
        self._model.observe_chain(chain_tokens, room_id, context, now_ms)
        return FeedbackEvent(
            timestamp_ms=now_ms,
            room_id=room_id,
            kind=FEEDBACK_POSITIVE,
            detail="manual_on_unpredicted",
        )

    # -- jel alkalmazása --

    def _apply_negative(self, pending: _PendingPrelight, now_ms: int) -> None:
        self._model.apply_feedback(
            pending.prefix_tokens,
            pending.target_room,
            pending.context,
            now_ms,
            self._feedback_decay,
        )

    def has_pending(self, room_id: str) -> bool:
        return room_id in self._pending
