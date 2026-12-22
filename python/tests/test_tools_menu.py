"""Exercise Tools without running system commands or using live device settings."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import PiFinder.i18n  # noqa: F401
from PiFinder import config, fram_config
from PiFinder.board_config import A0_MODE
from PiFinder.power import PowerPolicy
from PiFinder.tools_settings import BACKUP, manage_preferences
from PiFinder.ui import tool_actions, menu_structure, status
from PiFinder.ui.console import UIConsole

pytestmark = pytest.mark.unit


def menu(*path):
    node = menu_structure.pifinder_menu
    for name in ("Tools", *path):
        node = next(i for i in node["items"] if i["name"] == name)
    return node


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(config.utils, "data_dir", tmp_path)
    monkeypatch.setattr(config.utils, "runtime_dir", tmp_path)
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "board_mode": A0_MODE,
                "display_theme": "Red",
                "language": "ko",
                "camera_lens": "custom",
                "target_pixel": [12, 81],
                "extra_data": 9,
            }
        )
    )
    return config.Config()


def test_backup_reset_restore_with_board_defaults(cfg, tmp_path):
    manage_preferences(cfg, "backup")
    cfg.set_options(
        {"display_theme": "Gray", "sleep_timeout": "Off", "target_pixel": [22, 42]}
    )
    manage_preferences(cfg, "reset")
    assert cfg.get_option("sleep_timeout") == "1m"
    assert cfg.get_option("display_theme") == "Night"
    assert cfg.get_option("language") is None
    assert cfg.get_option("camera_lens") == "custom"
    assert cfg.get_option("extra_data") == 9
    assert cfg.get_option("board_mode") == A0_MODE
    manage_preferences(cfg, "restore")
    assert cfg.get_option("display_theme") == "Red"
    assert cfg.get_option("language") == "ko"
    assert cfg.get_option("target_pixel") == [22, 42]
    assert (tmp_path / "lcd-settings-previous.json").exists()


def test_missing_broken_backup_and_fram_failure_keep_settings(
    cfg, tmp_path, monkeypatch
):
    before = cfg.config_file_path.read_bytes()
    with pytest.raises(FileNotFoundError):
        manage_preferences(cfg, "restore")
    manage_preferences(cfg, "backup")
    path = tmp_path / BACKUP
    data = json.loads(path.read_bytes())
    data["settings"]["options"]["display_theme"] = "Gray"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        manage_preferences(cfg, "restore")
    monkeypatch.setattr(
        fram_config, "backup_if_enabled", Mock(side_effect=OSError("FRAM"))
    )
    with pytest.raises(OSError):
        manage_preferences(cfg, "reset")
    assert cfg.config_file_path.read_bytes() == before
    assert cfg.get_option("display_theme") == "Red"


@pytest.fixture
def ui(cfg, monkeypatch):
    monkeypatch.setattr(tool_actions, "recent_status", lambda path: {})
    ui = SimpleNamespace(
        config_object=cfg,
        shared_state=Mock(),
        command_queues={"camera": Mock(), "ui_queue": Mock(), "gps": Mock()},
        message=Mock(),
        remove_from_stack=Mock(),
        add_to_stack=Mock(),
    )
    ui.shared_state.power_status.return_value = {}
    return ui


def test_console_and_explicit_image_mode_preserve_clock_and_location(ui):
    cls = UIConsole.__wrapped__
    for digit in range(10):
        cls.key_number(ui, digit)
    ui.command_queues["camera"].put.assert_not_called()
    for name, cmd in (("On", "test_mode_on"), ("Off", "test_mode_off")):
        ui.item_definition = menu("Diagnostics", "Test Mode", name)
        tool_actions.execute(ui)
        ui.command_queues["camera"].put.assert_called_with(cmd)
        assert ui.config_object.tools_test_mode == (name == "On")
    ui.shared_state.set_datetime.assert_not_called()
    ui.shared_state.set_location.assert_not_called()
    ui.command_queues["ui_queue"].put.assert_not_called()


@pytest.mark.parametrize("reason", ["livecam", "capture", "tracking", "slew"])
def test_active_observation_requires_an_extra_confirmation(ui, monkeypatch, reason):
    reboot = Mock()
    monkeypatch.setattr(tool_actions.callbacks, "restart_system", reboot)
    ui.shared_state.power_status.return_value = {"reasons": [reason]}
    ui.item_definition = menu("Power", "Reboot")
    tool_actions.execute(ui)
    reboot.assert_not_called()
    ui.item_definition = ui.add_to_stack.call_args.args[0]
    assert ui.item_definition["items"][0]["name"] == "Cancel"
    tool_actions.execute(ui)
    reboot.assert_called_once()
    ui.item_definition = menu("Diagnostics", "Test Mode", "On")
    tool_actions.execute(ui)
    ui.command_queues["camera"].put.assert_not_called()
    ui.item_definition = menu("Place & Time", "Reset", "Reset Location")
    tool_actions.execute(ui)
    ui.command_queues["gps"].put.assert_not_called()


def test_manual_sleep_slew_protection_tracking_and_wake(ui):
    tool_actions.sleep(ui)
    ui.command_queues["ui_queue"].put.assert_called_once_with("manual_sleep")
    policy = PowerPolicy(0)
    policy.event("goto", True, 1)
    policy.event("sleep", True, 2)
    assert policy.evaluate(2, "1m", "5m")["screen"] == "on"
    policy.event("guide", "tracking", 3)
    policy.event("sleep", True, 4)
    assert policy.evaluate(4, "Off", "5m")["screen"] == "dim"
    snapshot = policy.evaluate(304, "Off", "5m")
    assert snapshot["screen"] == "off" and not snapshot["idle"]
    policy.event("alert", True, 305)
    assert policy.evaluate(305, "Off", "5m")["screen"] == "on"
    policy.event("stop", True, 306)
    policy.event("sleep", True, 307)
    assert policy.evaluate(307, "1m", "5m")["idle"]
    policy.event("input", True, 308)
    assert policy.evaluate(308, "1m", "5m")["screen"] == "on"


def test_status_navigation_and_measured_fps(ui, monkeypatch):
    page = status.UIStatus.__new__(status.UIStatus)
    page.page = 0
    page._last_capture = None
    page.config_object = ui.config_object
    page.shared_state = ui.shared_state
    page.status_dict = {}
    monkeypatch.setattr(
        status,
        "recent_status",
        lambda path: {"recent_accepted": 9, "recent_attempts": 10, "processing_ms": 240}
        if path.startswith("solver")
        else {},
    )
    assert page.key_left()
    page.key_right()
    assert page.pages[page.page][0] == "Camera"
    for seq in (4, 12):
        ui.shared_state.last_image_metadata.return_value = {
            "capture_sequence": seq,
            "exposure_end": seq / 8,
        }
        page._read_device_status()
    assert page.status_dict["FPS"] == "8.0"
    assert page.status_dict["SUCCESS"] == "90% (10)"
    assert page.key_left() is False
    assert page.key_left()


def test_manual_sleep_keeps_remote_and_capture_alive():
    policy = PowerPolicy(0)
    policy.event("connect", "remote", 1)
    policy.event("sleep", True, 2)
    assert policy.evaluate(2, "1m", "30s")["screen"] == "dim"
    policy.event("remote", True, 24)
    reading = policy.evaluate(33, "1m", "30s", jobs=["capture"])
    assert reading["screen"] == "off"
    assert not reading["idle"]
    policy.event("goto", True, 34)
    assert policy.evaluate(34, "1m", "30s")["screen"] == "on"


def test_reset_and_restore_call_app_restart_only_after_write(ui, monkeypatch):
    restart = Mock()
    monkeypatch.setattr(tool_actions.callbacks, "restart_pifinder", restart)
    ui.item_definition = menu("System", "Restore")
    tool_actions.execute(ui)
    restart.assert_not_called()
    ui.item_definition = menu("System", "Factory Reset")
    tool_actions.execute(ui)
    restart.assert_called_once_with(ui)
    assert ui.config_object.get_option("display_theme") == "Night"
    ui.item_definition = menu("System", "Restore")
    tool_actions.execute(ui)
    assert restart.call_count == 2
    assert ui.config_object.get_option("display_theme") == "Red"


def test_goto_snapshot_guards_test_mode_even_without_board_policy(ui, monkeypatch):
    monkeypatch.setattr(
        tool_actions,
        "recent_status",
        lambda filename: {"phase": "native_goto"} if "guide" in filename else {},
    )
    ui.item_definition = menu("Diagnostics", "Test Mode", "On")
    tool_actions.execute(ui)
    ui.command_queues["camera"].put.assert_not_called()
    ui.item_definition = menu("Diagnostics", "Test Mode", "Off")
    tool_actions.execute(ui)
    ui.command_queues["camera"].put.assert_called_once_with("test_mode_off")
