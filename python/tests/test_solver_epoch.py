"""Temporal star coordinates on a fixed tripod and a tracking mount."""

import math
from types import SimpleNamespace

import numpy as np
import pytest
import quaternion

from PiFinder.alignment_projection import target_pixel_pointing
from PiFinder.sep_shadow import SepShadowRunner
from PiFinder.solve_acceptance import (
    SIDEREAL_RATE_DEG_PER_SECOND as RATE,
    SolveContinuityGate,
)
from PiFinder.solver_epoch import anchor_solution
from PiFinder.solver_roi import FieldTracker
from PiFinder.solver_scheduling import SolverSchedulingPolicy
from PiFinder.solver_frame_map import map_frame_pixel_to_target
from PiFinder.solver_motion import field_mode, SolverMotionGate
from PiFinder.types.positioning import ImuSample

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "status,enabled,expected",
    [
        ({}, False, "fixed"),
        ({}, True, "unknown"),
        ({"connection_health": "usb_absent"}, True, "fixed"),
        ({"connection_established": True, "tracking_enabled": False}, True, "fixed"),
        ({"connection_established": True, "tracking_enabled": True}, True, "tracking"),
        ({"connection_established": True, "tracking_enabled": None}, True, "unknown"),
        ({"connection_established": True, "tracking_enabled": "off"}, True, "unknown"),
        ({"connection_established": False, "tracking_enabled": True}, True, "unknown"),
        (
            {
                "updated": 91.0,
                "connection_established": True,
                "tracking_enabled": False,
            },
            True,
            "unknown",
        ),
        (
            {
                "updated": 105.0,
                "connection_established": True,
                "tracking_enabled": True,
            },
            True,
            "unknown",
        ),
    ],
)
def test_field_mode(status, enabled, expected):
    assert (
        field_mode({"updated": 99.0, **status}, now=100, mount_control=enabled)
        == expected
    )


def sample(angle, stamp):
    return dict(
        exposure_end=stamp,
        imu=ImuSample(
            quat=quaternion.from_rotation_vector([0, 0, math.radians(angle)]),
            timestamp=stamp,
            status=3,
        ),
    )


def test_imu_noise_older_than_stack_does_not_reset_it():
    gate = SolverMotionGate()
    for i in range(30):
        assert not gate.evaluate(sample(i * 0.012, 100 + i * 6), mount_moving=False)
    assert gate.evaluate(sample(1, 300), mount_moving=False)


def test_tracking_permits_motor_rotation_but_never_slew_or_exposure_smear():
    gate = SolverMotionGate()
    for i in range(12):
        assert not gate.evaluate(
            sample(RATE * i * 8, 100 + i * 8), mount_moving=False, tracking=True
        )
    assert gate.evaluate(sample(2, 196), mount_moving=False, tracking=True)
    assert gate.evaluate(sample(2, 197), mount_moving=True, tracking=True)
    assert gate.evaluate(
        {**sample(2, 198), "imu_delta": 0.15}, mount_moving=False, tracking=True
    )


def test_real_accumulator_includes_warm_up_and_drops_previous_mode_and_gaps():
    runner = SepShadowRunner(
        False,
        True,
        4.0,
        0,
        128,
        saturation_level=4095,
        preprocess_accelerator="cpu",
        preprocess_reduction="numpy",
    )
    raw = np.full((128, 128), 300, np.uint16)
    try:
        for i, (stamp, mode, expected) in enumerate(
            [
                (101, "fixed", 1),
                (104, "fixed", 2),
                (111, "tracking", 1),
                (118, "tracking", 2),
                (140, "tracking", 1),
                (139, "tracking", 1),
                (144, "fixed", 1),
            ]
        ):
            runner.preprocess_frame(
                raw, frame_id=i, fingerprint="same", exposure_end=stamp, field_mode=mode
            )
            assert runner.preprocess_status()["frame_count"] == expected
            assert len(runner._exposure_times) == expected
        runner.reset_preprocessor()
        assert not runner._exposure_times
    finally:
        runner.close_preprocessor()


def plate_and_frame(mode, *, shift=0):
    h, w = 320, 400
    fov = 10.0
    target = (256.0, 256.0)
    solution = dict(RA=359.99, Dec=0.0, Roll=0.0, FOV=fov, _alignment_frame=(h, w, h))
    plate = dict(solution, frame=solution["_alignment_frame"])
    positions = np.array([(y, x) for y in (70, 160, 250) for x in (60, 160, 240, 340)])
    raw = np.full((w, h), 200, np.uint16)
    stars = []
    for y, x in positions:
        # A 90 degree solver rotation and a known shift on the latest RAW.
        raw[x + shift, h - 1 - y] = 3500
        pixel = map_frame_pixel_to_target((y, x), (h, w), h)
        stars.append((*target_pixel_pointing(plate, pixel), 2.0))
    solution.update(matched_centroids=positions, matched_stars=stars)
    solution["RA_target"], solution["Dec_target"] = target_pixel_pointing(plate, target)
    run = SimpleNamespace(
        context_frame=raw, exposure_times=(100, 103, 109, 115, 120), field_mode=mode
    )
    return solution, run, target


