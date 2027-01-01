#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module is the main entry point for PiFinder it:
* Initializes the display
* Spawns keyboard process
* Sets up time/location via GPS
* Spawns camers/solver process
* then runs the UI loop

"""

from __future__ import annotations

import gettext

import os

# skyfield performance fix, see: https://rhodesmill.org/skyfield/accuracy-efficiency.html
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
import time
import queue
import json
import logging
import argparse
from concurrent.futures import ThreadPoolExecutor
import threading
from pathlib import Path
from PIL import Image
from multiprocessing import Process, Queue, Value
from multiprocessing import Event
from PiFinder.tracking_commands import PriorityMountQueue
from multiprocessing.managers import BaseManager

import PiFinder.i18n  # noqa: F401
from PiFinder import solver
from PiFinder import config
from PiFinder import pos_server
from PiFinder import utils, power
from PiFinder import server
from PiFinder import keyboard_interface
from PiFinder import gps_time_sync

from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.catalogs import CatalogBuilder, CatalogFilter, Catalogs
from PiFinder.calc_utils import sf_utils
from PiFinder.state_utils import sleep_for_framerate
from PiFinder.livecam_config import processing_enabled

from PiFinder.ui.console import UIConsole
from PiFinder.ui.menu_manager import MenuManager

from PiFinder.state import SharedStateObj, UIState

from PiFinder.ui_tasks import UIConfig, SnapshotJobs

from PiFinder.displays import DisplayBase, get_display

import PiFinder.manager_patch as patch

from typing import Any, TYPE_CHECKING

# Mypy i8n fix
if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("main")

hardware_platform = "Pi"
display_hardware = "SSD1351"
display_device: DisplayBase = DisplayBase()
keypad_led = None
_detected_board_mode = None
_startup_lock_acquired = False
_ui_running = False
_terminate_requested = False
USER_LOCATION_SOURCES = {"WEB", "MANUAL"}
USER_LOCATION_PREFIXES = ("CONFIG:",)
SLEW_RATE_POPUP_LABELS = (
    "Off",
    "1/2",
    "1",
    "2",
    "4",
    "8",
    "20",
    "48",
    "1/2 MAX",
    "MAX",
)
# Throttle for the LiveCam wake check; update() runs every main-loop pass.
LIVECAM_WAKE_POLL_SECONDS = 1.0


def _is_user_location_source(source: str | None) -> bool:
    source = source or ""
    return source in USER_LOCATION_SOURCES or source.startswith(USER_LOCATION_PREFIXES)


def should_apply_location_fix(current_location: Any, gps_content: dict) -> bool:
    """Return True when a GPS queue fix should replace the current location."""
    new_source = str(gps_content.get("source") or "")
    if _is_user_location_source(new_source):
        return True

    current_source = str(getattr(current_location, "source", "") or "")
    if _is_user_location_source(current_source) or current_source == "replay":
        return False

    current_error = float(getattr(current_location, "error_in_m", 0) or 0)
    new_error = float(gps_content.get("error_in_m", 0) or 0)
    return current_error == 0 or new_error < current_error


def show_startup_gps_status(menu: MenuManager, gps_backend: str) -> None:
    """Open GPS Status while a real receiver is acquiring the initial location."""
    if gps_backend == "PiFinder.gps_fake" or menu.error_dialog is not None:
        return
    if not menu.shared_state.location().lock:
        logger.info("Waiting for initial location, opening GPS Status")
        menu.jump_to_label("gps_status")


def prepare_hardware_settings():
    """Select the installed profile, but only sync FRAM on confirmed hardware."""
    global _detected_board_mode
    from PiFinder import fram_config
    from PiFinder.board_config import A0_MODE, installed_board_mode
    from PiFinder.hardware_detect import detect_board_mode

    fram_config.disable(utils.runtime_dir)
    _detected_board_mode = installed_board_mode(utils.data_dir)
    try:
        detected = detect_board_mode()
    except Exception:
        logger.exception("Could not identify carrier hardware; FRAM sync disabled")
        return
    _detected_board_mode = _detected_board_mode or detected
    if detected == A0_MODE:
        try:
            fram_config.startup_sync(
                Path(utils.data_dir, "config.json"),
                Path(utils.pifinder_dir, "default_config.json"),
                utils.runtime_dir,
            )
        except Exception:
            # Unavailable FRAM is not an empty backup: preserve the SD settings.
            logger.exception("FRAM sync failed; keeping existing config.json")


def _save_detected_board_mode(cfg):
    if (
        _detected_board_mode is not None
        and cfg.get_stored_option("board_mode") != _detected_board_mode
    ):
        cfg.set_option("board_mode", _detected_board_mode)


def init_keypad_led(cfg):
    global keypad_led, _detected_board_mode
    if hardware_platform != "Pi":
        return
    from PiFinder.keypad_led import create_keypad_led
    from PiFinder.hardware_detect import detect_board_mode

    try:
        if _detected_board_mode is None:
            _detected_board_mode = detect_board_mode()
        _save_detected_board_mode(cfg)
        if keypad_led is None:
            keypad_led = create_keypad_led(_detected_board_mode)
        logger.info(
            "Board mode: %s; keypad LED driver: %s",
            _detected_board_mode,
            type(keypad_led).__name__,
        )
    except Exception:
        # LED failure must not overwrite the independently detected carrier.
        logger.exception("Keypad illumination unavailable; check board and boot config")
        keypad_led = None


def close_keypad_led():
    global keypad_led
    device, keypad_led = keypad_led, None
    if device is not None:
        try:
            device.close()
        except Exception:
            logger.exception("Could not shut down keypad LEDs")


def close_local_hardware():
    close_keypad_led()
    try:
        display_device.close()
    except Exception:
        logger.exception("Could not shut down display")


def set_keypad_brightness(percentage: float):
    """Apply the existing 0..100 keypad brightness scale to either driver."""
    if keypad_led is not None:
        try:
            keypad_led.set_brightness(percentage)
        except Exception:
            logger.exception("Keypad illumination failed; disabling LEDs")
            close_keypad_led()


def update_keypad_mode(numeric_mode: bool):
    if keypad_led is None or keypad_led.numeric_mode == numeric_mode:
        return
    try:
        keypad_led.set_numeric_mode(numeric_mode)
    except Exception:
        logger.exception("Keypad mode light failed; disabling LEDs")
        close_keypad_led()


def keypad_location_time_status(shared_state):
    location = shared_state.location()
    location_ready = bool(location and location.lock)
    time_ready = (
        shared_state.utc_datetime() is not None or gps_time_sync.clock_is_trusted()
    )
    return location_ready, time_ready


def update_keypad_status(location_ready: bool, time_ready: bool, now: float):
    if keypad_led is not None:
        try:
            keypad_led.update_location_time(location_ready, time_ready, now)
        except Exception:
            logger.exception("Location/time status light failed; disabling LEDs")
            close_keypad_led()


def set_brightness(level, cfg):
    """
    Sets oled/keypad brightness
    0-255
    """
    global display_device
    display_device.set_brightness(level)
    set_keypad_from_display_level(level, cfg)


def adjust_screen_brightness(level: int, *, increase: bool, cfg, menu) -> int:
    """Show the saved OLED level only for an explicit brightness shortcut."""
    if increase:
        level = min(255, level + max(2, int(level * 0.2)))
    else:
        level = max(0, level - max(1, int(level * 0.1)))
    set_brightness(level, cfg)
    cfg.set_option("display_brightness", level)
    menu.message(f"OLED {level}/255", timeout=1.5)
    return level


def set_keypad_from_display_level(level, cfg):
    """Apply the user's key brightness offset without waking the OLED."""
    if keypad_led:
        # determine offset for keypad
        keypad_offsets = {
            "+3": 2,
            "+2": 1.6,
            "+1": 1.3,
            "0": 1,
            "-1": 0.75,
            "-2": 0.5,
            "-3": 0.25,
            "-4": 0.13,
            "Off": 0,
        }
        keypad_brightness = cfg.get_option("keypad_brightness")
        set_keypad_brightness(level * 0.05 * keypad_offsets[keypad_brightness])


