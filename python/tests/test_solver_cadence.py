"""Frame-by-frame replay with the same clocks and status keys as the A0 solver."""

from types import SimpleNamespace

import pytest

from PiFinder.solver_cadence import SolverCadence

pytestmark = pytest.mark.unit


def observation(t, matches=20, ra=0.0):
    return SimpleNamespace(
        last_solve_attempt=1000 + t,
        last_solve_success=1000 + t,
        diagnostics=SimpleNamespace(Matches=matches),
        aligned=SimpleNamespace(RA=ra, Dec=0.0),
    )


def tick(p, t, *, guide=None, mount=None, activity=None, priority=False, mode="auto"):
    wall = 1000 + t
    return p.due(
        t,
        wall,
        activity=activity
        or dict(guide="tracking", motion="tracking", reasons=["tracking"]),
        guide=dict(
            updated=wall,
            tracking_guide_state="enabled",
            optical_arrival_confirmed=True,
            tracking_target_ra=0.0,
            tracking_target_dec=0.0,
            tracking_guide_accuracy_arcmin=1.0,
            tracking_guide_error_arcmin=0.25,
        )
        | (guide or {}),
        mount=dict(
            updated=wall,
            connection_established=True,
            tracking_enabled=True,
            connection_epoch=1,
            guide_correction_enabled=bool(
                not activity or activity.get("motion") == "tracking"
            ),
            guide_correction_mode="complete",
            guide_correction_target_ra=0.0,
            guide_correction_target_dec=0.0,
            guide_last_solve_timestamp=p.last_exposure or wall,
            guide_pulse_until_wall=0,
        )
        | (mount or {}),
        priority=priority,
        mode=mode,
    )


def replay(seconds, **kwargs):
    policy = SolverCadence()
    attempts = []
    for frame in range(seconds * 4 + 1):
        t = frame / 4
        if tick(policy, t, **kwargs):
            attempts.append(t)
            policy.observe(observation(t), t, t + 1000)
    return policy, attempts


def test_confirm_30_seconds_before_two_second_interval():
    p, attempts = replay(150)
    assert attempts[:30] == list(range(30))
    assert attempts[30:] == list(range(31, 151, 2))
    assert p.interval == 2 and p.skipped == 511
    assert p.status(150)["stable_s"] == 150


def test_three_seconds_requires_opt_in_and_full_rate_is_reversible():
    p, attempts = replay(130, mode="extended")
    assert attempts[-4:] == [119, 122, 125, 128]
    assert p.interval == 3
    for mode in ("full", "unexpected"):
        assert tick(p, 130, mode=mode)
        assert p.interval == 0 and p.stable_since is None


@pytest.mark.parametrize(
    "change",
    [
        {"activity": dict(guide="slew", motion="", reasons=["tracking"])},
        {"activity": dict(guide="tracking", motion="manual", reasons=["tracking"])},
        {"activity": dict(guide="waiting", motion="", reasons=["waiting"])},
        {"guide": dict(tracking_guide_state="recovering_goto")},
        {"guide": dict(tracking_guide_state="solve_holdover")},
        {"guide": dict(tracking_guide_state="disturbed")},
        {"guide": dict(tracking_target_ra=180.0)},
        {"guide": dict(tracking_guide_error_arcmin=0.51)},
        {"guide": dict(tracking_guide_error_arcmin=float("nan"))},
        {"guide": dict(tracking_guide_accuracy_arcmin=0.3)},
        {"guide": dict(optical_arrival_confirmed=False)},
        {"guide": dict(updated=1000)},
        {"mount": dict(updated=1000)},
        {"mount": dict(guide_correction_mode="pulse")},
        {"mount": dict(guide_pulse_until_wall=1100)},
        {"mount": dict(guide_last_solve_timestamp=1000)},
        {"mount": dict(connection_epoch=2)},
        {"mount": dict(guide_correction_target_dec=0.1)},
        {"mount": dict(tracking_enabled=False)},
        {"mount": dict(guide_correction_enabled=False)},
        {"priority": True},
    ],
)
def test_immediate_reacquisition_on_new_motion_error_or_stale_context(change):
    p, _ = replay(32)
    assert not tick(p, 32.25)
    assert tick(p, 32.5, **change)
    assert p.stable_since is None and p.interval == 0


