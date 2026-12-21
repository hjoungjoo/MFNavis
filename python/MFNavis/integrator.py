#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Integrator process.

Owns the long-lived :class:`PointingEstimate`. Applies per-attempt
:class:`SolveResult` messages from ``solver_queue`` onto the long-lived
estimate, advances the ``estimate`` cells via IMU dead-reckoning between
solves, and publishes the result to ``shared_state``.

Responsibility split:

* The **solver** holds no long-lived state. It builds a
  :class:`SolveResult` per attempt (a :class:`SuccessfulSolve` or
  :class:`FailedSolve`) and pushes it to ``solver_queue``.

* The **integrator** holds the anchor and is the sole owner of the
  :class:`PointingEstimate`. ``pointing.<axis>.solve`` cells are the IMU
  dead-reckoning reference, updated only on a :class:`SuccessfulSolve`.
  On a :class:`FailedSolve` it preserves the previous ``solve`` cells so
  dead-reckoning continues.

A single :class:`ImuDeadReckoning` instance handles both axes: it
captures the (camera, aligned) pair at each successful solve as a
static ``q_cam2aligned`` rotation, and reapplies it to the camera
prediction during dead-reckoning. The IDR remains a math primitive
(``RaDecRoll`` in, ``RaDecRoll`` out); this module bridges between it
and :class:`PointingEstimate`.

