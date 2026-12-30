from __future__ import annotations

import json
import logging
import math
import shutil
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime

import pyarrow as pa

from .channels import G, read_extended
from .config import DATA_DIR, POLL_INTERVAL_S, SPOOL_DIR, SPOOL_EVERY_FRAMES
from .ingest import LapRecord, SessionMeta, persist_session
from .parquet_io import RAW_SCHEMA, read_parquet, write_parquet
from .sim import LMUScoringInfo, LMUVehicleScoring, LMUVehicleTelemetry, SimInfo

log = logging.getLogger(__name__)

MIN_FRAMES = 500
LAP_WRAP_WINDOW_S = 3.0
MAX_BACKWARD_CLAMP_M = 30.0
OFFICIAL_TOLERANCE_MS = 1000
IDLE_TIMEOUT_S = 30.0
REFUEL_JUMP_L = 0.5
ENERGY_JUMP_PCT = 0.5
SESSION_TYPES = {0: "test"} | {i: "practice" for i in range(1, 5)} | {i: "quali" for i in range(5, 9)} | {
    9: "warmup"} | {i: "race" for i in range(10, 14)}


def _text(raw: bytes) -> str:
    """LMU writes names in Windows-1252 (one byte per accented letter). UTF-8 is kept when it decodes."""
    data = bytes(raw).split(b"\x00", 1)[0]
    try:
        return data.decode("utf-8").strip()
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace").strip()


@dataclass
class Snapshot:
    """A consistent copy of the player's structs, taken in one go to limit torn reads."""
    tel: LMUVehicleTelemetry
    veh: LMUVehicleScoring
    info: LMUScoringInfo
    game_version: int

    @classmethod
    def read(cls, sim: SimInfo) -> Snapshot | None:
        data = sim.LMUData
        if not data.telemetry.playerHasVehicle:
            return None
        idx = data.telemetry.playerVehicleIdx
        return cls(
            tel=LMUVehicleTelemetry.from_buffer_copy(data.telemetry.telemInfo[idx]),
            veh=LMUVehicleScoring.from_buffer_copy(data.scoring.vehScoringInfo[idx]),
            info=LMUScoringInfo.from_buffer_copy(data.scoring.scoringInfo),
            game_version=int(data.generic.gameVersion),
        )

    @property
    def key(self) -> tuple:
        return _text(self.info.mTrackName), int(self.info.mSession), _text(self.veh.mVehicleName)


@dataclass
class Tyres:
    front: str
    rear: str
    wear: tuple[float, float, float, float]

    @classmethod
    def read(cls, tel: LMUVehicleTelemetry) -> Tyres:
        return cls(_text(tel.mFrontTireCompoundName), _text(tel.mRearTireCompoundName),
                   tuple(round(float(w.mWear), 4) for w in tel.mWheels))


@dataclass
class LapState:
    """What is accumulated over one lap, in every session type. Consumption sums only the decreases, so a
    refuel in the pits never turns into negative use."""
    number: int
    start_et: float
    started_in_pits: bool
    invalidated: bool = False
    fuel_prev: float = 0.0
    fuel_used: float = 0.0
    energy_prev: float = 0.0
    energy_used: float = 0.0
    energy_seen: bool = False
    refuelled: bool = False
    limits_prev: int = 0
    limits_steps: int = 0
    tyres: Tyres | None = None
    tyres_on_track: bool = False

    @classmethod
    def begin(cls, tel: LMUVehicleTelemetry, veh: LMUVehicleScoring) -> LapState:
        lap = cls(int(tel.mLapNumber), float(tel.mLapStartET), bool(veh.mInPits))
        lap.fuel_prev = float(tel.mFuel)
        lap.energy_prev = float(tel.mVirtualEnergy) * 100.0
        lap.limits_prev = int(tel.mTrackLimitsSteps)
        return lap

    def observe(self, tel: LMUVehicleTelemetry, in_pits: bool) -> None:
        fuel = float(tel.mFuel)
        if fuel < self.fuel_prev:
            self.fuel_used += self.fuel_prev - fuel
        elif fuel - self.fuel_prev > REFUEL_JUMP_L:
            self.refuelled = True
        self.fuel_prev = fuel
        energy = float(tel.mVirtualEnergy) * 100.0
        self.energy_seen |= energy > 0
        if energy < self.energy_prev:
            self.energy_used += self.energy_prev - energy
        elif energy - self.energy_prev > ENERGY_JUMP_PCT:
            self.refuelled = True
        self.energy_prev = energy
        limits = int(tel.mTrackLimitsSteps)
        if limits > self.limits_prev:
            self.limits_steps += limits - self.limits_prev
        self.limits_prev = limits
        if not in_pits or not self.tyres_on_track:
            self.tyres = Tyres.read(tel)
            self.tyres_on_track = not in_pits


