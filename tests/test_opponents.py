from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient

from lmu_agent import opponents
from lmu_agent.api import app
from lmu_agent.field_capture import CaptureSession
from lmu_agent.sim import LMUScoringInfo, LMUVehicleScoring, LMUVehicleTelemetry

RADIUS = 250.0
LENGTH = 2 * math.pi * RADIUS
DT = 0.04
SCORING_EVERY = 5
CARS = [
    {"vid": 0, "name": b"Me", "pace": 50.0, "player": True, "telemetry": True, "inputs": True},
    {"vid": 7, "name": b"Rival", "pace": 52.0, "player": False, "telemetry": True, "inputs": False},
    {"vid": 9, "name": b"Ghost", "pace": 47.0, "player": False, "telemetry": False, "inputs": False},
]


def _state(car: dict, t: float) -> tuple[int, float, float]:
    travelled = car["pace"] * t + 100.0
    return int(travelled // LENGTH), travelled % LENGTH, car["pace"] * (1 + 0.1 * math.cos(travelled / RADIUS * 4))


@pytest.fixture(scope="module")
def capture_id() -> str:
    info = LMUScoringInfo()
    info.mTrackName, info.mSession, info.mLapDist = b"Opponent Ring", 1, LENGTH
    session = CaptureSession(info)
    frame, t = 0, 0.0
    while t < 3 * LENGTH / 47.0 + 5:
        info.mCurrentET = t
        cars = []
        for car in CARS:
            laps, dist, speed = _state(car, t)
            angle = dist / RADIUS
            veh = LMUVehicleScoring()
            veh.mID, veh.mDriverName, veh.mVehicleClass, veh.mIsPlayer = car["vid"], car["name"], b"GT3", car["player"]
            veh.mControl = 0 if car["player"] else 2
            veh.mTotalLaps, veh.mLapDist = laps, dist
            veh.mLastLapTime = LENGTH / car["pace"] if laps else 0.0
            veh.mPos.x, veh.mPos.z = RADIUS * math.sin(angle), RADIUS * math.cos(angle)
            veh.mLocalVel.z = -speed
            cars.append(veh)
            if car["telemetry"]:
                tel = LMUVehicleTelemetry()
                tel.mID, tel.mElapsedTime, tel.mLapNumber = car["vid"], t, laps
                tel.mPos.x, tel.mPos.z, tel.mLocalVel.z = veh.mPos.x, veh.mPos.z, -speed
                tel.mUnfilteredThrottle = 1.0 if car["inputs"] else 0.0
                tel.mGear = 4
                session.add_telemetry(tel)
        if frame % SCORING_EVERY == 0:
            session.add_scoring(info, cars)
        frame, t = frame + 1, t + DT
    session.flush(live=False)
    return session.id


def test_capture_is_listed_with_every_car(capture_id):
    listed = {c["id"]: c for c in TestClient(app).get("/api/opponents/captures").json()}
    assert listed[capture_id]["cars"] == 3
    assert listed[capture_id]["telemetry_cars"] == 2
    assert listed[capture_id]["live"] is False


def test_laps_and_data_availability_per_car(capture_id):
    detail = TestClient(app).get(f"/api/opponents/captures/{capture_id}").json()
    cars = {v["driver"]: v for v in detail["vehicles"]}
    assert [v["driver"] for v in detail["vehicles"]][0] == "Rival"
    assert cars["Rival"]["best_ms"] == pytest.approx(LENGTH / 52.0 * 1000, abs=5)
    assert cars["Ghost"]["best_ms"] == pytest.approx(LENGTH / 47.0 * 1000, abs=5)
    assert cars["Me"]["telemetry"]["inputs"] is True and cars["Me"]["is_player"]
    assert cars["Rival"]["telemetry"]["inputs"] is False and cars["Rival"]["telemetry"]["hz"] == pytest.approx(25, abs=1)
    assert cars["Ghost"]["telemetry"]["rows"] == 0 and cars["Ghost"]["control"] == "remote"


def test_traces_use_telemetry_when_shared_and_scoring_otherwise(capture_id):
    client = TestClient(app)
    detail = client.get(f"/api/opponents/captures/{capture_id}").json()
    picks = {v["driver"]: (v["vid"], v["laps"][0]["lap"]) for v in detail["vehicles"]}
    query = ",".join(f"{vid}:{lap}" for vid, lap in (picks["Rival"], picks["Ghost"]))
    data = client.get(f"/api/opponents/captures/{capture_id}/traces?laps={query}").json()
    rival, ghost = data["laps"]
    assert (rival["source"], ghost["source"]) == ("telemetry", "scoring")
    assert len(rival["trace"]["speed_kmh"]) == len(data["s"])
    assert rival["trace"]["t_lap"][-1] == pytest.approx(LENGTH / 52.0, abs=0.05)
    assert ghost["trace"]["t_lap"][-1] == pytest.approx(LENGTH / 47.0, abs=0.1)
    assert "throttle_pct" not in ghost["trace"]


def test_capture_loop_reads_every_car_from_shared_memory():
    from types import SimpleNamespace

    from lmu_agent.field_capture import OpponentsCapture
    from lmu_agent.sim.lmu_data import LMUObjectOut

    data = LMUObjectOut()
    data.scoring.scoringInfo.mTrackName = b"Memory Ring"
    data.scoring.scoringInfo.mLapDist = LENGTH
    data.scoring.scoringInfo.mNumVehicles = 2
    data.telemetry.activeVehicles = 2
    for i in range(2):
        data.scoring.vehScoringInfo[i].mID = data.telemetry.telemInfo[i].mID = 20 + i
        data.scoring.vehScoringInfo[i].mDriverName = f"Driver {i}".encode()
    capture = OpponentsCapture()
    sim = SimpleNamespace(LMUData=data)
    for k in range(10):
        data.scoring.scoringInfo.mCurrentET = k * 0.2
        for i in range(2):
            data.telemetry.telemInfo[i].mElapsedTime = k * 0.2
            data.scoring.vehScoringInfo[i].mLapDist = 10.0 * k
        capture._tick(sim)
    session_id = capture._session.id
    capture._close()
    detail = opponents.capture_detail(session_id)
    assert {v["driver"] for v in detail["vehicles"]} == {"Driver 0", "Driver 1"}
    assert all(v["telemetry"]["rows"] == 10 and v["scoring_rows"] == 10 for v in detail["vehicles"])


def test_bad_trace_requests_are_rejected(capture_id):
    client = TestClient(app)
    assert client.get(f"/api/opponents/captures/{capture_id}/traces?laps=7:99").status_code == 404
    assert client.get(f"/api/opponents/captures/{capture_id}/traces?laps=oops").status_code == 422
    assert client.get("/api/opponents/captures/../../etc").status_code == 404
