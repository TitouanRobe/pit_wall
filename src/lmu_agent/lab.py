"""Test bench for the raw schema v2 channels. Not part of the product views."""
from __future__ import annotations

import sqlite3

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from .analysis import NotFound
from .config import DATA_DIR, grid_step_for
from .parquet_io import BASE_RAW_FIELDS, RAW_SCHEMA, conform_raw, read_parquet

EXTENDED = [f.name for f in RAW_SCHEMA][len(BASE_RAW_FIELDS):]
BASE_SHOWN = ["speed_kmh", "throttle_pct", "brake_pct", "steering_pct", "g_lat", "g_long"]


def _floats(table: pa.Table, name: str) -> np.ndarray:
    return table.column(name).cast(pa.float64()).to_numpy(zero_copy_only=False)


def _values(column: np.ndarray) -> list:
    rounded = np.round(column.astype(np.float64), 3)
    return [None if np.isnan(v) else float(v) for v in rounded]


def _inventory(raw: pa.Table) -> list[dict]:
    rows = []
    for name in EXTENDED:
        values = _floats(raw, name)
        known = values[~np.isnan(values)]
        if not known.size:
            rows.append({"name": name, "status": "missing", "min": None, "max": None})
            continue
        lo, hi = float(known.min()), float(known.max())
        status = "zero" if lo == hi == 0 else "constant" if lo == hi else "live"
        rows.append({"name": name, "status": status, "min": round(lo, 3), "max": round(hi, 3)})
    return rows


def _resample(raw: pa.Table, lap_number: int, length: float) -> dict:
    own = raw.filter(pc.equal(raw.column("lap_number"), lap_number))
    order = np.argsort(_floats(own, "session_t_s"), kind="stable")
    d = np.maximum.accumulate(_floats(own, "lap_dist_m")[order])
    keep = np.concatenate(([True], np.diff(d) > 1e-3))
    d = d[keep]
    s = np.append(np.arange(0.0, length, grid_step_for(length)), length)
    s = s[(s >= d[0]) & (s <= d[-1])]
    idx = np.clip(np.searchsorted(d, s), 1, d.size - 1)
    nearest = np.where(s - d[idx - 1] < d[idx] - s, idx - 1, idx)
    channels = {}
    for name in BASE_SHOWN + EXTENDED:
        values = _floats(own, name)[order][keep]
        if np.isnan(values).all():
            continue
        if pa.types.is_floating(RAW_SCHEMA.field(name).type):
            channels[name] = _values(np.interp(s, d, values))
        else:
            channels[name] = _values(values[nearest])
    return {"s": _values(s), "channels": channels}


def lab_session(conn: sqlite3.Connection, session_id: int, lap_number: int | None) -> dict:
    session = conn.execute(
        """SELECT s.id, s.started_at, s.session_type, s.raw_path, t.slug AS track, t.name AS track_name, t.length_m,
                  c.name AS car_name, c.class
           FROM session s JOIN track t ON t.id = s.track_id JOIN car c ON c.id = s.car_id WHERE s.id = ?""",
        (session_id,),
    ).fetchone()
    if session is None:
        raise NotFound(f"Session {session_id} not found.")
    laps = [dict(r) for r in conn.execute(
        "SELECT lap_number, lap_time_ms, lap_kind, valid, in_grid FROM lap WHERE session_id = ? ORDER BY lap_number",
        (session_id,),
    ).fetchall()]
    source = read_parquet(DATA_DIR / session["raw_path"])
    version = int((source.schema.metadata or {}).get(b"raw_schema_version", b"1"))
    raw = conform_raw(source)

    complete = [l for l in laps if l["in_grid"] and l["lap_time_ms"]]
    if lap_number is None:
        flying = [l for l in complete if l["lap_kind"] == "flying" and l["valid"]] or complete or laps
        lap_number = min(flying, key=lambda l: l["lap_time_ms"] or 1e12)["lap_number"] if flying else 0
    if lap_number not in {l["lap_number"] for l in laps}:
        raise NotFound(f"Lap {lap_number} not found in session {session_id}.")

    return {
        "session": {k: session[k] for k in session.keys() if k != "raw_path"},
        "schema_version": version,
        "frames": raw.num_rows,
        "laps": laps,
        "lap_number": lap_number,
        "trace": _resample(raw, lap_number, session["length_m"]),
        "inventory": _inventory(raw),
    }
