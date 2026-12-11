"""Predictor: előrevilágítás és ideiglenes távozás.

1. Előrevilágítás: a lánc alapján a következő szoba (csak szomszéd), ha
   elég biztos és elég adat van.
2. Ideiglenes távozás: kiürüléskor megnézi, mennyire valószínű, hogy
   visszajön. Pár lépést előre lejátszik a tanult úton (folyosón át is), és
   ha visszaér, hosszabb lesz a türelmi idő.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from .sequence_model import Context, Prediction, SequenceModel


class Predictor:
    def __init__(
        self,
        model: SequenceModel,
        neighbors: Mapping[str, Sequence[str]],
        *,
        confidence_threshold: float,
        min_effective_mass: float,
        return_bonus_s: float,
        return_lookahead: int,
        return_min_probability: float,
        backoff_min_mass: float = 0.0,
    ) -> None:
        self._model = model
        self._backoff_min_mass = backoff_min_mass
        self._neighbors = {room: list(adj) for room, adj in neighbors.items()}
        self._confidence_threshold = confidence_threshold
        self._min_effective_mass = min_effective_mass
        self._return_bonus_s = return_bonus_s
        self._return_lookahead = return_lookahead
        self._return_min_probability = return_min_probability

    # -- előrevilágítás --

    def predict_next(
        self,
        chain_tokens: Sequence[str],
        current_room: str,
        context: Context,
        now_ms: int,
    ) -> Prediction | None:
        """Következő szoba, vagy None, ha nem elég biztos. Csak szomszéd lehet."""
        candidates = self._neighbors.get(current_room, [])
        if not candidates:
            return None
        # Back-off: a leghosszabb prefixtől indulunk, ha az még ritka
        # (backoff_min_mass alatt), jöhet a rövidebb. Ha elég sűrű, az dönt, akkor is,
        # ha bizonytalan.
        for pred in self._model.predictions_by_length(
            chain_tokens, candidates, context, now_ms
        ):
            if pred.effective_mass < self._backoff_min_mass:
                if self._passes(pred):
                    return pred
                continue
            return pred if self._passes(pred) else None
        return None

    def _passes(self, pred: Prediction) -> bool:
        return (
            pred.probability >= self._confidence_threshold
            and pred.effective_mass >= self._min_effective_mass
        )

    # -- ideiglenes távozás --

    def return_probability(
        self,
        exit_chain_tokens: Sequence[str],
        vacated_room: str,
        first_step_room: str,
        context: Context,
        now_ms: int,
    ) -> float:
        """Mennyire valószínű, hogy visszajön a vacated_room-ba.

        A first_step_room-tól max return_lookahead lépést megyünk a legvalószínűbb
        úton. Ha visszaér, a lépések valószínűségeinek szorzata (a legjobb út).
        """
        # kilépő tokenek + az első lépés
        tokens = list(exit_chain_tokens) + [f"{first_step_room}:presence_on"]
        return self._walk_for_return(
            tokens,
            current_room=first_step_room,
            target=vacated_room,
            context=context,
            now_ms=now_ms,
            steps_left=self._return_lookahead,
            path_prob=1.0,
        )

    def _walk_for_return(
        self,
        tokens: list[str],
        current_room: str,
        target: str,
        context: Context,
        now_ms: int,
        steps_left: int,
        path_prob: float,
    ) -> float:
        """Mohó előretekintés. Minden lépésnél a legvalószínűbb szomszéd, ha az a
        target, megvan. Szobák ismétlődhetnek, a steps_left és a
        return_min_probability állítja meg.
        """
        if steps_left <= 0:
            return 0.0
        candidates = self._neighbors.get(current_room, [])
        if not candidates:
            return 0.0
        pred = self._model.predict(tokens, candidates, context, now_ms)
        if pred is None or pred.probability < self._return_min_probability:
            return 0.0

        step_prob = path_prob * pred.probability
        if pred.next_room == target:
            return step_prob  # visszaért

        # megyünk tovább a jósolt szobába
        next_tokens = tokens + [f"{pred.next_room}:presence_on"]
        return self._walk_for_return(
            next_tokens,
            current_room=pred.next_room,
            target=target,
            context=context,
            now_ms=now_ms,
            steps_left=steps_left - 1,
            path_prob=step_prob,
        )

    def dynamic_off_delay_s(
        self,
        base_off_delay_s: float,
        exit_chain_tokens: Sequence[str],
        vacated_room: str,
        first_step_room: str,
        context: Context,
        now_ms: int,
    ) -> float:
        """Türelmi idő: base + return_bonus * P_return."""
        p_return = self.return_probability(
            exit_chain_tokens, vacated_room, first_step_room, context, now_ms
        )
        return base_off_delay_s + self._return_bonus_s * p_return