class LiveSession:
    def __init__(self, snap: Snapshot, spool_pool: ThreadPoolExecutor):
        info, veh, tel = snap.info, snap.veh, snap.tel
        model = _text(tel.mVehicleModel)
        session_type = SESSION_TYPES.get(int(info.mSession), "unknown")
        self.key = snap.key
        self.meta = SessionMeta(
            started_at=datetime.now().replace(microsecond=0),
            track_name=_text(info.mTrackName),
            track_length_m=float(info.mLapDist),
            car_name=model or _text(veh.mVehicleName),
            car_class=_text(veh.mVehicleClass) or None,
            driver=_text(veh.mDriverName) or _text(info.mPlayerName) or None,
            session_type=session_type,
            air_temp=float(info.mAmbientTemp),
            track_temp=float(info.mTrackTemp),
            wetness=float(info.mAvgPathWetness),
            game_version=str(snap.game_version),
            notes=_text(veh.mVehicleName) if model else None,
            tl_steps_per_point=int(info.mTrackLimitsStepsPerPoint) or None,
            tl_steps_per_penalty=int(info.mTrackLimitsStepsPerPenalty) or None,
        )
        self.spool_dir = SPOOL_DIR / self.meta.started_at.strftime("%Y-%m-%dT%H-%M-%S")
        self.spool_pool = spool_pool
        self.spool_count = 0
        self.frames: list[tuple] = []
        self.laps: list[LapRecord] = []
        self.awaiting_official: deque[LapRecord] = deque()
        self.official_times: deque[tuple[float, float, float]] = deque()
        self.lap = LapState.begin(tel, veh)
        self.total_laps = int(veh.mTotalLaps)
        self.scoring_et = -1.0
        self.anchor_dist = float(veh.mLapDist)
        self.anchor_et = float(info.mCurrentET)
        self.last_et = -1.0
        self.last_dist = 0.0
        self.frame_count = 0

    @property
    def length(self) -> float:
        return self.meta.track_length_m

    def _lap_dist(self, et: float, speed_ms: float, lap_start_et: float) -> float:
        """Scoring updates lap distance at ~5 Hz. Between updates we dead-reckon with speed so the
        50 Hz trace has a smooth, monotonic distance axis."""
        d = self.anchor_dist + speed_ms * max(0.0, et - self.anchor_et)
        if et - lap_start_et < LAP_WRAP_WINDOW_S and d > self.length / 2:
            d -= self.length
        d = max(d, 0.0)
        if 0 < self.last_dist - d < MAX_BACKWARD_CLAMP_M:
            d = self.last_dist
        return d

    def _close_lap(self, tel: LMUVehicleTelemetry, veh: LMUVehicleScoring, info: LMUScoringInfo) -> None:
        lap = self.lap
        lap.observe(tel, bool(veh.mInPits))
        record = LapRecord(
            lap_number=lap.number,
            lap_time_ms=round((float(tel.mLapStartET) - lap.start_et) * 1000),
            valid=not lap.invalidated,
            is_out_lap=lap.started_in_pits,
            is_in_lap=bool(veh.mInPits),
            fuel_used=round(lap.fuel_used, 3),
            refuelled=lap.refuelled,
            tl_steps=lap.limits_steps,
            tl_total=lap.limits_prev,
            air_temp=round(float(info.mAmbientTemp), 1),
            track_temp=round(float(info.mTrackTemp), 1),
            wetness=round(float(info.mAvgPathWetness), 3),
            raining=round(float(info.mRaining), 3),
            track_grip=int(info.mTrackGripLevel),
        )
        if lap.energy_seen:
            record.ve_end = round(lap.energy_prev, 2)
            record.ve_used = round(lap.energy_used, 2)
        if lap.tyres:
            record.tyre_front, record.tyre_rear, record.wear = lap.tyres.front, lap.tyres.rear, lap.tyres.wear
        self.laps.append(record)
        self.awaiting_official.append(record)
        log.info("Lap %d  %s%s", record.lap_number, format_lap_time(record.lap_time_ms),
                 "" if record.valid else "  (invalid)")
        self.lap = LapState.begin(tel, veh)
        self.last_dist = 0.0

    def _pair_official_timing(self) -> None:
        """Telemetry closes a lap and scoring publishes its official times, in either order and a few
        frames apart. Both events come once per lap and in lap order, so they are paired from two queues."""
        while self.awaiting_official and self.official_times:
            record = self.awaiting_official.popleft()
            lap_s, s1, s2 = self.official_times.popleft()
            if lap_s <= 0 or record.lap_time_ms is None or abs(lap_s * 1000 - record.lap_time_ms) > OFFICIAL_TOLERANCE_MS:
                continue
            record.lap_time_ms = round(lap_s * 1000)
            if s1 > 0 and s2 > s1:
                record.s1_ms, record.s2_ms, record.s3_ms = round(s1 * 1000), round((s2 - s1) * 1000), round((lap_s - s2) * 1000)

    def add(self, snap: Snapshot) -> None:
        tel, veh, info = snap.tel, snap.veh, snap.info
        et = float(tel.mElapsedTime)

        if float(info.mCurrentET) != self.scoring_et:
            self.scoring_et = float(info.mCurrentET)
            self.anchor_dist, self.anchor_et = float(veh.mLapDist), self.scoring_et
            if int(veh.mTotalLaps) == self.total_laps + 1:
                self.official_times.append((float(veh.mLastLapTime), float(veh.mLastSector1), float(veh.mLastSector2)))
                self._pair_official_timing()
            self.total_laps = int(veh.mTotalLaps)

        if int(tel.mLapNumber) != self.lap.number:
            self._close_lap(tel, veh, info)
            self._pair_official_timing()

        in_pits = bool(veh.mInPits)
        self.lap.invalidated |= bool(tel.mLapInvalidated)
        self.lap.observe(tel, in_pits)

        vel, acc, fwd = tel.mLocalVel, tel.mLocalAccel, tel.mOri[2]
        speed_ms = math.sqrt(vel.x ** 2 + vel.y ** 2 + vel.z ** 2)
        dist = self._lap_dist(et, speed_ms, float(tel.mLapStartET))
        self.last_dist = dist
        self.last_et = et

        # rF2 local frame: +x left, +z rearward. Exported as g_long > 0 accelerating, g_lat > 0 turning right.
        self.frames.append((
            et, self.lap.number, dist,
            tel.mPos.x, tel.mPos.y, tel.mPos.z, math.atan2(fwd.x, fwd.z),
            speed_ms * 3.6,
            tel.mUnfilteredThrottle * 100.0, tel.mUnfilteredBrake * 100.0, tel.mUnfilteredSteering * 100.0,
            tel.mGear, tel.mEngineRPM,
            -acc.x / G, -acc.z / G,
            bool(tel.mABSActive), bool(tel.mTCActive), in_pits,
            *read_extended(tel),
        ))
        self.frame_count += 1
        if len(self.frames) >= SPOOL_EVERY_FRAMES:
            self._spool()

    def _frames_table(self, frames: list[tuple]) -> pa.Table:
        columns = list(zip(*frames)) if frames else [[] for _ in RAW_SCHEMA]
        return pa.table({f.name: pa.array(col, type=f.type) for f, col in zip(RAW_SCHEMA, columns)}, schema=RAW_SCHEMA)

    def _spool(self) -> None:
        """Endurance safety net: move buffered frames to disk off the sampling thread."""
        frames, self.frames = self.frames, []
        path = self.spool_dir / f"chunk_{self.spool_count:04d}.parquet"
        self.spool_count += 1
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        state = {"meta": asdict(self.meta) | {"started_at": self.meta.started_at.isoformat()},
                 "laps": [asdict(l) for l in self.laps]}
        (self.spool_dir / "state.json").write_text(json.dumps(state))
        self.spool_pool.submit(write_parquet, self._frames_table(frames), RAW_SCHEMA, path)

    def finish(self) -> int | None:
        self.spool_pool.submit(lambda: None).result()
        if self.frame_count < MIN_FRAMES:
            log.info("Session too short, discarded (%d frames).", self.frame_count)
            shutil.rmtree(self.spool_dir, ignore_errors=True)
            return None
        if not self.laps:
            log.info("No completed lap, session discarded (%d frames).", self.frame_count)
            shutil.rmtree(self.spool_dir, ignore_errors=True)
            return None
        chunks =[read_parquet(p) for p in sorted(self.spool_dir.glob("chunk_*.parquet"))]
        raw = pa.concat_tables(chunks + [self._frames_table(self.frames)])
        session_id = persist_session(self.meta, raw, self.laps)
        shutil.rmtree(self.spool_dir, ignore_errors=True)
        log.info("Saved session %d: %d laps, %d frames.", session_id, len(self.laps), raw.num_rows)
        return session_id


