"""Parancssor.

Alparancsok:

- ``controller``: élő vezérlő (MQTT), valós órával, vagy ``--sim-start``-tal
  gyorsított órával
- ``simulator``: szenzorszimuláció (MQTT), ``--routines`` + ``--time-scale``
- ``demo``: vezérlő és szimulátor egy folyamatban, közös órával
- ``train``: gyors offline tanítás MQTT nélkül, a végén menti a modellt
- ``db-summary``: rekordszámok a DB-ben
- ``check-config``: config ellenőrzése

``--sim-start``: a szimulált óra kezdete (pl. ``07:00`` vagy ``2026-11-30 07:00``).
``--time-scale``: gyorsítás (10 = 10 szimulált mp / 1 valós mp). Ha a controller
és a simulator ugyanezt a kettőt kapja, egyszerre járnak.
"""

from __future__ import annotations

import argparse
import logging
import threading
from pathlib import Path

from .config import load_config
from .controller import LightingController
from .evaluator import EvalReport, evaluate
from .sim_config import load_sim_profile
from .simclock import SimClock, parse_duration_s, parse_sim_start
from .simulator import SensorSimulator
from .storage import MeasurementStore
from .trainer import train_offline

LOGGER = logging.getLogger(__name__)

# Demó kezdete: péntek 06:00 (2026-01-09). Fix dátum és seed, így minden futás
# ugyanaz.
DEMO_DEFAULT_START = "2026-01-09 06:00"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="adaptive-lighting",
        description="MQTT-alapú adaptív világításvezérlő és szenzorszimulátor.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/system.toml"),
        help="A TOML-konfiguráció útvonala.",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # -- controller --
    controller = subparsers.add_parser("controller", help="A központi vezérlő futtatása.")
    _add_clock_args(controller)

    # -- simulator --
    simulator = subparsers.add_parser("simulator", help="Szenzorszimuláció futtatása.")
    _add_routines_arg(simulator)
    _add_clock_args(simulator)

    # -- demo --
    demo = subparsers.add_parser(
        "demo",
        help="A vezérlő és a szimulátor EGYSZERRE, közös órával (MQTT-vel).",
    )
    _add_routines_arg(demo, default="config/routines_large.toml")
    _add_clock_args(demo)
    # Alapból péntek reggeltől szombat délutánig, fix seeddel. --sim-start és
    # --duration felülírja.
    demo.add_argument(
        "--duration",
        default="36h",
        help="A demó szimulált hossza (pl. '2h', '90m', '36h'). Alap: 36h "
        "(péntek 06:00 → szombat 18:00).",
    )

    # -- train --
    train = subparsers.add_parser(
        "train",
        help="Offline GYORS betanítás MQTT nélkül, szimulált idővel.",
    )
    _add_routines_arg(train)
    train.add_argument(
        "--sim-start",
        default="2026-01-05 00:00",
        help="A szimulált idő kezdete (alap: egy hétfő éjfél, hogy a hét "
        "napszak/naptípus-lefedése helyes legyen).",
    )
    train.add_argument(
        "--days",
        type=int,
        default=None,
        help="Hány szimulált napot tanítson (alap: a profil days értéke).",
    )
    train.add_argument(
        "--duration",
        default=None,
        help="A tanítás szimulált hossza (pl. '3d', '12h'); felülírja a --days-t.",
    )
    train.add_argument(
        "--verbose",
        action="store_true",
        help="Minden kiadott lámpaparancs kiírása (egyébként csak az összegző).",
    )

    # -- evaluate --
    evaluate_cmd = subparsers.add_parser(
        "evaluate",
        help="A mérési napló kiértékelése (előrejelzés-pontosság, hatékonyság).",
    )
    evaluate_cmd.add_argument(
        "--csv",
        action="store_true",
        help="A riport CSV-sorként is (fejléc + sor), összevetéshez.",
    )

    experiment = subparsers.add_parser(
        "experiment",
        help="A szimulációs kísérletek, MQTT nélkül, párhuzamosan.",
    )
    _add_routines_arg(experiment)
    experiment.add_argument(
        "--out", type=Path, default=Path("docs/simulation-results.md"),
        help="A Markdown-eredményfájl útvonala.",
    )
    experiment.add_argument(
        "--workers", type=int, default=None, help="Párhuzamos folyamatok száma."
    )
    experiment.add_argument(
        "--seeds", type=int, default=5,
        help="Hány különböző véletlenmaggal fusson minden kísérlet (átlag ± szórás).",
    )

    subparsers.add_parser("db-summary", help="Az SQLite mérési napló rekordszámai.")
    subparsers.add_parser("check-config", help="A konfiguráció ellenőrzése.")
    return parser


