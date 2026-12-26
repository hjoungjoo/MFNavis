from __future__ import annotations
import json
from datetime import datetime, timezone
import time
import math
from multiprocessing import Queue
from types import SimpleNamespace

import pytest

from PiFinder import sys_utils
from PiFinder import indi_backlash_calibration as ibc
from PiFinder import mountcontrol_indi as mci
from PiFinder.mountcontrol_indi import (
    MountControlIndi,
    radec_separation_arcmin,
    shortest_ra_delta_deg,
)


pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def isolated_motion_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(mci.config.utils, "data_dir", tmp_path)
    monkeypatch.setattr(mci.config.utils, "runtime_dir", tmp_path)
    monkeypatch.setattr(mci, "STATUS_FILE", tmp_path / "mount_control_status.json")
    monkeypatch.setattr(
        sys_utils,
        "get_indi_profile_drivers",
        lambda **kwargs: {"profile": "", "drivers": []},
    )


class DummyMountControl(MountControlIndi):
    def __init__(self, shared_state=None):
        super().__init__(Queue(), Queue(), shared_state)
        self.applied_properties = []
        self.sync_calls = []
        self.goto_calls = []
        self.location_sync_calls = []
        self.mount_align_start_calls = []
        self.mount_align_accept_calls = []
        self.events = []

    def _apply_indi_properties(
        self,
        properties,
        success_state,
        success_message,
        failure_state,
    ):
        self.applied_properties.append(list(properties))
        return {"ok": True}

    def _apply_indi_backlash(self, backlash_ra, backlash_de):
        self.applied_properties.append(
            [
                f"LX200 OnStepX.Backlash.Backlash RA={backlash_ra}",
                f"LX200 OnStepX.Backlash.Backlash DEC={backlash_de}",
            ]
        )
        return {"ok": True}

    def sync_mount(self, ra_deg, dec_deg, sync_context=None):
        self.events.append(("sync_mount", ra_deg, dec_deg))
        self.sync_calls.append((ra_deg, dec_deg))
        return True

    def _sync_multipoint_location_time(self, session):
        self.events.append(("sync_location_time", True, True))
        self.location_sync_calls.append((True, True))
        session["location_time_synced"] = True
        return True

    def _read_current_position(self):
        return (10.0, 20.0)

    def _current_pifinder_pointing_for_align(self):
        return ("test", 10.0, 20.0)

    def start_mount_alignment_session(self, points):
        self.events.append(("start_mount_alignment_session", points))
        self.mount_align_start_calls.append(points)
        return True

    def accept_mount_alignment_point(self):
        self.events.append(("accept_mount_alignment_point",))
        self.mount_align_accept_calls.append(True)
        return True

    def _radec_to_altaz(self, ra_deg, dec_deg):
        return (45.0, 180.0)

    def goto_target(
        self,
        ra_deg,
        dec_deg,
        refine_after_goto=False,
        refine_accuracy_arcmin=None,
    ):
        self.goto_calls.append(
            (ra_deg, dec_deg, refine_after_goto, refine_accuracy_arcmin)
        )
        return True


class DummyCommandQueue:
    def __init__(self):
        self.commands = []

    def put(self, command):
        self.commands.append(command)


class DummyPointing:
    def __init__(self, ra, dec):
        self.RA = ra
        self.Dec = dec


class DummyAligned:
    def __init__(self, ra, dec):
        self.solve = DummyPointing(ra, dec)


class DummyPointingMatrix:
    def __init__(self, ra, dec):
        self.aligned = DummyAligned(ra, dec)


class DummySolution:
    def __init__(self, ra, dec, solve_time):
        self.pointing = DummyPointingMatrix(ra, dec)
        self.last_solve_success = solve_time


class DummySharedState:
    def __init__(self, solution):
        self._solution = solution

    def solution(self):
        return self._solution

    def location(self):
        return DummyLocation()

    def datetime(self):
        return datetime(2026, 9, 14, 13, tzinfo=timezone.utc)


class DummyLocation:
    lock = True
    lat = 37.52704
    lon = 127.10936
    altitude = 30


class DummySharedStateWithLocation:
    def location(self):
        return DummyLocation()

    def datetime(self):
        return "2026-07-01T14:45:00+00:00"


class DummyConnectedMount(MountControlIndi):
    def __init__(self):
        super().__init__(Queue(), Queue(), None)
        self.client = DummyIndiClient()
        self.device = DummyIndiDevice()
        self.connected = True
        self.statuses = []
        self.accept_goto_target = True
        self.auto_ack_guide = True

    def _set_guide_rate(self, rate):
        accepted = super()._set_guide_rate(rate)
        if accepted and self.auto_ack_guide:
            self.receive_sync_property(
                "GUIDE_RATE",
                "ok",
                {"GUIDE_RATE_WE": rate, "GUIDE_RATE_NS": rate},
                self._client_generation,
            )
        return accepted

    def _write_controller_status(self, state, message="", **extra):
        self.statuses.append((state, message, self._status_fields(state, **extra)))

    def _goto_target_accepted(self, ra_deg, dec_deg):
        return self.accept_goto_target


class DummyIndiDevice:
    def getDeviceName(self):
        return "LX200 OnStep"

    def isConnected(self):
        return True


class DummyIndiClient:
    def __init__(self):
        self.switches = []
        self.numbers = []

    def isServerConnected(self):
        return True

    def set_switch(self, device, property_name, element_name):
        self.switches.append((device.getDeviceName(), property_name, element_name))
        return True

    def set_number(self, device, property_name, values):
        self.numbers.append((device.getDeviceName(), property_name, dict(values)))
        return True


def _verified_goto_test_mount(monkeypatch):
    mount = DummyConnectedMount()
    mount.moves = []
    monkeypatch.setattr(
        mount, "goto_target", lambda ra, dec: mount.moves.append((ra, dec)) or True
    )
    command = {
        "type": "sync_and_goto",
        "request_id": "first",
        "sync_ra": 132.0,
        "sync_dec": 49.5,
        "ra": 140.0,
        "dec": 45.0,
        "origin": "pifinder_goto",
    }
    return mount, command


def _sync_ack(mount, name, values, state="ok", generation=None):
    mount.receive_sync_property(
        name,
        state,
        values,
        mount._client_generation if generation is None else generation,
    )
    mount._check_pending_sync_goto()


def _sync_limit_test_mount(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    limits = {"minAlt": -10.0, "maxAlt": 85.0}
    monkeypatch.setattr(
        mount,
        "_limit_numbers",
        lambda name: limits if name == "Slew elevation Limit" else {},
    )
    monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "nNpHvAo160")
    monkeypatch.setattr(
        mount,
        "_shared_location_time_values",
        lambda: (
            37.53333333333333,
            127.115,
            0,
            datetime(2026, 10, 11, 1, 7, 21, tzinfo=timezone.utc),
        ),
    )
    # Reproduce the indoor failure: the old frame is below -10 degrees;
    # the MFNavis sync coordinate and target are above the horizon.
    monkeypatch.setattr(
        mount, "_read_cached_current_position", lambda **kwargs: (0.0, 0.0)
    )
    monkeypatch.setattr(mount, "_apply_indi_properties", lambda *args: {"ok": True})
    return mount, command


@pytest.mark.parametrize(
    "origin", ["pifinder_goto", "imu_goto_fallback", "tracking_recovery"]
)
def test_mfnavis_limits_wait_for_sync_ack_before_tracking_and_goto(monkeypatch, origin):
    mount, command = _sync_limit_test_mount(monkeypatch)
    assert "altitude -49.53" in mount._motion_limit_reason()
    mount.handle_command({**command, "origin": origin})
    mount._check_motion_limits()
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    mount._check_motion_limits()
    # Outgoing cache writes, Busy and mismatching replies do not establish
    # the coordinate frame or allow tracking to start.
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5}, state="busy")
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 0.0, "DEC": 0.0})
    assert not getattr(mount, "_motion_limit", {}).get("latched")
    assert not any(s[2] == "TRACK_ON" for s in mount.client.switches)
    assert mount.moves == []
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5})
    mount._check_motion_limits()
    assert not getattr(mount, "_motion_limit", {}).get("latched")
    assert mount._sync_goto_status["state"] == "waiting_slew_mode"
    assert any(s[2] == "TRACK_ON" for s in mount.client.switches)
    # The real GoTo guard sees the driver's now-synchronized live position.
    monkeypatch.setattr(
        mount, "_read_cached_current_position", lambda **kwargs: (132.0, 49.5)
    )
    monkeypatch.setattr(
        mount, "goto_target", MountControlIndi.goto_target.__get__(mount)
    )
    _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
    assert mount._sync_goto_status["state"] == "goto_sent"
    assert mount.client.numbers[-1][2] == {"RA": 140.0 / 15.0, "DEC": 45.0}
    # Once the verified transaction ends, normal current-position guarding resumes.
    monkeypatch.setattr(
        mount, "_read_cached_current_position", lambda **kwargs: (0.0, 0.0)
    )
    mount._check_motion_limits()
    assert mount._motion_limit["latched"]


@pytest.mark.parametrize("unsafe", ["current", "target"])
def test_sync_ack_checks_both_limits_before_enabling_tracking(monkeypatch, unsafe):
    mount, command = _sync_limit_test_mount(monkeypatch)
    if unsafe == "current":
        command.update(sync_ra=0.0, sync_dec=0.0)
    else:
        command.update(ra=0.0, dec=0.0)
    assert mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    _sync_ack(
        mount,
        "EQUATORIAL_EOD_COORD",
        {
            "RA": command["sync_ra"] / 15.0,
            "DEC": command["sync_dec"],
        },
    )
    assert mount._motion_limit["latched"]
    assert mount._pending_sync_goto is None
    assert mount._sync_goto_status["state"] == "failed"
    assert not any(s[2] in {"TRACK_ON", "SLEW"} for s in mount.client.switches)
    assert mount.moves == []


@pytest.mark.parametrize(
    "stage", ["before", "waiting_sync_mode", "waiting_sync_coordinates"]
)
def test_controller_limit_still_stops_mfnavis_before_sync(monkeypatch, stage):
    mount, command = _sync_limit_test_mount(monkeypatch)
    if stage != "before":
        assert mount.begin_sync_and_goto(command)
        if stage == "waiting_sync_coordinates":
            _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "nNpHvAo163")
    if stage == "before":
        mount.handle_command(command)
    else:
        mount._check_motion_limits()
    assert mount._motion_limit["latched"]
    assert "hardware limit switch" in mount._motion_limit["message"]
    assert mount._pending_sync_goto is None
    assert mount.moves == []
    assert not any(s[2] in {"TRACK_ON", "SLEW"} for s in mount.client.switches)


def test_direct_goto_keeps_pre_motion_coordinate_limit_check(monkeypatch):
    mount, _ = _sync_limit_test_mount(monkeypatch)
    mount.handle_command({"type": "goto_target", "ra": 140.0, "dec": 45.0})
    assert mount._motion_limit["latched"]
    assert mount.moves == []


def test_sync_goto_requires_new_mode_coordinate_and_slew_ack(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    # Previously cached successful values cannot satisfy this new request.
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5})
    assert mount.begin_sync_and_goto(command)
    mount._check_pending_sync_goto()
    assert mount.client.numbers == []
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True}, state="busy")
    _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
    assert mount.client.numbers == []
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    assert len(mount.client.numbers) == 1
    assert mount.moves == []
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5}, state="busy")
    assert mount._coordinate_sync is None
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 1.0, "DEC": 49.5})
    assert mount.moves == []
    assert mount._coordinate_sync is None
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5})
    assert mount._coordinate_sync["synced"] is True
    assert mount._sync_goto_status["verified_error_arcmin"] < 0.001
    assert mount.moves == []
    _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
    assert mount.moves == [(140.0, 45.0)]
    assert mount._sync_goto_status["state"] == "goto_sent"
    mount._check_pending_sync_goto()
    assert len(mount.moves) == 1


def test_sync_goto_disables_old_guide_and_waits_for_inflight_pulse(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount._guide_correction_enabled = True
    mount._guide_correction_target = (10.0, 20.0)
    mount._guide_pulse_until = 1003.0
    assert mount.begin_sync_and_goto(command)
    assert mount._guide_correction_enabled is False
    assert mount._sync_goto_status["state"] == "waiting_guide_idle"
    assert mount.client.switches == []
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    assert mount.client.numbers == []
    clock[0] = 1003.1
    mount._check_pending_sync_goto()
    assert mount._sync_goto_status["state"] == "waiting_sync_mode"
    assert mount.client.switches[-1][1:] == ("ON_COORD_SET", "SYNC")
    mount._check_pending_sync_goto()
    assert mount.client.numbers == []  # The pre-drain mode ACK is stale.
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5})
    _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
    assert mount.moves == [(140.0, 45.0)]
    assert mount._guide_correction_enabled is False


@pytest.mark.parametrize("cancel", ["stop", "timeout", "disconnect"])
def test_sync_goto_pulse_wait_can_be_canceled(monkeypatch, cancel):
    mount, command = _verified_goto_test_mount(monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount._guide_pulse_until = 1003.0
    assert mount.begin_sync_and_goto(command)
    assert mount._sync_goto_status["state"] == "waiting_guide_idle"
    if cancel == "stop":
        monkeypatch.setattr(mount, "_apply_indi_properties", lambda *args: True)
        mount.stop_mount()
    elif cancel == "disconnect":
        mount.mark_disconnected("test")
    else:
        clock[0] = mount._pending_sync_goto["deadline"]
        mount._check_pending_sync_goto()
    clock[0] = 1010.0
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    assert mount._pending_sync_goto is None
    assert mount._sync_goto_status["state"] == "failed"
    assert mount.client.switches == []
    assert mount.moves == []


@pytest.mark.parametrize(
    "failure", ["alert", "timeout", "disconnect", "stop", "manual", "exception"]
)
def test_pending_sync_failure_or_cancel_never_sends_target(monkeypatch, failure):
    mount, command = _verified_goto_test_mount(monkeypatch)
    assert mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    if failure == "alert":
        _sync_ack(
            mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5}, state="alert"
        )
    elif failure == "timeout":
        mount._pending_sync_goto["deadline"] = 0.0
        mount._check_pending_sync_goto()
    elif failure == "disconnect":
        mount.mark_disconnected("test")
    elif failure in {"stop", "manual"}:
        monkeypatch.setattr(mount, "_apply_indi_properties", lambda *args: True)
        if failure == "stop":
            mount.stop_mount()
        else:
            mount.manual_move("north")
    else:
        monkeypatch.setattr(
            mount,
            "_record_coordinate_sync",
            lambda *args: (_ for _ in ()).throw(RuntimeError("test")),
        )
        _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5})
    assert mount._pending_sync_goto is None
    assert mount._sync_goto_status["state"] == "failed"
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5})
    _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
    assert mount.moves == []


def test_sync_goto_disconnect_before_sync_mode_cancels_move(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    mount._pending_sync_goto = command
    mount.client = None

    assert not mount._request_sync_goto_mode(command)
    assert mount._pending_sync_goto is None
    assert mount._sync_goto_status["state"] == "failed"
    assert "disconnected" in mount._sync_goto_status["reason"]
    assert mount.moves == []


def test_sync_goto_initial_send_exception_cancels_late_ack(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)

    def failing_send(*args):
        raise RuntimeError("send failed")

    monkeypatch.setattr(mount.client, "set_switch", failing_send)
    assert not mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5})
    _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
    assert mount._pending_sync_goto is None
    assert mount._sync_goto_status["state"] == "failed"
    assert mount.moves == []


def test_sync_goto_stop_after_coordinates_verified_cancels_move(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    assert mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5})
    assert mount._pending_sync_goto["stage"] == "waiting_slew_mode"
    monkeypatch.setattr(mount, "_apply_indi_properties", lambda *args: True)
    mount.stop_mount()
    _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
    assert mount.moves == []
    assert mount._sync_goto_status["state"] == "failed"


def test_sync_goto_ignores_previous_connection_ack(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    assert mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True}, generation=-1)
    assert mount.client.numbers == []


def test_sync_goto_accepts_ra_wrap_within_readback_tolerance(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    command.update(sync_ra=359.999, sync_dec=20.0)
    assert mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 0.00001, "DEC": 20.0})
    assert mount._pending_sync_goto["stage"] == "waiting_slew_mode"


@pytest.mark.skipif(mci.PyIndi is None, reason="requires installed INDI bindings")
def test_real_indi_local_switch_mutation_is_not_a_driver_ack(monkeypatch):
    indi = mci.PyIndi
    receipts = []
    owner = SimpleNamespace(
        _indi_device_name=lambda: "LX200 OnStepX",
        receive_sync_property=lambda *args: receipts.append(args),
        receive_current_position=lambda *args: None,
    )
    client = mci.PiFinderIndiClient(owner, generation=7)
    prop = indi.PropertySwitch(2)
    prop.setDeviceName("LX200 OnStepX")
    prop.setName("ON_COORD_SET")
    prop.setState(indi.IPS_OK)
    prop[0].setName("SYNC")
    prop[1].setName("SLEW")
    device = SimpleNamespace(getSwitch=lambda _: prop)
    monkeypatch.setattr(client, "_wait_for_property", lambda *args: True)
    monkeypatch.setattr(client, "sendNewSwitch", lambda _: None)
    assert client.set_switch(device, "ON_COORD_SET", "SYNC")
    assert receipts == []
    client.updateProperty(prop)
    assert receipts == [("ON_COORD_SET", "ok", {"SYNC": True, "SLEW": False}, 7)]
    prop.setDeviceName("Other telescope")
    client.updateProperty(prop)
    assert len(receipts) == 1


@pytest.mark.skipif(mci.PyIndi is None, reason="requires installed INDI bindings")
def test_real_indi_number_callback_snapshots_values_and_state():
    indi = mci.PyIndi
    receipts = []
    owner = SimpleNamespace(
        _indi_device_name=lambda: "LX200 OnStepX",
        receive_sync_property=lambda *args: receipts.append(args),
        receive_current_position=lambda *args: None,
    )
    client = mci.PiFinderIndiClient(owner, generation=7)
    prop = indi.PropertyNumber(2)
    prop.setDeviceName("LX200 OnStepX")
    prop.setName("EQUATORIAL_EOD_COORD")
    prop.setState(indi.IPS_BUSY)
    prop[0].setName("RA")
    prop[0].setValue(8.8)
    prop[1].setName("DEC")
    prop[1].setValue(49.5)
    client.updateProperty(prop)
    prop[0].setValue(1.0)
    assert receipts == [("EQUATORIAL_EOD_COORD", "busy", {"RA": 8.8, "DEC": 49.5}, 7)]


@pytest.mark.skipif(mci.PyIndi is None, reason="requires installed INDI bindings")
def test_late_indi_property_callback_tolerates_removed_owner(caplog):
    client = mci.PiFinderIndiClient()
    del client.mount_control  # SWIG can dispatch after Python state teardown.
    prop = SimpleNamespace(getName=lambda: "OnStep Status")
    client.updateProperty(prop)
    client.serverDisconnected(0)
    assert not caplog.records


def test_close_indi_client_detaches_before_native_disconnect():
    mount = DummyConnectedMount()
    generation = mount._client_generation
    client = SimpleNamespace(mount_control=mount)

    def disconnect():
        assert client.mount_control is None
        assert mount._client_generation > generation
        assert mount.client is None and mount.device is None

    client.disconnectServer = disconnect
    mount.client = client
    mount._close_indi_client()
    assert not mount.connected


def test_manual_motion_deadman_sends_stop_after_expired_lease():
    mount = DummyMountControl()

    assert mount.manual_move("north", lease_seconds=0.3)
    mount._manual_motion_deadline = time.monotonic() - 0.01
    mount._check_manual_motion_deadline()

    assert mount._manual_motion_direction is None
    assert all("=Off" in prop for prop in mount.applied_properties[-1])
    assert not any("ABORT" in prop for prop in mount.applied_properties[-1])


def test_manual_motion_keepalive_extends_matching_motion():
    mount = DummyMountControl()

    assert mount.manual_move("east", lease_seconds=0.3)
    original_deadline = mount._manual_motion_deadline
    assert mount.manual_motion_keepalive("east", lease_seconds=1.2)

    assert mount._manual_motion_deadline is not None
    assert original_deadline is not None
    assert mount._manual_motion_deadline > original_deadline


@pytest.mark.parametrize("direction", mci.MANUAL_MOTION_PROPERTIES)
def test_long_manual_hold_renews_firmware_and_stops_when_input_is_lost(
    monkeypatch, direction
):
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyMountControl()
    assert mount.manual_move(direction)
    starts = len(mount.applied_properties)
    expected = [
        mount._indi_property_on(name)
        for name in mci.MANUAL_MOTION_PROPERTIES[direction]
    ]
    # Firmware expires a manual start after 5 s when soft limits are not ready.
    firmware_deadline = clock[0] + 5.0
    for tick in range(1, 76):
        clock[0] = 100.0 + tick * 0.4
        assert clock[0] < firmware_deadline
        previous = len(mount.applied_properties)
        assert mount.manual_motion_keepalive(direction)
        mount._check_manual_motion_deadline()
        assert mount._manual_motion_direction == direction
        if len(mount.applied_properties) > previous:
            assert mount.applied_properties[-1] == expected
            firmware_deadline = clock[0] + 5.0
    assert len(mount.applied_properties) > starts + 20
    assert mount._manual_motion_started_at == 100.0
    # Losing the input stops axes even after a hold longer than the old 10 s cap.
    clock[0] += 1.3
    mount._check_manual_motion_deadline()
    assert mount._manual_motion_direction is None
    assert all("=Off" in prop for prop in mount.applied_properties[-1])
    calls = len(mount.applied_properties)
    assert not mount.manual_motion_keepalive(direction)
    assert len(mount.applied_properties) == calls


