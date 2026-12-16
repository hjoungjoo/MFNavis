"""Exercise settings boundary and thermal ownership without touching hardware."""

import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

from flask import Flask
import pytest

from PiFinder import fan_control as fc
from PiFinder.web_fan_control import register_fan_control_routes

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "changes",
    [
        {"enabled": 1},
        {"rpm_feedback": "yes"},
        {"min_pwm": 0},
        {"min_pwm": True},
        {"start_pwm": 256},
        {"start_pwm": 50},
        {"interval": 0.2},
        {"interval": 6},
        {"interval": float("nan")},
        {"command": "id"},
        {"curve": []},
        {"curve": [[40, 80], [40, 110], [60, 170], [70, 230], [75, 255]]},
        {"curve": [[40, 80], [50, 70], [60, 170], [70, 230], [75, 255]]},
        {"curve": [[40, 80], [50, 110], [60, 170], [70, 230], [80, 255]]},
        {"curve": [[40, 80], [50, 110], [60, 170], [70, 230], [75, 254]]},
    ],
)
def test_invalid_settings(changes):
    with pytest.raises(ValueError):
        fc.validate_settings(dict(copy.deepcopy(fc.DEFAULTS), **changes))


def test_render_modes_and_missing_rpm(tmp_path):
    fan = tmp_path / "hwmon7"
    fan.mkdir()
    with pytest.raises(ValueError, match="No RPM"):
        fc.render_config(fc.DEFAULTS, fan)
    settings = dict(fc.DEFAULTS, rpm_feedback=False)
    assert fc.render_config(settings, fan)["fans"][0]["hwmon"]["index"] == 1
    (fan / "fan1_input").write_text("1234")
    assert fc.render_config(settings, fan)["fans"][0]["hwmon"]["index"] == 2
    config = fc.render_config(fc.DEFAULTS, fan)
    assert config["fans"][0]["neverStop"] is True
    assert config["fans"][0]["hwmon"]["rpmChannel"] == 1
    assert config["curves"][0]["linear"]["steps"][-1] == {"75": 255}


