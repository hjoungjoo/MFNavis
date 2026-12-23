"""A0 register protocol, safe failure, and legacy board selection."""

from unittest.mock import Mock, patch

import pytest

from PiFinder import keypad_led

pytestmark = pytest.mark.unit


class FakeBus:
    def __init__(self, chip_id=0x23):
        self.chip_id = chip_id
        self.registers = {}
        self.events = []
        self.locked = False
        self.busy = False
        self.fail = False

    def try_lock(self):
        if self.busy:
            return False
        assert not self.locked
        self.locked = True
        return True

    def unlock(self):
        assert self.locked
        self.locked = False

    def writeto_then_readfrom(self, address, out, into):
        assert self.locked and address == 0x5B and out == b"\x10"
        self.events.append("id")
        into[0] = self.chip_id

    def writeto(self, address, data):
        assert self.locked and address == 0x5B
        if self.fail:
            raise OSError("disconnected")
        self.events.append(bytes(data))
        for offset, value in enumerate(data[1:]):
            self.registers[data[0] + offset] = value
        # No output may enter LED mode with an unbounded/default current.
        if self.registers.get(0x12) == 0 or self.registers.get(0x13) == 0:
            assert self.registers[0x11] == 3
            assert all(self.registers[i] <= 128 for i in range(0x20, 0x30))


class FakeReset:
    def __init__(self):
        self.history = []
        self.deinitialized = False

    @property
    def value(self):
        return self.history[-1]

    @value.setter
    def value(self, value):
        self.history.append(value)

    def deinit(self):
        self.deinitialized = True


@pytest.fixture
def led(monkeypatch):
    monkeypatch.setattr(keypad_led.time, "sleep", lambda seconds: None)
    bus, reset = FakeBus(), FakeReset()
    return keypad_led.AW9523Keypad(bus, reset), bus, reset


def test_initialize_dark_with_current_limit_before_led_mode(led):
    driver, bus, reset = led
    assert reset.history == [False, True]
    assert bus.events[0] == "id"
    assert bus.registers[0x06] == bus.registers[0x07] == 255
    assert bus.registers[0x12] == bus.registers[0x13] == 0
    assert all(bus.registers[i] == 0 for i in range(0x20, 0x30))
    assert not bus.locked
    driver.close()
    driver.close()
    assert reset.history == [False, True, False]
    assert reset.deinitialized


@pytest.mark.parametrize(
    "percentage,dim",
    [
        (0, 0),
        (-10, 0),
        (0.01, 1),
        (10, 26),
        (25.5, 65),
        (100, 128),
        (200, 128),
        (float("nan"), 0),
        (float("inf"), 0),
    ],
)
def test_brightness_clamping_and_all_sixteen_channels(led, percentage, dim):
    driver, bus, _ = led
    driver.set_brightness(percentage)
    assert [bus.registers[i] for i in range(0x20, 0x30)] == [dim] * 16
    count = len(bus.events)
    driver.set_brightness(percentage)
    assert len(bus.events) == count  # no needless I2C writes each UI frame
    driver.set_brightness(0)
    assert [bus.registers[i] for i in range(0x20, 0x30)] == [0] * 16


def test_bad_identity_does_not_configure_outputs(monkeypatch):
    monkeypatch.setattr(keypad_led.time, "sleep", lambda seconds: None)
    bus, reset = FakeBus(chip_id=0), FakeReset()
    with pytest.raises(keypad_led.AW9523NotFound, match="unexpected ID"):
        keypad_led.AW9523Keypad(bus, reset)
    assert bus.events == ["id"]
    assert not reset.value and reset.deinitialized
    assert not bus.locked


def test_write_failure_shuts_down_via_reset_even_when_bus_is_broken(led):
    driver, bus, reset = led
    driver.set_brightness(10)
    bus.fail = True
    with pytest.raises(OSError):
        driver.set_brightness(20)
    assert driver.closed and not reset.value and reset.deinitialized
    assert not bus.locked
    driver.set_brightness(100)  # failed device stays disabled


