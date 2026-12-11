"""ControllerCore tesztek a teljes láncon, a system.toml-lal
(furdo <-> folyoso <-> dolgozo), MQTT nélkül.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from adaptive_lighting.config import load_config
from adaptive_lighting.learning.controller_core import ControllerCore, TelemetryInput
from adaptive_lighting.learning.room_fusion import RoomState

CONFIG = load_config(Path(__file__).resolve().parent.parent / "config" / "system.toml")

# hétköznap nappal (a napszak miatt fix)
BASE_MS = int(dt.datetime(2026, 11, 16, 12, 0, tzinfo=dt.UTC).timestamp() * 1000)


def make_core() -> ControllerCore:
    return ControllerCore(CONFIG)


def tel(room: str, pir: bool, radar: bool, offset_ms: int, lux: float = 0.0):
    return TelemetryInput(
        room_id=room,
        pir=pir,
        radar_presence=radar,
        illuminance_lux=lux,
        timestamp_ms=BASE_MS + offset_ms,
    )


def levels_from(commands):
    return {c.room_id: c.level for c in commands}


def test_both_sensors_switch_on() -> None:
    core = make_core()
    cmds, _ = core.process_telemetry(tel("furdo", pir=True, radar=True, offset_ms=0))
    assert core.room_state("furdo") is RoomState.OCCUPIED
    assert levels_from(cmds).get("furdo", 0) > 0  # felkapcsolt


def test_single_sensor_does_not_switch_on() -> None:
    core = make_core()
    cmds, _ = core.process_telemetry(tel("furdo", pir=False, radar=True, offset_ms=0))
    # Csak radar -> MOTION_DETECTED, nem ég.
    assert core.room_state("furdo") is RoomState.MOTION_DETECTED
    assert levels_from(cmds).get("furdo", 0) == 0


def test_stale_telemetry_ignored() -> None:
    core = make_core()
    core.process_telemetry(tel("furdo", pir=True, radar=True, offset_ms=5000))
    cmds, _ = core.process_telemetry(tel("furdo", pir=True, radar=True, offset_ms=1000))
    assert cmds == []  # régebbi -> eldobva


def test_vacancy_then_off_after_delay() -> None:
    core = make_core()
    core.process_telemetry(tel("furdo", pir=True, radar=True, offset_ms=0))
    core.process_telemetry(tel("furdo", pir=False, radar=False, offset_ms=100))
    assert core.room_state("furdo") is RoomState.VACANCY_PENDING
    # furdo off_delay 8 s, utána EMPTY és le.
    core.process_telemetry(tel("furdo", pir=False, radar=False, offset_ms=100 + 9000))
    assert core.room_state("furdo") is RoomState.EMPTY


def train_room1_to_room2(core: ControllerCore, cycles: int = 8) -> int:
    """furdo -> folyoso betanítása cycles-szor. Minden kör végén mindkét szoba kiürül,
    körök közt nagy ugrás, hogy a láncok lezáruljanak. A következő szabad offsetet
    adja vissza.
    """
    t = 0
    for _ in range(cycles):
        core.process_telemetry(tel("furdo", pir=True, radar=True, offset_ms=t))
        core.process_telemetry(tel("furdo", pir=False, radar=False, offset_ms=t + 1000))
        core.process_telemetry(tel("folyoso", pir=True, radar=True, offset_ms=t + 2000))
        core.process_telemetry(tel("folyoso", pir=False, radar=False, offset_ms=t + 3000))
        # jóval 8 s után mindkettő EMPTY
        core.process_telemetry(tel("furdo", pir=False, radar=False, offset_ms=t + 20000))
        core.process_telemetry(tel("folyoso", pir=False, radar=False, offset_ms=t + 20000))
        t += 200_000  # > chain_gap_max (180 s), lezárul a lánc
    return t


def test_prelight_neighbor_after_learning() -> None:
    # Tanítás után a furdo belépés előrevilágítja-e a folyoso-t?
    core = make_core()
    t = train_room1_to_room2(core)
    cmds, _ = core.process_telemetry(tel("furdo", pir=True, radar=True, offset_ms=t))
    levels = levels_from(cmds)
    assert levels.get("folyoso", 0) > 0  # előrevilágította a szomszédot


def test_tick_expires_prelight_and_feeds_negative() -> None:
    # Előrevilágítás, nem lép be, a tick lejáratja és lekapcsol.
    core = make_core()
    t = train_room1_to_room2(core)
    # belépés furdo-be -> folyoso előrevilágítva
    core.process_telemetry(tel("furdo", pir=True, radar=True, offset_ms=t))
    # nem lép be, jóval 12 s után lejár
    commands, feedback = core.tick(now_ms=BASE_MS + t + 20000)
    # lekapcsolt és jött negatív feedback
    assert any(c.room_id == "folyoso" and c.level == 0 for c in commands)
    assert any(f.kind == "negative" for f in feedback)


def test_prelight_is_state_independent_holds_vacancy() -> None:
    # Ürülő (VACANCY_PENDING) szobában is égve marad, ha előrevilágítás mutat rá.
    core = make_core()
    t = train_room1_to_room2(core)

    # folyoso VACANCY_PENDING-be (volt bent valaki, elment)
    core.process_telemetry(tel("folyoso", pir=True, radar=True, offset_ms=t))
    core.process_telemetry(tel("folyoso", pir=False, radar=False, offset_ms=t + 500))
    assert core.room_state("folyoso") is RoomState.VACANCY_PENDING

    # furdo belépés -> előrevilágítás a folyoso-ra, égve marad
    core.process_telemetry(tel("furdo", pir=True, radar=True, offset_ms=t + 1000))
    rt2 = core._runtime["folyoso"]
    assert rt2.prelight_until_ms is not None  # van prelight ablak

    # a 8 s off_delay már lejárt volna, de a 12 s-os prelight tartja:
    core.process_telemetry(tel("folyoso", pir=False, radar=False, offset_ms=t + 9000))
    # nem kapcsolt le
    assert core._runtime["folyoso"].commanded_level > 0


def test_button_toggles_occupied_room() -> None:
    core = make_core()
    core.process_telemetry(tel("furdo", pir=True, radar=True, offset_ms=0, lux=0.0))
    assert core.room_state("furdo") is RoomState.OCCUPIED
    # gomb: lekapcsol
    cmds, _ = core.button_pressed("furdo", now_ms=BASE_MS + 100)
    assert any(c.room_id == "furdo" and c.level == 0 for c in cmds)
    # a következő telemetriánál is sötét marad
    cmds2, _ = core.process_telemetry(tel("furdo", pir=False, radar=True, offset_ms=200))
    assert levels_from(cmds2).get("furdo", 0) == 0 or cmds2 == []


def test_unknown_room_ignored() -> None:
    core = make_core()
    cmds, feedback = core.process_telemetry(tel("nincs-ilyen", pir=True, radar=True, offset_ms=0))
    assert cmds == [] and feedback == []