def test_repeated_manual_start_keeps_the_hold_and_speed(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyMountControl()
    assert mount.manual_move("northwest")
    monkeypatch.setattr(
        mount, "_reassert_slew_rate", lambda: pytest.fail("hold rewrote speed")
    )
    for tick in range(1, 51):
        clock[0] = 100.0 + tick * 0.4
        if tick % 20 == 0:
            assert mount.manual_move("northwest")
        else:
            assert mount.manual_motion_keepalive("northwest")
    assert mount._manual_motion_started_at == 100.0


def test_late_keepalive_cannot_renew_expired_motion(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyMountControl()
    assert mount.manual_move("east")
    deadline = mount._manual_motion_deadline
    calls = len(mount.applied_properties)
    clock[0] += 1.3
    assert not mount.manual_motion_keepalive("east")
    assert mount._manual_motion_deadline == deadline
    assert len(mount.applied_properties) == calls


def test_failed_firmware_refresh_does_not_extend_input_lease(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyConnectedMount()
    monkeypatch.setattr(mount, "_apply_indi_properties", lambda *args: True)
    monkeypatch.setattr(mount, "_publish_manual_motion_progress", lambda **kw: None)
    assert mount.manual_move("east")
    deadline = mount._manual_motion_deadline
    monkeypatch.setattr(mount.client, "set_switch", lambda *args: False)
    clock[0] += 1.0
    assert not mount.manual_motion_keepalive("east")
    assert mount._manual_motion_deadline == deadline


@pytest.mark.parametrize("tracking", [False, True])
def test_direction_release_preserves_tracking_without_global_abort(
    monkeypatch, tracking
):
    mount = DummyMountControl()
    monkeypatch.setattr(mount, "_cached_tracking_enabled", lambda: tracking)
    assert mount.manual_move("northeast")
    assert mount.stop_mount()
    stops = mount.applied_properties[-1]
    assert len(stops) == 2
    assert all("TELESCOPE_MOTION_" in prop and "=Off" in prop for prop in stops)
    assert not any("TRACK_STATE" in prop or "ABORT" in prop for prop in stops)


def test_failed_axis_stop_falls_back_to_abort_and_restores_tracking(monkeypatch):
    mount = DummyMountControl()
    assert mount.manual_move("north")
    monkeypatch.setattr(mount, "_cached_tracking_enabled", lambda: True)
    events = []

    def apply(properties, *args):
        events.append(properties)
        return "ABORT" in properties[0]

    monkeypatch.setattr(mount, "_apply_indi_properties", apply)
    monkeypatch.setattr(
        mount, "set_tracking", lambda enabled: events.append(enabled) or True
    )
    assert mount.stop_mount()
    assert "MOTION_NS" in events[0][0]
    assert "ABORT" in events[1][0]
    assert events[2] is True
    assert mount._manual_motion_direction is None


@pytest.mark.parametrize("manual", [False, True])
def test_explicit_stop_disables_native_tracking_and_pending_corrections(
    monkeypatch, manual
):
    mount = DummyMountControl()
    if manual:
        assert mount.manual_move("north")
    monkeypatch.setattr(mount, "_cached_tracking_enabled", lambda: True)
    tracking = []
    monkeypatch.setattr(
        mount, "set_tracking", lambda enabled: tracking.append(enabled) or True
    )
    mount._guide_correction_enabled = True
    mount._pending_goto_refine = {"target_ra": 10.0, "target_dec": 20.0}
    mount._pending_guide_rate = {"requested": 1.0}
    mount._track_freq_target_hz = 60.2
    mount._track_freq_label = "Saturn"

    mount.handle_command({"type": "stop_movement", "stop_tracking": True})

    assert tracking == [False]
    assert "TELESCOPE_ABORT_MOTION.ABORT=On" in mount.applied_properties[-1][0]
    assert mount._manual_motion_direction is None
    assert mount._guide_correction_enabled is False
    assert mount._pending_goto_refine is None
    assert mount._pending_guide_rate is None
    assert mount._track_freq_target_hz is None
    assert mount._track_freq_label == ""
    frequency_writes = []
    monkeypatch.setattr(mount, "_write_track_frequency", frequency_writes.append)
    mount.connected = True
    mount._track_freq_last_assert_at = -float("inf")
    mount._reassert_track_frequency()
    assert not frequency_writes


def test_explicit_stop_does_not_report_success_when_tracking_off_fails(monkeypatch):
    mount = DummyMountControl()
    console = []
    monkeypatch.setattr(mount, "_console", console.append)
    monkeypatch.setattr(mount, "set_tracking", lambda enabled: False)

    assert not mount.stop_mount(stop_tracking=True)
    assert "INDI mount\nstopped" not in console


@pytest.mark.parametrize("abort_ok", [True, False])
def test_only_unrecovered_stop_failure_requires_error_dialog(monkeypatch, abort_ok):
    from queue import Queue as LocalQueue

    from PiFinder.operation_errors import requires_error_dialog

    mount = DummyMountControl()
    assert mount.manual_move("north")
    monkeypatch.setattr(mount, "_cached_tracking_enabled", lambda: False)
    monkeypatch.setattr(
        mount,
        "_apply_indi_properties",
        MountControlIndi._apply_indi_properties.__get__(mount),
    )
    monkeypatch.setattr(
        "PiFinder.mountcontrol_indi.sys_utils.apply_indi_onstep_properties",
        lambda properties, **kwargs: {
            "ok": abort_ok and "ABORT" in properties[0],
            "stderr": "Driver rejected stop",
        },
    )
    # This test stays in one process; avoid racing multiprocessing's feeder
    # thread when inspecting the alerts immediately after stop_mount().
    alerts = LocalQueue()
    mount.error_notifier.queue = alerts
    assert mount.stop_mount() is abort_ok
    first = alerts.get_nowait()
    assert first["code"] == "axis_stop_failed"
    assert not requires_error_dialog(first)
    if abort_ok:
        assert alerts.empty()
    else:
        assert requires_error_dialog(alerts.get_nowait())


def test_manual_motion_keepalive_ignores_other_direction():
    mount = DummyMountControl()

    assert mount.manual_move("east", lease_seconds=0.3)
    original_deadline = mount._manual_motion_deadline
    assert not mount.manual_motion_keepalive("west", lease_seconds=1.2)

    assert mount._manual_motion_deadline == original_deadline


def test_manual_motion_east_west_are_reversed_for_onstep_guide_axis():
    mount = DummyMountControl()

    assert mount.manual_move("east", lease_seconds=0.3)
    assert any(
        "TELESCOPE_MOTION_WE.MOTION_WEST=On" in prop
        for prop in mount.applied_properties[-1]
    )

    assert mount.manual_move("west", lease_seconds=0.3)
    assert any(
        "TELESCOPE_MOTION_WE.MOTION_EAST=On" in prop
        for prop in mount.applied_properties[-1]
    )


def test_manual_motion_publishes_mount_readback_while_active(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]
    positions = [(101.25, -12.5), (101.5, -12.4)]
    cached_reads = []

    def fake_monotonic():
        return clock[0]

    def fake_apply(properties, success_state, success_message, failure_state):
        return True

    def fake_cached_position(write_status=True):
        cached_reads.append(write_status)
        position = positions[min(len(cached_reads) - 1, len(positions) - 1)]
        mount.current_ra, mount.current_dec = position
        return position

    monkeypatch.setattr(mci.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(mount, "_apply_indi_properties", fake_apply)
    monkeypatch.setattr(mount, "_read_cached_current_position", fake_cached_position)

    assert mount.manual_move("north", lease_seconds=1.2)

    assert cached_reads == [False]
    assert mount.statuses[-1][0] == "manual_motion"
    assert mount.statuses[-1][1] == "Manual north motion in progress"
    assert mount.statuses[-1][2]["manual_motion_direction"] == "north"
    assert mount.statuses[-1][2]["manual_motion_origin"] == "user"
    assert mount.statuses[-1][2]["mount_motion_active"] is True
    assert mount.statuses[-1][2]["mount_motion_type"] == "manual"
    assert mount.statuses[-1][2]["mount_readback_priority"] is True
    assert mount.statuses[-1][2]["ra"] == 101.25
    assert mount.statuses[-1][2]["dec"] == -12.5

    clock[0] += mci.POSITION_STATUS_MIN_INTERVAL + 0.1
    mount._publish_manual_motion_progress()

    assert cached_reads == [False, False]
    assert mount.statuses[-1][0] == "manual_motion"
    assert mount.statuses[-1][2]["ra"] == 101.5
    assert mount.statuses[-1][2]["dec"] == -12.4
    assert mount.statuses[-1][2]["mount_motion_active"] is True
    assert mount.statuses[-1][2]["mount_motion_type"] == "manual"
    assert mount.statuses[-1][2]["mount_readback_priority"] is True


def test_set_backlash_sends_indi_backlash_properties():
    mount = DummyMountControl()

    assert mount.set_backlash(12, 34)

    assert any(
        "Backlash.Backlash RA=12" in prop for prop in mount.applied_properties[-1]
    )
    assert any(
        "Backlash.Backlash DEC=34" in prop for prop in mount.applied_properties[-1]
    )
    assert mount.backlash_ra == 12
    assert mount.backlash_de == 34


def test_auto_backlash_requires_solved_pointing():
    mount = DummyMountControl(shared_state=object())
    mount._current_solved_pointing = lambda **kwargs: None

    assert not mount.auto_calculate_backlash()

    assert mount._backlash_auto is not None
    assert mount._backlash_auto["auto_mode"] == ibc.BACKLASH_AUTO_MODE_COMPASS_GOTO
    assert mount._backlash_auto["state"] == "waiting_for_solved"


def test_auto_backlash_uses_solved_goto_loop():
    mount = DummyMountControl(shared_state=object())
    mount._current_solved_pointing = lambda **kwargs: {
        "ra": 10.0,
        "dec": 20.0,
        "timestamp": time.time(),
        "source": "solve",
    }
    tracking_writes = []
    mount.connect = lambda: True
    mount.stop_mount = lambda: True
    mount._read_tracking_enabled = lambda: True
    mount.set_tracking = lambda enabled: tracking_writes.append(enabled) or True

    assert mount.auto_calculate_backlash(mode="compass_goto_loop")

    assert mount._backlash_auto is not None
    assert mount._backlash_auto["axis"] == "Mount frame"
    assert mount._backlash_auto["auto_mode"] == ibc.BACKLASH_AUTO_MODE_COMPASS_GOTO
    assert mount._backlash_auto["state"] == "ready"
    assert mount._backlash_auto["repeats"] == ibc.BACKLASH_COMPASS_GOTO_REPEATS
    assert mount._backlash_auto["solved_status"]["valid"] is True
    assert mount._backlash_auto["original_tracking"] is True
    assert tracking_writes == [False]


def test_auto_backlash_accepts_repeat_count():
    mount = DummyMountControl(shared_state=object())
    calls = {}

    def fake_start(repeats=ibc.BACKLASH_COMPASS_GOTO_REPEATS, offset_deg=2.0):
        calls["repeats"] = repeats
        calls["offset_deg"] = offset_deg
        return True

    mount.start_backlash_compass_goto_loop = fake_start

    assert mount.auto_calculate_backlash(mode="compass_goto_loop", repeats="7")

    assert calls["repeats"] == 7


def test_backlash_stop_request_aborts_motion_test(monkeypatch, tmp_path):
    stop_request = tmp_path / "mount_control_stop_request.json"
    stop_request.write_text(json.dumps({"requested_at": 1234.0}), encoding="utf-8")
    monkeypatch.setattr(mci, "STOP_REQUEST_FILE", stop_request)
    mount = DummyMountControl(shared_state=object())
    mount._backlash_auto = {
        "auto_mode": ibc.BACKLASH_AUTO_MODE_COMPASS_GOTO,
        "state": "running",
    }
    stop_calls = []
    tracking_writes = []
    mount.stop_mount = lambda: stop_calls.append(True) or True
    mount.set_tracking = lambda enabled: tracking_writes.append(enabled) or True

    assert mount._abort_backlash_if_requested("test phase")

    assert stop_calls == [True]
    assert tracking_writes == [False]
    assert mount._backlash_auto["state"] == "stopped"
    assert "test phase" in mount._backlash_auto["message"]
    assert not stop_request.exists()


def test_backlash_goto_wait_requires_target_reached(monkeypatch):
    mount = DummyMountControl(shared_state=object())
    clock = [0.0]
    stop_calls = []

    def fake_monotonic():
        clock[0] += 1.0
        return clock[0]

    monkeypatch.setattr(mci.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(mci.time, "sleep", lambda seconds: None)
    mount._backlash_auto = {}
    mount._indi_mount_is_busy = lambda: False
    mount._read_current_position = lambda: (0.0, 0.0)
    mount.stop_mount = lambda: stop_calls.append(True) or True

    assert not mount._goto_target_and_wait(30.0, 30.0, "blocked", timeout=2.0)

    assert stop_calls == [True]
    assert mount._backlash_auto["state"] == "failed"
    assert "target was not reached" in mount._backlash_auto["message"]


def test_backlash_goto_waits_for_onstep_final_no_goto(monkeypatch):
    mount = DummyMountControl(shared_state=object())
    clock = [0.0]
    onstep_states = [False, True, True, True]

    def fake_monotonic():
        return clock[0]

    def fake_sleep(seconds):
        clock[0] += seconds

    def fake_onstep_complete():
        return onstep_states.pop(0) if onstep_states else True

    monkeypatch.setattr(mci.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(mci.time, "sleep", fake_sleep)
    mount._backlash_auto = {}
    mount._indi_mount_is_busy = lambda: False
    mount._read_current_position = lambda: (30.0, 30.0)
    monkeypatch.setattr(mount, "_onstep_goto_complete", fake_onstep_complete)

    assert mount._goto_target_and_wait(30.0, 30.0, "settle", timeout=10.0)

    assert clock[0] >= mci.GOTO_COMPLETE_STABLE_SECONDS
    assert mount._backlash_auto["state"] == "running"


def test_compass_goto_loop_records_initial_offset_and_repeats():
    mount = DummyMountControl(shared_state=object())
    mount._backlash_auto = {
        "auto_mode": ibc.BACKLASH_AUTO_MODE_COMPASS_GOTO,
        "repeats": 2,
        "offset_deg": 3.0,
    }
    current_position = [10.0, 20.0]
    goto_calls = []

    mount.connect = lambda: True
    mount._current_solved_pointing = lambda **kwargs: {
        "ra": current_position[0],
        "dec": current_position[1],
        "timestamp": time.time(),
        "source": "solve",
    }
    mount._wait_for_solved_pointing = (
        lambda label,
        min_timestamp=None,
        timeout=ibc.BACKLASH_SOLVED_WAIT_SECONDS: mount._current_solved_pointing()
    )
    mount._home_park_status_fields = lambda: {"park_state": "Unparked"}
    mount._read_tracking_enabled = lambda: False
    mount._read_current_position = lambda: (current_position[0], current_position[1])
    mount._backlash_mount_model = lambda: "eq"
    mount.set_tracking = lambda enabled: True
    mount.sync_mount = (
        lambda ra, dec: current_position.__setitem__(slice(None), [ra % 360.0, dec])
        or True
    )
    mount.stop_mount = lambda: True
    mount._backlash_cancelable_sleep = lambda seconds, label: True

    def fake_goto(
        ra_deg, dec_deg, phase_label, timeout=ibc.BACKLASH_AUTO_GOTO_TIMEOUT_SECONDS
    ):
        goto_calls.append((phase_label, round(ra_deg % 360.0, 3), round(dec_deg, 3)))
        current_position[0] = ra_deg % 360.0
        current_position[1] = dec_deg
        return True

    mount._goto_target_and_wait = fake_goto

    assert mount.continue_backlash_compass_goto_loop()

    records = mount._backlash_auto["coordinate_records"]
    assert [record["label"] for record in records] == [
        "initial RA",
        "offset initial RA",
        "return 1 RA",
        "offset 1 RA",
        "return 2 RA",
        "offset 2 RA",
        "initial DEC",
        "offset initial DEC",
        "return 1 DEC",
        "offset 1 DEC",
        "return 2 DEC",
        "offset 2 DEC",
    ]
    assert goto_calls == [
        ("init RA", 7.0, 20.0),
        ("offset initial RA", 10.0, 20.0),
        ("return 1 RA", 7.0, 20.0),
        ("offset 1 RA", 10.0, 20.0),
        ("return 2 RA", 7.0, 20.0),
        ("offset 2 RA", 10.0, 20.0),
        ("init DEC", 10.0, 17.0),
        ("offset initial DEC", 10.0, 20.0),
        ("return 1 DEC", 10.0, 17.0),
        ("offset 1 DEC", 10.0, 20.0),
        ("return 2 DEC", 10.0, 17.0),
        ("offset 2 DEC", 10.0, 20.0),
    ]
    assert records[0]["mount_ra"] == 7.0
    assert records[0]["active_axis"] == "ra"
    assert records[6]["active_axis"] == "dec"
    assert records[-1]["mount_ra"] == 10.0
    assert records[-1]["mount_dec"] == 20.0
    assert mount.applied_properties == []
    assert records[0]["pifinder_solved_valid"] is True
    assert records[0]["pifinder_solved_source"] == "solve"
    analysis = mount._backlash_auto["directional_analysis"]
    assert len(analysis["legs"]) == 10
    assert analysis["direction_stats"]["offset"]["sample_count"] == 4
    assert analysis["direction_stats"]["return"]["sample_count"] == 4
    axis_direction_stats = analysis["axis_direction_stats"]
    assert axis_direction_stats["ra_positive"]["display_label"] == "RA+"
    assert axis_direction_stats["ra_positive"]["sample_count"] == 2
    assert axis_direction_stats["ra_negative"]["display_label"] == "RA-"
    assert axis_direction_stats["ra_negative"]["sample_count"] == 2
    assert axis_direction_stats["dec_positive"]["display_label"] == "DEC+"
    assert axis_direction_stats["dec_positive"]["sample_count"] == 2
    assert axis_direction_stats["dec_negative"]["display_label"] == "DEC-"
    assert axis_direction_stats["dec_negative"]["sample_count"] == 2
    assert mount._backlash_auto["state"] == "complete"


def test_backlash_goto_command_disables_tracking_after_goto(monkeypatch):
    mount = DummyMountControl(shared_state=object())
    monkeypatch.setattr(
        mount, "_backlash_cancelable_sleep", lambda seconds, label: True
    )
    goto_calls = []
    tracking_writes = []
    mount._backlash_auto = {}

    def fake_goto(
        ra_deg, dec_deg, phase_label, timeout=ibc.BACKLASH_AUTO_GOTO_TIMEOUT_SECONDS
    ):
        goto_calls.append((ra_deg, dec_deg, phase_label, timeout))
        return True

    mount._goto_target_and_wait = fake_goto
    mount._read_tracking_enabled = lambda: True
    mount.set_tracking = lambda enabled: tracking_writes.append(enabled) or True

    assert mount._backlash_goto_command_and_wait(
        {"target_ra": 12.3, "target_dec": -4.5},
        "goto phase",
        "ra",
    )
    assert goto_calls == [
        (12.3, -4.5, "goto phase", ibc.BACKLASH_COMPASS_GOTO_TIMEOUT_SECONDS)
    ]
    assert tracking_writes == [False]


def test_compass_goto_loop_plan_uses_altaz_offset_for_altaz_mount():
    mount = DummyMountControl(shared_state=object())
    mount._backlash_mount_model = lambda: "altaz"
    mount._radec_to_altaz = lambda ra, dec: (40.0, 50.0)

    def fake_altaz_to_radec(alt, az):
        return (az + 100.0, alt - 10.0)

    mount._altaz_to_radec = fake_altaz_to_radec

    plan = mount._compass_goto_loop_plan(10.0, 20.0, 3.0, active_axis="az")

    assert plan is not None
    assert plan["movement_frame"] == "altaz"
    assert plan["active_axis"] == "az"
    assert plan["start_altitude"] == 40.0
    assert plan["start_azimuth"] == 50.0
    assert plan["target_altitude"] == 40.0
    assert plan["target_azimuth"] == 53.0

    start_command = mount._compass_goto_loop_command(plan, "start")
    target_command = mount._compass_goto_loop_command(plan, "target")

    assert start_command["target_ra"] == 150.0
    assert start_command["target_dec"] == 30.0
    assert target_command["target_ra"] == 153.0
    assert target_command["target_dec"] == 30.0
    assert target_command["target_altitude"] == 40.0
    assert target_command["target_azimuth"] == 53.0

    alt_plan = mount._compass_goto_loop_plan(10.0, 20.0, 3.0, active_axis="alt")
    assert alt_plan is not None
    assert alt_plan["active_axis"] == "alt"
    assert alt_plan["target_altitude"] == 43.0
    assert alt_plan["target_azimuth"] == 50.0
    alt_target_command = mount._compass_goto_loop_command(alt_plan, "target")
    assert alt_target_command["target_ra"] == 150.0
    assert alt_target_command["target_dec"] == 33.0


def test_compass_goto_loop_analysis_uses_actual_pre_goto_mount_start():
    mount = DummyMountControl(shared_state=object())
    records = [
        {
            "sequence": 1,
            "label": "initial",
            "mount_ra": 100.0,
            "mount_dec": 10.0,
            "mount_altitude": 10.1,
            "mount_azimuth": 20.2,
            "pifinder_solved_ra": 101.0,
            "pifinder_solved_dec": 11.0,
            "pifinder_solved_altitude": 11.0,
            "pifinder_solved_azimuth": 21.0,
            "pifinder_solved_valid": True,
        },
        {
            "sequence": 2,
            "label": "offset initial",
            "mount_ra": 103.0,
            "mount_dec": 12.9,
            "mount_altitude": 12.9,
            "mount_azimuth": 23.1,
            "pifinder_solved_ra": 103.1,
            "pifinder_solved_dec": 13.1,
            "pifinder_solved_altitude": 13.1,
            "pifinder_solved_azimuth": 24.9,
            "pifinder_solved_valid": True,
            "command_start_ra": 100.0,
            "command_start_dec": 10.0,
            "command_start_altitude": 10.0,
            "command_start_azimuth": 20.0,
            "target_ra": 103.0,
            "target_dec": 13.0,
            "target_altitude": 13.0,
            "target_azimuth": 23.0,
            "movement_frame": "altaz",
        },
    ]

    analysis = mount._compass_goto_loop_directional_analysis(records)
    leg = analysis["legs"][0]

    assert leg["command_start_altitude"] == 10.0
    assert leg["command_start_azimuth"] == 20.0
    assert round(leg["mount_start_altitude"], 1) == 10.1
    assert round(leg["mount_start_azimuth"], 1) == 20.2
    assert round(leg["mount_delta_altitude"], 1) == 2.8
    assert round(leg["mount_delta_azimuth"], 1) == 2.9
    assert round(leg["pifinder_solved_delta_alt"], 1) == 2.1
    assert round(leg["pifinder_solved_delta_az"], 1) == 3.9
    assert leg["motion_difference_alt_arcsec"] == 2520
    assert leg["motion_difference_az_arcsec"] == -3600
    assert leg["motion_backlash_alt_arcsec"] == 2520
    assert leg["motion_backlash_az_arcsec"] == 3600


def test_compass_goto_loop_analysis_groups_altaz_values_by_axis_direction():
    mount = DummyMountControl(shared_state=object())
    records = [
        {
            "sequence": 1,
            "label": "initial",
            "mount_ra": 100.0,
            "mount_dec": 10.0,
            "mount_altitude": 10.0,
            "mount_azimuth": 20.0,
            "pifinder_solved_ra": 100.0,
            "pifinder_solved_dec": 10.0,
            "pifinder_solved_altitude": 10.0,
            "pifinder_solved_azimuth": 20.0,
            "pifinder_solved_valid": True,
        },
        {
            "sequence": 2,
            "label": "offset 1",
            "mount_ra": 103.0,
            "mount_dec": 13.0,
            "mount_altitude": 13.0,
            "mount_azimuth": 23.0,
            "pifinder_solved_ra": 102.9,
            "pifinder_solved_dec": 12.9,
            "pifinder_solved_altitude": 12.9,
            "pifinder_solved_azimuth": 22.8,
            "pifinder_solved_valid": True,
            "target_altitude": 13.0,
            "target_azimuth": 23.0,
            "movement_frame": "altaz",
        },
        {
            "sequence": 3,
            "label": "return 1",
            "mount_ra": 100.0,
            "mount_dec": 10.0,
            "mount_altitude": 10.0,
            "mount_azimuth": 20.0,
            "pifinder_solved_ra": 100.2,
            "pifinder_solved_dec": 10.2,
            "pifinder_solved_altitude": 10.2,
            "pifinder_solved_azimuth": 20.4,
            "pifinder_solved_valid": True,
            "target_altitude": 10.0,
            "target_azimuth": 20.0,
            "movement_frame": "altaz",
        },
    ]

    analysis = mount._compass_goto_loop_directional_analysis(records)
    axis_direction_stats = analysis["axis_direction_stats"]

    assert axis_direction_stats["alt_positive"]["display_label"] == "ALT+"
    assert axis_direction_stats["alt_positive"]["sample_count"] == 1
    assert axis_direction_stats["az_positive"]["display_label"] == "AZ+"
    assert axis_direction_stats["az_positive"]["sample_count"] == 1
    assert axis_direction_stats["alt_negative"]["display_label"] == "ALT-"
    assert axis_direction_stats["alt_negative"]["sample_count"] == 1
    assert axis_direction_stats["az_negative"]["display_label"] == "AZ-"
    assert axis_direction_stats["az_negative"]["sample_count"] == 1


def test_compass_backlash_filter_uses_middle_40_percent_mean():
    mount = DummyMountControl(shared_state=object())

    stats = mount._filter_compass_backlash_values(
        [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    )

    assert stats["values"] == [40, 50, 60, 70]
    assert stats["excluded_values"] == [10, 20, 30, 80, 90, 100]
    assert stats["trim_low_count"] == 3
    assert stats["trim_high_count"] == 3
    assert stats["trimmed_mean"] == 55.0


def test_compass_goto_loop_restores_tracking_after_test():
    mount = DummyMountControl(shared_state=object())
    mount._backlash_auto = {
        "auto_mode": ibc.BACKLASH_AUTO_MODE_COMPASS_GOTO,
        "repeats": 1,
        "offset_deg": 3.0,
    }
    current_position = [10.0, 20.0]
    tracking_writes = []
    goto_calls = []

    mount.connect = lambda: True
    mount._current_solved_pointing = lambda **kwargs: {
        "ra": current_position[0],
        "dec": current_position[1],
        "timestamp": time.time(),
        "source": "solve",
    }
    mount._wait_for_solved_pointing = (
        lambda label,
        min_timestamp=None,
        timeout=ibc.BACKLASH_SOLVED_WAIT_SECONDS: mount._current_solved_pointing()
    )
    mount._home_park_status_fields = lambda: {"park_state": "Unparked"}
    mount._read_tracking_enabled = lambda: True
    mount.set_tracking = lambda enabled: tracking_writes.append(enabled) or True
    mount._read_current_position = lambda: (current_position[0], current_position[1])
    mount._backlash_mount_model = lambda: "eq"
    mount.sync_mount = (
        lambda ra, dec: current_position.__setitem__(slice(None), [ra % 360.0, dec])
        or True
    )
    mount.stop_mount = lambda: True
    mount._backlash_cancelable_sleep = lambda seconds, label: True

    def fake_goto(
        ra_deg, dec_deg, phase_label, timeout=ibc.BACKLASH_AUTO_GOTO_TIMEOUT_SECONDS
    ):
        goto_calls.append((phase_label, round(ra_deg % 360.0, 3), round(dec_deg, 3)))
        current_position[0] = ra_deg % 360.0
        current_position[1] = dec_deg
        return True

    mount._goto_target_and_wait = fake_goto

    assert mount.continue_backlash_compass_goto_loop()

    assert len(goto_calls) == 8
    assert tracking_writes[:2] == [False, False]
    assert tracking_writes[-1] is True
    assert tracking_writes.count(False) == 10
    assert mount._backlash_auto["state"] == "complete"


def test_read_tracking_enabled_retries_after_empty_property_snapshot(monkeypatch):
    mount = DummyMountControl()
    snapshots = [
        {},
        {"LX200 OnStepX.TELESCOPE_TRACK_STATE.TRACK_OFF": "On"},
    ]

    def fake_get_properties(**kwargs):
        return snapshots.pop(0) if snapshots else {}

    monkeypatch.setattr(sys_utils, "get_indi_onstep_properties", fake_get_properties)
    monkeypatch.setattr(mci.time, "sleep", lambda seconds: None)

    assert mount._read_tracking_enabled() is False


def test_read_tracking_enabled_treats_onstep_idle_as_off(monkeypatch):
    mount = DummyMountControl()
    monkeypatch.setattr(mount, "_device_switch_on", lambda *args: None)
    monkeypatch.setattr(mount, "_read_tracking_enabled_from_properties", lambda: None)
    monkeypatch.setattr(
        mount,
        "_device_text_value",
        lambda property_name, element_name: "Idle"
        if property_name == "OnStep Status" and element_name == "Tracking"
        else "",
    )

    assert mount._read_tracking_enabled() is False


def test_set_tracking_accepts_desired_readback_after_command_failure(monkeypatch):
    mount = DummyMountControl()
    mount.connected = True
    mount._apply_indi_properties = lambda *args, **kwargs: False
    monkeypatch.setattr(mount, "_confirm_tracking_state", lambda enabled: not enabled)

    assert mount.set_tracking(False)
    assert mount.applied_properties == []


def test_multipoint_align_manual_start_selects_star_without_goto():
    mount = DummyMountControl()

    assert mount.start_multipoint_align("manual", 2, "Vega")

    assert mount._multipoint_align is not None
    assert mount._multipoint_align["active"]
    assert mount._multipoint_align["total_points"] == 2
    assert mount._multipoint_align["current_star"]["name"] == "Vega"
    assert mount._multipoint_align["state"] == "adjust"
    assert mount.goto_calls == []
    assert mount.mount_align_start_calls == []
    assert mount._multipoint_align["mount_align_started"] is False
    assert mount._multipoint_align["mount_align_deferred"] is True


def test_multipoint_align_explicit_goto_moves_to_selected_star():
    mount = DummyMountControl()

    assert mount.start_multipoint_align("manual", 2)
    assert mount.select_multipoint_align_star("Vega", goto=True)

    assert mount._multipoint_align is not None
    assert mount._multipoint_align["current_star"]["name"] == "Vega"
    assert mount.goto_calls[-1][0] == 279.234735
    assert mount.goto_calls[-1][1] == 38.783689


def test_multipoint_align_rejects_stars_above_overhead_limit():
    mount = DummyMountControl()
    mount._radec_to_altaz = lambda ra, dec: (85.0, 180.0)

    assert mount.start_multipoint_align("manual", 2)
    assert not mount.select_multipoint_align_star("Vega", goto=True)

    assert mount.goto_calls == []
    assert mount._multipoint_align is not None
    assert mount._multipoint_align["active"]
    assert mount._multipoint_align["state"] == "waiting"
    assert mount._multipoint_align["current_star"] is None
    assert "above" in mount._multipoint_align["message"]


def test_multipoint_align_goto_failure_clears_current_star():
    mount = DummyMountControl()
    mount.goto_target = lambda *args, **kwargs: False

    assert mount.start_multipoint_align("manual", 2)
    assert not mount.select_multipoint_align_star("Vega", goto=True)

    assert mount._multipoint_align is not None
    assert mount._multipoint_align["active"]
    assert mount._multipoint_align["state"] == "waiting"
    assert mount._multipoint_align["current_star"] is None
    assert "select another star" in mount._multipoint_align["message"]


def test_multipoint_align_clear_target_keeps_session_active():
    mount = DummyMountControl()

    assert mount.start_multipoint_align("manual", 2)
    assert mount.select_multipoint_align_star("Vega", goto=True)
    assert mount.clear_multipoint_align_target()

    assert mount._multipoint_align is not None
    assert mount._multipoint_align["active"]
    assert mount._multipoint_align["state"] == "waiting"
    assert mount._multipoint_align["current_star"] is None


def test_multipoint_align_confirm_advances_until_complete():
    mount = DummyMountControl()

    assert mount.start_multipoint_align("manual", 1)
    assert mount.select_multipoint_align_star("Altair", goto=True)
    assert mount.confirm_multipoint_align(source="web")

    assert mount.sync_calls == [(10.0, 20.0), (297.695827, 8.868322)]
    assert mount.mount_align_accept_calls == []
    assert mount._multipoint_align is not None
    assert not mount._multipoint_align["active"]
    assert mount._multipoint_align["state"] == "complete"
    assert mount._multipoint_align["completed_points"] == 1
    assert mount._multipoint_align["completed"][0]["mount_align_started"] is False
    assert mount._multipoint_align["completed"][0]["mount_align_command"] == "sync"


def test_multipoint_align_skysafari_confirm_requires_prior_goto_target():
    mount = DummyMountControl()

    assert mount.start_multipoint_align("manual", 1)
    assert not mount.confirm_multipoint_align(10.0, 20.0, source="skysafari")

    assert mount.sync_calls == [(10.0, 20.0)]
    assert mount.mount_align_accept_calls == []
    assert mount._multipoint_align is not None
    assert mount._multipoint_align["state"] == "failed"
    assert "GoTo" in mount._multipoint_align["message"]


def test_multipoint_align_syncs_location_time_and_large_mount_offset_before_start():
    mount = DummyMountControl()
    positions = [(50.0, -10.0), (10.0, 20.0), (10.0, 20.0)]
    mount._read_current_position = (
        lambda: positions.pop(0) if positions else (10.0, 20.0)
    )

    assert mount.start_multipoint_align("manual", 2)

    assert mount.location_sync_calls[-1] == (True, True)
    assert mount.sync_calls == [(10.0, 20.0)]
    assert mount.events == [
        ("sync_location_time", True, True),
        ("sync_mount", 10.0, 20.0),
    ]
    assert mount._multipoint_align is not None
    assert mount._multipoint_align["pifinder_mount_synced"] is True
    assert mount._multipoint_align["pifinder_mount_verified"] is True
    assert mount._multipoint_align["mount_align_started"] is False
    assert mount._multipoint_align["mount_align_deferred"] is True


def test_multipoint_align_defers_native_start_to_preserve_pifinder_sync():
    mount = DummyMountControl()

    assert mount.start_multipoint_align("manual", 2)

    assert mount.sync_calls == [(10.0, 20.0)]
    assert mount.mount_align_start_calls == []
    assert mount._multipoint_align is not None
    assert mount._multipoint_align["active"]
    assert mount._multipoint_align["mount_align_started"] is False
    assert mount._multipoint_align["mount_align_deferred"] is True
    assert "deferred" in mount._multipoint_align["mount_align_message"]


def test_multipoint_align_syncs_mount_to_pifinder_before_native_align_start():
    mount = DummyMountControl()

    assert mount.start_multipoint_align("manual", 2)

    assert mount.sync_calls == [(10.0, 20.0)]
    assert mount._multipoint_align is not None
    assert mount._multipoint_align["pifinder_mount_synced"] is True
    assert mount._multipoint_align["pifinder_mount_separation_arcmin"] == 0.0
    assert mount.events == [
        ("sync_location_time", True, True),
        ("sync_mount", 10.0, 20.0),
    ]


def test_multipoint_align_resets_stale_onstep_native_alignment(monkeypatch):
    mount = DummyMountControl()
    reset_calls = []

    monkeypatch.setattr(
        mount,
        "_onstep_connection_config",
        lambda: {
            "connection_type": "network",
            "network_host": "",
            "network_port": 9999,
            "serial_port": "",
            "serial_baud": 9600,
            "direct_location_time_sync": False,
        },
    )
    monkeypatch.setattr(mount, "_onstep_native_alignment_active", lambda: True)
    monkeypatch.setattr(mount, "disconnect", lambda: reset_calls.append("disconnect"))
    monkeypatch.setattr(mount, "connect", lambda: reset_calls.append("connect") or True)
    monkeypatch.setattr(
        sys_utils,
        "reset_onstep_alignment_exclusive",
        lambda **kwargs: reset_calls.append(kwargs) or {"ok": True},
    )

    assert mount.start_multipoint_align("manual", 2)

    assert reset_calls[0]["connection_type"] == "network"
    assert reset_calls[1:] == ["disconnect", "connect"]
    assert mount._multipoint_align is not None
    assert mount._multipoint_align["onstep_native_align_reset"] is True
    assert mount.sync_calls == [(10.0, 20.0)]


def test_multipoint_align_confirm_keeps_latest_selected_goto_target():
    mount = DummyMountControl()

    assert mount.start_multipoint_align("manual", 1)
    assert mount.select_multipoint_align_star("Vega", goto=True)
    assert mount.confirm_multipoint_align(10.0, 20.0, source="skysafari")

    assert mount.sync_calls == [(10.0, 20.0), (279.234735, 38.783689)]
    assert mount.mount_align_accept_calls == []
    assert mount._multipoint_align is not None
    assert mount._multipoint_align["completed"][0]["name"] == "Vega"


def test_multipoint_align_skysafari_goto_target_becomes_confirm_target():
    mount = DummyMountControl()

    assert mount.start_multipoint_align("manual", 1)
    assert mount.select_multipoint_align_target(10.0, 20.0, "SkySafari Target")
    assert mount.confirm_multipoint_align(99.0, -20.0, source="skysafari")

    assert mount.goto_calls[-1][0] == 10.0
    assert mount.goto_calls[-1][1] == 20.0
    assert mount.sync_calls == [(10.0, 20.0), (10.0, 20.0)]
    assert mount.mount_align_accept_calls == []
    assert mount._multipoint_align is not None
    assert mount._multipoint_align["completed"][0]["name"] == "SkySafari Target"


def test_sync_location_time_sends_provisional_time_while_clock_untrusted(monkeypatch):
    mount = DummyMountControl(DummySharedStateWithLocation())
    monkeypatch.setattr(mci.gps_time_sync, "clock_is_trusted", lambda **kwargs: False)
    applied = []
    monkeypatch.setattr(
        sys_utils,
        "apply_indi_onstep_location_time",
        lambda **kwargs: applied.append(kwargs) or {"ok": True},
    )
    monkeypatch.setattr(sys_utils, "write_onstep_location_cache", lambda *args: None)
    statuses = []
    monkeypatch.setattr(
        mount,
        "_write_controller_status",
        lambda state, message="", **extra: statuses.append((state, message)),
    )

    # An untrusted clock no longer blocks the send: a mount with no time
    # refuses every slew, so the current PiFinder time goes out as a
    # provisional value (A5 re-sends once the clock becomes trusted).
    assert mount.sync_location_time() is True

    assert len(applied) == 1
    assert applied[0]["utc_datetime"] == "2026-07-01T14:45:00+00:00"
    assert mount._time_sync_provisional is True
    assert "provisional" in statuses[-1][1]


@pytest.fixture
def automatic_site(monkeypatch):
    from datetime import timedelta

    mount = DummyConnectedMount()
    clock = [100.0]
    source = SimpleNamespace(
        location=SimpleNamespace(lock=True, lat=37.5, lon=127.0, altitude=30.0),
        utc=datetime(2026, 11, 21, tzinfo=timezone.utc),
        trusted=False,
        available=True,
        accept=True,
        acknowledge=True,
    )
    mount.shared_state = SimpleNamespace(
        location=lambda: source.location,
        datetime=lambda: (
            source.utc + timedelta(seconds=clock[0] - 100) if source.available else None
        ),
        datetime_is_manual=lambda: False,
    )
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        mci.gps_time_sync, "clock_is_trusted", lambda **kw: source.trusted
    )
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: False)
    monkeypatch.setattr(mount, "_use_direct_onstep_location_time_sync", lambda: False)
    monkeypatch.setattr(sys_utils, "write_onstep_location_cache", lambda *a: None)
    sent = []

    def send(**values):
        sent.append(values)
        if source.acknowledge and source.accept:
            mount.receive_sync_property(
                "GEOGRAPHIC_COORD",
                "ok",
                {"LAT": values["latitude"], "LONG": values["longitude"]},
                mount._client_generation,
            )
            mount.receive_sync_property(
                "TIME_UTC",
                "ok",
                {"UTC": values["utc_datetime"].isoformat()},
                mount._client_generation,
            )
        return {"ok": source.accept}

    monkeypatch.setattr(sys_utils, "apply_indi_onstep_location_time", send)

    def poll(seconds=1.0):
        clock[0] += seconds
        mount._check_automatic_location_time_sync()

    return mount, source, sent, poll


@pytest.mark.parametrize("late_source", ["connection", "location", "time"])
def test_automatic_site_sync_waits_for_connection_and_gps(automatic_site, late_source):
    mount, source, sent, poll = automatic_site
    mount.connected = late_source != "connection"
    source.location.lock = late_source != "location"
    source.available = late_source != "time"
    poll()
    assert not sent
    mount.connected = source.location.lock = source.available = True
    poll()
    poll()
    assert len(sent) == 1
    assert sent[0]["connected"] == (mount.client, mount.device)
    assert mount._automatic_site_synced is not None
    assert sent[0]["latitude"] == 37.5
    assert sent[0]["longitude"] == 127.0
    # Automatic initialization must not enter the unpark/enable-tracking path.
    assert mount._initial_site_request is None


def test_automatic_site_sync_ignores_elapsed_time_and_gps_jitter(automatic_site):
    mount, source, sent, poll = automatic_site
    poll()
    poll()
    source.location.lat += 0.00001
    source.location.lon -= 0.00001
    source.location.altitude += 2
    poll(3600)
    assert len(sent) == 1
    assert mount._automatic_site_synced is not None


@pytest.mark.parametrize("change", ["location", "forward", "backward", "trust"])
def test_automatic_site_sync_replaces_boot_values(automatic_site, change):
    from datetime import timedelta

    mount, source, sent, poll = automatic_site
    poll()
    poll()
    if change == "location":
        source.location.lat = -33.8
        source.location.lon = 151.2
    elif change == "trust":
        source.trusted = True
    else:
        source.utc += timedelta(days=30 if change == "forward" else -30)
    poll()
    poll()
    assert len(sent) == 2
    assert mount._automatic_site_synced["latitude"] == source.location.lat
    assert mount._automatic_site_synced["datetime"] == sent[-1]["utc_datetime"]
    poll()
    assert len(sent) == 2


@pytest.mark.parametrize("failure", ["send", "missing_ack", "wrong_ack", "alert"])
def test_automatic_site_sync_retries_until_verified(automatic_site, failure):
    mount, source, sent, poll = automatic_site
    source.accept = failure != "send"
    source.acknowledge = failure not in {"missing_ack", "wrong_ack", "alert"}
    poll()
    if failure in {"wrong_ack", "alert"}:
        _site_ack(mount, state="alert" if failure == "alert" else "ok", lat=10)
    poll(9)
    assert mount._automatic_site_synced is None
    assert len(sent) == 1
    source.accept = source.acknowledge = True
    poll(30)
    poll()
    assert len(sent) == 2
    assert mount._automatic_site_synced is not None


def test_automatic_site_sync_reapplies_after_reconnect(automatic_site):
    mount, _source, sent, poll = automatic_site
    poll()
    poll()
    mount._client_generation += 1
    poll()
    poll()
    assert len(sent) == 2
    assert mount._automatic_site_synced["generation"] == mount._client_generation


def test_automatic_site_sync_retries_partial_write_even_if_source_reverts(
    automatic_site,
):
    mount, source, sent, poll = automatic_site
    poll()
    poll()
    source.location.lat = 35.0
    source.accept = False
    poll()
    assert mount._automatic_site_synced is None
    source.location.lat = 37.5
    source.accept = True
    poll(30)
    poll()
    assert len(sent) == 3
    assert mount._automatic_site_synced["latitude"] == 37.5


def test_automatic_site_sync_defers_during_motion(automatic_site, monkeypatch):
    mount, _source, sent, poll = automatic_site
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: True)
    poll()
    assert not sent
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: False)
    poll()
    poll()
    assert len(sent) == 1


def test_automatic_site_sync_does_not_accept_cached_matching_ack(automatic_site):
    mount, source, _sent, poll = automatic_site
    mount.receive_sync_property(
        "GEOGRAPHIC_COORD",
        "ok",
        {"LAT": 37.5, "LONG": 127.0},
        mount._client_generation,
    )
    mount.receive_sync_property(
        "TIME_UTC",
        "ok",
        {"UTC": source.utc.isoformat()},
        mount._client_generation,
    )
    source.acknowledge = False
    poll()
    poll()
    assert mount._automatic_site_synced is None
    poll(9)
    assert mount.statuses[-1][0] == "sync_failed"


def test_automatic_direct_site_sync_preserves_tracking_off(monkeypatch):
    mount = DummyConnectedMount()
    monkeypatch.setattr(mount, "_cached_tracking_enabled", lambda: False)
    monkeypatch.setattr(mount, "disconnect", lambda: None)
    monkeypatch.setattr(
        mount,
        "_onstep_connection_config",
        lambda: {
            "connection_type": "network",
            "network_host": "localhost",
            "network_port": 9999,
            "serial_port": "",
        },
    )
    monkeypatch.setattr(
        sys_utils, "sync_onstep_location_time_exclusive", lambda **kw: {"ok": True}
    )
    monkeypatch.setattr(sys_utils, "write_onstep_location_cache", lambda *a: None)
    connections, tracking = [], []
    monkeypatch.setattr(mount, "connect", lambda **kw: connections.append(kw) or True)
    monkeypatch.setattr(mount, "set_tracking", lambda on: tracking.append(on) or True)
    assert mount._sync_location_time_direct_onstep(
        37.5,
        127.0,
        30.0,
        datetime(2026, 11, 21, tzinfo=timezone.utc),
        reconnect_after=True,
        preserve_mount_state=True,
    )
    assert connections == [
        {"announce": False, "sync_on_connect": False, "preserve_mount_state": True}
    ]
    assert tracking == [False]


def test_guide_cycles_leave_selector_until_manual_speed_requested(monkeypatch):
    mount = DummyConnectedMount()
    mount.slew_rate = 6
    mount._guide_correction_accuracy_arcmin = 3.0
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (0.5, 0.5))
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, False))
    mount._slew_rate_polluted = True
    mount._apply_guide_pulse(297.0, 8.9, 297.0, 9.0, 6.0)
    assert mount._slew_rate_reassert_at is None
    mount._check_slew_rate_reassert()
    assert mount.client.switches == []
    assert mount.slew_rate == 6


