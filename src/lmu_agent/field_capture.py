"""Experimental capture of every car in the session, started by `lmu record --opponents`.

Two streams per session, flushed to Parquet chunks every FLUSH_EVERY_S so a crash loses little:
- telemetry of each car LMU maps (position, speed, inputs), sampled at SAMPLE_HZ, kept only when it moved on;
- scoring of each car (~5 Hz in game): lap distance, laps, official times, pit state. This is the
  fallback trace when the game does not share the telemetry of remote cars."""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from datetime import datetime
from pathlib import Path

import pyarrow as pa

from .config import DATA_DIR
from .ingest import slugify
from .parquet_io import write_parquet
from .recorder import SESSION_TYPES, _text
from .sim import LMUScoringInfo, LMUVehicleScoring, LMUVehicleTelemetry, SimInfo

log = logging.getLogger(__name__)

OPPONENTS_DIR = DATA_DIR / "opponents"
SAMPLE_HZ = 25.0
FLUSH_EVERY_S = 30.0
IDLE_TIMEOUT_S = 30.0

F32, F64 = pa.float32(), pa.float64()

TEL_SCHEMA = pa.schema([
    ("t", F64), ("vid", pa.int32()), ("lap", pa.int16()), ("lap_start_t", F64),
    ("x", F32), ("y", F32), ("z", F32), ("speed_kmh", F32),
    ("throttle_pct", F32), ("brake_pct", F32), ("steering_pct", F32), ("gear", pa.int8()), ("rpm", F32),
])

SCORING_SCHEMA = pa.schema([
    ("t", F64), ("vid", pa.int32()), ("total_laps", pa.int16()), ("lap_dist_m", F32),
    ("last_lap_s", F32), ("best_lap_s", F32), ("last_s1_s", F32), ("last_s2_s", F32),
    ("place", pa.uint8()), ("in_pits", pa.bool_()), ("pit_state", pa.uint8()), ("count_lap_flag", pa.uint8()),
    ("x", F32), ("z", F32), ("speed_kmh", F32),
])


def _speed_kmh(v) -> float:
    return math.sqrt(v.x ** 2 + v.y ** 2 + v.z ** 2) * 3.6


class CaptureSession:
    def __init__(self, info: LMUScoringInfo):
        self.track = _text(info.mTrackName)
        self.session_type = SESSION_TYPES.get(int(info.mSession), "unknown")
        self.started_at = datetime.now().replace(microsecond=0)
        self.id = f"{self.started_at:%Y-%m-%dT%H-%M-%S}_{slugify(self.track)}"
        self.dir = OPPONENTS_DIR / self.id
        self.meta = {
            "id": self.id,
            "track": self.track,
            "track_slug": slugify(self.track),
            "length_m": float(info.mLapDist),
            "session_type": self.session_type,
            "started_at": self.started_at.isoformat(),
            "server": _text(info.mServerName) or None,
            "sample_hz": SAMPLE_HZ,
            "vehicles": {},
        }
        self.key = (self.track, int(info.mSession))
        self.tel: list[tuple] = []
        self.scoring: list[tuple] = []
        self.chunks = 0
        self.tel_rows = 0
        self.scoring_rows = 0
        self.last_tel_t: dict[int, float] = {}
        self.last_et = -1.0
        self.last_scoring_et = -1.0
        self.last_change = time.monotonic()
        self.last_flush = time.monotonic()

    def add_scoring(self, info: LMUScoringInfo, cars: list[LMUVehicleScoring]) -> None:
        et = float(info.mCurrentET)
        self.last_scoring_et = et
        for veh in cars:
            vid = int(veh.mID)
            self.scoring.append((
                et, vid, int(veh.mTotalLaps), float(veh.mLapDist),
                float(veh.mLastLapTime), float(veh.mBestLapTime), float(veh.mLastSector1), float(veh.mLastSector2),
                int(veh.mPlace), bool(veh.mInPits), int(veh.mPitState), int(veh.mCountLapFlag),
                float(veh.mPos.x), float(veh.mPos.z), _speed_kmh(veh.mLocalVel),
            ))
            known = self.meta["vehicles"].setdefault(str(vid), {"first_seen": et})
            known.update({
                "driver": _text(veh.mDriverName),
                "vehicle": _text(veh.mVehicleName),
                "class": _text(veh.mVehicleClass) or None,
                "is_player": bool(veh.mIsPlayer),
                "control": int(veh.mControl),
                "last_seen": et,
            })

    def add_telemetry(self, tel: LMUVehicleTelemetry) -> None:
        vid, t = int(tel.mID), float(tel.mElapsedTime)
        if self.last_tel_t.get(vid) == t:
            return
        self.last_tel_t[vid] = t
        self.tel.append((
            t, vid, int(tel.mLapNumber), float(tel.mLapStartET),
            float(tel.mPos.x), float(tel.mPos.y), float(tel.mPos.z), _speed_kmh(tel.mLocalVel),
            float(tel.mUnfilteredThrottle) * 100.0, float(tel.mUnfilteredBrake) * 100.0,
            float(tel.mUnfilteredSteering) * 100.0, int(tel.mGear), float(tel.mEngineRPM),
        ))

    @staticmethod
    def _table(rows: list[tuple], schema: pa.Schema) -> pa.Table:
        columns = list(zip(*rows))
        return pa.table({f.name: pa.array(c, type=f.type) for f, c in zip(schema, columns)}, schema=schema)

    def flush(self, live: bool = True) -> None:
        self.last_flush = time.monotonic()
        if not self.tel and not self.scoring and self.chunks:
            if not live:
                self._write_meta(live)
            return
        n = f"{self.chunks:04d}"
        if self.tel:
            write_parquet(self._table(self.tel, TEL_SCHEMA), TEL_SCHEMA, self.dir / f"tel_{n}.parquet")
        if self.scoring:
            write_parquet(self._table(self.scoring, SCORING_SCHEMA), SCORING_SCHEMA, self.dir / f"scoring_{n}.parquet")
        self.chunks += 1
        self.tel_rows += len(self.tel)
        self.scoring_rows += len(self.scoring)
        self.tel, self.scoring = [], []
        self._write_meta(live)

    def _write_meta(self, live: bool) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta.update({
            "tel_rows": self.tel_rows,
            "scoring_rows": self.scoring_rows,
            "telemetry_cars": len(self.last_tel_t),
            "updated_at": datetime.now().replace(microsecond=0).isoformat(),
            "live": live,
        })
        tmp = self.dir / "meta.json.tmp"
        tmp.write_text(json.dumps(self.meta, indent=1), encoding="utf-8")
        tmp.replace(self.dir / "meta.json")