@pytest.fixture
def helper(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "fan_control", fc)
    spec = importlib.util.spec_from_file_location(
        "fan_service_under_test",
        Path(__file__).resolve().parents[2] / "scripts/fan_service.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config = tmp_path / "settings.json"
    config.write_text(json.dumps(fc.DEFAULTS))
    module.CONFIG = config
    module.RUNTIME = tmp_path / "run"
    module.DATABASE = tmp_path / "fan.db"
    module.load_settings = lambda: fc.load_settings(config)
    fan, sensor, zone = [tmp_path / name for name in ["fan", "sensor", "zone"]]
    for path in (fan, sensor, zone):
        path.mkdir()
    (fan / "pwm1").write_text("200")
    (fan / "fan1_input").write_text("7000")
    (sensor / "temp1_input").write_text("40000")
    (zone / "mode").write_text("enabled")
    module.discover = lambda: (fan, sensor, zone)
    module.systemctl = Mock()
    return module


def test_rejected_update_does_not_touch_service(helper):
    with pytest.raises(ValueError):
        helper.apply({"settings": dict(fc.DEFAULTS, min_pwm=0), "recalibrate": False})
    helper.systemctl.assert_not_called()
    assert helper.load_settings() == fc.DEFAULTS


def test_failed_apply_restores_config_calibration_and_enabled_service(helper):
    helper.DATABASE.write_bytes(b"existing calibration")
    previous = copy.deepcopy(fc.DEFAULTS)
    helper.systemctl.side_effect = [None, RuntimeError("enable failed"), None, None]
    with pytest.raises(RuntimeError, match="enable failed"):
        helper.apply({"settings": dict(previous, interval=2), "recalibrate": True})
    assert helper.load_settings() == previous
    assert helper.DATABASE.read_bytes() == b"existing calibration"
    assert helper.systemctl.call_args.args == ("--no-block", "start", fc.UNIT)


def test_disable_stops_before_saving_and_disables_boot_service(helper):
    helper.apply({"settings": dict(fc.DEFAULTS, enabled=False), "recalibrate": False})
    assert helper.systemctl.call_args_list[0].args == ("stop", fc.UNIT)
    assert helper.systemctl.call_args.args == ("disable", fc.UNIT)
    assert helper.load_settings()["enabled"] is False


def test_prepare_and_stop_restore_kernel_and_high_pwm(helper, monkeypatch):
    helper.DATABASE.write_bytes(b"calibrated")
    helper.DATABASE.with_suffix(".calibrated").write_text("{}")
    monkeypatch.setattr(helper.subprocess, "run", Mock())
    fan, _, zone = helper.discover()
    helper.prepare()
    assert (zone / "mode").read_text() == "disabled"
    assert (helper.RUNTIME / "handover.json").exists()
    helper.restore()
    assert (zone / "mode").read_text() == "enabled"
    assert (fan / "pwm1").read_text() == "255"
    helper.restore()  # Repeated cleanup is harmless.


def test_hot_calibration_is_terminated_and_restores_kernel(helper, monkeypatch):
    monkeypatch.setattr(helper.subprocess, "run", Mock())
    child = Mock()
    child.poll.return_value = None
    monkeypatch.setattr(helper.subprocess, "Popen", Mock(return_value=child))
    _, sensor, zone = helper.discover()
    (sensor / "temp1_input").write_text("65000")
    with pytest.raises(RuntimeError, match="65 C"):
        helper.prepare()
    child.terminate.assert_called_once()
    assert (zone / "mode").read_text() == "enabled"
    assert not helper.DATABASE.with_suffix(".calibrated").exists()


def test_invalid_generated_config_never_disables_kernel(helper, monkeypatch):
    monkeypatch.setattr(
        helper.subprocess,
        "run",
        Mock(side_effect=subprocess.CalledProcessError(1, ["fan2go"])),
    )
    _, _, zone = helper.discover()
    with pytest.raises(subprocess.CalledProcessError):
        helper.prepare()
    assert (zone / "mode").read_text() == "enabled"
    assert not (helper.RUNTIME / "handover.json").exists()


def test_api_auth_origin_validation_and_apply():
    app = Flask(__name__)
    app.secret_key = "test-only"
    control = Mock()
    control.snapshot.return_value = {"service": "active"}
    control.apply.return_value = {"service": "activating"}
    register_fan_control_routes(app, control)
    client = app.test_client()
    url = "/tools/api/fan"
    assert client.get(url).status_code == 401
    assert client.post(url).status_code == 401
    with client.session_transaction() as session:
        session["authenticated"] = True
    assert client.get(url).headers["Cache-Control"] == "no-store"
    data = {"settings": copy.deepcopy(fc.DEFAULTS), "recalibrate": False}
    assert client.post(url, json=data).status_code == 403
    headers = {"X-MFNavis-Request": "fan-settings", "Origin": "https://evil.test"}
    assert client.post(url, json=data, headers=headers).status_code == 403
    headers["Origin"] = "http://localhost"
    assert (
        client.post(url, json=dict(data, command="id"), headers=headers).status_code
        == 400
    )
    data["settings"]["curve"][-1][1] = 250
    assert client.post(url, json=data, headers=headers).status_code == 400
    control.apply.assert_not_called()
    data["settings"] = fc.DEFAULTS
    assert client.post(url, json=data, headers=headers).status_code == 200
    control.apply.assert_called_once_with(fc.DEFAULTS, False)
    control.apply.side_effect = subprocess.TimeoutExpired("sudo", 30)
    assert client.post(url, json=data, headers=headers).status_code == 503


def test_existing_manual_thermal_owner_is_not_overridden(helper, monkeypatch):
    _, _, zone = helper.discover()
    (zone / "mode").write_text("disabled")
    run = Mock()
    monkeypatch.setattr(helper.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="must be enabled"):
        helper.prepare()
    run.assert_not_called()


def test_failed_recalibration_cannot_reuse_old_success_marker(helper, monkeypatch):
    marker = helper.DATABASE.with_suffix(".calibrated")
    marker.write_text("{}")
    monkeypatch.setattr(helper.subprocess, "run", Mock())
    child = Mock()
    child.poll.return_value = 1
    child.returncode = 1
    monkeypatch.setattr(helper.subprocess, "Popen", Mock(return_value=child))
    with pytest.raises(RuntimeError, match="calibration failed"):
        helper.prepare()
    assert not marker.exists()
    assert (helper.discover()[2] / "mode").read_text() == "enabled"


def test_reinstall_defaults_preserve_existing_user_settings(helper, monkeypatch):
    custom = dict(fc.DEFAULTS, interval=3, enabled=False)
    helper.atomic_json(helper.CONFIG, custom)
    monkeypatch.setattr(helper.os, "geteuid", lambda: 0)
    monkeypatch.setattr(helper.sys, "argv", ["fan_service.py", "defaults"])
    assert helper.main() == 0
    assert helper.load_settings() == custom


def test_pwm_only_skips_upstream_empty_rpm_graph_crash(helper, monkeypatch):
    helper.atomic_json(helper.CONFIG, dict(fc.DEFAULTS, rpm_feedback=False))
    monkeypatch.setattr(helper.subprocess, "run", Mock())
    start = Mock()
    monkeypatch.setattr(helper.subprocess, "Popen", start)
    helper.prepare()
    start.assert_not_called()
    assert (helper.discover()[2] / "mode").read_text() == "disabled"
    helper.restore()


def test_failed_enable_restores_disabled_boot_state(helper):
    previous = dict(fc.DEFAULTS, enabled=False)
    helper.atomic_json(helper.CONFIG, previous)
    helper.systemctl.side_effect = [None, None, RuntimeError("start failed"), None]
    with pytest.raises(RuntimeError, match="start failed"):
        helper.apply({"settings": fc.DEFAULTS, "recalibrate": False})
    assert helper.load_settings() == previous
    assert helper.systemctl.call_args.args == ("disable", fc.UNIT)