def test_manual_move_reasserts_slew_rate_when_polluted():
    mount = DummyMountControl()
    mount.client = DummyIndiClient()
    mount.device = DummyIndiDevice()
    mount.slew_rate = 6
    mount._slew_rate_polluted = True

    assert mount.manual_move("north", lease_seconds=0.3)

    assert ("LX200 OnStep", "TELESCOPE_SLEW_RATE", "6") in mount.client.switches
    assert mount._slew_rate_polluted is False


def test_set_slew_rate_clears_pending_reassert():
    mount = DummyMountControl()
    mount._slew_rate_polluted = True
    mount._slew_rate_reassert_at = time.monotonic() + 5.0

    assert mount.set_slew_rate(4)

    assert mount._slew_rate_reassert_at is None
    assert mount._slew_rate_polluted is False
    assert "TELESCOPE_SLEW_RATE.4=On" in mount.applied_properties[-1][0]


def test_multipoint_align_location_time_requires_trusted_clock(monkeypatch):
    mount = DummyMountControl(DummySharedStateWithLocation())
    monkeypatch.setattr(mci.gps_time_sync, "clock_is_trusted", lambda **kwargs: False)
    sync_calls = []
    monkeypatch.setattr(
        mount, "sync_location_time", lambda **kwargs: sync_calls.append(kwargs) or True
    )
    statuses = []
    monkeypatch.setattr(
        mount,
        "_align_session_status",
        lambda state, message: statuses.append((state, message)),
    )

    # Alignment bakes the LST into its model, so it keeps the hard gate the
    # plain location/time sync dropped.
    result = mci.MountControlIndi._sync_multipoint_location_time(mount, {})

    assert result is False
    assert sync_calls == []
    assert statuses[-1][0] == mci.STATE_FAILED
    assert "synchronized clock" in statuses[-1][1]


def test_sync_location_time_allows_manual_time_over_trust_gate(monkeypatch):
    class ManualTimeSharedState(DummySharedStateWithLocation):
        def datetime_is_manual(self):
            return True

    mount = DummyMountControl(ManualTimeSharedState())
    monkeypatch.setattr(mci.gps_time_sync, "clock_is_trusted", lambda **kwargs: False)
    applied = []
    monkeypatch.setattr(
        sys_utils,
        "apply_indi_onstep_location_time",
        lambda **kwargs: applied.append(kwargs) or {"ok": True},
    )
    monkeypatch.setattr(sys_utils, "write_onstep_location_cache", lambda *args: None)
    monkeypatch.setattr(
        mount, "_write_controller_status", lambda state, message="", **extra: None
    )

    assert mount.sync_location_time() is True

    # The manual PiFinder time is exactly what got sent to the mount.
    assert len(applied) == 1
    assert applied[0]["utc_datetime"] == "2026-07-01T14:45:00+00:00"


def test_sync_location_time_uses_direct_lx200_for_onstep(monkeypatch):
    mount = DummyMountControl(DummySharedStateWithLocation())
    direct_calls = []
    cache_calls = []

    monkeypatch.setattr(mci.gps_time_sync, "clock_is_trusted", lambda **kwargs: True)
    monkeypatch.setattr(
        mount,
        "_onstep_connection_config",
        lambda: {
            "connection_type": "network",
            "network_host": "10.10.10.12",
            "network_port": 9999,
            "serial_port": "",
            "direct_location_time_sync": True,
        },
    )
    monkeypatch.setattr(
        sys_utils,
        "sync_onstep_location_time_exclusive",
        lambda **kwargs: direct_calls.append(kwargs) or {"ok": True},
    )
    monkeypatch.setattr(
        sys_utils,
        "write_onstep_location_cache",
        lambda *args: cache_calls.append(args),
    )

    assert mount.sync_location_time()

    assert mount.applied_properties == []
    assert direct_calls == [
        {
            "connection_type": "network",
            "latitude": 37.52704,
            "longitude": 127.10936,
            "elevation": 30.0,
            "utc_datetime": "2026-07-01T14:45:00+00:00",
            "network_host": "10.10.10.12",
            "network_port": 9999,
            "serial_port": "",
            "serial_baud": 9600,
            "server_host": "localhost",
            "server_port": 7624,
        }
    ]
    assert cache_calls == [(37.52704, 127.10936, 30.0, "2026-07-01T14:45:00+00:00")]


def test_radec_separation_arcmin_handles_small_offsets():
    sep = radec_separation_arcmin(10.0, 20.0, 10.0, 20.1)

    assert 5.9 < sep < 6.1


def test_shortest_ra_delta_wraps_at_zero_hours():
    assert shortest_ra_delta_deg(1.0, 359.0) == 2.0
    assert shortest_ra_delta_deg(359.0, 1.0) == -2.0


def test_goto_refine_syncs_fresh_solve_then_sends_one_regoto():
    solve_time = time.time()
    mount = DummyMountControl(DummySharedState(DummySolution(9.9, 20.0, solve_time)))
    mount._pending_goto_refine = {
        "target_ra": 10.0,
        "target_dec": 20.0,
        "accuracy_arcmin": 1.0,
        "requested_wall": solve_time - 1.0,
        "ready_at": time.monotonic() - 1.0,
        "timeout_at": time.monotonic() + 10.0,
    }

    mount._check_pending_goto_refine()

    assert mount._pending_goto_refine is None
    assert mount.sync_calls == [(9.9, 20.0)]
    assert mount.goto_calls == [(10.0, 20.0, False, None)]


def test_goto_target_uses_slew_mode_for_onstep():
    mount = DummyConnectedMount()

    assert mount.goto_target(132.0, 49.5)

    assert ("LX200 OnStep", "ON_COORD_SET", "SLEW") in mount.client.switches
    assert mount.client.numbers == [
        (
            "LX200 OnStep",
            "EQUATORIAL_EOD_COORD",
            {"RA": 132.0 / 15.0, "DEC": 49.5},
        )
    ]
    assert mount._goto_motion is not None
    assert mount.statuses[-1][0] == "slewing"


def test_sync_mount_records_coordinate_sync_for_position_service():
    mount = DummyConnectedMount()

    assert mount.sync_mount(132.0, 49.5)

    assert ("LX200 OnStep", "ON_COORD_SET", "SYNC") in mount.client.switches
    assert ("LX200 OnStep", "ON_COORD_SET", "TRACK") in mount.client.switches
    assert (
        "LX200 OnStep",
        "TELESCOPE_TRACK_STATE",
        "TRACK_ON",
    ) in mount.client.switches
    assert mount._coordinate_sync is not None
    assert mount._coordinate_sync["active"] is True
    assert mount._coordinate_sync["ra"] == 132.0
    assert mount._coordinate_sync["dec"] == 49.5
    assert mount._status_fields()["coordinate_sync"]["synced"] is True


def test_sync_mount_records_sync_context_fields():
    mount = DummyConnectedMount()

    assert mount.sync_mount(
        132.0,
        49.5,
        sync_context={
            "origin": "tracking_recovery",
            "pointing_source": "mount_imu_delta",
            "solve_age_seconds": 42.0,
        },
    )

    sync = mount._coordinate_sync
    assert sync["origin"] == "tracking_recovery"
    assert sync["pointing_source"] == "mount_imu_delta"
    assert sync["solve_age_seconds"] == 42.0


def test_sync_command_passes_context_to_sync_mount(monkeypatch):
    mount = DummyConnectedMount()
    calls = []
    monkeypatch.setattr(
        mount,
        "sync_mount",
        lambda ra, dec, sync_context=None: calls.append((ra, dec, sync_context))
        or True,
    )

    mount.handle_command(
        {
            "type": "sync",
            "ra": 10.0,
            "dec": 20.0,
            "origin": "skysafari_align",
            "pointing_source": "skysafari_target",
        }
    )

    assert calls == [
        (
            10.0,
            20.0,
            {"origin": "skysafari_align", "pointing_source": "skysafari_target"},
        )
    ]


def test_disconnected_mount_clears_coordinate_sync_anchor():
    mount = DummyConnectedMount()
    assert mount.sync_mount(132.0, 49.5)

    mount.mark_disconnected("test disconnect")

    assert mount._coordinate_sync is None
    assert "coordinate_sync" not in mount._status_fields()


def test_connection_reconcile_imports_live_indi_into_pifinder_mirror(
    monkeypatch, tmp_path
):
    data_dir = tmp_path / "PiFinder_data"
    data_dir.mkdir()
    (data_dir / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mci.config.utils, "data_dir", data_dir)
    device = "LX200 OnStepX"
    live_properties = {
        f"{device}.CONNECTION_MODE.CONNECTION_SERIAL": "On",
        f"{device}.CONNECTION_MODE.CONNECTION_TCP": "Off",
        f"{device}.DEVICE_PORT.PORT": "/dev/serial/by-id/onstep",
        f"{device}.DEVICE_BAUD_RATE.115200": "On",
    }
    monkeypatch.setattr(mci.sys_utils, "get_indi_profile_device_name", lambda: device)
    monkeypatch.setattr(
        mci.sys_utils,
        "get_indi_onstep_properties",
        lambda **_kwargs: live_properties,
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "read_saved_indi_onstep_connection_config",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "apply_indi_onstep_connection",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("live INDI settings must not be reapplied")
        ),
    )
    mount = DummyConnectedMount()

    assert mount.reconcile_onstep_connection_config()

    saved = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
    assert saved["onstep_connection_type"] == "usb"
    assert saved["onstep_serial_port"] == "/dev/serial/by-id/onstep"
    assert saved["onstep_serial_baud"] == 115200
    assert saved["mount_control_indi_host"] == "localhost"
    assert saved["mount_control_indi_port"] == 7624
    assert mount._connection_config_status["connection_config_reconciled"] is True
    assert mount._connection_config_status["connection_config_source"] == "indi_live"