def test_contended_bus_has_a_deadline_and_turns_leds_off(led, monkeypatch):
    driver, bus, reset = led
    driver.set_brightness(10)
    bus.busy = True
    ticks = iter([0.0, 0.05, 0.2])
    monkeypatch.setattr(keypad_led.time, "monotonic", lambda: next(ticks))
    with pytest.raises(TimeoutError):
        driver.set_brightness(20)
    assert driver.closed and not reset.value
    assert not bus.locked


def test_initialization_write_failure_releases_reset(monkeypatch):
    monkeypatch.setattr(keypad_led.time, "sleep", lambda seconds: None)
    bus, reset = FakeBus(), FakeReset()
    bus.fail = True
    with pytest.raises(OSError):
        keypad_led.AW9523Keypad(bus, reset)
    assert reset.deinitialized and not reset.value and not bus.locked


@pytest.fixture
def ws2812_hardware(monkeypatch):
    import sys
    from types import SimpleNamespace

    pin = Mock()
    digital_in_out = Mock(return_value=pin)
    writer = Mock()
    monkeypatch.setitem(sys.modules, "board", SimpleNamespace(D12=12))
    monkeypatch.setitem(
        sys.modules, "digitalio", SimpleNamespace(DigitalInOut=digital_in_out)
    )
    monkeypatch.setitem(
        sys.modules,
        "adafruit_raspberry_pi5_neopixel_write",
        SimpleNamespace(neopixel_write=writer),
    )
    return digital_in_out, pin, writer


def test_mfnavis_factory_does_not_touch_old_gpio_drivers(monkeypatch, ws2812_hardware):
    digital_in_out, pin, writer = ws2812_hardware
    pwm = Mock(side_effect=AssertionError("GPIO13 belongs to display power"))
    aw = Mock(side_effect=AssertionError("GPIO12 is LED data, not reset"))
    monkeypatch.setattr(keypad_led, "PWMKeypad", pwm)
    monkeypatch.setattr(keypad_led, "AW9523Keypad", aw)
    driver = keypad_led.create_keypad_led("MFNavis_A0")
    driver.set_brightness(10)
    driver.set_brightness(10)
    driver.update_location_time(True, True, 12.0)
    driver.set_brightness(20)
    driver.set_brightness(0)
    driver.close()
    driver.close()
    digital_in_out.assert_called_once_with(12)
    pin.switch_to_output.assert_called_once_with(value=False)
    zero = bytearray(48)
    red_at_10 = bytearray((0, 26, 0))
    red_at_20 = bytearray((0, 51, 0))
    status_on = bytearray((0, driver.STATUS_LEVEL, 0))
    assert [call.args for call in writer.call_args_list] == [
        (pin, zero),
        (pin, red_at_10 * 13 + bytearray(6) + red_at_10),
        (pin, red_at_10 * 13 + bytearray(3) + status_on + red_at_10),
        (pin, red_at_20 * 13 + bytearray(3) + status_on + red_at_20),
        (pin, bytearray(42) + status_on + bytearray(3)),
        (pin, zero),
    ]
    pin.deinit.assert_called_once()
    pwm.assert_not_called()
    aw.assert_not_called()


def test_mode_pixel_changes_independently_of_location_time_pixel(ws2812_hardware):
    _, _, writer = ws2812_hardware
    driver = keypad_led.WS2812Keypad()
    driver.set_brightness(10)

    def indicators():
        return tuple(writer.call_args.args[1][40:44:3])

    driver.update_location_time(False, True, 10.0)
    assert indicators() == (0, driver.STATUS_LEVEL)
    driver.set_numeric_mode(True)
    assert indicators() == (26, driver.STATUS_LEVEL)
    driver.update_location_time(False, True, 11.5)
    assert indicators() == (26, 0)
    driver.set_numeric_mode(False)
    assert indicators() == (0, 0)
    driver.update_location_time(False, True, 13.0)
    assert indicators() == (0, driver.STATUS_LEVEL)