class OpponentsCapture(threading.Thread):
    """Runs beside the player recorder, on its own view of the shared memory."""

    def __init__(self, sample_hz: float = SAMPLE_HZ):
        super().__init__(name="opponents-capture", daemon=True)
        self.interval = 1.0 / sample_hz
        self._halt = threading.Event()
        self._session: CaptureSession | None = None

    def stop(self) -> None:
        self._halt.set()
        self.join(timeout=5)

    def _close(self) -> None:
        session, self._session = self._session, None
        if session is None:
            return
        session.flush(live=False)
        if session.tel_rows or session.scoring_rows:
            log.info("Opponents capture saved: %s, %d cars (%d with telemetry), %d telemetry rows, %d scoring rows.",
                     session.id, len(session.meta["vehicles"]), len(session.last_tel_t),
                     session.tel_rows, session.scoring_rows)

    def _connect(self) -> SimInfo | None:
        while not self._halt.is_set():
            try:
                return SimInfo()
            except Exception:
                self._halt.wait(2.0)
        return None

    def run(self) -> None:
        sim = self._connect()
        if sim is None:
            return
        try:
            while not self._halt.wait(self.interval):
                self._tick(sim)
        except Exception:
            log.exception("Opponents capture stopped on an error.")
        finally:
            self._close()
            sim.close()

    def _tick(self, sim: SimInfo) -> None:
        data = sim.LMUData
        info = LMUScoringInfo.from_buffer_copy(data.scoring.scoringInfo)
        count = min(int(info.mNumVehicles), len(data.scoring.vehScoringInfo))
        if count <= 0 or info.mLapDist <= 0:
            self._close()
            return

        session = self._session
        et = float(info.mCurrentET)
        key = (_text(info.mTrackName), int(info.mSession))
        if session and (key != session.key or et < session.last_et - 1.0):
            self._close()
            session = None
        if session is None:
            session = self._session = CaptureSession(info)
            log.info("Opponents capture started: %s (%s), %d cars.", session.track, session.session_type, count)

        if et != session.last_et:
            session.last_et, session.last_change = et, time.monotonic()
        elif time.monotonic() - session.last_change > IDLE_TIMEOUT_S:
            self._close()
            return

        if et != session.last_scoring_et:
            session.add_scoring(info, [LMUVehicleScoring.from_buffer_copy(data.scoring.vehScoringInfo[j])
                                       for j in range(count)])
        active = min(int(data.telemetry.activeVehicles), len(data.telemetry.telemInfo))
        for i in range(active):
            session.add_telemetry(LMUVehicleTelemetry.from_buffer_copy(data.telemetry.telemInfo[i]))

        if time.monotonic() - session.last_flush > FLUSH_EVERY_S:
            session.flush()


def capture_dirs() -> list[Path]:
    if not OPPONENTS_DIR.exists():
        return []
    return sorted((d for d in OPPONENTS_DIR.iterdir() if (d / "meta.json").exists()), reverse=True)