def test_connection_reconcile_uses_pifinder_only_when_indi_is_missing(
    monkeypatch, tmp_path
):
    data_dir = tmp_path / "PiFinder_data"
    data_dir.mkdir()
    (data_dir / "config.json").write_text(
        json.dumps(
            {
                "onstep_connection_type": "usb",
                "onstep_serial_port": "/dev/serial/by-id/onstep",
                "onstep_serial_baud": 115200,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mci.config.utils, "data_dir", data_dir)
    device = "LX200 OnStepX"
    verified_properties = {
        f"{device}.CONNECTION_MODE.CONNECTION_SERIAL": "On",
        f"{device}.CONNECTION_MODE.CONNECTION_TCP": "Off",
        f"{device}.DEVICE_PORT.PORT": "/dev/serial/by-id/onstep",
        f"{device}.DEVICE_BAUD_RATE.115200": "On",
    }
    property_reads = iter(({}, verified_properties))
    apply_calls = []
    monkeypatch.setattr(mci.sys_utils, "get_indi_profile_device_name", lambda: device)
    monkeypatch.setattr(
        mci.sys_utils,
        "get_indi_onstep_properties",
        lambda **_kwargs: next(property_reads),
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "read_saved_indi_onstep_connection_config",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "apply_indi_onstep_connection",
        lambda **kwargs: apply_calls.append(kwargs) or {"ok": True},
    )
    mount = DummyConnectedMount()

    assert mount.reconcile_onstep_connection_config()

    assert len(apply_calls) == 1
    assert apply_calls[0]["connection_type"] == "usb"
    assert apply_calls[0]["serial_baud"] == 115200
    assert mount._connection_config_status["connection_config_source"] == "indi_live"


@pytest.mark.parametrize("discovered_baud", [115200, 230400])
def test_serial_discovery_saves_unique_verified_port_after_fresh_telemetry(
    monkeypatch, tmp_path, discovered_baud
):
    data_dir = tmp_path / "PiFinder_data"
    data_dir.mkdir()
    (data_dir / "config.json").write_text(
        json.dumps(
            {
                "onstep_connection_type": "usb",
                "onstep_serial_port": "/dev/serial/by-id/old",
                "onstep_serial_baud": 9600,
                "gps_port": "/dev/ttyAMA0",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mci.config.utils, "data_dir", data_dir)
    device = "LX200 OnStep"
    live_properties = {
        f"{device}.CONNECTION.CONNECT": "On",
        f"{device}.CONNECTION_MODE.CONNECTION_SERIAL": "On",
        f"{device}.CONNECTION_MODE.CONNECTION_TCP": "Off",
        f"{device}.DEVICE_PORT.PORT": "/dev/serial/by-id/old",
        f"{device}.DEVICE_BAUD_RATE.9600": "On",
    }
    events = []
    mount = DummyConnectedMount()
    monkeypatch.setattr(mci.sys_utils, "get_indi_profile_device_name", lambda: device)
    monkeypatch.setattr(
        mci.sys_utils,
        "get_indi_onstep_properties",
        lambda **_kwargs: live_properties,
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "read_saved_indi_onstep_connection_config",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "list_onstep_serial_ports",
        lambda excluded_paths=None: [
            {
                "path": "/dev/serial/by-id/onstep",
                "resolved": "/dev/ttyUSB0",
                "label": "OnStep",
            }
        ],
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "discover_onstep_serial",
        lambda **_kwargs: {
            "ok": True,
            "state": "found",
            "candidate_count": 1,
            "verified_count": 1,
            "selected": {
                "stable_path": "/dev/serial/by-id/onstep",
                "baud": discovered_baud,
                "product": "On-Step",
                "version": "10.24c",
            },
        },
    )
    monkeypatch.setattr(
        mount,
        "_capture_usb_recovery_snapshot",
        lambda: {
            "park_state": "Unparked",
            "tracking_enabled": True,
            "slew_rate": 5,
            "track_freq_hz": None,
        },
    )
    monkeypatch.setattr(
        mount,
        "_disconnect_indi_device_for_serial_discovery",
        lambda: events.append("disconnect") or True,
    )

    def apply_connection(**kwargs):
        events.append(("apply", kwargs))
        return {"ok": True}

    monkeypatch.setattr(mci.sys_utils, "apply_indi_onstep_connection", apply_connection)
    monkeypatch.setattr(
        mount,
        "_verify_serial_discovery_telemetry",
        lambda _baseline, _expected: events.append("fresh_telemetry") or True,
    )
    monkeypatch.setattr(
        mount,
        "_restore_mount_state_snapshot",
        lambda _snapshot, _reason: events.append("restore_state") or True,
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "apply_indi_onstep_properties",
        lambda properties, **_kwargs: events.append(("save", list(properties)))
        or {"ok": True},
    )
    monkeypatch.setattr(mci.os.path, "exists", lambda _path: True)

    assert mount.discover_onstep_serial_connection()

    apply_event = next(
        event for event in events if isinstance(event, tuple) and event[0] == "apply"
    )
    assert apply_event[1]["serial_port"] == "/dev/serial/by-id/onstep"
    assert apply_event[1]["serial_baud"] == discovered_baud
    assert apply_event[1]["save_config"] is False
    assert events.index("fresh_telemetry") < events.index("restore_state")
    save_index = next(
        index
        for index, event in enumerate(events)
        if isinstance(event, tuple) and event[0] == "save"
    )
    assert events.index("restore_state") < save_index
    saved = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
    assert saved["onstep_serial_port"] == "/dev/serial/by-id/onstep"
    assert saved["onstep_serial_baud"] == discovered_baud
    assert mount._serial_discovery_status["serial_discovery_state"] == "success"


def test_serial_discovery_ambiguous_result_rolls_back_without_saving(monkeypatch):
    mount = DummyConnectedMount()
    device = "LX200 OnStep"
    live_properties = {
        f"{device}.CONNECTION.CONNECT": "On",
        f"{device}.CONNECTION_MODE.CONNECTION_SERIAL": "On",
        f"{device}.CONNECTION_MODE.CONNECTION_TCP": "Off",
        f"{device}.DEVICE_PORT.PORT": "/dev/serial/by-id/old",
        f"{device}.DEVICE_BAUD_RATE.115200": "On",
    }
    monkeypatch.setattr(mci.sys_utils, "get_indi_profile_device_name", lambda: device)
    monkeypatch.setattr(
        mci.sys_utils,
        "get_indi_onstep_properties",
        lambda **_kwargs: live_properties,
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "read_saved_indi_onstep_connection_config",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "list_onstep_serial_ports",
        lambda excluded_paths=None: [
            {"path": "/dev/one", "resolved": "/dev/ttyUSB0"},
            {"path": "/dev/two", "resolved": "/dev/ttyUSB1"},
        ],
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "discover_onstep_serial",
        lambda **_kwargs: {
            "ok": False,
            "state": "ambiguous",
            "candidate_count": 2,
            "verified_count": 2,
        },
    )
    monkeypatch.setattr(
        mount, "_capture_usb_recovery_snapshot", lambda: {"park_state": "Unparked"}
    )
    monkeypatch.setattr(
        mount, "_disconnect_indi_device_for_serial_discovery", lambda: True
    )
    rollback_calls = []
    monkeypatch.setattr(
        mount,
        "_rollback_serial_discovery",
        lambda *args: rollback_calls.append(args) or True,
    )
    monkeypatch.setattr(
        mci.sys_utils,
        "apply_indi_onstep_properties",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("ambiguous discovery must not save settings")
        ),
    )

    assert not mount.discover_onstep_serial_connection()
    assert len(rollback_calls) == 1
    assert mount._serial_discovery_status["serial_discovery_state"] == "failed"
    assert (
        "Multiple verified" in mount._serial_discovery_status["serial_discovery_error"]
    )


def test_serial_discovery_refuses_to_interrupt_manual_movement(monkeypatch):
    mount = DummyConnectedMount()
    mount._manual_motion_direction = "east"
    monkeypatch.setattr(
        mci.sys_utils,
        "list_onstep_serial_ports",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("busy discovery must stop before port enumeration")
        ),
    )

    assert not mount.discover_onstep_serial_connection()
    assert mount._serial_discovery_status["serial_discovery_state"] == "failed"
    assert (
        "Manual mount movement"
        in mount._serial_discovery_status["serial_discovery_error"]
    )


def test_serial_discovery_live_readback_covers_missed_pyindi_callback(monkeypatch):
    mount = DummyConnectedMount()
    device = "LX200 OnStep"
    expected = mci.sys_utils.normalize_onstep_connection_config(
        {
            "connection_type": "usb",
            "serial_port": "/dev/serial/by-id/onstep",
            "serial_baud": 115200,
        }
    )
    properties = {
        f"{device}.CONNECTION.CONNECT": "On",
        f"{device}.CONNECTION_MODE.CONNECTION_SERIAL": "On",
        f"{device}.CONNECTION_MODE.CONNECTION_TCP": "Off",
        f"{device}.DEVICE_PORT.PORT": "/dev/serial/by-id/onstep",
        f"{device}.DEVICE_BAUD_RATE.115200": "On",
        f"{device}.EQUATORIAL_EOD_COORD.RA": "5.25",
        f"{device}.EQUATORIAL_EOD_COORD.DEC": "52.18",
        f"{device}.OnStep Status.:GU# return": "NpvAT190",
    }
    monkeypatch.setattr(mount, "_wait_for_device_connected", lambda _timeout: True)
    monkeypatch.setattr(
        mci.sys_utils,
        "get_indi_onstep_properties",
        lambda **_kwargs: properties,
    )
    mount.connected = False
    baseline = (
        mount._position_update_generation,
        mount._onstep_status_generation,
    )

    assert mount._verify_serial_discovery_telemetry(baseline, expected)
    assert mount.connected is True


def test_usb_reinsert_recovers_once_after_stable_by_id_return(monkeypatch):
    mount = DummyConnectedMount()
    present = {"value": True}
    monkeypatch.setattr(mci.os.path, "exists", lambda _path: present["value"])
    monkeypatch.setattr(
        mount,
        "_capture_usb_recovery_snapshot",
        lambda: {
            "park_state": "Unparked",
            "tracking_enabled": True,
            "slew_rate": 5,
            "track_freq_hz": None,
        },
    )
    recovery_calls = []

    def recover_once():
        recovery_calls.append(True)
        mount.connected = True
        mount._usb_absent_latched = False
        mount._usb_recovery_status["connection_health"] = "healthy"
        return True

    monkeypatch.setattr(mount, "_recover_usb_serial_once", recover_once)
    mount._configure_usb_serial_monitor(
        {
            "connection_type": "usb",
            "serial_port": "/dev/serial/by-id/onstep",
        }
    )

    present["value"] = False
    mount._check_usb_serial_reinsert(now=1.0)
    assert mount.connected is False
    assert mount._usb_recovery_status["connection_health"] == "usb_absent"
    assert recovery_calls == []
    assert not mount._usb_auto_connect_allowed()

    present["value"] = True
    mount._check_usb_serial_reinsert(now=2.0)
    assert mount._usb_recovery_status["connection_health"] == "return_debounce"
    mount._check_usb_serial_reinsert(now=3.0)
    assert recovery_calls == []
    mount._check_usb_serial_reinsert(now=4.0)
    mount._check_usb_serial_reinsert(now=8.0)

    assert recovery_calls == [True]
    assert mount._usb_reconnect_used is True
    assert mount._usb_auto_connect_allowed()


def test_usb_monitor_initial_absent_allows_normal_connect_when_device_appears(
    monkeypatch,
):
    mount = DummyConnectedMount()
    present = {"value": False}
    monkeypatch.setattr(mci.os.path, "exists", lambda _path: present["value"])
    recovery_calls = []
    monkeypatch.setattr(
        mount,
        "_recover_usb_serial_once",
        lambda: recovery_calls.append(True) or True,
    )

    mount._configure_usb_serial_monitor(
        {
            "connection_type": "usb",
            "serial_port": "/dev/serial/by-id/onstep",
        }
    )
    assert not mount._usb_auto_connect_allowed()

    present["value"] = True
    mount._check_usb_serial_reinsert(now=1.0)

    assert recovery_calls == []
    assert mount._usb_recovery_status["connection_health"] == "healthy"
    assert mount._usb_auto_connect_allowed()


def test_usb_recovery_resets_device_session_once_without_driver_restart(monkeypatch):
    mount = DummyConnectedMount()
    mount._usb_recovery_snapshot = {
        "park_state": "Unparked",
        "tracking_enabled": True,
        "slew_rate": 5,
        "track_freq_hz": None,
    }
    applied = []
    connect_calls = []
    monkeypatch.setattr(
        mci.sys_utils,
        "apply_indi_onstep_properties",
        lambda properties, **kwargs: applied.append((properties, kwargs))
        or {"ok": True},
    )
    monkeypatch.setattr(mount, "_wait_for_indi_device_disconnected", lambda _t: True)

    def connect(**kwargs):
        connect_calls.append(kwargs)
        mount.connected = True
        return True

    monkeypatch.setattr(mount, "connect", connect)
    monkeypatch.setattr(mount, "_restore_usb_recovery_snapshot", lambda: True)

    assert mount._recover_usb_serial_once()

    assert applied[0][0] == ["LX200 OnStep.CONNECTION.DISCONNECT=On"]
    assert connect_calls == [
        {
            "announce": False,
            "sync_on_connect": False,
            "preserve_mount_state": True,
            "require_fresh_telemetry": True,
            "publish_connected": False,
        }
    ]
    assert mount._usb_recovery_status["connection_health"] == "healthy"
    assert mount._usb_recovery_status["recovery_attempt"] == 1


def test_usb_recovery_failure_does_not_fall_through_to_auto_connect(monkeypatch):
    mount = DummyConnectedMount()
    mount._usb_serial_path = "/dev/serial/by-id/onstep"
    mount._usb_serial_present = True
    mount._usb_absent_latched = True
    mount._usb_reconnect_used = True
    monkeypatch.setattr(
        mci.sys_utils,
        "apply_indi_onstep_properties",
        lambda *_args, **_kwargs: {"ok": True},
    )
    monkeypatch.setattr(
        mount, "_wait_for_indi_device_disconnected", lambda _timeout: False
    )

    assert not mount._recover_usb_serial_once()

    assert mount._usb_recovery_status["connection_health"] == "recovery_failed"
    assert not mount._usb_auto_connect_allowed()


def test_usb_recovery_exception_is_latched_and_not_retried(monkeypatch):
    mount = DummyConnectedMount()
    mount._usb_serial_path = "/dev/serial/by-id/onstep"
    mount._usb_serial_present = True
    mount._usb_absent_latched = True
    mount._usb_reconnect_used = True

    def raise_disconnect(*_args, **_kwargs):
        raise RuntimeError("indi_setprop unavailable")

    monkeypatch.setattr(
        mci.sys_utils,
        "apply_indi_onstep_properties",
        raise_disconnect,
    )

    assert not mount._recover_usb_serial_once()

    assert mount._usb_recovery_status["connection_health"] == "recovery_failed"
    assert "indi_setprop unavailable" in mount._usb_recovery_status["recovery_error"]
    assert not mount._usb_auto_connect_allowed()


@pytest.mark.parametrize("preserve_options", [{}, {"preserve_mount_state": True}])
def test_connect_preserves_mount_state_by_default_and_during_recovery(
    monkeypatch, preserve_options
):
    class RecoveryDevice:
        def getDeviceName(self):
            return "LX200 OnStepX"

        def isConnected(self):
            return True

    class RecoveryClient:
        instances = []

        def __init__(self, mount_control, generation=0):
            self.mount_control = mount_control
            self.generation = generation
            self.device = RecoveryDevice()
            self.unpark_calls = 0
            self.tracking_calls = 0
            self.__class__.instances.append(self)

        def setServer(self, _host, _port):
            return None

        def connectServer(self):
            return True

        def get_telescope_device(self):
            return self.device

        def _wait_for_property(self, _device, _name, timeout=5.0):
            return True

        def isServerConnected(self):
            return True

        def unpark_mount(self, _device):
            self.unpark_calls += 1
            return True

        def enable_tracking(self, _device):
            self.tracking_calls += 1
            return True

    mount = DummyMountControl()
    sync_calls = []
    fresh_calls = []
    monkeypatch.setattr(mci, "PyIndi", object())
    monkeypatch.setattr(mci, "PiFinderIndiClient", RecoveryClient)
    monkeypatch.setattr(mount, "_use_direct_onstep_location_time_sync", lambda: False)
    monkeypatch.setattr(
        mount, "sync_location_time", lambda **kwargs: sync_calls.append(kwargs) or True
    )
    monkeypatch.setattr(
        mount,
        "_wait_for_fresh_telemetry",
        lambda position, status, timeout: fresh_calls.append(
            (position, status, timeout)
        )
        or True,
    )

    assert mount.connect(
        announce=False,
        sync_on_connect=False,
        require_fresh_telemetry=True,
        publish_connected=False,
        **preserve_options,
    )

    client = RecoveryClient.instances[-1]
    assert sync_calls == []
    assert client.unpark_calls == 0
    assert client.tracking_calls == 0
    assert fresh_calls == [(0, 0, mci.USB_SERIAL_FRESH_TELEMETRY_WAIT_SECONDS)]


def test_stale_indi_client_disconnect_callback_is_ignored():
    mount = DummyConnectedMount()
    mount._client_generation = 5
    status_count = len(mount.statuses)

    mount.mark_disconnected("old callback", client_generation=4)

    assert mount.connected is True
    assert mount.device is not None
    assert len(mount.statuses) == status_count


def test_cached_position_does_not_refresh_indi_readback_time(monkeypatch):
    mount = DummyConnectedMount()
    monkeypatch.setattr(time, "monotonic", lambda: 1000.0)
    mount.receive_current_position(120.0, 45.0)
    monkeypatch.setattr(time, "monotonic", lambda: 1010.0)
    mount.set_current_position(120.0, 45.0)
    assert mount._status_fields()["position_received_monotonic"] == 1000.0
    mount.receive_current_position(121.0, 45.0)
    assert mount._status_fields()["position_received_monotonic"] == 1010.0


def test_goto_target_cache_needs_new_position_callback(monkeypatch):
    mount = DummyConnectedMount()
    monkeypatch.setattr(time, "monotonic", lambda: 1000.0)
    mount.receive_current_position(120.0, 45.0)
    mount._goto_motion = {"started_at": 1000.1, "target_ra": 130, "target_dec": 40}
    mount.set_current_position(130, 40)
    assert mount._status_fields()["position_received_monotonic"] is None
    monkeypatch.setattr(time, "monotonic", lambda: 1001.0)
    mount.receive_current_position(121.0, 44.0)
    assert mount._status_fields()["position_received_monotonic"] == 1001.0


def test_late_position_callback_does_not_overwrite_disconnected_status():
    mount = DummyConnectedMount()
    mount.connected = False
    status_count = len(mount.statuses)

    mount.receive_current_position(120.0, 45.0)

    assert mount._position_update_generation == 1
    assert mount.current_ra == 120.0
    assert mount.current_dec == 45.0
    assert len(mount.statuses) == status_count


def test_goto_target_fails_when_indi_target_is_not_accepted():
    mount = DummyConnectedMount()
    mount.accept_goto_target = False

    assert not mount.goto_target(132.0, 49.5)

    assert mount.client.numbers == [
        (
            "LX200 OnStep",
            "EQUATORIAL_EOD_COORD",
            {"RA": 132.0 / 15.0, "DEC": 49.5},
        ),
        (
            "LX200 OnStep",
            "EQUATORIAL_EOD_COORD",
            {"RA": 132.0 / 15.0, "DEC": 49.5},
        ),
    ]
    assert mount._goto_motion is None
    assert mount._last_goto_target is None
    assert mount.statuses[-1][0] == "goto_failed"


def test_start_mount_alignment_session_uses_onstep_align_properties():
    mount = DummyConnectedMount()

    assert mount.start_mount_alignment_session(3)

    assert mount.client.switches == [
        ("LX200 OnStep", "AlignStars", "3"),
        ("LX200 OnStep", "NewAlignStar", "0"),
    ]


def test_accept_mount_alignment_point_uses_onstep_align_add_property():
    mount = DummyConnectedMount()

    assert mount.accept_mount_alignment_point()

    assert mount.client.switches == [
        ("LX200 OnStep", "NewAlignStar", "1"),
    ]


def test_goto_motion_completes_after_stable_idle(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]

    def fake_monotonic():
        return clock[0]

    monkeypatch.setattr(mci.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(mount, "_read_current_position", lambda: None)
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: False)

    assert mount.goto_target(132.0, 49.5)
    mount._goto_motion["started_at"] = clock[0] - 2.0
    mount._check_goto_motion()

    assert mount._goto_motion is not None

    clock[0] += mci.GOTO_COMPLETE_STABLE_SECONDS + 0.1
    mount._check_goto_motion()

    assert mount._goto_motion is None
    assert mount.statuses[-1][0] == "connected"
    assert mount.statuses[-1][1] == "GoTo complete"


def _fresh_stop_mount(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mount, "_onstep_goto_complete", lambda: True)
    motion = {"started_at": 90.0, "indi_seen_busy": True}

    def sample(ra=10.0):
        mount.receive_sync_property(
            "EQUATORIAL_EOD_COORD",
            "ok",
            {"RA": ra, "DEC": 20.0},
            mount._client_generation,
        )
        mount.receive_onstep_status()

    sample()
    clock[0] += 0.02  # Callback precedes the executor's event-loop check.
    assert not mount._goto_completion_ready(motion, False, clock[0], (150.0, 20.0))
    return mount, clock, motion, sample


def test_fresh_independent_stop_samples_shorten_settle_to_one_second(monkeypatch):
    mount, clock, motion, sample = _fresh_stop_mount(monkeypatch)
    clock[0] = 100.8
    sample()
    assert not mount._goto_completion_ready(motion, False, clock[0], (150.0, 20.0))
    clock[0] = 101.05
    sample()
    assert mount._goto_completion_ready(motion, False, clock[0], (150.0, 20.0))
    assert mount._goto_completion_diagnostics["required_stable_seconds"] == 1.0


@pytest.mark.parametrize(
    "invalid",
    ["same_sample", "old_connection", "stale_onstep", "missing_coords", "moving"],
)
def test_fast_stop_does_not_trust_cached_or_invalid_samples(monkeypatch, invalid):
    mount, clock, motion, sample = _fresh_stop_mount(monkeypatch)
    clock[0] = 101.05
    if invalid != "same_sample":
        sample(10.01 if invalid == "moving" else 10.0)
    if invalid == "old_connection":
        mount._client_generation += 1
    elif invalid == "stale_onstep":
        mount._last_fresh_onstep_status_at = 95.0
    elif invalid == "missing_coords":
        mount.receive_sync_property(
            "EQUATORIAL_EOD_COORD", "ok", {}, mount._client_generation
        )
    assert not mount._goto_completion_ready(motion, False, clock[0], (150.0, 20.0))
    assert mount._goto_completion_diagnostics["required_stable_seconds"] == 2.5


def test_busy_bounce_restarts_fast_stop_window(monkeypatch):
    mount, clock, motion, sample = _fresh_stop_mount(monkeypatch)
    clock[0] = 100.8
    assert not mount._goto_completion_ready(motion, True, clock[0])
    clock[0] = 101.05
    sample()
    assert not mount._goto_completion_ready(motion, False, clock[0], (150.0, 20.0))
    clock[0] = 102.1
    sample()
    assert mount._goto_completion_ready(motion, False, clock[0], (150.0, 20.0))


def test_fresh_position_change_resets_settle_despite_stale_position_cache(monkeypatch):
    mount, clock, motion, sample = _fresh_stop_mount(monkeypatch)
    clock[0] = 102.6
    sample(10.01)
    assert not mount._goto_completion_ready(motion, False, clock[0], (150.0, 20.0))
    assert mount._goto_completion_diagnostics["stable_seconds"] == 0


def test_goto_motion_waits_for_stable_position(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]
    current_position = [(132.0, 49.5)]

    def fake_monotonic():
        return clock[0]

    def fake_position():
        return current_position[-1]

    monkeypatch.setattr(mci.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(mount, "_read_current_position", fake_position)
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: False)

    assert mount.goto_target(132.0, 49.5)
    mount._goto_motion["started_at"] = clock[0] - 2.0
    mount._check_goto_motion()

    assert mount._goto_motion is not None

    clock[0] += mci.GOTO_COMPLETE_STABLE_SECONDS + 0.1
    current_position.append((132.08, 49.5))
    mount._check_goto_motion()

    assert mount._goto_motion is not None

    clock[0] += mci.GOTO_COMPLETE_STABLE_SECONDS + 0.1
    mount._check_goto_motion()

    assert mount._goto_motion is not None

    clock[0] += mci.GOTO_COMPLETE_STABLE_SECONDS + 0.1
    mount._check_goto_motion()

    assert mount._goto_motion is None
    assert mount.statuses[-1][1] == "GoTo complete"


def test_goto_motion_waits_while_indi_state_is_busy(monkeypatch):
    mount = DummyConnectedMount()
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: True)

    assert mount.goto_target(132.0, 49.5)
    mount._goto_motion["started_at"] = time.monotonic() - 2.0
    mount._check_goto_motion()

    assert mount._goto_motion is not None
    assert mount.statuses[-1][0] == "slewing"


def test_fresh_server_stop_overrides_busy_property_cache(monkeypatch):
    mount = DummyConnectedMount()
    monkeypatch.setattr(mci.time, "monotonic", lambda: 100.0)
    prop = SimpleNamespace(s="busy", getState=lambda: "busy")
    mount.device.getProperty = lambda name: prop
    for name in (
        "EQUATORIAL_EOD_COORD",
        "ON_COORD_SET",
        "TELESCOPE_MOTION_NS",
        "TELESCOPE_MOTION_WE",
    ):
        mount.receive_sync_property(name, "ok", {}, mount._client_generation)
    assert mount._indi_mount_is_busy() is False
    assert all(
        p["source"] == "server_callback"
        for p in mount._goto_completion_diagnostics["properties"].values()
    )
    mount.receive_sync_property(
        "TELESCOPE_MOTION_NS", "busy", {}, mount._client_generation
    )
    assert mount._indi_mount_is_busy() is True


@pytest.mark.parametrize("expired,old_connection", [(True, False), (False, True)])
def test_old_stop_receipt_cannot_override_busy_cache(
    monkeypatch, expired, old_connection
):
    mount = DummyConnectedMount()
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount.device.getProperty = lambda name: SimpleNamespace(s="busy")
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD", "ok", {}, mount._client_generation
    )
    if expired:
        clock[0] += mci.MOTION_RECEIPT_MAX_AGE_SECONDS + 0.1
    if old_connection:
        mount._client_generation += 1
    assert mount._indi_property_state("EQUATORIAL_EOD_COORD") == "busy"
    assert mount._indi_mount_is_busy() is True


def test_command_busy_requires_new_coordinate_and_onstep_stop(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount.device.getProperty = lambda name: SimpleNamespace(
        s="busy" if name == "ON_COORD_SET" else "ok"
    )
    mount.receive_sync_property("ON_COORD_SET", "busy", {}, mount._client_generation)
    monkeypatch.setattr(mount, "_onstep_goto_complete", lambda: True)
    assert mount._indi_mount_is_busy() is True
    clock[0] += 0.1
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD", "ok", {}, mount._client_generation
    )
    assert mount._indi_mount_is_busy() is True
    mount.receive_onstep_status()
    assert mount._indi_mount_is_busy() is False
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD", "busy", {}, mount._client_generation
    )
    assert mount._indi_mount_is_busy() is True


def test_stopped_off_target_goto_releases_for_optical_correction(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mci.time, "time", lambda: clock[0] + 1000)
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: False)
    monkeypatch.setattr(mount, "_read_current_position", lambda: (132.0, 47.5))
    assert mount.goto_target(132.0, 49.5)
    clock[0] += 2.0
    mount._check_goto_motion()
    assert mount._goto_motion is not None
    clock[0] += mci.GOTO_COMPLETE_STABLE_SECONDS + 0.1
    mount._check_goto_motion()
    assert mount._goto_motion is None
    assert mount._goto_completion_diagnostics["target_error_deg"] > 1.9
    assert mount.statuses[-1][2]["goto_completed_wall"] == clock[0] + 1000
    mount._arm_goto_motion(132.0, 49.5)
    assert mount._goto_completed_wall == 0


def test_completion_timeout_does_not_publish_verified_stop(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: True)
    monkeypatch.setattr(mount, "_read_current_position", lambda: None)
    assert mount.goto_target(132.0, 49.5)
    clock[0] += mci.GOTO_COMPLETE_FALLBACK_SECONDS + 1
    mount._check_goto_motion()
    assert mount._goto_completed_wall == 0
    assert mount._goto_completion_diagnostics["wait_reason"] == "indi_busy"


def test_goto_motion_publishes_mount_readback_while_busy(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]
    cached_reads = []

    def fake_monotonic():
        return clock[0]

    def fake_cached_position(write_status=True):
        cached_reads.append(write_status)
        mount.current_ra = 101.25
        mount.current_dec = -12.5
        return (mount.current_ra, mount.current_dec)

    monkeypatch.setattr(mci.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: True)
    monkeypatch.setattr(mount, "_read_cached_current_position", fake_cached_position)

    assert mount.goto_target(132.0, 49.5)
    mount._goto_motion["started_at"] = clock[0] - 2.0
    mount._check_goto_motion()

    assert cached_reads == [False]
    assert mount._goto_motion is not None
    assert mount.statuses[-1][0] == "slewing"
    assert mount.statuses[-1][1] == "GoTo in progress"
    assert mount.statuses[-1][2]["ra"] == 101.25
    assert mount.statuses[-1][2]["dec"] == -12.5
    assert mount.statuses[-1][2]["target_ra"] == 132.0
    assert mount.statuses[-1][2]["target_dec"] == 49.5
    assert mount.statuses[-1][2]["target_error_deg"] > 0.0
    assert mount.statuses[-1][2]["mount_motion_active"] is True
    assert mount.statuses[-1][2]["mount_motion_type"] == "goto"
    assert mount.statuses[-1][2]["mount_readback_priority"] is True


def test_goto_motion_waits_for_onstep_no_goto_after_active(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]
    onstep_states = [False, True, True]

    def fake_monotonic():
        return clock[0]

    def fake_onstep_complete():
        return onstep_states.pop(0) if onstep_states else True

    monkeypatch.setattr(mci.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(mount, "_read_current_position", lambda: None)
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: False)
    monkeypatch.setattr(mount, "_onstep_goto_complete", fake_onstep_complete)

    assert mount.goto_target(132.0, 49.5)
    mount._goto_motion["started_at"] = clock[0] - 5.0
    mount._check_goto_motion()

    assert mount._goto_motion is not None
    assert mount._goto_motion["onstep_seen_goto_active"]

    clock[0] += mci.GOTO_COMPLETE_STABLE_SECONDS + 0.1
    mount._check_goto_motion()

    assert mount._goto_motion is not None

    clock[0] += mci.GOTO_COMPLETE_STABLE_SECONDS + 0.1
    mount._check_goto_motion()

    assert mount._goto_motion is None
    assert mount.statuses[-1][1] == "GoTo complete"


def test_goto_refine_completes_without_regoto_inside_accuracy():
    solve_time = time.time()
    mount = DummyMountControl(DummySharedState(DummySolution(10.0, 20.0, solve_time)))
    mount._pending_goto_refine = {
        "target_ra": 10.0,
        "target_dec": 20.0,
        "accuracy_arcmin": 1.0,
        "requested_wall": solve_time - 1.0,
        "ready_at": time.monotonic() - 1.0,
        "timeout_at": time.monotonic() + 10.0,
    }

    mount._check_pending_goto_refine()

    assert mount._pending_goto_refine is None
    assert mount.sync_calls == []
    assert mount.goto_calls == []


def _predictive_mount(monkeypatch, inverted=False):
    clock = [1000.0]
    observation = [(10.0, 0.0, 1000.0)]
    mount = DummyConnectedMount()
    monkeypatch.setattr(mci.time, "time", lambda: clock[0])
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: observation[0])
    monkeypatch.setattr(mount, "_cached_tracking_enabled", lambda: True)
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda error: True)
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, inverted))
    mount._confirmed_guide_rates = (0.5, 0.5)
    mount.toggle_guide_correction(True, 10.0, 0.0, 3.0, predictive_tracking=True)
    for elapsed in (0, 3, 6):
        clock[0] = 1000.0 + elapsed
        observation[0] = (10.0 - elapsed * 2 / 3600, 0.0, clock[0])
        mount._check_guide_correction()
    return mount, clock, observation


