"""Keypad illumination drivers, independent of carrier identification.

The revised MFNavis carrier uses 16 WS2812 LEDs on GPIO12. Legacy carriers
use GPIO13 PWM for illumination. The AW9523 driver is for the earlier board.
Register definitions/timing: AW9523B datasheet V2.4, sections 8 and 9.
"""

from contextlib import contextmanager
import errno
import logging
import math
import time

from PiFinder.board_config import A0_MODE, LEGACY_MODE, get_pwm_chip

logger = logging.getLogger(__name__)


class AW9523NotFound(Exception):
    """The addressed device did not ACK or did not identify as AW9523B."""


class AW9523Keypad:
    ADDRESS = 0x5B
    # ISEL=3 selects 37 mA / 4. Cap DIM as well, to approximately 4.64 mA
    # per LED (typical), pending thermal/brightness qualification of A0.
    MAX_DIM = 128
    LOCK_TIMEOUT = 0.1

    def __init__(self, i2c, reset, on_detected=None):
        self.i2c = i2c  # Shared with the IMU; never deinit this bus.
        self.reset = reset
        self.closed = False
        self._dim = None
        try:
            self.reset.value = False
            time.sleep(0.001)
            self.reset.value = True
            time.sleep(0.005)
            with self._locked():
                chip_id = bytearray(1)
                for attempt in range(3):
                    try:
                        self.i2c.writeto_then_readfrom(self.ADDRESS, b"\x10", chip_id)
                        break
                    except OSError as exc:
                        if exc.errno not in (
                            errno.ENXIO,
                            errno.EREMOTEIO,
                            errno.ENODEV,
                        ):
                            raise
                        if attempt == 2:
                            raise AW9523NotFound("No AW9523B response at 0x5b") from exc
                        time.sleep(0.01)
                if chip_id[0] != 0x23:
                    raise AW9523NotFound(
                        f"AW9523B at 0x5b: unexpected ID 0x{chip_id[0]:02x}"
                    )
                if on_detected is not None:
                    on_detected()
                # Keep outputs high-impedance while installing the current limit.
                self._write(0x04, b"\xff\xff")
                self._write(0x06, b"\xff\xff")  # interrupts unused
                self._write(0x11, b"\x03")  # ISEL=1/4, reserved bits zero
                self._write(0x20, bytes(16))  # extinguish before LED mode
                self._write(0x12, b"\x00\x00")
            self._dim = 0
        except Exception:
            self.close()
            raise

    @contextmanager
    def _locked(self):
        deadline = time.monotonic() + self.LOCK_TIMEOUT
        while not self.i2c.try_lock():
            if time.monotonic() >= deadline:
                raise TimeoutError("AW9523B I2C bus lock timed out")
            time.sleep(0.001)
        try:
            yield
        finally:
            self.i2c.unlock()

    def _write(self, register, values):
        self.i2c.writeto(self.ADDRESS, bytes([register]) + values)

    def set_brightness(self, percentage):
        if self.closed:
            return
        percentage = float(percentage)
        if not math.isfinite(percentage):
            percentage = 0
        percentage = max(0, min(100, percentage))
        dim = min(self.MAX_DIM, round(255 * percentage / 100))
        # Keep the dimmest non-zero menu levels visible; Off is exactly zero.
        if percentage > 0:
            dim = max(1, dim)
        if dim == self._dim:
            return
        try:
            with self._locked():
                # DIM0..DIM15 are write-only; do not verify via readback.
                # Auto-increment follows schematic LED1..LED16.
                self._write(0x20, bytes([dim]) * 16)
            self._dim = dim
        except Exception:
            # RSTN also shuts down the sinks if I2C itself has failed.
            self.close()
            raise

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.reset.value = False
        finally:
            self.reset.deinit()


class PWMKeypad:
    def __init__(self):
        from rpi_hardware_pwm import HardwarePWM

        self.pwm = HardwarePWM(pwm_channel=1, hz=120, chip=get_pwm_chip())
        self.pwm.start(0)

    def set_brightness(self, percentage):
        self.pwm.change_duty_cycle(max(0, min(100, percentage)))

    def close(self):
        self.pwm.stop()