@pytest.mark.parametrize("mode", ["fixed", "tracking", "unknown"])
@pytest.mark.parametrize("shift", [-2, 0, 2])
def test_latest_raw_stars_override_time_prediction(mode, shift):
    sol, run, pixel = plate_and_frame(mode, shift=shift)
    out = anchor_solution(sol, run, 90, None, pixel)
    assert out["_epoch"]["method"] == "latest_raw"
    assert out["_epoch"]["stars"] == 12
    assert out["_epoch"]["mean_age_s"] == pytest.approx(10.6)
    delta = (out["RA"] - sol["RA"] + 180) % 360 - 180
    assert delta == pytest.approx(shift * 10 / 400, abs=0.001)
    assert out["Dec"] == pytest.approx(0, abs=0.001)
    assert (out["RA_target"], out["Dec_target"]) == pytest.approx(
        target_pixel_pointing(dict(out, frame=sol["_alignment_frame"]), pixel)
    )
    assert sol["RA"] == 359.99


@pytest.mark.parametrize("mode", ["fixed", "tracking", "unknown"])
def test_low_signal_never_adds_sidereal_drift_during_tracking(mode):
    sol, run, pixel = plate_and_frame(mode)
    run.context_frame.fill(100)
    out = anchor_solution(sol, run, 90, None, pixel)
    if mode == "fixed":
        assert out["_epoch"]["method"] == "fixed_mean"
        assert out["RA"] == pytest.approx((sol["RA"] + 10.6 * RATE) % 360)
    else:
        assert out["RA"] == sol["RA"]
        assert out["RA_target"] == sol["RA_target"]
        assert out["_epoch"]["method"] == "unadjusted"


@pytest.mark.parametrize("mode,rate", [("fixed", RATE), ("tracking", 0.0)])
def test_confirmation_checks_predicted_sky_direction_across_ra_wrap(mode, rate):
    gate = SolveContinuityGate()

    def attempt(t, error):
        return gate.evaluate(
            {"RA": (359.99 + t * rate + error / 3600) % 360, "Dec": 0},
            "preprocessed_sep_center",
            100 + t,
            stationary=True,
            prefer_preprocessed=True,
            field_mode=mode,
        )

    assert not attempt(0, 0).accepted
    assert attempt(7, 0).accepted
    assert not attempt(26, 164).accepted
    assert not attempt(26, 164).accepted
    assert attempt(33, 0).reason == "near_trusted"
    assert not attempt(40, 150).accepted
    assert attempt(47, 154).reason == "confirmed_stationary_change"


def test_mode_key_catches_a_completed_move_or_tracking_change(monkeypatch):
    from PiFinder import solver

    monkeypatch.setattr(solver.time, "time", lambda: 100)
    status = dict(connection_established=True, tracking_enabled=False, updated=99.0)
    key = solver._field_key(status, True)
    for changed in [
        dict(tracking_enabled=True),
        dict(connection_epoch=2),
        dict(goto_completed_wall=99),
        dict(last_user_motion_started_wall=98),
    ]:
        assert solver._field_key({**status, **changed}, True) != key
    assert solver._field_key({**status, "updated": 90}, False)[0] == "unknown"


def test_known_mode_holds_a_single_seventy_arcsecond_outlier():
    gate = SolveContinuityGate()
    for t, offset, expected in [
        (0, 0, False),
        (7, 0, True),
        (14, 70, False),
        (21, 1, True),
    ]:
        assert (
            gate.evaluate(
                {"RA": offset / 3600, "Dec": 0},
                "preprocessed_sep_full",
                100 + t,
                stationary=True,
                prefer_preprocessed=True,
                field_mode="tracking",
            ).accepted
            == expected
        )


GEOMETRY = dict(rotation_deg=90, distortion_coefficients=None)


def locked(mode="tracking"):
    sol, run, pixel = plate_and_frame(mode)
    sol.update(matched_catID=list(range(12)), Prob=1e-8)
    tracker = FieldTracker()
    tracker.seed(anchor_solution(sol, run, 90, None, pixel), 120)
    assert tracker.plate is not None
    return tracker, run.context_frame, pixel


