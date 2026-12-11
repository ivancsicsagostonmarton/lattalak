"""Mérések kiértékelése.

  latency  node soros napló LATENCY_LOG = true mellett ("[LAT]" sorok), a node
           saját órájával mér, nem kell időszinkron
  sensors  a vezérlő DB-je: egy időablakban szobánként PIR és radar élek száma
           és a radarjel aránya (éjjel üres szoba: téves jel, szomszédban mozgás:
           áthallás, ülés: kimaradás)
  tof      sensor_bench CSV (t_ms,sensor,field,value): ToF alapérték, zaj,
           áthaladások mélysége és hossza
  tofraw   node soros napló TOF_DEBUG = true mellett ("[TOFRAW]" sorok):
           minták, eloszlás, és a crossing-felismerés újrajátszása régi és új
           logikával

Használat:
  python scripts/measurement_report.py latency soros_naplo.txt
  python scripts/measurement_report.py sensors data/adaptive_lighting.db \
      --from "2026-12-08 22:00" --to "2026-12-09 07:00"
  python scripts/measurement_report.py tof meropad.csv --drop-mm 300
  python scripts/measurement_report.py tofraw tof_diag.txt
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import sqlite3
import statistics
import sys
from pathlib import Path

LAT_RE = re.compile(r"\[LAT\]\s+(\w+)(.*?)\bt=(\d+)")


def _stats(name: str, values: list[float]) -> str:
    if not values:
        return f"{name}: nincs minta"
    values = sorted(values)
    p95 = values[min(len(values) - 1, round(0.95 * (len(values) - 1)))]
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    return (
        f"{name}: N = {len(values)}, átlag = {statistics.fmean(values):.0f} ms, "
        f"szórás = {sd:.0f} ms, medián = {statistics.median(values):.0f} ms, "
        f"95. percentilis = {p95:.0f} ms, min–max = {values[0]:.0f}–{values[-1]:.0f} ms"
    )


def latency(path: Path, window_ms: int) -> None:
    """Szenzorél (első PIR/radar él, amikor nem ég a lámpa) -> következő telemetria ->
    következő bekapcsoló parancs (hálózati mód), vagy -> helyi felkapcsolás
    (fallback).
    """
    events: list[tuple[int, str, str]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LAT_RE.search(line)
        if m:
            events.append((int(m.group(3)), m.group(1), m.group(2)))
    events.sort()
    to_tx, to_cmd, tx_to_cmd, to_local = [], [], [], []
    # Hálózati mód: csak lekapcsolt lámpánál számít az első él. Lámpa állapota a
    # parancsokból (0 = le, >0 = fel). Az első lekapcsolás előtti rész kimarad.
    light_on: bool | None = None
    armed_at: int | None = None
    tx_at: int | None = None
    for t, kind, rest in events:
        if kind == "cmd":
            on = "level=0" not in rest
            if on and armed_at is not None and t - armed_at <= window_ms:
                to_cmd.append(t - armed_at)
                if tx_at is not None:
                    tx_to_cmd.append(t - tx_at)
            armed_at, tx_at = None, None
            light_on = on
        elif kind in ("pir_edge", "radar_edge"):
            if light_on is False and armed_at is None:
                armed_at = t
        elif kind == "tx" and armed_at is not None and tx_at is None:
            tx_at = t
            to_tx.append(t - armed_at)
    # Fallback: a helyi felkapcsolás ugyanabban a ciklusban van, mint az él, ezért
    # pár ms-mal előtte vagy utána áll a naplóban.
    edges = [t for t, kind, _ in events if kind in ("pir_edge", "radar_edge")]
    for t, kind, _ in events:
        if kind == "local_on":
            near = [t - e for e in edges if abs(t - e) <= 50]
            if near:
                to_local.append(max(0, min(near, key=abs)))
    print(_stats("Szenzorél → telemetria elküldése", to_tx))
    print(_stats("Telemetria → fényparancs (hálózat + vezérlő)", tx_to_cmd))
    print(_stats("Szenzorél → fényparancs (hálózati vezérlés, összesen)", to_cmd))
    print(_stats("Szenzorél → helyi felkapcsolás (tartalék mód)", to_local))
    print("A fény ezután a parancsban kapott átmenettel (800 ms, helyben 500 ms) "
          "fut fel; a meghajtás kezdete a parancs pillanata.")


def _ms(text: str) -> int:
    return int(dt.datetime.fromisoformat(text).timestamp() * 1000)


def sensors(db: Path, start: str, end: str, room: str | None) -> None:
    con = sqlite3.connect(db)
    q = ("SELECT node_id, received_at_ms, pir, radar_presence FROM telemetry "
         "WHERE received_at_ms BETWEEN ? AND ? AND source = 'esp32'")
    args: list = [_ms(start), _ms(end)]
    if room:
        q += " AND node_id = ?"
        args.append(room)
    rows = con.execute(q + " ORDER BY node_id, received_at_ms", args).fetchall()
    hours = (_ms(end) - _ms(start)) / 3_600_000
    by_room: dict[str, list[tuple[int, int, int]]] = {}
    for node, ts, pir, radar in rows:
        by_room.setdefault(node, []).append((ts, pir, radar))
    print(f"Időablak: {start} – {end} ({hours:.1f} óra)")
    for node, samples in sorted(by_room.items()):
        pir_edges = sum(1 for a, b in zip(samples, samples[1:]) if b[1] and not a[1])
        radar_edges = sum(1 for a, b in zip(samples, samples[1:]) if b[2] and not a[2])
        # két üzenet között az előző állapot él
        on_ms = sum(b[0] - a[0] for a, b in zip(samples, samples[1:]) if a[2])
        span = samples[-1][0] - samples[0][0] if len(samples) > 1 else 0
        share = on_ms / span * 100 if span else 0.0
        print(f"{node}: {len(samples)} üzenet; PIR felfutó él {pir_edges} "
              f"({pir_edges / hours:.2f}/óra); radar felfutó él {radar_edges} "
              f"({radar_edges / hours:.2f}/óra); a radar az idő {share:.1f}%-ában jelzett")


def tof(path: Path, drop_mm: float) -> None:
    series: dict[str, list[tuple[int, float]]] = {}
    with path.open(encoding="utf-8", errors="replace") as f:
        for row in csv.reader(line for line in f if not line.startswith("#")):
            if len(row) != 4 or row[2] != "dist_mm":
                continue
            try:
                series.setdefault(row[1], []).append((int(row[0]), float(row[3])))
            except ValueError:
                continue
    for name, samples in sorted(series.items()):
        dists = [d for _, d in samples]
        base = statistics.median(dists)
        quiet = [d for d in dists if abs(d - base) < drop_mm / 2]
        noise = statistics.pstdev(quiet) if len(quiet) > 1 else 0.0
        passes, spikes = [], 0
        i = 0
        while i < len(samples):
            if base - samples[i][1] >= drop_mm:
                j = i
                while j < len(samples) and base - samples[j][1] >= drop_mm / 2:
                    j += 1
                depth = min(d for _, d in samples[i:j])
                dur = samples[j - 1][0] - samples[i][0]
                if j - i == 1:
                    spikes += 1
                else:
                    passes.append((depth, dur))
                i = j
            else:
                i += 1
        minutes = (samples[-1][0] - samples[0][0]) / 60000 if len(samples) > 1 else 0
        print(f"{name}: nyugalmi távolság (medián) {base:.0f} mm, zaj (szórás) ±{noise:.0f} mm, "
              f"{len(samples)} minta, {minutes:.1f} perc")
        if base < drop_mm:
            print(f"  FIGYELEM: a nyugalmi távolság kisebb a {drop_mm:.0f} mm-es küszöbnél, "
                  "ebben az elrendezésben áthaladás nem jelezhető")
        if passes:
            print(f"  áthaladás: {len(passes)} db; legkisebb távolság átlag "
                  f"{statistics.fmean(d for d, _ in passes):.0f} mm, hossz átlag "
                  f"{statistics.fmean(t for _, t in passes):.0f} ms")
        print(f"  egymintás zajimpulzus: {spikes} db")


TOFRAW_RE = re.compile(r"\[TOFRAW\] t=(\d+) side=(\S+) mm=(\d+) st=(\d+) to=(\d) "
                       r"base=(-?[\d.]+|nan) ev=(\d)")
# firmware paraméterek (device_config.h)
MIN_DROP, VALID_MAX, ALPHA, REARM_MS, SETTLE_MS = 300.0, 4000, 0.02, 400, 10_000


def _replay(samples: list[tuple[int, int]], new_logic: bool) -> list[int]:
    """Crossing-felismerés újrajátszása.

    new_logic=False: régi változat (akkor zár, ha az alapértékhez a küszöb felénél
    közelebb jön vissza).
    new_logic=True: mostani (a minimumtól kell a küszöb felével visszaemelkednie,
    távolodáskor az alapérték rögtön követ, 10 s után újra-alapérték).
    """
    events: list[int] = []
    base: float | None = None
    in_ev, last_ev, ev_min = False, -10**9, 0.0
    for t, mm in samples:
        if base is None:
            base = float(mm)
            continue
        drop = base - mm
        if not in_ev:
            if drop >= MIN_DROP and t - last_ev >= REARM_MS:
                in_ev, last_ev, ev_min = True, t, float(mm)
                events.append(t)
            elif new_logic and -drop >= MIN_DROP / 2:
                base = float(mm)
            else:
                base += ALPHA * (mm - base)
        elif new_logic:
            ev_min = min(ev_min, float(mm))
            if mm - ev_min >= MIN_DROP / 2:
                in_ev = False
                if drop >= MIN_DROP / 2:
                    base = float(mm)
            elif t - last_ev >= SETTLE_MS:
                base, in_ev = float(mm), False
        elif drop < MIN_DROP / 2:
            in_ev = False
    return events


def tofraw(path: Path) -> None:
    by_side: dict[str, list[tuple[int, int, int, int, int]]] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = TOFRAW_RE.search(line)
        if m:
            t, side, mm, st, to, _base, ev = m.groups()
            by_side.setdefault(side, []).append((int(t), int(mm), int(st), int(to), int(ev)))
    if not by_side:
        print("Nincs [TOFRAW] sor: a firmware-ben TOF_DEBUG = true kell.")
        return
    for side, rows in sorted(by_side.items()):
        span_s = (rows[-1][0] - rows[0][0]) / 1000 if len(rows) > 1 else 0.0
        valid = [(t, mm) for t, mm, _st, to, _ev in rows
                 if not to and 0 < mm <= VALID_MAX]
        status: dict[int, int] = {}
        for _t, _mm, st, _to, _ev in rows:
            status[st] = status.get(st, 0) + 1
        print(f"{side}: {len(rows)} minta {span_s:.0f} s alatt "
              f"({len(rows) / span_s if span_s else 0:.1f}/s); érvényes {len(valid)} "
              f"({len(valid) / len(rows) * 100:.0f}%); státuszkódok: "
              + ", ".join(f"{k}: {v}" for k, v in sorted(status.items()))
              + " (0 = rendben)")
        if not valid:
            print("  nincs érvényes minta: a nyaláb nem talál célt a mérési tartományon belül")
            continue
        mms = sorted(mm for _t, mm in valid)
        q = lambda f: mms[min(len(mms) - 1, int(f * len(mms)))]  # noqa: E731
        print(f"  távolság: 10% {q(0.1)} mm, medián {q(0.5)} mm, 90% {q(0.9)} mm, "
              f"min {mms[0]} mm, max {mms[-1]} mm")
        fw = sum(1 for a, b in zip(rows, rows[1:]) if b[4] and not a[4])
        old = _replay(valid, new_logic=False)
        new = _replay(valid, new_logic=True)
        t0 = rows[0][0]
        print(f"  áthaladás: a firmware szerint {fw}; visszajátszva a korábbi logikával "
              f"{len(old)}, a mostanival {len(new)}")
        print("  a korábbi logika eseményei (s): "
              + " ".join(f"{(t - t0) / 1000:.1f}" for t in old))
        print("  a mostani logika eseményei (s): "
              + " ".join(f"{(t - t0) / 1000:.1f}" for t in new))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("latency")
    p.add_argument("log", type=Path)
    p.add_argument("--window-ms", type=int, default=10_000,
                   help="a szenzorél és a parancs közti legnagyobb elfogadott idő")
    p = sub.add_parser("sensors")
    p.add_argument("db", type=Path)
    p.add_argument("--from", dest="start", required=True)
    p.add_argument("--to", dest="end", required=True)
    p.add_argument("--room")
    p = sub.add_parser("tof")
    p.add_argument("csv", type=Path)
    p.add_argument("--drop-mm", type=float, default=300.0)
    p = sub.add_parser("tofraw")
    p.add_argument("log", type=Path)
    args = parser.parse_args()
    if args.cmd == "latency":
        latency(args.log, args.window_ms)
    elif args.cmd == "sensors":
        sensors(args.db, args.start, args.end, args.room)
    elif args.cmd == "tofraw":
        tofraw(args.log)
    else:
        tof(args.csv, args.drop_mm)


if __name__ == "__main__":
    sys.exit(main())