@pytest.mark.parametrize(
    "location_ready,time_ready,period",
    [(False, True, 3.0), (True, False, 1.5)],
)
def test_status_pulse_lights_only_led15(
    ws2812_hardware, location_ready, time_ready, period
):
    _, pin, writer = ws2812_hardware
    driver = keypad_led.WS2812Keypad()
    start = 10.0
    for elapsed in (0.0, 0.25 * period, 0.5 * period, 0.75 * period, period):
        driver.update_location_time(location_ready, time_ready, start + elapsed)
    driver.update_location_time(False, False, start + period + 0.1)
    on = bytearray(48)
    on[43] = driver.STATUS_LEVEL
    off = bytearray(48)
    assert [call.args for call in writer.call_args_list] == [
        (pin, off),
        (pin, on),
        (pin, off),
        (pin, on),
        (pin, off),
    ]


def test_legacy_factory_selects_pwm(monkeypatch):
    pwm = Mock()
    monkeypatch.setattr(keypad_led, "PWMKeypad", pwm)
    assert keypad_led.create_keypad_led("legacy") is pwm.return_value


def test_unknown_board_never_selects_pwm(monkeypatch):
    pwm = Mock()
    monkeypatch.setattr(keypad_led, "PWMKeypad", pwm)
    with pytest.raises(ValueError):
        keypad_led.create_keypad_led(None)
    pwm.assert_not_called()


def test_legacy_pwm_channel_remains_one(monkeypatch):
    import sys
    import types

    pwm = Mock()
    constructor = Mock(return_value=pwm)
    monkeypatch.setitem(
        sys.modules, "rpi_hardware_pwm", types.SimpleNamespace(HardwarePWM=constructor)
    )
    monkeypatch.setattr(keypad_led, "get_pwm_chip", lambda: 2)
    driver = keypad_led.PWMKeypad()
    constructor.assert_called_once_with(pwm_channel=1, hz=120, chip=2)
    pwm.start.assert_called_once_with(0)
    driver.set_brightness(12.75)
    pwm.change_duty_cycle.assert_called_once_with(12.75)
    driver.close()
    pwm.stop.assert_called_once()


def test_oled_off_keeps_dimmed_keys_and_status_until_shutdown(ws2812_hardware):
    _, _, writer = ws2812_hardware
    driver = keypad_led.WS2812Keypad()
    driver.set_brightness(63 * 0.05)
    driver.set_numeric_mode(True)
    driver.update_location_time(False, True, 10.0)
    driver.set_power_mode("dim")
    assert driver.button_level == 8
    assert tuple(writer.call_args.args[1][40:44:3]) == (8, 4)
    count = writer.call_count
    driver.set_power_mode("off")
    assert writer.call_count == count
    driver.update_location_time(False, True, 11.5)
    assert driver.button_level == 8
    assert tuple(writer.call_args.args[1][40:44:3]) == (8, 0)
    driver.update_location_time(False, True, 13.0)
    assert tuple(writer.call_args.args[1][40:44:3]) == (8, 4)
    driver.close()
    assert writer.call_args.args[1] == bytearray(48)


def test_individual_key_states_survive_sleep_and_mode_changes(ws2812_hardware):
    _, _, writer = ws2812_hardware
    driver = keypad_led.WS2812Keypad()
    driver.set_brightness(12.75)
    states = {3: "off", 4: "dim", 7: "blink", 5: "on", 16: "dim"}
    driver.update_indicators(states, 1.1)

    def red():
        return list(writer.call_args.args[1][1::3])

    assert red() == [33, 33, 0, 7, 33, 33, 33, 33, 33, 33, 33, 33, 33, 0, 0, 7]
    driver.set_brightness(3.15)
    driver.set_power_mode("off")
    driver.set_numeric_mode(True)
    assert red() == [8] * 14 + [0, 2]
    driver.update_indicators(states, 1.6)
    assert red() == [8] * 14 + [0, 2]
    driver.set_numeric_mode(False)
    assert red() == [8, 8, 0, 2, 8, 8, 0, 8, 8, 8, 8, 8, 8, 0, 0, 2]
    driver.update_indicators(states, 2.1)
    assert red()[6] == 8
    driver.set_brightness(0)
    assert not any(red())


