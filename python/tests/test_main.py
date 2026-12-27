from __future__ import annotations
import pytest

from PiFinder import main


@pytest.mark.smoke
def test_smoke():
    """
    If we get here, all the imports in main work
    """
    assert True


@pytest.mark.unit
@pytest.mark.parametrize("backend", ["PiFinder.gps_ubx", "PiFinder.gps_gpsd"])
def test_startup_gps_status_opens_over_main_menu(monkeypatch, backend):
    from queue import Queue
    from unittest.mock import Mock

    from PiFinder.ui import menu_manager
    from PiFinder.ui.gpsstatus import UIGPSStatus

    # Keep the shared menu tree intact for the other menu tests.
    monkeypatch.setattr(menu_manager, "dyn_menu_indi", lambda cfg: None)
    monkeypatch.setattr(menu_manager, "dyn_menu_equipment", lambda cfg: None)
    monkeypatch.setattr(main.MenuManager, "preload_modules", lambda self: None)
    state = main.SharedStateObj()
    state.set_ui_state(main.UIState())
    state.enable_power_policy()
    menu = main.MenuManager(
        main.get_display("headless"),
        None,
        state,
        {"camera": Queue(), "gps": Queue()},
        main.config.Config(),
        Mock(),
    )
    root = menu.stack[0]
    main.show_startup_gps_status(menu, backend)
    assert isinstance(menu.stack[-1], UIGPSStatus)
    menu.update()
    menu.key_left()
    assert menu.stack == [root]


@pytest.mark.unit
@pytest.mark.parametrize(
    "backend,locked,error",
    [
        ("PiFinder.gps_ubx", True, None),
        ("PiFinder.gps_gpsd", True, None),
        ("PiFinder.gps_fake", False, None),
        ("PiFinder.gps_ubx", False, object()),
    ],
)
def test_startup_gps_preserves_screen(backend, locked, error):
    from unittest.mock import Mock

    menu = Mock(error_dialog=error)
    menu.shared_state.location.return_value.lock = locked
    main.show_startup_gps_status(menu, backend)
    menu.jump_to_label.assert_not_called()


class _Location:
    def __init__(self, source="None", error_in_m=0):
        self.source = source
        self.error_in_m = error_in_m


def test_user_location_can_replace_previous_web_location():
    assert main.should_apply_location_fix(
        _Location(source="WEB", error_in_m=0),
        {"source": "WEB", "error_in_m": 0},
    )


def test_gps_does_not_replace_user_loaded_location():
    assert not main.should_apply_location_fix(
        _Location(source="WEB", error_in_m=0),
        {"source": "GPS", "error_in_m": 1},
    )


def test_config_location_can_replace_previous_manual_location():
    assert main.should_apply_location_fix(
        _Location(source="MANUAL", error_in_m=0),
        {"source": "CONFIG: Home", "error_in_m": 0},
    )


class _PowerSharedState:
    """Minimal stand-in for the SharedState manager proxy."""

    def __init__(self, livecam_settings=None, power_state=0):
        self._livecam_settings = livecam_settings
        self._power_state = power_state
        self.imu_value = None

    def livecam_settings(self):
        if self._livecam_settings is None:
            raise RuntimeError("livecam settings unavailable")
        return self._livecam_settings

    def power_state(self):
        return self._power_state

    def set_power_state(self, value):
        self._power_state = value

    def imu(self):
        return self.imu_value


class _Cfg:
    def __init__(self, options):
        self._options = options

    def get_stored_option(self, option):
        return self._options.get(option)

    def set_option(self, option, value):
        self._options[option] = value

    def get_option(self, option, default=None):
        return self._options.get(option, default)


def _power_manager(shared_state, sleep_timeout="30s"):
    manager = main.PowerManager(
        _Cfg({"sleep_timeout": sleep_timeout, "display_brightness": 128}),
        shared_state,
        display_device=None,
    )
    # wake_screen/sleep_screen drive real hardware.
    manager.wake_screen = lambda: None
    manager.sleep_screen = lambda: None
    return manager


@pytest.mark.unit
@pytest.mark.parametrize(
    "start,steps",
    [
        (100, [(True, 120), (True, 144), (False, 130)]),
        (250, [(True, 255), (True, 255)]),
        (1, [(False, 0), (False, 0), (True, 2)]),
    ],
)
def test_brightness_shortcuts_show_latest_applied_level(monkeypatch, start, steps):
    from unittest.mock import Mock

    apply, menu = Mock(), Mock()
    monkeypatch.setattr(main, "set_brightness", apply)
    cfg = _Cfg({"display_brightness": start})
    level = start
    for increase, expected in steps:
        level = main.adjust_screen_brightness(
            level, increase=increase, cfg=cfg, menu=menu
        )
        assert level == cfg.get_option("display_brightness") == expected
        apply.assert_called_with(expected, cfg)
        menu.message.assert_called_with(f"OLED {expected}/255", timeout=1.5)
    assert menu.message.call_count == len(steps)


def test_livecam_processing_holds_the_unit_awake():
    # The legacy display still stays awake during LiveCam.
    shared_state = _PowerSharedState({"processing_enabled": True}, power_state=0)
    manager = _power_manager(shared_state)

    assert manager.livecam_holds_wake()
    manager.update()
    assert shared_state.power_state() == 1


def test_livecam_off_lets_the_unit_sleep_normally():
    shared_state = _PowerSharedState({"processing_enabled": False}, power_state=1)
    manager = _power_manager(shared_state)
    manager.last_activity = 0.0  # long idle

    assert not manager.livecam_holds_wake()
    manager.update()
    assert shared_state.power_state() == 0