@pytest.mark.parametrize(
    "sample",
    [
        observation(32, matches=6),
        observation(32, ra=0.02),
        observation(32, ra=float("nan")),
        observation(31),
        observation(1),
        None,
    ],
)
def test_weak_stale_duplicate_or_failed_sample_cancels_wait(sample):
    p, _ = replay(32)
    p.observe(sample, 32, 1032)
    assert tick(p, 32.25)
    assert p.stable_since is None


def test_remote_only_one_second_and_job_override():
    remote = dict(guide="", motion="", reasons=["remote"])
    p, attempts = replay(10, activity=remote)
    assert attempts == list(range(11))
    assert p.interval == 1
    for job in ("capture", "livecam", "local", "telemetry", "tracking"):
        assert tick(p, 10.1, activity=dict(remote, reasons=["remote", job]))
        assert p.interval == 0
    assert tick(p, 10.2, activity=remote)
    assert tick(p, 10.3, activity=remote)  # still waiting for the first accepted frame


def test_screen_and_remote_polls_do_not_change_tracking_deadline():
    p, _ = replay(32)
    for screen in ("on", "dim", "off"):
        state = dict(
            screen=screen,
            guide="tracking",
            motion="tracking",
            reasons=["remote", "tracking"],
        )
        assert not tick(p, 32.5, activity=state)
    assert tick(p, 33.75)
    assert p.interval == 2
    assert tick(p, 41)
    assert p.interval == 0


def test_solver_result_and_real_power_state_use_aligned_target_not_camera_center():
    from PiFinder.power import PowerPolicy
    from PiFinder.solver import _build_successful_solve

    power = PowerPolicy(0)
    power.event("guide", "tracking", 0)
    power.event("motion", "tracking", 0)
    p = SolverCadence()
    for t in range(0, 362):
        activity = power.evaluate(t, "1m", "5m")
        if tick(p, t, activity=activity):
            result = _build_successful_solve(
                solution={
                    "RA": 1.0,
                    "Dec": 0.0,
                    "Roll": 0.0,
                    "RA_target": 0.0,
                    "Dec_target": 0.0,
                    "Matches": 12,
                    "RMSE": 0.1,
                },
                last_image_metadata={},
                last_solve_attempt=1000 + t,
                last_solve_success=1000 + t,
            )
            p.observe(result, t, 1000 + t)
    assert p.interval == 2 and p.status(361)["attempt_gap_s"] == 2
    assert power.screen == "off" and not power.idle
    power.event("goto", True, 361.1)
    assert tick(p, 361.1, activity=power.snapshot(361.1))
    assert p.interval == 0


@pytest.mark.parametrize(
    "extra,interval",
    [
        ({}, 2),
        ({"view": "UIChart"}, 1),
        ({"view": "UIObjectDetails"}, 1),
        ({"reasons": ["livecam"]}, 1),
        ({"guide": "slew", "reasons": ["slew"]}, 0.5),
        ({"guide": "waiting", "reasons": ["waiting"]}, 0.5),
    ],
)
def test_a0_limits_only_healthy_solves(extra, interval):
    activity = dict(guide="", motion="", reasons=["activity"]) | extra
    p, attempts = replay(4, activity=activity)
    assert attempts == [i * interval for i in range(int(4 / interval) + 1)]
    p.reset("failed")
    assert tick(p, 4.1, activity=activity)
    assert tick(p, 4.2, activity=activity)
    p.observe(observation(4.2), 4.2, 1004.2)
    assert not tick(p, 4.3, activity=activity)
    assert tick(p, 4.4, activity=activity, priority=True)