def test_catalog_auto_mode_and_manual_override_share_led_state(ws2812_hardware):
    from multiprocessing import Value
    from types import SimpleNamespace

    from PiFinder import main
    from PiFinder.a0_controls import A0Controls
    from PiFinder.keypad_a0 import A0Keypad, MODE, matrix_keys
    from PiFinder.ui.object_list import UIObjectList

    driver = keypad_led.WS2812Keypad()
    driver.set_brightness(20 * 100 / 255)
    driver.update_indicators(dict.fromkeys(range(1, 13), "off"), 1.0)
    mode = Value("b", False)
    pad = A0Keypad(matrix_keys(), mode)
    menu = SimpleNamespace(stack=[object(), UIObjectList.__new__(UIObjectList)])
    controls = A0Controls(menu, None, {}, None)
    with patch.object(main, "keypad_led", driver):
        main.update_keypad_mode(controls.sync_numeric_mode(mode))
        assert pad.numeric_mode and driver.red_levels[13] == 20
        assert driver.red_levels[:12] == [20] * 12
        pad.update({MODE}, 1.0)
        pad.update({MODE}, 1.04)
        main.update_keypad_mode(controls.sync_numeric_mode(mode))
        assert not pad.numeric_mode and driver.red_levels[13] == 0
        assert driver.red_levels[:12] == [0] * 12


@pytest.mark.parametrize(
    "screen,level", [("on", 20), ("dim", 5), ("off", 5), ("on", 0)]
)
def test_numeric_mode_lights_all_buttons_and_restores_latest_states(
    ws2812_hardware, screen, level
):
    from PiFinder import main
    from PiFinder.keypad_a0 import A0Keypad, MODE, matrix_keys

    driver = keypad_led.WS2812Keypad()
    driver.set_power_mode(screen)
    driver.set_brightness(level * 100 / 255)
    driver.update_location_time(True, True, 1.0)
    driver.update_indicators({**dict.fromkeys(range(1, 13), "off"), 16: "dim"}, 1.0)
    status = driver.red_levels[14]
    pad = A0Keypad(matrix_keys())

    def toggle(t):
        for i, keys in enumerate(({MODE}, set())):
            now = t + i * 0.1
            pad.update(keys, now)
            pad.update(keys, now + 0.04)
            main.update_keypad_mode(pad.numeric_mode)

    with patch.object(main, "keypad_led", driver):
        toggle(1)
        assert driver.red_levels == [level] * 14 + [status, level // 5]
        states = {3: "off", 6: "off", 7: "blink", 8: "dim", 13: "on", 16: "blink"}
        for now in (1.6, 2.1, 2.6):
            driver.update_indicators(states, now)
            assert driver.red_levels[:12] == [level] * 12
        assert driver.red_levels[12:] == [level, level, status, 0]
        toggle(3)
        assert driver.red_levels[13] == 0
        assert driver.red_levels[2] == driver.red_levels[5] == driver.red_levels[6] == 0
        assert driver.red_levels[7] == level // 5


@pytest.mark.parametrize(
    "screen,level,unavailable",
    [("on", 20, 4), ("dim", 5, 1), ("off", 5, 1), ("off", 2, 1), ("on", 0, 0)],
)
def test_unavailable_mount_keys_contrast(ws2812_hardware, screen, level, unavailable):
    driver = keypad_led.WS2812Keypad()
    driver.set_power_mode(screen)
    driver.set_brightness(level * 100 / 255)
    mount_leds = (8, 12, 7, 5)  # <, >, G, X
    driver.update_indicators(
        {1: "on", 3: "off", 4: "on", 6: "off", **dict.fromkeys(mount_leds, "dim")}, 1.0
    )
    frame = driver.red_levels
    assert frame[0] == frame[3] == level  # A is SW6 / LED4
    assert frame[2] == frame[5] == 0
    assert all(frame[number - 1] == unavailable for number in mount_leds)
    for state, now, expected in (
        ("blink", 1.6, 0),
        ("blink", 2.1, level),
        ("dim", 2.2, unavailable),
    ):
        driver.update_indicators({4: state, **dict.fromkeys(mount_leds, "dim")}, now)
        assert driver.red_levels[3] == expected
        assert all(
            driver.red_levels[number - 1] == unavailable for number in mount_leds
        )
