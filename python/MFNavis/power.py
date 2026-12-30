"""A0 power policy. All times are monotonic, all decisions live in the manager."""

from __future__ import annotations

import logging

logger = logging.getLogger("power")
SLEEP = {"Off": 0, "10s": 10, "20s": 20, "30s": 30, "1m": 60, "2m": 120}
BLANK = {"Off": 0, "30s": 30, "1m": 60, "5m": 300, "10m": 600, "30m": 1800}


def notify(shared, source, value=True):
    """Power notifications must never interrupt a mount command or socket cleanup."""
    handler = getattr(shared, "power_event", None)
    if callable(handler):
        try:
            handler(source, value)
        except Exception:
            logger.exception("Power notification failed: %s", source)


def guide_mode(status):
    """Classify a guide snapshot, keeping arrival, pulses and re-slews distinct."""
    phase = status.get("phase")
    mount = status.get("mount_status") or {}
    if status.get("tracking_guide_state") in {"recovering_goto", "recovering_manual"}:
        return "slew"
    if phase in ("native_goto", "native_pending", "pifinder_pulse_align"):
        return "slew"
    if phase == "pifinder_goto_blocked":
        return "slew" if status.get("initial_pending") else ""
    if phase in ("pifinder_goto", "arrived_waiting_solve"):
        waiting = (
            phase == "arrived_waiting_solve"
            or (status.get("goto_timing") or {}).get("stage") == "waiting_solve"
        )
        if (
            waiting
            and mount.get("mount_motion_active") is False
            and mount.get("available")
        ):
            return "waiting"
        return "slew"
    if phase == "indi_mount_goto":
        # The passthrough service does not transition to complete. Actual motion
        # comes from the mount worker, including its final settle interval.
        return ""
    if phase in ("error", "limit_exceeded", "stopped"):
        return ""
    if phase in ("manual_retarget", "native_tracking", "waiting_solve_resume") or (
        status.get("resume_pending")
        or status.get("user_arrival_pending")
        or status.get("tracking_target_ra") is not None
    ):
        return "tracking"
    return ""