@pytest.mark.parametrize("inverted", [False, True])
def test_retired_prediction_flag_cannot_send_between_solves(monkeypatch, inverted):
    mount, clock, observation = _predictive_mount(monkeypatch, inverted)
    assert not mount._guide_predictive_tracking
    assert mount._guide_correction_mode == "complete"
    assert not mount.client.numbers
    for tick in range(1, 16):
        clock[0] = 1006.0 + tick * 0.2
        mount._check_guide_correction()
    assert not mount.client.numbers
    assert mount._guide_correction_last_solve_time == observation[0][2]


@pytest.mark.parametrize(
    "guard", ["stale", "manual", "goto", "off", "disconnect", "disable", "stop"]
)
def test_predictive_tracking_stops_at_control_boundaries(monkeypatch, guard):
    mount, clock, _ = _predictive_mount(monkeypatch)
    clock[0] += 1
    if guard == "stale":
        clock[0] += 20
    elif guard == "manual":
        mount._manual_motion_direction = "east"
    elif guard == "goto":
        mount._goto_motion = {"started_at": clock[0]}
    elif guard == "off":
        monkeypatch.setattr(mount, "_cached_tracking_enabled", lambda: False)
    elif guard == "disconnect":
        mount.mark_disconnected("test")
    elif guard == "disable":
        mount.toggle_guide_correction(False)
    elif guard == "stop":
        monkeypatch.setattr(mount, "_apply_indi_properties", lambda *a, **k: True)
        assert mount.stop_mount()
    previous_count = len(mount.client.numbers)
    mount._check_guide_correction()
    assert len(mount.client.numbers) == previous_count


def test_predictive_tracking_reversal_disables_feedforward(monkeypatch):
    mount, clock, observation = _predictive_mount(monkeypatch)
    clock[0] += 3
    observation[0] = (10.001, 0.0, clock[0])
    previous_count = len(mount.client.numbers)
    mount._check_guide_correction()
    assert len(mount.client.numbers) == previous_count


def test_initial_alignment_does_not_enable_predictive_tracking(monkeypatch):
    mount, clock, _ = _predictive_mount(monkeypatch)
    mount.toggle_guide_correction(True, 10.0, 0.0, 3.0)
    clock[0] += 1
    previous_count = len(mount.client.numbers)
    mount._check_guide_correction()
    assert not mount._guide_predictive_tracking
    assert len(mount.client.numbers) == previous_count


def test_old_drift_history_cannot_restore_predictive_pulses(monkeypatch):
    mount, clock, _ = _predictive_mount(monkeypatch)
    mount._guide_drift = SimpleNamespace(rate=(5.0, 0.0), pulse_remainder=[100.0, 0.0])
    for tick in range(1, 10):
        clock[0] = 1006.0 + tick * 0.201
        mount._check_guide_correction()
    assert not mount.client.numbers


def test_regular_pulse_has_no_post_solve_settling_delay(monkeypatch):
    mount, clock, _ = _predictive_mount(monkeypatch)
    clock[0] += 1
    mount._send_guide_pulse("east", 100)
    assert mount._guide_pulse_until == pytest.approx(clock[0] + 0.1)


def test_guide_correction_requires_a_target():
    mount = DummyMountControl()

    assert not mount.toggle_guide_correction(enabled=True)
    assert not mount._guide_correction_enabled


def _pulse_correction_mount(monkeypatch, axis_errors=(0.2, 0.03)):
    clock = [1000.0]
    observation = [999.9]
    monkeypatch.setattr(mci.time, "time", lambda: clock[0])
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyConnectedMount()
    mount.shared_state = DummySharedState(DummySolution(10.1, 20.0, 999.9))
    monkeypatch.setattr(
        mount, "_current_plate_solve", lambda: (10.1, 20.0, observation[0])
    )
    errors = list(axis_errors)
    monkeypatch.setattr(mci.calc_utils, "pointing_axis_errors", lambda *args: errors)
    motions = []
    monkeypatch.setattr(
        mount,
        "_apply_indi_properties",
        lambda props, *args: motions.append(props) or True,
    )
    pulses = []
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_apply_guide_pulse", lambda *args: pulses.append(args))
    assert mount.toggle_guide_correction(True, 10.0, 20.0, 1.5)
    return mount, clock, observation, errors, motions, pulses


def _slew_rate_ack(mount, rate, state="ok"):
    mount.receive_sync_property(
        "TELESCOPE_SLEW_RATE", state, {str(rate): True}, mount._client_generation
    )


def test_goto_rate_uses_driver_readback_and_ignores_previous_connection(monkeypatch):
    mount = DummyConnectedMount()
    monkeypatch.setattr(mount.device, "getDeviceName", lambda: "LX200 OnStepX")
    epoch = mount._client_generation
    prop = "ONSTEPX_GOTO_RATE"
    assert not mount.set_goto_rate(50, epoch)
    mount.receive_sync_property(prop, "ok", {"PERCENT": 150.0}, epoch)
    assert not mount.set_goto_rate(0, epoch)
    mount.handle_command(
        {"type": "set_goto_rate", "percent": 100, "connection_epoch": epoch}
    )
    assert mount.client.numbers == [("LX200 OnStepX", prop, {"PERCENT": 100})]
    assert mount._status_fields()["goto_rate"]["percent"] == 150
    mount.receive_sync_property(prop, "alert", {"PERCENT": 150.0}, epoch)
    assert mount._goto_rate_status()["state"] == "alert"
    mount.receive_sync_property(prop, "ok", {"PERCENT": 100.0}, epoch)
    assert mount._goto_rate_status()["percent"] == 100
    mount._client_generation += 1
    assert mount._goto_rate_status() is None
    assert not mount.set_goto_rate(50, epoch)
    assert not mount.client.switches


@pytest.mark.parametrize("mount_type", ["Alt/Az", "Equatorial"])
def test_onstep_pulses_use_equatorial_residuals_for_both_mount_types(
    monkeypatch, mount_type
):
    mount = DummyConnectedMount()
    mount.shared_state = DummySharedState(DummySolution(10, 45, 1000))
    mount._guide_mount_type = mount_type
    mount._guide_correction_accuracy_arcmin = 1
    mount._confirmed_guide_rates = (1.0, 1.0)
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, False))
    requested = []
    monkeypatch.setattr(
        mount,
        "_send_optical_guide_pulse",
        lambda direction, duration, residual: requested.append((direction, residual)),
    )
    expected = (-360, 360 * math.cos(math.radians(45)))
    assert mount._guide_pulse_errors(10, 45, 10.1, 44.9) == pytest.approx(expected)
    mount._apply_guide_pulse(10, 45, 10.1, 44.9, 1)
    assert [direction for direction, _ in requested] == ["south", "east"]
    assert [residual for _, residual in requested] == pytest.approx(expected)


def test_altaz_holdover_uses_the_same_equatorial_residual_as_optical_pulses(
    monkeypatch,
):
    mount, _clock, _observation, _errors, _motions, _pulses = _pulse_correction_mount(
        monkeypatch, axis_errors=(0.03, 0.02)
    )
    mount._guide_mount_type = "Alt/Az"
    mount._guide_continue_on_solve_loss = True
    mount._check_guide_correction()
    assert mount._guide_holdover.sample[1] == pytest.approx(
        mount._guide_pulse_errors(10.1, 20, 10, 20)
    )


def test_solver_outage_executes_residual_once_and_resumes_on_new_solve(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "time", lambda: clock[0])
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyConnectedMount()
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda error: True)
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, False))
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: None)
    mount._confirmed_guide_rates = (1.0, 1.0)
    mount.toggle_guide_correction(True, 10, 20, 0.5, continue_on_solve_loss=True)
    mount._guide_holdover.observe(1000, (100, 0))
    for second in range(0, 100):
        clock[0] = 1000 + second
        mount._check_guide_correction()
    durations = [
        values.get("TIMED_GUIDE_N", 0) for _, _, values in mount.client.numbers
    ]
    # Brake into the inner half-accuracy band instead of spending all residual
    # from an old frame. Never overshoot or keep sending after reaching it.
    assert 85 <= sum(durations) * mci.SIDEREAL_ARCSEC_PER_SEC / 1000 <= 100
    count = len(mount.client.numbers)
    clock[0] += 86400
    mount._check_guide_correction()
    assert len(mount.client.numbers) == count
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: (10, 20, clock[0]))
    monkeypatch.setattr(mount, "_guide_axis_error", lambda *args: 0)
    mount._check_guide_correction()
    assert mount._guide_correction_mode == "complete"
    assert mount._guide_holdover.residual(clock[0]) == pytest.approx((0, 0))
    mount.toggle_guide_correction(False)
    assert mount._guide_holdover.residual(clock[0]) is None


def test_centered_holdover_cannot_rearm_from_extrapolated_drift(monkeypatch):
    mount, clock, observe = _wind_tracking_mount(monkeypatch)
    observe(0.75)
    mount._guide_holdover.rate = (5.0, 5.0)
    clock[0] += 30
    mount._check_guide_correction()
    assert not mount.client.numbers
    assert not mount._guide_centering_active
    # A fresh sustained departure still starts correction normally.
    observe(1.25)
    assert not mount.client.numbers
    observe(1.25, elapsed=1.0)
    assert mount.client.numbers


@pytest.mark.parametrize("error,travel", [(45, 11.25), (120, 37.6025)])
def test_holdover_brakes_near_but_keeps_full_far_pulse_budget(
    monkeypatch, error, travel
):
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "time", lambda: clock[0])
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyConnectedMount()
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda error: True)
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, False))
    mount._confirmed_guide_rates = (1.0, 1.0)
    mount.toggle_guide_correction(True, 10, 20, 1, continue_on_solve_loss=True)
    mount._guide_centering_active = True
    mount._guide_holdover.observe(clock[0], (error, 10))
    mount._check_guide_holdover()
    assert len(mount.client.numbers) == 1  # Other axis is inside its deadband.
    duration = mount.client.numbers[0][2]["TIMED_GUIDE_N"]
    assert duration * mci.SIDEREAL_ARCSEC_PER_SEC / 1000 == pytest.approx(
        travel, abs=0.016
    )


def test_limit_stops_axes_and_tracking_and_latches_all_future_motion(monkeypatch):
    from PiFinder.tracking_commands import PriorityMountQueue, stale_command

    mount = DummyConnectedMount()
    mount.mount_queue = PriorityMountQueue()
    epoch = mount.mount_queue.control_epoch
    mount._guide_correction_enabled = True
    mount._guide_holdover.observe(time.monotonic(), (100, 100))
    properties = []
    monkeypatch.setattr(
        mount,
        "_apply_indi_properties",
        lambda props, *args: properties.extend(props) or True,
    )
    monkeypatch.setattr(mount, "_confirm_tracking_state", lambda enabled: True)
    reason = ["upper elevation limit"]
    monkeypatch.setattr(mount, "_motion_limit_reason", lambda *args: reason[0])
    mount._check_motion_limits()
    assert any("ABORT=On" in prop for prop in properties)
    assert any("TRACK_OFF=On" in prop for prop in properties)
    assert mount._motion_limit["latched"]
    assert not mount._guide_correction_enabled
    assert mount._guide_holdover.sample is None
    assert stale_command(
        {"type": "goto_target", "_control_epoch": epoch}, mount.mount_queue
    )
    reason[0] = ""
    assert not mount._send_guide_pulse("north", 100)
    assert not mount.manual_move("north")
    assert not mount.goto_target(10, 20)
    assert not mount.set_tracking(True)
    mount.handle_command(
        {"type": "set_tracking", "enabled": True, "origin": "goto_guide_service"}
    )
    assert mount._motion_limit["latched"]
    mount.handle_command({"type": "set_tracking", "enabled": True})
    assert not mount._motion_limit


def test_tracking_can_seed_the_already_consumed_arrival_frame(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "time", lambda: clock[0])
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyConnectedMount()
    mount.toggle_guide_correction(True, 10, 20, 0.5, continue_on_solve_loss=True)
    mount._guide_correction_last_solve_time = 999.9
    mount._guide_observation_after_wall = 999
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: (10, 19.999, 999.9))
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: False)
    mount._check_guide_correction()
    assert mount._guide_holdover.residual(1000) == pytest.approx((3.6, 0))
    mount._guide_holdover.reset()
    mount._guide_observation_after_wall = 1000.1
    mount._check_guide_correction()
    assert mount._guide_holdover.sample is None


def _latched_goto_mount(monkeypatch):
    mount, command = _sync_limit_test_mount(monkeypatch)
    mount._motion_limit = {"latched": True, "message": "Above Overhead limit"}
    mount._pending_motion_limit = "Above Overhead limit"
    mount._last_fresh_onstep_status_at = time.monotonic()
    monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "nNpvAT220")
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD", "ok", {"RA": 0, "DEC": 0}, mount._client_generation
    )
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: False)
    command["acknowledge_motion_limit"] = True
    return mount, command


def test_new_goto_recovers_limit_with_fresh_sync_and_retains_ack_gates(monkeypatch):
    mount, command = _latched_goto_mount(monkeypatch)
    mount.handle_command(command)
    assert not mount._motion_limit
    assert mount._motion_limit_ack == {"request_id": "first", "cleared": True}
    assert mount._pending_sync_goto["stage"] == "waiting_sync_mode"
    mount._check_motion_limits()
    assert not mount._motion_limit
    assert mount.moves == []
    assert not any(switch[2] == "TRACK_ON" for switch in mount.client.switches)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 132 / 15, "DEC": 49.5})
    assert mount.moves == []
    _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
    assert mount.moves == [(140.0, 45.0)]


@pytest.mark.parametrize(
    "blocked",
    [
        "fault",
        "stale",
        "unknown",
        "busy",
        "parked",
        "disconnected",
        "no_position",
        "sync_limit",
        "target_limit",
        "invalid",
        "automatic",
    ],
)
def test_new_goto_cannot_clear_unsafe_or_unverified_limit(monkeypatch, blocked):
    mount, command = _latched_goto_mount(monkeypatch)
    if blocked == "fault":
        monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "nNpvAT223")
    elif blocked == "stale":
        mount._last_fresh_onstep_status_at -= 10
    elif blocked == "unknown":
        monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "")
    elif blocked == "busy":
        monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: True)
    elif blocked == "parked":
        monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "nNPvAT220")
    elif blocked == "disconnected":
        mount.connected = False
    elif blocked == "no_position":
        mount._sync_property_receipts.clear()
    elif blocked == "sync_limit":
        command.update(sync_ra=0, sync_dec=0)
    elif blocked == "target_limit":
        command.update(ra=0, dec=0)
    elif blocked == "invalid":
        command["sync_dec"] = float("nan")
    elif blocked == "automatic":
        command.pop("acknowledge_motion_limit")
    mount.handle_command(command)
    assert mount._motion_limit["latched"]
    assert mount._pending_sync_goto is None
    assert mount.moves == []
    assert mount.client.switches == []
    if blocked != "automatic":
        assert mount._motion_limit_ack["cleared"] is False


def test_direct_goto_limit_recovery_checks_current_mount_frame(monkeypatch):
    mount, command = _latched_goto_mount(monkeypatch)
    command["type"] = "goto_target"
    mount.handle_command(command)
    assert mount._motion_limit["latched"]
    assert mount.moves == []
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD",
        "ok",
        {"RA": 132 / 15, "DEC": 49.5},
        mount._client_generation,
    )
    monkeypatch.setattr(
        mount,
        "goto_target",
        lambda ra, dec, **kwargs: mount.moves.append((ra, dec)) or True,
    )
    mount.handle_command(command)
    assert not mount._motion_limit
    assert mount.moves == [(140.0, 45.0)]


@pytest.mark.parametrize("latched", [False, True])
def test_expired_limit_goto_cannot_start_even_after_external_unlock(
    monkeypatch, latched
):
    mount, command = _latched_goto_mount(monkeypatch)
    if not latched:
        mount._motion_limit = {}
        mount._pending_motion_limit = ""
    command["limit_recovery_deadline"] = time.monotonic() - 1
    mount.handle_command(command)
    assert mount._motion_limit_ack["cleared"] is False
    assert mount._pending_sync_goto is None
    assert mount.client.switches == []
    assert mount.moves == []


def test_tracking_guide_does_not_enable_manual_approach(monkeypatch):
    mount, _clock, _observation, _errors, motions, pulses = _pulse_correction_mount(
        monkeypatch
    )
    mount.toggle_guide_correction(True, 10.0, 20.0, 1.5)
    mount._check_guide_correction()
    assert not motions and len(pulses) == 1


def test_body_updates_preserve_guide_history_and_respect_takeover():
    mount = DummyMountControl()
    mount.handle_command(
        dict(
            type="toggle_guide_correction",
            enabled=True,
            target_ra=359.99,
            target_dec=20.0,
            body_session="moon",
        )
    )
    mount._guide_correction_last_solve_time = 345.0
    mount._guide_pulse_worsening = 2
    mount._guide_observation_after_wall = 347.0
    update = dict(
        type="update_guide_target",
        body_session="moon",
        target_ra=0.01,
        target_dec=20.001,
    )
    mount.handle_command(update)
    assert mount._guide_correction_target == (0.01, 20.001)
    assert mount._guide_correction_last_solve_time == 345.0
    assert mount._guide_pulse_worsening == 2
    assert mount._guide_observation_after_wall == 347.0
    for fields in (
        dict(body_session="old", target_ra=0.02),
        dict(target_dec=float("nan")),
        dict(target_ra=1),
        dict(target_ra=0.02, _control_epoch=99),
    ):
        mount.handle_command({**update, **fields})
        assert mount._guide_correction_target == (0.01, 20.001)
    mount.toggle_guide_correction(False)
    mount.handle_command(dict(update, target_ra=0.02))
    assert not mount._guide_correction_enabled
    assert mount._guide_correction_target == (0.01, 20.001)
    mount.toggle_guide_correction(True, 0.03, 20)
    mount.handle_command(update)
    assert mount._guide_correction_target == (0.03, 20)


def test_guide_correction_does_not_pulse_inside_accuracy():
    solve_time = time.time()
    mount = DummyMountControl(DummySharedState(DummySolution(10.0, 20.0, solve_time)))
    mount._last_goto_target = (10.0, 20.0)

    assert mount.toggle_guide_correction(enabled=True, accuracy_arcmin=1.0)
    mount._guide_correction_next_at = time.monotonic() - 1.0
    mount._check_guide_correction()

    assert mount._manual_motion_direction is None


def test_recovery_guide_rejects_pre_arrival_solve_from_shared_state(monkeypatch):
    clock = [1004.0]
    monkeypatch.setattr(mci.time, "time", lambda: clock[0])
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    state = DummySharedState(DummySolution(100.0, 20.2, 1000.0))
    mount = DummyConnectedMount()
    mount.shared_state = state
    monkeypatch.setattr(mount, "_guide_axis_error", lambda *args: 12.0)
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda error: True)
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, False))
    mount._confirmed_guide_rates = (0.5, 0.5)
    mount.handle_command(
        {
            "type": "toggle_guide_correction",
            "enabled": True,
            "target_ra": 100.0,
            "target_dec": 20.0,
            "accuracy_arcmin": 3.0,
            "predictive_tracking": True,
            "observation_after_wall": 1001.0,
        }
    )
    mount._check_guide_correction()
    assert not mount.client.numbers
    assert mount._guide_correction_last_solve_time == 0.0

    # An actual post-arrival error is still corrected normally.
    state._solution = DummySolution(100.0, 20.2, 1002.0)
    mount._check_guide_correction()
    assert mount.client.numbers[-1][1:] == (
        "TELESCOPE_TIMED_GUIDE_NS",
        {"TIMED_GUIDE_N": 0.0, "TIMED_GUIDE_S": 2500.0},
    )


def test_tracking_remeasures_after_each_bounded_pulse(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "time", lambda: clock[0])
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyConnectedMount()
    observation = [(10.03, 20.0, clock[0])]
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: observation[0])
    monkeypatch.setattr(mount, "_guide_axis_error", lambda *args: 1.8)
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda error: True)
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, False))
    mount._confirmed_guide_rates = (1.0, 1.0)
    mount.toggle_guide_correction(True, 10.0, 20.0, 0.5)
    mount._check_guide_correction()
    assert mount.client.numbers[-1][2] == {
        "TIMED_GUIDE_E": 0.0,
        "TIMED_GUIDE_W": 2500.0,
    }
    assert mount._manual_motion_queue_timeout() == pytest.approx(0.1)
    sent = len(mount.client.numbers)
    clock[0] = 1001.0
    observation[0] = (10.03, 20.0, clock[0])
    mount._check_guide_correction()
    assert len(mount.client.numbers) == sent  # Same timer need not be extended.
    assert mount._guide_pulse_until == pytest.approx(1002.5)
    clock[0] = 1001.1
    mount._check_guide_correction()
    assert len(mount.client.numbers) == sent  # Never replay an observation.
    clock[0] = 1007.0
    mount._check_guide_correction()
    assert len(mount.client.numbers) == sent
    observation[0] = (10.03, 20.0, clock[0])
    mount._check_guide_correction()
    assert len(mount.client.numbers) == sent + 1


@pytest.mark.parametrize("solve_time", [980.0, 1001.0, float("nan"), float("inf")])
def test_guide_correction_rejects_old_or_invalid_solve_then_resumes(
    monkeypatch, solve_time
):
    monkeypatch.setattr(mci.time, "time", lambda: 1000.0)
    state = DummySharedState(DummySolution(9.9, 20.0, solve_time))
    mount = DummyConnectedMount()
    mount.shared_state = state
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, False))
    mount._confirmed_guide_rates = (1.0, 1.0)
    mount._last_goto_target = (10.0, 20.0)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda error: True)
    assert mount.toggle_guide_correction(enabled=True, accuracy_arcmin=1.0)
    mount._guide_correction_next_at = 0.0
    mount._check_guide_correction()
    assert mount._manual_motion_direction is None
    assert mount._guide_correction_last_solve_time == 0.0

    state._solution = DummySolution(9.9, 20.0, 999.0)
    mount._check_guide_correction()
    assert mount._manual_motion_direction is None
    assert mount.client.numbers[-1][1] == "TELESCOPE_TIMED_GUIDE_WE"
    assert mount.client.numbers[-1][2]["TIMED_GUIDE_E"] > 0
    assert mount._guide_correction_last_solve_time == 999.0


def test_pulse_event_preserves_each_axis_and_distinguishes_rejected_send(caplog):
    mount = DummyConnectedMount()
    mount._guide_correction_observation = {"frame_id": 42, "exposure_end": 1000.0}
    mount._guide_correction_target = (10.0, 20.0)
    with caplog.at_level("INFO", logger=mci.logger.name):
        assert mount._send_guide_pulse("north", 2500)
        mount.client.set_number = lambda *args: False
        assert not mount._send_guide_pulse("west", 200)
    events = [
        json.loads(r.message.split("Guide pulse event ", 1)[1])
        for r in caplog.records
        if r.message.startswith("Guide pulse event ")
    ]
    assert [e["direction"] for e in events] == ["north", "west"]
    assert events[0]["observation"]["frame_id"] == 42
    assert events[0]["expected_end_monotonic"] == pytest.approx(
        events[0]["returned_monotonic"] + 2.5
    )
    assert events[1]["expected_end_monotonic"] is None
    assert all(e["end_confirmed"] is False for e in events)


def test_retained_solve_is_not_labelled_with_newer_failed_frame():
    solution = DummySolution(9.9, 20.0, 999.0)
    solution.last_solve_attempt = 1000.0
    solution.diagnostics = SimpleNamespace(FrameId=43, solve_path="cedar_512")
    mount = DummyMountControl(DummySharedState(solution))
    assert mount._current_plate_solve() == (9.9, 20.0, 999.0)
    assert mount._guide_correction_observation["frame_id"] is None
    assert mount._guide_correction_observation["solve_path"] is None

    solution.last_solve_attempt = 999.0
    assert mount._current_plate_solve() == (9.9, 20.0, 999.0)
    assert mount._guide_correction_observation["frame_id"] == 43


def test_guide_rate_boosts_to_fast_for_large_error(monkeypatch):
    mount = DummyConnectedMount()
    mount._guide_correction_accuracy_arcmin = 6.0
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (0.5, 0.5))

    mount._select_guide_rate_for_error(60.0)

    assert mount.client.numbers[-1] == (
        "LX200 OnStep",
        "GUIDE_RATE",
        {
            "GUIDE_RATE_WE": mci.GUIDE_RATE_FAST_X,
            "GUIDE_RATE_NS": mci.GUIDE_RATE_FAST_X,
        },
    )
    assert mount._guide_rate_boosted
    assert mount._guide_rate_writable is True


def test_three_arcmin_refine_uses_fast_rate_for_observed_near_error(monkeypatch):
    """A roughly 0.1-degree miss should no longer enter the slow fine band."""
    mount = DummyConnectedMount()
    mount._guide_correction_accuracy_arcmin = 3.0
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (0.5, 0.5))

    mount._select_guide_rate_for_error(8.0)

    assert mount.client.numbers[-1][2] == {
        "GUIDE_RATE_WE": mci.GUIDE_RATE_FAST_X,
        "GUIDE_RATE_NS": mci.GUIDE_RATE_FAST_X,
    }
    assert mount._guide_rate_boosted


def test_guide_rate_drops_to_fine_inside_fast_band(monkeypatch):
    mount = DummyConnectedMount()
    mount._guide_correction_accuracy_arcmin = 6.0
    mount._guide_rate_boosted = True
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (1.0, 1.0))

    # 10' error is above the 6' accuracy but inside the 12' fast band.
    mount._select_guide_rate_for_error(10.0)

    assert mount.client.numbers[-1][2] == {
        "GUIDE_RATE_WE": mci.GUIDE_RATE_FINE_X,
        "GUIDE_RATE_NS": mci.GUIDE_RATE_FINE_X,
    }
    assert not mount._guide_rate_boosted


def test_guide_rate_not_rewritten_when_already_at_desired(monkeypatch):
    mount = DummyConnectedMount()
    mount._guide_correction_accuracy_arcmin = 6.0
    mount._guide_rate_needs_reassert = False
    mount._confirmed_guide_rates = (1.0, 1.0)
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (1.0, 1.0))

    mount._select_guide_rate_for_error(60.0)

    assert mount.client.numbers == []
    assert mount._guide_rate_boosted


def test_guide_rate_hysteresis_avoids_repeated_writes_at_boundary():
    mount = DummyConnectedMount()
    mount._guide_correction_accuracy_arcmin = 3.0
    assert mount._select_guide_rate_for_error(6.1)
    mount.client.numbers.clear()
    for error in (5.9, 6.05, 5.8, 6.1):
        assert mount._select_guide_rate_for_error(error)
    assert not mount.client.numbers
    assert mount._select_guide_rate_for_error(5.3)
    assert len(mount.client.numbers) == 1
    assert mount.client.numbers[0][2] == {"GUIDE_RATE_WE": 0.5, "GUIDE_RATE_NS": 0.5}


def test_guide_disable_does_not_change_in_flight_pulse_speed():
    mount = DummyConnectedMount()
    mount._guide_rate_boosted = True

    assert mount.toggle_guide_correction(enabled=False)

    assert mount.client.numbers == []
    assert not mount._guide_rate_boosted


