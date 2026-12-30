"""Reading the experimental opponents captures written by `field_capture`."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from .config import grid_step_for
from .field_capture import SCORING_SCHEMA, TEL_SCHEMA, capture_dirs

MIN_TEL_POINTS = 50
LIVE_WITHIN_S = 90
CONTROL = {0: "player", 1: "ai", 2: "remote", 3: "replay"}
TRACE_CHANNELS = ["speed_kmh", "throttle_pct", "brake_pct", "steering_pct", "gear", "rpm", "x", "z"]


class NotFound(LookupError):
    pass


@dataclass
class Capture:
    meta: dict
    tel: dict[int, dict[str, np.ndarray]]
    scoring: dict[int, dict[str, np.ndarray]]


def _read(directory: Path, prefix: str, schema: pa.Schema) -> pa.Table:
    chunks = [pq.read_table(p) for p in sorted(directory.glob(f"{prefix}_*.parquet"))]
    return pa.concat_tables(chunks) if chunks else schema.empty_table()


def _by_vehicle(table: pa.Table) -> dict[int, dict[str, np.ndarray]]:
    cols = {n: table.column(n).to_numpy(zero_copy_only=False) for n in table.column_names}
    if not table.num_rows:
        return {}
    order = np.lexsort((cols["t"], cols["vid"]))
    cols = {n: v[order] for n, v in cols.items()}
    vids, starts = np.unique(cols["vid"], return_index=True)
    ends = np.append(starts[1:], len(order))
    return {int(v): {n: c[a:b] for n, c in cols.items()} for v, a, b in zip(vids, starts, ends)}


def _find(capture_id: str) -> Path:
    for directory in capture_dirs():
        if directory.name == capture_id:
            return directory
    raise NotFound(f"Opponents capture {capture_id} not found.")


@lru_cache(maxsize=4)
def _load(directory: Path, stamp: float) -> Capture:
    meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
    return Capture(meta, _by_vehicle(_read(directory, "tel", TEL_SCHEMA)),
                   _by_vehicle(_read(directory, "scoring", SCORING_SCHEMA)))


def load(capture_id: str) -> Capture:
    directory = _find(capture_id)
    return _load(directory, (directory / "meta.json").stat().st_mtime)


def _cumulative(lap_dist: np.ndarray, length: float) -> np.ndarray:
    """Lap distance unwrapped across the line, so it can be interpolated in time."""
    jumps = np.diff(lap_dist.astype(np.float64))
    step = np.where(jumps < -length / 2, 1, np.where(jumps > length / 2, -1, 0))
    return lap_dist + length * np.concatenate(([0], np.cumsum(step)))


@dataclass
class Track:
    t: np.ndarray
    cum: np.ndarray
    first_lap: int
    length: float

    def locate(self, t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        cum = np.interp(t, self.t, self.cum)
        k = np.floor(cum / self.length)
        return (self.first_lap + k).astype(int), cum - k * self.length

    def crossing(self, lap: int) -> float | None:
        target = (lap - self.first_lap) * self.length
        if target <= self.cum[0] or target > self.cum[-1]:
            return None
        return float(np.interp(target, np.maximum.accumulate(self.cum), self.t))


def _track(sc: dict[str, np.ndarray], length: float) -> Track:
    return Track(sc["t"].astype(np.float64), _cumulative(sc["lap_dist_m"], length), int(sc["total_laps"][0]), length)


def _laps(sc: dict[str, np.ndarray], track: Track) -> list[dict]:
    laps_of_rows, _ = track.locate(sc["t"])
    laps = []
    for n in np.unique(laps_of_rows)[:-1].tolist():
        start, end = track.crossing(n), track.crossing(n + 1)
        if start is None or end is None:
            continue
        after = sc["last_lap_s"][laps_of_rows == n + 1]
        official = float(after[-1]) if after.size and after[-1] > 0 else None
        measured = end - start
        time_s = official if official and abs(official - measured) < 2.0 else measured
        own = laps_of_rows == n
        laps.append({
            "lap": int(n),
            "time_ms": round(time_s * 1000),
            "official": official is not None and time_s == official,
            "in_pits": bool(sc["in_pits"][own].any()),
        })
    return laps


def _rate_hz(t: np.ndarray) -> float | None:
    if t.size < 3:
        return None
    dt = np.diff(t)
    dt = dt[dt > 0]
    return round(1.0 / float(np.median(dt)), 1) if dt.size else None


def _telemetry_summary(tel: dict[str, np.ndarray] | None) -> dict:
    if tel is None:
        return {"rows": 0, "hz": None, "inputs": False, "steering": False, "rpm": False, "gear": False}
    return {
        "rows": int(tel["t"].size),
        "hz": _rate_hz(tel["t"]),
        "inputs": bool(np.nanmax(tel["throttle_pct"]) > 1 or np.nanmax(tel["brake_pct"]) > 1),
        "steering": bool(np.nanmax(np.abs(tel["steering_pct"])) > 1),
        "rpm": bool(np.nanmax(tel["rpm"]) > 0),
        "gear": bool(np.nanmax(tel["gear"]) > 0),
    }


def _summary(meta: dict) -> dict:
    updated = meta.get("updated_at")
    age = (datetime.now() - datetime.fromisoformat(updated)).total_seconds() if updated else None
    return {
        "id": meta["id"],
        "track": meta["track"],
        "track_slug": meta["track_slug"],
        "length_m": meta["length_m"],
        "session_type": meta["session_type"],
        "started_at": meta["started_at"],
        "updated_at": updated,
        "server": meta.get("server"),
        "cars": len(meta["vehicles"]),
        "telemetry_cars": meta.get("telemetry_cars", 0),
        "live": bool(meta.get("live", False) and age is not None and age < LIVE_WITHIN_S),
    }


def list_captures() -> list[dict]:
    out = []
    for directory in capture_dirs():
        try:
            out.append(_summary(json.loads((directory / "meta.json").read_text(encoding="utf-8"))))
        except (OSError, ValueError, KeyError):
            continue
    return out


def capture_detail(capture_id: str) -> dict:
    capture = load(capture_id)
    length = capture.meta["length_m"]
    vehicles = []
    for key, info in capture.meta["vehicles"].items():
        vid = int(key)
        sc = capture.scoring.get(vid)
        laps = _laps(sc, _track(sc, length)) if sc is not None and sc["t"].size > 1 else []
        clean = [l["time_ms"] for l in laps if not l["in_pits"]]
        vehicles.append({
            "vid": vid,
            "driver": info.get("driver") or f"Car {vid}",
            "vehicle": info.get("vehicle"),
            "class": info.get("class"),
            "is_player": bool(info.get("is_player")),
            "control": CONTROL.get(info.get("control"), "unknown"),
            "laps": laps,
            "best_ms": min(clean) if clean else None,
            "scoring_rows": int(sc["t"].size) if sc is not None else 0,
            "scoring_hz": _rate_hz(sc["t"]) if sc is not None else None,
            "telemetry": _telemetry_summary(capture.tel.get(vid)),
        })
    vehicles.sort(key=lambda v: (v["best_ms"] is None, v["best_ms"] or 0, v["driver"]))
    return {"capture": _summary(capture.meta), "vehicles": vehicles}


def _resample(t: np.ndarray, s: np.ndarray, values: dict[str, np.ndarray], grid: np.ndarray,
              step_channels: set[str]) -> dict:
    order = np.argsort(t, kind="stable")
    t, s = t[order], np.maximum.accumulate(s[order])
    keep = np.concatenate(([True], np.diff(s) > 1e-3))
    t, s = t[keep], s[keep]
    inside = (grid >= s[0]) & (grid <= s[-1])

    def fit(v: np.ndarray, nearest: bool) -> list:
        v = v[order][keep].astype(np.float64)
        if nearest:
            idx = np.clip(np.searchsorted(s, grid), 0, s.size - 1)
            out = v[idx]
        else:
            out = np.interp(grid, s, v)
        return [round(float(x), 3) if ok else None for x, ok in zip(out, inside)]

    return {name: fit(v, name in step_channels) for name, v in values.items()}


def lap_traces(capture_id: str, picks: list[tuple[int, int]]) -> dict:
    capture = load(capture_id)
    length = capture.meta["length_m"]
    grid = np.append(np.arange(0.0, length, grid_step_for(length)), length)
    out = []
    for vid, lap in picks:
        sc = capture.scoring.get(vid)
        if sc is None or sc["t"].size < 2:
            raise NotFound(f"Car {vid} has no scoring data in this capture.")
        track = _track(sc, length)
        start, end = track.crossing(lap), track.crossing(lap + 1)
        if start is None or end is None:
            raise NotFound(f"Lap {lap} of car {vid} is not complete in this capture.")
        tel = capture.tel.get(vid)
        source = "scoring"
        if tel is not None:
            within = (tel["t"] >= start) & (tel["t"] <= end)
            if within.sum() >= MIN_TEL_POINTS:
                source = "telemetry"
        if source == "telemetry":
            t = tel["t"][within].astype(np.float64)
            channels = {n: tel[n][within] for n in TRACE_CHANNELS}
            hz = _rate_hz(t)
        else:
            within = (sc["t"] >= start) & (sc["t"] <= end)
            t = sc["t"][within].astype(np.float64)
            channels = {n: sc[n][within] for n in ("speed_kmh", "x", "z")}
            hz = _rate_hz(t)
        _, s = track.locate(t)
        s = np.where((t - start < 3.0) & (s > length / 2), 0.0, s)
        s = np.where((end - t < 3.0) & (s < length / 2), length, s)
        trace = _resample(t, s, channels, grid, {"gear"})
        t_full = np.concatenate(([start], t, [end]))
        s_full = np.concatenate(([0.0], s, [length]))
        trace["t_lap"] = [round(float(x), 3) for x in np.interp(grid, np.maximum.accumulate(s_full), t_full) - start]
        info = capture.meta["vehicles"].get(str(vid), {})
        out.append({
            "vid": vid,
            "lap": lap,
            "driver": info.get("driver") or f"Car {vid}",
            "vehicle": info.get("vehicle"),
            "is_player": bool(info.get("is_player")),
            "time_ms": next((l["time_ms"] for l in _laps(sc, track) if l["lap"] == lap), round((end - start) * 1000)),
            "source": source,
            "hz": hz,
            "trace": trace,
        })
    return {"track_slug": capture.meta["track_slug"], "s": [round(float(x), 1) for x in grid], "laps": out}
