"""Három, eltérő ritmusú lakó (8 szoba, 14 nap tanulás).

Mi van, ha a három lakó nem ugyanazt a napi ritmust követi? Ugyanaz, mint az
occ_3, csak a routines_large_3lako_kulonbozo.toml profillal. Futásonként ment,
így folytatható.

  .venv/bin/python scripts/run_occ3_diff.py            # hiányzó futások
  .venv/bin/python scripts/run_occ3_diff.py --only 2   # csak a 3. seed
  .venv/bin/python scripts/run_occ3_diff.py --summary  # táblázatsor
"""
from __future__ import annotations

import argparse
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from adaptive_lighting import experiments as ex  # noqa: E402
from adaptive_lighting.sim_config import load_sim_profile  # noqa: E402

CONFIG = str(REPO / "config" / "simulation_large.toml")
ROUTINES = str(REPO / "config" / "routines_large.toml")
DIFF = str(REPO / "config" / "routines_large_3lako_kulonbozo.toml")
CKPT = REPO / ".experiment-checkpoint"
COLS = ("entries", "lit", "wasted", "false_on", "acc", "pred_entry_acc", "pred_chance")


def specs(n: int) -> list[ex.RunSpec]:
    base = load_sim_profile(ROUTINES).seed
    return [ex.RunSpec("occ_3_diff", CONFIG, DIFF, train_days=14, seed=base + k) for k in range(n)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=ex.DEFAULT_SEEDS)
    ap.add_argument("--only", type=int, nargs="*")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--summary", action="store_true")
    a = ap.parse_args()
    CKPT.mkdir(exist_ok=True)
    runs = specs(a.seeds)
    path = lambda s: CKPT / f"{s.label}__{s.seed}.pkl"
    if a.summary:
        ms = [pickle.loads(path(s).read_bytes()) for s in runs if path(s).exists()]
        print(f"{len(ms)}/{len(runs)} futás")
        print(ex._row("8 szoba, 3 lakó, eltérő ritmus", ms, *COLS))
        return
    todo = [s for k, s in enumerate(runs) if not path(s).exists() and (a.only is None or k in a.only)]
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for spec, (label, metrics) in zip(todo, pool.map(ex.run_spec, todo)):
            path(spec).write_bytes(pickle.dumps(metrics))
            print("kész:", label, spec.seed, flush=True)


if __name__ == "__main__":
    main()
