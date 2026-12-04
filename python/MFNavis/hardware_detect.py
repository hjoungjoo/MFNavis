#!/usr/bin/python
# -*- coding:utf-8 -*-
"""Small startup hardware probes.

MFNavis carrier selection requires both BNO086 and FRAM ACKs. Legacy display
selection uses the Rev-4 BQ25895 charger marker for the SSD1333 panel. Imports
are safe without hardware; carrier probe errors propagate, while unavailable
display probes retain the SSD1351 default.
"""

import errno
import logging
import time

from PiFinder.board_config import A0_MODE, LEGACY_MODE

try:
    from PiFinder.i2c_bus import get_i2c
except Exception:
    get_i2c = None  # type: ignore[assignment]


logger = logging.getLogger("HardwareDetect")

BQ25895_ADDRESS = 0x6A
BNO086_ADDRESS = 0x4B
FRAM_ADDRESS = 0x50


def detect_board_mode() -> str:
    """Identify the MFNavis carrier by both IMU and FRAM address ACKs.

    Address-only probes do not read IMU packets or write FRAM contents. This
    is a board signature, not chip-ID authentication. A bus/permission failure
    must not be interpreted as legacy hardware. Keep the stored A0 mode name
    for compatibility with existing IMU, keypad matrix and FRAM settings.
    """
    if get_i2c is None:
        raise RuntimeError("blinka / board unavailable; no I2C bus")
    i2c = get_i2c()
    deadline = time.monotonic() + 0.1
    while not i2c.try_lock():
        if time.monotonic() >= deadline:
            raise TimeoutError("Board identification I2C lock timed out")
        time.sleep(0.001)
    present = []
    try:
        for address in (BNO086_ADDRESS, FRAM_ADDRESS):
            for attempt in range(3):
                try:
                    i2c.writeto(address, b"")
                except OSError as exc:
                    if exc.errno not in (errno.ENXIO, errno.EREMOTEIO):
                        raise
                    if attempt < 2:
                        time.sleep(0.01)
                        continue
                    present.append(False)
                else:
                    present.append(True)
                break
    finally:
        i2c.unlock()
    mode = A0_MODE if all(present) else LEGACY_MODE
    logger.info(
        "Detected board mode: %s (BNO086 0x4b=%s, FRAM 0x50=%s)",
        mode,
        present[0],
        present[1],
    )
    return mode


def i2c_present(address: int) -> bool:
    """Return True when an I2C address ACKs on the board I2C bus."""
    if get_i2c is None:
        raise RuntimeError("blinka / board unavailable; no I2C bus")

    i2c = get_i2c()
    locked = False
    try:
        while not i2c.try_lock():
            pass
        locked = True
        return address in i2c.scan()
    finally:
        if locked:
            i2c.unlock()


def detect_ssd1333_display() -> bool:
    """Detect whether this MFNavis should default to the SSD1333 display."""
    try:
        return i2c_present(BQ25895_ADDRESS)
    except Exception as e:
        logger.debug("SSD1333 display marker probe unavailable (%s)", e)
        return False


def default_display_hardware(board_mode: str | None = None) -> str:
    """Return the default physical display driver for this hardware."""
    return "ssd1333" if board_mode == A0_MODE or detect_ssd1333_display() else "ssd1351"