Telemetry record/replay is handled by :class:`TelemetryManager`
(``telemetry.py``). Replayed sessions are converted back into
:class:`SolveResult` / :class:`ImuSample` messages and fed through the
same ``_apply_*`` / ``_advance_with_imu`` paths as live data.
"""

from __future__ import annotations

import copy
import logging
import queue
import time
from PiFinder.solver_capture import CaptureRecorder
from typing import Optional

import numpy as np
import quaternion  # numpy-quaternion

import PiFinder.calc_utils as calc_utils
from PiFinder import config
from PiFinder import state_utils
from PiFinder.alignment_projection import target_pixel_pointing
from PiFinder.board_config import get_imu_mount
from PiFinder.solver_frame_map import stage5_rotation_deg
from PiFinder.types.coordinates import RaDecRoll
from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.pointing_model.imu_dead_reckoning import ImuDeadReckoning
import PiFinder.pointing_model.quaternion_transforms as qt
from PiFinder.telemetry import TelemetryManager
from PiFinder.types.positioning import (
    FailedSolve,
    ImuSample,
    Pointing,
    PointingAxis,
    PointingEstimate,
    SolveResult,
    SolveSource,
    SuccessfulSolve,
)

logger = logging.getLogger("IMU.Integrator")

# Use IMU tracking if the angle moved is above this deadband.
IMU_MOVED_ANG_THRESHOLD = np.deg2rad(0.06)


def integrator(
    shared_state,
    solver_queue,
    console_queue,
    log_queue,
    is_debug=False,
    command_queue=None,
    camera_command_queue=None,
):
    MultiprocLogging.configurer(log_queue)
    if is_debug:
        logger.setLevel(logging.DEBUG)
    logger.debug("Starting Integrator")

    telemetry = None
    field_capture = CaptureRecorder("integrator", shared_state=shared_state)
    try:
        cfg = config.Config()
        # Single IMU dead-reckoner handling both axes. Seeded with the
        # (camera, aligned) pair at each successful plate-solve.
        idr = ImuDeadReckoning(
            get_imu_mount(cfg.get_option),
            solve_rotation_deg=stage5_rotation_deg(
                cfg.get_option("screen_direction"), cfg.get_option("camera_rotation")
            ),
        )

        # Long-lived estimate. `solve` cells == anchor; `estimate` cells
        # are what consumers read. Empty until the first successful solve.
        estimate = PointingEstimate()
        # Epoch of the last estimate we published; gate re-publishing on it.
        last_published_time = time.time()
        last_published_imu_time = 0.0
        applied_target_pixel = None

        was_replaying = False
        power_epoch = None
        recording = False

        def publish_estimate():
            if power_epoch is None or telemetry.replaying:
                shared_state.set_solution(copy.deepcopy(estimate))
            else:
                shared_state.set_observed_solution(copy.deepcopy(estimate), power_epoch)

        telemetry = TelemetryManager(
            cfg, shared_state, console_queue, camera_command_queue
        )

        while True:
            idle, epoch = state_utils.observation_cycle(shared_state)
            field_capture.poll()
            capture_published_ns = None

            telemetry.poll_commands(command_queue)
            if epoch is not None:
                busy = telemetry.replaying or telemetry.recording
                if recording != busy:
                    shared_state.power_event("telemetry", busy)
                    recording = busy
                if power_epoch != epoch:
                    power_epoch = epoch
                    if epoch:
                        estimate = PointingEstimate()
                        idr.reset()
                        applied_target_pixel = None
                        last_published_time = last_published_imu_time = 0.0
                if idle and not telemetry.replaying:
                    _drain_queue(solver_queue)
                    continue

            pointing_updated = False

            # 1. Pull the next message — from the replay stream when
            #    replaying, otherwise from the solver queue.
            solve_result: Optional[SolveResult] = None
            replay_imu: Optional[ImuSample] = None

            if telemetry.replaying:
                if not was_replaying:
                    was_replaying = True
                    # Recorded epochs are in the past; rewind the publish
                    # gate so replayed estimates pass the newer-than check.
                    last_published_time = 0.0
                    last_published_imu_time = 0.0
                # The solver keeps running during replay; discard its output.
                _drain_queue(solver_queue)
                message = telemetry.next_replay_message()
                if isinstance(message, (SuccessfulSolve, FailedSolve)):
                    solve_result = message
                elif isinstance(message, ImuSample):
                    replay_imu = message
            else:
                if was_replaying:
                    # Replay ended — reset to a clean unanchored state.
                    was_replaying = False
                    estimate = PointingEstimate()
                    idr.reset()
                    last_published_time = time.time()
                    last_published_imu_time = 0.0
                    logger.info("Replay ended, integrator state reset")
                try:
                    item = solver_queue.get(block=False)
                    if power_epoch is None:
                        solve_result = item
                    elif isinstance(item, tuple) and item[0] == power_epoch:
                        solve_result = item[1]
                except queue.Empty:
                    pass

            if isinstance(solve_result, SuccessfulSolve):
                telemetry.record_solve(
                    solve_result, predicted=estimate.pointing.aligned.estimate
                )
                estimate = _apply_successful_solve(estimate, solve_result, idr)
                if not telemetry.replaying:
                    _realign_estimate(estimate, shared_state.target_pixel(), idr)
                pointing_updated = True
            elif isinstance(solve_result, FailedSolve):
                telemetry.record_solve(
                    solve_result, predicted=estimate.pointing.aligned.estimate
                )
                estimate = _apply_failed_solve(estimate, solve_result)
                # Publish unconditionally so auto-exposure sees the failed
                # attempt (Matches=0, fresh last_solve_attempt). The estimate
                # cells are preserved, so once anchored this keeps solve_state
                # True and the last pointing visible; the IMU advance below
                # progresses it when motion exceeds the deadband.
                publish_estimate()
                capture_published_ns = time.monotonic_ns()

            if not telemetry.replaying and hasattr(shared_state, "smooth_tracking"):
                visual = shared_state.smooth_tracking()
                if (visual.get("request") or {}).get("mode") == "active":
                    measurement = visual.get("measurement")
                    if measurement is not None and not visual.get("fault"):
                        pointing_updated = (
                            _apply_visual_measurement(
                                estimate,
                                measurement,
                                shared_state.target_pixel(),
                                visual.get("active_reference"),
                            )
                            or pointing_updated
                        )

            # 2. Pull the current IMU sample — from the replay stream when
            #    replaying — and record it. Recording happens before the
            #    anchor gate so sessions capture IMU data from the start,
            #    not only once the first solve has anchored dead-reckoning.
            #    (record_imu dedupes on sample timestamp and is a no-op
            #    while replaying or when recording is off.)
            imu = replay_imu if telemetry.replaying else shared_state.imu()
            if imu:
                telemetry.record_imu(imu)

            # 2b. Record the camera-side radiometer sample (exposure, sky
            #     background, MAD, quadrant gradient). record_radio dedupes
            #     on frame sequence, rate-limits to ~1 Hz, and is a no-op
            #     while replaying or when recording is off.
            try:
                telemetry.record_radio(shared_state.sqm_radiometer_sample())
            except (BrokenPipeError, ConnectionResetError, AttributeError):
                pass

            # If we have an anchor and didn't just do a fresh plate-solve,
            # try to advance the estimate via IMU dead-reckoning.
            if (
                imu
                and not pointing_updated
                and idr.is_initialized()
                and estimate.imu_anchor is not None
                and (telemetry.replaying or imu.is_usable())
            ):
                if _advance_with_imu(estimate, idr, imu):
                    pointing_updated = True

            # Reproject a cached camera plate as soon as alignment changes.
            # The integrator remains the only writer; an in-flight solve is
            # also reprojected above, so it cannot restore the old alignment.
            target_pixel = tuple(shared_state.target_pixel())
            alignment_updated = False
            if target_pixel != applied_target_pixel and not telemetry.replaying:
                alignment_updated = _realign_estimate(estimate, target_pixel, idr)
                if alignment_updated:
                    applied_target_pixel = target_pixel

            # Publish stationary IMU observations at most once per second.
            # Their epoch proves the anchored estimate is still monitored;
            # it must not turn an old camera solve into a fresh one.
            imu_observed_time = estimate.imu_observed_time or 0.0
            imu_observation_updated = imu_observed_time - last_published_imu_time >= 1.0
            # 3. Publish if we updated something newer than what we last sent.
            if (
                (pointing_updated or alignment_updated or imu_observation_updated)
                and estimate.estimate_time is not None
                and (
                    estimate.estimate_time > last_published_time
                    or alignment_updated
                    or imu_observation_updated
                )
                and estimate.pointing.aligned.estimate is not None
            ):
                aligned = estimate.pointing.aligned.estimate
                estimate.constellation = _get_constellation(aligned.RA, aligned.Dec)
                estimate.Alt, estimate.Az = _get_alt_az(
                    aligned.RA,
                    aligned.Dec,
                    shared_state.location(),
                    shared_state.datetime(),
                )

                publish_estimate()
                capture_published_ns = time.monotonic_ns()
                last_published_time = estimate.estimate_time
                last_published_imu_time = imu_observed_time

            if solve_result is not None and not telemetry.replaying:
                capture_token = field_capture.begin(
                    {
                        "frame_id": solve_result.diagnostics.FrameId,
                        "exposure_end": solve_result.last_solve_attempt,
                    }
                )
                if capture_token is not None:
                    field_capture.finish(
                        capture_token,
                        {
                            "published": capture_published_ns is not None,
                            "published_monotonic_ns": capture_published_ns,
                            "successful_solve": isinstance(
                                solve_result, SuccessfulSolve
                            ),
                            "pointing": estimate.pointing,
                            "estimate_time": estimate.estimate_time,
                            "last_solve_success": estimate.last_solve_success,
                            "diagnostics": solve_result.diagnostics,
                        },
                    )

            telemetry.flush()

    except EOFError:
        logger.error("Main no longer running for integrator")
    finally:
        field_capture.close()
        if telemetry is not None:
            telemetry.stop()


def _apply_visual_measurement(estimate, measurement, target_pixel, reference):
    """Update estimate cells only; reject stale/uncertain optical provenance."""
    if (
        not measurement.valid
        or not measurement.timing.verified
        or measurement.camera_radec_roll is None
        or measurement.aligned_radec is None
        or not reference
        or reference["id"] != measurement.context.reference
        or tuple(reference["target_pixel"]) != tuple(target_pixel)
        or measurement.timing.wall_midpoint <= (estimate.estimate_time or 0)
        or not measurement.timing.usable(time.monotonic(), 2, 0.05)
    ):
        return False
    camera = Pointing(*measurement.camera_radec_roll)
    estimate.pointing.camera.estimate = camera
    estimate.pointing.aligned.estimate = Pointing(
        *measurement.aligned_radec, camera.Roll
    )
    estimate.estimate_time = measurement.timing.wall_midpoint
    estimate.last_visual_observation = measurement.timing.wall_midpoint
    estimate.solve_source = SolveSource.VISUAL
    estimate.visual_context = {
        "session": measurement.context.session,
        "reference": measurement.context.reference,
        "sequence": measurement.sequence,
        "bound_arcsec": measurement.bound_arcsec,
    }
    return True


def _apply_successful_solve(
    estimate: PointingEstimate,
    result: SuccessfulSolve,
    idr: ImuDeadReckoning,
) -> PointingEstimate:
    """Apply a :class:`SuccessfulSolve` onto the long-lived estimate.

    Fans the flat ``camera``/``aligned`` solve-truth into both the
    ``solve`` and ``estimate`` cells of each axis, refreshes the IMU
    anchor, and reseeds the dead-reckoner with the (camera, aligned)
    pair + anchor quaternion. The solved frame's epoch
    (``last_solve_success`` == the frame's ``exposure_end``) becomes
    the aggregate's ``estimate_time``.
    """
    if estimate.visual_context is not None:
        if result.last_solve_success <= (estimate.last_solve_success or 0):
            return estimate
        if result.last_solve_success <= (estimate.estimate_time or 0):
            estimate.pointing.camera.solve = result.camera
            estimate.pointing.aligned.solve = result.aligned
            estimate.alignment = result.alignment
            estimate.alignment_projection = result.diagnostics.AlignmentProjection
            estimate.last_solve_success = result.last_solve_success
            if result.last_solve_attempt >= estimate.last_solve_attempt:
                estimate.last_solve_attempt = result.last_solve_attempt
                estimate.diagnostics = result.diagnostics
            return estimate
        estimate.visual_context = None
    estimate.pointing.camera = PointingAxis(
        solve=result.camera,
        estimate=result.camera,
    )
    estimate.pointing.aligned = PointingAxis(
        solve=result.aligned,
        estimate=result.aligned,
    )

    estimate.imu_anchor = result.imu_anchor
    estimate.solve_source = SolveSource.CAMERA
    estimate.estimate_time = result.last_solve_success
    estimate.imu_observed_time = None
    estimate.last_solve_attempt = result.last_solve_attempt
    estimate.last_solve_success = result.last_solve_success
    estimate.diagnostics = result.diagnostics
    estimate.alignment = result.alignment
    estimate.alignment_projection = result.diagnostics.AlignmentProjection
    estimate.matched_centroids = result.matched_centroids
    estimate.matched_stars = result.matched_stars
    estimate.matched_catID = result.matched_catID

    # Reseed the dead-reckoner from the new anchor. camera/aligned are
    # always present on a SuccessfulSolve, so no None-guard is needed.
    q_anchor = result.imu_anchor
    if q_anchor is None:
        q_anchor = quaternion.quaternion(np.nan)
    idr.solve(
        result.camera.as_radecroll(),
        result.aligned.as_radecroll(),
        q_anchor,
    )

    return estimate


def _realign_estimate(estimate, target_pixel, idr):
    """Change the eyepiece calibration without inventing a new observation."""
    plate = estimate.alignment_projection
    if not plate or estimate.pointing.camera.solve is None:
        return False
    ra, dec = target_pixel_pointing(plate, target_pixel)
    camera = estimate.pointing.camera.solve
    aligned = Pointing(RA=ra, Dec=dec, Roll=camera.Roll)
    camera_now = estimate.pointing.camera.estimate or camera
    q_delta = (
        camera_now.as_radecroll().as_quaternion()
        * camera.as_radecroll().as_quaternion().conjugate()
    )
    estimate.pointing.aligned = PointingAxis(
        solve=aligned,
        estimate=Pointing.from_radecroll(
            RaDecRoll.from_quaternion(q_delta * aligned.as_radecroll().as_quaternion())
        ),
    )
    estimate.alignment_projection = {**plate, "target_pixel": tuple(target_pixel)}
    anchor = estimate.imu_anchor
    if anchor is None:
        anchor = quaternion.quaternion(np.nan)
    if estimate.visual_context is None:
        idr.solve(camera.as_radecroll(), aligned.as_radecroll(), anchor)
    return True


def _apply_failed_solve(
    estimate: PointingEstimate,
    result: FailedSolve,
) -> PointingEstimate:
    """Apply a :class:`FailedSolve` onto the long-lived estimate.

    Preserves the ``solve`` cells and ``imu_anchor`` (the anchor must
    survive so dead-reckoning continues) and refreshes diagnostics/timing
    with ``solve_source=CAMERA_FAILED``.

    The ``estimate`` cells are **preserved**, not cleared: once anchored,
    the last (IMU-progressed) pointing remains the best available answer
    and the IMU advance progresses it on subsequent loops. Clearing them
    here would drop ``solve_state`` to False ("no solve") whenever a solve
    failed while the IMU sat in its deadband — even though dead-reckoning
    still knows where we point. ``estimate_time`` is likewise left intact;
    a fresh epoch only attaches when the IMU actually advances the cells.
    """
    if result.last_solve_attempt >= estimate.last_solve_attempt:
        estimate.diagnostics = result.diagnostics
        estimate.last_solve_attempt = result.last_solve_attempt
        estimate.last_solve_success = (
            max(estimate.last_solve_success or 0, result.last_solve_success or 0)
            or None
        )
    if estimate.visual_context is None:
        estimate.solve_source = SolveSource.CAMERA_FAILED
    return estimate


def _advance_with_imu(
    estimate: PointingEstimate,
    idr: ImuDeadReckoning,
    imu: ImuSample,
) -> bool:
    """Advance ``estimate``'s ``estimate`` cells via IMU dead-reckoning.

    Returns ``True`` if cells were advanced, ``False`` if the IMU does
    not report actual motion or motion was below the deadband.
    """
    if estimate.visual_context is not None:
        # Without an IMU sample synchronized to this optical exposure, advancing
        # from the old plate anchor would erase the newer optical correction.
        return False
    if not imu.orientation_valid():
        return False

    if (
        idr.is_initialized()
        and estimate.imu_anchor is not None
        and estimate.has_pointing()
        and estimate.estimate_time is not None
        and np.isfinite(imu.timestamp)
        and imu.timestamp >= estimate.estimate_time
        and imu.timestamp > (estimate.imu_observed_time or 0.0)
    ):
        estimate.imu_observed_time = imu.timestamp

    # The BNO055's IMUPLUS heading slowly wanders even while the telescope is
    # stationary. Measuring only from the persistent plate-solve anchor makes
    # that drift eventually cross the angular deadband and look like a real
    # move. The IMU process already applies a per-sample hysteresis detector;
    # require that signal before changing the plate-anchored coordinate.
    # During a real move predict() still uses the *latest successful solve* as
    # its fixed origin, so failed solves never accumulate incremental error.
    if not imu.moving:
        return False

    q_x2imu = imu.quat
    assert isinstance(
        q_x2imu, quaternion.quaternion
    ), "Expecting quaternion.quaternion type"

    angle_moved = qt.get_quat_angular_diff(estimate.imu_anchor, q_x2imu)
    if angle_moved <= IMU_MOVED_ANG_THRESHOLD:
        return False

    logger.debug(
        "Track using IMU: angle moved since anchor = %.4f deg (> threshold %.4f deg)",
        np.rad2deg(angle_moved),
        np.rad2deg(IMU_MOVED_ANG_THRESHOLD),
    )

    predicted = idr.predict(q_x2imu)
    if predicted is None:
        return False
    camera_radecroll, aligned_radecroll = predicted

    # predict() returned non-None RaDecRoll, so these are valid pointings.
    estimate.pointing.aligned.estimate = Pointing.from_radecroll(aligned_radecroll)
    estimate.pointing.camera.estimate = Pointing.from_radecroll(camera_radecroll)

    estimate.estimate_time = imu.timestamp
    estimate.solve_source = SolveSource.IMU
    return True


def _get_constellation(ra_deg, dec_deg) -> str:
    if ra_deg is None or dec_deg is None:
        return ""
    return calc_utils.sf_utils.radec_to_constellation(ra_deg, dec_deg)


def _get_alt_az(ra_deg, dec_deg, location, dt) -> tuple[float | None, float | None]:
    if ra_deg is None or dec_deg is None or location is None or dt is None:
        return None, None
    calc_utils.sf_utils.set_location(location.lat, location.lon, location.altitude)
    return calc_utils.sf_utils.radec_to_altaz(ra_deg, dec_deg, dt)


def _drain_queue(q):
    """Discard all pending items from a queue."""
    try:
        while True:
            q.get(block=False)
    except queue.Empty:
        pass
