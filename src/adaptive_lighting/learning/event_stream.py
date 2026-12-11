"""EventStream: eseményekből mozgásláncok.

A fúzió és a crossingok eseményeit láncokba fűzi. Ha a mozgás új szobába ér,
ad egy (prefix -> next_room) párt a SequenceModelnek. Több lánc mehet
párhuzamosan (több ember).

Egy esemény akkor megy egy lánchoz, ha a szoba szomszédos az utolsóval, és nem
telt el több idő, mint a tanult idő (max chain_gap_max_ms). Különben új lánc.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from .room_fusion import EMIT_PRESENCE_ON
from .sequence_model import Context

# Láncba kerülő események:
#   - presence_on: belépés egy szobába
#   - crossing: áthaladás egy ajtón (side-dal)
EVENT_PRESENCE_ON = EMIT_PRESENCE_ON
EVENT_CROSSING = "crossing"


@dataclass(frozen=True, slots=True)
class SensorEvent:
    """Egy szenzoresemény."""

    room: str
    kind: str
    timestamp_ms: int
    side: str | None = None  # crossingnál: melyik ajtó

    def token(self) -> str:
        """Token: szoba:típus[:oldal]"""
        if self.kind == EVENT_CROSSING and self.side is not None:
            return f"{self.room}:{EVENT_CROSSING}:{self.side}"
        return f"{self.room}:{self.kind}"


@dataclass(slots=True)
class _Chain:
    """Egy nyitott lánc."""

    tokens: list[str] = field(default_factory=list)
    last_room: str = ""
    last_ts_ms: int = 0
    # a lánc szobái sorban
    room_entry_ms: int = 0  # mikor ért az utolsó szobába
    room_start: int = 0  # a jelenlegi szoba első tokenjének indexe


# (tokens, next_room, context, now_ms, travel_ms) -> SequenceModel
ObserveCallback = Callable[[Sequence[str], str, Context, int, float | None], None]
# tanult idő egy szobapárra (ms), vagy None
TravelLookup = Callable[[str, str], float | None]
# Új lánchoz kezdő token (honnan indult valószínűleg), vagy None.
# Hosszú ülés után is meglesz így a kiindulás.
AnchorLookup = Callable[["SensorEvent"], str | None]


class EventStream:
    def __init__(
        self,
        neighbors: Mapping[str, Sequence[str]],
        *,
        chain_gap_max_ms: float,
        observe: ObserveCallback,
        travel_lookup: TravelLookup | None = None,
        default_gap_ms: float | None = None,
        anchor_lookup: AnchorLookup | None = None,
    ) -> None:
        self._anchor_lookup = anchor_lookup
        self._neighbors = {room: set(adj) for room, adj in neighbors.items()}
        self._chain_gap_max_ms = chain_gap_max_ms
        self._observe = observe
        self._travel_lookup = travel_lookup
        # Ha nincs tanult idő, ezt használjuk: a max fele.
        self._default_gap_ms = (
            default_gap_ms if default_gap_ms is not None else chain_gap_max_ms / 2.0
        )
        self._open_chains: list[_Chain] = []

    def _gap_limit(self, from_room: str, to_room: str) -> float:
        """Max szünet két esemény közt."""
        learned = self._travel_lookup(from_room, to_room) if self._travel_lookup else None
        base = learned if learned is not None else self._default_gap_ms
        # tanult idő 3x-osa, de max chain_gap_max_ms
        return min(base * 3.0, self._chain_gap_max_ms)

    def _are_neighbors(self, a: str, b: str) -> bool:
        return b in self._neighbors.get(a, set())

    def _expire_old_chains(self, now_ms: int) -> None:
        """Régi láncok lezárása."""
        self._open_chains = [
            chain
            for chain in self._open_chains
            if now_ms - chain.last_ts_ms <= self._chain_gap_max_ms
        ]

    def _find_chain_for(self, event: SensorEvent) -> _Chain | None:
        """Melyik nyitott lánchoz illik az esemény (None = új kell).

        Illik, ha ugyanabban a szobában van, vagy szomszédban időben. Több közül a
        legfrissebb.
        """
        best: _Chain | None = None
        for chain in self._open_chains:
            if event.timestamp_ms < chain.last_ts_ms:
                continue  # sorrendcsere ellen
            same_room = event.room == chain.last_room
            neighbor_step = self._are_neighbors(chain.last_room, event.room) and (
                event.timestamp_ms - chain.last_ts_ms
                <= self._gap_limit(chain.last_room, event.room)
            )
            if (same_room or neighbor_step) and (
                best is None or chain.last_ts_ms > best.last_ts_ms
            ):
                best = chain
        return best

    def process(self, event: SensorEvent, context: Context) -> None:
        """Esemény feldolgozása: lánchoz adás vagy új lánc, plusz tanulás."""
        self._expire_old_chains(event.timestamp_ms)
        chain = self._find_chain_for(event)

        if chain is None:
            # Új lánc. Ha van kezdő token (honnan jött), az lesz az első, és ebből is
            # tanulunk.
            anchor = self._anchor_lookup(event) if self._anchor_lookup else None
            tokens: list[str] = []
            room_start = 0
            if anchor is not None:
                tokens.append(anchor)
                anchor_room = anchor.split(":", 1)[0]
                if anchor_room != event.room:
                    self._observe([anchor], event.room, context, event.timestamp_ms, None)
                    room_start = 1
            tokens.append(event.token())
            chain = _Chain(
                tokens=tokens,
                last_room=event.room,
                last_ts_ms=event.timestamp_ms,
                room_entry_ms=event.timestamp_ms,
                room_start=room_start,
            )
            self._open_chains.append(chain)
            return

        entered_new_room = event.room != chain.last_room
        if entered_new_room:
            # Új szobába lépett: eddigi tokenek = prefix, új szoba = next. Minden
            # döntési pontra rögzítjük a szobán belül, így már belépéskor is van mire
            # jósolni, nem csak crossing után.
            travel_ms = float(event.timestamp_ms - chain.room_entry_ms)
            for cut in range(chain.room_start + 1, len(chain.tokens) + 1):
                self._observe(
                    list(chain.tokens[:cut]), event.room, context, event.timestamp_ms,
                    travel_ms,
                )
            chain.room_entry_ms = event.timestamp_ms
            chain.room_start = len(chain.tokens)

        # Token hozzáadása a lánchoz.
        chain.tokens.append(event.token())
        chain.last_room = event.room
        chain.last_ts_ms = event.timestamp_ms

    @property
    def open_chain_count(self) -> int:
        """Nyitott láncok száma (tesztekhez)."""
        return len(self._open_chains)

    def latest_chain_tokens(self, room_id: str) -> list[str]:
        """A szobában végződő legfrissebb lánc tokenjei, vagy üres lista."""
        best: _Chain | None = None
        for chain in self._open_chains:
            if chain.last_room == room_id and (
                best is None or chain.last_ts_ms > best.last_ts_ms
            ):
                best = chain
        return list(best.tokens) if best is not None else []

    def latest_chain_tokens_toward(self, room_id: str) -> list[str]:
        """Legfrissebb lánc, ami szomszéd szobában végződik (kézi felkapcsolás
        tanulásához).
        """
        best: _Chain | None = None
        for chain in self._open_chains:
            if self._are_neighbors(chain.last_room, room_id) and (
                best is None or chain.last_ts_ms > best.last_ts_ms
            ):
                best = chain
        return list(best.tokens) if best is not None else []
