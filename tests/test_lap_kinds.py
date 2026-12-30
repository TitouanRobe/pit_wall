from __future__ import annotations

import numpy as np
import pyarrow as pa

from lmu_agent.ingest import classify_laps

DT = 0.02


def phase(seconds: float, pits: bool, speed: float) -> list[tuple[bool, float]]:
    return [(pits, speed)] * round(seconds / DT)


def raw_from(laps: list[list[tuple[bool, float]]]) -> pa.Table:
    numbers, pits, speeds = [], [], []
    for n, frames in enumerate(laps):
        numbers += [n] * len(frames)
        pits += [p for p, _ in frames]
        speeds += [v for _, v in frames]
    t = np.arange(len(numbers)) * DT
    return pa.table({"session_t_s": t.astype(np.float32), "lap_number": pa.array(numbers, pa.int16()),
                     "in_pits": pits, "speed_kmh": np.array(speeds, np.float32)})


def test_pit_lane_use_over_the_whole_lap():
    kinds = classify_laps(raw_from([
        phase(3, True, 0.0) + phase(10, True, 60.0) + phase(80, False, 180.0),
        phase(90, False, 180.0),
        phase(80, False, 180.0) + phase(8, True, 60.0),
        phase(5, True, 60.0) + phase(20, True, 0.0) + phase(8, True, 60.0) + phase(60, False, 180.0),
        phase(40, False, 180.0) + phase(15, True, 60.0) + phase(40, False, 180.0),
        phase(90, False, 180.0),
    ]))
    assert [k.kind for k in kinds.values()] == ["out", "flying", "in", "pit", "drive_through", "flying"]
    assert kinds[3].stop_ms == 20000 and kinds[0].stop_ms is None
    assert [k.started_in_pits for k in kinds.values()] == [True, False, False, True, False, False]
    assert [k.entered_pits for k in kinds.values()] == [False, False, True, False, True, False]


def test_entering_the_pit_lane_on_the_line_makes_the_previous_lap_the_in_lap():
    kinds = classify_laps(raw_from([
        phase(90, False, 180.0),
        phase(10, True, 60.0) + phase(25, True, 0.0) + phase(10, True, 60.0) + phase(60, False, 180.0),
    ]))
    assert kinds[0].kind == "in"
    assert kinds[1].kind == "pit"
