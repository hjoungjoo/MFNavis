"""GOTO display motion must not depend on the IMU wake threshold."""

import datetime
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
import quaternion

from PiFinder import calc_utils
from PiFinder.display_pointing import DisplayPointing
from PiFinder.pointing_coordinate_service import PointingCoordinateService
from PiFinder.pointing_model import quaternion_transforms as qt
from PiFinder.pointing_model.imu_dead_reckoning import ImuDeadReckoning
from PiFinder.types.positioning import (
    ImuSample,
    Pointing,
    PointingAxis,
    PointingEstimate,
    PointingMatrix,
    SolveSource,
)

pytestmark = pytest.mark.unit
NOW = 1000.0


@pytest.fixture
def scene(monkeypatch):
    monkeypatch.setattr("time.time", lambda: NOW)
    camera = Pointing(RA=120, Dec=20, Roll=30)
    aligned = Pointing(RA=120.2, Dec=20.1, Roll=30)
    solution = PointingEstimate(
        pointing=PointingMatrix(
            camera=PointingAxis(solve=camera, estimate=camera),
            aligned=PointingAxis(solve=aligned, estimate=aligned),
        ),
        imu_anchor=quaternion.quaternion(1, 0, 0, 0),
        estimate_time=NOW - 10,
        last_solve_success=NOW - 10,
        solve_source=SolveSource.CAMERA,
    )
    location = SimpleNamespace(lock=True, lat=37.5, lon=127.0, altitude=30.0)
    state = SimpleNamespace(
        solution=lambda: solution,
        location=lambda: location,
        datetime=lambda: datetime.datetime(2026, 9, 17, tzinfo=datetime.timezone.utc),
    )
    return solution, state, {"updated": NOW, "mount_motion_active": True}


def sample_at_ra(solution, ra, timestamp=NOW):
    """An IMU orientation for a camera at a known RA with unchanged Dec/roll."""
    camera = solution.pointing.camera.solve
    q_start = qt.radec2q_eq(*np.deg2rad([camera.RA, camera.Dec, camera.Roll]))
    q_end = qt.radec2q_eq(*np.deg2rad([ra, camera.Dec, camera.Roll]))
    body = ImuDeadReckoning._q_imu2cam("right")
    q = body * q_start.conj() * q_end * body.conj()
    return ImuSample(q, timestamp, status=3, moving=False)


def test_slow_goto_continues_display_without_changing_control_solution(scene):
    solution, _, status = scene
    display = DisplayPointing()
    for ra, timestamp in [(121, NOW - 0.2), (121.001, NOW - 0.1), (121.002, NOW)]:
        result = display.solution(
            solution, sample_at_ra(solution, ra, timestamp), "right", status
        )
        assert result.pointing.camera.estimate.RA == pytest.approx(ra)
        assert result.pointing.aligned.estimate.RA == pytest.approx(ra + 0.2)
        assert result.estimate_time == timestamp
        assert result.pointing.camera.solve is solution.pointing.camera.solve
        assert result.pointing.aligned.solve is solution.pointing.aligned.solve
    assert solution.pointing.camera.estimate.RA == 120
    assert solution.pointing.aligned.estimate.RA == 120.2
    assert solution.solve_source == SolveSource.CAMERA
    assert solution.estimate_time == NOW - 10


def test_stop_and_failed_solve_hold_display_until_new_solve(scene):
    solution, _, status = scene
    display = DisplayPointing()
    moving = display.solution(
        solution, sample_at_ra(solution, 122, NOW - 0.1), "right", status
    )
    failed = replace(solution, solve_source=SolveSource.CAMERA_FAILED)
    stopped = display.solution(failed, sample_at_ra(solution, 123), "right", {})
    assert stopped.pointing.aligned.estimate == moving.pointing.aligned.estimate
    assert stopped.estimate_time == NOW - 0.1
    fresh = replace(solution, last_solve_success=NOW, estimate_time=NOW)
    assert display.solution(fresh, sample_at_ra(solution, 123), "right", {}) is fresh


