from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import benchmarks
from .config import SQLITE_PATH

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS corner (
    track_id    INTEGER NOT NULL REFERENCES track(id) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,
    name        TEXT NOT NULL,
    s_start     REAL NOT NULL,
    s_apex      REAL NOT NULL,
    s_end       REAL NOT NULL,
    v_apex_kmh  REAL NOT NULL,
    PRIMARY KEY (track_id, idx)
);

CREATE TABLE IF NOT EXISTS track (
    id          INTEGER PRIMARY KEY,
    slug        TEXT UNIQUE NOT NULL,
    name        TEXT NOT NULL,
    layout      TEXT,
    length_m    REAL NOT NULL,
    ref_lap_id  INTEGER REFERENCES lap(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS car (
    id     INTEGER PRIMARY KEY,
    slug   TEXT UNIQUE NOT NULL,
    name   TEXT NOT NULL,
    class  TEXT
);

CREATE TABLE IF NOT EXISTS session (
    id            INTEGER PRIMARY KEY,
    started_at    TEXT NOT NULL,
    track_id      INTEGER NOT NULL REFERENCES track(id),
    car_id        INTEGER NOT NULL REFERENCES car(id),
    session_type  TEXT,
    air_temp      REAL,
    track_temp    REAL,
    wetness       REAL,
    game_version  TEXT,
    raw_path      TEXT NOT NULL,
    grid_path     TEXT,
    sample_hz     REAL NOT NULL DEFAULT 50,
    source        TEXT NOT NULL DEFAULT 'live',
    quality_json  TEXT,
    notes         TEXT,
    driver        TEXT,
    hidden        INTEGER NOT NULL DEFAULT 0,
    tl_steps_per_point    INTEGER,
    tl_steps_per_penalty  INTEGER
);

CREATE TABLE IF NOT EXISTS lap (
    id           INTEGER PRIMARY KEY,
    session_id   INTEGER NOT NULL REFERENCES session(id) ON DELETE CASCADE,
    lap_number   INTEGER NOT NULL,
    lap_time_ms  INTEGER,
    s1_ms        INTEGER,
    s2_ms        INTEGER,
    s3_ms        INTEGER,
    valid        INTEGER NOT NULL DEFAULT 1,
    is_out_lap   INTEGER NOT NULL DEFAULT 0,
    is_in_lap    INTEGER NOT NULL DEFAULT 0,
    lap_kind     TEXT,
    pit_stop_ms  INTEGER,
    in_grid      INTEGER NOT NULL DEFAULT 0,
    fuel_used    REAL,
    max_speed    REAL,
    refuelled    INTEGER,
    ve_end       REAL,
    ve_used      REAL,
    tyre_front   TEXT,
    tyre_rear    TEXT,
    wear_fl      REAL,
    wear_fr      REAL,
    wear_rl      REAL,
    wear_rr      REAL,
    tl_steps     INTEGER,
    tl_total     INTEGER,
    air_temp     REAL,
    track_temp   REAL,
    wetness      REAL,
    raining      REAL,
    track_grip   INTEGER,
    tyre_temp_fl REAL,
    tyre_temp_fr REAL,
    tyre_temp_rl REAL,
    tyre_temp_rr REAL,
    tyre_pressure_fl REAL,
    tyre_pressure_fr REAL,
    tyre_pressure_rl REAL,
    tyre_pressure_rr REAL,
    UNIQUE (session_id, lap_number)
);

CREATE TABLE IF NOT EXISTS app_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pace_reference (
    id             INTEGER PRIMARY KEY,
    car_class      TEXT NOT NULL,
    track          TEXT NOT NULL,
    game_track     TEXT,
    patch          TEXT NOT NULL,
    hotlap_avg_ms  INTEGER NOT NULL,
    alien_ms       INTEGER NOT NULL,
    fastest_car    TEXT,
    fastest_ms     INTEGER,
    UNIQUE (car_class, track)
);

CREATE INDEX IF NOT EXISTS idx_lap_time ON lap(lap_time_ms) WHERE valid = 1;

DROP VIEW IF EXISTS v_lap;

CREATE VIEW v_lap AS
SELECT l.*, t.slug AS track, t.name AS track_name, c.slug AS car, c.name AS car_name, c.class,
       s.started_at, s.session_type, s.raw_path, s.grid_path,
       s.driver, s.hidden, s.tl_steps_per_point, s.tl_steps_per_penalty
FROM lap l
JOIN session s ON s.id = l.session_id
JOIN track   t ON t.id = s.track_id
JOIN car     c ON c.id = s.car_id;
"""


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


class SchemaTooNew(RuntimeError):
    pass


def _add_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    """Idempotent: a database migrated halfway by an older build keeps the columns it already has.
    A missing table is left alone, the schema script creates it complete afterwards."""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if not existing:
        return
    for name, definition in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def _to_v6(conn: sqlite3.Connection) -> None:
    """Everything added before versioned migrations existed. Databases at any older version land here."""
    _add_columns(conn, "session", {
        "driver": "TEXT",
        "hidden": "INTEGER NOT NULL DEFAULT 0",
        "tl_steps_per_point": "INTEGER",
        "tl_steps_per_penalty": "INTEGER",
    })
    _add_columns(conn, "lap", {
        "refuelled": "INTEGER", "ve_end": "REAL", "ve_used": "REAL", "tyre_front": "TEXT", "tyre_rear": "TEXT",
        "wear_fl": "REAL", "wear_fr": "REAL", "wear_rl": "REAL", "wear_rr": "REAL",
        "tl_steps": "INTEGER", "tl_total": "INTEGER", "lap_kind": "TEXT", "pit_stop_ms": "INTEGER",
    })


def _to_v7(conn: sqlite3.Connection) -> None:
    """Conditions at the end of every lap, and tyre temperature and pressure averaged over the lap."""
    _add_columns(conn, "lap", LAP_V7_COLUMNS)


LAP_V7_COLUMNS = {
    "air_temp": "REAL", "track_temp": "REAL", "wetness": "REAL", "raining": "REAL", "track_grip": "INTEGER",
    **{f"tyre_temp_{w}": "REAL" for w in ("fl", "fr", "rl", "rr")},
    **{f"tyre_pressure_{w}": "REAL" for w in ("fl", "fr", "rl", "rr")},
}

MIGRATIONS: list[tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (6, _to_v6),
    (7, _to_v7),
]
SCHEMA_VERSION = MIGRATIONS[-1][0]


def _migrate(conn: sqlite3.Connection, db_path: Path) -> None:
    """Ordered migrations, one transaction each. The file is copied before the first step so a failed
    migration never costs the data recorded live (consumption, tyres), which no rebuild can bring back."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise SchemaTooNew(
            f"{db_path.name} is at schema v{version}, this build only knows v{SCHEMA_VERSION}. Update the code (git pull) first."
        )
    fresh = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'session'").fetchone() is None
    if fresh:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return
    pending = [(v, step) for v, step in MIGRATIONS if v > version]
    if pending:
        conn.commit()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(db_path, db_path.with_name(f"{db_path.stem}.v{version}.{stamp}.bak{db_path.suffix}"))
    for target, step in pending:
        step(conn)
        conn.execute(f"PRAGMA user_version = {target}")
        conn.commit()


def init_db(db_path: Path = SQLITE_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = _open(db_path)
    try:
        _migrate(conn, db_path)
        conn.executescript(_SCHEMA_SQL)
        benchmarks.seed(conn)
        conn.commit()
    finally:
        conn.close()


@contextmanager
def connection(db_path: Path = SQLITE_PATH) -> Iterator[sqlite3.Connection]:
    """One transaction per `with` block: commit on success, rollback on error."""
    init_db(db_path)
    conn = _open(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


BROKEN_CHAR = "�"


def _repair_name(conn: sqlite3.Connection, table: str, row: sqlite3.Row, name: str) -> None:
    """Names saved before the Windows-1252 decoding lost their accents to U+FFFD. The slug never held the
    accents, so the first clean name seen for that slug replaces the broken one."""
    if BROKEN_CHAR in row["name"] and BROKEN_CHAR not in name:
        conn.execute(f"UPDATE {table} SET name = ? WHERE id = ?", (name, row["id"]))


def upsert_track(conn: sqlite3.Connection, slug: str, name: str, length_m: float) -> int:
    row = conn.execute("SELECT id, name FROM track WHERE slug = ?", (slug,)).fetchone()
    if row:
        _repair_name(conn, "track", row, name)
        return row["id"]
    return conn.execute(
        "INSERT INTO track (slug, name, length_m) VALUES (?, ?, ?)", (slug, name, length_m)
    ).lastrowid


def upsert_car(conn: sqlite3.Connection, slug: str, name: str, car_class: str | None) -> int:
    row = conn.execute("SELECT id, name FROM car WHERE slug = ?", (slug,)).fetchone()
    if row:
        _repair_name(conn, "car", row, name)
        return row["id"]
    return conn.execute(
        "INSERT INTO car (slug, name, class) VALUES (?, ?, ?)", (slug, name, car_class)
    ).lastrowid


def insert_row(conn: sqlite3.Connection, table: str, values: dict) -> int:
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    return conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values())).lastrowid