def test_guide_rate_write_rejection_stops_future_attempts(monkeypatch):
    mount = DummyConnectedMount()
    mount._guide_correction_accuracy_arcmin = 6.0
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (0.5, 0.5))
    monkeypatch.setattr(mount.client, "set_number", lambda *args, **kwargs: False)

    mount._select_guide_rate_for_error(60.0)

    assert mount._guide_rate_writable is False
    assert not mount._guide_rate_boosted

    attempts = []
    monkeypatch.setattr(
        mount, "_set_guide_rate", lambda rate: attempts.append(rate) or True
    )
    mount._select_guide_rate_for_error(60.0)
    mount._guide_rate_boosted = True
    mount._restore_fine_guide_rate()

    assert attempts == []


def test_manual_speed_resets_to_48x_and_guide_profile_survives_restart():
    mount = DummyMountControl()
    assert mount.set_slew_rate(9)
    assert mount.set_guide_rate(1.0)
    restored = DummyMountControl()
    assert (restored.slew_rate, restored.guide_rate_we, restored.guide_rate_ns) == (
        7,
        1.0,
        1.0,
    )
    assert restored.set_slew_rate(6)
    assert restored.set_guide_rate(0.5)
    again = DummyMountControl()
    assert (again.slew_rate, again.guide_rate_we, again.guide_rate_ns) == (7, 0.5, 0.5)


def test_manual_speed_ignores_saved_value_and_never_writes_config(monkeypatch):
    cfg = mci.config.Config()
    cfg.set_option("indi_manual_slew_rate", 2)
    saved = cfg.config_file_path.read_bytes()

    def unexpected_write(self):
        pytest.fail("Runtime manual speed wrote persistent configuration")

    monkeypatch.setattr(mci.config.Config, "dump_config", unexpected_write)
    mount = DummyMountControl()
    assert mount.slew_rate == 7
    for requested, expected in ((6, 6), (9, 9), (10, 9), (-1, 0), (7, 7)):
        assert mount.set_slew_rate(requested)
        assert mount.refresh_slew_rate() == expected
        assert mount._status_fields()["manual_slew_rate"] == expected
        assert cfg.config_file_path.read_bytes() == saved
    assert DummyMountControl().slew_rate == 7


def test_manual_then_guide_reasserts_even_when_guide_cache_matches(monkeypatch):
    mount = DummyConnectedMount()
    mount.slew_rate = 7
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (0.5, 0.5))
    assert mount._select_guide_rate_for_error(0.0)
    assert mount._slew_rate_polluted
    assert mount._reassert_slew_rate()
    assert mount._guide_rate_needs_reassert
    assert mount._select_guide_rate_for_error(0.0)
    assert len(mount.client.numbers) == 2
    assert mount.client.switches[-1][-1] == "7"
    assert mount.slew_rate == 7
    # A second guide-only cycle may reuse the known selector.
    assert mount._select_guide_rate_for_error(0.0)
    assert len(mount.client.numbers) == 2


def test_automatic_guide_boost_does_not_persist_over_fine_profile(monkeypatch):
    mount = DummyConnectedMount()
    assert mount.set_guide_rate(0.25)
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (0.25, 0.25))
    assert mount._select_guide_rate_for_error(60.0)
    assert mount.client.numbers[-1][2] == {"GUIDE_RATE_WE": 1.0, "GUIDE_RATE_NS": 1.0}
    restored = DummyMountControl()
    assert (restored.guide_rate_we, restored.guide_rate_ns) == (0.25, 0.25)


def test_speed_refresh_ignores_temporary_driver_guide_selector(monkeypatch):
    mount = DummyConnectedMount()
    mount.slew_rate = 7
    monkeypatch.setattr(mount, "_read_driver_slew_rate", lambda: 1)
    assert mount.refresh_slew_rate() == 7
    monkeypatch.setattr(mount, "_device_is_connected", lambda: True)
    monkeypatch.setattr(mount, "_read_cached_current_position", lambda: None)
    mount._last_status_heartbeat_at = 0.0
    mount._write_status_heartbeat()
    assert mount.slew_rate == 7


def test_manual_speed_change_applies_after_unsupported_driver_pulse_ends(monkeypatch):
    mount = DummyConnectedMount()
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount._guide_pulse_until = clock[0] + 2.5
    assert mount.set_slew_rate(6)
    assert mount.client.switches == []
    assert mount.slew_rate == 6
    clock[0] += 2.5
    mount._check_manual_speed_request()
    assert mount.client.switches[-1][1:] == ("TELESCOPE_SLEW_RATE", "6")
    assert mount._manual_speed_apply_state == "waiting_ack"


def test_guide_setting_during_manual_move_only_saves():
    mount = DummyConnectedMount()
    mount._manual_motion_direction = "east"
    mount._manual_motion_origin = "user"
    assert mount.set_guide_rate(0.25)
    assert mount.client.numbers == []
    assert mount.client.switches == []
    assert not mount._select_guide_rate_for_error(50.0)
    assert DummyMountControl().guide_rate_we == 0.25


@pytest.mark.parametrize("reject", ["none", "abort", "speed"])
def test_manual_takeover_orders_abort_speed_then_motion(monkeypatch, reject):
    mount = DummyConnectedMount()
    mount._guide_pulse_until = time.monotonic() + 2.5
    events = []

    def apply(properties, *args):
        is_abort = any("ABORT" in p for p in properties)
        events.append("abort" if is_abort else "motion")
        return not (reject == "abort" and is_abort)

    def switch(*args):
        events.append("speed")
        return reject != "speed"

    monkeypatch.setattr(mount, "_apply_indi_properties", apply)
    monkeypatch.setattr(mount.client, "set_switch", switch)
    monkeypatch.setattr(mount, "_publish_manual_motion_progress", lambda **kwargs: None)
    assert mount.manual_move("east") is (reject == "none")
    expected = {
        "none": ["abort", "speed", "motion"],
        "abort": ["abort"],
        "speed": ["abort", "speed"],
    }
    assert events == expected[reject]


def test_short_user_move_disables_tracking_correction_before_service_tick(monkeypatch):
    mount = DummyConnectedMount()
    monkeypatch.setattr(mount, "_apply_indi_properties", lambda *args: True)
    mount._guide_correction_enabled = True
    mount._guide_correction_target = (10.0, 20.0)
    monkeypatch.setattr(mount, "_publish_manual_motion_progress", lambda **kwargs: None)
    assert mount.manual_move("north")
    assert not mount._guide_correction_enabled
    assert mount.stop_mount()
    # Releasing a key must not wake correction toward the pre-move target,
    # even before the slower guide-service process can consume the event.
    monkeypatch.setattr(
        mount, "_current_plate_solve", lambda: pytest.fail("old target resumed")
    )
    mount._check_guide_correction()


@pytest.mark.parametrize("rate", [float("nan"), float("inf"), 0, -1, 241])
def test_invalid_guide_settings_do_not_replace_saved_profile(rate):
    mount = DummyMountControl()
    assert mount.set_guide_rate(0.5)
    assert not mount.set_guide_rate(rate)
    assert DummyMountControl().guide_rate_we == 0.5


def test_rejected_guide_rate_prevents_pulse(monkeypatch):
    mount = DummyConnectedMount()
    mount._guide_correction_enabled = True
    mount._guide_correction_target = (10.0, 20.0)
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: (9.9, 20.0, time.time()))
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (0.5, 0.5))
    monkeypatch.setattr(mount, "_set_guide_rate", lambda rate: False)
    pulses = []
    monkeypatch.setattr(mount, "_apply_guide_pulse", lambda *args: pulses.append(args))
    mount._check_guide_correction()
    assert pulses == []


def test_pulse_waits_for_fresh_guide_readback_without_consuming_solve(monkeypatch):
    mount = DummyConnectedMount()
    mount.auto_ack_guide = False
    mount._guide_correction_enabled = True
    mount._guide_correction_target = (10.0, 20.0)
    mount._guide_correction_accuracy_arcmin = 1.0
    solve_time = time.time()
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: (9.9, 20.0, solve_time))
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    pulses = []
    monkeypatch.setattr(mount, "_apply_guide_pulse", lambda *args: pulses.append(args))
    mount.receive_sync_property(
        "GUIDE_RATE",
        "ok",
        {"GUIDE_RATE_WE": 1.0, "GUIDE_RATE_NS": 1.0},
        mount._client_generation,
    )
    mount._check_guide_correction()
    assert not pulses
    assert mount._guide_correction_last_solve_time == 0.0
    # A cached matching value and a busy acknowledgement cannot start motion.
    mount._check_guide_correction()
    mount.receive_sync_property(
        "GUIDE_RATE",
        "busy",
        {"GUIDE_RATE_WE": 1.0, "GUIDE_RATE_NS": 1.0},
        mount._client_generation,
    )
    mount._check_guide_correction()
    assert not pulses
    mount.receive_sync_property(
        "GUIDE_RATE",
        "ok",
        {"GUIDE_RATE_WE": 1.0, "GUIDE_RATE_NS": 1.0},
        mount._client_generation,
    )
    mount._check_guide_correction()
    assert len(pulses) == 1
    assert mount._guide_correction_last_solve_time == solve_time
    mount._check_guide_correction()
    assert len(pulses) == 1


@pytest.mark.parametrize(
    "failure", ["alert", "timeout", "mismatch", "disconnect", "manual"]
)
def test_guide_confirmation_failure_or_takeover_blocks_late_pulse(monkeypatch, failure):
    mount = DummyConnectedMount()
    mount.auto_ack_guide = False
    assert not mount._select_guide_rate_for_error(0.0)
    if failure in {"alert", "mismatch"}:
        mount.receive_sync_property(
            "GUIDE_RATE",
            "alert" if failure == "alert" else "ok",
            {"GUIDE_RATE_WE": 1.0, "GUIDE_RATE_NS": 1.0},
            mount._client_generation,
        )
    if failure in {"timeout", "mismatch"}:
        mount._pending_guide_rate["deadline"] = 0.0
    if failure == "disconnect":
        mount.mark_disconnected("test")
    elif failure == "manual":
        monkeypatch.setattr(mount, "_apply_indi_properties", lambda *args: True)
        monkeypatch.setattr(
            mount, "_publish_manual_motion_progress", lambda **kwargs: None
        )
        assert mount.manual_move("east")
    else:
        assert mount._finish_guide_rate_request() is False
    mount.receive_sync_property(
        "GUIDE_RATE",
        "ok",
        {"GUIDE_RATE_WE": 0.5, "GUIDE_RATE_NS": 0.5},
        mount._client_generation,
    )
    assert not mount._select_guide_rate_for_error(0.0)


def test_mount_failure_reaches_lcd_even_when_heartbeat_replaces_status():
    import queue

    mount = DummyMountControl()
    alerts = queue.Queue()
    mount.error_notifier.queue = alerts
    mount._write_controller_status("sync_failed", "Driver rejected coordinates")
    mount._write_controller_status("connected", "Mount position updated")
    mount._write_controller_status("sync_failed", "Driver rejected coordinates")
    assert alerts.qsize() == 1
    alert = alerts.get_nowait()
    assert alert["type"] == "operation_error"
    assert alert["code"] == "sync_failed"
    assert alert["message"] == "Driver rejected coordinates"


def _initial_site_mount(monkeypatch):
    mount = DummyConnectedMount()
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mount, "_use_direct_onstep_location_time_sync", lambda: False)
    monkeypatch.setattr(
        mount,
        "_shared_location_time_values",
        lambda *a, **kw: (37.5, 127.0, 30.0, "2026-07-01T14:45:00+00:00"),
    )
    monkeypatch.setattr(mount, "_sync_location_time_once", lambda *a, **kw: True)
    monkeypatch.setattr(
        mount.client, "unpark_mount", lambda device: True, raising=False
    )
    monkeypatch.setattr(mount, "set_tracking", lambda enabled: True)
    assert mount.sync_location_time()
    return mount, clock


def _site_ack(mount, state="ok", lat=37.5, lon=127.0):
    mount.receive_sync_property(
        "GEOGRAPHIC_COORD", state, {"LAT": lat, "LONG": lon}, mount._client_generation
    )
    mount.receive_sync_property(
        "TIME_UTC", state, {"UTC": "2026-07-01T14:45:00"}, mount._client_generation
    )


def test_initial_site_sync_verifies_real_ack_and_tracking(monkeypatch):
    mount, _clock = _initial_site_mount(monkeypatch)
    reboots = []
    monkeypatch.setattr(mount, "reboot_mount", lambda: reboots.append(True) or True)
    mount._check_initial_location_sync()
    assert not mount._initial_site_complete
    _site_ack(mount)
    mount._check_initial_location_sync()
    assert mount._initial_site_complete
    assert not reboots


def _rejected_onstep_sync(monkeypatch, message="Unspecified Error"):
    mount, clock = _initial_site_mount(monkeypatch)
    _site_ack(mount)
    mount._check_initial_location_sync()
    assert mount._initial_site_complete
    command = dict(
        type="sync_and_goto",
        request_id="rejected",
        sync_ra=132.0,
        sync_dec=49.5,
        ra=140.0,
        dec=45.0,
        origin="pifinder_goto",
    )
    assert mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    mount.receive_sync_driver_message(
        f"[ERROR] OnStep slew/syncError: {message}", mount._client_generation
    )
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD", "alert", {}, mount._client_generation
    )
    mount._check_pending_sync_goto()
    assert mount._sync_goto_status["state"] == "failed"
    clock[0] += 3
    mount.receive_onstep_status()
    monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "nNpvAT160")
    monkeypatch.setattr(mount, "_indi_mount_is_busy", lambda: False)
    return mount, clock


def test_sync_fault_after_ready_reinitializes_once_without_replaying_goto(monkeypatch):
    mount, clock = _rejected_onstep_sync(monkeypatch)
    reboots = []

    def reboot():
        reboots.append(True)
        assert not mount._initial_site_complete
        assert mount._initial_site_recovering
        mount.sync_location_time()
        _site_ack(mount)
        return True

    monkeypatch.setattr(mount, "reboot_mount", reboot)
    mount._check_sync_fault_recovery()
    mount._check_initial_location_sync()
    assert reboots == [True]
    assert mount._initial_site_complete
    assert mount._pending_sync_goto is None
    assert mount._sync_goto_status["state"] == "failed"
    assert ("LX200 OnStep", "ON_COORD_SET", "SLEW") not in mount.client.switches
    # The same failure in this session exhausts the existing reset budget.
    mount._sync_fault_recovery = dict(
        at=clock[0] - 3,
        generation=mount._client_generation,
        control_epoch=0,
        reason="OnStep rejected Sync with Unspecified Error",
    )
    mount._check_sync_fault_recovery()
    assert reboots == [True]
    assert mount._initial_site_failed
    assert mount.statuses[-1][0] == "initialization_failed"


@pytest.mark.parametrize(
    "blocked",
    [
        "manual",
        "goto",
        "pulse",
        "tracking",
        "busy",
        "unknown",
        "stale",
        "fault",
        "parked",
        "limit",
        "disconnected",
        "generation",
        "expired",
    ],
)
def test_sync_fault_reset_waits_for_healthy_stopped_mount(monkeypatch, blocked):
    mount, clock = _rejected_onstep_sync(monkeypatch)
    reboots = []
    monkeypatch.setattr(mount, "reboot_mount", lambda: reboots.append(True) or True)
    if blocked == "manual":
        mount._manual_motion_direction = "north"
    elif blocked == "goto":
        mount._goto_motion = {"target_ra": 10.0}
    elif blocked == "pulse":
        mount._guide_pulse_until = clock[0] + 1
    elif blocked == "tracking":
        monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "NpvAT160")
    elif blocked in {"busy", "unknown"}:
        monkeypatch.setattr(
            mount, "_indi_mount_is_busy", lambda: True if blocked == "busy" else None
        )
    elif blocked == "stale":
        mount._last_fresh_onstep_status_at = clock[0] - 10
    elif blocked == "fault":
        monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "nNpvAT168")
    elif blocked == "parked":
        monkeypatch.setattr(mount, "_raw_onstep_status", lambda: "nNPvAT160")
    elif blocked == "limit":
        mount._motion_limit = {"latched": True, "message": "limit"}
    elif blocked == "disconnected":
        mount.connected = False
    elif blocked == "generation":
        mount._client_generation += 1
    else:
        clock[0] += 31
    mount._check_sync_fault_recovery()
    assert not reboots


@pytest.mark.parametrize(
    "message", ["Outside limits", "In motion", "Synchronization failed."]
)
def test_other_sync_errors_do_not_schedule_controller_reset(monkeypatch, message):
    mount, _clock = _rejected_onstep_sync(monkeypatch, message)
    assert mount._sync_fault_recovery is None


@pytest.mark.parametrize("origin", [None, "goto_error"])
def test_user_stop_cancels_sync_reset_but_error_cleanup_does_not(monkeypatch, origin):
    mount, _clock = _rejected_onstep_sync(monkeypatch)
    monkeypatch.setattr(mount, "stop_mount", lambda **kw: True)
    mount.handle_command({"type": "stop_movement", "origin": origin})
    assert (mount._sync_fault_recovery is not None) == (origin == "goto_error")


def test_queued_user_stop_prevents_reset_before_dispatch(monkeypatch):
    from PiFinder.tracking_commands import PriorityMountQueue

    mount, _clock = _rejected_onstep_sync(monkeypatch)
    mount.mount_queue = PriorityMountQueue()
    mount.mount_queue.put({"type": "stop_movement"})
    reboots = []
    monkeypatch.setattr(mount, "reboot_mount", lambda: reboots.append(True) or True)
    mount._check_sync_fault_recovery()
    assert not reboots


def test_error_cleanup_does_not_adopt_a_later_user_stop_epoch(monkeypatch):
    from PiFinder.tracking_commands import PriorityMountQueue

    mount, _clock = _rejected_onstep_sync(monkeypatch)
    mount.mount_queue = PriorityMountQueue()
    mount.mount_queue.put({"type": "stop_movement", "origin": "goto_error"})
    cleanup = mount.mount_queue.get(timeout=1)
    mount.mount_queue.put({"type": "stop_movement"})
    monkeypatch.setattr(mount, "stop_mount", lambda **kw: True)
    reboots = []
    monkeypatch.setattr(mount, "reboot_mount", lambda: reboots.append(True) or True)
    mount.handle_command(cleanup)
    mount._check_sync_fault_recovery()
    assert not reboots


@pytest.mark.parametrize("recovering", [False, True])
def test_reboot_explicitly_reinitializes_and_preserves_automatic_reset_budget(
    monkeypatch, recovering
):
    mount = DummyConnectedMount()
    mount._initial_site_reset_attempted = True
    mount._initial_site_recovering = recovering
    monkeypatch.setattr(mount, "disconnect", lambda: None)
    monkeypatch.setattr(
        sys_utils, "reboot_onstep_controller_exclusive", lambda **kw: {"ok": True}
    )
    connections = []
    monkeypatch.setattr(mount, "connect", lambda **kw: connections.append(kw) or True)
    assert mount.reboot_mount()
    assert connections == [{"announce": False, "preserve_mount_state": False}]
    assert mount._initial_site_reset_attempted is recovering


@pytest.mark.parametrize(
    "failure", ["send", "alert", "timeout", "wrong_location", "tracking"]
)
def test_initial_site_failure_resets_once_then_resyncs_selected_location(
    monkeypatch, failure
):
    mount, clock = _initial_site_mount(monkeypatch)
    # The web Location choice can differ from the old shared-state position.
    assert mount.sync_location_time(latitude=35.0, longitude=-120.0, elevation=50.0)
    if failure == "send":
        mount._initial_site_write_ok = False
    elif failure == "alert":
        _site_ack(mount, state="alert")
    elif failure == "wrong_location":
        _site_ack(mount)  # Reply is fresh but not the selected location.
        clock[0] += 9
    elif failure == "tracking":
        _site_ack(mount, lat=35.0, lon=240.0)
        monkeypatch.setattr(mount, "set_tracking", lambda enabled: False)
    else:
        clock[0] += 9
    reboots = []

    def reboot():
        reboots.append(True)
        # The real reboot reconnects and invokes this without explicit coords.
        mount.sync_location_time()
        _site_ack(mount, lat=35.0, lon=240.0)
        monkeypatch.setattr(mount, "set_tracking", lambda enabled: True)
        return True

    monkeypatch.setattr(mount, "reboot_mount", reboot)
    mount._check_initial_location_sync()
    mount._check_initial_location_sync()
    assert reboots == [True]
    assert mount._initial_site_complete
    assert mount._initial_site_request == {
        "latitude": 35.0,
        "longitude": -120.0,
        "elevation": 50.0,
    }


def test_initial_site_failed_reset_stops_retry_loop_and_reports_failure(monkeypatch):
    mount, clock = _initial_site_mount(monkeypatch)
    clock[0] += 9
    calls = []
    monkeypatch.setattr(mount, "reboot_mount", lambda: calls.append(True) or True)
    mount._check_initial_location_sync()
    mount._check_initial_location_sync()
    mount._check_initial_location_sync()
    assert calls == [True]
    assert mount._initial_site_failed
    assert mount.statuses[-1][0] == "initialization_failed"


@pytest.mark.parametrize("blocked", ["disconnected", "manual", "goto", "no_location"])
def test_initial_site_does_not_reset_missing_or_moving_mount(monkeypatch, blocked):
    mount, clock = _initial_site_mount(monkeypatch)
    clock[0] += 9
    calls = []
    monkeypatch.setattr(mount, "reboot_mount", lambda: calls.append(True) or True)
    if blocked == "disconnected":
        mount.connected = False
    elif blocked == "manual":
        mount._manual_motion_direction = "north"
    elif blocked == "goto":
        mount._goto_motion = {"target_ra": 10.0}
    else:
        mount._initial_site_request = None
    mount._check_initial_location_sync()
    assert not calls


def test_initial_site_does_not_accept_stale_ack(monkeypatch):
    mount, _clock = _initial_site_mount(monkeypatch)
    _site_ack(mount)
    mount.sync_location_time()
    mount._check_initial_location_sync()
    assert not mount._initial_site_complete
    assert not mount._initial_site_reset_attempted


def test_connection_ready_is_announced_once_after_validated_connect():
    import queue

    mount = DummyMountControl()
    mount.console_queue = queue.Queue()
    mount._announce_connection_ready()
    mount._announce_connection_ready()
    assert mount.console_queue.qsize() == 1
    assert mount.console_queue.get_nowait()["type"] == "mount_ready"


def test_startup_failure_can_be_reported_again_after_connection():
    import queue

    mount = DummyMountControl()
    alerts = queue.Queue()
    mount.error_notifier.queue = alerts
    mount._write_controller_status("disconnected", "Connection lost")
    mount._announce_connection_ready()
    mount._write_controller_status("disconnected", "Connection lost")
    assert alerts.qsize() == 2


def test_initial_sync_only_hides_recoverable_errors():
    import queue

    mount = DummyMountControl()
    alerts = queue.Queue()
    mount.error_notifier.queue = alerts
    mount._initial_site_request = {"latitude": 37.5, "longitude": 127.0}
    mount._write_controller_status("sync_failed", "Location rejected")
    assert alerts.empty()
    mount._write_controller_status("disconnected", "USB unplugged")
    assert alerts.get_nowait()["code"] == "disconnected"
    mount._initial_site_recovering = True
    mount._write_controller_status("reboot_failed", "Reset failed")
    assert alerts.empty()
    mount._initial_site_recovering = False
    mount._initial_site_failed = True
    mount._write_controller_status("initialization_failed", "Reset failed")
    assert alerts.get_nowait()["code"] == "initialization_failed"


@pytest.mark.parametrize("raises", [False, True])
def test_initial_reset_failure_reports_error_without_retry(monkeypatch, raises):
    mount, clock = _initial_site_mount(monkeypatch)
    clock[0] += 9
    calls = []

    def reboot():
        calls.append(True)
        if raises:
            raise RuntimeError("Controller unavailable")
        return False

    monkeypatch.setattr(mount, "reboot_mount", reboot)
    mount._check_initial_location_sync()
    mount._check_initial_location_sync()
    assert calls == [True]
    assert mount._initial_site_failed
    assert not mount._initial_site_recovering
    assert mount.statuses[-1][0] == "initialization_failed"


@pytest.mark.parametrize("solve_outages", [False, True])
def test_diverging_pulses_request_recovery_from_distinct_fresh_solves(
    monkeypatch, solve_outages
):
    mount, clock, observation, errors, _motions, pulses = _pulse_correction_mount(
        monkeypatch, axis_errors=(0.1, 0.0)
    )
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda *args: True)
    mount._check_guide_correction()
    assert len(pulses) == 1
    for i in range(3):
        if solve_outages:
            mount.toggle_guide_correction(False)
            mount.toggle_guide_correction(True, 10.0, 20.0, 1.5)
            mount._check_guide_correction()
            assert len(pulses) == i + 1
        clock[0] += 4
        observation[0] = clock[0]
        errors[0] = (10 + i) / 60
        mount._check_guide_correction()
        # Re-reading the same observation must not count as more evidence.
        for _ in range(3):
            mount._check_guide_correction()
        if i < 2:
            assert mount._guide_correction_enabled
    assert mount._guide_correction_mode == "reacquire"
    assert not mount._guide_correction_enabled
    assert len(pulses) == 3  # No fourth worsening pulse.
    assert mount._guide_correction_target == (10.0, 20.0)


class ElevationLimitDevice(DummyIndiDevice):
    def __init__(self, low=5.0, high=88.0):
        self.connected = True
        self.limits = [
            SimpleNamespace(name="maxAlt", value=high),
            SimpleNamespace(name="minAlt", value=low),
        ]

    def isConnected(self):
        return self.connected

    def getNumber(self, name):
        assert name == "Slew elevation Limit"
        return self.limits


def test_alignment_limits_follow_driver_updates_and_clear_on_disconnect():
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice()
    assert mount._alignment_altitude_limits() == (5.0, 88.0)
    status = mount._status_fields()
    assert status["alignment_min_altitude"] == 5.0
    assert status["alignment_max_altitude"] == 88.0
    mount.device.limits[1].value = -10.0
    assert mount._alignment_altitude_limits() == (-10.0, 88.0)
    mount.device.connected = False
    assert mount._alignment_altitude_limits() == (20.0, 78.0)
    mount.device = None
    assert mount._alignment_altitude_limits() == (20.0, 78.0)


@pytest.mark.parametrize(
    "low,high",
    [(None, 88), (5, float("nan")), (float("inf"), 88), (80, 10), (-91, 90), (0, 91)],
)
def test_invalid_driver_alignment_limits_use_legacy_range(low, high):
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice(low, high)
    assert mount._alignment_altitude_limits() == (20.0, 78.0)


@pytest.mark.parametrize("limits", [[], [SimpleNamespace(name="minAlt", value=0)]])
def test_missing_driver_alignment_limits_use_legacy_range(limits):
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice()
    mount.device.limits = limits
    assert mount._alignment_altitude_limits() == (20.0, 78.0)


@pytest.mark.parametrize(
    "altitude,allowed",
    [(4.9, False), (5, True), (10, True), (85, True), (88, True), (88.1, False)],
)
def test_alignment_goto_uses_driver_limits(altitude, allowed):
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice()
    mount._radec_to_altaz = lambda ra, dec: (altitude, 180.0)
    assert mount.start_multipoint_align("manual", 2)
    assert mount.select_multipoint_align_star("Vega", goto=True) is allowed
    assert bool(mount.goto_calls) is allowed


