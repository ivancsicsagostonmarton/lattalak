"""Kiértékelés a DB-ből (light_commands, ground_truth, feedback_events).

Mutatók:

1. Előrejelzés pontossága: hány előrevilágítás lett találat vs. téves
   (feedback_events alapján).
2. Előrevilágítások száma és aránya (light_commands reason alapján).
3. Hatékonyság:
   - feleslegesen égett idő: égett a lámpa, de senki nem volt bent
   - megvilágított belépés: belépéskor már égett-e

A ground_truth változáskor és percenként kerül a DB-be, két minta között az
előző értéket vesszük.
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import dataclass, field

from .storage import MeasurementStore

OUTSIDE = "outside"
PREDICTIVE_PREFIXES = ("predicted_", "prelight_")


@dataclass(slots=True)
class EvalReport:
    light_commands: int = 0
    predictive_commands: int = 0
    # előrejelzés
    prelight_hits: int = 0  # belépett és maradt
    prelight_misses_no_entry: int = 0  # lejárt belépés nélkül
    prelight_rejected: int = 0  # kézzel lekapcsolva
    manual_on_events: int = 0  # kézi felkapcsolás nem jósolt szobában
    predictions_logged: int = 0  # jóslatok száma
    entries: int = 0  # belépések üres szobába
    lit_entries: int = 0  # ebből már égett
    # hatékonyság
    lamp_on_seconds: float = 0.0  # ennyi ideig égett bármelyik lámpa
    wasted_on_seconds: float = 0.0  # ebből üres szobában
    truth_samples: int = 0
    per_room_wasted: dict[str, float] = field(default_factory=dict)

    @property
    def prelight_total(self) -> int:
        return self.prelight_hits + self.prelight_misses_no_entry + self.prelight_rejected

    @property
    def prediction_accuracy(self) -> float:
        total = self.prelight_total
        return self.prelight_hits / total if total else 0.0

    @property
    def lit_entry_ratio(self) -> float:
        return self.lit_entries / self.entries if self.entries else 0.0

    @property
    def wasted_ratio(self) -> float:
        return self.wasted_on_seconds / self.lamp_on_seconds if self.lamp_on_seconds else 0.0

    def format_summary(self) -> str:
        lines = [
            "=== Kiértékelés (a mérési naplóból) ===",
            f"kiadott light/set parancs:      {self.light_commands}",
            f"  ebből prediktív (előre):      {self.predictive_commands}",
            "",
            "Előrejelzés pontossága (előrevilágítások sorsa):",
            f"  összes előrevilágítás:        {self.prelight_total}",
            f"  találat (belépett+maradt):    {self.prelight_hits}",
            f"  téves (nem lépett be):        {self.prelight_misses_no_entry}",
            f"  elutasított (kézi lekapcs.):  {self.prelight_rejected}",
            f"  TALÁLATI ARÁNY:               {self.prediction_accuracy * 100:5.1f}%",
            f"  naplózott jóslat:             {self.predictions_logged}",
            f"  kézi felkapcsolás (pozitív):  {self.manual_on_events}",
            "",
            "Belépések (ground-truth):",
            f"  belépés üres szobába:         {self.entries}",
            f"  ebből már égett a lámpa:      {self.lit_entries}",
            f"  MEGVILÁGÍTOTT BELÉPÉS ARÁNYA: {self.lit_entry_ratio * 100:5.1f}%",
            "",
            "Szabályozási hatékonyság (idő-alapú, ground-truth referenciával):",
            f"  ground-truth minták:          {self.truth_samples}",
            f"  lámpa-égés összesen:          {self.lamp_on_seconds:9.0f} mp",
            f"  ebből FELESLEGES (üres szoba):{self.wasted_on_seconds:9.0f} mp",
            f"  FELESLEGES ARÁNY:             {self.wasted_ratio * 100:5.1f}%",
        ]
        if self.per_room_wasted:
            lines.append("  feleslegesen égett idő szobánként:")
            for room, sec in sorted(self.per_room_wasted.items(), key=lambda x: -x[1]):
                if sec > 0:
                    lines.append(f"    {room:14s} {sec:8.0f} mp")
        return "\n".join(lines)

    def as_csv_row(self) -> str:
        return (
            f"{self.light_commands},{self.predictive_commands},"
            f"{self.prelight_total},{self.prelight_hits},"
            f"{self.prediction_accuracy:.4f},"
            f"{self.lamp_on_seconds:.0f},{self.wasted_on_seconds:.0f},{self.wasted_ratio:.4f},"
            f"{self.entries},{self.lit_entries},{self.lit_entry_ratio:.4f},"
            f"{self.prelight_rejected},{self.predictions_logged}"
        )

    @staticmethod
    def csv_header() -> str:
        return (
            "light_commands,predictive_commands,prelight_total,prelight_hits,"
            "prediction_accuracy,lamp_on_s,wasted_on_s,wasted_ratio,"
            "entries,lit_entries,lit_entry_ratio,prelight_rejected,predictions_logged"
        )


def evaluate(store: MeasurementStore) -> EvalReport:
    """Kiértékelés. A store-t a hívó nyitja és zárja."""
    report = EvalReport()

    commands = store.read_light_commands()
    feedback = store.read_feedback_events()
    truth = store.read_ground_truth()

    _count_commands(report, commands)
    _count_feedback(report, feedback)
    _measure_lamp_usage(report, commands, truth)
    report.predictions_logged = store.count_predictions()
    return report


def _count_commands(report: EvalReport, commands: list[tuple[int, str, int, str]]) -> None:
    report.light_commands = len(commands)
    for _ts, _room, _level, reason in commands:
        if reason.startswith(PREDICTIVE_PREFIXES):
            report.predictive_commands += 1


def _count_feedback(report: EvalReport, feedback: list[tuple[int, str, str, str]]) -> None:
    for _ts, _room, _kind, detail in feedback:
        if detail == "entered_and_stayed":
            report.prelight_hits += 1
        elif detail == "window_expired_no_entry":
            report.prelight_misses_no_entry += 1
        elif detail in ("manual_off_on_prelight", "manual_off_after_entry"):
            report.prelight_rejected += 1
        elif detail == "manual_on_unpredicted":
            report.manual_on_events += 1


def _measure_lamp_usage(
    report: EvalReport,
    commands: list[tuple[int, str, int, str]],
    truth: list[tuple[int, dict[str, str]]],
) -> None:
    """Égési idő és felesleges égés a parancsokból és a ground truthból
    (lépcsős közelítés).
    """
    report.truth_samples = len(truth)
    if len(truth) < 2:
        return

    # parancsok szobánként időrendben (bisecthez)
    cmds_by_room: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for ts, room, level, _reason in commands:
        cmds_by_room[room].append((ts, level))
    times_by_room = {room: [t for t, _ in items] for room, items in cmds_by_room.items()}

    def level_at(room: str, t: int) -> int:
        """Lámpaszint t-kor (utolsó parancs, vagy 0)."""
        times = times_by_room.get(room)
        if not times:
            return 0
        idx = bisect.bisect_right(times, t) - 1
        return cmds_by_room[room][idx][1] if idx >= 0 else 0

    # Belépés: olyan szobába ér, ahol előtte senki nem volt.
    for (_t0, occ0), (t1, occ1) in zip(truth, truth[1:], strict=False):
        before = set(occ0.values())
        for occupant, room in occ1.items():
            if room == OUTSIDE or room.startswith("transit:") or occ0.get(occupant) == room:
                continue
            if room in before:
                continue  # már volt bent valaki
            report.entries += 1
            if level_at(room, t1) > 0:
                report.lit_entries += 1

    wasted: dict[str, float] = defaultdict(float)
    # minták közti szakaszok
    for (t0, occ0), (t1, _occ1) in zip(truth, truth[1:], strict=False):
        dt_s = (t1 - t0) / 1000.0
        if dt_s <= 0:
            continue
        occupied_rooms = {r for r in occ0.values() if r != OUTSIDE}
        for room in cmds_by_room:
            if level_at(room, t0) > 0:
                report.lamp_on_seconds += dt_s
                if room not in occupied_rooms:
                    report.wasted_on_seconds += dt_s
                    wasted[room] += dt_s
    report.per_room_wasted = dict(wasted)
