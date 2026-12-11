"""Felejtő súlyok.

Minden megfigyeléshez egy súly, ami felezési idővel csökken, új megfigyelésnél
+1. Amit gyakran csinálunk, az erős marad, a többi magától elhalványul.

A t_last miatt újraindítás után is jól számol. Minden idő ms-ben.
"""

from __future__ import annotations

from dataclasses import dataclass


def decay_factor(elapsed_ms: float, half_life_ms: float) -> float:
    """Lecsengési szorzó: 0.5 ** (elapsed / half_life). Negatív időre 1."""
    if half_life_ms <= 0:
        raise ValueError("A half_life_ms értékének pozitívnak kell lennie.")
    if elapsed_ms <= 0:
        return 1.0
    return 0.5 ** (elapsed_ms / half_life_ms)


@dataclass(slots=True)
class DecayingWeight:
    """Lecsengő súly, t_last_ms-kor érvényes értékkel. t_last_ms None, amíg
    nem használtuk.
    """

    weight: float = 0.0
    t_last_ms: int | None = None

    def _decay_to(self, now_ms: int, half_life_ms: float) -> None:
        if self.t_last_ms is None:
            # Első használat, csak az időt jegyezzük meg.
            self.t_last_ms = now_ms
            return
        if now_ms <= self.t_last_ms:
            # Régebbi időpont: se a súly, se t_last nem változik, különben a következő
            # megfigyelés túl sokat csengetne le.
            return
        factor = decay_factor(now_ms - self.t_last_ms, half_life_ms)
        self.weight *= factor
        self.t_last_ms = now_ms

    def value_at(self, now_ms: int, half_life_ms: float) -> float:
        """Súly now_ms-kor."""
        self._decay_to(now_ms, half_life_ms)
        return self.weight

    def observe(self, now_ms: int, half_life_ms: float, amount: float = 1.0) -> None:
        """Lecsengetés, aztán +amount."""
        self._decay_to(now_ms, half_life_ms)
        self.weight += amount

    def scale(self, now_ms: int, half_life_ms: float, factor: float) -> None:
        """Súly szorzása factorral (pl. negatív feedback), előtte lecsengetés."""
        self._decay_to(now_ms, half_life_ms)
        self.weight *= factor


@dataclass(slots=True)
class DecayingStats:
    """Felejtő átlag és szórás (pl. átmeneti időkhöz).

    Ugyanazzal a felezési idővel cseng le, mint a súlyok.
    """

    sum_w: float = 0.0  # súlyok összege
    sum_wx: float = 0.0  # sum(x)
    sum_wxx: float = 0.0  # sum(x^2)
    t_last_ms: int | None = None

    def _decay_to(self, now_ms: int, half_life_ms: float) -> None:
        if self.t_last_ms is None:
            self.t_last_ms = now_ms
            return
        if now_ms <= self.t_last_ms:
            return  # időben nem lépünk vissza
        factor = decay_factor(now_ms - self.t_last_ms, half_life_ms)
        self.sum_w *= factor
        self.sum_wx *= factor
        self.sum_wxx *= factor
        self.t_last_ms = now_ms

    def observe(self, now_ms: int, half_life_ms: float, x: float) -> None:
        self._decay_to(now_ms, half_life_ms)
        self.sum_w += 1.0
        self.sum_wx += x
        self.sum_wxx += x * x

    def mean(self, now_ms: int, half_life_ms: float) -> float:
        self._decay_to(now_ms, half_life_ms)
        if self.sum_w <= 0.0:
            return 0.0
        return self.sum_wx / self.sum_w

    def variance(self, now_ms: int, half_life_ms: float) -> float:
        self._decay_to(now_ms, half_life_ms)
        if self.sum_w <= 0.0:
            return 0.0
        mean = self.sum_wx / self.sum_w
        var = self.sum_wxx / self.sum_w - mean * mean
        return max(0.0, var)  # kerekítés miatt ne legyen negatív

    @property
    def effective_count(self) -> float:
        """Effektív mintaszám."""
        return self.sum_w