def format_lap_time(ms: int | None) -> str:
    if ms is None:
        return "-:--.---"
    return f"{ms // 60000}:{(ms % 60000) / 1000:06.3f}"


def recover_spools() -> list[int]:
    """Persist sessions left in the spool by a crash or a killed process."""
    recovered = []
    for directory in sorted(SPOOL_DIR.glob("*")) if SPOOL_DIR.exists() else []:
        state_file = directory / "state.json"
        chunks = sorted(directory.glob("chunk_*.parquet"))
        if not state_file.exists() or not chunks:
            shutil.rmtree(directory, ignore_errors=True)
            continue
        state = json.loads(state_file.read_text())
        if not state["laps"]:
            log.info("Interrupted session %s had no completed lap, discarded.", directory.name)
            shutil.rmtree(directory, ignore_errors=True)
            continue
        meta =SessionMeta(**(state["meta"] | {"started_at": datetime.fromisoformat(state["meta"]["started_at"])}))
        laps = [LapRecord(**l) for l in state["laps"]]
        recovered.append(persist_session(meta, pa.concat_tables([read_parquet(p) for p in chunks]), laps))
        shutil.rmtree(directory)
    return recovered


def _connect() -> SimInfo:
    waiting = False
    while True:
        try:
            return SimInfo()
        except Exception:
            if not waiting:
                log.info("Waiting for Le Mans Ultimate (enable plugins in Settings > Gameplay)...")
                waiting = True
            time.sleep(2.0)


