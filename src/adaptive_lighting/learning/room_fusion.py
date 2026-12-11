"""RoomFusion: jelenlét-állapotgép szobánként.

PIR (mozgás) és radar (jelenlét) alapján. A láncba csak a belépést adja ki
(presence_on), a kiürülés belső dolog.

Állapotok: EMPTY -> MOTION_DETECTED -> OCCUPIED -> VACANCY_PENDING -> EMPTY

Felkapcsoláshoz kell a PIR és a radar is (külön-külön tévedhetnek), de elég,
ha confirmation_window-n belül jön mindkettő. Egy jel csak MOTION_DETECTED,
megerősítés nélkül vissza EMPTY.

Bent maradáshoz elég a radar, így ha valaki csak ül és gépel, nem alszik ki
a lámpa.

Kiürülés: OCCUPIED -> VACANCY_PENDING, türelmi idő után EMPTY. Közben bármelyik
szenzor visszaviszi OCCUPIED-be.

A lámpáról nem itt döntünk, azt a LightingPolicy csinálja.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class RoomState(StrEnum):
    EMPTY = "empty"
    MOTION_DETECTED = "motion_detected"
    OCCUPIED = "occupied"
    VACANCY_PENDING = "vacancy_pending"


# Egyetlen kimenő esemény: presence_on.
EMIT_PRESENCE_ON = "presence_on"


@dataclass(frozen=True, slots=True)
class FusionInput:
    """Nyers bemenet egy szobára."""

    pir: bool
    radar_presence: bool
    timestamp_ms: int


@dataclass(frozen=True, slots=True)
class FusionResult:
    """Új állapot, bizonyosság és események."""

    state: RoomState
    confidence: float
    emitted: tuple[str, ...]


@dataclass(slots=True)
class RoomFusion:
    """Egy szoba állapotgépe."""

    confirmation_window_ms: float
    state: RoomState = RoomState.EMPTY
    confidence: float = 0.0
    _state_since_ms: int = field(default=0, init=False)
    _initialized: bool = field(default=False, init=False)
    # Melyik szenzor mikor jelzett utoljára (nem kell egy üzenetben jönniük).
    _last_pir_ms: int | None = field(default=None, init=False)
    _last_radar_ms: int | None = field(default=None, init=False)
    # utolsó bemenet, az advance-hoz
    _last_any_signal: bool = field(default=False, init=False)
    _last_input_ms: int = field(default=0, init=False)

    def _recent(self, last_ms: int | None, now_ms: int) -> bool:
        return last_ms is not None and now_ms - last_ms <= self.confirmation_window_ms

    def process(self, data: FusionInput, off_delay_ms: float) -> FusionResult:
        """Telemetria feldolgozása. off_delay_ms: türelmi idő a Predictortól."""
        if not self._initialized:
            self._state_since_ms = data.timestamp_ms
            self._initialized = True

        if data.pir:
            self._last_pir_ms = data.timestamp_ms
        if data.radar_presence:
            self._last_radar_ms = data.timestamp_ms
        any_signal = data.pir or data.radar_presence  # bármelyik jelez
        # Mindkettő kell az ablakon belül, és az egyik most is jelezzen.
        both = any_signal and self._recent(
            self._last_pir_ms, data.timestamp_ms
        ) and self._recent(self._last_radar_ms, data.timestamp_ms)
        self._last_any_signal = any_signal
        self._last_input_ms = data.timestamp_ms
        self.confidence = self._confidence(data)
        emitted: list[str] = []

        # Láncba csak a presence_on megy.
        if self.state is RoomState.EMPTY:
            if both:
                # PIR és radar: bent van valaki
                self._to(RoomState.OCCUPIED, data.timestamp_ms)
                emitted.append(EMIT_PRESENCE_ON)
            elif any_signal:
                # Egy szenzor: várunk a másikra, lámpa még nem ég.
                self._to(RoomState.MOTION_DETECTED, data.timestamp_ms)

        elif self.state is RoomState.MOTION_DETECTED:
            if both:
                # megjött a másik is
                self._to(RoomState.OCCUPIED, data.timestamp_ms)
                emitted.append(EMIT_PRESENCE_ON)
            elif not any_signal and self._elapsed(data.timestamp_ms) >= (
                self.confirmation_window_ms
            ):
                # nincs jel, lejárt -> téves riasztás
                self._to(RoomState.EMPTY, data.timestamp_ms)

        elif self.state is RoomState.OCCUPIED:
            # bent maradáshoz elég a radar
            if not data.radar_presence and not data.pir:
                # nincs jelenlét -> VACANCY_PENDING
                self._to(RoomState.VACANCY_PENDING, data.timestamp_ms)

        elif self.state is RoomState.VACANCY_PENDING:
            if any_signal:
                # Türelmi időn belül újra jel: visszajött, nem kell új presence_on.
                self._to(RoomState.OCCUPIED, data.timestamp_ms)
            elif self._elapsed(data.timestamp_ms) >= off_delay_ms:
                # Letelt a türelmi idő, lámpa le.
                self._to(RoomState.EMPTY, data.timestamp_ms)

        return FusionResult(
            state=self.state,
            confidence=self.confidence,
            emitted=tuple(emitted),
        )

    def advance(self, now_ms: int, off_delay_ms: float) -> RoomState:
        """Időalapú lépések telemetria nélkül. A node ritkán küld, ezért a lejáratokat
        a vezérlő ciklusa lépteti, az utolsó bemenetet változatlannak véve.
        """
        if not self._initialized or self._last_any_signal:
            return self.state
        if now_ms < self._last_input_ms:
            return self.state  # nem megyünk vissza az időben
        limit = {
            RoomState.MOTION_DETECTED: self.confirmation_window_ms,
            RoomState.VACANCY_PENDING: off_delay_ms,
        }.get(self.state)
        if limit is not None and self._elapsed(now_ms) >= limit:
            self._to(RoomState.EMPTY, now_ms)
        return self.state

    @property
    def state_since_ms(self) -> int:
        """Mióta van a jelenlegi állapotban (ms)."""
        return self._state_since_ms

    def _to(self, state: RoomState, timestamp_ms: int) -> None:
        self.state = state
        self._state_since_ms = timestamp_ms

    def _elapsed(self, now_ms: int) -> float:
        return float(now_ms - self._state_since_ms)

    @staticmethod
    def _confidence(data: FusionInput) -> float:
        """Bizonyosság a jelekből (noisy-OR), csak naplózáshoz."""
        evidence: list[float] = []
        if data.pir:
            evidence.append(0.45)
        if data.radar_presence:
            evidence.append(0.70)
        if not evidence:
            return 0.0
        miss = 1.0
        for p in evidence:
            miss *= 1.0 - p
        return round(1.0 - miss, 3)