@pytest.mark.parametrize(
    "status",
    [
        {},
        {"updated": NOW - 6, "mount_motion_active": True},
        {"updated": float("nan"), "mount_motion_active": True},
        {"updated": NOW, "mount_motion_active": False},
    ],
)
def test_stationary_or_stale_status_does_not_start_prediction(scene, status):
    solution, _, _ = scene
    assert (
        DisplayPointing().solution(
            solution, sample_at_ra(solution, 122), "right", status
        )
        is solution
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"timestamp": NOW - 2},
        {"sensor_healthy": False},
        {"status": 0},
        {"quat": quaternion.quaternion(float("nan"), 0, 0, 0)},
    ],
)
def test_invalid_imu_cannot_advance_display(scene, changes):
    solution, _, status = scene
    imu = replace(sample_at_ra(solution, 122), **changes)
    assert DisplayPointing().solution(solution, imu, "right", status) is solution


def test_missing_anchor_and_reset_discard_display_prediction(scene):
    solution, _, status = scene
    display = DisplayPointing()
    imu = sample_at_ra(solution, 122)
    display.solution(solution, imu, "right", status)
    no_anchor = replace(solution, imu_anchor=None)
    assert display.solution(no_anchor, imu, "right", status) is no_anchor
    assert display.solution(solution, imu, "right", {}) is solution
    display.solution(solution, imu, "right", status)
    display.reset()
    assert display.solution(solution, imu, "right", {}) is solution


@pytest.mark.parametrize("mount_type", ["EQ", "Alt/Az"])
def test_push_and_skysafari_follow_same_slow_motion(scene, mount_type):
    from PiFinder.ui.object_details import UIObjectDetails

    solution, state, status = scene
    options = {
        "mount_control": True,
        "mount_type": mount_type,
        "screen_direction": "right",
    }
    config = SimpleNamespace(
        get_option=lambda key, default=None: options.get(key, default)
    )
    view = SimpleNamespace(
        shared_state=state,
        screen_direction="right",
        config_object=config,
        _push_mount_status=status,
    )
    service = PointingCoordinateService()
    target = SimpleNamespace(ra=123.2, dec=20.1)
    displayed_coordinates = []
    for ra, timestamp in [(121, NOW - 0.1), (122, NOW)]:
        imu = sample_at_ra(solution, ra, timestamp)
        state.imu = lambda: imu
        lcd = UIObjectDetails._push_display_solution(view)
        sky = service.current_state(
            state,
            state.datetime(),
            config_get=config.get_option,
            mount_status_provider=lambda: status,
        )
        displayed_coordinates.append(sky.display.radec())
        assert sky.display.radec() == pytest.approx((ra + 0.2, 20.1))
        assert sky.display.timestamp == timestamp
        assert sky.display.metadata["display_prediction"]
        assert sky.radec() == pytest.approx((120.2, 20.1))
        assert calc_utils.aim_degrees(
            state, mount_type, "right", target, solution=lcd
        ) == pytest.approx(
            calc_utils.pointing_axis_errors(
                *sky.display.radec(),
                target.ra,
                target.dec,
                mount_type,
                state.location(),
                state.datetime(),
            )
        )
    assert displayed_coordinates[0] != displayed_coordinates[1]
    assert UIObjectDetails._current_pointing_radec(view) == (120.2, 20.1)
    assert state.solution() is solution


