"""Exercise MFDS warm-up and transfer with the production temporal filter."""

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from PiFinder import sep_shadow
from PiFinder.solver_recovery import FailureRecovery, verified_recovery
from PiFinder.solver_scheduling import SolverSchedulingPolicy
from PiFinder.solver import _read_matching_solver_inputs

pytestmark = pytest.mark.unit


@pytest.fixture
def rig(monkeypatch):
    runner = sep_shadow.SepShadowRunner(False, True, 4, 0, 128)
    recovery = FailureRecovery()
    seen = []

    def detect(frame, **opts):
        seen.append(opts["context_frame"])
        return SimpleNamespace()

    monkeypatch.setattr(sep_shadow, "detect_primary_stars", detect)

    def fail(n, field=1, stamp=None, **metadata):
        frame = np.full((128, 128), 100 + n, np.uint16)
        return recovery.failed(
            runner,
            frame,
            dict(exposure_end=stamp or n, frame_id=n, **metadata),
            field,
            "fixed",
        )

    yield recovery, runner, fail, seen
    recovery.reset()
    runner.close_preprocessor()


def test_warm_two_backups_then_detect_on_current_raw_only(rig):
    recovery, runner, fail, seen = rig
    for n in (1, 2):
        assert not fail(n)
        assert recovery.worker.drain(5)
    assert not seen
    assert fail(3)
    assert runner.preprocess_status()["frame_count"] == 2
    raw = recovery.frames[-1][-1]
    result = runner.preprocess_frame(
        raw, fingerprint=1, frame_id=3, exposure_end=3, field_mode="fixed"
    )
    assert result.exposure_times == (1.0, 2.0, 3.0)
    assert result.frame_id == 3
    assert len(seen) == 1 and seen[0] is raw
    recovery.finish(True)
    assert not recovery.frames
    assert runner.preprocess_status()["frame_count"] == 0


@pytest.mark.parametrize("published", [False, True])
def test_intermittent_raw_does_not_discard_preparation(rig, published):
    recovery, runner, fail, seen = rig
    for n in (1, 3):
        assert not fail(n)
        assert recovery.worker.drain(5)
        recovery.finish(published, raw_solved=True, confirming=not published)
    assert fail(5)
    raw = recovery.frames[-1][-1]
    result = runner.preprocess_frame(
        raw, fingerprint=1, frame_id=5, exposure_end=5, field_mode="fixed"
    )
    assert result.exposure_times == (1.0, 3.0, 5.0)
    assert result.frame_id == 5 and len(seen) == 1 and seen[0] is raw
    recovery.finish(True)
    assert not recovery.frames


def test_two_accepted_raws_retire_pending_stack(rig):
    recovery, _, fail, _ = rig
    assert not fail(1)
    recovery.finish(True, raw_solved=True)
    assert recovery.worker is not None
    recovery.finish(True, raw_solved=True)
    assert recovery.worker is None and not recovery.frames
    assert recovery.retired.wait(5)


def test_pending_backup_does_not_wait_or_cross_epochs(rig, monkeypatch):
    recovery, runner, fail, seen = rig
    started, release = threading.Event(), threading.Event()
    original = sep_shadow.SepShadowRunner.preprocess_frame

    def held(self, *args, **kwargs):
        started.set()
        assert release.wait(4)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(sep_shadow.SepShadowRunner, "preprocess_frame", held)
    try:
        assert not fail(1)
        assert started.wait(2)
        for n in range(2, 9):
            assert not fail(n)
        assert len(recovery.frames) == 5
        assert not fail(9, field=2)
        assert recovery.failures == 0
        assert recovery.state == "retiring"
        recovery.finish(True)
    finally:
        release.set()
    assert recovery.worker is None
    assert not seen and not recovery.frames
    assert runner.preprocess_status()["frame_count"] == 0


