"""SequenceModel: felejtő statisztika arról, hova megyünk tovább.

Egy lánc tokenekből áll (pl. dolgozo:presence_on|kozlekedo:crossing:mosdo_fele),
utána jön a következő szoba. Minden prefix-hosszra (1..max_pattern_len)
tanulunk egy (prefix -> next) párt.

Két szint:
  - közös: kulcs = prefix
  - specifikus: kulcs = (prefix, daypart, daytype)

Jóslásnál keverjük:
    α = n_spec / (n_spec + k)
    P(next) = α · P_spec(next) + (1 − α) · P_közös(next)
Laplace-simítással, csak a szomszédokra.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from .decay import DecayingStats, DecayingWeight

# prefix tokenek elválasztója
TOKEN_SEPARATOR = "|"
CONTEXT_NONE = ""  # közös szinten ez a daypart/daytype


@dataclass(frozen=True, slots=True)
class Context:
    """Napszak és nap típusa."""

    daypart: str
    daytype: str


@dataclass(frozen=True, slots=True)
class Prediction:
    """Jóslat."""

    next_room: str
    probability: float
    effective_mass: float  # effektív megfigyelésszám


@dataclass(frozen=True, slots=True)
class EdgeRecord:
    """Egy él mentéshez (nyers értékekkel). Közös szinten üres a daypart/daytype."""

    prefix: str
    daypart: str
    daytype: str
    next_room: str
    weight: float
    weight_t_last_ms: int | None
    travel_sum_w: float
    travel_sum_wx: float
    travel_sum_wxx: float
    travel_t_last_ms: int | None


@dataclass(slots=True)
class _Edge:
    """Egy él súlya és időstatisztikája."""

    weight: DecayingWeight = field(default_factory=DecayingWeight)
    travel: DecayingStats = field(default_factory=DecayingStats)


def canonical_prefix(tokens: Sequence[str]) -> str:
    """Tokenekből prefix-szöveg."""
    return TOKEN_SEPARATOR.join(tokens)


class SequenceModel:
    """Kétszintű felejtő statisztika."""

    def __init__(
        self,
        *,
        half_life_ms: float,
        max_pattern_len: int,
        specific_trust_k: float,
        weight_min: float,
        room_half_life_ms: Mapping[str, float] | None = None,
    ) -> None:
        if max_pattern_len < 1:
            raise ValueError("A max_pattern_len legalább 1 legyen.")
        self._half_life_ms = half_life_ms
        # Szobánkénti felezési idő: a prefix utolsó tokenjének szobája alapján.
        self._room_half_life = dict(room_half_life_ms or {})
        self._max_pattern_len = max_pattern_len
        self._k = specific_trust_k
        self._weight_min = weight_min
        # közös: prefix -> {next_room -> _Edge}
        self._shared: dict[str, dict[str, _Edge]] = {}
        # specifikus: (prefix, daypart, daytype) -> {next_room -> _Edge}
        self._specific: dict[tuple[str, str, str], dict[str, _Edge]] = {}
        # változott-e mentés óta
        self._dirty = False

    def half_life_for(self, prefix: str) -> float:
        """Felezési idő a prefixhez."""
        if not self._room_half_life:
            return self._half_life_ms
        last_token = prefix.rsplit(TOKEN_SEPARATOR, 1)[-1]
        room = last_token.split(":", 1)[0]
        return self._room_half_life.get(room, self._half_life_ms)

    # -- tanulás --

    def observe_chain(
        self,
        tokens: Sequence[str],
        next_room: str,
        context: Context,
        now_ms: int,
        travel_ms: float | None = None,
    ) -> None:
        """Lánc -> (prefix -> next) párok, minden hosszra, mindkét szinten."""
        if not tokens:
            return
        max_len = min(self._max_pattern_len, len(tokens))
        for length in range(1, max_len + 1):
            prefix = canonical_prefix(tokens[-length:])
            self._observe_prefix(prefix, next_room, context, now_ms, travel_ms)

    def _observe_prefix(
        self,
        prefix: str,
        next_room: str,
        context: Context,
        now_ms: int,
        travel_ms: float | None,
    ) -> None:
        hl = self.half_life_for(prefix)
        shared_edge = self._shared.setdefault(prefix, {}).setdefault(next_room, _Edge())
        shared_edge.weight.observe(now_ms, hl)
        if travel_ms is not None:
            shared_edge.travel.observe(now_ms, hl, travel_ms)

        spec_key = (prefix, context.daypart, context.daytype)
        spec_edge = self._specific.setdefault(spec_key, {}).setdefault(next_room, _Edge())
        spec_edge.weight.observe(now_ms, hl)
        if travel_ms is not None:
            spec_edge.travel.observe(now_ms, hl, travel_ms)
        self._dirty = True

    def apply_feedback(
        self,
        tokens: Sequence[str],
        next_room: str,
        context: Context,
        now_ms: int,
        factor: float,
    ) -> None:
        """Negatív feedback: az él súlyát szorozzuk, mindkét szinten."""
        if not tokens:
            return
        max_len = min(self._max_pattern_len, len(tokens))
        for length in range(1, max_len + 1):
            prefix = canonical_prefix(tokens[-length:])
            hl = self.half_life_for(prefix)
            shared = self._shared.get(prefix, {}).get(next_room)
            if shared is not None:
                shared.weight.scale(now_ms, hl, factor)
            spec = self._specific.get(
                (prefix, context.daypart, context.daytype), {}
            ).get(next_room)
            if spec is not None:
                spec.weight.scale(now_ms, hl, factor)
        self._dirty = True

    # -- lekérdezés --

    def _level_distribution(
        self,
        edges: Mapping[str, _Edge] | None,
        candidates: Sequence[str],
        now_ms: int,
        half_life_ms: float | None = None,
    ) -> tuple[dict[str, float], float]:
        """Laplace-simított eloszlás a jelölteken + tömeg. Adat nélkül egyenletes."""
        hl = half_life_ms if half_life_ms is not None else self._half_life_ms
        n = len(candidates)
        raw: dict[str, float] = {}
        total = 0.0
        for room in candidates:
            edge = edges.get(room) if edges else None
            w = edge.weight.value_at(now_ms, hl) if edge else 0.0
            raw[room] = w
            total += w
        denom = total + n  # +1 mindenkinek
        dist = {room: (raw[room] + 1.0) / denom for room in candidates}
        return dist, total

    def predict(
        self,
        tokens: Sequence[str],
        candidates: Sequence[str],
        context: Context,
        now_ms: int,
    ) -> Prediction | None:
        """Legvalószínűbb következő szoba a jelöltekből, vagy None."""
        if not candidates:
            return None
        # A leghosszabb prefix, amire van adat. Ha egyik sincs, sima Laplace.
        for pred in self.predictions_by_length(tokens, candidates, context, now_ms):
            return pred
        # nincs adat: egyenletes, 0 tömeg
        dist, _ = self._level_distribution(None, candidates, now_ms)
        best = max(candidates, key=lambda r: (dist[r], r))
        return Prediction(next_room=best, probability=dist[best], effective_mass=0.0)

    def predictions_by_length(
        self,
        tokens: Sequence[str],
        candidates: Sequence[str],
        context: Context,
        now_ms: int,
    ) -> Iterator[Prediction]:
        """Jóslat minden prefixhosszra, amire van adat, hosszabbtól rövidebbig
        (a back-offhoz).
        """
        if not candidates or not tokens:
            return
        max_len = min(self._max_pattern_len, len(tokens))
        for length in range(max_len, 0, -1):
            prefix = canonical_prefix(tokens[-length:])
            shared_edges = self._shared.get(prefix)
            spec_edges = self._specific.get(
                (prefix, context.daypart, context.daytype)
            )
            if not shared_edges and not spec_edges:
                continue
            yield self._combine(
                shared_edges, spec_edges, candidates, now_ms, self.half_life_for(prefix)
            )

    def _combine(
        self,
        shared_edges: Mapping[str, _Edge] | None,
        spec_edges: Mapping[str, _Edge] | None,
        candidates: Sequence[str],
        now_ms: int,
        half_life_ms: float | None = None,
    ) -> Prediction:
        hl = half_life_ms if half_life_ms is not None else self._half_life_ms
        shared_dist, _shared_mass = self._level_distribution(
            shared_edges, candidates, now_ms, hl
        )
        spec_dist, spec_mass = self._level_distribution(spec_edges, candidates, now_ms, hl)
        alpha = spec_mass / (spec_mass + self._k) if (spec_mass + self._k) > 0 else 0.0
        combined = {
            room: alpha * spec_dist[room] + (1.0 - alpha) * shared_dist[room]
            for room in candidates
        }
        best = max(candidates, key=lambda r: (combined[r], r))
        # tömeg = a közös szint tömege
        shared_mass = sum(
            shared_edges[r].weight.value_at(now_ms, hl)
            for r in candidates
            if shared_edges and r in shared_edges
        )
        return Prediction(
            next_room=best,
            probability=combined[best],
            effective_mass=shared_mass,
        )

    def travel_stats(
        self,
        tokens: Sequence[str],
        next_room: str,
        context: Context,
        now_ms: int,
    ) -> tuple[float, float] | None:
        """Tanult átmeneti idő (átlag, szórás) a leghosszabb illeszkedő prefixre.
        Ha van, a specifikus szintről, különben a közösről.
        """
        max_len = min(self._max_pattern_len, len(tokens)) if tokens else 0
        for length in range(max_len, 0, -1):
            prefix = canonical_prefix(tokens[-length:])
            hl = self.half_life_for(prefix)
            spec = self._specific.get(
                (prefix, context.daypart, context.daytype), {}
            ).get(next_room)
            if spec and spec.travel.effective_count > 0:
                return (
                    spec.travel.mean(now_ms, hl),
                    spec.travel.variance(now_ms, hl) ** 0.5,
                )
            shared = self._shared.get(prefix, {}).get(next_room)
            if shared and shared.travel.effective_count > 0:
                return (
                    shared.travel.mean(now_ms, hl),
                    shared.travel.variance(now_ms, hl) ** 0.5,
                )
        return None

    # -- takarítás --

    def prune(self, now_ms: int) -> int:
        """weight_min alatti élek törlése. A törölt élek számát adja vissza."""
        removed = 0
        for store in (self._shared, self._specific):
            empty_keys = []
            for key, edges in store.items():
                hl = self.half_life_for(key if isinstance(key, str) else key[0])
                dead = [
                    room
                    for room, edge in edges.items()
                    if edge.weight.value_at(now_ms, hl) < self._weight_min
                ]
                for room in dead:
                    del edges[room]
                    removed += 1
                if not edges:
                    empty_keys.append(key)
            for key in empty_keys:
                del store[key]
        if removed:
            self._dirty = True
        return removed

    # -- mentés --

    @property
    def dirty(self) -> bool:
        """Változott-e az utolsó mark_clean óta."""
        return self._dirty

    def mark_clean(self) -> None:
        """Mentés után hívjuk."""
        self._dirty = False

    def export_edges(self) -> list[EdgeRecord]:
        """Minden él mentéshez."""
        records: list[EdgeRecord] = []
        for prefix, edges in self._shared.items():
            for next_room, edge in edges.items():
                records.append(self._to_record(prefix, "", "", next_room, edge))
        for (prefix, daypart, daytype), edges in self._specific.items():
            for next_room, edge in edges.items():
                records.append(
                    self._to_record(prefix, daypart, daytype, next_room, edge)
                )
        return records

    def import_edges(self, records: list[EdgeRecord]) -> None:
        """Modell betöltése, a mostanit felülírja. A lecsengés majd olvasáskor jön."""
        self._shared.clear()
        self._specific.clear()
        for r in records:
            edge = _Edge()
            edge.weight.weight = r.weight
            edge.weight.t_last_ms = r.weight_t_last_ms
            edge.travel.sum_w = r.travel_sum_w
            edge.travel.sum_wx = r.travel_sum_wx
            edge.travel.sum_wxx = r.travel_sum_wxx
            edge.travel.t_last_ms = r.travel_t_last_ms
            if r.daypart == "" and r.daytype == "":
                self._shared.setdefault(r.prefix, {})[r.next_room] = edge
            else:
                key = (r.prefix, r.daypart, r.daytype)
                self._specific.setdefault(key, {})[r.next_room] = edge
        self._dirty = False

    @staticmethod
    def _to_record(
        prefix: str, daypart: str, daytype: str, next_room: str, edge: _Edge
    ) -> EdgeRecord:
        return EdgeRecord(
            prefix=prefix,
            daypart=daypart,
            daytype=daytype,
            next_room=next_room,
            weight=edge.weight.weight,
            weight_t_last_ms=edge.weight.t_last_ms,
            travel_sum_w=edge.travel.sum_w,
            travel_sum_wx=edge.travel.sum_wx,
            travel_sum_wxx=edge.travel.sum_wxx,
            travel_t_last_ms=edge.travel.t_last_ms,
        )