def test_push_holds_slow_slew_preview_while_stationary_imu_is_observed(
    scene, monkeypatch
):
    from PiFinder.pos_server import _sample_status_payload
    from PiFinder.ui.object_details import UIObjectDetails

    solution, state, status = scene
    solution.alignment_projection = {"target_pixel": [256, 256]}
    state.imu = lambda: sample_at_ra(solution, 122)
    state.target_pixel = lambda: (256, 256)
    service = PointingCoordinateService()
    view = UIObjectDetails.__new__(UIObjectDetails)
    view.config_object = SimpleNamespace(
        get_option=lambda key, default=None: True if key == "mount_control" else default
    )
    view.shared_state = state

    def snapshot():
        coord = service.current_state(
            state,
            state.datetime(),
            config_get=view.config_object.get_option,
            mount_status_provider=lambda: status,
        )
        return {
            "solved": _sample_status_payload(coord.solved),
            "display": _sample_status_payload(coord.display),
        }

    snapshot()
    status.clear()
    monkeypatch.setattr(time, "time", lambda: NOW + 10)
    solution.imu_observed_time = NOW + 9
    view._push_pointing_status = snapshot()
    source, ra, dec = view._push_guidance_coordinates()
    assert source == "I"
    assert (ra, dec) == pytest.approx((122.2, 20.1))
    assert view._push_pointing_status["display"]["timestamp"] == NOW
    assert view._push_pointing_status["solved"]["ra"] == pytest.approx(120.2)
    state.target_pixel = lambda: (100, 100)
    assert view._push_guidance_coordinates() is None


def test_skysafari_protocol_uses_display_but_guide_status_keeps_control(
    scene, monkeypatch, tmp_path
):
    from PiFinder import pos_server

    solution, state, status = scene
    state.imu = lambda: sample_at_ra(solution, 122)
    service = PointingCoordinateService()
    coordinate = service.update_state(
        state,
        state.datetime(),
        config_get=lambda key, default=None: True
        if key == "mount_control"
        else default,
        mount_status_provider=lambda: status,
    )
    monkeypatch.setattr(pos_server, "_coordinate_service", service)
    monkeypatch.setattr(pos_server, "is_stellarium", False)
    expected = pos_server.catalog_to_equinox_of_date(122.2, 20.1, state.datetime())
    assert pos_server._current_pointing(state) == pytest.approx(expected)
    monkeypatch.setattr(pos_server, "is_stellarium", True)
    assert pos_server._current_pointing(state) == pytest.approx((122.2, 20.1))

    path = tmp_path / "pointing_coordinate_status.json"
    monkeypatch.setattr(pos_server, "_POINTING_STATUS_FILE", path)
    monkeypatch.setattr(pos_server.utils, "create_path", lambda *_args: None)
    pos_server._write_pointing_status(coordinate)
    payload = json.loads(path.read_text())
    assert payload["current"]["ra"] == pytest.approx(120.2)
    assert payload["solved"]["ra"] == pytest.approx(120.2)
    assert payload["display"]["ra"] == pytest.approx(122.2)


def _slew_status(**overrides):
    return {
        "updated": NOW,
        "state": "slewing",
        "position_received_monotonic": time.monotonic(),
        "connection_established": True,
        "mount_connected": True,
        "mount_motion_active": True,
        "mount_motion_type": "goto",
        "goto_motion_active": True,
        "coordinate_sync": {
            "active": True,
            "origin": "pifinder_goto",
            "ra": 120.2,
            "dec": 20.1,
        },
        "ra": 122.2,
        "dec": 21.0,
        "target_ra": 168.8,
        "target_dec": 43.4,
        **overrides,
    }


def _publish_slew(scene, status, imu_ra=118, stamp=NOW):
    from PiFinder import pos_server

    solution, state, _ = scene
    state.imu = lambda: sample_at_ra(solution, imu_ra, stamp)
    service = pos_server._coordinate_service
    return service.update_state(
        state,
        state.datetime(),
        config_get=lambda key, default=None: True
        if key == "mount_control"
        else default,
        mount_status_provider=lambda: status,
    )


@pytest.fixture
def sky(monkeypatch):
    from PiFinder import pos_server

    monkeypatch.setattr("time.time", lambda: NOW)
    monkeypatch.setattr(pos_server, "_coordinate_service", PointingCoordinateService())
    monkeypatch.setattr(pos_server, "is_stellarium", False)
    return pos_server