def test_bad_duplicate_old_and_synthetic_frames_cannot_warm(rig):
    recovery, _, fail, _ = rig
    assert not fail(1)
    assert not fail(1)
    assert not fail(2, stamp=0.5)
    assert recovery.failures == 1
    assert not fail(20)
    if recovery.worker is None:
        assert recovery.retired.wait(4)
        assert not fail(20)
    assert recovery.failures == 1
    assert not fail(21, synthetic=True)
    assert recovery.failures == 0


def test_recovery_backoff_never_holds_mount_or_confirmation(rig):
    recovery, _, fail, _ = rig
    for n in (1, 2):
        assert not fail(n)
        assert recovery.worker.drain(5)
    for n in (3, 4, 5):
        assert fail(n)
    recovery.finish(False, confirming=True)
    assert recovery.retry_at == 0
    recovery.finish(False)
    assert not fail(6)
    assert recovery.defer_retry(1.2, 1, {}, False)
    assert not recovery.defer_retry(1.2, 1, {"guide": "tracking"}, False)
    assert not recovery.defer_retry(1.2, 1, {"motion": "slew"}, False)
    assert not recovery.defer_retry(1.2, 1, {}, True)
    assert not recovery.defer_retry(2, 1, {}, False)
    assert recovery.state == "backoff"
    recovery.finish(True)
    assert recovery.retry_at == 0


def test_recovery_requires_latest_independent_raw():
    now = time.time()

    def solution(method, stamp):
        return {"_epoch": {"method": method, "last_end": stamp}}

    assert verified_recovery(solution("latest_raw", now), now)
    assert not verified_recovery(solution("latest_raw", now - 1), now)
    assert not verified_recovery(solution("latest_raw", now - 20), now - 20)
    for method in ("fixed_mean", "unadjusted"):
        assert not verified_recovery(solution(method, now), now)
    assert not verified_recovery({}, now)


def test_healthy_raw_skips_temporal_and_roi_has_bounded_refresh():
    r = FailureRecovery()
    p = SolverSchedulingPolicy()
    assert p.recovery_step(r.state, False) == "raw"
    assert p.reason == "healthy_raw"
    assert p.recovery_step("preparing", False) == "raw"
    assert p.recovery_step("recovering", True) == "sync"
    assert r.reference_due(0)
    assert not r.reference_due(7.9)
    assert r.reference_due(8)


def test_skipped_frame_never_materializes_raw(monkeypatch):
    from PiFinder import raw_frame_transport

    ref = {"frame_id": 42, "frame_ref": {"sequence": 9}}
    state = SimpleNamespace(
        solver_frame_reference=lambda newer: dict(
            metadata={"frame_id": 42, "exposure_end": 2}, image=object(), raw=ref
        )
    )
    monkeypatch.setattr(
        raw_frame_transport, "read_frame", lambda r: pytest.fail("copied")
    )
    assert _read_matching_solver_inputs(state, newer_than=1, defer_raw=True)[1] is ref
    ref["frame_id"] = 41
    assert _read_matching_solver_inputs(state, newer_than=1, defer_raw=True)[1] is None


def test_unknown_mount_never_stacks_during_startup(rig):
    recovery, runner, _, _ = rig
    assert not recovery.failed(
        runner,
        np.ones((32, 32), np.uint16),
        dict(frame_id=1, exposure_end=1),
        1,
        "unknown",
    )
    assert recovery.state == "single_frame"
    assert not recovery.frames and recovery.worker is None


@pytest.mark.parametrize("override", [None, "800"])
def test_sensor_timeout_follows_camera_and_respects_override(monkeypatch, override):
    import os

    monkeypatch.setattr(os, "environ", dict(os.environ))
    os.environ.pop("MF_DETECT_TIMEOUT_MS", None)
    if override is not None:
        os.environ["MF_DETECT_TIMEOUT_MS"] = override
    policy = sep_shadow.DetectorTimeout()
    for sensor, default in (
        ("imx296", 500),
        ("imx678_color", 2000),
        ("imx678", 2000),
        ("imx462", 500),
        ("imx462_color", 500),
    ):
        policy.apply(sensor)
        expected = override or str(default)
        assert os.environ["MF_DETECT_TIMEOUT_MS"] == expected
        assert policy.milliseconds == int(expected)
