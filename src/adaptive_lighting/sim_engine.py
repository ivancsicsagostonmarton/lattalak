"""Szimulátor mag MQTT nélkül: hol vannak a lakók és milyen telemetria jön.

A rutinokból kiszámoljuk, ki hol van, és szobánként telemetriát gyártunk:

- radar: igaz, ha bent van valaki, üresen néha téves
- PIR: bent véletlenszerű, üresen néha téves
- lux: külső fény + LED + zaj
- crossing: szobaváltáskor az ajtó (side) eseménye

A days több napra ismétli.
"""

from __future__ import annotations

import bisect
import datetime as dt
import math
import random
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field

from .config import AppConfig, RoomConfig
from .sim_config import OUTSIDE, RouteStep, Routine, SimOccupant, SimProfile
from .timecontext import classify, resolve_timezone

SECONDS_PER_DAY = 86_400
# Úton levő lakó helye: "transit:<honnan>><hova>".
TRANSIT_PREFIX = "transit:"
# Átmenő szobában ennyi ideig van.
PASS_THROUGH_MS = 2000


def is_room(location: str) -> bool:
    """Szoba-e (nem kint, nem úton)."""
    return location != OUTSIDE and not location.startswith(TRANSIT_PREFIX)


@dataclass(slots=True)
class SimStep:
    """Egy lépés eredménye: lakók helye, crossingok, szobánként hányan és mióta."""

    locations: dict[str, str]
    crossings_by_room: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    occupant_count: dict[str, int] = field(default_factory=dict)
    dwell_s: dict[str, float] = field(default_factory=dict)  # utolsó belépés óta


@dataclass(frozen=True, slots=True)
class _DayPlan:
    """Egy lakó napi terve: helyváltások időrendben (az első az előző nap vége),
    plusz a nap végi hely és idő.
    """

    times: list[int]
    locs: list[str]
    end_loc: str
    end_ms: int


@dataclass(frozen=True, slots=True)
class RoomTelemetry:
    room_id: str
    pir: bool
    radar_presence: bool
    illuminance_lux: float
    light_level: int
    crossings: tuple[tuple[str, int], ...]  # (side, ts_ms)


