from __future__ import annotations

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from lmu_agent import db
from lmu_agent.config import DATA_DIR
from lmu_agent.ingest import rebuild_derived
from lmu_agent.parquet_io import BASE_RAW_FIELDS, RAW_SCHEMA, RAW_SCHEMA_VERSION, conform_raw, write_parquet
from test_pipeline import simulate


def hot_car(tel, veh, progress):
    tel.mLocalRot.y = 0.4
    tel.mRearBrakeBias = 0.42
    tel.mTC = 3
    tel.mFilteredThrottle = 0.5
    for i, wheel in enumerate(tel.mWheels):
        wheel.mTemperature[0], wheel.mTemperature[1], wheel.mTemperature[2] = 353.15, 358.15, 363.15
        wheel.mPressure = 170.0 + i
        wheel.mBrakeTemp = 723.15
        wheel.mRotation = -100.0
        wheel.mSurfaceType = 5 if i == 0 else 0


@pytest.fixture(scope="module")
def raw():
    session, _ = simulate(2, [1.0, 1.0], track=b"Channel Ring", tweak=hot_car)
    session_id = session.finish()
    with db.connection() as conn:
        path = conn.execute("SELECT raw_path FROM session WHERE id = ?", (session_id,)).fetchone()[0]
    return pq.read_table(DATA_DIR / path)


def test_raw_file_carries_every_channel_and_its_schema_version(raw):
    assert raw.schema.names == RAW_SCHEMA.names
    assert raw.schema.metadata[b"raw_schema_version"] == str(RAW_SCHEMA_VERSION).encode()


def test_extended_channels_are_converted_on_write(raw):
    row = raw.slice(raw.num_rows // 2, 1).to_pylist()[0]
    assert row["tyre_temp_l_c_fl"] == pytest.approx(80.0, abs=0.01)
    assert row["tyre_temp_r_c_rr"] == pytest.approx(90.0, abs=0.01)
    assert row["tyre_pressure_kpa_rr"] == pytest.approx(173.0)
    assert row["brake_temp_c_fr"] == pytest.approx(450.0, abs=0.01)
    assert row["wheel_rot_rads_rl"] == pytest.approx(100.0)
    assert (row["surface_fl"], row["surface_fr"]) == (5, 0)
    assert row["brake_bias_rear_pct"] == pytest.approx(42.0)
    assert row["throttle_filtered_pct"] == pytest.approx(50.0)
    assert row["yaw_rate_rads"] == pytest.approx(0.4)
    assert row["tc_level"] == 3
    assert row["tyre_inner_c_fl"] is None


def test_older_raw_files_read_back_with_null_channels(raw):
    old = raw.select([name for name, _ in BASE_RAW_FIELDS])
    conformed = conform_raw(old)
    assert conformed.schema.names == RAW_SCHEMA.names
    assert conformed.column("tyre_temp_c_c_fl").null_count == old.num_rows
    assert conformed.column("speed_kmh").equals(raw.column("speed_kmh"))


def test_lab_endpoint_resamples_a_lap_and_flags_dead_channels(raw):
    from fastapi.testclient import TestClient

    from lmu_agent.api import app

    client = TestClient(app)
    session_id = next(s["id"] for s in client.get("/api/sessions").json() if s["track"] == "channel_ring")
    data = client.get(f"/api/lab/sessions/{session_id}").json()
    status = {r["name"]: r["status"] for r in data["inventory"]}
    assert data["schema_version"] == RAW_SCHEMA_VERSION
    assert len(data["trace"]["channels"]["tyre_temp_c_c_fl"]) == len(data["trace"]["s"])
    assert status["tyre_load_n_fl"] == "zero" and status["brake_bias_rear_pct"] == "constant"
    assert client.get(f"/api/lab/sessions/{session_id}?lap=99").status_code == 404


def test_rebuild_still_reads_raw_files_of_the_first_schema(raw):
    with db.connection() as conn:
        row = conn.execute("SELECT s.raw_path FROM session s JOIN track t ON t.id = s.track_id WHERE t.slug = 'channel_ring'").fetchone()
    path = DATA_DIR / row["raw_path"]
    v1 = pa.schema(BASE_RAW_FIELDS)
    write_parquet(pq.read_table(path).select(v1.names), v1, path)
    assert rebuild_derived() >= 1