class WS2812Keypad:
    """Red keypad illumination and location/time status using RP1 PIO."""

    LED_COUNT = 16
    BUTTON_LEDS = range(1, 13)  # SW3..SW14, including Mode and Square
    UNAVAILABLE_RATIO = 0.20
    MODE_LED = 14
    STATUS_LED = 15  # Schematic LED numbers are one-based in the GRB chain.
    STATUS_LEVEL = 16
    LOCATION_MISSING_PERIOD = 3.0
    TIME_MISSING_PERIOD = 1.5

    def __init__(self):
        import board
        import digitalio
        from adafruit_raspberry_pi5_neopixel_write import neopixel_write

        self._write = neopixel_write
        self._pin = digitalio.DigitalInOut(board.D12)
        self._level = 0
        self._numeric_mode = False
        self._indicators: dict[int, str] = {}
        self._blink_on = True
        self._status = (False, False)
        self._status_since = 0.0
        self._status_on = False
        self._frame: bytearray | None = None
        try:
            self._pin.switch_to_output(value=False)
            self._render()
        except Exception:
            self._pin.deinit()
            raise

    def set_brightness(self, percentage):
        if self._pin is None:
            return
        percentage = float(percentage)
        if not math.isfinite(percentage):
            percentage = 0
        self._level = (
            max(1, round(min(100, percentage) * 255 / 100)) if percentage > 0 else 0
        )
        self._render()

    @property
    def button_level(self) -> int | None:
        """Red channel of a regular button in the last frame sent to the strip."""
        return self._frame[1] if self._frame is not None else None

    @property
    def red_levels(self):
        """Last transmitted levels in schematic order LED1..LED16."""
        return list(self._frame[1::3]) if self._frame is not None else []

    def set_power_mode(self, screen):
        self._screen = screen
        self._render()

    def set_numeric_mode(self, enabled: bool):
        if self._pin is None or self._numeric_mode == enabled:
            return
        self._numeric_mode = enabled
        self._render()

    @property
    def numeric_mode(self):
        return self._numeric_mode

    def update_indicators(self, states, now):
        # One second period. Never wake the OLED or alter the user's brightness.
        blink_on = now % 1.0 < 0.5
        if self._indicators != states or self._blink_on != blink_on:
            self._indicators = states
            self._blink_on = blink_on
            self._render()

    def update_location_time(self, location_ready: bool, time_ready: bool, now: float):
        if self._pin is None:
            return
        status = (location_ready, time_ready)
        if status != self._status:
            self._status = status
            self._status_since = now

        if location_ready == time_ready:
            on = location_ready
        else:
            period = (
                self.TIME_MISSING_PERIOD
                if location_ready
                else self.LOCATION_MISSING_PERIOD
            )
            on = (now - self._status_since) % period < period / 2
        if on != self._status_on:
            self._status_on = on
            self._render()

    def _render(self):
        frame = bytearray((0, self._level, 0)) * self.LED_COUNT
        levels = {
            "off": 0,
            "on": self._level,
            # Keep unavailable keys distinct from unassigned keys even in sleep.
            "dim": max(1, round(self._level * self.UNAVAILABLE_RATIO))
            if self._level
            else 0,
            "blink": self._level if self._blink_on else 0,
        }
        for number, state in self._indicators.items():
            # Switch all button LEDs in the same frame as the mode pixel.
            # Keep the current function states for immediate restoration.
            if self._numeric_mode and number in self.BUTTON_LEDS:
                continue
            frame[(number - 1) * 3 + 1] = levels[state]
        mode_red = (self.MODE_LED - 1) * 3 + 1
        status_red = (self.STATUS_LED - 1) * 3 + 1
        frame[mode_red] = self._level if self._numeric_mode else 0
        status_level = self.STATUS_LEVEL
        if getattr(self, "_screen", "on") in ("dim", "off"):
            status_level //= 4
        frame[status_red] = status_level if self._status_on else 0
        if frame != self._frame:
            self._write(self._pin, frame)
            # Let the chain latch before another frame or GPIO release.
            time.sleep(0.0003)
            self._frame = frame

    def close(self):
        if self._pin is None:
            return
        try:
            self._status_on = False
            self.set_brightness(0)
        finally:
            self._pin.deinit()
            self._pin = None


def create_keypad_led(board_mode):
    """Select illumination only after independent carrier identification."""
    if board_mode == A0_MODE:
        return WS2812Keypad()
    if board_mode == LEGACY_MODE:
        return PWMKeypad()
    raise ValueError(f"Unknown board mode: {board_mode}")
