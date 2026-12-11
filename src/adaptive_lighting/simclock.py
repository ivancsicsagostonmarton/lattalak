"""Óra a vezérlőhöz és a szimulátorhoz.

- Valós (alap): now_ms() = time.time(), since_start_s() = valós eltelt idő.
- Gyorsított: sim_start_ms-től time_scale-szer gyorsabban megy (10x: 1 valós
  mp = 10 szimulált mp). Demóhoz és tanításhoz.

Ha a szimulátor és a vezérlő ugyanazt a sim_start_ms + time_scale-t kapja,
együtt járnak. Az idő forrása tesztekhez cserélhető (monotonic/wall).
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable


class SimClock:
    def __init__(
        self,
        sim_start_ms: int | None = None,
        time_scale: float = 1.0,
        *,
        monotonic: Callable[[], float] | None = None,
        wall_ms: Callable[[], int] | None = None,
    ) -> None:
        if time_scale <= 0:
            raise ValueError("A time_scale legyen pozitív.")
        self._time_scale = time_scale
        self._monotonic = monotonic if monotonic is not None else time.monotonic
        self._wall_ms = wall_ms if wall_ms is not None else (lambda: int(time.time() * 1000))
        self._simulated = sim_start_ms is not None
        self._sim_start_ms = sim_start_ms if sim_start_ms is not None else 0
        # innen mérjük az eltelt valós időt
        self._mono_start = self._monotonic()

    @property
    def simulated(self) -> bool:
        """Gyorsított órán vagyunk-e."""
        return self._simulated

    @property
    def time_scale(self) -> float:
        return self._time_scale

    def now_ms(self) -> int:
        """Most (ms). Valós módban a falióra, különben sim_start + eltelt * time_scale."""
        if not self._simulated:
            return self._wall_ms()
        elapsed_real_s = self._monotonic() - self._mono_start
        return self._sim_start_ms + round(elapsed_real_s * self._time_scale * 1000)

    def since_start_s(self) -> float:
        """Indulás óta eltelt szimulált idő (s)."""
        elapsed_real_s = self._monotonic() - self._mono_start
        return elapsed_real_s * self._time_scale if self._simulated else elapsed_real_s


def parse_sim_start(value: str) -> int:
    """--sim-start feldolgozása ms epochra.

    Formátumok (helyi idő):
      - "HH:MM", "HH:MM:SS" -> ma
      - "YYYY-MM-DD HH:MM", "YYYY-MM-DD HH:MM:SS"

    Helyi idő, mert a napszakok is helyi időben vannak.
    """
    value = value.strip()
    today = dt.date.today()
    fmts_timeonly = ("%H:%M:%S", "%H:%M")
    fmts_full = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")
    moment: dt.datetime | None = None
    for fmt in fmts_full:
        try:
            moment = dt.datetime.strptime(value, fmt)
            break
        except ValueError:
            continue
    if moment is None:
        for fmt in fmts_timeonly:
            try:
                t = dt.datetime.strptime(value, fmt).time()
                moment = dt.datetime.combine(today, t)
                break
            except ValueError:
                continue
    if moment is None:
        raise ValueError(
            f"Értelmezhetetlen --sim-start: {value!r}. Formátum: 'HH:MM', "
            "'HH:MM:SS', 'YYYY-MM-DD HH:MM' vagy 'YYYY-MM-DD HH:MM:SS'."
        )
    # helyi idő szerinti epoch
    return int(moment.timestamp() * 1000)


def parse_duration_s(value: str) -> int:
    """Időtartam szimulált mp-ben. Utótag: s, m, h, d (pl. '90m', '2h'), vagy sima szám."""
    value = value.strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86_400}
    if value and value[-1] in units:
        number, unit = value[:-1], units[value[-1]]
    else:
        number, unit = value, 1
    try:
        amount = float(number)
    except ValueError as exc:
        raise ValueError(
            f"Értelmezhetetlen --duration: {value!r}. Pl. '2h', '90m', '3d', '45s' "
            "vagy puszta szám (másodperc)."
        ) from exc
    if amount <= 0:
        raise ValueError("A --duration legyen pozitív.")
    return int(amount * unit)
