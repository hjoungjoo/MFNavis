"""Measure a known star field on fresh RAW while MFDS independently redetects it."""

from __future__ import annotations

import logging
import math
import time

import numpy as np

from PiFinder.alignment_projection import _plate_rotation, target_pixel_pointing
from PiFinder.solve_acceptance import (
    SIDEREAL_RATE_DEG_PER_SECOND,
    angular_separation_deg,
)
from PiFinder.solver_epoch import _latest_plate

logger = logging.getLogger("Solver.ROI")
ROI_PATH = "preprocessed_roi"
# A new catalog identification is mandatory even if the local fits stay good.
MAX_REFERENCE_SECONDS = 30.0
MAX_BACKGROUND_SECONDS = 12.0
MIN_STARS = 9
MAX_RMS_ARCSEC = 150.0


def _project(plate):
    """Predict star locations in the undistorted, rotated solver canvas."""
    ra, dec = np.radians(np.asarray(plate["matched_stars"])[:, :2].T)
    sky = np.column_stack(
        (np.cos(ra) * np.cos(dec), np.sin(ra) * np.cos(dec), np.sin(dec))
    )
    rays = sky @ _plate_rotation(plate).T
    if np.any(rays[:, 0] <= 0):
        raise ValueError("star behind camera")
    h, w, _ = plate["_alignment_frame"]
    f = w / (2 * math.tan(math.radians(plate["FOV"]) / 2))
    return np.column_stack(
        (h / 2 - f * rays[:, 2] / rays[:, 0], w / 2 - f * rays[:, 1] / rays[:, 0])
    )


def _near(a, b, limit_arcsec=60):
    return all(
        angular_separation_deg(a["RA" + s], a["Dec" + s], b["RA" + s], b["Dec" + s])
        <= limit_arcsec / 3600
        for s in ("", "_target")
    )


def _reference(solution):
    # A temporal detection with no usable stars on its latest RAW is not
    # sufficient to start the fast path. It remains usable for ordinary solving.
    epoch = solution.get("_epoch") or {}
    return (
        epoch.get("method") == "latest_raw"
        and epoch.get("stars", 0) >= MIN_STARS
        and epoch.get("rmse_arcsec", math.inf) <= MAX_RMS_ARCSEC
        and len(solution.get("matched_stars", ())) >= MIN_STARS
    )


class FieldTracker:
    def __init__(self):
        self.verified_count = 0
        self.reset("cold")

    def reset(self, reason):
        self.reason = reason
        self.plate = None
        self.stamp = None
        self.reference_time = None
        self.background_failures = 0
        self.background_issue = None
        self.pending = None

    def status(self):
        return dict(
            reason=self.reason,
            reference_time=self.reference_time,
            background_failures=self.background_failures,
            verified_count=self.verified_count,
            background_issue=self.background_issue,
        )

    def seed(self, solution, stamp):
        if not _reference(solution):
            self.reset("insufficient_reference")
            return
        self.reset("catalog_lock")
        # The solver strips matches for 512-space photometry after publication.
        self.plate = dict(solution)
        self.stamp = self.reference_time = stamp

    def _predict(self, plate, stamp, mode):
        q = dict(plate)
        if mode == "fixed":
            delta = (stamp - self.stamp) * SIDEREAL_RATE_DEG_PER_SECOND
            for k in ("RA", "RA_target"):
                q[k] = (q[k] + delta) % 360
        return q

    def _measure(self, plate, stamp, raw, mode, target, geometry):
        start = time.perf_counter()
        q = self._predict(plate, stamp, mode)
        q["matched_centroids"] = _project(q)
        matches = {}
        fit = _latest_plate(
            q,
            raw,
            geometry["rotation_deg"],
            geometry["distortion_coefficients"],
            matches=matches,
        )
        if fit is None:
            return None
        attitude, count, rms = fit
        if count < MIN_STARS or rms > MAX_RMS_ARCSEC:
            return None
        canvas = q["_alignment_frame"]
        ra, dec = target_pixel_pointing(
            dict(attitude, frame=canvas, FOV=q["FOV"]), target
        )
        result = dict(
            attitude,
            RA_target=ra,
            Dec_target=dec,
            FOV=q["FOV"],
            _alignment_frame=canvas,
            Matches=count,
            RMSE=rms,
            T_solve=(time.perf_counter() - start) * 1000,
            **matches,
        )
        # Never inherit the previous frame's probability or invent a fresh blind solve.
        if not _near(q, result):
            return None
        result["_epoch"] = dict(
            mode=mode,
            method="roi",
            frames=1,
            stars=count,
            reference_age_s=stamp - self.reference_time,
            last_end=stamp,
        )
        return result

    def measure(self, raw, stamp, mode, target, geometry):
        self.pending = None
        if self.plate is None:
            return None
        if (
            self.plate["_epoch"]["mode"] != mode
            or mode not in {"fixed", "tracking"}
            or not 0 < stamp - self.stamp <= MAX_BACKGROUND_SECONDS
            or not 0 < stamp - self.reference_time <= MAX_REFERENCE_SECONDS
        ):
            self.reset("expired")
            return None
        try:
            result = self._measure(self.plate, stamp, raw, mode, target, geometry)
        except Exception:
            logger.exception("ROI fit unavailable, resuming full-field solving")
            result = None
        if not result:
            self.reset("weak_or_inconsistent_stars")
        else:
            self.reason = "latest_raw"
        return result

    def check_background(
        self, candidate, source_stamp, stamp, current, raw, mode, target, geometry
    ):
        """Verify a new MFDS identification on this same RAW before adopting its IDs."""
        if (
            self.plate is None
            or not self.reference_time < source_stamp <= stamp
            or stamp - source_stamp > MAX_BACKGROUND_SECONDS
        ):
            return
        check = None
        if _reference(candidate):
            try:
                expected = self._predict(self.plate, source_stamp, mode)
                if (
                    candidate["_epoch"]["mode"] != mode
                    or candidate["_epoch"]["last_end"] != source_stamp
                    or not _near(candidate, expected, 120)
                ):
                    self.background_failed("source_disagreement")
                    return
                # Use the last accepted pose to predict this frame, with the
                # independent catalog and scale from the background solve.
                seed = dict(candidate)
                for key in ("RA", "Dec", "Roll", "RA_target", "Dec_target"):
                    seed[key] = self.plate[key]
                check = self._measure(seed, stamp, raw, mode, target, geometry)
            except Exception:
                logger.exception("Background catalog recheck failed")
        if check is None or not _near(check, current):
            self.background_failed(
                "reference_quality"
                if not _reference(candidate)
                else "current_fit"
                if check is None
                else "current_disagreement"
            )
            return
        self.pending = (dict(candidate), source_stamp, check)
        self.background_failures = 0
        self.background_issue = None
        self.reason = "background_verified"

    def background_failed(self, issue="no_fresh_solution"):
        self.background_failures += 1
        self.reason = "background_unconfirmed"
        if self.background_failures >= 2:
            self.reset("background_lost")
        self.background_issue = issue

    def commit(self, solution, stamp):
        """Advance the pose only after the normal continuity and motion checks."""
        if self.plate is None:
            return
        if self.pending is not None:
            self.verified_count += 1
            self.plate, self.reference_time, solution = self.pending
            self.pending = None
        for k in ("RA", "Dec", "Roll", "RA_target", "Dec_target"):
            self.plate[k] = solution[k]
        self.stamp = stamp
