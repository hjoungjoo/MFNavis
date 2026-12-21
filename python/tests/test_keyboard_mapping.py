"""Configurable physical-keyboard mount shortcut behavior."""

import queue
from unittest.mock import Mock

import pytest

from PiFinder import keyboard_mapping
from PiFinder.board_config import A0_MODE
from PiFinder.keyboard_interface import KeyboardInterface


def _drain(target: queue.Queue) -> list:
    items = []
    while not target.empty():
        items.append(target.get_nowait())
    return items


def _dispatcher(mount_enabled=True):
    keyboard = queue.Queue()
    mount = queue.Queue()
    dispatcher = keyboard_mapping.KeyboardDispatcher(
        keyboard, mount, lambda: mount_enabled
    )
    return dispatcher, keyboard, mount


@pytest.mark.unit
def test_actions_include_mount_functions_and_align():
    assert [action for action, _label in keyboard_mapping.ACTIONS] == [
        "mount_up",
        "mount_down",
        "mount_left",
        "mount_right",
        "speed_up",
        "speed_down",
        "goto_start",
        "align",
        "tracking_off",
    ]


@pytest.mark.unit
def test_direction_key_holds_with_keepalive_and_stops_on_release():
    dispatcher, _, mount = _dispatcher()
    dispatcher.set_mapping({"mount_up": "KEY_17"})  # W

    assert dispatcher.handle_key("KEY_17", True, 10.0)
    dispatcher.tick(10.0 + keyboard_mapping.MANUAL_MOTION_KEEPALIVE_INTERVAL + 0.01)
    assert dispatcher.handle_key("KEY_17", False, 11.0)

    assert _drain(mount) == [
        {
            "type": "manual_movement",
            "direction": "north",
            "lease_seconds": keyboard_mapping.MANUAL_MOTION_LEASE_SECONDS,
        },
        {
            "type": "manual_movement_keepalive",
            "direction": "north",
            "lease_seconds": keyboard_mapping.MANUAL_MOTION_LEASE_SECONDS,
        },
        {"type": "stop_movement"},
    ]


@pytest.mark.unit
def test_speed_tracking_and_goto_dispatch():
    dispatcher, keyboard, mount = _dispatcher()
    dispatcher.set_mapping(
        {
            "speed_up": "KEY_78",
            "speed_down": "KEY_74",
            "goto_start": "KEY_34",
            "tracking_off": "KEY_20",
        }
    )

    for identifier in ("KEY_78", "KEY_74", "KEY_34", "KEY_20"):
        dispatcher.handle_key(identifier, True, 0.0)
        dispatcher.handle_key(identifier, False, 0.1)

    assert _drain(keyboard) == [
        KeyboardInterface.number_press_key(5),
        KeyboardInterface.number_release_key(5),
    ]
    assert _drain(mount) == [
        {"type": "increase_slew_rate", "notify_ui": True},
        {"type": "reduce_slew_rate", "notify_ui": True},
        {"type": "set_tracking", "enabled": False},
    ]


class _Config:
    def __init__(self, mapping=None, mount_control=True, board_mode=None):
        self.mapping = mapping or {}
        self.mount_control = mount_control
        self.board_mode = board_mode

    def get_option(self, name, default=None):
        if name == keyboard_mapping.CONFIG_KEY:
            return self.mapping
        if name == "mount_control":
            return self.mount_control
        if name == "board_mode":
            return self.board_mode
        return default

    def set_option(self, name, value):
        assert name == keyboard_mapping.CONFIG_KEY
        self.mapping = value


@pytest.mark.unit
def test_mfnavis_defaults_dispatch_only_for_function_mode():
    from PiFinder.keypad_a0 import A0Keypad, MODE, matrix_keys

    cfg = _Config(board_mode=A0_MODE)
    manager = keyboard_mapping.KeyboardMappingManager()
    keyboard, mount = queue.Queue(), queue.Queue()
    manager.start(keyboard, mount, cfg)
    pad = A0Keypad(matrix_keys())

    def tap(index, now):
        keys = {index}
        events = pad.update(keys, now) + pad.update(keys, now + 0.04)
        events += pad.update(set(), now + 0.1) + pad.update(set(), now + 0.14)
        return [manager.handle_event(e) for e in events]

    controls = Mock()
    controls.block_number.return_value = False
    manager.attach_controls(controls)
    for t, index in enumerate((18, 19, 13, 17, 7, 3, 8, 12)):
        assert tap(index, t) == [None, None]
    assert _drain(mount) == [
        {"type": "reduce_slew_rate", "notify_ui": True},
        {"type": "increase_slew_rate", "notify_ui": True},
    ]
    assert _drain(keyboard) == []
    assert [c.args[0] for c in controls.execute.call_args_list] == [
        "goto_start",
        "temporary_align",
        "goto_method",
    ]
    controls.stop_all.assert_called_once()
    tap(MODE, 9)
    assert tap(13, 10) == [
        KeyboardInterface.number_press_key(5),
        KeyboardInterface.number_release_key(5),
    ]
    assert _drain(keyboard) == _drain(mount) == []


