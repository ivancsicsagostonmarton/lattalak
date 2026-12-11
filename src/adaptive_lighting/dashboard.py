"""Terminálos nézet a vezérlő kimenetéhez.

Külön terminálban fut, csak figyel. Azt mutatja, amit a vezérlő (és a
szimulátor) MQTT-re küld, mindegy, hogy szimulátor vagy valódi ESP adja a
telemetriát.

Topikok:

- ``rooms/+/state``: jelenlét-állapot
- ``rooms/+/light/set``: fényparancs és indok (``predicted_*`` = előrevilágítás)
- ``controller/status``: vezérlő életjele
- ``simulation/ground-truth``: hol vannak valójában a lakók (ha fut szimuláció)

Az alaprajz be van égetve (``_TEMPLATE``), csak a kártyák 4 belső sorát töltjük
ki. Csak erre a 8 szobás alaprajzra jó.

Kártya belső szélesség 19 cella, az emojik 2 cellának számítanak.

Indítás::

    python -m adaptive_lighting.dashboard --config config/simulation_large.toml

Ugyanazokat az MQTT_* környezeti változókat és TOML-t használja, mint a vezérlő.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from .config import AppConfig, load_config

LOGGER = logging.getLogger(__name__)
OUTSIDE = "outside"

# állapot -> felirat + ikon
STATE_VIEW: dict[str, tuple[str, str]] = {
    "empty": ("üres", "💤"),
    "motion_detected": ("mozgás", "🚶"),
    "occupied": ("bent van", "🧍"),
    "vacancy_pending": ("ürülőben", "🕓"),
}

# reason -> felirat. Az összetett indokokat (pl. "predicted_lux_on") a
# _reason_label bontja.
REASON_LABELS: dict[str, str] = {
    "occupied_lux_control": "lux-szabályzás",
    "lux_on": "lux-szabályzás",
    "lux_control": "lux-szabályzás",
    "lux_deadband": "holtsáv",
    "vacancy_delay": "kivárás",
    "vacancy_hold": "kivárás",
    "manual_on": "kézi felkapcsolás",
    "manual_off": "kézi lekapcsolás",
    "manual_override_off": "kézzel lekapcsolva",
    "empty": "lekapcsolva",
    "off": "lekapcsolva",
}

INNER_WIDTH = 19  # kártya belső szélesség

# Alaprajz sablon. {<room_id>.<0..3>} = a szoba 4 belső sora (state, truth,
# lamp, reason), 19 cellára kitöltve. A keretek és vonalak fixek.
_TEMPLATE = r"""                        {furdo_title}
                        │{furdo_0}│
                        │{furdo_1}│
                        │{furdo_2}│
                        │{furdo_3}│
                        └─────────┬─────────┘
                                  │
{eloszoba_title}   {folyoso_title}   {halo_title}   {gardrob_title}
│{eloszoba_0}│   │{folyoso_0}│   │{halo_0}│   │{gardrob_0}│
│{eloszoba_1}├───┤{folyoso_1}├───┤{halo_1}├───┤{gardrob_1}│
│{eloszoba_2}│   │{folyoso_2}│   │{halo_2}│   │{gardrob_2}│
│{eloszoba_3}│   │{folyoso_3}│   │{halo_3}│   │{gardrob_3}│
└───────────────────┘   └────┬─────────┬────┘   └───────────────────┘   └───────────────────┘
                             │         │
                 {dolgozo_title}  {nappali_title}   {konyha_title}
                 │{dolgozo_0}│  │{nappali_0}│   {konyha_e}{konyha_0}{konyha_e2}
                 │{dolgozo_1}│  │{nappali_1}├───{konyha_j}{konyha_1}{konyha_e2}
                 │{dolgozo_2}│  │{nappali_2}│   {konyha_e}{konyha_2}{konyha_e2}
                 │{dolgozo_3}│  │{nappali_3}│   {konyha_e}{konyha_3}{konyha_e2}
                 └───────────────────┘  └───────────────────┘   {konyha_bot}"""


@dataclass(slots=True)
class RoomReport:
    """Egy szoba állapota a vezérlő üzenetei alapján."""

    room_id: str
    name: str
    occupancy_state: str = ""
    light_level: int = 0
    reason: str = ""
    prelight: bool = False  # ide vár belépést (predicted_*)
    present: bool = False  # valóban van-e itt valaki (ground truth)


@dataclass(slots=True)
class DashboardModel:
    """A kirajzolandó állapot."""

    rooms: dict[str, RoomReport]
    ground_truth: dict[str, str] = field(default_factory=dict)
    last_controller_ms: int = 0
    controller_online: bool = False
    controller_status_ms: int = 0


# --- kirajzolás ---


class Dashboard:
    """A kitöltött alaprajzot rajzolja ki. Ha nem terminál a kimenet, csak sorban
    kiírja.
    """

    def __init__(self, config: AppConfig, *, stream: TextIO | None = None) -> None:
        self._config = config
        self._stream = stream if stream is not None else sys.stdout
        self._interactive = self._stream.isatty()
        self._previous_line_count = 0
        self._started = False

    def start(self) -> None:
        if self._interactive and not self._started:
            self._stream.write("\x1b[?25l")  # kurzor el
            self._stream.flush()
            self._started = True

    def stop(self) -> None:
        if self._interactive and self._started:
            self._stream.write("\x1b[?25h\n")  # kurzor vissza
            self._stream.flush()
            self._started = False

    def render(self, model: DashboardModel) -> None:
        lines = self._build_lines(model)
        if self._interactive:
            self._render_interactive(lines)
        else:
            self._render_plain(lines)

    def _render_interactive(self, lines: list[str]) -> None:
        output: list[str] = []
        if self._previous_line_count:
            output.append(f"\x1b[{self._previous_line_count}A")
        for line in lines:
            output.append("\x1b[2K" + line + "\n")
        extra = self._previous_line_count - len(lines)
        for _ in range(max(0, extra)):
            output.append("\x1b[2K\n")
        self._stream.write("".join(output))
        self._stream.flush()
        self._previous_line_count = len(lines)

    def _render_plain(self, lines: list[str]) -> None:
        self._stream.write("\n".join(lines) + "\n\n")
        self._stream.flush()

    def _build_lines(self, model: DashboardModel) -> list[str]:
        header = self._header_line(model)
        rule = "─" * 100
        plan = self._plan_lines(model)
        truth = self._truth_line(model)
        legend = (
            "Jelek: 🧍 bent · 🚶 mozgás · 🕓 ürülőben · 💤 üres   "
            "💡/⚫ lámpa   🔮 előrevilágítás (vastag keret)   👤 valós"
        )
        return [header, rule, ""] + plan + ["", truth, legend]

    def _header_line(self, model: DashboardModel) -> str:
        if model.last_controller_ms == 0 and model.controller_status_ms == 0:
            return "Lattalak vezérlő-monitor    ⏳ várakozás a vezérlő üzeneteire…"
        age_s = (_now_ms() - model.controller_status_ms) / 1000.0
        if model.controller_online and age_s < 15:
            status = f"🟢 vezérlő él ({max(0.0, age_s):4.1f} s)"
        elif model.controller_status_ms == 0:
            status = "🟡 nincs még életjel"
        else:
            status = f"🔴 vezérlő nem válaszol ({age_s:4.1f} s)"
        lit = sum(1 for r in model.rooms.values() if r.light_level > 0)
        total = len(model.rooms)
        return f"Lattalak vezérlő-monitor    {status}    💡 {lit}/{total} lámpa ég"

    def _plan_lines(self, model: DashboardModel) -> list[str]:
        """Sablon kitöltése."""
        fields: dict[str, str] = {}
        for room_id, report in model.rooms.items():
            body, title, bottom, predicted = _render_room(report)
            fields[f"{room_id}_title"] = title
            for i, line in enumerate(body):
                fields[f"{room_id}_{i}"] = line
            # a konyha kártyájának szélei és alja külön jelölők (vastag keret)
            fields[f"{room_id}_e"] = "┃" if predicted else "│"
            fields[f"{room_id}_e2"] = "┃" if predicted else "│"
            fields[f"{room_id}_j"] = "┨" if predicted else "┤"
            fields[f"{room_id}_bot"] = bottom
        # hiányzó jelölők alapértéke
        return _TEMPLATE.format_map(_SafeDict(fields)).split("\n")

    def _truth_line(self, model: DashboardModel) -> str:
        if not model.ground_truth:
            return (
                "Valós pozíció (szimulátor, referencia): nincs adat "
                "(a vezérlőteszt enélkül is fut)"
            )
        parts: list[str] = []
        for occupant_id in sorted(model.ground_truth):
            location = model.ground_truth[occupant_id]
            if location == OUTSIDE:
                parts.append(f"{occupant_id}: 🚪 kívül")
            else:
                parts.append(f"{occupant_id}: 📍 {_room_name(self._config, location)}")
        return "Valós pozíció (szimulátor, referencia):  " + "   ".join(parts)


class _SafeDict(dict):
    """format_map-hez: hiányzó jelölő helyett üres sor."""

    def __missing__(self, key: str) -> str:
        if key.endswith("_title"):
            return "┌" + "─" * INNER_WIDTH + "┐"
        if key.endswith("_bot"):
            return "└" + "─" * INNER_WIDTH + "┘"
        if key.endswith("_e") or key.endswith("_e2"):
            return "│"
        if key.endswith("_j"):
            return "┤"
        return " " * INNER_WIDTH


# --- egy szoba kártyája ---


def _render_room(report: RoomReport) -> tuple[list[str], str, str, bool]:
    """A szoba 4 sora, címsora, alsó kerete, és hogy előrevilágított-e."""
    predicted = report.prelight
    hbar = "━" if predicted else "─"
    lt, rt = ("┏", "┓") if predicted else ("┌", "┐")
    lb, rb = ("┗", "┛") if predicted else ("└", "┘")

    state_label, state_icon = STATE_VIEW.get(
        report.occupancy_state or "empty", STATE_VIEW["empty"]
    )
    state_line = f"{state_icon} {state_label}"
    truth_line = "👤 valóban itt" if report.present else "👤 —"
    lamp_icon = "💡" if report.light_level > 0 else "⚫"
    gauge = _level_gauge(report.light_level, width=8)
    lamp_line = f"{lamp_icon} {gauge} {report.light_level:3d}%"
    reason_line = "🔮 előrevilágítás" if predicted else _reason_label(report.reason)

    body = [
        _pad(" " + state_line, INNER_WIDTH),
        _pad(" " + truth_line, INNER_WIDTH),
        _pad(" " + lamp_line, INNER_WIDTH),
        _pad(" " + reason_line, INNER_WIDTH),
    ]
    title = lt + _title(report.name, hbar) + rt
    bottom = lb + hbar * INNER_WIDTH + rb
    return body, title, bottom, predicted


def _title(name: str, hbar: str) -> str:
    """Felső keret a szoba nevével."""
    label = f"{hbar} {name} "
    gap = INNER_WIDTH - _display_width(label)
    if gap < 0:
        return _truncate(label, INNER_WIDTH)
    return label + hbar * gap


# --- MQTT ---


class DashboardMonitor:
    """Figyeli a vezérlő üzeneteit és frissíti a nézetet."""

    def __init__(
        self,
        config: AppConfig,
        *,
        dashboard: Dashboard | None = None,
        refresh_hz: float = 4.0,
    ) -> None:
        if refresh_hz <= 0:
            raise ValueError("A frissítési frekvencia legyen pozitív.")
        # Lusta import, hogy a Dashboard MQTT nélkül is tesztelhető legyen.
        from .mqtt_client import MqttClient

        self._config = config
        self._dashboard = dashboard if dashboard is not None else Dashboard(config)
        self._refresh_s = 1.0 / refresh_hz
        self._mqtt = MqttClient(config.mqtt, client_id="adaptive-lighting-dashboard")
        self._lock = threading.Lock()
        self._model = DashboardModel(
            rooms={
                room.id: RoomReport(room_id=room.id, name=room.name)
                for room in config.rooms
            }
        )

    def run(self) -> None:
        self._mqtt.subscribe(self._mqtt.topic("rooms/+/state"), self._on_state)
        self._mqtt.subscribe(self._mqtt.topic("rooms/+/light/set"), self._on_light)
        self._mqtt.subscribe(self._mqtt.topic("controller/status"), self._on_status)
        self._mqtt.subscribe(self._mqtt.topic("simulation/ground-truth"), self._on_truth)
        self._mqtt.connect()
        self._dashboard.start()
        try:
            while True:
                with self._lock:
                    snapshot = self._snapshot()
                self._dashboard.render(snapshot)
                time.sleep(self._refresh_s)
        except KeyboardInterrupt:
            pass
        finally:
            self._dashboard.stop()
            self._mqtt.close()

    def _snapshot(self) -> DashboardModel:
        return DashboardModel(
            rooms={rid: _copy_report(rep) for rid, rep in self._model.rooms.items()},
            ground_truth=dict(self._model.ground_truth),
            last_controller_ms=self._model.last_controller_ms,
            controller_online=self._model.controller_online,
            controller_status_ms=self._model.controller_status_ms,
        )

    def _on_state(self, topic: str, payload: bytes) -> None:
        data = _safe_json(payload, topic)
        if data is None:
            return
        room_id = data.get("room_id")
        with self._lock:
            report = self._model.rooms.get(room_id) if isinstance(room_id, str) else None
            if report is None:
                return
            state = data.get("occupancy_state")
            if isinstance(state, str):
                report.occupancy_state = state
            self._model.last_controller_ms = _now_ms()

    def _on_light(self, topic: str, payload: bytes) -> None:
        data = _safe_json(payload, topic)
        if data is None:
            return
        room_id = data.get("room_id")
        with self._lock:
            report = self._model.rooms.get(room_id) if isinstance(room_id, str) else None
            if report is None:
                return
            level = data.get("level")
            if isinstance(level, int) and not isinstance(level, bool):
                report.light_level = level
            reason = data.get("reason")
            if isinstance(reason, str):
                report.reason = reason
                report.prelight = reason.startswith("predicted_") and report.light_level > 0
            self._model.last_controller_ms = _now_ms()

    def _on_status(self, topic: str, payload: bytes) -> None:
        data = _safe_json(payload, topic)
        if data is None:
            return
        online = data.get("online")
        with self._lock:
            if isinstance(online, bool):
                self._model.controller_online = online
            self._model.controller_status_ms = _now_ms()
            self._model.last_controller_ms = _now_ms()

    def _on_truth(self, topic: str, payload: bytes) -> None:
        data = _safe_json(payload, topic)
        if data is None:
            return
        occupants = data.get("occupants")
        if not isinstance(occupants, dict):
            return
        clean = {str(k): v for k, v in occupants.items() if isinstance(v, str)}
        present_rooms = set(clean.values())
        with self._lock:
            self._model.ground_truth = clean
            for room_id, report in self._model.rooms.items():
                report.present = room_id in present_rooms


# --- segédek ---


def _copy_report(report: RoomReport) -> RoomReport:
    return RoomReport(
        room_id=report.room_id,
        name=report.name,
        occupancy_state=report.occupancy_state,
        light_level=report.light_level,
        reason=report.reason,
        prelight=report.prelight,
        present=report.present,
    )


def _reason_label(reason: str) -> str:
    if not reason:
        return "lekapcsolva"
    if reason in REASON_LABELS:
        return REASON_LABELS[reason]
    if reason.startswith("predicted_") or reason.startswith("prelight_hold"):
        return "előrevilágítás"
    if reason.startswith("prelight_expired"):
        return "elővilágítás lejárt"
    if "lux" in reason:
        return "lux-szabályzás"
    if "manual_off" in reason:
        return "kézi lekapcsolás"
    if "manual" in reason:
        return "kézi felkapcsolás"
    return reason


def _safe_json(payload: bytes, topic: str) -> dict[str, Any] | None:
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        LOGGER.debug("Nem JSON üzenet a monitorban: %s", topic)
        return None
    return data if isinstance(data, dict) else None


def _level_gauge(level: int, width: int = 8) -> str:
    filled = int(round(min(100, max(0, level)) / 100 * width))
    return "▕" + "█" * filled + " " * (width - filled) + "▏"


def _room_name(config: AppConfig, room_id: str) -> str:
    room = config.room_by_id.get(room_id)
    return room.name if room is not None else room_id


def _display_width(text: str) -> int:
    """Hány cella széles a szöveg a terminálban. Wide/Fullwidth (emojik) 2, minden
    más 1, a nulla szélességűek 0.
    """
    width = 0
    for char in text:
        if unicodedata.combining(char):
            continue
        if unicodedata.east_asian_width(char) in ("W", "F"):
            width += 2
        else:
            width += 1
    return width


def _pad(text: str, width: int) -> str:
    if _display_width(text) > width:
        text = _truncate(text, width)
    gap = width - _display_width(text)
    return text + " " * max(0, gap)


def _truncate(text: str, max_width: int) -> str:
    if _display_width(text) <= max_width:
        return text
    result = ""
    width = 0
    for char in text:
        char_width = _display_width(char)
        if width + char_width > max_width - 1:  # hely a "…"-nek
            return result + "…"
        result += char
        width += char_width
    return result


def _now_ms() -> int:
    return int(time.time() * 1000)


# --- main ---


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="adaptive-lighting-dashboard",
        description=(
            "Önálló terminálos vizsgáló nézet a vezérlő kimenetéről. Külön "
            "terminálban fut; nem indít és nem módosít semmit a vezérlőn vagy a "
            "szimulátoron kívül."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/system.toml"),
        help="A TOML-konfiguráció útvonala.",
    )
    parser.add_argument(
        "--refresh-hz",
        type=float,
        default=4.0,
        help="A nézet újrarajzolásának frekvenciája másodpercenként.",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="WARNING",
        help="Naplószint. A nézet alapból csak a figyelmeztetéseket mutatja.",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    config = load_config(args.config)
    DashboardMonitor(config, refresh_hz=args.refresh_hz).run()


if __name__ == "__main__":
    main()