def setup_dirs():
    utils.create_path(Path(utils.data_dir))
    utils.create_path(Path(utils.data_dir, "captures"))
    utils.create_path(Path(utils.data_dir, "obslists"))
    utils.create_path(Path(utils.data_dir, "screenshots"))
    utils.create_path(Path(utils.data_dir, "solver_debug_dumps"))
    utils.create_path(Path(utils.data_dir, "logs"))
    utils.create_path(Path(utils.data_dir, "telemetry"))
    os.chmod(Path(utils.data_dir), 0o777)


patch.apply()


class StateManager(BaseManager):
    pass


StateManager.register("SharedState", SharedStateObj)
StateManager.register("UIState", UIState)
StateManager.register("NewImage", Image.new)


class PowerManager:
    def __init__(self, cfg, shared_state, display_device):
        self.cfg = cfg
        self.shared_state = shared_state
        self.display_device = display_device
        self.last_activity = time.time()
        self._livecam_checked_at = 0.0
        self._livecam_wake_cached = False
        self._measurement_checked_at = 0.0
        self._measurement_wake_cached = False

    def register_activity(self):
        """
        Resets idle counter, wakes up systems if needed
        returns True if activity caused wakeup
        """
        self.last_activity = time.time()

        # power states
        # 0 = Sleep
        # 1 = Wake
        if self.shared_state.power_state() < 1:
            # wake up
            self.wake_up()
            return True

        return False

    def wake_up(self):
        """
        Do all the wakeup things
        """
        self.last_activity = time.time()
        self.shared_state.set_power_state(1)
        self.wake_screen()

    def go_to_sleep(self):
        """
        Do all the sleep things
        """
        self.shared_state.set_power_state(0)
        self.sleep_screen()

    def livecam_holds_wake(self) -> bool:
        """
        True while LiveCam processing is on.

        Legacy hardware keeps the UI awake for LiveCam. A0 independently
        tracks display activity and observation requirements.
        """
        if not hasattr(self.shared_state, "livecam_settings"):
            return False
        # update() runs every main-loop pass and shared_state is a manager
        # proxy, so this read is throttled rather than paid per frame.
        now = time.time()
        if now - self._livecam_checked_at < LIVECAM_WAKE_POLL_SECONDS:
            return self._livecam_wake_cached
        self._livecam_checked_at = now
        try:
            self._livecam_wake_cached = processing_enabled(
                self.shared_state.livecam_settings()
            )
        except Exception:
            # Never let a power-management read take down the main loop.
            self._livecam_wake_cached = False
        return self._livecam_wake_cached

    def measurement_holds_wake(self) -> bool:
        """Keep calibration progress visible and camera frames flowing."""
        now = time.time()
        if now - self._measurement_checked_at < LIVECAM_WAKE_POLL_SECONDS:
            return self._measurement_wake_cached
        self._measurement_checked_at = now
        self._measurement_wake_cached = False
        for name in ("lens_measurement_status", "distortion_calibration_status"):
            try:
                status = getattr(self.shared_state, name, lambda: {})() or {}
                if status.get("state") in {
                    "requested",
                    "waiting_stars",
                    "measuring",
                    "collecting",
                }:
                    self._measurement_wake_cached = True
            except Exception:
                pass
        return self._measurement_wake_cached

    def update(self):
        """
        Check IMU for activity
        go to sleep if needed
        if asleep, Introduce wait state
        """
        if self.livecam_holds_wake() or self.measurement_holds_wake():
            # Also wakes a sleeping unit, so turning processing on from the
            # web UI starts producing frames immediately.
            self.register_activity()
            return

        if self.get_sleep_timeout() <= 0:
            # Disabled
            self.register_activity()
            return

        if self.shared_state.power_state() > 0:
            # We are awake, should we sleep?
            if time.time() - self.last_activity > self.get_sleep_timeout():
                self.go_to_sleep()

        else:  # We are asleepd, should we wake up?
            _imu = self.shared_state.imu()
            if _imu:
                if _imu.is_usable() and _imu.moving:
                    self.wake_up()

    def get_sleep_timeout(self):
        """
        returns the sleep timeout amount
        """
        sleep_timeout_option = self.cfg.get_option("sleep_timeout")
        sleep_timeout = {
            "Off": -1,
            "10s": 10,
            "20s": 20,
            "30s": 30,
            "1m": 60,
            "2m": 120,
        }[sleep_timeout_option]
        return sleep_timeout

    def get_screen_off_timeout(self):
        """
        returns the screen off timeout amount
        """
        screen_off_option = self.cfg.get_option("screen_off_timeout")
        screen_off = {
            "Off": -1,
            "30s": 30,
            "1m": 60,
            "10m": 600,
            "30m": 1800,
        }[screen_off_option]
        return screen_off

    def wake_screen(self) -> None:
        screen_brightness = self.cfg.get_option("display_brightness")
        set_brightness(screen_brightness, self.cfg)
        self.display_device.device.show()

    def sleep_screen(self):
        screen_brightness = self.cfg.get_option("display_brightness")
        set_brightness(int(screen_brightness / 4), self.cfg)
        self.display_device.device.show()