class SimEngine:
    def __init__(self, config: AppConfig, profile: SimProfile, start_ms: int) -> None:
        self._rooms: dict[str, RoomConfig] = config.room_by_id
        self._dayparts = config.dayparts
        self._profile = profile
        self._start_ms = start_ms
        self._random = random.Random(profile.seed)
        # A gombnyomásnak külön random generátor, hogy kikapcsolva a többi ne változzon.
        self._button_random = random.Random(f"{profile.seed}|buttons")
        # ugyanaz az időzóna, mint a vezérlőé
        self._tz = resolve_timezone(config.controller.timezone)
        self._daylight = dict(profile.daylight_peak_lux)
        self._entered_at: dict[str, int] = {}  # lakó -> mikor lépett be
        self._step_prev: dict[str, str] = {}  # előző helyek
        self._lit_since: dict[str, int] = {}  # előrevilágított szoba -> mióta ég
        self._dark_since: dict[str, int] = {}  # sötét foglalt szoba -> mióta sötét
        self._pressed_episode: set[tuple[str, str]] = set()
        # szobánként: szomszéd -> ajtó oldal neve
        self._side_for: dict[str, dict[str, str]] = {}
        for room in config.rooms:
            self._side_for[room.id] = {target: side for side, target in room.crossing_sides}
        # előző helyek (crossinghoz)
        self._prev_location: dict[str, str] = {}
        # Napi szórással módosított rutinok cache-e:
        # (occupant, routine_id, day_number) -> (start_hour, steps) vagy None (kimaradt).
        self._occupant_by_id = {o.id: o for o in profile.occupants}
        self._neighbors = {room.id: tuple(room.neighbors) for room in config.rooms}
        # Bejárat: a szobák, amik a rutinokban közvetlenül a "kint" mellett vannak.
        entrances = {
            b.room if a.room == OUTSIDE else a.room
            for o in profile.occupants
            for r in o.routines
            for a, b in zip(r.steps, r.steps[1:], strict=False)
            if OUTSIDE in (a.room, b.room) and a.room != b.room
        }
        self._entrances = tuple(sorted(entrances)) or (config.rooms[0].id,)
        self._base_day = self._day_number(start_ms) - 1
        self._plans: dict[tuple[str, int], _DayPlan] = {}
        self._jitter_cache: dict[
            tuple[str, str, int], tuple[float, tuple[RouteStep, ...]] | None
        ] = {}

    # -- hol van egy lakó adott időben --
    #
    # Napi tervből jön: a nap rutinjai sorban. A napok egymás után folytatódnak:
    #   - rutin után ott marad, ahol volt, a következő rutinig
    #   - ha a következő máshol kezdődik, a legrövidebb úton odasétál
    #   - kimenni csak a bejáraton át lehet

    def location_at(self, occupant_id: str, timestamp_ms: int) -> str:
        """Hol van a lakó (szoba, OUTSIDE vagy transit)."""
        occupant = self._occupant_by_id[occupant_id]
        # Demó mód: az első rutin ismétlődik az indulástól.
        if self._profile.loop_from_start:
            return self._loop_location(occupant.routines[0], timestamp_ms)
        day = self._day_number(timestamp_ms)
        plan = self._plan(occupant, day)
        if timestamp_ms < plan.times[0]:
            plan = self._plan(occupant, day - 1)
        i = bisect.bisect_right(plan.times, timestamp_ms) - 1
        return plan.locs[max(i, 0)]

    def _day_number(self, timestamp_ms: int) -> int:
        return dt.datetime.fromtimestamp(timestamp_ms / 1000.0, tz=self._tz).toordinal()

    def _day_start_ms(self, day: int) -> int:
        midnight = dt.datetime.combine(dt.date.fromordinal(day), dt.time(0), tzinfo=self._tz)
        return int(midnight.timestamp() * 1000)

    def _plan(self, occupant: SimOccupant, day: int) -> _DayPlan:
        key = (occupant.id, day)
        cached = self._plans.get(key)
        if cached is not None:
            return cached
        # hiányzó napok feltöltése (nem rekurzívan)
        first = day
        while first > self._base_day and (occupant.id, first - 1) not in self._plans:
            first -= 1
        for d in range(first, day + 1):
            if (occupant.id, d) not in self._plans:
                self._plans[(occupant.id, d)] = self._build_plan(occupant, d)
        return self._plans[key]

    def _routines_of_day(
        self, occupant: SimOccupant, day: int
    ) -> list[tuple[int, tuple[RouteStep, ...]]]:
        """A nap rutinjai időrendben."""
        weekday = dt.date.fromordinal(day).weekday()
        daytype = "weekend" if weekday in self._dayparts.weekend_days else "weekday"
        day_start = self._day_start_ms(day)
        result = []
        for r in occupant.routines:
            if r.daytypes and daytype not in r.daytypes:
                continue
            if r.dayparts and self._dayparts.daypart_at(r.start_hour) not in r.dayparts:
                continue
            jittered = self._jittered_routine(occupant.id, r, day)
            if jittered is None:
                continue  # aznap kimarad
            start_hour, steps = jittered
            result.append((day_start + int(start_hour * 3_600_000), steps))
        result.sort(key=lambda item: item[0])
        return result

    def _build_plan(self, occupant: SimOccupant, day: int) -> _DayPlan:
        prev = self._plans.get((occupant.id, day - 1))
        routines = self._routines_of_day(occupant, day)
        if prev is None:
            # Az első nap előtti napon az első rutin kezdőszobájában van.
            loc = routines[0][1][0].room if routines else OUTSIDE
            begin = self._day_start_ms(day)
        else:
            loc, begin = prev.end_loc, prev.end_ms
        times: list[int] = [begin]
        locs: list[str] = [loc]
        walk_ms = int(self._profile.walk_time_s * 1000)
        hop_ms = walk_ms + PASS_THROUGH_MS

        def emit(t: int, where: str) -> None:
            if t < times[-1]:
                t = times[-1]
            times.append(t)
            locs.append(where)

        def move(t: int, src: str, dst: str) -> None:
            """Lépés src -> dst t-kor, járási idővel."""
            if walk_ms > 0 and src != OUTSIDE and dst != OUTSIDE:
                emit(t - walk_ms, f"{TRANSIT_PREFIX}{src}>{dst}")
            emit(t, dst)

        t = begin
        for start_ms, steps in routines:
            start_ms = max(start_ms, t)
            first = steps[0].room
            if first != loc:
                path = self._shortest_path(loc, first)
                walk_start = max(t, start_ms - len(path) * hop_ms)
                for j, room in enumerate(path):
                    move(walk_start + j * hop_ms + walk_ms, loc, room)
                    loc = room
                start_ms = max(start_ms, walk_start + len(path) * hop_ms)
            prev_room = loc
            for k, step in enumerate(steps):
                at = start_ms + int(step.at_s * 1000)
                if k > 0 and step.room != prev_room:
                    gap = int((step.at_s - steps[k - 1].at_s) * 1000)
                    if gap > walk_ms:
                        move(at, prev_room, step.room)
                    else:
                        emit(at, step.room)
                prev_room = step.room
            loc = prev_room
            t = start_ms + int(steps[-1].at_s * 1000) + 1000
        return _DayPlan(times=times, locs=locs, end_loc=loc, end_ms=max(t, times[-1]))

    def _shortest_path(self, src: str, dst: str) -> list[str]:
        """Legrövidebb út (src nélkül, dst-vel). OUTSIDE csak a bejáraton át."""
        graph = {room: set(adj) for room, adj in self._neighbors.items()}
        graph[OUTSIDE] = set(self._entrances)
        for room in self._entrances:
            graph.setdefault(room, set()).add(OUTSIDE)
        queue = deque([src])
        parent: dict[str, str | None] = {src: None}
        while queue:
            node = queue.popleft()
            if node == dst:
                break
            for nxt in sorted(graph.get(node, ())):
                if nxt not in parent:
                    parent[nxt] = node
                    queue.append(nxt)
        if dst not in parent:
            return [dst]  # nincs út: közvetlen váltás
        path = []
        node: str | None = dst
        while node is not None and node != src:
            path.append(node)
            node = parent[node]
        return list(reversed(path))

    def _location_in_steps(self, steps: tuple[RouteStep, ...], rel: float) -> str:
        """Hely rel mp-cel a rutin kezdete után (demó mód), járási idővel."""
        location = steps[0].room
        walk = self._profile.walk_time_s
        for i, step in enumerate(steps):
            if step.at_s > rel:
                if walk > 0 and i > 0 and rel >= step.at_s - walk:
                    prev_room = steps[i - 1].room
                    if (
                        prev_room != OUTSIDE
                        and step.room != OUTSIDE
                        and step.at_s - steps[i - 1].at_s > walk
                    ):
                        return f"{TRANSIT_PREFIX}{prev_room}>{step.room}"
                break
            location = step.room
        return location

    def _loop_location(self, routine: Routine, timestamp_ms: int) -> str:
        """Demó mód: a rutin az indulástól ismétlődik. Egy kör = utolsó lépés + egy kis
        idő az utolsó szobában.
        """
        last = routine.steps[-1]
        tail_s = 30.0  # ennyi ideig marad az utolsó szobában
        cycle_s = last.at_s + tail_s
        elapsed_s = (timestamp_ms - self._start_ms) / 1000.0
        rel = elapsed_s % cycle_s if cycle_s > 0 else 0.0
        return self._location_in_steps(routine.steps, rel)

    def _jittered_routine(
        self, occupant_id: str, routine: Routine, day_number: int
    ) -> tuple[float, tuple[RouteStep, ...]] | None:
        """A rutin aznapi változata (kezdés, lépések), vagy None, ha kimarad. Seedből,
        cache-elve.
        """
        key = (occupant_id, routine.id, day_number)
        if key in self._jitter_cache:
            return self._jitter_cache[key]

        p = self._profile
        # nincs szórás: az eredeti
        if p.schedule_jitter_min <= 0 and p.dwell_jitter_frac <= 0 and p.skip_prob <= 0:
            result: tuple[float, tuple[RouteStep, ...]] | None = (
                routine.start_hour, routine.steps
            )
            self._jitter_cache[key] = result
            return result

        # A beépített hash() stringeknél futásonként más, ezért stringet adunk a
        # random-nak seednek.
        rng = random.Random(f"{p.seed}|{occupant_id}|{routine.id}|{day_number}")

        # 1) kihagyás
        if p.skip_prob > 0 and rng.random() < p.skip_prob:
            self._jitter_cache[key] = None
            return None

        # 2) kezdés eltolása (± schedule_jitter_min)
        start_hour = routine.start_hour
        if p.schedule_jitter_min > 0:
            shift_min = rng.uniform(-p.schedule_jitter_min, p.schedule_jitter_min)
            start_hour = max(0.0, min(23.99, routine.start_hour + shift_min / 60.0))

        # 3) tartózkodások nyújtása napi szorzóval + kis szórással, a szobák sorrendje
        #    marad
        steps = routine.steps
        if p.dwell_jitter_frac > 0:
            day_factor = 1.0 + rng.uniform(-p.dwell_jitter_frac, p.dwell_jitter_frac)
            new_steps: list[RouteStep] = [steps[0]]  # 0. lépés mindig 0
            prev_orig = steps[0].at_s
            prev_new = 0.0
            for step in steps[1:]:
                gap = (step.at_s - prev_orig) * day_factor
                gap *= 1.0 + rng.uniform(-p.dwell_jitter_frac, p.dwell_jitter_frac)
                gap = max(1.0, gap)  # maradjon növekvő
                prev_new += gap
                new_steps.append(RouteStep(at_s=round(prev_new, 1), room=step.room))
                prev_orig = step.at_s
            steps = tuple(new_steps)

        result = (start_hour, steps)
        self._jitter_cache[key] = result
        return result

    # -- telemetria egy szobára --

    def room_telemetry(
        self,
        room_id: str,
        occupant_count: int,
        light_level: int,
        crossings: tuple[tuple[str, int], ...],
        *,
        dwell_s: float | None = None,
        timestamp_ms: int | None = None,
        neighbor_occupied: bool = False,
    ) -> RoomTelemetry:
        occupied = occupant_count > 0
        p = self._profile
        room = self._rooms[room_id]
        ambient = self.ambient_lux(room_id, timestamp_ms)

        if occupied:
            radar = self._random.random() >= p.radar_false_negative_rate
            # PIR: bent véletlenszerű, hosszú ülésnél ritkább.
            motion_prob = p.pir_active_motion_prob
            if (
                p.pir_still_after_s > 0
                and dwell_s is not None
                and dwell_s >= p.pir_still_after_s
            ):
                motion_prob = p.pir_still_motion_prob
            # Integetés sötétben.
            if p.dark_motion_prob > 0 and light_level <= 0 and ambient < room.desired_lux:
                motion_prob = max(motion_prob, p.dark_motion_prob)
            pir = self._random.random() < motion_prob
        else:
            radar = self._random.random() < p.radar_false_positive_rate
            # Radar áthallás a foglalt szomszédból.
            if p.radar_crosstalk_prob > 0 and neighbor_occupied and not radar:
                radar = self._random.random() < p.radar_crosstalk_prob
            pir = self._random.random() < p.pir_false_positive_rate

        lux = max(
            0.0,
            ambient
            + room.led_max_lux * light_level / 100.0
            + self._random.gauss(0.0, p.lux_noise_stddev),
        )
        return RoomTelemetry(
            room_id=room_id,
            pir=pir,
            radar_presence=radar,
            illuminance_lux=round(lux, 2),
            light_level=light_level,
            crossings=crossings,
        )

    def ambient_lux(self, room_id: str, timestamp_ms: int | None) -> float:
        """Külső fény: alap + napfény (7-19 óra, délben a csúcs)."""
        base = self._rooms[room_id].ambient_lux
        peak = self._daylight.get(room_id, 0.0)
        if peak <= 0 or timestamp_ms is None:
            return base
        moment = dt.datetime.fromtimestamp(timestamp_ms / 1000.0, tz=self._tz)
        hour = moment.hour + moment.minute / 60.0
        if not 7.0 <= hour <= 19.0:
            return base
        return base + peak * math.sin(math.pi * (hour - 7.0) / 12.0)

    # -- egy lépés (trainer és MQTT szimulátor is ezt használja) --

    def step(self, timestamp_ms: int, occupant_ids: list[str]) -> SimStep:
        """Lakók helye, crossingok, szobánként hányan és mióta."""
        locations = {o: self.location_at(o, timestamp_ms) for o in occupant_ids}
        result = SimStep(locations=locations)
        for occ, current in locations.items():
            prev = self._step_prev.get(occ, OUTSIDE)
            if prev == current:
                continue
            if is_room(current):
                self._entered_at[occ] = timestamp_ms
            # Crossing induláskor: közvetlen váltásnál vagy amikor elindul (transit).
            target = None
            if is_room(prev) and is_room(current):
                target = current
            elif is_room(prev) and current.startswith(TRANSIT_PREFIX):
                target = current.split(">", 1)[1]
            if target is not None:
                for room_id, event in self.crossings_for_move(prev, target, timestamp_ms):
                    result.crossings_by_room.setdefault(room_id, []).append(event)
        self._step_prev = dict(locations)
        for occ, loc in locations.items():
            if not is_room(loc):
                continue
            result.occupant_count[loc] = result.occupant_count.get(loc, 0) + 1
            dwell = (timestamp_ms - self._entered_at.get(occ, timestamp_ms)) / 1000.0
            result.dwell_s[loc] = min(result.dwell_s.get(loc, dwell), dwell)
        return result

    # -- gombnyomások --

    def _heading_to(self, occupant_id: str, room_id: str, timestamp_ms: int) -> bool:
        """Bemegy-e a szobába 30 mp-en belül (vagy úton van oda)."""
        for k in range(0, 7):
            loc = self.location_at(occupant_id, timestamp_ms + k * 5000)
            if loc == room_id or loc.endswith(f">{room_id}"):
                return True
        return False

    def button_presses(
        self,
        timestamp_ms: int,
        locations: Mapping[str, str],
        light_levels: Mapping[str, int],
        prelit_rooms: set[str],
    ) -> list[str]:
        """Melyik szobák gombját nyomják meg most.

        - téves előrevilágítás: ég, üres, 30 s-on belül senki nem megy oda. Ha
          valaki a szomszédban van, reject_delay_s után reject_wrong_prelight_prob
          eséllyel lekapcsolja (egyszer).
        - sötétben ülés: dark_tolerance_s után manual_on_dark_prob eséllyel
          felkapcsolja.
        """
        p = self._profile
        presses: list[str] = []
        occupied = {loc for loc in locations.values() if is_room(loc)}

        if p.reject_wrong_prelight_prob > 0:
            for room_id in list(self._lit_since):
                if room_id not in prelit_rooms or light_levels.get(room_id, 0) <= 0:
                    del self._lit_since[room_id]
                    self._pressed_episode.discard(("reject", room_id))
            for room_id in sorted(prelit_rooms):
                if light_levels.get(room_id, 0) <= 0 or room_id in occupied:
                    continue
                since = self._lit_since.setdefault(room_id, timestamp_ms)
                if timestamp_ms - since < p.reject_delay_s * 1000:
                    continue
                if ("reject", room_id) in self._pressed_episode:
                    continue
                neighbors = self._rooms[room_id].neighbors
                if not any(loc in neighbors for loc in locations.values()):
                    continue
                self._pressed_episode.add(("reject", room_id))
                if any(self._heading_to(occ, room_id, timestamp_ms) for occ in locations):
                    continue
                if self._button_random.random() < p.reject_wrong_prelight_prob:
                    presses.append(room_id)

        if p.manual_on_dark_prob > 0:
            for room_id in list(self._dark_since):
                if room_id not in occupied or light_levels.get(room_id, 0) > 0:
                    del self._dark_since[room_id]
                    self._pressed_episode.discard(("dark", room_id))
            for room_id in sorted(occupied):
                if light_levels.get(room_id, 0) > 0:
                    continue
                since = self._dark_since.setdefault(room_id, timestamp_ms)
                if timestamp_ms - since < p.dark_tolerance_s * 1000:
                    continue
                if ("dark", room_id) in self._pressed_episode:
                    continue
                self._pressed_episode.add(("dark", room_id))
                if self._button_random.random() < p.manual_on_dark_prob:
                    presses.append(room_id)
        return presses

    def crossings_for_move(
        self, from_room: str, to_room: str, timestamp_ms: int
    ) -> list[tuple[str, tuple[str, int]]]:
        """Áthaladás két szoba közt: minden ToF jelez, ami ezt az ajtót nézi, iránytól
        függetlenül. Az irány a jelenlét-eseményekből jön ki.
        (room_id, (side, ts)) lista.
        """
        events = []
        side = self._side_for.get(from_room, {}).get(to_room)
        if side is not None:
            events.append((from_room, (side, timestamp_ms)))
        back = self._side_for.get(to_room, {}).get(from_room)
        if back is not None:
            events.append((to_room, (back, timestamp_ms)))
        return events

    def neighbor_occupied(self, room_id: str, occupant_count: Mapping[str, int]) -> bool:
        """Foglalt-e valamelyik szomszéd (radar áthalláshoz)."""
        return any(occupant_count.get(n, 0) > 0 for n in self._neighbors.get(room_id, ()))
