"""Tracking-guide settle/recovery behavior of the INDI GoTo/Guide service."""

from multiprocessing import Queue

import pytest

import PiFinder.indi_goto_guide_service as iggs
from PiFinder.indi_goto_guide_service import IndiGotoGuideService


pytestmark = pytest.mark.unit


class DummyMountQueue:
    def __init__(self):
        self.commands = []

    def put(self, command):
        self.commands.append(command)


def _make_service(monkeypatch, clock):
    monkeypatch.setattr(iggs.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(iggs.time, "time", lambda: clock[0])
    service = IndiGotoGuideService(Queue(), DummyMountQueue(), None)
    service.config_values = {
        # B4: the tracking guide only runs in mfnavis mode.
        "indi_goto_method": "mfnavis",
        "indi_tracking_guide_enabled": True,
        "indi_tracking_guide_settle_seconds": 4.0,
        "indi_tracking_guide_motion_arcmin": 15.0,
        "indi_tracking_guide_threshold_arcmin": 10.0,
        "indi_tracking_guide_goto_recovery_enabled": True,
        "indi_tracking_guide_goto_threshold_deg": 0.5,
        "indi_tracking_guide_manual_retarget_enabled": False,
    }
    # Disturbed position 2 deg north of the tracking target: well above the
    # 0.5 deg GoTo recovery threshold.
    service.tracking_target_ra = 100.0
    service.tracking_target_dec = 20.0
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {"available": True, "state": "connected"},
    )
    service._pointing = {
        "usable_for_goto": True,
        # A fresh plate solve: the recovery goto's sync anchor requires
        # source=solve / quality=high (solve-anchor gate, 2026-08-03).
        "current": {"ra": 100.0, "dec": 22.0, "source": "solve", "quality": "high"},
        "imu": {"metadata": {"moving": False}},
    }
    monkeypatch.setattr(
        service,
        "_refresh_pointing_status",
        lambda: {
            **service._pointing,
            "current": {"timestamp": clock[0], **service._pointing["current"]},
        },
    )
    monkeypatch.setattr(service, "_write_status", lambda **kwargs: None)
    return service


def _set_imu_moving(service, moving):
    service._pointing["imu"]["metadata"]["moving"] = moving