class BoardPowerManager:
    """Apply manager decisions on the UI thread, the sole owner of the panel."""

    def __init__(self, cfg, shared_state, display_device, *, acquiring_gps=False):
        self.cfg, self.shared_state, self.display = cfg, shared_state, display_device
        self.keys = power.WakeKeys()
        self.screen = "on"
        self.next_check = self.next_log = 0.0
        self.sleep_pending = False
        self.capture = False
        self.applied = None
        self.previous = None
        self.gps_start_until = time.monotonic() + 60 if acquiring_gps else 0.0

    def request_sleep(self):
        # The confirming joystick press may still be held. Wait for release.
        self.sleep_pending = True

    def register_activity(self):
        self.gps_start_until = 0.0
        self.shared_state.power_event("input")
        return False

    def filter_input(self, key, menu):
        if menu.error_dialog is not None:
            self.sleep_pending = False
            # The dialog owns releases while visible. Never retain a held
            # key after dismissal, or the board would stay awake forever.
            self.keys.down.clear()
            self.keys.consumed.clear()
            return key
        if key is None:
            return None
        suppress = self.keys.suppress(
            key,
            self.screen != "on",
            zero_is_stop=getattr(menu.stack[-1], "zero_is_stop", False),
        )
        if suppress:
            self.register_activity()
            return None
        return key

    def update(self, menu):
        from PiFinder import solver_capture

        now = time.monotonic()
        page = menu.stack[-1]
        gps_page = getattr(page, "gps_lock_boost", False) is True
        if gps_page:
            # Leaving this page must wake even during the startup quiet period.
            self.gps_start_until = 0.0
        local = bool(
            (not gps_page and (menu.error_dialog or self.keys.down))
            or getattr(page, "needs_camera", False)
        )
        if now >= self.next_check:
            self.capture = solver_capture.capture_status()["requested_active"]
            self.next_check = now + 0.5
        if self.sleep_pending and not self.keys.down:
            self.sleep_pending = False
            if not local:
                self.shared_state.power_event("sleep")
        status = self.shared_state.power_tick(
            self.cfg.get_option("sleep_timeout"),
            self.cfg.get_option("screen_off_timeout"),
            local,
            self.capture,
            gps_lock_boost=now < self.gps_start_until,
            gps_page=gps_page,
        )
        if status is None:
            return
        reasons = status["reasons"]
        if hasattr(page, "set_observation_priority"):
            page.set_observation_priority(
                any(
                    r in reasons
                    for r in (
                        "slew",
                        "waiting",
                        "tracking",
                        "manual",
                        "remote",
                        "capture",
                    )
                )
            )
        screen = status["screen"]
        brightness = self.cfg.get_option("display_brightness")
        settings = (screen, brightness, self.cfg.get_option("keypad_brightness"))
        if self.applied != settings:
            if keypad_led is not None and hasattr(keypad_led, "set_power_mode"):
                keypad_led.set_power_mode(screen)
            level = (
                max(1, brightness // 4)
                if screen in ("dim", "off") and brightness
                else brightness
            )
            if screen == "off":
                # Only the OLED blanks. Keep the keys visible at stage-one brightness.
                set_keypad_from_display_level(level, self.cfg)
                self.display.device.hide()
            else:
                set_brightness(level, self.cfg)
                self.display.device.show()
            self.applied = settings
            self.screen = screen
            menu.invalidate_output()
        menu.output_idle = status["idle"]
        summary = (screen, status["idle"], status["camera"], reasons)
        if summary != self.previous or now >= self.next_log:
            if self.previous != summary:
                logger.info("Power screen=%s idle=%s camera=%s reasons=%s", *summary)
            self.previous = summary
            self.next_log = now + 2
            path = Path(utils.runtime_dir, "power_status.json")
            try:
                tmp = path.with_suffix(".tmp")
                report = dict(status, updated=time.time())
                key_level = getattr(keypad_led, "button_level", None)
                if isinstance(key_level, int):
                    report["keypad_level"] = key_level
                levels = getattr(keypad_led, "red_levels", None)
                if isinstance(levels, list):
                    report["keypad_leds"] = levels
                tmp.write_text(json.dumps(report))
                tmp.replace(path)
            except OSError:
                logger.warning("Power diagnostics unavailable")


def route_keypad_input(keycode, mapping, power_manager, menu):
    """Allow a bound full stop through sleep and modal errors, never through Test Keys."""
    from PiFinder.keyboard_mapping import is_keyboard_event

    stop = mapping.is_stop(keycode)
    if isinstance(power_manager, BoardPowerManager) and not stop:
        keycode = power_manager.filter_input(keycode, menu)
    activity = keycode is not None
    if menu.error_dialog is not None and not stop:
        if is_keyboard_event(keycode):
            keycode = mapping.error_dialog_key(keycode)
        menu.consume_error_key(keycode)
        return activity, None
    if is_keyboard_event(keycode):
        keycode = mapping.handle_event(keycode)
    return activity, keycode


def start_profiling():
    """Start profiling for performance analysis"""
    import cProfile

    profiler = cProfile.Profile()
    profiler.enable()
    startup_profile_start = time.time()
    return profiler, startup_profile_start


def stop_profiling(profiler, startup_profile_start):
    """Stop profiling and save results"""
    import pstats

    profiler.disable()
    startup_profile_time = time.time() - startup_profile_start
    profile_path = utils.data_dir / "startup_profile.prof"
    profiler.dump_stats(str(profile_path))

    logger = logging.getLogger("Main.Profiling")
    logger.info(f"=== Startup Profiling Complete ({startup_profile_time:.2f}s) ===")
    logger.info(f"Profile saved to: {profile_path}")
    logger.info("To analyze, run:")
    logger.info(
        f"  python -c \"import pstats; p = pstats.Stats('{profile_path}'); p.sort_stats('cumulative').print_stats(30)\""
    )

    summary_path = utils.data_dir / "startup_profile.txt"
    with open(summary_path, "w") as f:
        ps = pstats.Stats(profiler, stream=f)
        f.write(f"=== STARTUP PROFILING ({startup_profile_time:.2f}s) ===\n\n")
        f.write("Top 30 functions by cumulative time:\n")
        f.write("=" * 80 + "\n")
        ps.sort_stats("cumulative").print_stats(30)
        f.write("\n" + "=" * 80 + "\n")
        f.write("Top 30 functions by internal time:\n")
        f.write("=" * 80 + "\n")
        ps.sort_stats("time").print_stats(30)
    logger.info(f"Text summary saved to: {summary_path}")


def _build_pygame_keymaps():
    """
    Build the pygame key -> KeyboardInterface keycode maps used when a pygame
    display is active. Returns (key_map, ctrl_key_map).

    Ctrl+key produces the ALT_* keycodes, which emulate the hardware keypad's
    SQUARE-modifier chord (see keyboard_local.py). Pulled out of main() purely
    to keep the event loop readable; see docs/adr/0004 for why pygame keys are
    captured in the main process at all rather than in a keyboard_* subprocess.
    """
    import pygame
    from PiFinder.keyboard_interface import KeyboardInterface

    # +/= and - for PLUS/MINUS, Enter/Space/Z for SQUARE, M for LNG_SQUARE
    key_map = {
        pygame.K_LEFT: KeyboardInterface.LEFT,
        pygame.K_UP: KeyboardInterface.UP,
        pygame.K_DOWN: KeyboardInterface.DOWN,
        pygame.K_RIGHT: KeyboardInterface.RIGHT,
        pygame.K_EQUALS: KeyboardInterface.PLUS,
        pygame.K_PLUS: KeyboardInterface.PLUS,
        pygame.K_KP_PLUS: KeyboardInterface.PLUS,
        pygame.K_MINUS: KeyboardInterface.MINUS,
        pygame.K_KP_MINUS: KeyboardInterface.MINUS,
        pygame.K_RETURN: KeyboardInterface.SQUARE,
        pygame.K_KP_ENTER: KeyboardInterface.SQUARE,
        pygame.K_SPACE: KeyboardInterface.SQUARE,
        pygame.K_z: KeyboardInterface.SQUARE,
        pygame.K_m: KeyboardInterface.LNG_SQUARE,
        pygame.K_0: 0,
        pygame.K_1: 1,
        pygame.K_2: 2,
        pygame.K_3: 3,
        pygame.K_4: 4,
        pygame.K_5: 5,
        pygame.K_6: 6,
        pygame.K_7: 7,
        pygame.K_8: 8,
        pygame.K_9: 9,
    }

    ctrl_key_map = {
        pygame.K_EQUALS: KeyboardInterface.ALT_PLUS,
        pygame.K_PLUS: KeyboardInterface.ALT_PLUS,
        pygame.K_KP_PLUS: KeyboardInterface.ALT_PLUS,
        pygame.K_MINUS: KeyboardInterface.ALT_MINUS,
        pygame.K_KP_MINUS: KeyboardInterface.ALT_MINUS,
        pygame.K_LEFT: KeyboardInterface.ALT_LEFT,
        pygame.K_UP: KeyboardInterface.ALT_UP,
        pygame.K_DOWN: KeyboardInterface.ALT_DOWN,
        pygame.K_RIGHT: KeyboardInterface.ALT_RIGHT,
        pygame.K_0: KeyboardInterface.ALT_0,
    }

    return key_map, ctrl_key_map


def start_bluetooth_keyboard_autoreconnect() -> None:
    """
    Start non-blocking Bluetooth keyboard reconnection for paired devices.
    """
    if hardware_platform != "Pi":
        return

    try:
        from PiFinder import sys_utils

        reconnect_thread = threading.Thread(
            target=sys_utils.auto_reconnect_bluetooth_keyboards,
            kwargs={
                "attempts": 12,
                "delay_seconds": 5,
                "connect_timeout": 10,
            },
            name="BluetoothKeyboardReconnect",
            daemon=True,
        )
        reconnect_thread.start()
        logger.info("Bluetooth keyboard auto-reconnect started")
    except Exception as e:
        logger.warning("Could not start Bluetooth keyboard auto-reconnect: %s", e)


def main(
    log_helper: MultiprocLogging,
    script_name=None,
    show_fps=False,
    verbose=False,
    profile_startup=False,
) -> None:
    """
    Get this show on the road!
    """
    global display_device, display_hardware, _ui_running

    # init queues
    console_queue: Queue = Queue()
    keyboard_queue: Queue = Queue()
    gps_queue: Queue = Queue()
    gps_command_queue: Queue = Queue()
    imu_command_queue: Queue = Queue()
    camera_command_queue: Queue = Queue()
    solver_queue: Queue = Queue()
    alignment_command_queue: Queue = Queue()
    alignment_response_queue: Queue = Queue()
    ui_queue: Queue = Queue()
    mountcontrol_queue = PriorityMountQueue()
    goto_guide_queue = PriorityMountQueue(
        mountcontrol_queue.cancellation, mountcontrol_queue.stop_epoch
    )

    # init queues for logging
    keyboard_logqueue: Queue = log_helper.get_queue()
    gps_logqueue: Queue = log_helper.get_queue()
    camera_logqueue: Queue = log_helper.get_queue()
    solver_logqueue: Queue = log_helper.get_queue()
    server_logqueue: Queue = log_helper.get_queue()
    posserver_logqueue: Queue = log_helper.get_queue()
    integrator_logqueque: Queue = log_helper.get_queue()
    imu_logqueue: Queue = log_helper.get_queue()
    mountcontrol_logqueue: Queue = log_helper.get_queue()
    goto_guide_logqueue: Queue = log_helper.get_queue()

    # Refuse to start if another instance is already running. A second copy
    # would otherwise boot and let its subsystems (web/pos-server ports, cedar
    # shmem, hardware devices) silently collide with the live one.
    if not _startup_lock_acquired and not utils.acquire_single_instance_lock():
        return

    # Start log consolidation process first.
    log_helper.start()

    cfg = UIConfig()
    cfg.ensure_source_version()
    # Optional SPI clock override (MHz). Lower values reduce display-bus EMI
    # into the GPS band; 0 keeps the per-driver default.
    display_spi_mhz = int(cfg.get_option("display_spi_speed_mhz", 0) or 0)
    display_device = get_display(
        display_hardware,
        spi_speed_hz=display_spi_mhz * 1_000_000,
        board_mode=_detected_board_mode,
    )
    from PiFinder.board_config import A0_MODE

    if _detected_board_mode == A0_MODE and display_hardware == "ssd1333":
        from PiFinder.splash import draw_splash

        display_device.set_brightness(cfg.get_option("display_brightness"))
        draw_splash(display_device)
    init_keypad_led(cfg)
    setup_dirs()

    from PiFinder.operation_errors import MountErrorGate

    mount_error_gate = MountErrorGate()

    def show_mount_process_error(error):
        if mount_error_gate.ready_at is not None:
            menu_manager.show_error(error)

    # Instantiate base keyboard class for keycode
    keyboard_base = keyboard_interface.KeyboardInterface()

    os_detail, platform, arch = utils.get_os_info()
    logger.info("MFNavis running on %s, %s, %s", os_detail, platform, arch)

    # init UI Modes
    integrator_command_queue: Queue = Queue()

    command_queues = {
        "camera": camera_command_queue,
        "console": console_queue,
        "ui_queue": ui_queue,
        "align_command": alignment_command_queue,
        "align_response": alignment_response_queue,
        "gps": gps_queue,
        "imu": imu_command_queue,
        "integrator": integrator_command_queue,
        "mountcontrol": mountcontrol_queue,
        "goto_guide": goto_guide_queue,
    }
    if gps_monitor.__name__ == "PiFinder.gps_ubx":
        command_queues["gps_command"] = gps_command_queue
    gps_time_monitor = gps_time_sync.GpsTimeSyncMonitor.from_config(cfg)
    gps_time_monitor.write_startup_status()

    # Joystick/gamepad input: libinput (keyboard_pi) ignores joystick-class
    # devices, so a paired controller needs its own evdev reader. Buttons the
    # user mapped in Settings > Controls > Gamepad become keypad keycodes or
    # direct mount commands (see PiFinder.joystick_input).
    try:
        from PiFinder import joystick_input

        joystick_input.manager().start(keyboard_queue, mountcontrol_queue, cfg)
    except Exception:
        logger.exception("Joystick input unavailable")

    # Physical-keyboard events arrive from keyboard_pi with their raw Linux
    # key identity. The main-process manager provides configurable mount
    # shortcuts plus the Settings > Controls > Key Mapping capture/test UI.
    from PiFinder import keyboard_mapping

    keyboard_mapping_manager = keyboard_mapping.manager()
    keyboard_mapping_manager.start(keyboard_queue, mountcontrol_queue, cfg)

    # init screen
    screen_brightness = cfg.get_option("display_brightness")
    set_brightness(screen_brightness, cfg)
    if cfg.get_option("screen_direction") == "as_bloom":
        display_device.device.rotate = 3

    # Set user interface language
    lang = cfg.get_option("language", "en")
    langXX = gettext.translation(
        "messages", "locale", languages=[lang], fallback=(lang == "en")
    )
    langXX.install()

    with StateManager() as manager:
        shared_state = manager.SharedState()  # type: ignore[attr-defined]
        if _detected_board_mode == A0_MODE:
            shared_state.enable_power_policy()
        location = shared_state.location()
        ui_state = manager.UIState()  # type: ignore[attr-defined]
        ui_state.set_show_fps(show_fps)
        ui_state.set_hint_timeout(cfg.get_option("hint_timeout"))
        shared_state.set_ui_state(ui_state)
        shared_state.set_arch(arch)  # Normal
        logger.debug("Ui state in main is" + str(shared_state.ui_state()))
        console = UIConsole(
            display_device, None, shared_state, command_queues, cfg, Catalogs([])
        )
        console.write("Starting....")
        console.update()
        logger.info("Starting ....")

        # spawn gps service....
        console.write("   GPS")
        console.update()
        logger.info("   GPS")
        gps_process = Process(
            name="GPS",
            target=gps_monitor.gps_monitor,
            kwargs=(
                {"command_queue": gps_command_queue}
                if gps_monitor.__name__ == "PiFinder.gps_ubx"
                else {}
            ),
            args=(
                gps_queue,
                console_queue,
                gps_logqueue,
            ),
        )
        gps_process.start()
        console.set_shared_state(shared_state)

        # spawn keyboard service....
        console.write("   Keyboard")
        logger.info("   Keyboard")
        console.update()
        keypad_mode = (
            Value("b", False)
            if _detected_board_mode == A0_MODE and hasattr(keyboard, "KeyboardPi")
            else None
        )
        keyboard_process = Process(
            name="Keyboard",
            target=keyboard.run_keyboard,
            args=(keyboard_queue, shared_state, keyboard_logqueue),
            kwargs={"mode": keypad_mode} if keypad_mode is not None else {},
        )
        keyboard_process.start()
        if script_name:
            script_path = str(utils.pifinder_dir / "scripts" / f"{script_name}.pfs")
            p = Process(
                name="Script",
                target=keyboard_interface.KeyboardInterface.run_script,
                args=(script_path, keyboard_queue, keyboard_logqueue),
            )
            p.start()

        # Web server
        console.write("   Webserver")
        logger.info("   Webserver")
        console.update()

        server_process = Process(
            name="Webserver",
            target=server.run_server,
            args=(
                keyboard_queue,
                ui_queue,
                gps_queue,
                shared_state,
                server_logqueue,
                verbose,
                mountcontrol_queue,
                goto_guide_queue,
                camera_command_queue,  # For web camera exposure/gain control
            ),
        )
        server_process.start()

        console.write("   Camera")
        logger.info("   Camera")
        console.update()
        camera_image = manager.NewImage("RGB", (512, 512))  # type: ignore[attr-defined]
        image_process = Process(
            name="Camera",
            target=camera.get_images,
            args=(
                shared_state,
                camera_image,
                camera_command_queue,
                console_queue,
                camera_logqueue,
            ),
        )
        image_process.start()
        time.sleep(1)

        # IMU
        console.write("   IMU")
        logger.info("   IMU")
        console.update()
        imu_process = Process(
            name="IMU",
            target=imu.imu_monitor,
            args=(shared_state, console_queue, imu_logqueue, imu_command_queue),
        )
        imu_process.start()

        # Solver
        console.write("   Solver")
        logger.info("   Solver")
        console.update()
        solver_process = Process(
            name="Solver",
            target=solver.solver,
            args=(
                shared_state,
                solver_queue,
                camera_image,
                console_queue,
                solver_logqueue,
                alignment_command_queue,
                alignment_response_queue,
                camera_command_queue,  # For raw SQM capture
                verbose,
            ),
        )
        solver_process.start()

        # Integrator
        console.write("   Integrator")
        logger.info("   Integrator")
        console.update()
        integrator_process = Process(
            name="Integrator",
            target=integrator.integrator,
            args=(
                shared_state,
                solver_queue,
                console_queue,
                integrator_logqueque,
                verbose,
            ),
            kwargs={
                "command_queue": integrator_command_queue,
                "camera_command_queue": camera_command_queue,
            },
        )
        integrator_process.start()

        # Server
        console.write("  POS Server")
        logger.info("  POS Server")
        console.update()
        keypad_align_queue: Queue | None = (
            Queue() if _detected_board_mode == A0_MODE else None
        )
        posserver_process = Process(
            name="SkySafariServer",
            target=pos_server.run_server,
            args=(
                shared_state,
                ui_queue,
                posserver_logqueue,
                mountcontrol_queue,
                goto_guide_queue,
                alignment_command_queue,
                alignment_response_queue,
                console_queue,
                keypad_align_queue,
            ),
        )
        posserver_process.start()

        mountcontrol_enabled = cfg.get_option("mount_control", False)

        def start_mountcontrol_process():
            if not mountcontrol_enabled:
                return None
            console.write("   INDI Mount")
            logger.info("   INDI Mount")
            console.update()
            try:
                from PiFinder import mountcontrol_indi

                process = Process(
                    name="MountControl",
                    target=mountcontrol_indi.run,
                    args=(
                        mountcontrol_queue,
                        console_queue,
                        shared_state,
                        mountcontrol_logqueue,
                    ),
                    kwargs={
                        "imu_command_queue": imu_command_queue,
                        "indi_host": cfg.get_option(
                            "mount_control_indi_host", "localhost"
                        ),
                        "indi_port": int(
                            cfg.get_option("mount_control_indi_port", 7624)
                        ),
                    },
                )
                process.start()
                return process
            except Exception:
                logger.exception("Could not start INDI mount-control process")
                console.write("INDI mount failed")
                return None

        def start_goto_guide_process():
            if not mountcontrol_enabled:
                return None
            console.write("   INDI GoTo/Guide")
            logger.info("   INDI GoTo/Guide")
            console.update()
            try:
                from PiFinder import indi_goto_guide_service

                process = Process(
                    name="IndiGotoGuide",
                    target=indi_goto_guide_service.run,
                    args=(
                        goto_guide_queue,
                        mountcontrol_queue,
                        shared_state,
                        goto_guide_logqueue,
                        console_queue,
                    ),
                )
                process.start()
                return process
            except Exception:
                logger.exception("Could not start INDI GoTo/Guide service")
                console.write("INDI GoTo/Guide failed")
                return None

        mountcontrol_process = start_mountcontrol_process()
        goto_guide_process = start_goto_guide_process()
        from PiFinder.smooth_tracking_runtime import run_worker

        tracking_stop_event = Event()
        tracking_process = Process(
            name="SmoothTracking",
            target=run_worker,
            args=(shared_state, tracking_stop_event),
            daemon=True,
        )
        tracking_process.start()
        next_mountcontrol_health_check = time.monotonic() + 5.0
        next_goto_guide_health_check = time.monotonic() + 5.0

        start_bluetooth_keyboard_autoreconnect()

        # Initialize Catalogs
        console.write("   Catalogs")
        logger.info("   Catalogs")
        console.update()

        # Start profiling (uncomment to enable performance analysis)
        # profiler, startup_profile_start = start_profiling()

        # Initialize Catalogs (pass ui_queue for background loading completion signal)
        catalogs: Catalogs = CatalogBuilder().build(shared_state, ui_queue)

        # Establish the common catalog filter object
        _new_filter = CatalogFilter(shared_state=shared_state)
        _new_filter.load_from_config(cfg)
        catalogs.set_catalog_filter(_new_filter)
        console.write("   Menus")
        console.update()

        # Initialize menu manager
        menu_manager = MenuManager(
            display_device,
            camera_image,
            shared_state,
            command_queues,
            cfg,
            catalogs,
        )

        # Initialize power manager
        power_manager: BoardPowerManager | PowerManager
        board_power = _detected_board_mode == A0_MODE
        controls = None
        if board_power:
            from PiFinder.a0_controls import A0Controls

            controls = A0Controls(menu_manager, cfg, command_queues, keypad_align_queue)
            keyboard_mapping_manager.attach_controls(controls)
            power_manager = BoardPowerManager(
                cfg,
                shared_state,
                display_device,
                acquiring_gps=gps_monitor.__name__ == "PiFinder.gps_ubx",
            )
            menu_manager.adaptive_output = True
            shared_state.power_event("input")
            if "joystick_input" in locals():
                joystick_input.manager().power_state = shared_state
        else:
            power_manager = PowerManager(cfg, shared_state, display_device)

        seed_civil_time = gps_monitor.__name__ != "PiFinder.gps_fake"
        # Start main event loop
        console.write("   Event Loop")
        logger.info("   Event Loop")
        console.update()

        # Stop profiling (uncomment to analyze startup performance)
        # stop_profiling(profiler, startup_profile_start)

        # Pygame can only read keyboard events from the process that owns the
        # display window, and pynput/PyHotKey (keyboard_local) can't read the
        # keyboard under Wayland. So when a pygame display is active we capture
        # keys here in the main loop; the spawned keyboard process is the no-op
        # keyboard_none. See docs/adr/0004-pygame-keyboard-in-main-loop.md.
        pygame_events_enabled = display_hardware.startswith("pg_")
        if pygame_events_enabled:
            import pygame

            logger.info("Pygame event polling enabled for keyboard input")
            pygame_key_map, pygame_ctrl_key_map = _build_pygame_keymaps()

        log_time = True
        startup_gps_pending = True
        location_ready = time_ready = False
        next_keypad_status_poll = 0.0
        pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="UI-save")
        snapshots = SnapshotJobs(pool)
        if board_power:
            cfg.enable_deferred_saves(pool)
        _ui_running = True
        try:
            while not _terminate_requested:
                # Poll pygame keyboard events
                if pygame_events_enabled:
                    for event in pygame.event.get():
                        if event.type == pygame.KEYDOWN:
                            ctrl_held = event.mod & pygame.KMOD_CTRL
                            if ctrl_held and event.key in pygame_ctrl_key_map:
                                keyboard_queue.put(pygame_ctrl_key_map[event.key])
                            elif event.key in pygame_key_map:
                                mapped_key = pygame_key_map[event.key]
                                if isinstance(mapped_key, int) and 1 <= mapped_key <= 9:
                                    keyboard_queue.put(
                                        keyboard_base.number_press_key(mapped_key)
                                    )
                                else:
                                    keyboard_queue.put(mapped_key)
                        elif event.type == pygame.KEYUP:
                            mapped_key = pygame_key_map.get(event.key)
                            if isinstance(mapped_key, int) and 1 <= mapped_key <= 9:
                                keyboard_queue.put(
                                    keyboard_base.number_release_key(mapped_key)
                                )
                        elif event.type == pygame.QUIT:
                            logger.info("Pygame window closed, exiting...")
                            raise KeyboardInterrupt

                # Console
                try:
                    console_msg = console_queue.get(block=False)
                    if isinstance(console_msg, dict) and console_msg.get("type") in {
                        "operation_error",
                        "mount_ready",
                    }:
                        if console_msg.get("type") == "operation_error":
                            if board_power:
                                shared_state.power_event("alert")
                            console.write(
                                f"{console_msg['source']}: {console_msg['message']}"
                            )
                        if mount_error_gate.observe(console_msg):
                            menu_manager.show_error(console_msg)
                    elif (
                        isinstance(console_msg, tuple)
                        and len(console_msg) == 2
                        and console_msg[0] == "slew_rate_popup"
                    ):
                        rate = max(0, min(9, int(console_msg[1])))
                        menu_manager.message(
                            _("Speed: %(rate)s")
                            % {"rate": SLEW_RATE_POPUP_LABELS[rate]},
                            timeout=0.5,
                        )
                    elif console_msg.startswith("DEGRADED_OPS"):
                        menu_manager.message(_("Degraded\nCheck Status"), 5)
                    else:
                        console.write(console_msg)
                except queue.Empty:
                    # Frame-rate-limit the main loop; sleep_for_framerate also
                    # handles power-save by sleeping longer when asleep.
                    sleep_for_framerate(shared_state, ui=board_power)

                gps_time_monitor.poll()
                if seed_civil_time and gps_time_monitor.chrony_state == "stable":
                    gps_time_monitor.seed_civil_time(shared_state)
                    seed_civil_time = False

                # GPS
                try:
                    while True:  # Consume from gps_queue until empty
                        gps_msg, gps_content = gps_queue.get(block=False)
                        if gps_msg == "fix":
                            if isinstance(
                                power_manager, BoardPowerManager
                            ) and gps_content.get("lock"):
                                power_manager.gps_start_until = 0.0
                            location = shared_state.location()

                            if should_apply_location_fix(location, gps_content):
                                logger.debug(
                                    f"Updating GPS location: new content: {gps_content}, old content: {location}"
                                )
                                location.lat = gps_content["lat"]
                                location.lon = gps_content["lon"]
                                location.altitude = gps_content["altitude"]
                                location.source = gps_content["source"]
                                if "error_in_m" in gps_content:
                                    location.error_in_m = gps_content["error_in_m"]
                                if "lock" in gps_content:
                                    location.lock = gps_content["lock"]
                                if "lock_type" in gps_content:
                                    location.lock_type = gps_content["lock_type"]

                                # Update last_gps_lock timestamp when lock is set
                                if "lock" in gps_content and gps_content["lock"]:
                                    dt = shared_state.datetime()
                                    if dt is None:
                                        location.last_gps_lock = "--"
                                    else:
                                        location.last_gps_lock = dt.time().isoformat()[
                                            :8
                                        ]
                                    console.write(
                                        f"GPS: Location {location.lat} {location.lon} {location.altitude} {location.error_in_m}"
                                    )
                                    shared_state.set_location(location)
                                    sf_utils.set_location(
                                        location.lat,
                                        location.lon,
                                        location.altitude,
                                    )
                        if gps_msg in ("time", "time_force"):
                            gps_time_monitor.observe_time(
                                gps_content, shared_state.datetime()
                            )
                            gps_dt = gps_time_monitor.clock_datetime(gps_content)
                            if gps_dt is None:
                                continue
                            shared_state.set_datetime(
                                gps_dt, force=(gps_msg == "time_force")
                            )
                            if gps_msg == "time_force" and mountcontrol_enabled:
                                # A user-set manual time takes priority over
                                # the clock-trust gate: push it to the mount
                                # right away and drop the (now stale-framed)
                                # tracking target.
                                logger.info(
                                    "Manual time set; re-syncing mount "
                                    "site/time and clearing tracking target"
                                )
                                mountcontrol_queue.put({"type": "sync_location_time"})
                                goto_guide_queue.put({"type": "clear_tracking_target"})
                            if log_time:
                                logger.info("GPS Time (logged only once): %s", gps_dt)
                                log_time = False
                        if gps_msg == "time_sample":
                            gps_time_monitor.observe_time(
                                gps_content, shared_state.datetime()
                            )
                        if gps_msg == "reset":
                            location.reset()
                            shared_state.set_location(location)
                        if gps_msg == "reset_datetime":
                            shared_state.reset_datetime()
                            gps_time_monitor.note_reset()
                        if gps_msg == "satellites":
                            # logger.debug("Main: GPS nr sats seen: %s", gps_content)
                            shared_state.set_sats(gps_content)
                        if gps_msg == "version_status":
                            menu_manager.message(gps_content, 5)
                        if gps_msg == "comms":
                            # Stamp receipt in the UI process; GPS time changes
                            # must not make the elapsed time jump or go negative.
                            shared_state.set_gps_comms((gps_content, time.monotonic()))
                except queue.Empty:
                    pass

                # Apply fixes queued during boot before choosing the first screen.
                # Once the user leaves GPS Status, never force it open again.
                if startup_gps_pending:
                    startup_gps_pending = False
                    if gps_process.is_alive():
                        show_startup_gps_status(menu_manager, gps_monitor.__name__)

                if _detected_board_mode == A0_MODE and keypad_led is not None:
                    now = time.monotonic()
                    # Keep blink transitions frequent without polling IPC at the UI rate.
                    if now >= next_keypad_status_poll:
                        location_ready, time_ready = keypad_location_time_status(
                            shared_state
                        )
                        next_keypad_status_poll = now + 1.0
                    update_keypad_status(location_ready, time_ready, now)
                    if (
                        controls is not None
                        and keypad_led is not None
                        and now >= controls.next_led
                    ):
                        controls.next_led = now + 0.1
                        try:
                            states = controls.function_led_states(
                                keyboard_mapping_manager.bindings
                            )
                            keypad_led.update_indicators(states, now)
                        except Exception:
                            logger.exception("Keypad indicators failed; disabling LEDs")
                            close_keypad_led()

                # ui queue
                try:
                    ui_command = ui_queue.get(block=False)
                except queue.Empty:
                    ui_command = None
                if (
                    controls is not None
                    and isinstance(ui_command, tuple)
                    and ui_command[0] == "keypad_align"
                ):
                    controls.alignment_result(*ui_command[1:])
                elif ui_command == "set_brightness":
                    screen_brightness = cfg.get_option("display_brightness")
                    set_brightness(screen_brightness, cfg)
                elif ui_command == "push_object":
                    menu_manager.jump_to_label("recent")
                elif ui_command == "reload_config":
                    previous_scope = cfg.alignment_scope()
                    previous_pixel = cfg.active_target_pixel()
                    cfg.load_config()
                    gps_time_monitor.update_config(cfg)
                    if (
                        previous_scope != cfg.alignment_scope()
                        or previous_pixel != cfg.active_target_pixel()
                    ):
                        shared_state.set_target_pixel(cfg.active_target_pixel())
                elif ui_command == "clear_goto_method_override":
                    # This is intentionally session-only; the Web INDI form
                    # already saved its persistent GoTo Type separately.
                    cfg.set_option("session.indi_goto_method", None)
                elif ui_command == "catalogs_fully_loaded":
                    logger.info(
                        "All catalogs loaded - WDS and extended catalogs available"
                    )
                    # Mark the filter dirty so downstream consumers that cache
                    # off dirty_time (e.g. the chart's nearby-DSO spatial index)
                    # rebuild to include the newly available objects.
                    if catalogs.catalog_filter is not None:
                        catalogs.catalog_filter.mark_dirty()
                    menu_manager.message(_("Catalogs\nFully Loaded"), 2)
                elif ui_command == "manual_sleep" and isinstance(
                    power_manager, BoardPowerManager
                ):
                    power_manager.request_sleep()

                # Keyboard
                keycode = None
                try:
                    keycode = keyboard_queue.get(block=False)
                except queue.Empty:
                    pass

                if menu_manager.error_dialog is not None:
                    power_manager.register_activity()
                    keyboard_mapping_manager.suspend_for_error()
                else:
                    keyboard_mapping_manager.tick()
                # Dismiss before dispatch: a new action may open its own popup.
                # The trailing release of a Square chord carries no command.
                if keycode is not None and (
                    not isinstance(keycode, dict) or keycode.get("pressed")
                ):
                    menu_manager.dismiss_overlay()
                keyboard_activity, keycode = route_keypad_input(
                    keycode, keyboard_mapping_manager, power_manager, menu_manager
                )

                # Register activity here will return True if the power
                # state changes.  If so, we DO NOT process this keystroke
                if keyboard_activity and power_manager.register_activity() is False:
                    # ignore keystroke if we have been asleep
                    if keycode is None:
                        pass
                    elif keyboard_base.is_number_press_key(keycode):
                        menu_manager.key_number_press(
                            keyboard_base.number_from_press_keycode(keycode)
                        )

                    elif keyboard_base.is_number_release_key(keycode):
                        menu_manager.key_number_release(
                            keyboard_base.number_from_release_keycode(keycode)
                        )

                    elif keyboard_base.is_text_press_key(keycode):
                        menu_manager.key_text_press(
                            keyboard_base.text_from_press_keycode(keycode)
                        )

                    elif keyboard_base.is_text_release_key(keycode):
                        menu_manager.key_text_release(
                            keyboard_base.text_from_release_keycode(keycode)
                        )

                    elif keyboard_base.is_text_key(keycode):
                        menu_manager.key_text(keyboard_base.text_from_keycode(keycode))

                    elif keycode > 99:
                        # Long left is return to top
                        if keycode == keyboard_base.LNG_LEFT:
                            menu_manager.key_long_left()

                        # Long right is return to last observed object
                        if keycode == keyboard_base.LNG_RIGHT:
                            menu_manager.key_long_right()

                        # Long square is marking menu
                        if keycode == keyboard_base.LNG_SQUARE:
                            menu_manager.key_long_square()

                        # Special codes....
                        if (
                            keycode == keyboard_base.ALT_PLUS
                            or keycode == keyboard_base.ALT_MINUS
                        ):
                            screen_brightness = adjust_screen_brightness(
                                screen_brightness,
                                increase=keycode == keyboard_base.ALT_PLUS,
                                cfg=cfg,
                                menu=menu_manager,
                            )
                            console.write("Brightness: " + str(screen_brightness))
                            logger.info("Brightness: %s", screen_brightness)

                        if keycode == keyboard_base.ALT_0:
                            snapshots.request(menu_manager, screen_only=True)
                        elif keycode in (
                            keyboard_base.ALT_LEFT,
                            keyboard_base.ALT_RIGHT,
                        ):
                            snapshots.request(
                                menu_manager, debug=keycode == keyboard_base.ALT_RIGHT
                            )

                    else:
                        if keycode < 10:
                            menu_manager.key_number(keycode)

                        elif keycode == keyboard_base.PLUS:
                            menu_manager.key_plus()

                        elif keycode == keyboard_base.MINUS:
                            menu_manager.key_minus()

                        elif keycode == keyboard_base.SQUARE:
                            menu_manager.key_square()

                        elif keycode == keyboard_base.GOTO:
                            menu_manager.key_goto()

                        elif keycode == keyboard_base.ALIGN:
                            menu_manager.key_align()

                        elif keycode == keyboard_base.LEFT:
                            menu_manager.key_left()

                        elif keycode == keyboard_base.UP:
                            menu_manager.key_up()

                        elif keycode == keyboard_base.DOWN:
                            menu_manager.key_down()

                        elif keycode == keyboard_base.RIGHT:
                            menu_manager.key_right()

                if controls is not None and keypad_mode is not None:
                    # Follow the decoder even on wake-up or with queued M events.
                    update_keypad_mode(controls.sync_numeric_mode(keypad_mode))

                if not cfg.poll_saves():
                    menu_manager.message(_("Save failed"), 2)
                snapshots.poll(menu_manager, camera_image, shared_state, ui_state)
                if isinstance(power_manager, BoardPowerManager):
                    power_manager.update(menu_manager)
                menu_manager.update()
                if isinstance(power_manager, PowerManager):
                    power_manager.update()

                if (
                    mountcontrol_enabled
                    and time.monotonic() >= next_mountcontrol_health_check
                ):
                    next_mountcontrol_health_check = time.monotonic() + 5.0
                    if mountcontrol_process is None:
                        logger.warning(
                            "INDI mount-control process is not running; restarting"
                        )
                        show_mount_process_error(
                            {
                                "source": "INDI Mount",
                                "code": "process_exited",
                                "message": _(
                                    "Mount control stopped. Restarting service."
                                ),
                            }
                        )
                        mountcontrol_process = start_mountcontrol_process()
                    elif not mountcontrol_process.is_alive():
                        exitcode = mountcontrol_process.exitcode
                        logger.warning(
                            "INDI mount-control process exited with code %s; "
                            "restarting",
                            exitcode,
                        )
                        mountcontrol_process.join(timeout=0)
                        show_mount_process_error(
                            {
                                "source": "INDI Mount",
                                "code": "process_exited",
                                "message": _(
                                    "Mount control stopped. Restarting service."
                                ),
                            }
                        )
                        mountcontrol_process = start_mountcontrol_process()

                if (
                    mountcontrol_enabled
                    and time.monotonic() >= next_goto_guide_health_check
                ):
                    next_goto_guide_health_check = time.monotonic() + 5.0
                    if goto_guide_process is None:
                        logger.warning(
                            "INDI GoTo/Guide service is not running; restarting"
                        )
                        show_mount_process_error(
                            {
                                "source": "GoTo / Guide",
                                "code": "process_exited",
                                "message": _("GoTo/Guide stopped. Restarting service."),
                            }
                        )
                        goto_guide_process = start_goto_guide_process()
                    elif not goto_guide_process.is_alive():
                        exitcode = goto_guide_process.exitcode
                        logger.warning(
                            "INDI GoTo/Guide service exited with code %s; restarting",
                            exitcode,
                        )
                        goto_guide_process.join(timeout=0)
                        show_mount_process_error(
                            {
                                "source": "GoTo / Guide",
                                "code": "process_exited",
                                "message": _("GoTo/Guide stopped. Restarting service."),
                            }
                        )
                        goto_guide_process = start_goto_guide_process()

        except KeyboardInterrupt:
            cfg.flush_saves()
            close_keypad_led()
            logger.info("KeyboardInterrupt received: shutting down.")
            tracking_stop_event.set()
            tracking_process.join(timeout=2)
            if tracking_process.is_alive():
                tracking_process.terminate()
                tracking_process.join(timeout=1)
            logger.info("SHUTDOWN")
            try:
                logger.debug("\tClearing console queue...")
                while True:
                    console_queue.get(block=False)
            except queue.Empty:
                pass

            logger.info("\tKeyboard...")
            try:
                while True:
                    keyboard_queue.get(block=False)
            except queue.Empty:
                keyboard_process.join()

            logger.info("\tServer...")
            server_process.join()

            logger.info("\tPos Server...")
            posserver_process.join()

            if goto_guide_process is not None:
                logger.info("\tINDI GoTo/Guide...")
                goto_guide_queue.put({"type": "shutdown"})
                goto_guide_process.join(timeout=3)
                if goto_guide_process.is_alive():
                    goto_guide_process.terminate()
                    goto_guide_process.join()

            if mountcontrol_process is not None:
                logger.info("\tINDI Mount...")
                mountcontrol_queue.put({"type": "shutdown"})
                mountcontrol_process.join(timeout=3)
                if mountcontrol_process.is_alive():
                    mountcontrol_process.terminate()
                    mountcontrol_process.join()

            logger.info("\tGPS...")
            gps_process.terminate()

            logger.info("\tImaging...")
            image_process.join()

            logger.info("\tIMU...")
            imu_process.join()

            logger.info("\tIntegrator...")
            integrator_process.join()

            logger.info("\tSolver...")
            solver_process.join()

            log_helper.join()
            exit()
        finally:
            _ui_running = False
            try:
                cfg.flush_saves()
            except Exception:
                logger.exception("Unable to flush UI settings before shutdown")
            finally:
                pool.shutdown(wait=True)
                if _terminate_requested:
                    close_local_hardware()
                    signal.signal(signal.SIGTERM, signal.SIG_DFL)
                    os.kill(os.getpid(), signal.SIGTERM)


