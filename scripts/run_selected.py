"""Csak néhány kísérlet újrafuttatása és beírása a meglévő eredményekbe.

A teljes futás kb. másfél óra, ha csak pár dolog változott, elég azokat. Ugyanazok
a seedek, a docs/simulation-results.json "runs" részében cseréli/hozzáadja a
címkéket, és frissíti a .md sorait.

  .venv/bin/python scripts/run_selected.py proto_learn_14 proto_reactive
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from adaptive_lighting import experiments as ex  # noqa: E402
from adaptive_lighting.sim_config import load_sim_profile  # noqa: E402

CONFIG = str(REPO / "config" / "simulation_large.toml")
ROUTINES = str(REPO / "config" / "routines_large.toml")
COLS7 = ("false_off", "false_on", "dark", "wasted", "lit", "pred_entry_acc")
SCENARIO_COLS = ("entries", "lit", "wasted", "false_on", "acc", "pred_entry_acc", "pred_chance")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("labels", nargs="+")
    parser.add_argument("--out", type=Path, default=REPO / "docs" / "simulation-results.md")
    parser.add_argument("--seeds", type=int, default=ex.DEFAULT_SEEDS)
    parser.add_argument("--workers", type=int)
    args = parser.parse_args()

    by_label = {s.label: s for s in ex.all_specs(CONFIG, ROUTINES)}
    missing = [lb for lb in args.labels if lb not in by_label]
    if missing:
        sys.exit(f"Ismeretlen kísérlet: {', '.join(missing)}")
    base_seed = load_sim_profile(ROUTINES).seed
    specs = [dataclasses.replace(by_label[lb], seed=base_seed + k)
             for lb in args.labels for k in range(args.seeds)]
    results: dict[str, list] = {}
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for label, metrics in pool.map(ex.run_spec, specs):
            results.setdefault(label, []).append(metrics)

    json_path = args.out.with_suffix(".json")
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    for label, ms in results.items():
        raw["runs"][label] = [ex.summary(m) for m in ms]
    json_path.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")

    # Meglévő sort cserél, új érzékenységi sort az érzékenységi tábla végére tesz.
    names = {key: name for key, name in ex.SCENARIOS}
    lines = args.out.read_text(encoding="utf-8").splitlines()
    for label, ms in results.items():
        name = names.get(label)
        if name is None:
            print(f"{label}: a .md-ben nincs sora, csak a JSON frissült")
            continue
        old = next((i for i, ln in enumerate(lines) if ln.startswith(f"| {name} |")), None)
        if old is None:
            print(f"{label}: a .md-ben nincs sora, csak a JSON frissült")
            continue
        print(f"{label}: régi sor: {lines[old]}")
        lines[old] = ex._row(name, ms, *SCENARIO_COLS)
        print(f"{label}: új sor:   {lines[old]}")
    args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for label, ms in results.items():
        print(label, ex.cell(ms, "acc"), ex.cell(ms, "false_on"), ex.cell(ms, "lit"))


if __name__ == "__main__":
    main()
