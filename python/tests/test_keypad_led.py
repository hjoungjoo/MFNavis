"""A0 register protocol, safe failure, and legacy board selection."""

from unittest.mock import Mock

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


def test_mfnavis_factory_does_not_touch_old_gpio_drivers(monkeypatch):
    import sys
    from types import SimpleNamespace

    pwm = Mock(side_effect=AssertionError("GPIO13 belongs to display power"))
    aw = Mock(side_effect=AssertionError("GPIO12 is LED data, not reset"))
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
    monkeypatch.setattr(keypad_led, "PWMKeypad", pwm)
    monkeypatch.setattr(keypad_led, "AW9523Keypad", aw)
    driver = keypad_led.create_keypad_led("MFNavis_A0")
    driver.set_brightness(10)
    driver.set_brightness(10)
    driver.set_numeric_mode(True)
    driver.set_brightness(20)
    driver.set_numeric_mode(False)
    driver.close()
    driver.close()
    digital_in_out.assert_called_once_with(12)
    pin.switch_to_output.assert_called_once_with(value=False)
    zero = bytearray(48)
    red_at_10 = bytearray((0, 26, 0))
    red_at_20 = bytearray((0, 51, 0))
    assert [call.args for call in writer.call_args_list] == [
        (pin, zero),
        (pin, red_at_10 * 14 + bytearray(3) + red_at_10),
        (pin, red_at_10 * 16),
        (pin, red_at_20 * 16),
        (pin, red_at_20 * 14 + bytearray(3) + red_at_20),
        (pin, zero),
    ]
    pin.deinit.assert_called_once()
    pwm.assert_not_called()
    aw.assert_not_called()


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