if __name__ == "__main__":
    import sys

    # Ensure the active log config symlink exists, defaulting to logconf_default.json
    _logconf_link = Path("pifinder_logconf.json")
    if not _logconf_link.exists():
        _logconf_link.symlink_to("logconf_default.json")

    debug_no_file_logs = "--debug-no-file-logs" in sys.argv
    if debug_no_file_logs:
        os.environ["MFNAVIS_DEBUG_NO_FILE_LOGS"] = "1"

    print("Bootstrap logging configuration ...")
    logging.basicConfig(format="%(asctime)s BASIC %(name)s: %(levelname)s %(message)s")
    rlogger = logging.getLogger()
    rlogger.setLevel(logging.DEBUG if debug_no_file_logs else logging.INFO)

    if debug_no_file_logs:
        log_helper = MultiprocLogging(Path("pifinder_logconf.json"), console_only=True)
        MultiprocLogging.configurer(log_helper.get_queue())
    else:
        # Logs live on tmpfs (utils.log_dir); use the web Logs page "Save to
        # SD" action to persist a session worth keeping.
        utils.create_path(utils.log_dir)
        log_path = utils.log_dir / "mfnavis.log"
        try:
            log_helper = MultiprocLogging(
                Path("pifinder_logconf.json"),
                log_path,
            )
            MultiprocLogging.configurer(log_helper.get_queue())
        except FileNotFoundError:
            rlogger.warning(
                "Cannot find log configuration file, proceeding with basic configuration."
            )
            rlogger.warning("Logs will not be stored on disk, unless you use --log")
            logging.getLogger("PIL.PngImagePlugin").setLevel(logging.WARNING)
            logging.getLogger("tetra3.Tetra3").setLevel(logging.WARNING)
            logging.getLogger("picamera2.picamera2").setLevel(logging.WARNING)

    rlogger.info("Starting MFNavis ...")
    parser = argparse.ArgumentParser(description="eFinder")
    parser.add_argument(
        "-fh",
        "--fakehardware",
        help="Use fake hardware for imu, gps",
        default=False,
        action="store_true",
        required=False,
    )
    parser.add_argument(
        "-c",
        "--camera",
        help="Specify which camera to use: pi, asi, debug or none",
        default=None,
        required=False,
    )
    parser.add_argument(
        "-g",
        "--gps",
        help="Specify which GPS to use: pi, fake",
        default="pi",
        required=False,
    )
    parser.add_argument(
        "-k",
        "--keyboard",
        help="Specify which keyboard to use: pi, local or server",
        default="pi",
        required=False,
    )
    parser.add_argument(
        "--script",
        help="Specify a testing script to run",
        default=None,
        required=False,
    )

    parser.add_argument(
        "-f",
        "--fps",
        help="Display FPS in title bar",
        default=False,
        action="store_true",
        required=False,
    )

    parser.add_argument(
        "--display",
        help="Display Hardware to use",
        default=None,
        required=False,
    )

    parser.add_argument(
        "-n",
        "--notmp",
        help="Don't use the /dev/shm temporary directory.\
                (usefull if not on pi)",
        default=False,
        action="store_true",
        required=False,
    )
    parser.add_argument(
        "-x", "--verbose", help="Set logging to debug mode", action="store_true"
    )
    parser.add_argument("-l", "--log", help="Log to file", action="store_true")
    parser.add_argument(
        "--debug-no-file-logs",
        help="Debug: log everything at DEBUG level to console only, bypassing log configuration and file output",
        action="store_true",
    )
    parser.add_argument(
        "--lang",
        help="Force user interface language (iso2 code). Changes configuration",
        type=str,
    )
    parser.add_argument(
        "--profile-startup",
        help="Profile startup performance (catalog/menu loading)",
        default=False,
        action="store_true",
        required=False,
    )
    args = parser.parse_args()
    # add the handlers to the logger
    if args.verbose:
        rlogger.setLevel(logging.DEBUG)

    # Take the lock before GPIO/FRAM access, including before Config is loaded.
    if not utils.acquire_single_instance_lock():
        sys.exit(0)
    _startup_lock_acquired = True

    import atexit
    import signal

    owner_pid = os.getpid()

    def terminate_with_hardware_off(signum, frame):
        global _terminate_requested
        if os.getpid() == owner_pid:
            if _ui_running:
                # Drain writes outside the signal handler, never under an
                # interrupted config lock or executor submission.
                _terminate_requested = True
                return
            close_local_hardware()
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    signal.signal(signal.SIGTERM, terminate_with_hardware_off)
    atexit.register(close_keypad_led)
    if not args.fakehardware:
        prepare_hardware_settings()

    import importlib

    if args.fakehardware:
        hardware_platform = "Fake"
        display_hardware = "pg_128"
        imu = importlib.import_module("PiFinder.imu_fake")
        integrator = importlib.import_module("PiFinder.integrator")
        gps_monitor = importlib.import_module("PiFinder.gps_fake")
    else:
        hardware_platform = "Pi"
        from PiFinder import hardware_detect

        display_hardware = hardware_detect.default_display_hardware(
            _detected_board_mode
        )
        rlogger.info("using %s display", display_hardware)

        cfg = config.Config()
        _save_detected_board_mode(cfg)
        cfg.ensure_source_version()
        imu = importlib.import_module("PiFinder.imu_pi")
        integrator = importlib.import_module("PiFinder.integrator")

        # verify and sync GPSD serial device and baud rate
        try:
            from PiFinder import sys_utils

            baud_rate = cfg.get_option("gps_baud_rate", 9600)
            gps_port = cfg.get_option("gps_port", sys_utils.DEFAULT_GPSD_DEVICE)
            if sys_utils.check_and_sync_gpsd_config(baud_rate, gps_port):
                logger.info(
                    f"GPSD configuration updated to {gps_port} @ {baud_rate} baud"
                )
        except Exception as e:
            logger.warning(f"Could not check/sync GPSD configuration: {e}")

        gps_type = cfg.get_option("gps_type")
        if args.gps == "fake":
            gps_monitor = importlib.import_module("PiFinder.gps_fake")
        elif gps_type == "ublox":
            gps_monitor = importlib.import_module("PiFinder.gps_ubx")
        else:
            gps_monitor = importlib.import_module("PiFinder.gps_gpsd")

    if args.display is not None:
        display_hardware = args.display.lower()

    camera_type = args.camera.lower() if args.camera is not None else None
    if camera_type is None:
        camera_type = "debug" if args.fakehardware else "pi"

    if camera_type == "pi":
        rlogger.info("using pi camera")
        from PiFinder import camera_pi as camera
    elif camera_type == "debug":
        rlogger.info("using debug camera")
        from PiFinder import camera_debug as camera  # type: ignore[no-redef]
    elif camera_type == "asi":
        rlogger.info("using asi camera")
    else:
        rlogger.warn("not using camera")
        from PiFinder import camera_none as camera  # type: ignore[no-redef]

    if args.keyboard.lower() == "pi":
        from PiFinder import keyboard_pi as keyboard

        rlogger.info("using pi keyboard hat")
    elif args.keyboard.lower() == "local":
        if display_hardware.startswith("pg_"):
            from PiFinder import keyboard_none as keyboard  # type: ignore[no-redef]

            rlogger.info("using pygame keyboard (main loop captures keys)")
        else:
            from PiFinder import keyboard_local as keyboard  # type: ignore[no-redef]

            rlogger.info("using local keyboard")
    elif args.keyboard.lower() == "none":
        from PiFinder import keyboard_none as keyboard  # type: ignore[no-redef]

        rlogger.warning("using no keyboard")

    if args.lang:
        if args.lang.lower() not in ["en", "de", "fr", "es", "ko", "zh"]:
            raise Exception(f"Unknown language '{args.lang}' passed via command line.")
        else:
            config.Config().set_option("language", args.lang)

    try:
        main(log_helper, args.script, args.fps, args.verbose, args.profile_startup)
    except Exception:
        close_local_hardware()
        rlogger.exception("Exception in main(). Aborting program.")
        os._exit(1)