class PowerPolicy:
    """Called under the shared-state lock. Keep display and observation independent."""

    def __init__(self, now):
        self.last_input = self.changed = now
        self.last_remote = float("-inf")
        self.remote = set()
        self.guide = ""
        self.motion = ""
        self.jobs = set()
        self.screen = "on"
        self.idle = False
        self.epoch = 0
        self.stream = "starting"
        self.last_frame = None
        self.timeout = 60
        self.blank = None
        self.dim_since = None
        self.moving_since = None
        self.reasons = ()
        self.failure = ""
        self.last_event = "startup"
        self.manual_sleep = False
        self.gps_page = False

    def event(self, source, value, now):
        if source == "imu_motion":
            # Only wake the GPS display. Never turn this into a camera job
            # or a usable pointing estimate while fusion is calibrating.
            if self.gps_page and not (self.guide or self.motion):
                self.last_input = now
                self.manual_sleep = False
                self.last_event = source
            return
        if source == "sleep":
            if self.guide != "slew" and self.motion not in ("manual", "slew"):
                self.manual_sleep = True
                self.last_event = source
            return
        if source in ("input", "stop", "alert", "goto") or (
            source == "stream" and value == "failed"
        ):
            self.manual_sleep = False
        if source == "remote":
            self.last_remote = now
        elif source == "connect":
            self.remote.add(value)
        elif source == "disconnect":
            self.remote.discard(value)
            self.last_remote = now
        elif source in ("guide", "motion"):
            old = getattr(self, source)
            if old == value:
                return
            setattr(self, source, value)
            if (
                value in ("slew", "manual")
                or old in ("slew", "manual", "waiting")
                or (not value and not (source == "motion" and self.guide == "tracking"))
            ):
                self.manual_sleep = False
                self.last_input = now
        elif source in ("input", "stop", "alert", "goto"):
            self.last_input = now
            if source == "goto":
                self.guide = "slew"
            elif source == "stop":
                self.guide = ""
        elif source == "stream":
            if value == "failed" and not self.failure:
                self.last_input = now
                self.failure = "camera"
            elif value == "running":
                self.failure = ""
            self.stream = value
            return
        elif value:
            self.jobs.add(source)
        else:
            self.jobs.discard(source)
            return
        self.last_event = source
        # The capture process reads idle between UI ticks. Display activity
        # (including a mount warning) must not briefly restart the sensor.
        if self.gps_page and source in ("remote", "input", "alert"):
            return
        if self.idle:
            self.idle = False
            self.changed = now

    def evaluate(
        self,
        now,
        sleep,
        blank,
        *,
        local=False,
        moving=False,
        jobs=(),
        gps_lock_boost=False,
        gps_page=False,
    ):
        if self.gps_page and not gps_page:
            self.manual_sleep = False
            self.last_input = now
        self.gps_page = gps_page
        timeout, off = SLEEP.get(sleep, 60), BLANK.get(blank, 0)
        if self.blank is not None and (timeout, off) != (self.timeout, self.blank):
            self.last_input = now
        self.timeout, self.blank = timeout, off
        bright = local or self.guide == "slew" or self.motion in ("manual", "slew")
        if moving and not (self.guide or self.motion):
            if self.moving_since is None:
                self.moving_since = now
            if now - self.moving_since >= 0.12:
                if self.screen != "on":
                    self.last_event = "imu_motion"
                bright = True
        else:
            self.moving_since = None
        if bright:
            self.manual_sleep = False
            self.last_input = now
        reasons = self.jobs.union(jobs)
        if self.guide:
            reasons.add(self.guide)
        if self.motion:
            reasons.add(self.motion)
        if local:
            reasons.add("local")
        if self.remote or (not gps_page and now - self.last_remote < timeout):
            reasons.add("remote")
        # On GPS Status motion wakes the display but not the camera.
        # Camera jobs, mount motion, guiding and LX200 still take priority.
        quiet = (gps_page or (gps_lock_boost and not moving)) and not self.failure
        if not self.manual_sleep and not quiet:
            if not timeout:
                reasons.add("disabled")
            elif now - self.last_input < timeout:
                reasons.add("activity")
        idle = not reasons
        screen = (
            "dim"
            if self.manual_sleep or (timeout and now - self.last_input >= timeout)
            else "on"
        )
        # Count actual time spent dimmed. A late tick must not skip stage one.
        # Background observation and display timers are independent.
        if screen == "on":
            self.dim_since = None
        elif self.dim_since is None:
            self.dim_since = now
        elif off and now - self.dim_since >= off:
            screen = "off"
        if self.screen != screen or self.idle != idle:
            self.changed = now
        if idle and not self.idle:
            self.epoch += 1
        self.idle = idle
        self.screen = screen
        self.reasons = tuple(sorted(reasons))
        return self.snapshot(now)

    def snapshot(self, now):
        return dict(
            screen=self.screen,
            guide=self.guide,
            motion=self.motion,
            screen_off_remaining_s=None
            if self.dim_since is None or not self.blank
            else max(0.0, round(self.blank - (now - self.dim_since), 2)),
            idle=self.idle,
            gps_page=self.gps_page,
            epoch=self.epoch,
            camera=self.stream,
            reasons=self.reasons,
            event=self.last_event,
            connections=len(self.remote),
            changed_s=round(now - self.changed, 2),
            frame_age_s=None
            if self.last_frame is None
            else round(now - self.last_frame, 2),
            failure=self.failure,
        )


class WakeKeys:
    """Suppress one entire physical gesture before a binding can enqueue movement."""

    def __init__(self):
        self.consumed = set()
        self.down = set()

    def suppress(self, key, asleep, *, zero_is_stop=False):
        from PiFinder.keyboard_interface import KeyboardInterface as K

        event = key if isinstance(key, dict) else {}
        code = event.get("keycode", 0) if event else key
        identity = event.get("key_id")
        pressed = event.get("pressed", True)
        if isinstance(code, int) and identity is None:
            if K.is_number_press_key(code):
                identity = ("n", K.number_from_press_keycode(code))
            elif K.is_number_release_key(code):
                identity, pressed = ("n", K.number_from_release_keycode(code)), False
            elif K.is_text_press_key(code):
                identity = ("t", K.text_from_press_keycode(code))
            elif K.is_text_release_key(code):
                identity, pressed = ("t", K.text_from_release_keycode(code)), False
        if not pressed:
            self.down.discard(identity)
            if identity in self.consumed:
                self.consumed.discard(identity)
                return True
            return False
        if identity in self.consumed:
            return True
        if not asleep or (zero_is_stop and code == K.number_press_key(0)):
            if identity is not None:
                self.down.add(identity)
            return False
        if identity is not None:
            self.consumed.add(identity)
        return True