def test_tracking_hold_disables_prediction(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service._enable_pulse_correction(3.0)
    assert service.mountcontrol_queue.commands[-1]["predictive_tracking"] is False


def test_explicit_stop_forwards_tracking_off_and_cancels_manual_retarget(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.phase = "manual_retarget"
    service.manual_retarget_pending = True
    service.manual_retarget_after_wall = 999.0

    service.handle_command({"type": "stop_movement", "stop_tracking": True})

    assert service.mountcontrol_queue.commands[0] == {
        "type": "stop_movement",
        "stop_tracking": True,
    }
    assert service.tracking_target_ra is None
    assert service.tracking_target_dec is None
    assert service.manual_retarget_pending is False
    assert service.phase == "idle"


def test_runtime_goto_type_changes_without_config_write(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])

    service.handle_command({"type": "set_goto_method", "goto_method": "indi_mount"})

    assert service.runtime_goto_method == "indi_mount"
    assert service.config_values["indi_goto_method"] == "indi_mount"


@pytest.mark.parametrize("method", ["mfnavis", "pifinder"])
def test_mfnavis_runtime_goto_type_accepts_legacy_alias(monkeypatch, method):
    service = _make_service(monkeypatch, [1000.0])
    service.handle_command({"type": "set_goto_method", "goto_method": method})
    assert service.runtime_goto_method == "mfnavis"
    assert service.config_values["indi_goto_method"] == "mfnavis"
    assert service._status_payload()["goto_method"] == "mfnavis"


def test_pulse_align_threshold_is_capped_to_reachable_error(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.config_values["indi_pifinder_goto_near_threshold_deg"] = 1.0
    service.config_values["indi_goto_refine_accuracy_arcmin"] = 6.0

    assert (
        service._pulse_align_threshold_arcmin()
        == iggs.MFNAVIS_PULSE_ALIGN_MAX_ERROR_ARCMIN
    )


def test_refine_accuracy_falls_back_to_one_arcmin(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])

    assert service._final_accuracy_arcmin() == pytest.approx(1.0)


@pytest.mark.parametrize("accuracy", [1.0, 2.0])
def test_tracking_uses_goto_accuracy_even_with_old_threshold(monkeypatch, accuracy):
    service = _make_service(monkeypatch, [1000.0])
    service.config_values["indi_goto_refine_accuracy_arcmin"] = accuracy
    service.config_values["indi_tracking_guide_threshold_arcmin"] = 99.0
    service._pointing["current"].update(dec=20.01)
    service.tracking_motion_ra, service.tracking_motion_dec = 100.0, 20.01
    service.tracking_last_motion_at = 990.0
    service._tick_tracking_guide()
    command = service.mountcontrol_queue.commands[-1]
    assert command["type"] == "toggle_guide_correction"
    assert command["accuracy_arcmin"] == service._final_accuracy_arcmin() == accuracy


@pytest.mark.parametrize("error_arcmin", [2.0, 5.0, 7.0])
def test_tracking_six_arcmin_recovery_threshold(monkeypatch, error_arcmin):
    service = _make_service(monkeypatch, [1000.0])
    service.config_values.update(
        indi_goto_refine_accuracy_arcmin=1.0,
        indi_tracking_guide_goto_threshold_deg=0.1,
    )
    service._pointing["current"]["dec"] = 20.0 + error_arcmin / 60
    service.tracking_motion_ra = 100.0
    service.tracking_motion_dec = service._pointing["current"]["dec"]
    service.tracking_last_motion_at = 990.0
    service._tick_tracking_guide()
    command = service.mountcontrol_queue.commands[-1]
    assert command["type"] == (
        "sync_and_goto" if error_arcmin > 6 else "toggle_guide_correction"
    )


@pytest.mark.parametrize("error_arcmin", [2.0, 5.0, 7.0])
def test_completed_tracking_never_promotes_failed_near_pulses_to_goto(
    monkeypatch, error_arcmin
):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.optical_arrival_confirmed = True
    service.pulse_alignment_unreliable = True
    service.config_values.update(
        indi_goto_refine_accuracy_arcmin=1.0,
        indi_tracking_guide_goto_threshold_deg=0.1,
    )
    service._pointing["current"]["dec"] = 20 + error_arcmin / 60
    service.tracking_motion_ra = 100.0
    service.tracking_motion_dec = service._pointing["current"]["dec"]
    service.tracking_last_motion_at = 990.0
    service._tick_tracking_guide()
    commands = service.mountcontrol_queue.commands
    if error_arcmin > 6:
        assert commands[-1]["type"] == "sync_and_goto"
    else:
        assert commands[-1]["type"] == "toggle_guide_correction"
        assert commands[-1]["goto_manual_approach"]
        assert commands[-1]["reset_convergence"]
        assert not commands[-1]["continue_on_solve_loss"]
        assert service.tracking_guide_state == "recovering_manual"
        assert service.tracking_recovery_state == "manual_approach"
        assert service.pulse_alignment_unreliable


def test_completed_recovery_rechecks_threshold_on_fresh_solve(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.optical_arrival_confirmed = True
    service.pulse_alignment_unreliable = True
    service.config_values.update(
        indi_goto_refine_accuracy_arcmin=1.0,
        indi_tracking_guide_goto_threshold_deg=0.1,
    )
    service.tracking_motion_ra, service.tracking_motion_dec = 100.0, 22.0
    service.tracking_last_motion_at = 990.0
    monkeypatch.setattr(
        service,
        "_pulse_solve_current",
        lambda *args: dict(
            ra=100.0, dec=20 + 5 / 60, timestamp=1000.0, source="solve", quality="high"
        ),
    )
    service._tick_tracking_guide()
    assert service.mountcontrol_queue.commands[-1]["goto_manual_approach"]
    assert service.tracking_guide_state == "recovering_manual"


def test_lower_configured_pulse_align_threshold_is_preserved(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.config_values["indi_pifinder_goto_near_threshold_deg"] = 0.2
    service.config_values["indi_goto_refine_accuracy_arcmin"] = 6.0

    assert service._pulse_align_threshold_arcmin() == pytest.approx(12.0)


def test_goto_near_stage_uses_only_timed_pulses(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.active_target_ra, service.active_target_dec = 100.0, 20.0
    service._begin_pulse_align()
    assert "manual_approach" not in service.mountcontrol_queue.commands[-1]
    assert "manual_fallback" not in service.mountcontrol_queue.commands[-1]


def test_goto_waits_during_motion_and_for_post_stop_solve(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.active_target_ra, service.active_target_dec = 100.0, 20.0
    service._begin_pulse_align()
    status = {
        "available": True,
        "mount_motion_active": True,
        "manual_motion_origin": "guide_correction",
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: status)
    service._pointing["usable_for_goto"] = False
    service._tick_pulse_align()
    assert service.phase == "pifinder_pulse_align"
    assert service.last_action == "waiting for mount motion"
    status.update(mount_motion_active=False, guide_observation_after_wall=1000.5)
    service._pointing["usable_for_goto"] = True
    service._pointing["current"].update(ra=100.0, dec=20.0)
    finished = []
    monkeypatch.setattr(service, "_send_final_sync_once", lambda: finished.append(True))
    service._tick_pulse_align()
    assert not finished
    clock[0] = 1001.0
    service._tick_pulse_align()
    assert finished == [True]


@pytest.mark.parametrize(
    "phase", ["pifinder_goto", "pifinder_pulse_align", "pifinder_goto_blocked"]
)
@pytest.mark.parametrize("guide_enabled", [False, True])
def test_commanded_manual_move_replaces_goto_target_after_release(
    monkeypatch, phase, guide_enabled
):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.config_values["indi_tracking_guide_enabled"] = guide_enabled
    service.active_target_ra, service.active_target_dec = 100.0, 20.0
    service.phase = phase
    service.pulse_align_sent = phase == "pifinder_pulse_align"
    status = {
        "available": True,
        "mount_motion_active": True,
        "manual_motion_direction": "north",
        "manual_motion_origin": "user",
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: status)
    service._tick_state_machine()
    service._tick_tracking_guide()
    assert service.phase == "manual_retarget"
    assert service.active_target_dec == 20.0  # No moving exposure becomes a target.
    status.clear()
    status.update(available=True, mount_motion_active=False)
    clock[0] += 1.0
    service._tick_state_machine()
    clock[0] += 4.1
    service._tick_state_machine()
    assert service.phase == "tracking"
    assert (service.active_target_ra, service.active_target_dec) == (100.0, 22.0)
    assert (service.tracking_target_ra, service.tracking_target_dec) == (100.0, 22.0)
    assert not any(
        c["type"] in {"sync", "goto_target", "sync_and_goto", "stop_movement"}
        for c in service.mountcontrol_queue.commands
    )


def test_brief_user_command_between_ticks_still_retargets(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.phase = "pifinder_pulse_align"
    status = {
        "available": True,
        "mount_motion_active": False,
        "last_user_motion_started_wall": 1000.1,
        "last_user_motion_stopped_wall": 1000.4,
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: status)
    clock[0] = 1001.0
    service._tick_state_machine()
    assert service.phase == "manual_retarget"
    clock[0] = 1006.0
    service._tick_state_machine()
    assert service.tracking_target_dec == 22.0


@pytest.mark.parametrize("phase", ["complete", "tracking"])
@pytest.mark.parametrize("recovering", [False, True])
@pytest.mark.parametrize("guide_enabled", [False, True])
def test_tracking_key_tap_retargets_before_old_target_can_recover(
    monkeypatch, phase, recovering, guide_enabled
):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.config_values["indi_tracking_guide_manual_retarget_enabled"] = True
    service.config_values["indi_tracking_guide_enabled"] = guide_enabled
    service.pulse_alignment_unreliable = True
    service.phase = phase
    service.tracking_guide_active_sent = True
    if recovering:
        service.tracking_recovery_state = "goto_wait"
    status = {
        "available": True,
        "mount_motion_active": False,
        "last_user_motion_started_wall": 1000.1,
        "last_user_motion_stopped_wall": 1000.3,
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: status)
    clock[0] = 1001.0
    service._tick_state_machine()
    service._tick_tracking_guide()
    assert service.phase == "manual_retarget"
    assert service.tracking_recovery_state == "idle"
    assert not service.tracking_guide_active_sent

    # A recently published mount coordinate or pre-settle exposure must not
    # become the destination, even when usable_for_goto is true.
    clock[0] = 1006.0
    service._pointing["current"].update(source="mount", timestamp=1006.0)
    service._tick_state_machine()
    assert service.phase == "manual_retarget"
    service._pointing["current"].update(source="solve", timestamp=1002.0)
    service._tick_state_machine()
    assert service.phase == "manual_retarget"
    assert service.tracking_target_dec == 20.0

    service._pointing["current"].update(timestamp=1006.0, dec=23.0)
    service._tick_state_machine()
    assert service.phase == "tracking"
    assert not service.pulse_alignment_unreliable
    assert service.active_target_dec == service.tracking_target_dec == 23.0
    service._tick_state_machine()
    assert service.phase == "tracking"  # Persistent event is consumed once.
    assert service.manual_target_origin == (100.0, 20.0)
    assert service._status_payload()["manual_target_origin"] == (100.0, 20.0)
    assert not any(
        command["type"] in {"goto_target", "sync_and_goto", "sync"}
        for command in service.mountcontrol_queue.commands
    )


def test_hand_push_and_automatic_approach_keep_original_goto_target(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.phase = "pifinder_pulse_align"
    service.active_target_ra, service.active_target_dec = 100.0, 20.0
    _set_imu_moving(service, True)
    monkeypatch.setattr(service, "_tick_pulse_align", lambda: None)
    service._tick_state_machine()
    assert service.phase == "pifinder_pulse_align"
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {
            "available": True,
            "mount_motion_active": True,
            "manual_motion_direction": "north",
            "manual_motion_origin": "guide_correction",
        },
    )
    service._tick_state_machine()
    assert service.phase == "pifinder_pulse_align"
    assert service.active_target_dec == 20.0


def test_tracking_off_does_not_chase_sidereal_drift(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.tracking_guide_active_sent = True
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {"available": True, "tracking_enabled": False},
    )
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "paused"
    assert service.tracking_guide_last_action == "mount tracking off"
    assert not service.tracking_guide_active_sent
    assert service.tracking_recovery_state == "idle"


def test_arrival_solve_must_be_captured_after_mount_became_idle(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.solve_anchor_required_after_wall = 999.0

    stale = {
        "source": "solve",
        "quality": "high",
        "timestamp": 998.9,
    }
    fresh = {
        "source": "solve",
        "quality": "high",
        "timestamp": 999.1,
    }

    assert service._is_fresh_arrival_solve(stale) is False
    assert service._is_fresh_arrival_solve(fresh) is True


def test_persistent_config_reload_clears_runtime_goto_type(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.runtime_goto_method = "off"
    service.config_values["indi_goto_method"] = "off"
    reloaded = []
    monkeypatch.setattr(
        service, "_reload_config_if_needed", lambda: reloaded.append(True)
    )

    service.handle_command({"type": "reload_config"})

    assert service.runtime_goto_method is None
    assert reloaded == [True]


def test_recovery_starts_after_settle_when_motion_ends(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.pointing_status = {
        "current": {"source": "mount_imu_delta"},
        "solved": {"valid": False},
    }

    # First tick baselines the coordinate and opens a fresh settle window.
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "settling"

    # Stationary, IMU quiet: settle completes after 4 s, recovery fires.
    for _ in range(5):
        clock[0] += 1.0
        service._tick_tracking_guide()

    assert service.tracking_guide_state == "recovering_goto"
    commands = service.mountcontrol_queue.commands
    assert [c["type"] for c in commands] == ["sync_and_goto"]
    assert commands[-1]["ra"] == 100.0
    assert commands[-1]["dec"] == 20.0
    # B5 visibility: the recovery sync is tagged with its origin and the
    # coordinate source that fed the value.
    sync_command = commands[-1]
    assert sync_command["origin"] == "tracking_recovery"
    assert sync_command["pointing_source"] == "solve"


@pytest.mark.parametrize("stale_dec", [20.2, 22.0])
def test_recovery_waits_for_post_arrival_solve_before_rearming(monkeypatch, stale_dec):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.config_values.update(
        indi_tracking_guide_settle_seconds=1.0,
        indi_goto_refine_accuracy_arcmin=3.0,
    )
    # The mount has returned to Dec 20, but the last camera exposure predates
    # arrival. Both pulse-sized and GoTo-sized old errors must stay unused.
    service._pointing["current"].update(dec=stale_dec, timestamp=1000.0)
    service.tracking_recovery_state = "goto_wait"
    service.tracking_recovery_goto_sent_at = 1000.0
    clock[0] = 1001.1
    service._tick_tracking_guide()
    for epoch in (1002.2, 1003.3, 1004.4, 1005.5):
        clock[0] = epoch
        service._tick_tracking_guide()
        assert service.tracking_recovery_state == "goto_wait"
        assert not service.mountcontrol_queue.commands

    service._pointing["current"].update(dec=20.0, timestamp=clock[0])
    service._tick_tracking_guide()
    assert service.tracking_recovery_state == "idle"
    for epoch in (1006.6, 1007.7, 1008.8):
        clock[0] = epoch
        service._tick_tracking_guide()
    assert service.tracking_guide_state == "enabled"
    assert service.mountcontrol_queue.commands == [
        {
            "type": "toggle_guide_correction",
            "enabled": True,
            "target_ra": 100.0,
            "target_dec": 20.0,
            "accuracy_arcmin": 3.0,
            "predictive_tracking": False,
            "continue_on_solve_loss": False,
            "observation_after_wall": 1001.1,
        }
    ]


def _arrived_body(monkeypatch, clock, body="MOON"):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    service = _make_service(monkeypatch, clock)
    service.pointing_status = service._refresh_pointing_status()
    service._handle_goto_target(dict(type="goto_target", ra=100, dec=20, body=body))
    service._send_final_sync_once()
    service.mountcontrol_queue.commands.clear()
    service._pointing["current"].update(dec=20.0)
    service.tracking_motion_ra, service.tracking_motion_dec = 100.0, 20.0
    service.tracking_last_motion_at = clock[0] - 10
    site = SimpleNamespace(lat=37.5, lon=127, altitude=30, lock=True)
    service.shared_state = SimpleNamespace(
        location=lambda: site,
        datetime=lambda: datetime.fromtimestamp(clock[0], timezone.utc),
    )
    return service


def test_body_tracking_advances_both_axes_without_restarting_guide(monkeypatch):
    from PiFinder.visual_tracking_target import TargetEphemeris

    clock = [1798208400.0]
    service = _arrived_body(monkeypatch, clock)
    calls = []

    def position(self, target, timestamp):
        calls.append((target.body, timestamp))
        return 100.0 + 0.001 * len(calls), 20.0 - 0.001 * len(calls)

    monkeypatch.setattr(TargetEphemeris, "position", position)
    monkeypatch.setattr(service, "_target_error_arcmin", lambda *a, **kw: 0.1)
    monkeypatch.setattr(service, "_tracking_target_altitude_deg", lambda: 40)
    service._tick_tracking_guide()
    clock[0] += 1
    service._tick_tracking_guide()
    assert calls == [("MOON", 1798208400.0)]
    clock[0] += iggs.BODY_REFRESH_SECONDS
    service._tick_tracking_guide()
    start, update = service.mountcontrol_queue.commands
    assert start["type"] == "toggle_guide_correction" and start["enabled"]
    assert update["type"] == "update_guide_target"
    assert update["body_session"] == start["body_session"]
    assert (
        update["target_ra"]
        == service.active_target_ra
        == service.tracking_target_ra
        == 100.002
    )
    assert (
        update["target_dec"]
        == service.active_target_dec
        == service.tracking_target_dec
        == 19.998
    )
    service.shared_state.location().lock = False
    clock[0] += iggs.BODY_REFRESH_SECONDS
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "waiting_ephemeris"
    assert service.mountcontrol_queue.commands[-1] == dict(
        type="toggle_guide_correction", enabled=False
    )
    service.shared_state.location().lock = True
    clock[0] += iggs.BODY_REFRESH_SECONDS
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "enabled"
    service._begin_manual_retarget()
    assert service.tracking_body is None


@pytest.mark.parametrize("body", ["MOON", "JUPITER", "MARS"])
def test_real_body_ephemeris_tracks_catalog_position_over_twelve_minutes(
    monkeypatch, body
):
    clock = [1798208400.0]
    service = _arrived_body(monkeypatch, clock, body)
    shared = service.shared_state
    site = shared.location()
    iggs.sf_utils.set_location(site.lat, site.lon, site.altitude)

    def expected():
        return iggs.sf_utils.calc_planets(shared.datetime())[body]["radec"]

    ra, dec = initial = expected()
    service.tracking_target_ra, service.tracking_target_dec = initial
    for _ in range(4):
        clock[0] += 180
        assert service._refresh_tracking_body()
    assert (service.tracking_target_ra, service.tracking_target_dec) == pytest.approx(
        expected(), abs=1e-9
    )
    assert service.tracking_target_ra != ra and service.tracking_target_dec != dec
    assert not service.mountcontrol_queue.commands


@pytest.mark.parametrize("position", [(101, 20), (float("nan"), 20), (100, 91)])
def test_body_jump_or_invalid_coordinates_hold_guiding(monkeypatch, position):
    from PiFinder.visual_tracking_target import TargetEphemeris

    service = _arrived_body(monkeypatch, [1798208400.0])
    monkeypatch.setattr(TargetEphemeris, "position", lambda *args: position)
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "waiting_ephemeris"
    assert (service.tracking_target_ra, service.tracking_target_dec) == (100, 20)
    assert not service.mountcontrol_queue.commands
    service.handle_command({"type": "clear_tracking_target"})
    assert service.tracking_body is None


def test_goto_waits_for_matching_sync_ack_before_arrival_checks(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.pointing_status = service._refresh_pointing_status()
    service._handle_goto_target({"type": "goto_target", "ra": 100.0, "dec": 20.0})
    command = service.mountcontrol_queue.commands[-1]
    assert command["type"] == "sync_and_goto"
    assert command["sync_ra"] == 100.0
    assert command["sync_dec"] == 22.0
    assert command["request_id"] == service.sync_goto_request_id
    clock[0] += 10.0
    service._tick_goto_wait()
    assert service.final_goto_idle_since == 0.0
    assert service.last_action == "waiting for mount sync verification"
    receipt = {"request_id": "old", "state": "goto_sent", "goto_sent_monotonic": 1001.0}
    assert not service._verified_sync_goto_ready({"sync_goto": receipt}, recovery=False)
    receipt.update(request_id=command["request_id"], goto_sent_monotonic=1009.0)
    assert service._verified_sync_goto_ready({"sync_goto": receipt}, recovery=False)
    assert service.final_goto_sent_at == 1009.0


def test_sync_failure_stops_goto_and_suspends_automatic_recovery(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.pointing_status = service._refresh_pointing_status()
    service._handle_goto_target({"type": "goto_target", "ra": 100.0, "dec": 20.0})
    receipt = {
        "request_id": service.sync_goto_request_id,
        "state": "failed",
        "reason": "coordinate mismatch",
    }
    assert not service._verified_sync_goto_ready({"sync_goto": receipt}, recovery=False)
    assert service.phase == "error"
    assert service.wait_reason == "coordinate mismatch"
    assert service.tracking_guide_suspended is True
    assert service.mountcontrol_queue.commands[-1]["type"] == "stop_movement"


@pytest.mark.parametrize(
    "source,quality,timestamp",
    [("pifinder_imu_estimate", "medium", 999.0), ("solve", "high", 900.0)],
)
def test_first_goto_requires_recent_camera_anchor(
    monkeypatch, source, quality, timestamp
):
    service = _make_service(monkeypatch, [1000.0])
    service._pointing["current"].update(
        source=source, quality=quality, timestamp=timestamp
    )
    service._handle_goto_target({"type": "goto_target", "ra": 100.0, "dec": 20.0})
    assert service.phase == "pifinder_goto_blocked"
    assert not any(
        c["type"] == "sync_and_goto" for c in service.mountcontrol_queue.commands
    )


def _wait_for_initial_anchor(monkeypatch, clock):
    service = _make_service(monkeypatch, clock)
    service._pointing["current"].update(
        source="pifinder_imu_estimate", quality="medium"
    )

    # Match the production refresh's snapshot update as well as its return value.
    def refresh():
        service.pointing_status = {
            **service._pointing,
            "current": {"timestamp": clock[0], **service._pointing["current"]},
        }
        return service.pointing_status

    monkeypatch.setattr(service, "_refresh_pointing_status", refresh)
    service.handle_command({"type": "goto_target", "ra": 110.0, "dec": 30.0})
    return service


def test_initial_goto_resumes_once_with_new_optical_snapshot(monkeypatch):
    clock = [1000.0]
    service = _wait_for_initial_anchor(monkeypatch, clock)
    assert service.initial_goto_deadline == 1012.0
    assert service.tracking_target_ra is None
    service._tick_state_machine()
    assert not service.mountcontrol_queue.commands
    service._pointing["current"].update(source="solve", quality="high", ra=101.0)
    clock[0] += 1
    service._tick_state_machine()
    commands = service.mountcontrol_queue.commands
    assert [c["type"] for c in commands] == ["sync_and_goto"]
    assert commands[0]["sync_ra"] == 101.0
    assert commands[0]["ra"] == 110.0
    assert service.initial_goto_deadline is None
    service._tick_state_machine()
    assert len(commands) == 1


def test_initial_goto_expiry_never_authorizes_a_late_solve(monkeypatch):
    clock = [1000.0]
    service = _wait_for_initial_anchor(monkeypatch, clock)
    clock[0] = 1012.0
    service._pointing["current"].update(source="solve", quality="high")
    service._tick_state_machine()
    assert service.initial_goto_deadline is None
    assert "timed out" in service.wait_reason
    service._tick_state_machine()
    assert not service.mountcontrol_queue.commands


@pytest.mark.parametrize("timestamp", [900.0, 1002.0])
def test_initial_goto_wait_does_not_use_stale_or_future_optical_anchor(
    monkeypatch, timestamp
):
    service = _wait_for_initial_anchor(monkeypatch, [1000.0])
    service._pointing["current"].update(
        source="solve", quality="high", timestamp=timestamp
    )
    service._tick_state_machine()
    assert service.initial_goto_deadline == 1012.0
    assert not service.mountcontrol_queue.commands


def test_initial_goto_wait_is_canceled_by_config_mode_change(monkeypatch):
    service = _wait_for_initial_anchor(monkeypatch, [1000.0])
    service.config_values["indi_goto_method"] = "off"
    service._pointing["current"].update(source="solve", quality="high")
    service._tick_state_machine()
    service.config_values["indi_goto_method"] = "mfnavis"
    service._tick_state_machine()
    assert service.initial_goto_deadline is None
    assert not service.mountcontrol_queue.commands


@pytest.mark.parametrize(
    "command",
    [
        {"type": "stop_movement"},
        {"type": "clear_tracking_target"},
        {"type": "suspend_tracking_guide"},
        {"type": "set_goto_method", "goto_method": "indi_mount"},
        {"type": "set_tracking_target", "ra": 100.0, "dec": 20.0},
    ],
)
def test_initial_goto_canceled_by_user_action(monkeypatch, command):
    clock = [1000.0]
    service = _wait_for_initial_anchor(monkeypatch, clock)
    service.handle_command(command)
    service._pointing["current"].update(source="solve", quality="high")
    service._tick_state_machine()
    assert service.initial_goto_deadline is None
    assert not any(
        c["type"] == "sync_and_goto" for c in service.mountcontrol_queue.commands
    )


def test_new_goto_replaces_waiting_target(monkeypatch):
    clock = [1000.0]
    service = _wait_for_initial_anchor(monkeypatch, clock)
    clock[0] += 2
    service.handle_command({"type": "goto_target", "ra": 120.0, "dec": 40.0})
    service._pointing["current"].update(source="solve", quality="high")
    service._tick_state_machine()
    commands = service.mountcontrol_queue.commands
    assert len(commands) == 1
    assert commands[0]["ra"] == 120.0
    assert commands[0]["dec"] == 40.0


@pytest.mark.parametrize(
    "mount",
    [
        {"park_state": "Parked"},
        {"state": "slewing"},
        {"mount_motion_active": True, "manual_motion_direction": "north"},
    ],
)
def test_initial_goto_canceled_when_mount_state_changes(monkeypatch, mount):
    service = _wait_for_initial_anchor(monkeypatch, [1000.0])
    monkeypatch.setattr(
        service, "_mount_status_summary", lambda: {"available": True, **mount}
    )
    service._pointing["current"].update(source="solve", quality="high")
    service._tick_state_machine()
    assert service.initial_goto_deadline is None
    assert not service.mountcontrol_queue.commands


def test_lingering_imu_flag_cannot_delay_recovery_indefinitely(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    _set_imu_moving(service, True)

    service._tick_tracking_guide()
    assert service.tracking_guide_state == "disturbed"

    # Coordinate is perfectly still but the IMU flag stays set (micro-sway):
    # the flag blocks recovery only up to 2x the settle window (8 s here).
    for _ in range(7):
        clock[0] += 1.0
        service._tick_tracking_guide()
        assert service.tracking_guide_state == "disturbed"

    clock[0] += 1.0
    service._tick_tracking_guide()

    assert service.tracking_guide_state == "recovering_goto"
    assert service.tracking_imu_flag_overridden is True


def test_coordinate_motion_still_blocks_recovery(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service._tick_tracking_guide()

    # The coordinate keeps jumping >15' per tick: recovery must stay blocked
    # no matter how long it goes on (this is a real ongoing push).
    for i in range(20):
        clock[0] += 1.0
        service._pointing["current"]["dec"] = 22.5 + (0.5 if i % 2 else 0.0)
        service._tick_tracking_guide()
        assert service.tracking_guide_state == "disturbed"


def test_short_imu_flag_episode_extends_settle_normally(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service._tick_tracking_guide()

    # IMU flag set for 2 s, then clears: recovery waits 4 s from the LAST
    # IMU-moving tick, not from the coordinate baseline.
    for _ in range(2):
        clock[0] += 1.0
        _set_imu_moving(service, True)
        service._tick_tracking_guide()
        assert service.tracking_guide_state == "disturbed"

    _set_imu_moving(service, False)
    for _ in range(3):
        clock[0] += 1.0
        service._tick_tracking_guide()
        assert service.tracking_guide_state == "settling"

    clock[0] += 1.0
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "recovering_goto"


def test_live_mount_limit_disarms_tracking_without_slew(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {
            "motion_limit": {
                "latched": True,
                "message": "Mount movement limit exceeded",
            }
        },
    )

    service._tick_tracking_guide()

    assert service.tracking_guide_state == "limit_exceeded"
    assert service.tracking_target_ra is None
    assert service.tracking_target_dec is None
    commands = [c["type"] for c in service.mountcontrol_queue.commands]
    assert "goto_target" not in commands
    assert not service.solve_fallback_armed


@pytest.mark.parametrize("method", ["mfnavis", "indi_mount"])
def test_new_goto_waits_for_limit_ack_without_canceling_new_target(monkeypatch, method):
    service = _make_service(monkeypatch, [1000.0])
    service.pointing_status = service._refresh_pointing_status()
    service.config_values["indi_goto_method"] = method
    status = {
        "available": True,
        "state": "limit_exceeded",
        "motion_limit": {"latched": True, "message": "Above Overhead limit"},
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: status)
    assert service._hold_for_mount_limit()
    assert service.tracking_guide_suspended
    service.handle_command({"type": "goto_target", "ra": 110, "dec": 25})
    command = next(
        command
        for command in service.mountcontrol_queue.commands
        if command["type"] in {"sync_and_goto", "goto_target"}
    )
    assert command["acknowledge_motion_limit"] is True
    phase = service.phase
    service._tick_alignment()
    service._tick_state_machine()
    service._tick_tracking_guide()
    assert service.phase == phase
    assert not service.tracking_guide_suspended
    assert service.active_target_ra == 110
    status.update(
        motion_limit={},
        motion_limit_ack={"request_id": command["request_id"], "cleared": True},
        state="sync_goto_waiting",
    )
    assert not service._hold_for_mount_limit()
    assert service._limit_goto_pending is None
    if method == "mfnavis":
        service._send_sync_and_goto(first=False)
        assert "acknowledge_motion_limit" not in service.mountcontrol_queue.commands[-1]


@pytest.mark.parametrize("outcome", ["blocked", "timeout", "stop", "epoch", "old_ack"])
def test_limit_recovery_does_not_resume_without_current_ack(monkeypatch, outcome):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.pointing_status = service._refresh_pointing_status()
    status = {
        "available": True,
        "state": "limit_exceeded",
        "motion_limit": {"latched": True, "message": "Above Overhead limit"},
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: status)
    service.handle_command({"type": "goto_target", "ra": 110, "dec": 25})
    request_id = service._limit_goto_pending["request_id"]
    if outcome == "blocked":
        status["motion_limit_ack"] = {"request_id": request_id, "cleared": False}
    elif outcome == "timeout":
        clock[0] += 6
    elif outcome == "stop":
        service.handle_command({"type": "stop_movement"})
    elif outcome == "epoch":
        service.mountcontrol_queue.control_epoch = 1
    else:
        status["motion_limit_ack"] = {"request_id": "previous", "cleared": True}
        assert service._hold_for_mount_limit()
        assert service._limit_goto_pending is not None
        return
    service._tick_state_machine()
    assert service._limit_goto_pending is None
    assert not service.solve_fallback_armed
    assert service.tracking_target_ra is None
    assert service.phase in {"idle", "limit_exceeded"}


def test_already_centered_user_goto_cannot_authorize_later_automatic_unlock(
    monkeypatch,
):
    service = _make_service(monkeypatch, [1000.0])
    service._pointing["current"].update(dec=20.005, timestamp=999.5)
    service.pointing_status = service._refresh_pointing_status()
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {"available": True, "state": "connected", "tracking_enabled": True},
    )
    service.handle_command({"type": "goto_target", "ra": 100, "dec": 20})
    assert service.phase == "complete"
    service._send_sync_and_goto(first=False)
    assert "acknowledge_motion_limit" not in service.mountcontrol_queue.commands[-1]


def test_target_above_altitude_limit_recovers_normally(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    monkeypatch.setattr(service, "_tracking_target_altitude_deg", lambda: 45.0)

    service._tick_tracking_guide()
    for _ in range(4):
        clock[0] += 1.0
        service._tick_tracking_guide()

    assert service.tracking_guide_state == "recovering_goto"


def test_large_recovery_error_still_recovers(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    # Current position 15 deg away from the target (e.g. a large hand-slew):
    # recovery has no error cap, only the target-altitude guard.
    service._pointing["current"]["dec"] = 35.0

    service._tick_tracking_guide()
    for _ in range(4):
        clock[0] += 1.0
        service._tick_tracking_guide()

    assert service.tracking_guide_state == "recovering_goto"
    assert service.tracking_target_ra is not None


def test_user_manual_move_retargets_even_when_guide_was_enabled(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.config_values["indi_tracking_guide_manual_retarget_enabled"] = True
    # Reproduce normal tracking: correction is armed before the user presses a
    # keypad/keyboard/joystick/web direction control.
    service.tracking_guide_active_sent = True
    service.pulse_alignment_unreliable = True
    mount_status = {
        "available": True,
        "state": "manual_motion",
        "manual_motion_direction": "north",
        "manual_motion_origin": "user",
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: mount_status)

    service._tick_tracking_guide()

    assert service.manual_retarget_pending is True
    assert service.tracking_guide_state == "manual_move"

    mount_status.clear()
    mount_status.update({"available": True, "state": "connected"})
    for _ in range(5):
        clock[0] += 1.0
        service._tick_tracking_guide()

    assert service.manual_retarget_pending is False
    assert service.tracking_target_ra == 100.0
    assert service.tracking_target_dec == 22.0
    assert service.tracking_guide_state == "enabled"
    assert service.manual_retarget_count == 1
    assert not service.pulse_alignment_unreliable
    assert not any(
        command["type"] == "goto_target"
        for command in service.mountcontrol_queue.commands
    )


def test_guide_fallback_motion_never_retargets(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.config_values["indi_tracking_guide_manual_retarget_enabled"] = True
    mount_status = {
        "available": True,
        "state": "guide_correction",
        "manual_motion_direction": "north",
        "manual_motion_origin": "guide_correction",
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: mount_status)

    service._tick_state_machine()
    service._tick_tracking_guide()

    assert service.manual_retarget_pending is False
    assert service.tracking_target_ra == 100.0
    assert service.tracking_target_dec == 20.0


def test_external_disturbance_recovers_with_manual_retarget_enabled(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.config_values["indi_tracking_guide_manual_retarget_enabled"] = True

    service._tick_state_machine()
    service._tick_tracking_guide()
    for _ in range(4):
        clock[0] += 1.0
        service._tick_state_machine()
        service._tick_tracking_guide()

    assert service.manual_retarget_pending is False
    assert service.tracking_guide_state == "recovering_goto"
    assert service.tracking_target_ra == 100.0
    assert service.tracking_target_dec == 20.0


def test_indi_mount_mode_deactivates_tracking_guide_entirely(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.config_values["indi_goto_method"] = "indi_mount"
    # Simulate a previously armed correction that must be switched off.
    service.tracking_guide_active_sent = True

    # A full settle window with a 2 deg error: in mfnavis mode this fires a
    # sync + GoTo recovery, in indi_mount mode nothing may move the mount.
    service._tick_tracking_guide()
    for _ in range(5):
        clock[0] += 1.0
        service._tick_tracking_guide()

    assert service.tracking_guide_state == "off"
    assert "indi_mount mode" in service.tracking_guide_last_action
    # The armed target is dropped so a later mode switch starts clean.
    assert service.tracking_target_ra is None
    assert service.tracking_target_dec is None
    # The only mount command allowed is switching the guide correction OFF.
    commands = [c["type"] for c in service.mountcontrol_queue.commands]
    assert commands == ["toggle_guide_correction"]
    assert service.mountcontrol_queue.commands[0]["enabled"] is False


def test_indi_mount_goto_does_not_arm_tracking_target(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.config_values["indi_goto_method"] = "indi_mount"
    service.tracking_target_ra = None
    service.tracking_target_dec = None
    monkeypatch.setattr(service, "_forward_to_mountcontrol", lambda command: True)

    service._handle_goto_target({"type": "goto_target", "ra": 120.0, "dec": 10.0})

    assert service.phase == "indi_mount_goto"
    assert service.tracking_target_ra is None
    assert service.tracking_target_dec is None


def test_clear_tracking_target_command(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)

    assert service.handle_command({"type": "clear_tracking_target"}) is True

    assert service.tracking_target_ra is None
    assert service.tracking_target_dec is None
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "waiting_target"


def test_set_tracking_target_rearms_recovery(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.tracking_guide_suspended = True
    service.manual_retarget_pending = True

    assert service.handle_command(
        {"type": "set_tracking_target", "ra": 123.0, "dec": -22.0}
    )

    assert service.tracking_target_ra == 123.0
    assert service.tracking_target_dec == -22.0
    assert service.tracking_guide_suspended is False
    assert service.manual_retarget_pending is False


def test_suspend_blocks_corrections_until_new_goto(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)

    assert service.handle_command({"type": "suspend_tracking_guide"}) is True
    assert service.tracking_guide_suspended is True

    # Stationary through a full settle window: no recovery or pulse commands
    # may be issued while suspended.
    service._tick_tracking_guide()
    for _ in range(5):
        clock[0] += 1.0
        service._tick_tracking_guide()

    assert service.tracking_guide_state == "suspended"
    assert service.mountcontrol_queue.commands == []

    # A new GoTo lifts the suspension.
    service._handle_goto_target({"type": "goto_target", "ra": 100.0, "dec": 20.0})
    assert service.tracking_guide_suspended is False


def test_suspend_lifts_after_manual_move_settles(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.handle_command({"type": "suspend_tracking_guide"})

    # Baseline tick, then a user manual move ends (the motion branch arms this
    # flag in production; set it directly here) and the coordinate settles.
    service._tick_tracking_guide()
    service.manual_retarget_pending = True
    for _ in range(5):
        clock[0] += 1.0
        service._tick_tracking_guide()

    assert service.tracking_guide_suspended is False
    # Manual re-target is disabled in this config, so after the suspension
    # lifts the 2 deg error goes straight to GoTo recovery.
    assert service.tracking_guide_state == "recovering_goto"


def test_recovery_waits_for_solve_anchor_then_recovers(monkeypatch):
    # An IMU-estimate anchor must not start the recovery goto immediately:
    # the gate holds until a recent camera solve arrives.
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service._pointing["current"]["source"] = "pifinder_imu_estimate"
    service._pointing["current"]["quality"] = "medium"

    service._tick_tracking_guide()
    for _ in range(4):
        clock[0] += 1.0
        service._tick_tracking_guide()

    assert service.tracking_guide_state == "settling"
    assert service.tracking_guide_last_action == "recovery waiting for solve anchor"
    commands = [c["type"] for c in service.mountcontrol_queue.commands]
    assert "goto_target" not in commands

    # A solve arriving during the wait starts the recovery right away.
    service._pointing["current"]["source"] = "solve"
    service._pointing["current"]["quality"] = "high"
    clock[0] += 1.0
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "recovering_goto"


@pytest.mark.parametrize(
    "sample",
    [
        {"source": "pifinder_imu_estimate", "quality": "medium"},
        {"source": "solve", "quality": "high", "timestamp": 900.0},
        {"source": "solve", "quality": "high", "timestamp": 1100.0},
        {"source": "solve", "quality": "high", "timestamp": None},
    ],
)
def test_recovery_does_not_use_untrusted_anchor_after_timeout(monkeypatch, sample):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service._pointing["current"].update(sample)
    service.tracking_guide_active_sent = True

    service._tick_tracking_guide()
    for _ in range(4):
        clock[0] += 1.0
        service._tick_tracking_guide()
    assert service.tracking_guide_state == "settling"

    clock[0] += iggs.MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS + 1.0
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "waiting_coordinate"
    assert service.tracking_guide_last_action == "recovery waiting: no fresh solve"
    clock[0] += 20.0
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "waiting_coordinate"
    commands = service.mountcontrol_queue.commands
    assert {"type": "toggle_guide_correction", "enabled": False} in commands
    assert not any(c["type"] in {"goto_target", "sync"} for c in commands)

    # The existing recovery proceeds immediately when a real solve returns.
    service._pointing["current"].update(
        source="solve", quality="high", timestamp=clock[0]
    )
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "recovering_goto"


@pytest.mark.parametrize(
    "source,quality", [("pifinder_imu_estimate", "medium"), ("solve", "high")]
)
def test_arrival_timeout_does_not_sync_estimate_or_pre_idle_solve(
    monkeypatch, source, quality
):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.active_target_ra = 100.0
    service.active_target_dec = 22.0
    service.phase = "pifinder_goto"
    service.final_goto_sent_at = 990.0
    service.final_goto_idle_since = 995.0
    service.solve_anchor_required_after_wall = 995.0
    service.solve_anchor_wait_since = 985.0
    service._pointing["current"].update(source=source, quality=quality, timestamp=994.0)
    service._tick_goto_wait()
    assert service.phase == "pifinder_goto"
    assert service.last_action == "waiting for solve anchor"
    assert service.final_sync_sent is False
    assert not any(
        c["type"] in {"goto_target", "sync"}
        for c in service.mountcontrol_queue.commands
    )


def test_recent_post_idle_solve_can_finish_goto_without_extra_wait(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.active_target_ra = 100.0
    service.active_target_dec = 22.0
    service.phase = "pifinder_goto"
    service.final_goto_sent_at = 990.0
    service.final_goto_idle_since = 995.0
    service.solve_anchor_required_after_wall = 995.0
    service._pointing["current"]["timestamp"] = 999.0

    service._tick_goto_wait()

    assert service.phase == "complete"
    assert service.final_sync_sent is True
    assert [c["type"] for c in service.mountcontrol_queue.commands] == ["sync"]


@pytest.mark.parametrize("phase", ["pifinder_goto", "native_goto"])
def test_verified_stop_reuses_solve_before_service_observed_idle(monkeypatch, phase):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.active_target_ra, service.active_target_dec = 100.0, 22.0
    service.phase = phase
    service.final_goto_sent_at = 990.0
    service.solve_fallback_armed = phase == "native_goto"
    service.solve_fallback_since_wall = 991.0
    mount = {
        "available": True,
        "state": "connected",
        "updated": 1000.0,
        "goto_completed_wall": 999.0,
        "tracking_enabled": True,
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: mount)
    service._pointing["current"]["timestamp"] = 999.1
    monkeypatch.setattr(service, "_tracking_target_altitude_deg", lambda: 45.0)
    service._tick_state_machine()
    assert service.phase == "complete"
    assert service.solve_anchor_required_after_wall == 999.0
    assert [c["type"] for c in service.mountcontrol_queue.commands] == ["sync"]


@pytest.mark.parametrize(
    "completed,updated",
    [(989.0, 1000.0), (999.0, 990.0), (1001.0, 1000.0), (0.0, 1000.0)],
)
def test_unverified_stop_keeps_service_settle(monkeypatch, completed, updated):
    service = _make_service(monkeypatch, [1000.0])
    service.active_target_ra, service.active_target_dec = 100.0, 22.0
    service.phase = "pifinder_goto"
    service.final_goto_sent_at = 990.0
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {
            "available": True,
            "state": "connected",
            "updated": updated,
            "goto_completed_wall": completed,
        },
    )
    service._tick_goto_wait()
    assert service.phase == "pifinder_goto"
    assert service.solve_anchor_required_after_wall == 1000.0
    assert not service.mountcontrol_queue.commands


def test_verified_stop_does_not_accept_pre_stop_solve(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service.active_target_ra, service.active_target_dec = 100.0, 22.0
    service.phase = "pifinder_goto"
    service.final_goto_sent_at = 990.0
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {
            "available": True,
            "state": "connected",
            "updated": 1000.0,
            "goto_completed_wall": 999.0,
        },
    )
    service._pointing["current"]["timestamp"] = 998.9
    service._tick_goto_wait()
    assert service.goto_timing["stage"] == "waiting_solve"
    assert not service.mountcontrol_queue.commands


@pytest.mark.parametrize(
    "sample_time,expected",
    [(999.49, False), (999.5, True), (900.0, False), (1001.0, False)],
)
def test_pulse_arrival_uses_raw_solve_at_pulse_end(monkeypatch, sample_time, expected):
    from types import SimpleNamespace

    service = _make_service(monkeypatch, [1000.0])
    service.phase = "pifinder_pulse_align"
    service.active_target_ra, service.active_target_dec = 100.0, 22.0
    # The published pointing file still has the earlier averaged coordinate.
    service._pointing["current"].update(timestamp=999.0, dec=22.1)
    raw = SimpleNamespace(RA=100.0, Dec=22.0)
    solution = SimpleNamespace(
        last_solve_success=sample_time,
        last_solve_attempt=1000.0,
        pointing=SimpleNamespace(aligned=SimpleNamespace(solve=raw)),
    )
    service.shared_state = SimpleNamespace(solution=lambda: solution)
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {
            "available": True,
            "state": "connected",
            "guide_pulse_until_wall": 999.5,
        },
    )
    monkeypatch.setattr(service, "_target_error_arcmin", lambda *args, **kw: 0.0)
    service._tick_state_machine()
    assert service.final_sync_sent is expected
    if expected:
        assert service.current_dec == 22.0
        assert service.phase == "complete"


def test_pulse_arrival_rejects_observation_for_previous_target_pixel(monkeypatch):
    from types import SimpleNamespace

    service = _make_service(monkeypatch, [1000.0])
    service.shared_state = SimpleNamespace(
        solution=lambda: SimpleNamespace(alignment_projection={"target_pixel": (1, 2)}),
        target_pixel=lambda: (3, 4),
    )
    assert service._pulse_solve_current(service._pointing) is None


@pytest.mark.parametrize("error", [0.0, 8.0, 25.0])
def test_live_pulse_observation_updates_error_without_sync_during_motion(
    monkeypatch, error
):
    service = _make_service(monkeypatch, [1000.0])
    service.phase = "pifinder_pulse_align"
    service.active_target_ra, service.active_target_dec = 100.0, 22.0
    service.pulse_align_started_at = 999.0
    service._pointing["current"]["timestamp"] = 999.8
    mount = {
        "available": True,
        "state": "connected",
        "guide_pulse_until_wall": 1002.0,
        "guide_observation_after_wall": 999.9,
        "guide_last_solve_timestamp": 999.8,
    }
    monkeypatch.setattr(service, "_mount_status_summary", lambda: mount)
    monkeypatch.setattr(service, "_target_error_arcmin", lambda *args, **kwargs: error)
    service._tick_pulse_align()
    assert service.last_error_arcmin == error
    assert "live" in service.last_action
    assert service.phase == "pifinder_pulse_align"
    assert not service.mountcontrol_queue.commands
    assert service.goto_timing["pulse_solve_timestamp"] == 999.8
    assert service._pulse_solve_current(service._pointing, mount) is None


def test_live_pulse_rejects_old_unconsumed_observation(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    service._pointing["current"]["timestamp"] = 999.7
    mount = {"guide_observation_after_wall": 999.9, "guide_last_solve_timestamp": 999.8}
    assert (
        service._pulse_solve_current(service._pointing, mount, require_finished=False)
        is None
    )


def test_active_goto_polls_quickly_and_idle_keeps_heartbeat(monkeypatch):
    service = _make_service(monkeypatch, [1000.0])
    for phase in ["pifinder_goto", "pifinder_pulse_align", "native_goto"]:
        service.phase = phase
        assert service._loop_timeout() == 0.2
    service.phase = "idle"
    assert service._loop_timeout() == 1.0


def test_goto_timeout_and_tracking_failure_notify_lcd(monkeypatch, tmp_path):
    import queue

    service = _make_service(monkeypatch, [1000.0])
    alerts = queue.Queue()
    service.error_notifier.queue = alerts
    monkeypatch.setattr(iggs, "STATUS_FILE", tmp_path / "guide.json")
    monkeypatch.setattr(iggs.utils, "runtime_dir", tmp_path)
    service._stop_with_error("Timeout: waiting_sync_coordinates")
    IndiGotoGuideService._write_status(service, force=True)
    IndiGotoGuideService._write_status(service, force=True)
    assert alerts.qsize() == 1
    assert "Timeout" in alerts.get_nowait()["message"]
    service.service_state = "idle"
    service.tracking_guide_state = "failed"
    service.tracking_guide_last_action = "goto recovery limit reached"
    IndiGotoGuideService._write_status(service, force=True)
    assert alerts.get_nowait()["code"] == "tracking_failed"


def test_manual_target_wait_reports_missing_solve_without_resuming_old_target(
    monkeypatch,
):
    import queue

    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    alerts = queue.Queue()
    service.error_notifier.queue = alerts
    service._begin_manual_retarget()
    service._pointing["current"]["timestamp"] = 900.0
    service._tick_manual_retarget()
    clock[0] += iggs.MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS + 5
    service._tick_manual_retarget()
    service._tick_manual_retarget()
    assert alerts.qsize() == 1
    assert alerts.get_nowait()["code"] == "manual_target_waiting_solve"
    assert service.phase == "manual_retarget"
    assert not service.tracking_guide_active_sent


@pytest.mark.parametrize("phase", ["pifinder_goto", "pifinder_pulse_align"])
def test_cloudy_goto_waits_without_alert_and_resumes(monkeypatch, phase):
    import queue

    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    alerts = queue.Queue()
    service.error_notifier.queue = alerts
    service.active_target_ra, service.active_target_dec = 100.0, 22.0
    service.service_state = "running"
    service.phase = phase
    service.final_goto_sent_at = 990.0
    service.final_goto_idle_since = 995.0
    service.solve_anchor_required_after_wall = 995.0
    service.pulse_align_started_at = 1000.0
    service._pointing["usable_for_goto"] = False
    service._pointing["current"]["timestamp"] = 994.0
    tick = (
        service._tick_goto_wait
        if phase == "pifinder_goto"
        else service._tick_pulse_align
    )
    for clock[0] in (1000.0, 1100.0, 1400.0):
        tick()
        assert service.phase == phase
        assert service.service_state == "running"
        assert service.mountcontrol_queue.commands == []
        assert alerts.empty()
    service._pointing["usable_for_goto"] = True
    service._pointing["current"]["timestamp"] = clock[0]
    tick()
    assert service.phase == "complete"
    assert service.final_sync_sent


@pytest.mark.parametrize("motion", ["manual", "pulse"])
def test_active_correction_survives_pulse_align_timeout(monkeypatch, motion):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.active_target_ra, service.active_target_dec = 100.0, 21.9
    service._begin_pulse_align()
    clock[0] += iggs.MFNAVIS_PULSE_ALIGN_TIMEOUT_SECONDS + 1
    status = {"available": True}
    if motion == "manual":
        status.update(mount_motion_active=True, manual_motion_origin="guide_correction")
    else:
        status["guide_pulse_until_wall"] = clock[0] - 1
    monkeypatch.setattr(service, "_mount_status_summary", lambda: status)
    service._tick_pulse_align()
    assert service.phase == "pifinder_pulse_align"
    assert service.pulse_align_started_at == clock[0]


def test_pulse_align_stalled_with_good_solves_retains_target_for_retry(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.active_target_ra, service.active_target_dec = 100.0, 20.0
    service._begin_pulse_align()
    clock[0] += iggs.MFNAVIS_PULSE_ALIGN_TIMEOUT_SECONDS + 1
    service._tick_pulse_align()
    assert service.phase == "pifinder_goto"
    assert service.service_state == "running"
    assert service.active_target_dec == 20.0
    assert service.solve_anchor_required_after_wall > clock[0]


def _arrived_goto(monkeypatch, clock):
    service = _make_service(monkeypatch, clock)
    service.active_target_ra, service.active_target_dec = 100.0, 20.0
    service.phase = "pifinder_goto"
    service.final_goto_sent_at = clock[0] - 10
    service.final_goto_idle_since = clock[0] - 5
    service.solve_anchor_required_after_wall = clock[0] - 5
    service.previous_goto_error_arcmin = 119.0
    service.correction_count = 3
    return service


@pytest.mark.parametrize(
    "accuracy,error,manual",
    [
        (1, 1.4, False),
        (1, 1.98, False),
        (1, 2.9, False),
        (1, 3.1, True),
        (1, 4.17, True),
        (2, 2.9, False),
        (2, 5.9, True),
        (2, 7, True),
        (6, 8.9, False),
        (6, 14, True),
        (6, 16, True),
    ],
)
def test_pulse_entry_scales_with_requested_accuracy(
    monkeypatch, accuracy, error, manual
):
    service = _arrived_goto(monkeypatch, [1000.0])
    service.config_values["indi_goto_refine_accuracy_arcmin"] = accuracy
    service._pointing["current"]["dec"] = 20 + error / 60
    service._tick_goto_wait()
    assert service.phase == "pifinder_pulse_align"
    assert service.manual_approach_active is manual
    assert (
        bool(service.mountcontrol_queue.commands[-1].get("goto_manual_approach"))
        is manual
    )


def test_near_arrival_at_goto_budget_uses_pulses_without_an_extra_slew(monkeypatch):
    service = _arrived_goto(monkeypatch, [1000.0])
    service.correction_count = service._max_gotos()
    service._pointing["current"]["dec"] = 20.1
    service._tick_goto_wait()
    assert service.phase == "pifinder_pulse_align"
    assert not any(
        c["type"] == "sync_and_goto" for c in service.mountcontrol_queue.commands
    )


def test_goto_continues_when_single_correction_increases_error(monkeypatch):
    service = _arrived_goto(monkeypatch, [1000.0])
    service._tick_goto_wait()
    assert service.phase == "pifinder_goto"
    assert service.correction_count == 4
    assert service.mountcontrol_queue.commands[-1]["type"] == "sync_and_goto"
    assert not any(
        c["type"] == "stop_movement" for c in service.mountcontrol_queue.commands
    )


@pytest.mark.parametrize("cancel", [False, True])
def test_goto_batch_waits_for_new_solve_then_retries_unless_cancelled(
    monkeypatch, cancel
):
    clock = [1000.0]
    service = _arrived_goto(monkeypatch, clock)
    service.correction_count = service._max_gotos()
    service._tick_goto_wait()
    assert service.service_state == "running"
    assert service.mountcontrol_queue.commands == []
    assert service.active_target_dec == 20.0
    clock[0] += iggs.MFNAVIS_CORRECTION_RETRY_SECONDS + 1
    service._pointing["current"]["timestamp"] = 1000.0
    service._tick_state_machine()
    assert service.mountcontrol_queue.commands == []
    if cancel:
        service.handle_command({"type": "stop_movement"})
        service.mountcontrol_queue.commands.clear()
    service._pointing["current"]["timestamp"] = clock[0]
    service._tick_state_machine()
    if cancel:
        assert service.phase == "idle"
        assert service.mountcontrol_queue.commands == []
    else:
        assert service.correction_count == 1
        assert service.mountcontrol_queue.commands[-1]["type"] == "sync_and_goto"


def test_tracking_recovery_retries_after_batch_without_losing_target(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.tracking_recovery_attempts = iggs.TRACKING_GUIDE_MAX_RECOVERY_GOTOS
    service.tracking_motion_ra, service.tracking_motion_dec = 100.0, 22.0
    service.tracking_last_motion_at = 990.0
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "settling"
    assert service.tracking_target_dec == 20.0
    assert not service.mountcontrol_queue.commands
    clock[0] += iggs.MFNAVIS_CORRECTION_RETRY_SECONDS - 1
    service._tick_tracking_guide()
    assert not service.mountcontrol_queue.commands
    clock[0] += 2
    service._tick_tracking_guide()
    assert service.tracking_guide_state == "recovering_goto"
    assert service.tracking_recovery_attempts == 1
    assert service.mountcontrol_queue.commands[-1]["type"] == "sync_and_goto"


@pytest.mark.parametrize("mode", ["reacquire", "unsupported"])
@pytest.mark.parametrize("error_arcmin", [1.8, 6.0, 120.0])
def test_failed_alignment_pulses_use_manual_approach_for_near_target(
    monkeypatch, mode, error_arcmin
):
    service = _make_service(monkeypatch, [1000.0])
    service.active_target_ra, service.active_target_dec = (
        100.0,
        22.0 - error_arcmin / 60,
    )
    service._begin_pulse_align()
    service.mountcontrol_queue.commands.clear()
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {
            "available": True,
            "guide_correction_mode": mode,
        },
    )
    service._tick_pulse_align()
    if error_arcmin <= 60:
        assert not service.pulse_alignment_unreliable
        assert service.manual_approach_active
        assert service.phase == "pifinder_pulse_align"
        assert service.mountcontrol_queue.commands[-1]["goto_manual_approach"]
        assert not any(
            command["type"] == "sync_and_goto"
            for command in service.mountcontrol_queue.commands
        )
        return
    assert service.pulse_alignment_unreliable
    assert service.phase == "pifinder_goto"
    assert [c["type"] for c in service.mountcontrol_queue.commands] == [
        "toggle_guide_correction",
        "sync_and_goto",
    ]
    command = service.mountcontrol_queue.commands[-1]
    assert command["sync_dec"] == 22.0
    assert command["dec"] == service.active_target_dec
    # Another observed arrival must not restart failed pulses, even near target.
    service._evaluate_goto_arrival({"ra": 100.0, "dec": 22.0, "timestamp": 1000.0})
    assert service.mountcontrol_queue.commands[-1]["type"] == "sync_and_goto"
    assert service.pulse_alignment_unreliable


@pytest.mark.parametrize("recovery_enabled", [True, False])
@pytest.mark.parametrize("error_arcmin", [1.0, 6.0, 120.0])
def test_tracking_failed_pulses_use_native_recovery_above_accuracy(
    monkeypatch, recovery_enabled, error_arcmin
):
    service = _make_service(monkeypatch, [1000.0])
    service.pulse_alignment_unreliable = True
    service.config_values.update(
        indi_goto_refine_accuracy_arcmin=3.0,
        indi_tracking_guide_goto_recovery_enabled=recovery_enabled,
    )
    service._pointing["current"]["dec"] = 20.0 + error_arcmin / 60
    service.tracking_motion_ra = 100.0
    service.tracking_motion_dec = service._pointing["current"]["dec"]
    service.tracking_last_motion_at = 990.0
    service._tick_tracking_guide()
    if error_arcmin > 3 and recovery_enabled:
        assert service.tracking_guide_state == "recovering_goto"
        assert service.mountcontrol_queue.commands[-1]["type"] == "sync_and_goto"
    else:
        assert not service.mountcontrol_queue.commands
    assert service.pulse_alignment_unreliable
    assert service.tracking_target_dec == 20.0


@pytest.mark.parametrize("stage", ["alignment", "tracking", "completed_tracking"])
@pytest.mark.parametrize("observation", ["old", "imu", "pre_pulse", "pulse_active"])
def test_failed_pulses_wait_for_post_pulse_camera_solve(
    monkeypatch, stage, observation
):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.active_target_ra, service.active_target_dec = 100.0, 21.9
    service.tracking_target_dec = 21.9
    service.optical_arrival_confirmed = stage == "completed_tracking"
    service.pulse_alignment_unreliable = True
    service.tracking_motion_ra, service.tracking_motion_dec = 100.0, 22.0
    service.tracking_last_motion_at = 990.0
    status = {"available": True, "guide_correction_mode": "reacquire"}
    current = service._pointing["current"]
    if observation == "old":
        current["timestamp"] = 980.0
    elif observation == "imu":
        current["source"] = "imu"
    elif observation == "pre_pulse":
        current["timestamp"] = 999.0
        status["guide_observation_after_wall"] = 999.5
    else:
        status["guide_pulse_until_wall"] = 1001.0
    monkeypatch.setattr(service, "_mount_status_summary", lambda: status)
    tick = (
        service._tick_pulse_align
        if stage == "alignment"
        else service._tick_tracking_guide
    )
    tick()
    assert not service.mountcontrol_queue.commands
    assert service.pulse_alignment_unreliable
    clock[0] += 2
    current.update(source="solve", timestamp=clock[0])
    tick()
    assert service.mountcontrol_queue.commands[-1]["type"] == (
        "sync_and_goto" if stage == "tracking" else "toggle_guide_correction"
    )


@pytest.mark.parametrize("block", ["disabled", "stale_mount"])
def test_completed_tracking_near_recovery_respects_guards(monkeypatch, block):
    service = _make_service(monkeypatch, [1000.0])
    service.optical_arrival_confirmed = True
    service.pulse_alignment_unreliable = True
    service._pointing["current"]["dec"] = 20.05
    service.tracking_motion_ra, service.tracking_motion_dec = 100.0, 20.05
    service.tracking_last_motion_at = 990.0
    if block == "disabled":
        service.config_values["indi_tracking_guide_goto_recovery_enabled"] = False
    else:
        monkeypatch.setattr(
            service,
            "_mount_status_summary",
            lambda: {"available": True, "updated": 980.0},
        )
    service._tick_tracking_guide()
    assert not service.mountcontrol_queue.commands
    assert service.tracking_recovery_state == "idle"
    assert service.tracking_guide_state == (
        "failed" if block == "disabled" else "waiting_mount"
    )


def test_failed_pulse_native_batches_wait_then_resume_without_rearming(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.active_target_ra, service.active_target_dec = 100.0, 20.0
    service.pulse_alignment_unreliable = True
    service.correction_count = service._max_gotos()
    service._tick_pulse_align()
    assert not service.mountcontrol_queue.commands
    assert service.last_action == "waiting for fresh solve before retry"
    clock[0] += iggs.MFNAVIS_CORRECTION_RETRY_SECONDS + 1
    service._tick_goto_wait()
    assert service.mountcontrol_queue.commands[-1]["type"] == "sync_and_goto"
    assert service.pulse_alignment_unreliable


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize(
    "sample_time,complete",
    [(999.5, True), (998.0, False), (900.0, False), (1001.0, False)],
)
def test_goto_arrival_uses_post_stop_raw_frame_despite_display_lag(
    monkeypatch, native, sample_time, complete
):
    from types import SimpleNamespace

    service = _arrived_goto(monkeypatch, [1000.0])
    service.solve_fallback_armed = True
    service.phase = "native_tracking" if native else "pifinder_goto"
    service.solve_fallback_since_wall = 998.0
    service.solve_anchor_required_after_wall = 999.0
    service._pointing["current"].update(
        source="pifinder_imu_estimate",
        quality="medium",
        timestamp=998.0,
        metadata={"last_solve_success": sample_time, "last_solve_attempt": 1000.0},
    )
    raw = SimpleNamespace(RA=100.0, Dec=20.005)
    solution = SimpleNamespace(
        last_solve_success=sample_time,
        last_solve_attempt=1000.0,
        has_pointing=lambda: True,
        pointing=SimpleNamespace(
            aligned=SimpleNamespace(
                solve=raw, estimate=SimpleNamespace(RA=100.0, Dec=22.0)
            )
        ),
    )
    service.shared_state = SimpleNamespace(
        solution=lambda: solution, location=lambda: None, datetime=lambda: None
    )
    monkeypatch.setattr(
        iggs,
        "pointing_axis_errors",
        lambda ra, dec, tra, tdec, *args: (tra - ra, tdec - dec),
    )
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {
            "available": True,
            "state": "connected",
            "updated": 1000.0,
            "tracking_enabled": True,
        },
    )
    service._tick_state_machine()
    assert service.final_sync_sent is complete
    if complete:
        assert service.phase == "complete"
        assert service.last_error_arcmin == pytest.approx(0.3)
        assert [c["type"] for c in service.mountcontrol_queue.commands] == ["sync"]
        assert service.goto_timing["solve_source"] == "solve"
    else:
        assert not any(
            c["type"] in {"sync", "sync_and_goto"}
            for c in service.mountcontrol_queue.commands
        )


@pytest.mark.parametrize("progressing", [False, True])
def test_pulse_trial_uses_distinct_observations_then_post_pulse_native_handover(
    monkeypatch, progressing
):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.active_target_ra, service.active_target_dec = 100.0, 20.0
    service._begin_pulse_align()
    service.mountcontrol_queue.commands.clear()
    mount = {"available": True, "guide_correction_mode": "pulse"}
    monkeypatch.setattr(service, "_mount_status_summary", lambda: mount)
    for seconds, error in [
        (0, 2.0),
        (6, 1.7 if progressing else 2.0),
        (12, 1.3 if progressing else 2.0),
    ]:
        clock[0] = 1000.0 + seconds
        service._pointing["current"].update(timestamp=clock[0], dec=20.0 + error / 60)
        mount.update(
            guide_pulse_until_wall=clock[0] + 2, guide_last_solve_timestamp=clock[0]
        )
        service._tick_pulse_align()
        for _ in range(10):
            service._tick_pulse_align()  # Same image must not exhaust a trial.
    assert service.pulse_alignment_unreliable is (not progressing)
    if progressing:
        assert not service.mountcontrol_queue.commands
        return
    assert service.mountcontrol_queue.commands == [
        {"type": "toggle_guide_correction", "enabled": False}
    ]
    clock[0] += 3
    service._tick_pulse_align()  # The frame still predates the last pulse end.
    assert len(service.mountcontrol_queue.commands) == 1
    service._pointing["current"]["timestamp"] = clock[0]
    service._tick_pulse_align()
    assert service.mountcontrol_queue.commands[-1]["goto_manual_approach"]
    assert service.active_target_dec == 20.0


def test_long_cloud_gap_does_not_exhaust_pulse_progress_window(monkeypatch):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.last_error_arcmin = 2.0
    for stamp in (1000.0, 1005.0, 1100.0, 1105.0):
        assert not service._pulse_approach_stalled({"timestamp": stamp})
    service.last_error_arcmin = 0.9
    assert not service._pulse_approach_stalled({"timestamp": 1113.0})


def test_unavailable_axis_context_waits_without_cancelling_arrival(monkeypatch):
    clock = [1000.0]
    service = _arrived_goto(monkeypatch, clock)
    service.solve_fallback_armed = True
    monkeypatch.setattr(service, "_target_error_arcmin", lambda *args, **kwargs: None)
    service._tick_goto_wait()
    assert service.resume_pending
    assert service.phase == "waiting_solve_resume"
    assert service.active_target_dec == 20.0
    assert not service.mountcontrol_queue.commands
    assert not service.final_sync_sent
    clock[0] += 1
    monkeypatch.setattr(
        service,
        "_mount_status_summary",
        lambda: {
            "available": True,
            "state": "connected",
            "tracking_enabled": True,
            "updated": clock[0],
        },
    )
    monkeypatch.setattr(service, "_target_error_arcmin", lambda *args, **kwargs: 0.3)
    service._tick_state_machine()
    assert service.phase == "complete"
    assert not service.resume_pending
    assert service.optical_arrival_confirmed
    assert service.mountcontrol_queue.commands[-1]["type"] == "sync"


@pytest.mark.parametrize(
    "condition", ["centred", "far", "moving", "pulse", "pre_manual", "tracking_off"]
)
def test_repeat_goto_skips_slew_only_with_stationary_post_motion_arrival(
    monkeypatch, condition
):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    mount = dict(
        available=True, state="connected", tracking_enabled=True, updated=1000.0
    )
    service._pointing["current"].update(ra=100.0, dec=20.005, timestamp=999.5)
    if condition == "far":
        service._pointing["current"]["dec"] = 20.1
    if condition == "moving":
        mount["mount_motion_active"] = True
    if condition == "pulse":
        mount["guide_pulse_until_wall"] = 1001.0
    if condition == "pre_manual":
        mount["last_user_motion_stopped_wall"] = 999.8
    if condition == "tracking_off":
        mount["tracking_enabled"] = False
    monkeypatch.setattr(service, "_mount_status_summary", lambda: mount)
    service.pointing_status = service._refresh_pointing_status()
    service.active_target_ra, service.active_target_dec = 100.0, 20.0
    service._begin_pifinder_goto(100.0, 20.0)
    sent = [c["type"] for c in service.mountcontrol_queue.commands]
    if condition == "centred":
        assert service.phase == "complete"
        assert service.correction_count == 0
        assert "sync_and_goto" not in sent
    else:
        assert "sync_and_goto" in sent
        assert service.phase != "complete"


@pytest.mark.parametrize("post_pulse", [False, True])
def test_tracking_fresh_arrival_clears_failed_pulse_latch_without_recovery_goto(
    monkeypatch, post_pulse
):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.phase = "complete"
    service.optical_arrival_confirmed = True
    service.pulse_alignment_unreliable = True
    service.config_values["indi_tracking_guide_settle_seconds"] = 0
    service._pointing["current"].update(ra=100.0, dec=20.005, timestamp=999.5)
    mount = dict(
        available=True,
        state="connected",
        tracking_enabled=True,
        guide_correction_mode="reacquire",
        guide_pulse_until_wall=999.0 if post_pulse else 1001.0,
    )
    monkeypatch.setattr(service, "_mount_status_summary", lambda: mount)
    service._tick_tracking_guide_states()
    assert service.pulse_alignment_unreliable is not post_pulse
    if post_pulse:
        assert any(
            c.get("reset_convergence") for c in service.mountcontrol_queue.commands
        )
        assert not any(
            c["type"] == "sync_and_goto" for c in service.mountcontrol_queue.commands
        )
        assert service.tracking_guide_state == "enabled"


@pytest.mark.parametrize(
    "invalid", [None, "expired", "future", "config_changed", "nan", "outside"]
)
def test_maintenance_alignment_handoff_is_explicit_validated_and_consumed(
    monkeypatch, tmp_path, invalid
):
    import json
    from types import SimpleNamespace
    from unittest.mock import Mock

    service = _make_service(monkeypatch, [1000.0])
    service.shared_state = SimpleNamespace(set_target_pixel=Mock())
    monkeypatch.setattr(iggs.utils, "runtime_dir", tmp_path)
    monkeypatch.setattr(
        iggs.config,
        "Config",
        lambda: SimpleNamespace(active_target_pixel=lambda: (221, 274)),
    )
    payload = dict(
        created_wall=999.0, target_pixel=[227, 277], saved_target_pixel=[221, 274]
    )
    if invalid == "expired":
        payload["created_wall"] = 900.0
    if invalid == "future":
        payload["created_wall"] = 1001.0
    if invalid == "config_changed":
        payload["saved_target_pixel"] = [256, 256]
    if invalid == "nan":
        payload["target_pixel"] = [float("nan"), 277]
    if invalid == "outside":
        payload["target_pixel"] = [600, 277]
    path = tmp_path / "alignment_restart.json"
    path.write_text(json.dumps(payload))
    service._restore_alignment_handoff()
    assert not path.exists()
    assert service.shared_state.set_target_pixel.call_count == int(invalid is None)
    service._restore_alignment_handoff()
    assert service.shared_state.set_target_pixel.call_count == int(invalid is None)


@pytest.mark.parametrize("raw_dec", [20.0, 22.0])
def test_disturbance_recovery_uses_post_motion_raw_solve_not_smoothed_anchor(
    monkeypatch, raw_dec
):
    clock = [1000.0]
    service = _make_service(monkeypatch, clock)
    service.config_values["indi_tracking_guide_settle_seconds"] = 1.0
    service.tracking_motion_ra, service.tracking_motion_dec = 100.0, 20.0
    # The display average still reports the old centre while its underlying
    # current observation already records the physical push.
    service._pointing["current"].update(
        dec=20.0, metadata={"unstabilized_ra": 100.0, "unstabilized_dec": 22.0}
    )
    raw = dict(ra=100.0, dec=20.0, timestamp=999.5, source="solve", quality="high")
    monkeypatch.setattr(service, "_pulse_solve_current", lambda *a, **kw: raw.copy())
    service._tick_tracking_guide_states()
    assert service.tracking_guide_state == "disturbed"
    assert service.tracking_recovery_solve_after_wall == 1000.0
    clock[0] = 1002.0
    service._tick_tracking_guide_states()
    assert service.tracking_guide_state == "settling"
    assert not any(
        c["type"] == "sync_and_goto" for c in service.mountcontrol_queue.commands
    )
    raw.update(dec=raw_dec, timestamp=1002.0)
    service._tick_tracking_guide_states()
    goto = [
        c for c in service.mountcontrol_queue.commands if c["type"] == "sync_and_goto"
    ]
    if raw_dec == 20.0:
        assert not goto
        assert service.tracking_guide_active_sent
        assert service.tracking_guide_error_arcmin == pytest.approx(0.0)
    else:
        assert len(goto) == 1
        assert goto[0]["sync_dec"] == 22.0
        assert goto[0]["dec"] == 20.0
        assert service.tracking_guide_error_arcmin == pytest.approx(120.0)


@pytest.mark.parametrize(
    "error,previous,failed,enabled,expect_goto",
    [
        (9.3, 16.7, False, True, True),
        (2.0, 16.7, False, True, False),
        (9.3, 9.5, False, True, False),
        (9.3, 9.5, True, True, True),
        (18.0, 19.0, False, True, True),
        (9.3, 16.7, False, False, False),
    ],
)
def test_disturbance_recovery_finishes_coarse_approach_before_pulses(
    monkeypatch, error, previous, failed, enabled, expect_goto
):
    clock = [1005.0]
    service = _make_service(monkeypatch, clock)
    service.config_values["indi_tracking_guide_goto_recovery_enabled"] = enabled
    service.tracking_recovery_state = "goto_wait"
    service.tracking_recovery_goto_sent_at = 1000.0
    service.tracking_recovery_goto_idle_since = 1001.0
    service.tracking_recovery_solve_after_wall = 1001.0
    service.tracking_recovery_error_before_goto = previous
    service.pulse_alignment_unreliable = failed
    service.optical_arrival_confirmed = True
    service._pointing["current"].update(dec=20 + error / 60, timestamp=1004.0)
    service._tick_tracking_recovery_goto({"available": True})
    goto = [
        c for c in service.mountcontrol_queue.commands if c["type"] == "sync_and_goto"
    ]
    assert bool(goto) is expect_goto
    assert service.tracking_recovery_state == ("goto_wait" if expect_goto else "idle")
    assert service.tracking_guide_error_arcmin == pytest.approx(error)