@pytest.mark.unit
def test_f_key_settings_show_and_save_functions_without_restoring_cleared_defaults():
    import PiFinder.i18n  # noqa: F401
    from PiFinder.ui.keyboard_mapping import UIKeyboardMapping

    cfg = _Config(board_mode=A0_MODE)
    screen = UIKeyboardMapping.__new__(UIKeyboardMapping)
    screen._config = screen.config_object = cfg
    screen._current_item_index = 0
    screen.add_to_stack = Mock()
    screen.manager = Mock()
    screen._open_function_keys()
    functions = screen.add_to_stack.call_args.args[0]["items"]
    assert [item["name"] for item in functions] == [
        "A (F7)",
        "< (F8)",
        "> (F9)",
        "B (F4)",
        "G (F5)",
        "C (F1)",
        "S (F2)",
        "X (F0)",
    ]
    f1 = functions[5]
    assert f1["name_suffix_callback"](None).endswith("GoTo Type")
    f1["callback"](None)
    choices = screen.add_to_stack.call_args.args[0]["items"]
    menu = Mock()
    next(item for item in choices if item["name"] == "Align")["callback"](menu)
    remaining = dict(keyboard_mapping.A0_DEFAULT_MAPPING)
    del remaining["goto_method"]
    assert keyboard_mapping.effective_mapping(cfg) == remaining | {"align": "A0_F1"}
    choices[0]["callback"](menu)
    assert keyboard_mapping.effective_mapping(cfg) == remaining
    assert screen.manager.reload_mapping.call_count == 2
    assert keyboard_mapping.effective_mapping(_Config()) == {}


@pytest.mark.unit
def test_unmapped_event_passes_normal_pifinder_keycode_through():
    keyboard = queue.Queue()
    manager = keyboard_mapping.KeyboardMappingManager()
    manager.start(keyboard, queue.Queue(), _Config())

    event = keyboard_mapping.make_event(30, True, KeyboardInterface.text_press_key("a"))
    assert manager.handle_event(event, 1.0) == KeyboardInterface.text_press_key("a")


@pytest.mark.unit
def test_capture_records_key_and_suppresses_press_and_release():
    manager = keyboard_mapping.KeyboardMappingManager()
    manager.start(queue.Queue(), queue.Queue(), _Config())
    manager.start_capture()

    assert manager.handle_event(keyboard_mapping.make_event(30, True, 123), 1.0) is None
    assert manager.take_captured() == "KEY_30"
    assert manager.last_key_code == 30
    assert (
        manager.handle_event(keyboard_mapping.make_event(30, False, 456), 1.1) is None
    )


@pytest.mark.unit
def test_repeat_is_consumed_but_release_still_stops_mapped_motion():
    keyboard = queue.Queue()
    mount = queue.Queue()
    manager = keyboard_mapping.KeyboardMappingManager()
    manager.start(keyboard, mount, _Config({"mount_left": "KEY_30"}))

    assert manager.handle_event(keyboard_mapping.make_event(30, True), 1.0) is None
    assert (
        manager.handle_event(
            keyboard_mapping.make_event(30, True, 999, repeat=True), 2.0
        )
        is None
    )
    assert manager.handle_event(keyboard_mapping.make_event(30, False), 2.1) is None

    assert _drain(mount)[-1] == {"type": "stop_movement"}
    assert _drain(keyboard) == []


@pytest.mark.unit
def test_clearing_mapping_stops_a_held_direction():
    dispatcher, _, mount = _dispatcher()
    dispatcher.set_mapping({"mount_down": "KEY_31"})  # S
    dispatcher.handle_key("KEY_31", True, 1.0)

    dispatcher.set_mapping({})
    dispatcher.tick(10.0)

    assert _drain(mount)[-1] == {"type": "stop_movement"}


@pytest.mark.unit
def test_key_labels_are_human_readable_with_unknown_fallback():
    assert keyboard_mapping.key_label("KEY_103") == "Up"
    assert keyboard_mapping.key_label("KEY_999") == "Key 999"


@pytest.mark.unit
def test_arrow_and_enter_keys_cannot_be_mapped():
    dispatcher, _, mount = _dispatcher()
    dispatcher.set_mapping(
        {
            "mount_up": "KEY_103",
            "mount_down": "KEY_108",
            "mount_left": "KEY_105",
            "mount_right": "KEY_106",
            "goto_start": "KEY_28",
            "tracking_off": "KEY_96",
        }
    )

    assert dispatcher.key_actions == {}
    for identifier in keyboard_mapping.RESERVED_KEY_IDS:
        assert dispatcher.handle_key(identifier, True, 1.0) is False
    assert _drain(mount) == []


@pytest.mark.unit
def test_keyboard_left_exits_test_mode_instead_of_being_captured():
    manager = keyboard_mapping.KeyboardMappingManager()
    manager.start(queue.Queue(), queue.Queue(), _Config())
    manager.start_capture(allow_left=True)

    assert manager.handle_event(keyboard_mapping.make_event(105, True), 1.0) is None
    assert (
        manager.handle_event(
            keyboard_mapping.make_event(105, False, KeyboardInterface.LEFT), 1.1
        )
        == KeyboardInterface.LEFT
    )
    assert manager.take_captured() is None
