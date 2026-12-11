"""Az összes kísérlet futtatása mentésekkel.

Ugyanaz, mint az `experiment`, de minden futás után lemezre ment, így megszakítás
után folytatható. A végén ugyanazt a Markdown és JSON kimenetet írja.

  .venv/bin/python scripts/run_all_checkpoint.py            # indítás / folytatás
  .venv/bin/python scripts/run_all_checkpoint.py --status   # hol tart
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from adaptive_lighting import experiments as ex  # noqa: E402
from adaptive_lighting.sim_config import load_sim_profile  # noqa: E402

CONFIG = str(REPO / "config" / "simulation_large.toml")
ROUTINES = str(REPO / "config" / "routines_large.toml")
CKPT = REPO / ".experiment-checkpoint"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=REPO / "docs" / "simulation-results.md")
    parser.add_argument("--seeds", type=int, default=ex.DEFAULT_SEEDS)
    parser.add_argument("--workers", type=int)
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    CKPT.mkdir(exist_ok=True)

    base_seed = load_sim_profile(ROUTINES).seed
    specs = ex.all_specs(CONFIG, ROUTINES)
    adapts = ex.adapt_specs(CONFIG, ROUTINES)
    runs = [dataclasses.replace(s, seed=base_seed + k) for s in specs for k in range(args.seeds)]
    todo = [r for r in runs if not (CKPT / f"{r.label}__{r.seed}.pkl").exists()]
    todo_a = [a for a in adapts if not (CKPT / f"adapt_{a.label}.pkl").exists()]
    print(f"kész: {len(runs) - len(todo)}/{len(runs)} futás, "
          f"{len(adapts) - len(todo_a)}/{len(adapts)} adaptáció", flush=True)
    if args.status:
        return

    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(ex.run_adaptation, a): ("a", a) for a in todo_a}
        # leghosszabbak először
        for r in sorted(todo, key=lambda x: -x.train_days):
            futures[pool.submit(ex.run_spec, r)] = ("r", r)
        for fut in as_completed(futures):
            kind, item = futures[fut]
            if kind == "a":
                label, series = fut.result()
                (CKPT / f"adapt_{item.label}.pkl").write_bytes(pickle.dumps((label, series)))
                print(f"adaptáció kész: {label}", flush=True)
            else:
                _label, metrics = fut.result()
                (CKPT / f"{item.label}__{item.seed}.pkl").write_bytes(pickle.dumps(metrics))
                print(f"kész: {item.label} (mag {item.seed})", flush=True)

    results: dict[str, list] = {}
    for r in runs:
        results.setdefault(r.label, []).append(
            pickle.loads((CKPT / f"{r.label}__{r.seed}.pkl").read_bytes()))
    adapt_results = dict(
        pickle.loads((CKPT / f"adapt_{a.label}.pkl").read_bytes()) for a in adapts
    )
    args.out.write_text(ex.format_results(results, adapt_results, args.seeds), encoding="utf-8")
    raw = {
        "seeds": [base_seed + k for k in range(args.seeds)],
        "window_start": ex.WINDOW_START.isoformat(),
        "runs": {label: [ex.summary(m) for m in ms] for label, ms in sorted(results.items())},
        "adaptation": adapt_results,
    }
    args.out.with_suffix(".json").write_text(
        json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print("KÉSZ: az eredmények kiírva", flush=True)


if __name__ == "__main__":
    main()
