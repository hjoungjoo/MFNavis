"""Distinguish small IMU jitter from a change of the solver's camera field."""

from __future__ import annotations

from collections import deque
import math
from typing import Any, Mapping

import quaternion

from PiFinder.pointing_model.quaternion_transforms import get_quat_angular_diff
from PiFinder.solve_acceptance import SIDEREAL_RATE_DEG_PER_SECOND

MOUNT_STATUS_MAX_AGE_SECONDS = 5.0


def field_mode(status, *, now, mount_control):
    """Only a fresh, connected driver can establish active tracking."""
    if not isinstance(status, dict):
        status = {}
    try:
        fresh = (
            0 <= now - float(status.get("updated", 0)) <= MOUNT_STATUS_MAX_AGE_SECONDS
        )
    except (TypeError, ValueError):
        fresh = False
    if status.get("connection_established") is True:
        if not fresh:
            return "unknown"
        enabled = status.get("tracking_enabled")
        if enabled is True:
            return "tracking"
        if enabled is False:
            return "fixed"
        return "unknown"
    if fresh and status.get("connection_health") == "usb_absent":
        return "fixed"
    return "unknown" if mount_control else "fixed"


class SolverMotionGate:
    """Use measured angular displacement before discarding temporal evidence.

    The IMU's per-sample moving bit is deliberately sensitive for dead reckoning.
    It must not independently tear down preprocessing on a stationary field.
    Compare against every orientation still in the five-frame star window.
    This catches a slow pan without accumulating IMU drift for minutes.
    """

    def __init__(self, threshold_deg: float = 0.1):
        self.threshold_deg = threshold_deg
        self._history: deque[tuple[float, quaternion.quaternion]] = deque(maxlen=4)
        self.reason = "stationary"
        self.displacement_deg: float | None = None

    def evaluate(
        self, metadata: Mapping[str, Any], *, mount_moving: bool, tracking: bool = False
    ) -> bool:
        imu = metadata.get("imu")
        imu_moving = bool(getattr(imu, "moving", False))
        self.displacement_deg = None
        try:
            exposure_delta = abs(float(metadata.get("imu_delta") or 0.0))
        except (TypeError, ValueError, OverflowError):
            exposure_delta = math.inf
        if not math.isfinite(exposure_delta):
            self._history.clear()
            self.reason = "invalid_exposure_motion"
            return True

        # Only a calibrated, healthy sample contemporary with this exposure
        # can override the instantaneous moving flag.
        orientation = None
        try:
            exposure_end = float(metadata["exposure_end"])
            if (
                imu is not None
                and math.isfinite(exposure_end)
                and imu.is_usable(now=exposure_end)
            ):
                orientation = imu.quat
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            pass

        if mount_moving or exposure_delta > self.threshold_deg:
            self._history.clear()
            self.reason = "mount_motion" if mount_moving else "exposure_motion"
            return True

        if orientation is None:
            self._history.clear()
            self.reason = "unverified_imu_motion" if imu_moving else "no_usable_imu"
            return imu_moving

        # A tracking equatorial mount rotates even when the stellar field
        # is stationary. Allow this only across frames, never during a slew.
        self.displacement_deg = 0.0
        for stamp, old in self._history:
            displacement = math.degrees(get_quat_angular_diff(old, orientation))
            self.displacement_deg = max(self.displacement_deg, displacement)
            elapsed = min(40.0, max(0.0, exposure_end - stamp))
            allowance = elapsed * SIDEREAL_RATE_DEG_PER_SECOND if tracking else 0.0
            if displacement > self.threshold_deg + allowance:
                self._history.clear()
                self._history.append((exposure_end, orientation))
                self.reason = "field_displacement"
                return True
        self._history.append((exposure_end, orientation))

        self.reason = "small_imu_jitter" if imu_moving else "stationary"
        return False

    def status(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "displacement_deg": self.displacement_deg,
            "threshold_deg": self.threshold_deg,
        }
