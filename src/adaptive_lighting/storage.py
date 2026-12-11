"""SQLite napló (szálbiztos)."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .learning.room_fusion import RoomState
from .learning.sequence_model import EdgeRecord
from .models import Telemetry


class MeasurementStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(path, check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._lock = threading.Lock()
        self._create_schema()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def record_telemetry(self, telemetry: Telemetry, received_at_ms: int) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO telemetry (
                    timestamp_ms, received_at_ms, node_id, pir, radar_presence,
                    radar_motion, illuminance_lux, light_level, source, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    telemetry.timestamp_ms,
                    received_at_ms,
                    telemetry.node_id,
                    telemetry.pir,
                    telemetry.radar_presence,
                    telemetry.radar_motion,
                    telemetry.illuminance_lux,
                    telemetry.light_level,
                    telemetry.source,
                    json.dumps(telemetry.as_dict(), ensure_ascii=False),
                ),
            )

    def record_state_change(
        self,
        timestamp_ms: int,
        room_id: str,
        old_state: RoomState,
        new_state: RoomState,
        confidence: float,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO state_events (
                    timestamp_ms, room_id, old_state, new_state, confidence
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (timestamp_ms, room_id, old_state.value, new_state.value, confidence),
            )

    def record_movement(
        self,
        timestamp_ms: int,
        origin: str,
        destination: str,
        travel_time_ms: int,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO movement_events (
                    timestamp_ms, origin, destination, travel_time_ms
                ) VALUES (?, ?, ?, ?)
                """,
                (timestamp_ms, origin, destination, travel_time_ms),
            )

    def record_prediction(
        self,
        timestamp_ms: int,
        current_room: str,
        predicted_room: str,
        probability: float,
        sample_count: int,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO predictions (
                    timestamp_ms, current_room, predicted_room, probability, sample_count
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    timestamp_ms,
                    current_room,
                    predicted_room,
                    probability,
                    sample_count,
                ),
            )

    def record_light_command(
        self,
        timestamp_ms: int,
        room_id: str,
        level: int,
        reason: str,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO light_commands (timestamp_ms, room_id, level, reason)
                VALUES (?, ?, ?, ?)
                """,
                (timestamp_ms, room_id, level, reason),
            )

    def record_ground_truth(self, timestamp_ms: int, occupants: dict[str, str]) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO ground_truth (timestamp_ms, occupants_json)
                VALUES (?, ?)
                """,
                (timestamp_ms, json.dumps(occupants, ensure_ascii=False)),
            )

    def record_feedback(
        self, timestamp_ms: int, room_id: str, kind: str, detail: str
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO feedback_events (timestamp_ms, room_id, kind, detail)
                VALUES (?, ?, ?, ?)
                """,
                (timestamp_ms, room_id, kind, detail),
            )

    # -- tanult modell --

    def save_edges(self, records: list[EdgeRecord]) -> None:
        """Modell kiírása: törlés és újraírás egy tranzakcióban."""
        rows = [
            (
                r.prefix,
                r.daypart,
                r.daytype,
                r.next_room,
                r.weight,
                r.weight_t_last_ms,
                r.travel_sum_w,
                r.travel_sum_wx,
                r.travel_sum_wxx,
                r.travel_t_last_ms,
            )
            for r in records
        ]
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM sequence_edges")
            self._connection.executemany(
                """
                INSERT INTO sequence_edges (
                    prefix, daypart, daytype, next_room, weight, weight_t_last_ms,
                    travel_sum_w, travel_sum_wx, travel_sum_wxx, travel_t_last_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

    def load_edges(self) -> list[EdgeRecord]:
        """Modell beolvasása."""
        with self._lock:
            cursor = self._connection.execute(
                """
                SELECT prefix, daypart, daytype, next_room, weight, weight_t_last_ms,
                       travel_sum_w, travel_sum_wx, travel_sum_wxx, travel_t_last_ms
                FROM sequence_edges
                """
            )
            return [
                EdgeRecord(
                    prefix=row[0],
                    daypart=row[1],
                    daytype=row[2],
                    next_room=row[3],
                    weight=row[4],
                    weight_t_last_ms=row[5],
                    travel_sum_w=row[6],
                    travel_sum_wx=row[7],
                    travel_sum_wxx=row[8],
                    travel_t_last_ms=row[9],
                )
                for row in cursor.fetchall()
            ]

    # -- olvasás a kiértékeléshez --

    def count_predictions(self) -> int:
        with self._lock:
            row = self._connection.execute("SELECT COUNT(*) FROM predictions").fetchone()
        return int(row[0])

    def read_light_commands(self) -> list[tuple[int, str, int, str]]:
        """Lámpaparancsok időrendben: (timestamp_ms, room_id, level, reason)."""
        with self._lock:
            cursor = self._connection.execute(
                "SELECT timestamp_ms, room_id, level, reason "
                "FROM light_commands ORDER BY timestamp_ms, id"
            )
            return [(int(r[0]), str(r[1]), int(r[2]), str(r[3])) for r in cursor.fetchall()]

    def read_ground_truth(self) -> list[tuple[int, dict[str, str]]]:
        """Ground truth időrendben: (timestamp_ms, {occupant: room|outside})."""
        with self._lock:
            cursor = self._connection.execute(
                "SELECT timestamp_ms, occupants_json FROM ground_truth ORDER BY timestamp_ms, id"
            )
            out: list[tuple[int, dict[str, str]]] = []
            for ts, payload in cursor.fetchall():
                try:
                    occ = json.loads(payload)
                except (json.JSONDecodeError, TypeError):
                    occ = {}
                if isinstance(occ, dict):
                    out.append((int(ts), {str(k): str(v) for k, v in occ.items()}))
            return out

    def read_feedback_events(self) -> list[tuple[int, str, str, str]]:
        """Feedback események időrendben: (timestamp_ms, room_id, kind, detail)."""
        with self._lock:
            cursor = self._connection.execute(
                "SELECT timestamp_ms, room_id, kind, detail "
                "FROM feedback_events ORDER BY timestamp_ms, id"
            )
            return [(int(r[0]), str(r[1]), str(r[2]), str(r[3])) for r in cursor.fetchall()]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            table_counts = {}
            for table in (
                "telemetry",
                "light_commands",
                "ground_truth",
                "feedback_events",
                "sequence_edges",
            ):
                row = self._connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                table_counts[table] = int(row[0]) if row else 0
            return table_counts

    def _create_schema(self) -> None:
        with self._lock, self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS telemetry (
                    id INTEGER PRIMARY KEY,
                    timestamp_ms INTEGER NOT NULL,
                    received_at_ms INTEGER NOT NULL,
                    node_id TEXT NOT NULL,
                    pir INTEGER NOT NULL,
                    radar_presence INTEGER NOT NULL,
                    radar_motion REAL NOT NULL,
                    illuminance_lux REAL NOT NULL,
                    light_level INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_telemetry_room_time
                    ON telemetry(node_id, timestamp_ms);

                CREATE TABLE IF NOT EXISTS state_events (
                    id INTEGER PRIMARY KEY,
                    timestamp_ms INTEGER NOT NULL,
                    room_id TEXT NOT NULL,
                    old_state TEXT NOT NULL,
                    new_state TEXT NOT NULL,
                    confidence REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS movement_events (
                    id INTEGER PRIMARY KEY,
                    timestamp_ms INTEGER NOT NULL,
                    origin TEXT NOT NULL,
                    destination TEXT NOT NULL,
                    travel_time_ms INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS predictions (
                    id INTEGER PRIMARY KEY,
                    timestamp_ms INTEGER NOT NULL,
                    current_room TEXT NOT NULL,
                    predicted_room TEXT NOT NULL,
                    probability REAL NOT NULL,
                    sample_count INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS light_commands (
                    id INTEGER PRIMARY KEY,
                    timestamp_ms INTEGER NOT NULL,
                    room_id TEXT NOT NULL,
                    level INTEGER NOT NULL,
                    reason TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ground_truth (
                    id INTEGER PRIMARY KEY,
                    timestamp_ms INTEGER NOT NULL,
                    occupants_json TEXT NOT NULL
                );

                -- A tanult szekvencia-modell élei (nyers momentumokkal). A teljes
                -- mentés felülírja a tartalmat; nem naplótörténet, hanem a
                -- jelenlegi tudás. A daypart/daytype üres a közös szinten.
                CREATE TABLE IF NOT EXISTS sequence_edges (
                    prefix TEXT NOT NULL,
                    daypart TEXT NOT NULL,
                    daytype TEXT NOT NULL,
                    next_room TEXT NOT NULL,
                    weight REAL NOT NULL,
                    weight_t_last_ms INTEGER,
                    travel_sum_w REAL NOT NULL,
                    travel_sum_wx REAL NOT NULL,
                    travel_sum_wxx REAL NOT NULL,
                    travel_t_last_ms INTEGER,
                    PRIMARY KEY (prefix, daypart, daytype, next_room)
                );

                -- Felhasználói visszacsatolási események (növekvő napló, a
                -- kiértékeléshez).
                CREATE TABLE IF NOT EXISTS feedback_events (
                    id INTEGER PRIMARY KEY,
                    timestamp_ms INTEGER NOT NULL,
                    room_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
