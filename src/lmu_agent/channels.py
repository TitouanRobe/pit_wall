"""Extended 50 Hz channels of the raw Parquet. Each entry is (column, type, reader). Car channels read
`LMUVehicleTelemetry`, wheel channels read one `LMUWheel` and become four columns suffixed by WHEELS.
Units are in the column name. Signs follow the base columns: lateral values and yaw rate > 0 to the right,
wheel rotation > 0 rolling forward. LMU reports brake temperatures in Kelvin despite its header comment."""
from __future__ import annotations

from typing import Any, Callable

import pyarrow as pa

G = 9.80665
KELVIN = 273.15
WHEELS = ("fl", "fr", "rl", "rr")

F32, U8, BOOL = pa.float32(), pa.uint8(), pa.bool_()

Channel = tuple[str, pa.DataType, Callable[[Any], Any]]


def _celsius(kelvin: float) -> float | None:
    return kelvin - KELVIN if kelvin > 0 else None


CAR_CHANNELS: list[Channel] = [
    ("clutch_pct", F32, lambda t: t.mUnfilteredClutch * 100.0),
    ("throttle_filtered_pct", F32, lambda t: t.mFilteredThrottle * 100.0),
    ("brake_filtered_pct", F32, lambda t: t.mFilteredBrake * 100.0),
    ("steering_filtered_pct", F32, lambda t: t.mFilteredSteering * 100.0),
    ("steering_torque_nm", F32, lambda t: t.mSteeringShaftTorque),
    ("yaw_rate_rads", F32, lambda t: t.mLocalRot.y),
    ("g_vert", F32, lambda t: t.mLocalAccel.y / G),
    ("vel_lat_ms", F32, lambda t: -t.mLocalVel.x),
    ("vel_long_ms", F32, lambda t: -t.mLocalVel.z),
    ("engine_torque_nm", F32, lambda t: t.mEngineTorque),
    ("water_temp_c", F32, lambda t: t.mEngineWaterTemp),
    ("oil_temp_c", F32, lambda t: t.mEngineOilTemp),
    ("turbo_boost", F32, lambda t: t.mTurboBoostPressure),
    ("overheating", BOOL, lambda t: t.mOverheating),
    ("speed_limiter", BOOL, lambda t: t.mSpeedLimiterActive),
    ("fuel_l", F32, lambda t: t.mFuel),
    ("virtual_energy_pct", F32, lambda t: t.mVirtualEnergy * 100.0),
    ("battery_pct", F32, lambda t: t.mBatteryChargeFraction * 100.0),
    ("regen_kw", F32, lambda t: t.mRegen),
    ("e_motor_torque_nm", F32, lambda t: t.mElectricBoostMotorTorque),
    ("e_motor_state", U8, lambda t: t.mElectricBoostMotorState),
    ("lift_coast_progress", U8, lambda t: t.mLiftAndCoastProgress),
    ("tc_level", U8, lambda t: t.mTC),
    ("tc_slip", U8, lambda t: t.mTCSlip),
    ("tc_cut", U8, lambda t: t.mTCCut),
    ("abs_level", U8, lambda t: t.mABS),
    ("motor_map", U8, lambda t: t.mMotorMap),
    ("migration", U8, lambda t: t.mMigration),
    ("arb_front", U8, lambda t: t.mFrontAntiSway),
    ("arb_rear", U8, lambda t: t.mRearAntiSway),
    ("brake_bias_rear_pct", F32, lambda t: t.mRearBrakeBias * 100.0),
    ("front_ride_height_mm", F32, lambda t: t.mFrontRideHeight * 1000.0),
    ("rear_ride_height_mm", F32, lambda t: t.mRearRideHeight * 1000.0),
    ("front_downforce_n", F32, lambda t: t.mFrontDownforce),
    ("rear_downforce_n", F32, lambda t: t.mRearDownforce),
    ("drag_n", F32, lambda t: t.mDrag),
    ("track_limits_steps", U8, lambda t: t.mTrackLimitsSteps),
    ("lap_invalidated", BOOL, lambda t: t.mLapInvalidated),
]

WHEEL_CHANNELS: list[Channel] = [
    ("tyre_temp_l_c", F32, lambda w: _celsius(w.mTemperature[0])),
    ("tyre_temp_c_c", F32, lambda w: _celsius(w.mTemperature[1])),
    ("tyre_temp_r_c", F32, lambda w: _celsius(w.mTemperature[2])),
    ("tyre_inner_c", F32, lambda w: _celsius(w.mTireInnerLayerTemperature[1])),
    ("tyre_carcass_c", F32, lambda w: _celsius(w.mTireCarcassTemperature)),
    ("tyre_optimal_c", F32, lambda w: w.mOptimalTemp),
    ("tyre_pressure_kpa", F32, lambda w: w.mPressure),
    ("tyre_wear", F32, lambda w: w.mWear),
    ("tyre_load_n", F32, lambda w: w.mTireLoad),
    ("grip_fract", F32, lambda w: w.mGripFract),
    ("wheel_rot_rads", F32, lambda w: -w.mRotation),
    ("brake_temp_c", F32, lambda w: _celsius(w.mBrakeTemp)),
    ("brake_pressure", F32, lambda w: w.mBrakePressure),
    ("ride_height_mm", F32, lambda w: w.mRideHeight * 1000.0),
    ("susp_deflection_mm", F32, lambda w: w.mSuspensionDeflection * 1000.0),
    ("surface", U8, lambda w: w.mSurfaceType),
    ("flat", BOOL, lambda w: w.mFlat),
]

_CAR_READERS = [read for _, _, read in CAR_CHANNELS]
_WHEEL_READERS = [read for _, _, read in WHEEL_CHANNELS]


def extended_fields() -> list[tuple[str, pa.DataType]]:
    return [(name, kind) for name, kind, _ in CAR_CHANNELS] + [
        (f"{name}_{wheel}", kind) for name, kind, _ in WHEEL_CHANNELS for wheel in WHEELS]


def read_extended(tel: Any) -> tuple:
    """Values in the order of `extended_fields`."""
    wheels = tel.mWheels
    four = (wheels[0], wheels[1], wheels[2], wheels[3])
    return (*(read(tel) for read in _CAR_READERS), *(read(w) for read in _WHEEL_READERS for w in four))