@pytest.mark.parametrize("origin", ["pifinder_goto", "tracking_recovery"])
def test_skysafari_goto_tracks_mount_when_imu_runs_backwards(
    scene, sky, monkeypatch, origin
):
    _, state, _ = scene
    for i in range(1, 4):
        ra, dec = 120.2 + i * 2, 20.1 + i
        status = _slew_status(ra=ra, dec=dec)
        status["coordinate_sync"]["origin"] = origin
        coord = _publish_slew(scene, status, 120 - i * 2, NOW - 0.3 + i * 0.1)
        assert coord.display.ra_deg < 120
        assert coord.radec() == pytest.approx((120.2, 20.1))
        expected = sky.catalog_to_equinox_of_date(ra, dec, state.datetime())
        assert sky.get_telescope_ra(state, ":GR#") == sky._format_ra_degrees(
            expected[0]
        )
        assert sky.get_telescope_dec(state, ":GD#") == sky._format_dec_degrees(
            expected[1]
        )
    monkeypatch.setattr(sky, "is_stellarium", True)
    assert sky._current_pointing(state) == pytest.approx(coord.display.radec())


def test_skysafari_native_goto_preserves_mount_epoch_and_ra_wrap(scene, sky):
    _, state, _ = scene
    for ra in (359.9, 0.1):
        status = _slew_status(
            ra=ra,
            dec=-22.5,
            coordinate_sync={"active": True, "origin": "skysafari_align"},
        )
        _publish_slew(scene, status)
        assert sky._current_pointing(state) == pytest.approx((ra, -22.5))


@pytest.mark.parametrize(
    "overrides",
    [
        {"updated": NOW - 6},
        {"updated": NOW + 1},
        {
            "state": "connected",
            "mount_motion_active": False,
            "mount_motion_type": None,
            "goto_motion_active": False,
            "goto_completed_wall": NOW - 6,
        },
        {
            "state": "guide_correction",
            "mount_motion_type": "guide_correction",
            "goto_motion_active": False,
            "goto_completed_wall": NOW - 1,
        },
        {"mount_connected": False},
        {"connection_established": False},
        {"position_received_monotonic": None},
        {"position_received_monotonic": time.monotonic() - 60},
        {"coordinate_sync": None},
        {"ra": None, "dec": None},
        {"dec": 91},
        {"park_state": "Parked"},
        {"state": "disconnected"},
        {
            "goto_motion_active": False,
            "mount_motion_type": "manual",
            "state": "connected",
        },
    ],
)
def test_skysafari_goto_requires_live_aligned_readback(scene, sky, overrides):
    _, state, _ = scene
    coord = _publish_slew(scene, _slew_status(**overrides))
    normal = coord.display or coord.current
    expected = sky.catalog_to_equinox_of_date(*normal.radec(), state.datetime())
    assert sky._current_pointing(state) == pytest.approx(expected)


def test_skysafari_holds_readback_only_until_post_goto_solve(scene, sky):
    solution, state, _ = scene
    _publish_slew(scene, _slew_status())
    stopped = _slew_status(
        state="connected",
        mount_motion_active=False,
        mount_motion_type=None,
        goto_motion_active=False,
        goto_completed_wall=NOW - 1,
    )
    _publish_slew(scene, stopped)
    assert sky._current_pointing(state) == pytest.approx(
        sky.catalog_to_equinox_of_date(122.2, 21, state.datetime())
    )
    state.solution = lambda: replace(
        solution, last_solve_success=NOW, estimate_time=NOW
    )
    _publish_slew(scene, stopped)
    assert sky._current_pointing(state) == pytest.approx(
        sky.catalog_to_equinox_of_date(120.2, 20.1, state.datetime())
    )


def test_distance_bars_do_not_drop_during_position_callback(sky, monkeypatch):
    status = _slew_status(state="connected")
    monkeypatch.setattr(sky, "_mount_control_status", lambda: status)
    monkeypatch.setattr(sky, "_skysafari_slew_started_at", 0)
    monkeypatch.setattr(sky, "_skysafari_saw_mount_slew", False)
    assert sky.get_distance_bars(None, ":D#") == "\x7f"
    status["updated"] = NOW - 6
    assert sky.get_distance_bars(None, ":D#") == ""
