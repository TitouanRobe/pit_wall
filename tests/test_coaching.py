from __future__ import annotations

import sqlite3

import numpy as np
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from lmu_agent import db
from lmu_agent.analysis import _corner_metrics, _insight, rule_events
from lmu_agent.api import app
from lmu_agent.config import DATA_DIR
from lmu_agent.parquet_io import RAW_SCHEMA, conform_raw, write_parquet

CORNER = {"index": 0, "name": "T1", "s_start": 0.0, "s_apex": 100.0, "s_end": 200.0, "v_apex_kmh": 80.0}


def trace(coast_from: float = 40.0, release: float = 60.0, pickup: float = 70.0, overlap: bool = False) -> dict:
    """1 m steps at 20 m/s: flat out to 20 m, brake, coast from `coast_from`, throttle again from `pickup`."""
    s = np.arange(0.0, 201.0)
    brake = np.where((s >= 20) & (s < min(coast_from, release)), 80.0, 0.0)
    throttle = np.where((s < 20) | (s >= pickup), 100.0, 0.0)
    if overlap:
        throttle = np.where((s >= 30) & (s < 40), 30.0, throttle)
    speed = 150.0 - 70.0 * np.exp(-((s - 100.0) / 40.0) ** 2)
    return {"s": s, "t_lap": s / 20.0, "speed_kmh": speed, "brake_pct": brake, "throttle_pct": throttle,
            "abs_active": np.zeros(s.size, dtype=bool)}


def test_coasting_overlap_and_transition_are_timed():
    m = _corner_metrics(trace(coast_from=40, pickup=70), CORNER)
    assert m["coast_s"] == pytest.approx(30 / 20, abs=0.06)
    assert m["transition_s"] == pytest.approx(30 / 20, abs=0.06)
    assert m["overlap_s"] == 0
    assert _corner_metrics(trace(overlap=True), CORNER)["overlap_s"] == pytest.approx(10 / 20, abs=0.06)


def test_insight_names_the_coasting_and_late_throttle():
    ref = _corner_metrics(trace(coast_from=60, pickup=62), CORNER)
    cmp = _corner_metrics(trace(coast_from=40, pickup=72), CORNER)
    text = _insight("T1", 0.3, ref, cmp)
    assert "coasted" in text and "longer" in text
    assert "back on the throttle" in text and "later" in text


def test_rule_events_place_track_limits_and_invalidations_on_corners(tmp_path):
    n = 400
    lap = np.repeat([0, 1], n // 2)
    s = np.tile(np.linspace(0, 399, n // 2), 2)
    steps = np.zeros(n, dtype=np.uint8)
    steps[150:] = 1
    steps[300:] = 3
    invalid = np.zeros(n, dtype=bool)
    invalid[320:] = True
    base = pa.table({"session_t_s": np.arange(n) * 0.02, "lap_number": lap.astype(np.int16), "lap_dist_m": s,
                     "track_limits_steps": steps, "lap_invalidated": invalid})
    table = conform_raw(base.select([n for n in base.column_names]))
    rel = "raw/test_rules.parquet"
    write_parquet(table, RAW_SCHEMA, DATA_DIR / rel)
    corners = [CORNER | {"s_end": 200.0}, {"index": 1, "name": "T2", "s_start": 200.0, "s_apex": 300.0, "s_end": 400.0, "v_apex_kmh": 90.0}]
    result = rule_events(rel, corners)
    assert result["total_steps"] == 3 and result["invalidations"] == 1
    kinds = [(e["kind"], e["lap"], e["corner"], e["steps"]) for e in result["events"]]
    assert ("track_limit", 0, "T2", 1) in kinds and ("track_limit", 1, "T2", 2) in kinds
    assert any(k[0] == "invalidated" and k[1] == 1 for k in kinds)


def test_rule_events_are_absent_for_first_schema_raw_files(tmp_path):
    rel = "raw/test_rules_v1.parquet"
    v1 = pa.schema([f for f in RAW_SCHEMA][:18])
    write_parquet(v1.empty_table(), v1, DATA_DIR / rel)
    assert rule_events(rel, [CORNER]) is None


def _v6_database(path):
    """A current database taken back to v6: the v7 columns dropped, one lap of live data kept."""
    db.init_db(path)
    conn = sqlite3.connect(path)
    conn.execute("DROP VIEW v_lap")
    for column in db.LAP_V7_COLUMNS:
        conn.execute(f"ALTER TABLE lap DROP COLUMN {column}")
    conn.executescript(
        """INSERT INTO track (id, slug, name, length_m) VALUES (1, 'old', 'Old', 1000);
           INSERT INTO car (id, slug, name) VALUES (1, 'car', 'Car');
           INSERT INTO session (id, started_at, track_id, car_id, raw_path) VALUES (1, '2026-01-01', 1, 1, 'x');
           INSERT INTO lap (session_id, lap_number, fuel_used) VALUES (1, 0, 2.5);
           PRAGMA user_version = 6;"""
    )
    conn.commit()
    conn.close()


def test_migration_keeps_the_data_and_saves_a_copy_first(tmp_path):
    path = tmp_path / "index.sqlite"
    _v6_database(path)
    db.init_db(path)
    with db.connection(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        row = conn.execute("SELECT fuel_used, track_temp, tyre_temp_fl FROM lap").fetchone()
    assert row["fuel_used"] == 2.5 and row["track_temp"] is None
    backups = list(tmp_path.glob("index.v6.*.bak.sqlite"))
    assert len(backups) == 1
    backup = backups[0]
    with sqlite3.connect(backup) as old:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 6


def test_a_database_from_a_newer_build_is_refused(tmp_path):
    path = tmp_path / "index.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    with pytest.raises(db.SchemaTooNew, match="git pull"):
        db.init_db(path)


def test_session_detail_reports_corner_consistency():
    from test_pipeline import simulate

    session, _ = simulate(5, [1.0, 1.0, 0.99, 1.01, 1.0], track=b"Consistency Ring")
    detail = TestClient(app).get(f"/api/sessions/{session.finish()}").json()
    corners = detail["stats"]["corners"]
    assert len(corners) == 4
    assert all(c["laps"] >= 2 and c["stdev_s"] is not None and c["coast_s"] >= 0 for c in corners)