def _add_routines_arg(
    sub: argparse.ArgumentParser, default: str = "config/routines_large.toml"
) -> None:
    sub.add_argument(
        "--routines",
        type=Path,
        default=Path(default),
        help="A szimulációs rutinprofil (SimProfile) TOML útvonala.",
    )


def _add_clock_args(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--time-scale",
        type=float,
        default=1.0,
        help="Gyorsítás. Pl. 10 esetén 10 szimulált másodperc telik el 1 valós alatt.",
    )
    sub.add_argument(
        "--sim-start",
        default=None,
        help="A szimulált óra kezdete (pl. '07:00' vagy '2026-11-30 07:00'). "
        "Ha nincs megadva: a valós (lokális) idő.",
    )


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    config = load_config(args.config)

    if args.command == "controller":
        clock = _make_clock(args.sim_start, args.time_scale)
        LightingController(config, clock=clock).run()

    elif args.command == "simulator":
        profile = load_sim_profile(args.routines)
        sim_start_ms = parse_sim_start(args.sim_start) if args.sim_start else None
        SensorSimulator(
            config, profile, time_scale=args.time_scale, sim_start_ms=sim_start_ms
        ).run()

    elif args.command == "demo":
        _run_demo(config, args)

    elif args.command == "train":
        profile = load_sim_profile(args.routines)
        sim_start_ms = parse_sim_start(args.sim_start)
        seconds = parse_duration_s(args.duration) if args.duration else None
        report = train_offline(
            config, profile, sim_start_ms=sim_start_ms,
            days=args.days, seconds=seconds, verbose=args.verbose,
        )
        print(report.format_summary())

    elif args.command == "evaluate":
        store = MeasurementStore(config.controller.database_path)
        try:
            report = evaluate(store)
        finally:
            store.close()
        print(report.format_summary())
        if args.csv:
            print("\n# CSV")
            print(EvalReport.csv_header())
            print(report.as_csv_row())

    elif args.command == "experiment":
        from .experiments import run_all

        run_all(str(args.config), str(args.routines), args.out, args.workers, args.seeds)
        print(f"Az eredmények: {args.out}")

    elif args.command == "db-summary":
        store = MeasurementStore(config.controller.database_path)
        try:
            for table, count in store.summary().items():
                print(f"{table}: {count}")
        finally:
            store.close()

    elif args.command == "check-config":
        print(f"Érvényes konfiguráció: {len(config.rooms)} helyiség.")


def _make_clock(sim_start: str | None, time_scale: float) -> SimClock:
    if sim_start is None:
        return SimClock()  # valós idő
    return SimClock(sim_start_ms=parse_sim_start(sim_start), time_scale=time_scale)


def _run_demo(config, args) -> None:
    """Vezérlő és szimulátor egy folyamatban, közös órával. A vezérlő háttérszálon,
    a szimulátor a fő szálon fut (így a Ctrl+C mindkettőt leállítja).
    """
    profile = load_sim_profile(args.routines)
    # Ha nincs --sim-start, a fix péntek 06:00-t használjuk. Fix kezdet + seed + hossz
    # = mindig ugyanaz a futás. 36 óra = péntek + szombat eleje.
    sim_start = args.sim_start if args.sim_start else DEMO_DEFAULT_START
    sim_start_ms = parse_sim_start(sim_start)
    duration_s = parse_duration_s(args.duration)
    clock = SimClock(sim_start_ms=sim_start_ms, time_scale=args.time_scale)

    controller = LightingController(config, clock=clock)
    simulator = SensorSimulator(
        config, profile, time_scale=args.time_scale,
        sim_start_ms=sim_start_ms, duration_s=duration_s,
    )

    LOGGER.info(
        "DEMÓ indul: fix szelet %s-tól %.1f óra, %.1fx. Vezérlő + szimulátor "
        "egyszerre, közös órával. Leállítás: Ctrl+C.",
        _format_ms(sim_start_ms),
        duration_s / 3600.0,
        args.time_scale,
    )
    controller_thread = threading.Thread(target=controller.run, name="controller", daemon=True)
    controller_thread.start()
    try:
        simulator.run()  # fő szál, ide jön a Ctrl+C
    finally:
        # A szimulátor leállásakor a vezérlőt is leállítjuk.
        controller.request_stop()
        controller_thread.join(timeout=5.0)


def _format_ms(ms: int) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d %H:%M:%S")


if __name__ == "__main__":
    main()