LOCK_FILE = DATA_DIR / ".recorder.lock"


def hold_single_instance():
    """Two recorders would save every session twice. The lock dies with the process, even on a crash."""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    handle = open(LOCK_FILE, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        message = "A recorder is already running (maybe started with Windows, see `lmu autostart status`)."
        log.error(message)
        raise SystemExit(message)
    return handle


def record_forever(opponents: bool = False) -> None:
    lock = hold_single_instance()
    for session_id in recover_spools():
        log.info("Recovered interrupted session %d.", session_id)

    capture = None
    if opponents:
        from .field_capture import OpponentsCapture
        capture = OpponentsCapture()
        capture.start()
        log.info("Experimental opponents capture on: every car in the session is recorded.")

    sim = _connect()
    log.info("Connected to LMU shared memory. Drive, sessions are saved when you return to the garage.")
    pool = ThreadPoolExecutor(max_workers=1)
    session: LiveSession | None = None
    last_et, last_change = -1.0, time.monotonic()

    def close() -> None:
        nonlocal session
        if session:
            session.finish()
            session = None

    try:
        while True:
            time.sleep(POLL_INTERVAL_S)
            snap = Snapshot.read(sim)
            if snap is None or snap.veh.mInGarageStall or snap.info.mLapDist <= 0:
                close()
                time.sleep(0.25)
                continue

            et = float(snap.tel.mElapsedTime)
            if et == last_et:
                if time.monotonic() - last_change > IDLE_TIMEOUT_S:
                    close()
                continue
            last_et, last_change = et, time.monotonic()

            if session and (snap.key != session.key or et < session.last_et - 1.0):
                close()
            if session is None:
                session = LiveSession(snap, pool)
                log.info("Recording %s, %s (%s).", session.meta.track_name, session.meta.car_name,
                         session.meta.session_type)
            session.add(snap)
    except KeyboardInterrupt:
        log.info("Stopping.")
    finally:
        close()
        pool.shutdown()
        if capture:
            capture.stop()
        sim.close()
        lock.close()
