"""TOML config betöltése és ellenőrzése."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class MqttConfig:
    host: str
    port: int
    keepalive_s: int
    base_topic: str
    username: str | None
    password: str | None


@dataclass(frozen=True, slots=True)
class ControllerConfig:
    database_path: Path
    confirmation_window_s: float
    prelight_ttl_s: float
    lux_deadband: float
    brightness_gain: float
    # A tanuló modell paraméterei.
    half_life_ms: float
    confidence_threshold: float
    max_pattern_len: int
    chain_gap_max_ms: float
    return_bonus: float
    specific_trust_k: float
    weight_min: float
    feedback_decay: float
    # Vezérlő (MQTT) paraméterek.
    light_transition_ms: int  # light/set átmenet ideje
    heartbeat_s: float  # életjel gyakorisága (node fallbackhez)
    model_save_s: float  # modell mentése ennyi időnként (ha változott)
    # --- opcionális mezők, alapértékkel ---
    # Időzóna a napszakokhoz (pl. "Europe/Budapest" vagy "UTC"). None = a gép
    # időzónája. A szimulátor is ezt használja.
    timezone: str | None = None
    # Back-off: ennél ritkább hosszú prefix helyett a rövidebbet nézi. 0 = ki
    # (szimulációban nem segített, csak több felesleges égést okozott).
    backoff_min_mass: float = 0.0
    # Belépés után eddig a kézi lekapcsolás még negatív jel az előrevilágításra.
    entry_feedback_window_s: float = 30.0
    # Üres szobában ennyi ideig ég a kézzel felkapcsolt lámpa.
    manual_on_hold_s: float = 600.0
    # True: előrevilágítás a tanult idő alapján (később indulhat). False: azonnal,
    # prelight_ttl_s-ig.
    prelight_learned_timing: bool = False
    prelight_lead_s: float = 3.0  # ennyivel az érkezés előtt kapcsol
    prelight_max_s: float = 60.0  # előrevilágítás max hossza
    # Napszakonkénti max fényerő (pl. éjjel tompább): napszak -> %.
    level_caps: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class DaypartBand:
    name: str
    start_hour: float


@dataclass(frozen=True, slots=True)
class DaypartConfig:
    bands: tuple[DaypartBand, ...]
    daypart_drift: float  # mennyit csúszhat (óra), 0 = fix
    weekend_days: tuple[int, ...]  # 0=hétfő .. 6=vasárnap

    def daypart_at(self, hour: float) -> str:
        """Melyik sávba esik az adott óra (0..24). A sávok start_hour szerint rendezve,
        körbeérnek.
        """
        chosen = self.bands[-1].name
        for band in self.bands:
            if hour >= band.start_hour:
                chosen = band.name
        return chosen


@dataclass(frozen=True, slots=True)
class RoomConfig:
    id: str
    name: str
    neighbors: tuple[str, ...]
    desired_lux: float
    ambient_lux: float
    led_max_lux: float
    off_delay_s: float
    # Opcionális: oldal neve -> melyik szomszéd felé néz.
    crossing_sides: tuple[tuple[str, str], ...] = ()
    # Opcionális felezési idő ehhez a szobához.
    half_life_ms: float | None = None


@dataclass(frozen=True, slots=True)
class RuleConfig:
    """Opcionális fix előrevilágító szabály."""

    origin: str
    entry_side: str | None
    daypart: str | None
    daytype: str | None
    target: str


@dataclass(frozen=True, slots=True)
class AppConfig:
    mqtt: MqttConfig
    controller: ControllerConfig
    dayparts: DaypartConfig
    rooms: tuple[RoomConfig, ...]
    rules: tuple[RuleConfig, ...]

    @property
    def room_by_id(self) -> dict[str, RoomConfig]:
        return {room.id: room for room in self.rooms}


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path).expanduser().resolve()
    with config_path.open("rb") as config_file:
        raw = tomllib.load(config_file)

    mqtt_raw = _table(raw, "mqtt")
    controller_raw = _table(raw, "controller")
    rooms_raw = raw.get("rooms")
    if not isinstance(rooms_raw, list) or not rooms_raw:
        raise ValueError("Legalább egy [[rooms]] bejegyzés szükséges.")

    mqtt = MqttConfig(
        host=os.getenv("MQTT_HOST", _string(mqtt_raw, "host")),
        port=_env_int("MQTT_PORT", _integer(mqtt_raw, "port")),
        keepalive_s=_integer(mqtt_raw, "keepalive_s"),
        base_topic=_string(mqtt_raw, "base_topic").strip("/"),
        username=os.getenv("MQTT_USERNAME") or None,
        password=os.getenv("MQTT_PASSWORD") or None,
    )
    if bool(mqtt.username) != bool(mqtt.password):
        raise ValueError("Az MQTT_USERNAME és MQTT_PASSWORD csak együtt adható meg.")

    database_path = Path(_string(controller_raw, "database_path"))
    if not database_path.is_absolute():
        database_path = config_path.parent.parent / database_path

    controller = ControllerConfig(
        database_path=database_path.resolve(),
        confirmation_window_s=_positive_number(controller_raw, "confirmation_window_s"),
        prelight_ttl_s=_positive_number(controller_raw, "prelight_ttl_s"),
        lux_deadband=_positive_number(controller_raw, "lux_deadband"),
        brightness_gain=_positive_number(controller_raw, "brightness_gain"),
        half_life_ms=_positive_number(controller_raw, "half_life_ms"),
        confidence_threshold=_probability(controller_raw, "confidence_threshold"),
        max_pattern_len=_positive_integer(controller_raw, "max_pattern_len"),
        chain_gap_max_ms=_positive_number(controller_raw, "chain_gap_max_ms"),
        return_bonus=_positive_number(controller_raw, "return_bonus", allow_zero=True),
        specific_trust_k=_positive_number(controller_raw, "specific_trust_k"),
        weight_min=_positive_number(controller_raw, "weight_min"),
        feedback_decay=_probability(controller_raw, "feedback_decay"),
        light_transition_ms=_positive_integer(controller_raw, "light_transition_ms"),
        heartbeat_s=_positive_number(controller_raw, "heartbeat_s"),
        model_save_s=_positive_number(controller_raw, "model_save_s"),
        timezone=_optional_string(controller_raw, "timezone"),
        backoff_min_mass=_optional_number(controller_raw, "backoff_min_mass", 0.0),
        entry_feedback_window_s=_optional_number(
            controller_raw, "entry_feedback_window_s", 30.0
        ),
        manual_on_hold_s=_optional_number(controller_raw, "manual_on_hold_s", 600.0),
        prelight_learned_timing=_optional_bool(
            controller_raw, "prelight_learned_timing", False
        ),
        prelight_lead_s=_optional_number(controller_raw, "prelight_lead_s", 3.0),
        prelight_max_s=_optional_number(controller_raw, "prelight_max_s", 60.0),
        level_caps=_level_caps(controller_raw.get("level_caps", {})),
    )

    dayparts = _parse_dayparts(_table(raw, "dayparts"))
    unknown_caps = {name for name, _ in controller.level_caps} - {
        band.name for band in dayparts.bands
    }
    if unknown_caps:
        raise ValueError(f"A level_caps ismeretlen napszakokra hivatkozik: {sorted(unknown_caps)}")
    if controller.timezone is not None:
        from .timecontext import resolve_timezone

        resolve_timezone(controller.timezone)  # hibát dob, ha rossz

    rooms = tuple(_parse_room(room) for room in rooms_raw)
    _validate_topology(rooms)

    rules_raw = raw.get("rules", [])
    if not isinstance(rules_raw, list):
        raise ValueError("A [[rules]] értékének listának kell lennie.")
    known_room_ids = {room.id for room in rooms}
    known_dayparts = {band.name for band in dayparts.bands}
    rules = tuple(
        _parse_rule(rule, known_room_ids, known_dayparts) for rule in rules_raw
    )

    return AppConfig(
        mqtt=mqtt,
        controller=controller,
        dayparts=dayparts,
        rooms=rooms,
        rules=rules,
    )


def _parse_dayparts(raw: dict[str, Any]) -> DaypartConfig:
    bands_raw = raw.get("bands")
    if not isinstance(bands_raw, list) or not bands_raw:
        raise ValueError("A [dayparts] legalább egy sávot (bands) igényel.")
    bands: list[DaypartBand] = []
    seen_names: set[str] = set()
    for item in bands_raw:
        if not isinstance(item, dict):
            raise ValueError("Minden napszak-sávnak táblának kell lennie.")
        name = _identifier(item, "name")
        if name in seen_names:
            raise ValueError(f"Ismétlődő napszak-sáv: {name}")
        seen_names.add(name)
        start_hour = _number(item, "start_hour")
        if not 0 <= start_hour < 24:
            raise ValueError("A start_hour a [0, 24) tartományba essen.")
        bands.append(DaypartBand(name=name, start_hour=start_hour))
    bands.sort(key=lambda band: band.start_hour)
    if bands[0].start_hour != 0:
        raise ValueError("A napszak-sávoknak 0:00-nál kell kezdődniük.")
    if len({band.start_hour for band in bands}) != len(bands):
        raise ValueError("A napszak-sávok kezdete nem lehet azonos.")

    daypart_drift = _positive_number(raw, "daypart_drift", allow_zero=True)

    weekend_raw = raw.get("weekend_days", [5, 6])
    if not isinstance(weekend_raw, list) or not all(
        isinstance(day, int) and not isinstance(day, bool) and 0 <= day <= 6
        for day in weekend_raw
    ):
        raise ValueError("A weekend_days 0..6 közötti egészek listája legyen.")

    return DaypartConfig(
        bands=tuple(bands),
        daypart_drift=daypart_drift,
        weekend_days=tuple(sorted(set(weekend_raw))),
    )


def _parse_rule(
    raw: Any, known_rooms: set[str], known_dayparts: set[str]
) -> RuleConfig:
    if not isinstance(raw, dict):
        raise ValueError("Minden szabálynak táblának kell lennie.")
    origin = _identifier(raw, "origin")
    target = _identifier(raw, "target")
    if origin not in known_rooms:
        raise ValueError(f"A szabály ismeretlen origin szobára hivatkozik: {origin}")
    if target not in known_rooms:
        raise ValueError(f"A szabály ismeretlen target szobára hivatkozik: {target}")
    entry_side = _optional_string(raw, "entry_side")
    daypart = _optional_string(raw, "daypart")
    if daypart is not None and daypart not in known_dayparts:
        raise ValueError(f"A szabály ismeretlen napszakra hivatkozik: {daypart}")
    daytype = _optional_string(raw, "daytype")
    if daytype is not None and daytype not in ("weekday", "weekend"):
        raise ValueError("A szabály daytype mezője csak 'weekday' vagy 'weekend' lehet.")
    return RuleConfig(
        origin=origin,
        entry_side=entry_side,
        daypart=daypart,
        daytype=daytype,
        target=target,
    )


def _parse_room(raw: Any) -> RoomConfig:
    if not isinstance(raw, dict):
        raise ValueError("Minden szobabejegyzésnek táblának kell lennie.")
    neighbors = raw.get("neighbors")
    if not isinstance(neighbors, list) or not all(isinstance(item, str) for item in neighbors):
        raise ValueError("A szoba neighbors mezője szöveges lista legyen.")

    crossing_raw = raw.get("crossing_sides", {})
    if not isinstance(crossing_raw, dict) or not all(
        isinstance(side, str) and isinstance(target, str)
        for side, target in crossing_raw.items()
    ):
        raise ValueError("A crossing_sides szöveg->szöveg leképezés (tábla) legyen.")
    crossing_sides = tuple(sorted(crossing_raw.items()))

    half_life_ms: float | None = None
    if "half_life_ms" in raw:
        half_life_ms = _positive_number(raw, "half_life_ms")

    return RoomConfig(
        id=_identifier(raw, "id"),
        name=_string(raw, "name"),
        neighbors=tuple(neighbors),
        desired_lux=_positive_number(raw, "desired_lux"),
        ambient_lux=_positive_number(raw, "ambient_lux", allow_zero=True),
        led_max_lux=_positive_number(raw, "led_max_lux"),
        off_delay_s=_positive_number(raw, "off_delay_s"),
        crossing_sides=crossing_sides,
        half_life_ms=half_life_ms,
    )


def _validate_topology(rooms: tuple[RoomConfig, ...]) -> None:
    ids = [room.id for room in rooms]
    if len(ids) != len(set(ids)):
        raise ValueError("A szobaazonosítók nem lehetnek azonosak.")
    known = set(ids)
    for room in rooms:
        unknown = set(room.neighbors) - known
        if unknown:
            raise ValueError(f"A(z) {room.id} ismeretlen szomszédai: {sorted(unknown)}")
        if room.id in room.neighbors:
            raise ValueError(f"A(z) {room.id} nem lehet saját maga szomszédja.")
        for neighbor in room.neighbors:
            reverse = next(item for item in rooms if item.id == neighbor)
            if room.id not in reverse.neighbors:
                raise ValueError(f"A topológia nem szimmetrikus: {room.id} <-> {neighbor}")
        for side, target in room.crossing_sides:
            if target not in room.neighbors:
                raise ValueError(
                    f"A(z) {room.id} '{side}' áthaladás-oldala nem szomszéd "
                    f"szobára mutat: {target}"
                )


def _table(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"Hiányzó vagy hibás [{key}] konfigurációs tábla.")
    return value


def _string(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"A(z) {key} mezőnek nem üres szövegnek kell lennie.")
    return value.strip()


def _optional_string(raw: dict[str, Any], key: str) -> str | None:
    if key not in raw or raw.get(key) is None:
        return None
    return _string(raw, key)


def _identifier(raw: dict[str, Any], key: str) -> str:
    value = _string(raw, key)
    if not all(character.isalnum() or character in "-_" for character in value):
        raise ValueError(f"A(z) {key} csak betűt, számot, kötőjelet és aláhúzást tartalmazhat.")
    return value


def _integer(raw: dict[str, Any], key: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"A(z) {key} mezőnek egész számnak kell lennie.")
    return value


def _positive_integer(raw: dict[str, Any], key: str) -> int:
    value = _integer(raw, key)
    if value <= 0:
        raise ValueError(f"A(z) {key} mezőnek pozitívnak kell lennie.")
    return value


def _number(raw: dict[str, Any], key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"A(z) {key} mezőnek számnak kell lennie.")
    return float(value)


def _positive_number(raw: dict[str, Any], key: str, *, allow_zero: bool = False) -> float:
    value = _number(raw, key)
    if value < 0 if allow_zero else value <= 0:
        qualifier = "nemnegatívnak" if allow_zero else "pozitívnak"
        raise ValueError(f"A(z) {key} mezőnek {qualifier} kell lennie.")
    return value


def _percentage(raw: dict[str, Any], key: str) -> int:
    value = _integer(raw, key)
    if not 0 <= value <= 100:
        raise ValueError(f"A(z) {key} mezőnek 0 és 100 közé kell esnie.")
    return value


def _probability(raw: dict[str, Any], key: str) -> float:
    value = _number(raw, key)
    if not 0 <= value <= 1:
        raise ValueError(f"A(z) {key} mezőnek 0 és 1 közé kell esnie.")
    return value


def _boolean(raw: dict[str, Any], key: str) -> bool:
    value = raw.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"A(z) {key} mezőnek logikai értéknek kell lennie.")
    return value


def _optional_number(raw: dict[str, Any], key: str, default: float) -> float:
    if key not in raw:
        return default
    return _positive_number(raw, key, allow_zero=True)


def _optional_bool(raw: dict[str, Any], key: str, default: bool) -> bool:
    if key not in raw:
        return default
    return _boolean(raw, key)


def _level_caps(raw: Any) -> tuple[tuple[str, int], ...]:
    if not isinstance(raw, dict):
        raise ValueError("A level_caps napszak -> százalék tábla legyen.")
    caps = []
    for name, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
            raise ValueError("A level_caps értékei 0..100 közötti egészek legyenek.")
        caps.append((str(name), value))
    return tuple(sorted(caps))


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"A(z) {name} környezeti változó csak egész szám lehet.") from exc