def test_livecam_wake_check_survives_shared_state_errors():
    # Power management must never take down the main loop.
    shared_state = _PowerSharedState(livecam_settings=None, power_state=1)
    manager = _power_manager(shared_state)

    assert manager.livecam_holds_wake() is False


def test_livecam_wake_check_is_throttled():
    shared_state = _PowerSharedState({"processing_enabled": True}, power_state=1)
    manager = _power_manager(shared_state)

    assert manager.livecam_holds_wake() is True
    # update() runs every main-loop pass, so the proxy read must be cached.
    shared_state._livecam_settings = {"processing_enabled": False}
    assert manager.livecam_holds_wake() is True
    manager._livecam_checked_at = 0.0
    assert manager.livecam_holds_wake() is False


@pytest.mark.parametrize(
    "status_name", ["lens_measurement_status", "distortion_calibration_status"]
)
def test_active_measurement_keeps_progress_awake_until_completion(status_name):
    shared_state = _PowerSharedState({"processing_enabled": False}, power_state=0)
    status = {"state": "measuring"}
    setattr(shared_state, status_name, lambda: status)
    manager = _power_manager(shared_state)
    manager.update()
    assert shared_state.power_state() == 1
    status["state"] = "completed"
    manager._measurement_checked_at = 0.0
    manager.last_activity = 0.0
    manager.update()
    assert shared_state.power_state() == 0


def test_keypad_menu_offsets_off_and_screen_brightness(monkeypatch):
    from unittest.mock import Mock

    led, display = Mock(), Mock()
    monkeypatch.setattr(main, "keypad_led", led)
    monkeypatch.setattr(main, "display_device", display)
    for option, expected in [("0", 5), ("+3", 10), ("-4", 0.65), ("Off", 0)]:
        main.set_brightness(100, _Cfg({"keypad_brightness": option}))
        led.set_brightness.assert_called_with(expected)
        display.set_brightness.assert_called_with(100)
    main.set_brightness(0, _Cfg({"keypad_brightness": "+3"}))
    led.set_brightness.assert_called_with(0)


def test_keypad_failure_does_not_break_ui_or_retry_each_frame(monkeypatch):
    from unittest.mock import Mock

    led = Mock()
    led.set_brightness.side_effect = OSError("disconnected")
    monkeypatch.setattr(main, "keypad_led", led)
    main.set_keypad_brightness(10)
    assert main.keypad_led is None
    led.close.assert_called_once()
    main.set_keypad_brightness(20)
    led.set_brightness.assert_called_once_with(10)


def test_switch_press_updates_keypad_mode_light_once(monkeypatch):
    from unittest.mock import Mock, call

    from PiFinder.keypad_a0 import A0Keypad, MODE, matrix_keys

    led = Mock(numeric_mode=False)
    led.set_numeric_mode.side_effect = lambda value: setattr(led, "numeric_mode", value)
    monkeypatch.setattr(main, "keypad_led", led)
    keypad = A0Keypad(matrix_keys())
    for timestamp, pressed in enumerate(({MODE}, {MODE}, set(), {MODE}, set())):
        for now in (timestamp, timestamp + 0.04):
            keypad.update(pressed, now)
            main.update_keypad_mode(keypad.numeric_mode)
    assert led.set_numeric_mode.call_args_list == [call(True), call(False)]


@pytest.mark.parametrize(
    "position_locked,observer_datetime,clock_trusted,expected",
    [
        (True, None, False, (True, False)),
        (False, None, False, (False, False)),
        (False, None, True, (False, True)),
        (True, object(), False, (True, True)),
    ],
)
def test_keypad_status_uses_active_position_and_time(
    monkeypatch, position_locked, observer_datetime, clock_trusted, expected
):
    from types import SimpleNamespace

    state = SimpleNamespace(
        location=lambda: SimpleNamespace(lock=position_locked),
        utc_datetime=lambda: observer_datetime,
    )
    monkeypatch.setattr(main.gps_time_sync, "clock_is_trusted", lambda: clock_trusted)
    assert main.keypad_location_time_status(state) == expected


def test_led_failure_does_not_change_detected_board(monkeypatch):
    from unittest.mock import Mock
    from PiFinder import keypad_led

    factory = Mock(side_effect=OSError("LED failure"))
    monkeypatch.setattr(main, "_detected_board_mode", "MFNavis_A0")
    monkeypatch.setattr(main, "keypad_led", None)
    monkeypatch.setattr(main, "hardware_platform", "Pi")
    monkeypatch.setattr(keypad_led, "create_keypad_led", factory)
    cfg = _Cfg({})
    main.init_keypad_led(cfg)
    assert main.keypad_led is None
    assert cfg.get_stored_option("board_mode") == "MFNavis_A0"
    factory.assert_called_once_with("MFNavis_A0")


def test_fake_hardware_does_not_touch_led_bus(monkeypatch):
    from unittest.mock import Mock
    from PiFinder import keypad_led

    factory = Mock()
    monkeypatch.setattr(main, "keypad_led", None)
    monkeypatch.setattr(main, "hardware_platform", "Fake")
    monkeypatch.setattr(keypad_led, "create_keypad_led", factory)
    main.init_keypad_led(_Cfg({}))
    factory.assert_not_called()


def test_sleep_dim_and_wake_restore_keypad(monkeypatch):
    from unittest.mock import Mock

    led, display = Mock(), Mock()
    monkeypatch.setattr(main, "keypad_led", led)
    monkeypatch.setattr(main, "display_device", display)
    cfg = _Cfg({"display_brightness": 100, "keypad_brightness": "0"})
    manager = main.PowerManager(cfg, _PowerSharedState(), display)
    manager.sleep_screen()
    led.set_brightness.assert_called_with(1.25)
    manager.wake_screen()
    led.set_brightness.assert_called_with(5)