def test_auto_alignment_selects_star_within_driver_limits(monkeypatch):
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice(5, 15)
    mount._shared_location_time_values = lambda **kw: (
        37.0,
        127.0,
        0.0,
        datetime(2026, 9, 20, tzinfo=timezone.utc),
    )
    stars = [
        {"name": "Low", "ra": 1.0, "dec": 0.0},
        {"name": "Allowed", "ra": 2.0, "dec": 0.0},
        {"name": "High", "ra": 3.0, "dec": 0.0},
    ]
    monkeypatch.setattr(mci, "BRIGHT_ALIGN_STARS", stars)
    monkeypatch.setattr(mci.calc_utils.sf_utils, "set_location", lambda *args: None)
    monkeypatch.setattr(
        mci.calc_utils.sf_utils,
        "radec_to_altaz",
        lambda ra, dec, dt: ({1: 4, 2: 10, 3: 30}[ra], 180),
    )
    assert mount._align_auto_star({})["name"] == "Allowed"


def test_late_alignment_limits_publish_without_heartbeat_and_preserve_motion():
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice()
    mount.device.limits = []
    mount._write_controller_status("slewing", "Moving to Vega", target_ra=279.0)
    assert json.loads(mci.STATUS_FILE.read_text())["alignment_min_altitude"] == 20

    mount.device.limits = ElevationLimitDevice(0, 89).limits
    mount.refresh_alignment_limits(
        mount._client_generation, {"minAlt": 0, "maxAlt": 89}
    )
    status = json.loads(mci.STATUS_FILE.read_text())
    assert (status["alignment_min_altitude"], status["alignment_max_altitude"]) == (
        0,
        89,
    )
    assert status["state"] == "slewing"
    assert status["message"] == "Moving to Vega"
    assert status["target_ra"] == 279.0
    assert status["mount_motion_active"]
    assert mount._alignment_altitude_limits() == (0, 89)


def test_late_mount_connection_and_disconnect_refresh_alignment_limits():
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice(-5, 87)
    mount.device.connected = False
    mount._write_controller_status("connecting", "Waiting for mount")
    mount.device.connected = True
    mount.refresh_alignment_limits(mount._client_generation)
    status = json.loads(mci.STATUS_FILE.read_text())
    assert (status["alignment_min_altitude"], status["alignment_max_altitude"]) == (
        -5,
        87,
    )
    mount.device.connected = False
    mount.refresh_alignment_limits(mount._client_generation)
    status = json.loads(mci.STATUS_FILE.read_text())
    assert (status["alignment_min_altitude"], status["alignment_max_altitude"]) == (
        20,
        78,
    )


def test_alignment_limit_event_rejects_stale_client_and_suppresses_unchanged_write():
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice()
    mount._write_controller_status("connected", "Ready")
    original = mci.STATUS_FILE.read_text()
    mount.refresh_alignment_limits(
        mount._client_generation - 1, {"minAlt": 0, "maxAlt": 90}
    )
    assert mci.STATUS_FILE.read_text() == original
    mount.refresh_alignment_limits(
        mount._client_generation, {"minAlt": 5, "maxAlt": 88}
    )
    assert mci.STATUS_FILE.read_text() == original


@pytest.mark.skipif(mci.PyIndi is None, reason="requires installed INDI bindings")
def test_indi_alignment_limit_definition_update_removal_and_connection_callbacks():
    indi = mci.PyIndi
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice()
    mount._write_controller_status("connected", "Ready")
    client = mci.PiFinderIndiClient(mount, generation=mount._client_generation)
    prop = indi.PropertyNumber(2)
    prop.setDeviceName(mount._indi_device_name())
    prop.setName("Slew elevation Limit")
    prop[0].setName("minAlt")
    prop[0].setValue(-10)
    prop[1].setName("maxAlt")
    prop[1].setValue(89)
    client.newProperty(prop)
    assert mount._motion_property_receipt("Slew elevation Limit") is None
    status = json.loads(mci.STATUS_FILE.read_text())
    assert (status["alignment_min_altitude"], status["alignment_max_altitude"]) == (
        -10,
        89,
    )
    prop[0].setValue(0)
    client.updateProperty(prop)
    assert mount._motion_property_receipt("Slew elevation Limit")["values"] == {
        "minAlt": 0,
        "maxAlt": 89,
    }
    assert json.loads(mci.STATUS_FILE.read_text())["alignment_min_altitude"] == 0
    prop.setDeviceName("Other mount")
    prop[0].setValue(15)
    client.updateProperty(prop)
    assert json.loads(mci.STATUS_FILE.read_text())["alignment_min_altitude"] == 0
    prop.setDeviceName(mount._indi_device_name())
    client.removeProperty(prop)
    assert json.loads(mci.STATUS_FILE.read_text())["alignment_min_altitude"] == 20

    connection = indi.PropertySwitch(1)
    connection.setName("CONNECTION")
    connection.setDeviceName(mount._indi_device_name())
    client.updateProperty(connection)
    assert json.loads(mci.STATUS_FILE.read_text())["alignment_min_altitude"] == 5
    mount.device.connected = False
    client.updateProperty(connection)
    assert json.loads(mci.STATUS_FILE.read_text())["alignment_min_altitude"] == 20


@pytest.mark.skipif(mci.PyIndi is None, reason="requires installed INDI bindings")
def test_legacy_indi_alignment_number_and_connection_callbacks():
    class Vector(list):
        pass

    mount = DummyMountControl()
    mount.device = ElevationLimitDevice()
    mount._write_controller_status("connected", "Ready")
    client = mci.PiFinderIndiClient(mount, generation=mount._client_generation)
    vector = Vector(
        [
            SimpleNamespace(name="minAlt", value=0),
            SimpleNamespace(name="maxAlt", value=90),
        ]
    )
    vector.name = "Slew elevation Limit"
    vector.device = mount._indi_device_name()
    vector.s = mci.PyIndi.IPS_IDLE
    client.newNumber(vector)
    assert mount._motion_property_receipt("Slew elevation Limit")["values"] == {
        "minAlt": 0,
        "maxAlt": 90,
    }
    assert json.loads(mci.STATUS_FILE.read_text())["alignment_min_altitude"] == 0
    mount.device.connected = False
    client.newSwitch(
        SimpleNamespace(name="CONNECTION", device=mount._indi_device_name())
    )
    assert json.loads(mci.STATUS_FILE.read_text())["alignment_min_altitude"] == 20


@pytest.mark.parametrize("terminal", ["ok", "alert"])
def test_sync_terminal_reply_survives_later_idle_telemetry(monkeypatch, terminal):
    mount, command = _verified_goto_test_mount(monkeypatch)
    assert mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD",
        terminal,
        {"RA": 8.8, "DEC": 49.5},
        mount._client_generation,
    )
    # This reproduces OnStep's Alert -> Idle burst before the service polls.
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD",
        "idle",
        {"RA": 13.0, "DEC": 42.3},
        mount._client_generation,
    )
    mount._check_pending_sync_goto()
    if terminal == "alert":
        assert mount._sync_goto_status["state"] == "failed"
        assert (
            "Driver rejected waiting_sync_coordinates"
            in mount._sync_goto_status["reason"]
        )
        assert mount.moves == []
    else:
        assert mount._sync_goto_status["state"] == "waiting_slew_mode"
        _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
        assert mount.moves == [(140.0, 45.0)]


def test_sync_checks_all_replies_for_a_matching_coordinate(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    for state, ra in [("ok", 13.0), ("busy", 8.8), ("ok", 8.8), ("idle", 13.0)]:
        mount.receive_sync_property(
            "EQUATORIAL_EOD_COORD",
            state,
            {"RA": ra, "DEC": 49.5},
            mount._client_generation,
        )
    mount._check_pending_sync_goto()
    assert mount._sync_goto_status["state"] == "waiting_slew_mode"


def test_sync_failure_includes_controller_limit_error(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    error = "[ERROR] OnStep slew/syncError: Above Overhead limit"
    mount.receive_sync_driver_message(error, mount._client_generation)
    mount.receive_sync_driver_message(
        "[ERROR] Synchronization failed.", mount._client_generation
    )
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD",
        "alert",
        {"RA": 13.0, "DEC": 42.3},
        mount._client_generation,
    )
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD",
        "idle",
        {"RA": 13.0, "DEC": 42.3},
        mount._client_generation,
    )
    mount._check_pending_sync_goto()
    assert error in mount._sync_goto_status["reason"]
    assert mount._sync_goto_status["driver_errors"][0] == error
    assert mount.moves == []
    # A new Sync cannot bypass an actual latched controller fault. After
    # explicit acknowledgement, old request errors must not contaminate it.
    assert not mount.begin_sync_and_goto({**command, "request_id": "second"})
    assert mount._acknowledge_motion_limit()
    assert mount.begin_sync_and_goto({**command, "request_id": "second"})
    assert mount._sync_driver_errors == []


def test_stale_driver_error_does_not_attach_to_new_sync(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    mount.receive_sync_driver_message("[ERROR] old", mount._client_generation)
    mount.begin_sync_and_goto(command)
    mount.receive_sync_driver_message(
        "[ERROR] old client", mount._client_generation - 1
    )
    assert mount._sync_driver_errors == []


def test_onstep_idle_sync_needs_success_message_and_matching_remote_coordinate(
    monkeypatch,
):
    mount, command = _verified_goto_test_mount(monkeypatch)
    mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5}, state="idle")
    assert mount._sync_goto_status["state"] == "waiting_sync_coordinates"
    mount.receive_sync_driver_message(
        "[INFO] OnStep: Synchronization successful.", mount._client_generation
    )
    mount._check_pending_sync_goto()
    assert mount._sync_goto_status["state"] == "waiting_slew_mode"
    assert mount.moves == []
    _sync_ack(mount, "ON_COORD_SET", {"SLEW": True})
    assert mount.moves == [(140.0, 45.0)]


def test_success_message_cannot_verify_old_or_wrong_idle_readback(monkeypatch):
    mount, command = _verified_goto_test_mount(monkeypatch)
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 8.8, "DEC": 49.5}, state="idle")
    mount.begin_sync_and_goto(command)
    _sync_ack(mount, "ON_COORD_SET", {"SYNC": True})
    mount.receive_sync_driver_message(
        "[INFO] OnStep: Synchronization successful.", mount._client_generation
    )
    _sync_ack(mount, "EQUATORIAL_EOD_COORD", {"RA": 13.0, "DEC": 42.3}, state="idle")
    assert mount._sync_goto_status["state"] == "waiting_sync_coordinates"
    assert mount._coordinate_sync is None
    assert not mount.moves


def test_ineffective_pulses_escalate_after_five_distinct_observations(monkeypatch):
    mount, clock, observation, _errors, motions, pulses = _pulse_correction_mount(
        monkeypatch
    )
    mount.toggle_guide_correction(True, 10.0, 20.0, 1.0)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda *args: True)
    mount._check_guide_correction()
    for _ in range(5):
        clock[0] += 4
        observation[0] = clock[0]
        mount._check_guide_correction()
    assert mount._guide_correction_mode == "reacquire"
    assert not mount._guide_correction_enabled
    assert len(pulses) == 5
    assert not motions


def test_pulse_jitter_does_not_reset_stall_budget(monkeypatch):
    mount, clock, observation, errors, _motions, pulses = _pulse_correction_mount(
        monkeypatch
    )
    mount.toggle_guide_correction(True, 10.0, 20.0, 1.0)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda *args: True)
    for error in (6.0, 6.4, 6.2, 6.6, 6.1, 6.2):
        errors[:] = [error / 60, 0.0]
        observation[0] = clock[0]
        mount._check_guide_correction()
        clock[0] += 4
    assert mount._guide_correction_mode == "reacquire"
    assert len(pulses) == 5


def test_completed_goto_clears_convergence_history_not_target(monkeypatch):
    mount, clock, _observation, _errors, _motions, _pulses = _pulse_correction_mount(
        monkeypatch
    )
    mount._goto_motion = {"target_ra": 10.0, "target_dec": 20.0}
    mount._guide_pulse_best_error = 0.1
    mount._guide_pulse_no_progress = 5
    monkeypatch.setattr(mount, "_read_current_position", lambda: None)
    mount._complete_goto_motion()
    assert mount._guide_pulse_best_error is None
    assert mount._guide_pulse_no_progress == 0
    assert mount._guide_correction_target == (10.0, 20.0)
    assert mount._guide_observation_after_wall >= clock[0]


@pytest.mark.parametrize(
    "command",
    [
        {"type": "set_slew_rate", "rate": 6},
        {"type": "increase_slew_rate"},
        {"type": "reduce_slew_rate"},
    ],
)
def test_user_speed_selection_finishes_pulses_before_applying_selector(
    monkeypatch, command
):
    from PiFinder.tracking_commands import PriorityMountQueue

    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    q = PriorityMountQueue()
    try:
        mount.mount_queue = q
        mount._guide_control_epoch = q.control_epoch
        before = list(mount.client.switches)
        q.put(command)
        mount.handle_command(q.get(timeout=1))
        assert q.control_epoch == mount._guide_control_epoch
        assert mount._manual_motion_origin is None
        assert mount._guide_correction_enabled
        assert mount.client.switches == before
        assert mount._slew_rate_reassert_at is None
        assert mount._guide_pulse_until == pytest.approx(clock[0] + 0.001)
        assert len(mount.client.numbers) == 2
        assert all(max(values.values()) == 1 for _, _, values in mount.client.numbers)
        clock[0] += 0.02
        observation[0] = (9.99, -0.01, clock[0])
        mount._check_manual_speed_request()
        assert mount.client.switches[-1][1:] == (
            "TELESCOPE_SLEW_RATE",
            str(mount.slew_rate),
        )
        mount._check_guide_correction()
        assert len(mount.client.numbers) == 2  # Wait for the manual speed ACK.
        _slew_rate_ack(mount, mount.slew_rate)
        mount._check_manual_speed_request()
        assert mount._manual_speed_apply_state == "applied"
        assert mount._guide_correction_enabled
        assert mount._guide_rate_needs_reassert  # Next guide uses its own rate.
    finally:
        q.queue.close()
        q.queue.join_thread()


def test_user_takeover_stops_pulse_before_user_speed_and_motion(
    monkeypatch,
):
    mount, _clock, _observation = _early_solve_pulse_mount(monkeypatch)
    events = []
    monkeypatch.setattr(
        mount,
        "set_tracking",
        lambda enabled: events.append(("tracking", enabled)) or True,
    )
    mount.user_manual_slew_rate = 7
    mount._pending_goto_refine = {"old": True}
    monkeypatch.setattr(
        mount,
        "_apply_indi_properties",
        lambda props, *args: events.append(
            "stop" if any("=Off" in p or "ABORT" in p for p in props) else "move"
        )
        or True,
    )
    monkeypatch.setattr(
        mount.client,
        "set_switch",
        lambda device, name, value: events.append((name, value)) or True,
    )
    assert mount.manual_move("north", 0.4)
    assert events == ["stop", ("tracking", True), ("TELESCOPE_SLEW_RATE", "7"), "move"]
    assert mount._manual_motion_origin == "user"
    assert not mount._guide_correction_enabled
    assert mount._pending_goto_refine is None
    assert not mount.toggle_guide_correction(True, 10, 20)
    assert not mount.manual_move("east", origin="guide_correction")
    assert len(events) == 4


def test_repeated_user_taps_skip_matching_confirmed_speed(monkeypatch):
    mount, clock, _observation, _errors, motions, _pulses = _pulse_correction_mount(
        monkeypatch
    )
    mount.user_manual_slew_rate = 7
    _slew_rate_ack(mount, 7)
    assert mount.manual_move("north", 0.3)
    assert mount.stop_mount()
    clock[0] += 0.1
    assert mount.manual_move("north", 0.3)
    assert not [s for s in mount.client.switches if s[1] == "TELESCOPE_SLEW_RATE"]
    assert len(motions) == 3
    # External or automatic selector change must force exactly one restore.
    assert mount.stop_mount()
    _slew_rate_ack(mount, 4)
    assert mount.manual_move("north", 0.3)
    assert [s[-1] for s in mount.client.switches if s[1] == "TELESCOPE_SLEW_RATE"] == [
        "7"
    ]
    _slew_rate_ack(mount, 7)
    assert mount.stop_mount()
    assert mount.manual_move("north", 0.3)
    assert [s[-1] for s in mount.client.switches if s[1] == "TELESCOPE_SLEW_RATE"] == [
        "7"
    ]


def test_guide_write_invalidates_older_matching_manual_speed_ack(monkeypatch):
    mount = DummyConnectedMount()
    mount.user_manual_slew_rate = 7
    _slew_rate_ack(mount, 7)
    assert mount._user_rate_is_selected()
    monkeypatch.setattr(mount, "_current_guide_rate_x", lambda: (0.5, 0.5))
    mount._select_guide_rate_for_error(20)
    assert not mount._user_rate_is_selected()
    assert mount._reassert_slew_rate()
    assert mount.client.switches[-1][1:] == ("TELESCOPE_SLEW_RATE", "7")


def test_user_speed_change_during_hold_stops_then_restores_remaining_lease(monkeypatch):
    mount, clock, _observation, _errors, _motions, _pulses = _pulse_correction_mount(
        monkeypatch
    )
    assert mount.manual_move("north", 1.0)
    deadline = mount._manual_motion_deadline
    events = []
    monkeypatch.setattr(
        mount,
        "_apply_indi_properties",
        lambda props, *args: events.append(
            "stop" if any("=Off" in p or "ABORT" in p for p in props) else "move"
        )
        or True,
    )
    monkeypatch.setattr(
        mount.client,
        "set_switch",
        lambda device, name, value: events.append((name, value)) or True,
    )
    clock[0] += 0.2
    assert mount.set_slew_rate(6)
    assert events == ["stop", ("TELESCOPE_SLEW_RATE", "6"), "move"]
    assert mount._manual_motion_deadline == pytest.approx(deadline)
    _slew_rate_ack(mount, 6)
    events.clear()
    assert mount.set_slew_rate(6)
    assert not events  # Repeating the same speed does not interrupt the hold.


def test_failed_user_takeover_stop_blocks_speed_and_correction_renewal(monkeypatch):
    mount, _clock, _observation = _early_solve_pulse_mount(monkeypatch)
    deadline = mount._guide_pulse_until
    monkeypatch.setattr(mount, "_apply_indi_properties", lambda *args: False)
    before = list(mount.client.switches)
    assert not mount.manual_move("north", 0.3)
    assert mount.client.switches == before
    assert not mount._guide_correction_enabled
    assert mount._manual_motion_direction is None
    assert mount._guide_pulse_until == deadline
    mount._check_guide_correction()
    assert not mount.client.numbers


def test_full_proportional_pulse_time():
    mount = DummyConnectedMount()
    assert mount._guide_pulse_ms(mci.SIDEREAL_ARCSEC_PER_SEC, 1.0) == 1000
    assert mount._guide_pulse_ms(1000, 1.0) == 2500


def _early_solve_pulse_mount(monkeypatch):
    mount, clock, observation = _predictive_mount(monkeypatch)
    mount._guide_correction_accuracy_arcmin = 0.1
    clock[0] = 1007.0
    observation[0] = (9.99, -0.01, clock[0])
    mount._check_guide_correction()
    assert mount._guide_pulse_until == pytest.approx(1009.5)
    mount.client.numbers.clear()
    return mount, clock, observation


@pytest.mark.parametrize("arrived", [False, True])
def test_fresh_solve_replaces_active_pulses_before_2500ms(monkeypatch, arrived):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    clock[0] = 1007.3
    observation[0] = (10.0 if arrived else 10.003, 0.0, clock[0])
    mount._check_guide_correction()
    assert len(mount.client.numbers) == 2
    ns = [v for _, prop, v in mount.client.numbers if prop.endswith("NS")][0]
    we = [v for _, prop, v in mount.client.numbers if prop.endswith("WE")][0]
    assert max(ns.values()) == 1  # This axis arrived; its old pulse ends.
    if arrived:
        assert max(we.values()) == 1
        assert mount._guide_pulse_until == pytest.approx(1007.301)
        clock[0] = 1007.4
        mount._check_guide_correction()
        assert mount._guide_correction_mode == "complete"
    else:
        # The other axis reverses immediately, with no preliminary stop pulse.
        assert we["TIMED_GUIDE_W"] > 20
        assert we["TIMED_GUIDE_E"] == 0
        assert mount._guide_pulse_until == pytest.approx(
            1007.3 + we["TIMED_GUIDE_W"] / 1000
        )
        assert mount._guide_correction_last_solve_time == 1007.3
    count = len(mount.client.numbers)
    clock[0] += 0.1
    mount._check_guide_correction()
    assert len(mount.client.numbers) == count


def test_active_pulse_ignores_old_solve_and_unknown_driver(monkeypatch):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    clock[0] = 1007.3
    mount._check_guide_correction()
    assert not mount.client.numbers
    observation[0] = (10.0, 0.0, clock[0])
    monkeypatch.setattr(mount, "_indi_device_name", lambda: "unknown mount")
    mount._check_guide_correction()
    assert not mount.client.numbers
    assert mount._guide_pulse_until == pytest.approx(1009.5)


def test_failed_pulse_replacement_keeps_original_deadline(monkeypatch):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    clock[0] = 1007.3
    observation[0] = (10.0, 0.0, clock[0])
    monkeypatch.setattr(mount.client, "set_number", lambda *a: False)
    mount._check_guide_correction()
    assert mount._guide_pulse_until == pytest.approx(1009.5)
    assert mount._guide_correction_last_solve_time == 1007.0


def test_user_command_prevents_early_pulse_replacement(monkeypatch):
    from PiFinder.tracking_commands import control_epoch

    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    clock[0] = 1007.3
    observation[0] = (10.0, 0.0, clock[0])
    mount._guide_control_epoch = control_epoch(mount.mount_queue) - 1
    mount._check_guide_correction()
    assert not mount.client.numbers
    assert not mount._guide_correction_enabled


def test_same_direction_pulse_timer_is_replaced_not_added(monkeypatch):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    clock[0] = 1007.5
    observation[0] = (9.997, 0.0, clock[0])
    mount._check_guide_correction()
    values = [v for _, prop, v in mount.client.numbers if prop.endswith("WE")][0]
    duration = values["TIMED_GUIDE_E"]
    assert 20 <= duration < 2500
    assert values["TIMED_GUIDE_W"] == 0
    assert mount._guide_pulse_until == pytest.approx(clock[0] + duration / 1000)
    assert mount._guide_pulse_until < 1009.5


def test_shared_guide_rate_change_finishes_old_pulses_first(monkeypatch):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    # Exercise real asynchronous profile selection with the driver's ACK.
    monkeypatch.setattr(
        mount,
        "_select_guide_rate_for_error",
        mci.MountControlIndi._select_guide_rate_for_error.__get__(mount),
    )
    mount._guide_rate_needs_reassert = False
    mount._confirmed_guide_rates = (1.0, 1.0)
    mount._guide_correction_accuracy_arcmin = 0.2
    clock[0] = 1007.3
    observation[0] = (9.995, 0.0, clock[0])  # 0.3 arcmin: fine profile
    mount._check_guide_correction()
    assert len(mount.client.numbers) == 2
    assert all(
        prop.startswith("TELESCOPE_TIMED_GUIDE") for _, prop, _ in mount.client.numbers
    )
    assert all(max(v.values()) == 1 for _, _, v in mount.client.numbers)
    clock[0] = 1007.4
    mount.client.numbers.clear()
    mount._check_guide_correction()
    assert mount.client.numbers[0][1] == "GUIDE_RATE"
    assert mount.client.numbers[-1][1] == "TELESCOPE_TIMED_GUIDE_WE"
    assert mount.client.numbers[-1][2]["TIMED_GUIDE_E"] > 1


def test_both_axes_replace_directly_without_stop_pulses(monkeypatch):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    clock[0] = 1007.3
    observation[0] = (9.995, -0.003, clock[0])
    mount._check_guide_correction()
    assert len(mount.client.numbers) == 2
    ns = mount.client.numbers[0][2]
    we = mount.client.numbers[1][2]
    assert ns["TIMED_GUIDE_N"] > 20
    assert we["TIMED_GUIDE_E"] > 20
    assert ns["TIMED_GUIDE_N"] != we["TIMED_GUIDE_E"]
    assert mount._guide_pulse_until == pytest.approx(
        clock[0] + max(ns["TIMED_GUIDE_N"], we["TIMED_GUIDE_E"]) / 1000
    )


def test_rejected_axis_replacement_preserves_its_existing_timer(monkeypatch):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    clock[0] = 1007.3
    observation[0] = (9.995, -0.003, clock[0])
    send = mount.client.set_number
    monkeypatch.setattr(
        mount.client,
        "set_number",
        lambda dev, prop, values: False
        if prop.endswith("WE")
        else send(dev, prop, values),
    )
    mount._check_guide_correction()
    assert mount._guide_active_pulses["TELESCOPE_TIMED_GUIDE_NS"][1] < 1009.5
    assert mount._guide_active_pulses["TELESCOPE_TIMED_GUIDE_WE"][1] == 1009.5
    assert mount._guide_pulse_until == 1009.5


def test_fast_solve_updates_do_not_prematurely_exhaust_progress_budget(monkeypatch):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    for tick in range(1, 10):
        clock[0] = 1007.0 + tick * 0.1
        observation[0] = (9.99, -0.01, clock[0])
        mount._check_guide_correction()
        assert mount._guide_correction_enabled
        assert mount._guide_correction_mode == "pulse"
    assert mount._guide_pulse_no_progress == 0
    assert not mount.client.numbers  # No redundant extensions at camera cadence.
    for tick in range(1, 6):
        clock[0] = 1007.0 + tick
        observation[0] = (9.99, -0.01, clock[0])
        mount._check_guide_correction()
        assert mount._guide_correction_enabled
    for tick in range(2, 6):
        clock[0] = 1007.0 + tick * 3
        observation[0] = (9.99, -0.01, clock[0])
        mount._check_guide_correction()
    clock[0] += 0.01
    mount._check_guide_correction()
    assert mount._guide_correction_mode == "reacquire"


def test_slower_axis_scales_time_for_faster_shared_rate(monkeypatch):
    mount = DummyConnectedMount()
    mount._guide_correction_accuracy_arcmin = 0.1
    # Below 0.2 arcmin requests 0.5x; above it requests 1x.
    slow_error = 0.5 * mci.SIDEREAL_ARCSEC_PER_SEC
    assert mount._requested_axis_guide_rate(slow_error / 60) == 0.5
    assert mount._requested_axis_guide_rate(1.0) == 1.0
    fast_ms = mount._axis_pid_pulse_ms("ns", slow_error, 100, 1.0)
    assert 100 < fast_ms < 250  # Near-target travel is now more strongly damped.
    mount._guide_pid["ns"].reset()
    fine_ms = mount._axis_pid_pulse_ms("ns", slow_error, 100, 0.5)
    assert fine_ms == pytest.approx(fast_ms * 2, abs=1)


def test_actual_commands_use_fastest_axis_rate_and_shorter_slow_axis(monkeypatch):
    mount, clock, observation = _predictive_mount(monkeypatch)
    mount._guide_correction_accuracy_arcmin = 0.1
    monkeypatch.setattr(
        mount,
        "_select_guide_rate_for_error",
        mci.MountControlIndi._select_guide_rate_for_error.__get__(mount),
    )
    clock[0] = 1007.0
    observation[0] = (10.0 - 15.041 / 3600, -7.5205 / 3600, clock[0])
    mount._check_guide_correction()
    rate_commands = [v for _, prop, v in mount.client.numbers if prop == "GUIDE_RATE"]
    assert rate_commands[-1] == {"GUIDE_RATE_WE": 1.0, "GUIDE_RATE_NS": 1.0}
    ns = [
        v for _, prop, v in mount.client.numbers if prop == "TELESCOPE_TIMED_GUIDE_NS"
    ][-1]
    we = [
        v for _, prop, v in mount.client.numbers if prop == "TELESCOPE_TIMED_GUIDE_WE"
    ][-1]
    assert 100 < ns["TIMED_GUIDE_N"] < 250
    assert we["TIMED_GUIDE_E"] == pytest.approx(1000, abs=1)


