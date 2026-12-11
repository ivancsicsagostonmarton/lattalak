"""RoomFusion tesztek."""

from __future__ import annotations

from adaptive_lighting.learning.room_fusion import (
    EMIT_PRESENCE_ON,
    FusionInput,
    RoomFusion,
    RoomState,
)

CONFIRM_MS = 2000.0
OFF_DELAY_MS = 8000.0


def make_fusion() -> RoomFusion:
    return RoomFusion(confirmation_window_ms=CONFIRM_MS)


def step(fusion: RoomFusion, pir: bool, radar: bool, ts: int, off_delay=OFF_DELAY_MS):
    return fusion.process(FusionInput(pir=pir, radar_presence=radar, timestamp_ms=ts), off_delay)


def test_both_sensors_required_for_occupied() -> None:
    # Csak PIR -> MOTION_DETECTED, OCCUPIED-hez kell a radar is.
    f = make_fusion()
    r1 = step(f, pir=True, radar=False, ts=0)
    assert r1.state is RoomState.MOTION_DETECTED
    assert EMIT_PRESENCE_ON not in r1.emitted  # vár, nincs esemény
    r2 = step(f, pir=True, radar=True, ts=500)
    assert r2.state is RoomState.OCCUPIED
    assert EMIT_PRESENCE_ON in r2.emitted


def test_radar_alone_goes_to_motion_detected_not_occupied() -> None:
    # Csak radar -> MOTION_DETECTED, nem OCCUPIED, nem ég.
    f = make_fusion()
    r = step(f, pir=False, radar=True, ts=0)
    assert r.state is RoomState.MOTION_DETECTED
    assert EMIT_PRESENCE_ON not in r.emitted


def test_radar_then_pir_confirms_occupied() -> None:
    # Előbb radar, aztán PIR -> OCCUPIED.
    f = make_fusion()
    step(f, pir=False, radar=True, ts=0)
    r = step(f, pir=True, radar=True, ts=500)
    assert r.state is RoomState.OCCUPIED
    assert EMIT_PRESENCE_ON in r.emitted


def test_pir_alone_does_not_switch_on() -> None:
    # Csak PIR -> MOTION_DETECTED, nem ég.
    f = make_fusion()
    r = step(f, pir=True, radar=False, ts=0)
    assert r.state is RoomState.MOTION_DETECTED
    assert EMIT_PRESENCE_ON not in r.emitted


def test_brief_pir_flash_without_confirmation_returns_empty() -> None:
    # Rövid PIR, nincs radar -> ablak után EMPTY, presence_on nélkül.
    f = make_fusion()
    step(f, pir=True, radar=False, ts=0)
    r = step(f, pir=False, radar=False, ts=int(CONFIRM_MS) + 1)
    assert r.state is RoomState.EMPTY
    assert EMIT_PRESENCE_ON not in r.emitted


def test_room_exited_emitted_on_entering_vacancy() -> None:
    # room_exited a VACANCY_PENDING-be lépéskor megy, nem a lekapcsoláskor.
    f = make_fusion()
    step(f, pir=True, radar=True, ts=0)  # OCCUPIED
    r_exit = step(f, pir=False, radar=False, ts=100)  # jelenlét megszűnt
    assert r_exit.state is RoomState.VACANCY_PENDING
    # Kiürülés csak belső állapot, nem tanuló-esemény.
    assert r_exit.emitted == ()

    # off_delay előtt még VACANCY_PENDING
    r_mid = step(f, pir=False, radar=False, ts=100 + int(OFF_DELAY_MS) - 1)
    assert r_mid.state is RoomState.VACANCY_PENDING
    # utána EMPTY, nincs esemény
    r_off = step(f, pir=False, radar=False, ts=100 + int(OFF_DELAY_MS) + 1)
    assert r_off.state is RoomState.EMPTY
    assert r_off.emitted == ()


def test_return_during_vacancy_cancels_off() -> None:
    # Türelmi időn belül a radar visszaviszi OCCUPIED-be.
    f = make_fusion()
    step(f, pir=True, radar=True, ts=0)  # OCCUPIED
    step(f, pir=False, radar=False, ts=100)  # VACANCY_PENDING
    r = step(f, pir=False, radar=True, ts=2000)  # csak radar -> vissza
    assert r.state is RoomState.OCCUPIED
    assert EMIT_PRESENCE_ON not in r.emitted  # nincs új presence_on


def test_return_during_vacancy_by_pir_alone() -> None:
    # Türelmi időn belül a PIR is visszaviszi.
    f = make_fusion()
    step(f, pir=True, radar=True, ts=0)  # OCCUPIED
    step(f, pir=False, radar=False, ts=100)  # VACANCY_PENDING
    r = step(f, pir=True, radar=False, ts=2000)  # csak PIR -> vissza
    assert r.state is RoomState.OCCUPIED


def test_occupied_held_by_radar_alone() -> None:
    # Órák óta gépel: radarral OCCUPIED marad PIR nélkül is.
    f = make_fusion()
    step(f, pir=True, radar=True, ts=0)  # OCCUPIED (mindkettővel)
    r = step(f, pir=False, radar=True, ts=100_000)  # sokkal később, csak radar
    assert r.state is RoomState.OCCUPIED  # nem kapcsol le


def test_dynamic_off_delay_extends_hold() -> None:
    # Hosszabb off_delay-jel tovább VACANCY_PENDING.
    f = make_fusion()
    step(f, pir=True, radar=True, ts=0)
    step(f, pir=False, radar=False, ts=100)
    # 8 s-nél már lekapcsolna, de most 20 s
    r = step(f, pir=False, radar=False, ts=100 + 9000, off_delay=20_000.0)
    assert r.state is RoomState.VACANCY_PENDING


def test_confidence_monotonic_with_agreeing_sensors() -> None:
    f = make_fusion()
    c_pir = f._confidence(FusionInput(pir=True, radar_presence=False, timestamp_ms=0))
    c_both = f._confidence(FusionInput(pir=True, radar_presence=True, timestamp_ms=0))
    c_none = f._confidence(FusionInput(pir=False, radar_presence=False, timestamp_ms=0))
    assert c_none == 0.0
    assert c_both > c_pir > 0.0  # több jel -> nagyobb bizonyosság


def test_occupied_stays_without_extra_events() -> None:
    # Bent mozog tovább: marad OCCUPIED, nincs új esemény.
    f = make_fusion()
    step(f, pir=True, radar=True, ts=0)  # OCCUPIED (presence_on)
    r = step(f, pir=True, radar=True, ts=1000)  # bent mozog
    assert r.state is RoomState.OCCUPIED
    assert r.emitted == ()
