"""Exercise the Quick workflow without writing device settings."""

import json
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import PiFinder.i18n  # noqa: F401
from PiFinder.board_config import A0_MODE, split_board_defaults
from PiFinder.ui import callbacks, menu_manager
from PiFinder.ui.base import UIModule
from PiFinder.ui.quick_setup import UIQuickSetup

pytestmark = pytest.mark.unit


@pytest.fixture
def setup_ui(monkeypatch):
    common, board = split_board_defaults(
        json.loads(
            (Path(__file__).resolve().parents[2] / "default_config.json").read_text()
        )
    )
    cfg = Mock(deferred_saves=True)
    queues = {key: Mock() for key in ("ui_queue", "camera", "goto_guide")}

    def init(ui):
        ui.config_object = cfg
        ui.command_queues = queues
        ui.remove_from_stack = Mock()
        ui.message = Mock()

    monkeypatch.setattr(UIModule, "__init__", init)
    monkeypatch.setattr(callbacks, "restart_pifinder", Mock())

    def make(a0=True, **saved):
        defaults = common | (board if a0 else {})
        values = defaults | {"board_mode": A0_MODE if a0 else "legacy"} | saved
        cfg.get_option.side_effect = values.get
        cfg.set_options.side_effect = values.update
        return UIQuickSetup()

    return make


def advance(ui, step=None):
    while ui.index < len(ui.steps):
        if ui.steps[ui.index] == step:
            return
        ui.key_right()
    assert step is None


def test_defaults_skip_without_writes(setup_ui):
    ui = setup_ui()
    assert ui.initial["language"] == "en"
    assert ui.initial["camera_exp"] == "auto_star"
    assert ui.choices["camera_exp"]["auto_star"] == "Auto"
    assert [key for key in ui.choices["camera_exp"] if isinstance(key, str)] == [
        "auto_star"
    ]
    assert ui.initial["sleep_timeout"] == "1m"
    assert ui.initial["screen_off_timeout"] == "5m"
    assert "screen_direction" not in ui.steps
    assert "indi_goto_method" not in ui.steps
    advance(ui)
    ui.key_right()
    ui.remove_from_stack.assert_not_called()
    ui.key_square()
    ui.remove_from_stack.assert_called_once()
    ui.config_object.set_options.assert_not_called()
    callbacks.restart_pifinder.assert_not_called()


def test_custom_values_and_cancel(setup_ui):
    ui = setup_ui(False, language="ko", camera_exp=456789, display_brightness=111)
    assert "screen_direction" in ui.steps
    assert "screen_off_timeout" not in ui.steps
    assert ui.initial["language"] == "ko"
    assert ui.choices["camera_exp"][456789] == "0.456789s"
    assert ui.choices["display_brightness"][111] == "111"
    ui.key_down()
    ui.key_square()
    assert not ui.key_left()
    assert ui.key_left()
    assert ui.changes
    ui.config_object.set_options.assert_not_called()


def test_enable_and_customize_before_single_restart(setup_ui):
    ui = setup_ui()
    menu_manager.dyn_menu_indi(ui.config_object)
    try:
        ui = setup_ui()
        ui.key_down()
        advance(ui, "mount_control")
        ui.key_down()
        advance(ui, "indi_goto_method")
        ui.key_up()
        advance(ui)
        ui.config_object.set_options.assert_not_called()
        ui.key_down()
        ui.key_square()
        assert ui.config_object.method_calls[-2:] == [
            call.flush_saves(),
            call.set_options(
                {
                    "language": "de",
                    "mount_control": True,
                    "indi_goto_method": "indi_mount",
                }
            ),
        ]
        callbacks.restart_pifinder.assert_called_once_with(ui)
    finally:
        menu_manager.dyn_menu_indi(setup_ui(mount_control=True).config_object)


def test_backtracking_omits_hidden_changes(setup_ui):
    ui = setup_ui()
    advance(ui, "mount_control")
    ui.key_down()
    ui.key_right()
    ui.key_down()
    ui.key_left()
    ui.key_up()
    assert ui.changes == {}
    advance(ui, "screen_off_timeout")
    ui.key_down()
    ui.key_left()
    while ui.draft["sleep_timeout"] != "Off":
        ui.key_up()
    advance(ui)
    ui.key_square()
    ui.config_object.set_options.assert_called_once_with({"sleep_timeout": "Off"})


def test_live_apply_and_save_failure(setup_ui):
    ui = setup_ui(mount_control=True, camera_exp=25000)
    advance(ui, "indi_goto_method")
    ui.key_down()
    advance(ui, "camera_exp")
    ui.key_up()
    advance(ui, "display_brightness")
    ui.key_up()
    advance(ui)
    save = ui.config_object.set_options
    commit = save.side_effect
    save.side_effect = OSError()
    ui.key_square()
    ui.remove_from_stack.assert_not_called()
    assert not any(q.put.called for q in ui.command_queues.values())
    save.side_effect = commit
    ui.key_square()
    save.assert_called_with(
        {
            "indi_goto_method": "off",
            "camera_exp": "auto_star",
            "display_brightness": 224,
        }
    )
    ui.command_queues["camera"].put.assert_called_once_with("set_exp_ui:auto_star")
    ui.command_queues["ui_queue"].put.assert_has_calls(
        [call("set_brightness"), call("reload_config")]
    )
    ui.command_queues["goto_guide"].put.assert_called_once_with(
        {"type": "reload_config"}
    )
    callbacks.restart_pifinder.assert_not_called()