@pytest.mark.parametrize("origin", ["guide_correction", "automatic"])
def test_automatic_manual_motion_is_rejected(origin):
    mount = DummyMountControl()
    assert not mount.manual_move("north", origin=origin, reassert_slew_rate=False)
    assert not mount.applied_properties
    assert mount._manual_motion_direction is None


@pytest.mark.parametrize("supported", [False, True])
def test_legacy_fallback_command_cannot_start_manual_motion(monkeypatch, supported):
    mount, _clock, _observation, _errors, motions, pulses = _pulse_correction_mount(
        monkeypatch
    )
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: supported)
    mount.handle_command(
        {
            "type": "toggle_guide_correction",
            "enabled": True,
            "target_ra": 10.0,
            "target_dec": 20.0,
            "manual_approach": True,
            "manual_fallback": True,
            "reset_manual_progress": True,
        }
    )
    mount._check_guide_correction()
    assert not motions
    assert mount._manual_motion_direction is None
    assert len(pulses) == int(supported)
    assert mount._guide_correction_mode == ("pulse" if supported else "unsupported")


@pytest.mark.parametrize(
    "command,expected",
    [
        ({"type": "set_slew_rate", "rate": 6}, 6),
        ({"type": "increase_slew_rate", "notify_ui": True}, 8),
        ({"type": "reduce_slew_rate", "notify_ui": True}, 6),
    ],
)
def test_speed_command_applies_immediately_and_displays_only_after_ack(
    command, expected
):
    from queue import Queue as LocalQueue

    mount = DummyConnectedMount()
    mount.console_queue = LocalQueue()
    _slew_rate_ack(mount, 7)
    mount.handle_command(command)
    assert mount.client.switches[-1][1:] == ("TELESCOPE_SLEW_RATE", str(expected))
    assert not any(isinstance(x, tuple) for x in mount.console_queue.queue)
    # Wrong, busy and previous-generation receipts cannot announce completion.
    _slew_rate_ack(mount, 7)
    mount._check_manual_speed_request()
    _slew_rate_ack(mount, expected, "busy")
    mount._check_manual_speed_request()
    mount.receive_sync_property(
        "TELESCOPE_SLEW_RATE", "ok", {str(expected): True}, mount._client_generation - 1
    )
    mount._check_manual_speed_request()
    assert mount._manual_speed_apply_state == "waiting_ack"
    assert not any(isinstance(x, tuple) for x in mount.console_queue.queue)
    _slew_rate_ack(mount, expected)
    mount._check_manual_speed_request()
    mount._check_manual_speed_request()
    assert [x for x in mount.console_queue.queue if isinstance(x, tuple)] == [
        ("slew_rate_popup", expected)
    ]
    assert mount._status_fields()["manual_speed_apply_state"] == "applied"
    assert mount._manual_motion_direction is None


@pytest.mark.parametrize("failure", ["reject", "alert", "timeout", "disconnect"])
def test_speed_failure_never_shows_success_popup(monkeypatch, failure):
    from queue import Queue as LocalQueue

    mount = DummyConnectedMount()
    mount.console_queue = LocalQueue()
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    if failure == "reject":
        monkeypatch.setattr(mount.client, "set_switch", lambda *args: False)
    mount.set_slew_rate(6)
    if failure == "alert":
        _slew_rate_ack(mount, 6, "alert")
    elif failure == "timeout":
        clock[0] += 5.1
    elif failure == "disconnect":
        mount.mark_disconnected("test disconnect")
    mount._check_manual_speed_request()
    assert mount._manual_speed_apply_state == "failed"
    assert mount._manual_speed_request is None
    assert not any(isinstance(x, tuple) for x in mount.console_queue.queue)


def test_repeated_speed_request_skips_pending_and_confirmed_writes():
    mount = DummyConnectedMount()
    assert mount.set_slew_rate(6)
    assert mount.set_slew_rate(6)
    assert len(mount.client.switches) == 1
    _slew_rate_ack(mount, 6)
    mount._check_manual_speed_request()
    assert mount.set_slew_rate(6)
    assert len(mount.client.switches) == 1


@pytest.mark.parametrize("requested", [7, 8])
def test_new_speed_request_supersedes_old_ack(requested):
    from queue import Queue as LocalQueue

    mount = DummyConnectedMount()
    mount.console_queue = LocalQueue()
    _slew_rate_ack(mount, 7)
    mount.set_slew_rate(6)
    mount.set_slew_rate(requested)
    assert [entry[-1] for entry in mount.client.switches] == ["6", str(requested)]
    _slew_rate_ack(mount, 6)
    mount._check_manual_speed_request()
    assert mount.console_queue.empty()
    _slew_rate_ack(mount, requested)
    mount._check_manual_speed_request()
    assert mount.console_queue.get_nowait() == ("slew_rate_popup", requested)


@pytest.mark.parametrize("rate", [0, 1, 2, 6, 7, 9])
def test_onstepx_manual_speed_applies_without_changing_active_pulses(monkeypatch, rate):
    from queue import Queue as LocalQueue

    mount, _clock, _observation = _early_solve_pulse_mount(monkeypatch)
    mount.console_queue = LocalQueue()
    monkeypatch.setattr(mount, "_indi_device_name", lambda: "LX200 OnStepX")
    deadlines = dict(mount._guide_active_pulses)
    pulse_until = mount._guide_pulse_until
    assert mount.set_slew_rate(rate)
    assert mount.client.switches[-1][1:] == ("TELESCOPE_SLEW_RATE", str(rate))
    assert not mount.client.numbers  # No 1 ms stop/replacement pulses.
    assert mount._guide_active_pulses == deadlines
    assert mount._guide_pulse_until == pulse_until
    assert mount.console_queue.empty()
    _slew_rate_ack(mount, rate)
    mount._check_manual_speed_request()
    assert mount.console_queue.get_nowait() == ("slew_rate_popup", rate)


def test_onstepx_guide_profile_reassertion_keeps_active_pulse_timers(monkeypatch):
    mount, _clock, _observation = _early_solve_pulse_mount(monkeypatch)
    monkeypatch.setattr(mount, "_indi_device_name", lambda: "LX200 OnStepX")
    monkeypatch.setattr(
        mount,
        "_select_guide_rate_for_error",
        mci.MountControlIndi._select_guide_rate_for_error.__get__(mount),
    )
    deadlines = dict(mount._guide_active_pulses)
    mount.set_slew_rate(7)
    _slew_rate_ack(mount, 7)
    mount._check_manual_speed_request()
    assert mount._select_guide_rate_for_error(20)
    assert [name for _, name, _ in mount.client.numbers] == ["GUIDE_RATE"]
    assert mount._guide_active_pulses == deadlines
    assert mount._guide_rate_needs_reassert is False
    assert mount.user_manual_slew_rate == 7


def test_arrival_baseline_reset_preserves_consumed_frame_boundary(monkeypatch):
    mount, clock, observation, _errors, _motions, pulses = _pulse_correction_mount(
        monkeypatch
    )
    mount._guide_correction_last_solve_time = observation[0]
    mount._guide_observation_after_wall = clock[0]
    mount._guide_pulse_worsening = 3
    mount._guide_pulse_no_progress = 5
    mount.toggle_guide_correction(
        True, 10, 20, 1.5, continue_on_solve_loss=True, reset_convergence=True
    )
    assert mount._guide_pulse_no_progress == 0
    assert mount._guide_pulse_worsening == 0
    assert mount._guide_correction_last_solve_time == observation[0]
    assert mount._guide_observation_after_wall == clock[0]
    mount._check_guide_correction()
    assert not pulses


def test_connection_waits_for_measured_position_and_elevation_limits(monkeypatch):
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice(-30, 90)
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    # Driver definitions already exist, but are not physical measurements.
    monkeypatch.setattr(mount, "_read_current_position", lambda: (0.0, 0.0))

    def poll(seconds):
        clock[0] += seconds
        assert not mount.connected
        if clock[0] == 100.25:
            mount.receive_sync_property(
                "EQUATORIAL_EOD_COORD",
                "idle",
                {"RA": 10.5, "DEC": 52},
                mount._client_generation,
            )
            assert mount._confirmed_connection_position() is None
        elif clock[0] == 100.5:
            mount.receive_sync_property(
                "Slew elevation Limit",
                "idle",
                {"minAlt": -10, "maxAlt": 85},
                mount._client_generation,
            )

    monkeypatch.setattr(mci.time, "sleep", poll)
    assert mount._wait_for_current_position(1) == (157.5, 52)
    assert clock[0] == 100.5
    assert not getattr(mount, "_motion_limit", {})
    assert not mount.applied_properties


def test_connection_defaults_time_out_without_latching_a_limit(monkeypatch):
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice(-30, 90)
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        mci.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay)
    )
    monkeypatch.setattr(mount, "_read_current_position", lambda: (0.0, 0.0))
    assert mount._wait_for_current_position(1) is None
    assert not mount.connected
    assert not getattr(mount, "_motion_limit", {})


@pytest.mark.skipif(mci.PyIndi is None, reason="requires installed INDI bindings")
@pytest.mark.parametrize(
    "case", ["ok", "idle", "busy", "alert", "stale", "old_client", "no_limits"]
)
def test_unchanged_onstep_position_definition_only_seeds_connection(monkeypatch, case):
    mount = DummyConnectedMount()
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    indi = mci.PyIndi
    generation = mount._client_generation - (case == "old_client")
    client = mci.PiFinderIndiClient(mount, generation=generation)
    prop = indi.PropertyNumber(2)
    prop.setDeviceName(mount._indi_device_name())
    prop.setName("EQUATORIAL_EOD_COORD")
    prop.setState(
        {"idle": indi.IPS_IDLE, "busy": indi.IPS_BUSY, "alert": indi.IPS_ALERT}.get(
            case, indi.IPS_OK
        )
    )
    prop[0].setName("RA")
    prop[0].setValue(8.0)
    prop[1].setName("DEC")
    prop[1].setValue(28.0)
    client.newProperty(prop)
    if case == "stale":
        clock[0] += 6
    if case != "no_limits":
        mount.receive_sync_property(
            "Slew elevation Limit",
            "idle",
            {"minAlt": -10, "maxAlt": 85},
            mount._client_generation,
        )
    assert mount._confirmed_connection_position() == (
        (120.0, 28.0) if case == "ok" else None
    )
    # Readiness is separate from measured updates, Sync ACKs and reconnect
    # recovery evidence, even when a definition's values match a request.
    assert mount._motion_property_receipt("EQUATORIAL_EOD_COORD") is None
    assert not mount._sync_property_events.get("EQUATORIAL_EOD_COORD")


@pytest.mark.parametrize(
    "invalid",
    ["none", "old_client", "stale", "alert", "nan", "missing_limit", "bad_limit"],
)
def test_connection_rejects_unconfirmed_or_invalid_telemetry(monkeypatch, invalid):
    mount = DummyMountControl()
    mount.device = ElevationLimitDevice()
    clock = [100.0]
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    generation = mount._client_generation - (invalid == "old_client")
    mount.receive_sync_property(
        "EQUATORIAL_EOD_COORD",
        "alert" if invalid == "alert" else "idle",
        {"RA": float("nan") if invalid == "nan" else 0, "DEC": 0},
        generation,
    )
    if invalid != "missing_limit":
        mount.receive_sync_property(
            "Slew elevation Limit",
            "idle",
            {"minAlt": 90 if invalid == "bad_limit" else -10, "maxAlt": 85},
            generation,
        )
    if invalid == "stale":
        clock[0] += mci.MOTION_RECEIPT_MAX_AGE_SECONDS + 1
    if invalid == "none":
        # Zero coordinates are valid once measured; no magic zero rejection.
        assert mount._confirmed_connection_position() == (0, 0)
    else:
        assert mount._confirmed_connection_position() is None


def test_tracking_arrival_resets_progress_before_next_disturbance(monkeypatch):
    mount, clock, observation, errors, _motions, _pulses = _pulse_correction_mount(
        monkeypatch
    )
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda *a: True)
    monkeypatch.setattr(
        mount, "_current_plate_solve", lambda: (10.0, 20.0, observation[0])
    )
    mount._guide_pulse_best_error = 0.1
    mount._guide_pulse_previous_error = 0.1
    mount._guide_pulse_no_progress = 5
    mount._guide_pulse_worsening = 3
    mount._guide_progress_solve_time = observation[0] - 0.1
    errors[:] = [0.005, 0.0]
    mount._check_guide_correction()
    assert mount._guide_correction_mode == "complete"
    assert mount._guide_correction_enabled
    assert mount._guide_pulse_no_progress == mount._guide_pulse_worsening == 0
    assert mount._guide_pulse_best_error is None
    clock[0] += 2
    observation[0] = clock[0]
    errors[:] = [0.03, 0.0]
    mount._check_guide_correction()
    assert mount._guide_correction_mode == "pulse"
    assert mount._guide_pulse_best_error == pytest.approx(1.8)


@pytest.mark.parametrize("continue_on_solve_loss", [False, True])
def test_tracking_centers_then_holds_without_deadband_pulse_chatter(
    monkeypatch, continue_on_solve_loss
):
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "time", lambda: clock[0])
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyConnectedMount()
    observation = [(10.0, 2 / 60, clock[0])]
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: observation[0])
    monkeypatch.setattr(mount, "_guide_axis_error", lambda *args: abs(args[1]) * 60)
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda error: True)
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, False))
    mount._confirmed_guide_rates = (1.0, 1.0)
    mount.toggle_guide_correction(
        True, 10.0, 0.0, 1.0, continue_on_solve_loss=continue_on_solve_loss
    )
    mount._check_guide_correction()
    assert mount._guide_centering_active
    clock[0] += 3
    observation[0] = (10.0, 0.8 / 60, clock[0])
    count = len(mount.client.numbers)
    mount._check_guide_correction()
    assert len(mount.client.numbers) > count  # Finish inside 0.5', not at 1'.
    assert mount._guide_centering_active
    clock[0] += 3
    observation[0] = (10.0, 0.4 / 60, clock[0])
    mount._check_guide_correction()
    assert mount._guide_correction_mode == "complete"
    assert not mount._guide_centering_active
    count = len(mount.client.numbers)
    for error in [0.7, 0.9, -0.8, 0.6, -0.9]:
        clock[0] += 3
        observation[0] = (10.0, error / 60, clock[0])
        mount._check_guide_correction()
        # The same frame must not trigger a holdover pulse between solves.
        clock[0] += 1.1
        mount._check_guide_correction()
        assert len(mount.client.numbers) == count
        assert mount._guide_correction_enabled
    clock[0] += 3
    observation[0] = (10.0, 1.2 / 60, clock[0])
    mount._check_guide_correction()
    if continue_on_solve_loss:
        assert len(mount.client.numbers) == count
        clock[0] += 1.0
        observation[0] = (10.0, 1.2 / 60, clock[0])
        mount._check_guide_correction()
    assert len(mount.client.numbers) > count
    assert mount._guide_centering_active


def _wind_tracking_mount(monkeypatch, accuracy=1.0):
    clock = [1000.0]
    monkeypatch.setattr(mci.time, "time", lambda: clock[0])
    monkeypatch.setattr(mci.time, "monotonic", lambda: clock[0])
    mount = DummyConnectedMount()
    observation = [(10.0, 0.0, clock[0])]
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: observation[0])
    monkeypatch.setattr(mount, "_guide_axis_error", lambda *args: abs(args[1]) * 60)
    monkeypatch.setattr(mount, "_guide_pulse_supported", lambda: True)
    monkeypatch.setattr(mount, "_select_guide_rate_for_error", lambda error: True)
    monkeypatch.setattr(mount, "_guide_pulse_inversions", lambda: (False, False))
    mount._confirmed_guide_rates = (1.0, 1.0)
    mount.toggle_guide_correction(
        True, 10.0, 0.0, accuracy, continue_on_solve_loss=True
    )
    mount._check_guide_correction()
    assert mount._guide_correction_mode == "complete"
    mount.client.numbers.clear()

    def observe(error, elapsed=0.5):
        clock[0] += elapsed
        observation[0] = (10.0, error / 60, clock[0])
        mount._check_guide_correction()

    return mount, clock, observe


@pytest.mark.parametrize("accuracy", [0.5, 1.0, 2.0])
def test_wind_gusts_do_not_restart_centered_tracking(monkeypatch, accuracy):
    mount, clock, observe = _wind_tracking_mount(monkeypatch, accuracy)
    for error in [1.2, -1.3, 1.1, 0.7, -1.4, 1.5, 0.3]:
        observe(error * accuracy)
        # Same exposure cannot confirm departure, including through holdover.
        mount._check_guide_correction()
        assert not mount.client.numbers
        assert mount._guide_correction_enabled
        assert not mount._guide_centering_active
    observe(1.2 * accuracy)
    clock[0] += 8  # Cloud gap must not spend the unconfirmed gust as residual.
    mount._check_guide_correction()
    assert not mount.client.numbers
    observe(1.2 * accuracy)
    assert not mount.client.numbers  # A long gap starts a fresh confirmation.
    observe(1.2 * accuracy)
    assert not mount.client.numbers
    observe(1.2 * accuracy)
    assert mount.client.numbers
    assert mount._guide_centering_active


@pytest.mark.parametrize("overlap", [0.109, 0.236, 0.184, 0.368])
def test_tracking_arrival_needs_exposure_after_last_pulse(monkeypatch, overlap):
    mount, clock, _ = _wind_tracking_mount(monkeypatch)
    # The Orion frames were processed after the timer expired, despite
    # exposure end falling 109–368 ms before that deadline.
    mount._guide_centering_active = True
    mount._guide_pulse_until = clock[0] + 1
    clock[0] += 1.1
    stamp = mount._guide_pulse_until - overlap
    monkeypatch.setattr(mount, "_current_plate_solve", lambda: (10, 0.4 / 60, stamp))
    mount._check_guide_correction()
    assert mount._guide_correction_mode == "settling"
    assert mount._guide_centering_active
    assert mount._guide_correction_last_solve_time == stamp
    # Neither repeated reads nor drift extrapolation may certify arrival.
    mount._guide_holdover.rate = (5, 5)
    clock[0] += 3
    mount._check_guide_correction()
    assert mount._guide_centering_active
    assert not mount.client.numbers
    stamp = clock[0]
    mount._check_guide_correction()
    assert mount._guide_correction_mode == "complete"
    assert not mount._guide_centering_active


@pytest.mark.parametrize("scale", [1.0, 0.68])
def test_fine_tracking_leaves_quiet_axis_alone_without_stalling_diagonal(
    monkeypatch, scale
):
    mount, clock, _ = _wind_tracking_mount(monkeypatch)
    mount._guide_axis_scale = scale
    outer = 60 * scale
    assert mount._guide_deadband_arcsec(0.3 * outer, outer) == pytest.approx(outer / 3)
    assert mount._guide_deadband_arcsec(0.36 * outer, 0.36 * outer) < 0.36 * outer
    assert mount._guide_deadband_arcsec(0, 2.1 * outer) == pytest.approx(outer / 4)
    mount._guide_correction_last_solve_time = clock[0]
    mount._apply_guide_pulse(10 + outer / 3600, 0.3 * outer / 3600, 10, 0, scale)
    assert [p for _, p, _ in mount.client.numbers] == ["TELESCOPE_TIMED_GUIDE_WE"]
    mount._guide_continue_on_solve_loss = False
    assert mount._guide_deadband_arcsec(0.3 * outer, outer) == pytest.approx(outer / 4)


def test_tracking_overlap_is_axis_local_and_preserves_braking(monkeypatch):
    mount, clock, _ = _wind_tracking_mount(monkeypatch)
    ns = "TELESCOPE_TIMED_GUIDE_NS"
    mount._guide_active_pulses[ns] = ("north", clock[0] - 0.1)
    mount._guide_correction_last_solve_time = clock[0] - 0.3
    for direction in ("north", "south"):
        assert not mount._send_optical_guide_pulse(direction, 500, 30)
    assert not mount.client.numbers
    assert mount._send_optical_guide_pulse("west", 400, -30)
    mount._guide_active_pulses[ns] = ("north", clock[0] + 1)
    assert mount._send_optical_guide_pulse("north", 300, 20)
    assert not mount._send_optical_guide_pulse("south", 500, -30)
    assert mount.client.numbers[-1][2]["TIMED_GUIDE_N"] == 1
    clock[0] += 0.1
    mount._guide_correction_last_solve_time = clock[0]
    assert mount._send_optical_guide_pulse("south", 500, -30)
    # A large disturbance still reverses immediately.
    assert mount._send_optical_guide_pulse("north", 2000, 130)


def test_fine_tracking_waits_for_feedback_before_predicted_pulse(monkeypatch):
    mount, clock, observe = _wind_tracking_mount(monkeypatch)
    observe(1.4, 1)
    observe(1.4, 1)
    assert len(mount.client.numbers) == 1
    clock[0] = max(clock[0] + 1.01, mount._guide_pulse_until + 0.01)
    mount._check_guide_correction()
    assert len(mount.client.numbers) == 1
    clock[0] += 1.0
    mount._check_guide_correction()
    assert len(mount.client.numbers) == 2


def test_real_large_departure_bypasses_wind_confirmation(monkeypatch):
    mount, _, observe = _wind_tracking_mount(monkeypatch)
    observe(1.3)
    assert not mount.client.numbers
    observe(2.1, elapsed=0.1)
    assert mount.client.numbers
    assert mount._guide_centering_active
    assert mount._guide_rearm_candidate is None


@pytest.mark.parametrize("cadence", [0.2, 0.5, 1.0, 2.5, 3.0])
def test_persistent_offset_inside_accuracy_stays_quiet_at_variable_camera_cadence(
    monkeypatch, cadence
):
    mount, _clock, observe = _wind_tracking_mount(monkeypatch)
    for _ in range(6):
        observe(0.2, cadence)
    for _ in range(30):
        observe(0.75, cadence)
        assert not mount.client.numbers
    assert not mount._guide_centering_active
    assert mount._guide_correction_enabled
    # Staying inside accuracy keeps tracking enabled without centering pulses.
    observe(0.4, 3)
    assert mount._guide_correction_mode == "complete"
    assert not mount._guide_centering_active


def test_small_bias_resets_on_center_crossing_and_cloud_gap(monkeypatch):
    mount, clock, observe = _wind_tracking_mount(monkeypatch)
    for error in [0.7, 0.8, 0.9, 0.4, 0.7, 0.8, -0.7, -0.8, -0.9]:
        observe(error, 1)
        assert not mount.client.numbers
    clock[0] += 10
    mount._check_guide_correction()  # Same stale frame, never confirming evidence.
    assert not mount.client.numbers
    for _ in range(4):
        observe(-0.75, 1)
        assert not mount.client.numbers
    observe(-0.75, 1)
    assert not mount.client.numbers


def test_fast_repeated_reads_cannot_confirm_persistent_small_offset(monkeypatch):
    mount, clock, observe = _wind_tracking_mount(monkeypatch)
    observe(0.7)
    for _ in range(50):
        clock[0] += 0.1
        mount._check_guide_correction()
    assert not mount.client.numbers
    assert mount._guide_rearm_candidate is None
    assert mount._guide_correction_enabled


def test_rotating_small_scatter_does_not_count_as_persistent_direction(monkeypatch):
    mount, clock, _ = _wind_tracking_mount(monkeypatch)
    for i in range(15):
        clock[0] += 1
        assert mount._guide_rearm_confirmed(
            0.8, clock[0], 36.0, 24.0 if i % 2 else -24.0
        )
    assert not mount._guide_centering_active


def test_small_bias_history_does_not_skip_departure_confirmation(monkeypatch):
    mount, _, observe = _wind_tracking_mount(monkeypatch)
    for _ in range(4):
        observe(0.7, 1)
    observe(1.5, 0.1)
    assert not mount.client.numbers  # New magnitude band needs fresh evidence.
    observe(1.5, 1)
    assert mount.client.numbers


def test_camera_cadence_change_relearns_without_permanent_confirmation_wait(
    monkeypatch,
):
    mount, _, observe = _wind_tracking_mount(monkeypatch)
    for _ in range(6):
        observe(0.2, 0.25)
    observe(1.25, 0.25)
    observe(1.25, 2.5)
    assert not mount.client.numbers
    # Longer exposure or slower solving changes cadence during the candidate.
    # Reconfirm with the new cadence instead of requiring the old frame rate.
    for _ in range(8):
        observe(1.25, 2.5)
        if mount.client.numbers:
            break
    assert mount.client.numbers
    assert mount._guide_centering_active


@pytest.mark.parametrize("action", ["disable", "target", "reset"])
def test_wind_confirmation_does_not_survive_control_change(monkeypatch, action):
    mount, _, observe = _wind_tracking_mount(monkeypatch)
    observe(1.3)
    assert mount._guide_rearm_candidate is not None
    if action == "disable":
        mount.toggle_guide_correction(False)
    else:
        mount.toggle_guide_correction(
            True,
            11.0 if action == "target" else 10.0,
            0.0,
            1.0,
            continue_on_solve_loss=True,
            reset_convergence=action == "reset",
        )
    assert mount._guide_rearm_candidate is None


def test_same_direction_pulse_continues_but_braking_and_reversal_are_immediate(
    monkeypatch,
):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    original_end = mount._guide_pulse_until
    for offset in [0.1, 0.3, 0.8, 1.0]:
        clock[0] = 1007 + offset
        observation[0] = (9.99, -0.01, clock[0])
        mount._check_guide_correction()
        assert not mount.client.numbers
        assert mount._guide_pulse_until == original_end
    clock[0] = 1008.1
    observation[0] = (9.997, 0.003, clock[0])
    mount._check_guide_correction()
    assert len(mount.client.numbers) == 2
    assert mount.client.numbers[0][2]["TIMED_GUIDE_S"] > 1
    assert mount.client.numbers[1][2]["TIMED_GUIDE_E"] > 1
    assert mount._guide_active_pulses["TELESCOPE_TIMED_GUIDE_WE"][1] < original_end


def test_large_residual_renews_near_pulse_end_without_camera_rate_spam(monkeypatch):
    mount, clock, observation = _early_solve_pulse_mount(monkeypatch)
    for offset in [0.2, 0.7, 1.2]:
        clock[0] = 1007 + offset
        observation[0] = (9.99, -0.01, clock[0])
        mount._check_guide_correction()
        assert not mount.client.numbers
    clock[0] = 1008.6
    observation[0] = (9.99, -0.01, clock[0])
    mount._check_guide_correction()
    assert len(mount.client.numbers) == 2
    assert mount._guide_pulse_until == pytest.approx(1011.1)


def test_slow_solver_can_confirm_persistent_drift(monkeypatch):
    mount, _, observe = _wind_tracking_mount(monkeypatch)
    observe(0.2, 7)
    observe(1.3, 7)
    assert not mount.client.numbers
    observe(1.4, 7)
    assert mount.client.numbers


def test_first_large_post_outage_offset_requires_consistent_direction(monkeypatch):
    mount, _, observe = _wind_tracking_mount(monkeypatch)
    observe(3, 19)
    assert not mount.client.numbers
    mount._check_guide_correction()
    assert not mount.client.numbers
    observe(-3, 7)
    assert not mount.client.numbers
    observe(-2.5, 7)
    assert mount.client.numbers