@pytest.mark.parametrize("mode,shift", [("fixed", 1), ("tracking", 0)])
def test_tracking_uses_current_raw_and_discards_missing_ids(mode, shift):
    tracker, raw, target = locked(mode)
    raw[:80, :200] = 200
    out = tracker.measure(np.roll(raw, shift, axis=0), 126, mode, target, GEOMETRY)
    assert out["_epoch"]["last_end"] == 126 and "Prob" not in out
    assert out["Matches"] == 10 == len(out["matched_catID"])
    assert out["RA"] == pytest.approx((359.99 + shift * 10 / 400) % 360, abs=0.001)
    assert tracker.stamp == 120
    tracker.commit(out, 126)
    assert tracker.stamp == 126
    assert len(tracker.plate["matched_stars"]) == 12


@pytest.mark.parametrize(
    "mode,stamp,shift,obscured",
    [
        ("unknown", 121, 0, 0),
        ("fixed", 121, 0, 0),
        ("tracking", 120, 0, 0),
        ("tracking", 133, 0, 0),
        ("tracking", 121, 2, 0),
        ("tracking", 121, 0, 200),
        ("tracking", 121, 0, 400),
    ],
)
def test_no_roi_publication_after_loss(mode, stamp, shift, obscured):
    tracker, raw, target = locked()
    raw[:obscured] = 200
    assert (
        tracker.measure(np.roll(raw, shift, axis=0), stamp, mode, target, GEOMETRY)
        is None
    )
    assert tracker.plate is None
    schedule = SolverSchedulingPolicy()
    assert schedule.choose(raw_solved=False, roi_solved=True) == "async"
    assert schedule.choose(raw_solved=False) == "sync"


def test_roi_reference_expires_even_if_all_fits_succeed():
    tracker, raw, target = locked()
    for t in (130, 140, 150):
        out = tracker.measure(raw, t, "tracking", target, GEOMETRY)
        tracker.commit(out, t)
    assert tracker.measure(raw, 151, "tracking", target, GEOMETRY) is None


def test_background_requires_new_catalog_and_independent_fresh_raw_fit():
    tracker, raw, target = locked()
    candidate = dict(tracker.plate)
    candidate["_epoch"] = dict(candidate["_epoch"], last_end=122)
    candidate["matched_catID"] = list(range(100, 112))
    out = tracker.measure(raw, 125, "tracking", target, GEOMETRY)
    tracker.check_background(
        candidate, 122, 125, out, raw, "tracking", target, GEOMETRY
    )
    assert tracker.reference_time == 120
    tracker.commit(out, 125)
    assert tracker.reference_time == 122 and tracker.stamp == 125
    assert tracker.plate["matched_catID"][0] == 100
    assert tracker.verified_count == 1
    out = tracker.measure(raw, 126, "tracking", target, GEOMETRY)
    tracker.check_background(
        candidate, 122, 126, out, raw, "tracking", target, GEOMETRY
    )
    assert tracker.pending is None
    candidate["_epoch"]["last_end"] = 124
    tracker.check_background(
        candidate, 124, 126, out, raw * 0, "tracking", target, GEOMETRY
    )
    assert tracker.pending is None and tracker.background_failures == 1
    tracker.check_background(
        dict(candidate, RA=40), 124, 126, out, raw, "tracking", target, GEOMETRY
    )
    assert tracker.plate is None and tracker.reason == "background_lost"


def test_sync_and_alignment_override_roi():
    for mode, forced in [("sync", False), ("auto", True)]:
        assert (
            SolverSchedulingPolicy(mode).choose(
                raw_solved=False, roi_solved=True, forced_sync=forced
            )
            == "sync"
        )


def test_mfds_handoff_keeps_timestamps_and_history_on_roi_loss():
    from PiFinder.solver import _make_async_preprocess_worker

    runner = SepShadowRunner(
        False,
        True,
        4.0,
        0,
        128,
        saturation_level=4095,
        preprocess_accelerator="cpu",
        preprocess_reduction="numpy",
    )
    clone = runner.preprocessing_clone()
    raw = np.full((128, 128), 300, np.uint16)
    try:
        runner.preprocess_frame(
            raw, fingerprint="same", exposure_end=100, field_mode="fixed"
        )
        clone.swap_preprocessor(runner)
        with _make_async_preprocess_worker(clone) as worker:
            worker.exchange(
                dict(
                    frame=raw,
                    metadata={"frame_id": 2},
                    timing=dict(exposure_end=105, field_mode="fixed"),
                    fingerprint="same",
                )
            )
            assert worker.drain(timeout=3)
            runner.swap_preprocessor(clone)
        runner.preprocess_frame(
            raw, fingerprint="same", exposure_end=110, field_mode="fixed"
        )
        assert runner._exposure_times == (100, 105, 110)
        assert runner.preprocess_status()["frame_count"] == 3
    finally:
        runner.close_preprocessor()
