#!/usr/bin/python
# -*- coding:utf-8 -*-
"""INDI GoTo/Guide orchestration service.

This service is intentionally separate from ``mountcontrol_indi``.  The mount
control process remains the low-level INDI command executor, while this process
owns the higher-level GoTo/Guide policy and state machine.

Responsibilities:

- ``indi_goto_method = off``: reject GoTo requests (Stop/Abort still works).
- ``indi_goto_method = indi_mount``: forward accepted GoTo/abort requests
  straight to the mount-control executor. The mount only ever moves on
  user-issued commands and its own tracking: the tracking guide (pulses,
  disturbance recovery, auto sync) is entirely inactive in this mode (B4,
  docs/mf_report/mf_field_test_20260724_analysis_ko.md).
- ``indi_goto_method = mfnavis``: sync the mount to the current
  ``PointingCoordinateService`` coordinate, GoTo the target, and repeat sync +
  GoTo (bounded by ``indi_pifinder_goto_max_gotos``) until within the near
  threshold, then pulse-guide to the final accuracy and do a final sync.
- A solve outage keeps native mount GoTo/tracking active. Initial unsolved
  GoTo uses a fresh IMU anchor; recovery requires a new post-settle camera
  solve and restarts the normal GoTo/fine-alignment sequence. This lifecycle
  remains active with Tracking Guide off.
- Tracking Guide (mfnavis mode only): when enabled, hold a target with
  pulse-guide correction, and recover from an external disturbance by settling
  first, then either pulse-guiding (small error) or sync + GoTo re-acquisition
  (large error, gated by ``indi_tracking_guide_goto_recovery_enabled``).

All mount motion is issued as small primitive commands on the mount-control
queue; Stop/Abort takes priority in every phase.
"""

from __future__ import annotations

import json
import logging
import math
import os
import queue
import time
import uuid
from multiprocessing import Queue
from typing import Any, Optional

from PiFinder import config, utils
from PiFinder.calc_utils import sf_utils, pointing_axis_errors
from PiFinder.goto_manual_approach import manual_approach_pulse_entry
from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.operation_errors import ErrorNotifier


logger = logging.getLogger("IndiGotoGuideService")

STATUS_FILE = utils.runtime_dir / "indi_goto_guide_status.json"
MOUNT_STATUS_FILE = utils.runtime_dir / "mount_control_status.json"
POINTING_STATUS_FILE = utils.runtime_dir / "pointing_coordinate_status.json"

HEARTBEAT_SECONDS = 1.0
ACTIVE_GOTO_POLL_SECONDS = 0.2
BODY_REFRESH_SECONDS = 5.0
# Status-file writes go to the tmpfs runtime dir; the web UI polls it ~every 1s,
# so match that cadence independently of the faster active GoTo polling.
# Cheap on tmpfs -- no SD wear.
STATUS_WRITE_SECONDS = 1.0
# How fast a config change (LCD/Web setting) reaches this service. The service
# does not handle an explicit reload command, so this auto-reload is the only
# path. load_config only READS config.json (no write), so a shorter cadence
# costs a cheap re-parse, not SD wear. Lowered 5.0 -> 2.0 for snappier settings.
CONFIG_RELOAD_SECONDS = 2.0
POINTING_STATUS_MAX_AGE_SECONDS = 5.0
# Legacy/unverified status needs this continuous no-motion window. A verified
# executor stop has already passed its own adaptive stability check and reuses that
# timestamp without another window. The minimum wait since dispatch still
# protects command pickup. Shared by acquisition and tracking recovery.
MFNAVIS_FINAL_GOTO_SETTLE_SECONDS = 1.0
# Compatibility constant: solve loss no longer escalates to a native GoTo
# after this interval. Accepted acquisitions retain native tracking and wait.
MFNAVIS_SOLVE_OUTAGE_GRACE_SECONDS = 3.0
# Fallback cap on sync + GoTo iterations when indi_pifinder_goto_max_gotos is
# missing from config.
MFNAVIS_DEFAULT_MAX_GOTOS = 10
# Log slow progress, but retain the target and continue with fresh solves.
MFNAVIS_MIN_ERROR_IMPROVEMENT_ARCMIN = 1.0
MFNAVIS_CORRECTION_RETRY_SECONDS = 10.0
# A 1x sidereal, 2.5 s capped guide pulse moves at most about 0.625 arcmin per
# axis.  With a 3 s fresh-solve cadence and the 90 s pulse-align timeout, an
# initial error above 15 arcmin cannot reliably reach the 6 arcmin target.
# Keep larger errors in the sync+GoTo loop instead of handing an impossible
# correction to the fine pulse stage.
MFNAVIS_PULSE_ALIGN_MAX_ERROR_ARCMIN = 15.0
# Enter fine alignment close to the requested accuracy. At 1x sidereal,
# closing 15' to 1' needs at least 56 seconds of pulses before solve latency;
# closing 3' to 1' needs about 8 seconds. Keep the wider capacity above for
# mounts whose small GoTos stop improving, and for an already active pulse loop.
MFNAVIS_PULSE_ENTRY_ACCURACY_MULTIPLE = 3.0
# Retry the GoTo stage after this long with usable solves but no correction
# activity (mount-control pulses every 3 s off a fresh solve).
MFNAVIS_PULSE_ALIGN_TIMEOUT_SECONDS = 90.0
MFNAVIS_PULSE_PROGRESS_WINDOW_SECONDS = 12.0
# A manual step requests 60% of the larger axis. If two consecutive
# post-motion plates each take over a solve window and close less than
# a quarter of the residual, allow one verified two-axis correction.
SLOW_APPROACH_MIN_ARCMIN = 6.0
SLOW_APPROACH_MIN_PROGRESS = 0.25
# Initial solve-anchor deadline and periodic post-stop solve-wait warning.
# Post-motion recovery retains the target rather than expiring after this
# interval. Neither expiry nor a warning authorizes an estimated sync anchor.
MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS = 12.0
# Leave time within the initial deadline to re-read the IMU if the camera
# cannot confirm its first field before the provisional heading is needed.
PROVISIONAL_HEADING_WAIT_SECONDS = 9.0
RECENT_SOLVE_REQUIRED = "MFNavis GoTo requires a recent plate solve"
# Status-file freshness does not bound the age of the underlying exposure.
MFNAVIS_SOLVE_ANCHOR_MAX_AGE_SECONDS = 12.0
TRACKING_GUIDE_MAX_RECOVERY_GOTOS = 5
TRACKING_GUIDE_MAX_NEAR_RECOVERIES = 3
# Legacy configuration compatibility only. The executor's live mount limits
# now govern movement; this value no longer abandons a tracking target.
TRACKING_TARGET_MIN_ALT_DEFAULT_DEG = 10.0
# Target altitude changes at sidereal rate, so a cached value stays valid for
# a while; recompute this often (or immediately when the target changes).
TRACKING_TARGET_ALT_CACHE_SECONDS = 10.0
# The BNO055 "moving" flag is far more sensitive than the coordinate-motion
# threshold (quaternion-delta hysteresis around 0.0003) and can stay set for
# tens of seconds of micro-sway after the scope is released. Without a bound it
# resets the settle window every tick and delays recovery indefinitely. Once
# the fused coordinate has been still for this many settle windows, the IMU
# flag alone no longer holds off recovery (2x the 1 s settle default = 2 s cap).
TRACKING_IMU_QUIET_OVERRIDE_MULTIPLE = 2.0


class IndiGotoGuideService:
    """State-machine host for future INDI GoTo/Guide behavior."""

    def __init__(
        self,
        service_queue: Queue,
        mountcontrol_queue: Optional[Queue],
        shared_state: Any,
        alert_queue: Optional[Queue] = None,
    ):
        self.service_queue = service_queue
        self.mountcontrol_queue = mountcontrol_queue
        self.shared_state = shared_state
        self.error_notifier = ErrorNotifier(alert_queue, "GoTo / Guide")
        self.started_at = time.time()
        self.updated_at = 0.0
        self.last_config_load = 0.0
        self.config_values: dict[str, Any] = {}
        # Keypad/keyboard/Web-Remote type changes are deliberately runtime
        # only, avoiding repeated config.json writes to the SD card.
        self.runtime_goto_method: Optional[str] = None
        self.last_command: Optional[str] = None
        self.sync_goto_request_id: Optional[str] = None
        self._sync_rejected_wall: Optional[float] = None
        self._user_goto_pending = False
        self._limit_goto_pending: Optional[dict[str, Any]] = None
        self.service_state = "starting"
        self.phase = "idle"
        self.wait_reason = ""
        self.active_target_ra: Optional[float] = None
        self.active_target_dec: Optional[float] = None
        self._set_tracking_body(None)
        self.current_ra: Optional[float] = None
        self.current_dec: Optional[float] = None
        self.last_error_arcmin: Optional[float] = None
        self.alignment_target_pixel = None
        self.alignment_set_wall = 0.0
        self.goto_plan: Optional[dict[str, Any]] = None
        self.final_goto_sent_at = 0.0
        self.final_goto_idle_since = 0.0
        self.goto_timing: dict[str, Any] = {}
        self._arrival_wait_log_at = 0.0
        # Total sync + GoTo iterations issued for the active target (initial
        # GoTo is attempt 1), compared against indi_pifinder_goto_max_gotos.
        self.correction_count = 0
        self.previous_goto_error_arcmin: Optional[float] = None
        self.final_sync_sent = False
        self.optical_arrival_confirmed = False
        self.tracking_baseline_pending = False
        self.user_arrival_pending = False
        self.user_arrival_after_wall = 0.0
        self.user_arrival_after_mono = 0.0
        self.user_arrival_align_target = False
        self.user_arrival_skysafari_request_id = None
        self.pulse_align_sent = False
        self.pulse_align_started_at = 0.0
        self.pulse_align_progress: dict[str, Any] = {}
        self.pulse_alignment_unreliable = False
        self.manual_approach_active = False
        self._manual_trial: Optional[tuple[float, float]] = None
        self._slow_manual_steps = 0
        self._slow_manual_retry_used = False
        self.tracking_target_ra: Optional[float] = None
        self.tracking_target_dec: Optional[float] = None
        self.tracking_guide_active_sent = False
        self.tracking_guide_state = "off"
        self.tracking_guide_last_action = ""
        self.tracking_guide_error_arcmin: Optional[float] = None
        self.tracking_guide_accuracy_arcmin: Optional[float] = None
        self.tracking_guide_recovery_mode = "none"
        self.tracking_guide_recovery_count = 0
        self.tracking_guide_settle_remaining: Optional[float] = None
        self.tracking_motion_ra: Optional[float] = None
        self.tracking_motion_dec: Optional[float] = None
        self.tracking_last_motion_at = 0.0
        self.tracking_last_imu_motion_at = 0.0
        self.tracking_imu_flag_overridden = False
        # Cached tracking-target altitude, keyed by target coordinates so a
        # fresh target is never judged by a stale altitude.
        self._target_alt_cache: Optional[dict[str, Any]] = None
        self.tracking_recovery_state = "idle"
        self.tracking_recovery_goto_sent_at = 0.0
        self.tracking_recovery_goto_idle_since = 0.0
        self.tracking_recovery_solve_after_wall = 0.0
        self.tracking_recovery_attempts = 0
        self.tracking_recovery_error_before_goto: Optional[float] = None
        self.tracking_recovery_retry_at = 0.0
        self.tracking_near_recovery_attempts = 0
        self.tracking_near_recovery_started_wall = 0.0
        self.solve_fallback_resume_tracking = False
        # Manual re-target: a user mount manual-move during tracking, once ended
        # and settled, adopts the stopped position as the new target.
        self.manual_retarget_pending = False
        self.manual_retarget_count = 0
        self.goto_started_wall = time.time()
        self.goto_timing = {"started_wall": self.goto_started_wall, "stage": "starting"}
        self.manual_motion_handled_wall = self.goto_started_wall
        self.manual_retarget_idle_since = 0.0
        self.manual_retarget_after_wall = 0.0
        self.manual_target_origin: Optional[tuple[float, float]] = None
        # User-requested pause of tracking guide + GoTo recovery. Runtime-only
        # (config checkboxes untouched); cleared by the next GoTo or once a
        # manual move ends and settles.
        self.tracking_guide_suspended = False
        self.smooth_tracking_legacy_suspended = False
        # Monotonic timestamp of the first post-settle tick that found no
        # high-quality solve coordinate; bounds the solve-anchor wait.
        self.solve_anchor_wait_since = 0.0
        # A high-quality solve from before the mount became idle is stale for
        # arrival-error decisions even when PointingCoordinateService still
        # publishes it. Prefer the verified executor stop timestamp; legacy
        # statuses establish the boundary on the first service idle tick.
        self.solve_anchor_required_after_wall = 0.0
        # Same bounded wait for the tracking-recovery goto's sync anchor.
        self.recovery_anchor_wait_since = 0.0
        self.initial_goto_deadline: Optional[float] = None
        # Armed only by an accepted MFNavis target; Stop/manual/mode changes
        # must never leave a delayed recovery slew behind.
        self.solve_fallback_armed = False
        self.solve_fallback_since_wall = 0.0
        self.solve_fallback_source = ""
        self.last_action = "startup"
        self.pointing_status: dict[str, Any] = {"available": False}
        self.resume_pending = False
        self.resume_tracking_requested_at = 0.0
        self.resume_solve_after_wall = self.started_at

    def run(self) -> None:
        logger.info("INDI GoTo/Guide service started")
        if hasattr(self.shared_state, "smooth_tracking"):
            self.shared_state.smooth_tracking("stop", "policy_service_started")
        if hasattr(self.shared_state, "tracking_alignment"):
            self.shared_state.tracking_alignment("reset")
        self.service_state = "idle"
        self._restore_tracking_intent()
        running = True
        while running:
            self._reload_config_if_needed()
            self._tick_alignment()
            self._tick_state_machine()
            self._tick_tracking_guide()
            self._write_status()
            try:
                command = self.service_queue.get(timeout=self._loop_timeout())
            except queue.Empty:
                continue

            try:
                self._refresh_pointing_status()
                running = self.handle_command(command)
            except Exception:
                logger.exception("INDI GoTo/Guide command failed: %r", command)
                self.service_state = "error"
                self.phase = "error"
                self.wait_reason = "command failed"

        self.service_state = "stopped"
        self.phase = "stopped"
        self._write_status(force=True)
        logger.info("INDI GoTo/Guide service stopped")

    def _loop_timeout(self) -> float:
        if self.initial_goto_deadline is not None:
            return ACTIVE_GOTO_POLL_SECONDS
        if self.phase in {
            "pifinder_goto",
            "pifinder_pulse_align",
            "native_goto",
            "native_tracking",
            "native_pending",
        } or self.tracking_recovery_state in {"goto_wait", "manual_approach"}:
            return ACTIVE_GOTO_POLL_SECONDS
        return HEARTBEAT_SECONDS

    def _tick_alignment(self):
        if self._hold_for_mount_limit():
            return
        from PiFinder.tracking_alignment import AlignmentDispatcher, INTEGRATION_OPTION

        cfg = config.Config()
        if cfg.get_option(INTEGRATION_OPTION, False) or getattr(
            self, "alignment_dispatcher", None
        ):
            if not getattr(self, "alignment_dispatcher", None):
                self.alignment_dispatcher = AlignmentDispatcher(self)
            try:
                self.alignment_dispatcher.tick(cfg)
            except Exception:
                logger.exception("Alignment held")
                self.alignment_dispatcher.cancel("alignment_error")

    def handle_command(self, command: Any) -> bool:
        if not isinstance(command, dict):
            logger.warning("Ignoring INDI GoTo/Guide command: %r", command)
            return True

        command_type = str(command.get("type", "")).strip()
        from PiFinder.tracking_commands import INVALIDATING_COMMANDS, stale_command

        if stale_command(command, self.mountcontrol_queue):
            return True
        if command_type in INVALIDATING_COMMANDS:
            self._user_goto_pending = False
            self._limit_goto_pending = None
        if command_type == "tracking_align":
            from PiFinder.tracking_alignment import (
                AlignmentDispatcher,
                INTEGRATION_OPTION,
            )

            cfg = config.Config()
            if not cfg.get_option(INTEGRATION_OPTION, False):
                return True
            if not getattr(self, "alignment_dispatcher", None):
                self.alignment_dispatcher = AlignmentDispatcher(self)
            try:
                self.alignment_dispatcher.submit(command, cfg)
            except (ValueError, TypeError, KeyError) as exc:
                self.shared_state.tracking_alignment(
                    "status",
                    {
                        "state": "error",
                        "request_id": command.get("request_id"),
                        "reason": str(exc),
                    },
                )
            return True
        if getattr(self, "alignment_dispatcher", None) and command_type in {
            "shutdown",
            "smooth_tracking_stop",
            "smooth_tracking_start",
            "goto_target",
            "clear_tracking_target",
            "set_tracking_target",
            "stop_movement",
            "suspend_tracking_guide",
            "set_goto_method",
        }:
            self.alignment_dispatcher.cancel("user_command")
        if command_type in {
            "smooth_tracking_start",
            "smooth_tracking_stop",
            "smooth_tracking_calibrate",
        }:
            from PiFinder.smooth_tracking_runtime import start_session

            if command_type == "smooth_tracking_stop":
                self.shared_state.smooth_tracking("stop", "user_stop")
                if self.smooth_tracking_legacy_suspended:
                    self.tracking_guide_suspended = True
                    self._disable_tracking_guide("smooth tracking stopped")
            else:
                try:
                    start_session(self, command)
                    self.last_action = "smooth tracking session armed"
                except (ValueError, TypeError, KeyError) as exc:
                    self.last_action = f"smooth tracking rejected: {exc}"
                    self.shared_state.smooth_tracking(
                        "status",
                        {
                            "state": "DISABLED",
                            "reason": str(exc),
                        },
                    )
            self._write_status(force=True)
            return True
        if os.environ.get("MFNAVIS_VISUAL_TRACKING_EXPERIMENT"):
            try:
                from PiFinder.visual_tracking_runtime import mirror_control

                mirror_control(command_type)
            except Exception:
                logger.exception("Visual shadow lifecycle event unavailable")
        if command_type in {
            "goto_target",
            "set_tracking_target",
            "resume_tracking_guide",
        }:
            self.error_notifier.reset()
        self.last_command = command_type or "unknown"

        if command_type in {
            "set_goto_method",
            "clear_tracking_target",
            "set_tracking_target",
            "suspend_tracking_guide",
            "stop_movement",
        }:
            if self.user_arrival_pending:
                self.phase = "idle"
                self.service_state = "idle"
                self.wait_reason = ""
            self.user_arrival_pending = False
            self.optical_arrival_confirmed = False
            self.resume_pending = False
            self._cancel_initial_goto_wait("pending GoTo canceled by user command")
            cancel_active = self.solve_fallback_armed
            self.solve_fallback_armed = False
            if cancel_active and self.phase in {
                "pifinder_goto",
                "pifinder_pulse_align",
                "native_pending",
                "native_goto",
                "native_tracking",
            }:
                self.phase = "idle"
                self._disable_pulse_align()
                self._disable_tracking_guide("solve recovery canceled by user")
                self._reset_tracking_recovery()
                self.tracking_target_ra = self.tracking_target_dec = None

        if command_type == "shutdown":
            return False
        if command_type == "ping":
            self.last_action = "ping"
            return True
        if command_type == "set_goto_method":
            goto_method = config.normalize_goto_method(
                str(command.get("goto_method", "")).strip()
            )
            if goto_method not in {"off", "indi_mount", "mfnavis"}:
                logger.warning("Invalid runtime GoTo Type: %r", command)
                return True
            self.runtime_goto_method = goto_method
            self.config_values["indi_goto_method"] = goto_method
            self.last_action = f"runtime GoTo Type: {goto_method}"
            self._write_status(force=True)
            return True
        if command_type == "reload_config":
            # Settings-menu changes are persistent and intentionally replace a
            # transient keypad/keyboard/Web-Remote selection immediately.
            self.runtime_goto_method = None
            self.last_config_load = 0.0
            self._reload_config_if_needed()
            self.last_action = "config reloaded"
            self._write_status(force=True)
            return True
        if command_type == "goto_target":
            self._handle_goto_target(command)
            return True
        if command_type == "clear_tracking_target":
            self._set_tracking_body(None)
            # Drop the tracking target without any mount command. Sent by the
            # pointing reset: after a frame re-alignment the old target (often
            # hours stale, possibly below the horizon) must not drive a
            # recovery slew.
            self._disable_tracking_guide("tracking target cleared")
            self._reset_tracking_recovery()
            self.tracking_target_ra = None
            self.tracking_target_dec = None
            self.last_action = "tracking target cleared"
            logger.info("Tracking target cleared by request")
            return True
        if command_type == "confirm_goto_arrival":
            self._confirm_user_arrival(command)
            return True
        if command_type == "set_tracking_target":
            # Re-arm the tracking-guide target for a GoTo issued outside this
            # service (fallback path when a UI sends goto_target straight to
            # mount control). Does not move the mount; it just lets the
            # tracking guide resume auto-correction.
            try:
                ra, dec = float(command["ra"]) % 360.0, float(command["dec"])
                if (
                    not math.isfinite(ra)
                    or not math.isfinite(dec)
                    or not -90 <= dec <= 90
                ):
                    raise ValueError("invalid tracking target")
                self._disable_tracking_guide("tracking target changed")
                self._set_tracking_body(None)
                self._disable_pulse_align()
                self.pulse_alignment_unreliable = False
                self.tracking_target_ra, self.tracking_target_dec = ra, dec
                self.active_target_ra, self.active_target_dec = ra, dec
                if not command.get("manual_retarget"):
                    self.manual_target_origin = None
                self.alignment_target_pixel = command.get("alignment_target_pixel")
                self.alignment_set_wall = (
                    time.time() if self.alignment_target_pixel else 0.0
                )
                self.phase = "tracking"
                self.optical_arrival_confirmed = bool(
                    command.get("optical_confirmed")
                    or command.get("manual_retarget")
                    or command.get("alignment_target_pixel")
                )
                self.service_state = "running"
                self.solve_fallback_armed = (
                    self.config_values.get("indi_goto_method", "mfnavis") == "mfnavis"
                )
                self.goto_plan = None
                self.last_error_arcmin = None
                self.final_sync_sent = False
                self.tracking_motion_ra = self.tracking_motion_dec = None
                self.tracking_last_motion_at = time.monotonic()
                self.tracking_last_imu_motion_at = 0.0
                self.tracking_guide_suspended = False
                self._resume_legacy_ownership()
                self.manual_retarget_pending = False
                self._reset_tracking_recovery()
                self.last_action = "tracking target set"
                logger.info(
                    "Tracking target set: RA %.4f Dec %.4f",
                    self.tracking_target_ra,
                    self.tracking_target_dec,
                )
            except (KeyError, TypeError, ValueError):
                logger.warning("Invalid set_tracking_target command: %r", command)
            return True
        if command_type == "suspend_tracking_guide":
            self.tracking_guide_suspended = True
            self._disable_tracking_guide("suspended by user")
            self._reset_tracking_recovery()
            self.tracking_guide_state = "suspended"
            self.tracking_guide_last_action = "suspended until next GoTo or manual move"
            self.last_action = "tracking guide suspended"
            logger.info("Tracking guide suspended by user request")
            return True
        if command_type == "resume_tracking_guide":
            self.tracking_guide_suspended = False
            self._resume_legacy_ownership()
            self.tracking_guide_last_action = "resumed by user"
            self.last_action = "tracking guide resumed"
            logger.info("Tracking guide resumed by user request")
            return True
        if command_type == "stop_movement":
            self._set_tracking_body(None)
            stop_command: dict[str, Any] = {"type": "stop_movement"}
            if command.get("stop_tracking"):
                stop_command["stop_tracking"] = True
            self._forward_to_mountcontrol(stop_command)
            self.active_target_ra = None
            self.active_target_dec = None
            self.current_ra = None
            self.current_dec = None
            self.last_error_arcmin = None
            self.goto_plan = None
            self.final_goto_sent_at = 0.0
            self.final_goto_idle_since = 0.0
            self.correction_count = 0
            self.previous_goto_error_arcmin = None
            self.final_sync_sent = False
            self._disable_pulse_align()
            self._disable_tracking_guide("stop command")
            self._reset_tracking_recovery()
            self.tracking_guide_suspended = False
            # Clear the tracking target so auto-correction stays off until the
            # next GoTo / tracking start re-arms it.
            self.tracking_target_ra = None
            self.tracking_target_dec = None
            self.manual_retarget_pending = False
            self.manual_retarget_idle_since = 0.0
            self.manual_retarget_after_wall = 0.0
            self.manual_target_origin = None
            self.service_state = "idle"
            self.phase = "idle"
            self.wait_reason = ""
            self.last_action = "stop_movement"
            from PiFinder.power import notify

            notify(self.shared_state, "stop")
            self._write_status(force=True)
            return True

        logger.info(
            "Queued INDI GoTo/Guide command is not implemented yet: %s",
            command_type,
        )
        return True

    def _continue_pending_goto(self, command: dict[str, Any]) -> bool:
        """Keep the post-motion solve boundary when SkySafari repeats a target."""
        if (
            self.phase
            not in {"native_pending", "native_tracking", "waiting_solve_resume"}
            or not self.solve_fallback_armed
            or self.optical_arrival_confirmed
            or self.tracking_guide_suspended
            or self.sync_goto_request_id is not None
            or self.config_values.get("indi_goto_method", "mfnavis") != "mfnavis"
        ):
            return False
        ra = self._finite_float(command.get("ra"))
        dec = self._finite_float(command.get("dec"))
        if ra is None or dec is None or abs(dec) > 90:
            return False
        body = str(command.get("body") or "").strip().upper() or None
        if body != self.tracking_body:
            return False
        # Planet coordinates can advance between requests. Never merge two
        # distinct fixed targets just because both fall inside the same field.
        separation = self._angular_error_arcmin(
            self.active_target_ra, self.active_target_dec, ra % 360, dec
        )
        if separation is None or separation > (
            min(1.0, self._final_accuracy_arcmin()) if body else 0.0001
        ):
            return False
        self.active_target_ra = self.tracking_target_ra = ra % 360
        self.active_target_dec = self.tracking_target_dec = dec
        if self.goto_plan is not None:
            self.goto_plan.update(target_ra=self.active_target_ra, target_dec=dec)
        self.last_action = "repeat GoTo retained; waiting for post-motion solve"
        logger.info(
            "Repeat GoTo during %s; retaining optical arrival check", self.phase
        )
        return True

    def _handle_goto_target(self, command: dict[str, Any]) -> None:
        if self._continue_pending_goto(command):
            return
        self._user_goto_pending = False
        self._limit_goto_pending = None
        self.optical_arrival_confirmed = False
        self.tracking_baseline_pending = False
        self.user_arrival_pending = False
        self.resume_pending = False
        self.solve_fallback_armed = False
        self.solve_fallback_resume_tracking = False
        self.manual_target_origin = None
        self.initial_goto_deadline = None
        self.alignment_target_pixel = None
        self.pulse_alignment_unreliable = False
        try:
            target_ra = float(command["ra"])
            target_dec = float(command["dec"])
            if (
                not math.isfinite(target_ra)
                or not math.isfinite(target_dec)
                or abs(target_dec) > 90
            ):
                raise ValueError("invalid target")
            target_ra %= 360.0
        except (KeyError, TypeError, ValueError):
            logger.warning("Invalid INDI GoTo target command: %r", command)
            self.service_state = "error"
            self.phase = "error"
            self.wait_reason = "invalid goto target"
            self.last_action = "goto rejected"
            return

        if self.config_values.get("indi_goto_method", "mfnavis") == "off":
            self.service_state = "idle"
            self.phase = "idle"
            self.wait_reason = "goto disabled (GoTo Type off)"
            self.last_action = "goto rejected: GoTo Type off"
            logger.info(
                "INDI GoTo rejected; indi_goto_method is off (RA %.4f Dec %.4f)",
                target_ra,
                target_dec,
            )
            return

        from PiFinder.power import notify

        notify(self.shared_state, "goto")
        self._power_mode = "slew"
        self._user_goto_pending = True
        self._resume_legacy_ownership()
        if self.tracking_guide_suspended:
            self.tracking_guide_suspended = False
            logger.info("Tracking guide suspension cleared by new GoTo")

        self._disable_tracking_guide("new GoTo target")
        self._reset_tracking_recovery()
        self.tracking_target_ra = self.tracking_target_dec = None
        self.active_target_ra = target_ra
        self.active_target_dec = target_dec
        self._set_tracking_body(
            command.get("body")
            if self.config_values.get("indi_goto_method", "mfnavis") == "mfnavis"
            else None
        )

        # Reset per-GoTo state. Without this a second GoTo in the same session
        # (e.g. a fresh SkySafari GoTo after one already completed, or a
        # disturbance recovery) inherits a stale final_sync_sent=True, so
        # _send_final_sync_once() no-ops and the state machine never advances to
        # "complete". Stale correction_count / previous_goto_error_arcmin would
        # likewise mis-fire the GoTo limit and the "error did not improve" guard.
        self.correction_count = 0
        self._manual_trial = None
        self._slow_manual_steps = 0
        self._slow_manual_retry_used = False
        self.sync_goto_request_id = None
        self.previous_goto_error_arcmin = None
        self.final_sync_sent = False
        self.final_goto_idle_since = 0.0
        self.final_goto_sent_at = 0.0
        self.manual_retarget_pending = False
        self.goto_started_wall = time.time()
        self.goto_timing = {"started_wall": self.goto_started_wall, "stage": "starting"}
        self._disable_pulse_align()

        goto_method = self.config_values.get("indi_goto_method", "mfnavis")

        if goto_method == "indi_mount":
            # No refine_after_goto passthrough: post-GoTo refinement is this
            # service's job (indi_goto_method = mfnavis), not mount-control's
            # legacy one-shot solve refine.
            forwarded = self._forward_to_mountcontrol(
                {
                    "type": "goto_target",
                    "ra": target_ra,
                    "dec": target_dec,
                }
            )
            if not forwarded:
                return

            # B4: no tracking target in indi_mount mode -- the tracking guide
            # never acts there, and a stale target must not spring to life on
            # a later switch to mfnavis mode.
            self.service_state = "running"
            self.phase = "indi_mount_goto"
            self.wait_reason = ""
            self.last_action = "forwarded goto_target"
            logger.info(
                "Forwarded INDI Mount GoTo target: RA %.4f Dec %.4f",
                target_ra,
                target_dec,
            )
            return

        block_reason = self._pifinder_goto_block_reason()
        if block_reason:
            anchor = self._imu_goto_anchor(self.pointing_status)
            mount = self._mount_status_summary()
            if (
                anchor is not None
                and self.config_values.get("mount_control", True)
                and self._mount_status_fresh(mount)
                and not self._mount_summary_reports_parked(mount)
                and not self._mount_summary_reports_motion(mount)
            ):
                if not self._prefer_initial_solve(anchor):
                    self._start_native_goto(anchor)
                    return
                logger.info("Waiting for optical confirmation before startup IMU sync")
                block_reason = RECENT_SOLVE_REQUIRED
            self.service_state = "waiting"
            self.phase = "pifinder_goto_blocked"
            self.wait_reason = block_reason
            self.last_action = "MFNavis goto blocked"
            if block_reason == RECENT_SOLVE_REQUIRED:
                self._disable_tracking_guide("waiting for new GoTo solve anchor")
                self._reset_tracking_recovery()
                self.tracking_target_ra = self.tracking_target_dec = None
                self.initial_goto_deadline = (
                    time.monotonic() + MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS
                )
                self.last_action = "waiting for initial solve anchor"
            logger.info("MFNavis GoTo blocked: %s", self.wait_reason)
            return

        self._begin_pifinder_goto(target_ra, target_dec)

    def _begin_pifinder_goto(self, target_ra: float, target_dec: float) -> None:
        """Use the same checked pointing snapshot when starting or resuming."""
        self.solve_fallback_armed = True
        self.initial_goto_deadline = None
        current = self.pointing_status.get("current") or {}
        self.current_ra = self._finite_float(current.get("ra"))
        self.current_dec = self._finite_float(current.get("dec"))
        self.last_error_arcmin = self._target_error_arcmin(
            self.current_ra,
            self.current_dec,
            target_ra,
            target_dec,
        )
        self.goto_plan = {
            "method": "mfnavis",
            "target_ra": target_ra,
            "target_dec": target_dec,
            "current_ra": self.current_ra,
            "current_dec": self.current_dec,
            "error_arcmin": self.last_error_arcmin,
            "current_source": current.get("source"),
            "current_quality": current.get("quality"),
            "near_threshold_degrees": self._pulse_align_threshold_arcmin() / 60.0,
            "configured_near_threshold_degrees": self.config_values.get(
                "indi_pifinder_goto_near_threshold_deg", 1.0
            ),
            "max_gotos": self._max_gotos(),
            "stage": "pifinder_goto",
        }

        # A repeat GoTo after Align can already be centred. Only a recent
        # unsmoothed, post-motion optical sample may skip the physical slew.
        mount = self._mount_status_summary()
        optical = self._pulse_solve_current(self.pointing_status, mount)
        stopped_after = max(
            self._finite_float(mount.get("last_user_motion_stopped_wall")) or 0.0,
            self._finite_float(mount.get("goto_completed_wall")) or 0.0,
        )
        if (
            optical is not None
            and self._mount_status_fresh(mount)
            and not (mount.get("motion_limit") or {}).get("latched")
            and not self._mount_summary_reports_motion(mount)
            and not self._mount_summary_reports_parked(mount)
            and mount.get("tracking_enabled") is True
            and not ((self.pointing_status.get("imu") or {}).get("metadata") or {}).get(
                "moving"
            )
            and optical["timestamp"] > stopped_after
        ):
            error = self._target_error_arcmin(
                optical["ra"], optical["dec"], target_ra, target_dec, measured=True
            )
            if error is not None and error <= self._final_accuracy_arcmin():
                logger.info("GoTo already centred on fresh solve: %.2f arcmin", error)
                self._evaluate_goto_arrival(optical)
                return

        # Sync + GoTo loop, starting with the first iteration: sync the mount to
        # the current PiFinder coordinate (so the readback aligns to PiFinder,
        # current.source = mount, instead of the raw IMU fallback) and GoTo the
        # target. Completion and the error branch are handled in _tick_goto_wait.
        self._send_sync_and_goto(first=True)

    def _forward_to_mountcontrol(self, command: dict[str, Any]) -> bool:
        if self.mountcontrol_queue is None:
            logger.warning("Cannot forward INDI GoTo/Guide command; queue unavailable")
            self.service_state = "error"
            self.phase = "error"
            self.wait_reason = "mountcontrol queue unavailable"
            self.last_action = "forward failed"
            return False

        if command.get("type") == "set_tracking":
            command = {"origin": "goto_guide_service", **command}
        if self._user_goto_pending and command.get("type") in {
            "goto_target",
            "sync_and_goto",
        }:
            self._user_goto_pending = False
            command = {
                **command,
                "request_id": command.get("request_id") or uuid.uuid4().hex,
                "acknowledge_motion_limit": True,
            }
            if (self._mount_status_summary().get("motion_limit") or {}).get("latched"):
                command["limit_recovery_deadline"] = time.monotonic() + 5.0
                self._limit_goto_pending = {
                    "request_id": command["request_id"],
                    "deadline": command["limit_recovery_deadline"],
                }
        self.mountcontrol_queue.put(command)
        if (
            self._limit_goto_pending is not None
            and command.get("request_id") == (self._limit_goto_pending["request_id"])
        ):
            from PiFinder.tracking_commands import control_epoch

            self._limit_goto_pending["control_epoch"] = control_epoch(
                self.mountcontrol_queue
            )
        return True

    def _sync_context(
        self, origin: str, pointing_source: Optional[str] = None
    ) -> dict[str, Any]:
        """B5 visibility (docs/mf_report/mf_field_test_20260724_analysis_ko.md): tag a
        sync command with who requested it and which coordinate source fed
        the value, so mount-control can record it in ``coordinate_sync``."""
        pointing = (
            self.pointing_status if isinstance(self.pointing_status, dict) else {}
        )
        current = pointing.get("current") or {}
        solved = pointing.get("solved") or {}
        solve_age_seconds = None
        solved_timestamp = solved.get("timestamp")
        if solved.get("valid") and isinstance(solved_timestamp, (int, float)):
            solve_age_seconds = max(0.0, time.time() - float(solved_timestamp))
        context: dict[str, Any] = {
            "origin": origin,
            "pointing_source": pointing_source or current.get("source") or "unknown",
        }
        if solve_age_seconds is not None:
            context["solve_age_seconds"] = round(solve_age_seconds, 1)
        return context

    def _resume_legacy_ownership(self) -> None:
        if self.smooth_tracking_legacy_suspended:
            self.shared_state.smooth_tracking("stop", "explicit_legacy_restart")
        self.smooth_tracking_legacy_suspended = False

    def _restore_alignment_handoff(self) -> None:
        """Consume an explicit, short-lived maintenance restart handoff.

        Ordinary starts use the saved alignment. Maintenance can preserve a
        temporary alignment across restart without rewriting that saved point.
        """
        path = utils.runtime_dir / "alignment_restart.json"
        try:
            payload = json.loads(path.read_text())
            path.unlink()
            if not 0 <= time.time() - float(payload["created_wall"]) <= 60:
                return
            cfg = config.Config()
            if list(cfg.active_target_pixel()) != payload["saved_target_pixel"]:
                return
            pixel = tuple(float(v) for v in payload["target_pixel"])
            if len(pixel) != 2 or not all(
                math.isfinite(v) and 0 < v < 512 for v in pixel
            ):
                return
            self.shared_state.set_target_pixel(pixel)
            logger.info(
                "Restored session alignment after maintenance restart: %s", pixel
            )
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return

    def _restore_tracking_intent(self) -> None:
        """Ordinary startup stays idle; status files are not GoTo requests.

        A separately armed test restart is dispatched through the normal
        position-server GoTo/UI path after site/time initialization.
        """
        self._restore_alignment_handoff()

    def _tick_tracking_resume(self) -> None:
        if (
            self.config_values.get("indi_goto_method", "mfnavis") != "mfnavis"
            or not self.config_values.get("mount_control", True)
            or self.tracking_guide_suspended
        ):
            return
        mount = self._mount_status_summary()
        if (
            not self._mount_status_fresh(mount)
            or self._mount_summary_reports_parked(mount)
            or self._mount_summary_reports_motion(mount)
        ):
            return
        pointing = self._refresh_pointing_status()
        current = self._pulse_solve_current(pointing, mount) or {}
        if (
            not self._camera_solve_available(pointing)
            or float(current.get("timestamp") or 0) <= self.resume_solve_after_wall
        ):
            return
        if mount.get("tracking_enabled") is not True:
            if time.monotonic() - self.resume_tracking_requested_at >= 3.0:
                self._forward_to_mountcontrol({"type": "set_tracking", "enabled": True})
                self.resume_tracking_requested_at = time.monotonic()
            return
        self.resume_pending = False
        self.solve_fallback_armed = True
        self.service_state = "running"
        self.wait_reason = ""
        self.final_sync_sent = False
        self._evaluate_goto_arrival(current, recovered_mount=mount)
        if not self.resume_pending:
            logger.info("Tracking target resumed from fresh camera solve")

    def _wait_for_tracking_resume(self) -> None:
        self._disable_pulse_align()
        self._disable_tracking_guide("waiting to resume target tracking")
        self.resume_pending = True
        self.resume_solve_after_wall = time.time()
        self.tracking_target_ra = self.active_target_ra
        self.tracking_target_dec = self.active_target_dec
        self.phase = "waiting_solve_resume"
        self.service_state = "waiting"
        self.wait_reason = (
            "retaining target until a fresh solve permits tracking resume"
        )

    def _tick_state_machine(self) -> None:
        if self._hold_for_mount_limit():
            return
        if self.smooth_tracking_legacy_suspended:
            return
        status = self._mount_status_summary()
        user_stop = self._finite_float(status.get("last_user_tracking_stopped_wall"))
        if (
            user_stop is not None
            and user_stop > self.goto_started_wall
            and (
                self.solve_fallback_armed
                or self.user_arrival_pending
                or self.resume_pending
                or self.tracking_target_ra is not None
            )
        ):
            self.resume_pending = False
            self.user_arrival_pending = False
            self.optical_arrival_confirmed = False
            self._cancel_solve_fallback("tracking explicitly stopped by user")
            self.active_target_ra = self.active_target_dec = None
            self._write_status(force=True)
            return
        if self.resume_pending:
            self._tick_tracking_resume()
            return
        goto_active = self.phase in {
            "native_pending",
            "native_goto",
            "native_tracking",
            "pifinder_goto_blocked",
            "pifinder_goto",
            "pifinder_pulse_align",
            "arrived_waiting_solve",
        }
        tracking_retarget = (
            self.config_values.get("indi_goto_method", "mfnavis") == "mfnavis"
            and self.config_values.get(
                "indi_tracking_guide_manual_retarget_enabled", True
            )
            and self.tracking_target_ra is not None
            and self.tracking_target_dec is not None
        )
        if goto_active or tracking_retarget or self.phase == "manual_retarget":
            status = self._mount_status_summary()
            user_started = self._finite_float(
                status.get("last_user_motion_started_wall")
            )
            new_user_motion = user_started is not None and user_started > max(
                self.goto_started_wall, self.manual_motion_handled_wall
            )
            if new_user_motion and user_started is not None:
                self.manual_motion_handled_wall = user_started
            if self.phase != "manual_retarget" and (
                self._mount_summary_reports_manual_motion(status) or new_user_motion
            ):
                # Also runs after GoTo completion and before recovery handling.
                # The persistent event catches key taps between service ticks.
                self._begin_manual_retarget()
        if self.phase == "manual_retarget":
            self._tick_manual_retarget()
            return
        if self.user_arrival_pending:
            self._tick_user_arrival()
            return
        if self._tick_solve_fallback():
            return
        if (
            self.phase == "pifinder_goto_blocked"
            and self.initial_goto_deadline is not None
        ):
            self._tick_initial_goto_wait()
            return
        if self.phase == "pifinder_goto":
            self._tick_goto_wait()
            return
        if self.phase == "pifinder_pulse_align":
            self._tick_pulse_align()
            return

    def _imu_goto_anchor(self, pointing: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Select a fresh IMU coordinate, never a stale solve or mount fusion.

        An acquired startup magnetic heading can seed the first GoTo before
        any plate solve or alignment. It remains provisional; a purely
        relative heading still requires the explicit indoor test setting.
        """
        if self._sync_rejected_wall is not None or not pointing.get("fresh"):
            return None
        for sample in (
            pointing.get("solved"),
            pointing.get("current"),
            pointing.get("imu"),
        ):
            if not isinstance(sample, dict) or not sample.get("valid"):
                continue
            timestamp = self._finite_float(sample.get("timestamp"))
            metadata = sample.get("metadata") or {}
            source = sample.get("source")
            # A stationary IMU leaves the coordinate epoch unchanged. Use
            # the integrator's observation epoch only for IMU fallback, never
            # as evidence of a new camera solve or from the raw IMU alone.
            observed = self._finite_float(metadata.get("imu_observed_time"))
            plate_anchored = source in {"solve", "pifinder_imu_estimate"} and bool(
                metadata.get("has_plate_anchor")
            )
            if (
                plate_anchored
                and timestamp is not None
                and observed is not None
                and observed >= timestamp
                and 0 <= time.time() - observed <= POINTING_STATUS_MAX_AGE_SECONDS
            ):
                sample = {
                    **sample,
                    "source": "pifinder_imu_estimate",
                    "quality": "medium",
                    "timestamp": observed,
                }
                timestamp = observed
                source = sample["source"]
            ra = self._finite_float(sample.get("ra"))
            dec = self._finite_float(sample.get("dec"))
            if (
                timestamp is None
                or not 0 <= time.time() - timestamp <= POINTING_STATUS_MAX_AGE_SECONDS
                or ra is None
                or dec is None
                or abs(dec) > 90
            ):
                continue
            if source == "pifinder_imu_estimate" and metadata.get("has_plate_anchor"):
                return sample
            if source != "imu_fallback":
                continue
            if metadata.get("uses_magnetometer") or metadata.get("alignment_applied"):
                return sample
            startup_heading_acquired = (
                metadata.get("heading_reference") == "startup_magnetic"
                and metadata.get("startup_heading_status") == "acquired"
            )
            if startup_heading_acquired or self.config_values.get(
                "indi_goto_allow_unaligned_imu", False
            ):
                return {**sample, "source": "imu_provisional"}
        return None

    def _camera_solve_available(self, pointing: dict[str, Any]) -> bool:
        """IMU updates between successful frames are not camera failures."""
        if (
            self.shared_state is not None
            and self._pulse_solve_current(pointing, require_finished=False) is not None
        ):
            return True
        if not pointing.get("usable_for_goto"):
            return False
        current = pointing.get("current") or {}
        metadata = current.get("metadata") or {}
        success = self._finite_float(metadata.get("last_solve_success"))
        attempt = self._finite_float(metadata.get("last_solve_attempt"))
        if success is not None:
            return bool(
                success > 0
                and 0 <= time.time() - success <= MFNAVIS_SOLVE_ANCHOR_MAX_AGE_SECONDS
                and (attempt is None or attempt <= success)
            )
        return self._is_recent_solve(current)

    def _start_native_goto(self, anchor: dict[str, Any]) -> None:
        mount = self._mount_status_summary()
        altitude = self._finite_float(anchor.get("alt"))
        low = self._finite_float(mount.get("alignment_min_altitude"))
        high = self._finite_float(mount.get("alignment_max_altitude"))
        if (
            altitude is not None
            and low is not None
            and high is not None
            and low <= high
            and not low <= altitude <= high
        ):
            self.solve_fallback_armed = False
            self.initial_goto_deadline = None
            self.phase = "error"
            self.service_state = "error"
            self.wait_reason = f"IMU sync altitude {altitude:.1f} deg outside INDI mount limits {low:.1f} to {high:.1f} deg"
            self.last_action = "native GoTo rejected by mount elevation limits"
            self.error_notifier.emit("imu_sync_altitude_limit", self.wait_reason)
            logger.warning(self.wait_reason)
            return
        self._disable_pulse_align()
        self._disable_tracking_guide("starting native GoTo during solve outage")
        self._reset_tracking_recovery()
        self.initial_goto_deadline = None
        self.solve_fallback_armed = True
        self.solve_fallback_since_wall = time.time()
        self.solve_fallback_source = str(anchor.get("source"))
        self.current_ra, self.current_dec = anchor["ra"], anchor["dec"]
        # Keep the original Push coordinates even when the ephemeris updates
        # the live tracking target after a native acquisition.
        self.goto_plan = {
            "method": "mfnavis",
            "target_ra": self.active_target_ra,
            "target_dec": self.active_target_dec,
            "current_source": self.solve_fallback_source,
        }
        self.final_sync_sent = False
        self.last_error_arcmin = None
        self._send_sync_and_goto(first=True, origin="imu_goto_fallback")
        if self.phase == "error":
            return
        self.phase = "native_goto"
        self.tracking_target_ra, self.tracking_target_dec = (
            self.active_target_ra,
            self.active_target_dec,
        )
        self.wait_reason = "plate solve unavailable; using native mount GoTo"
        self.last_action = "IMU sync + native GoTo sent"
        logger.info(
            "Native GoTo fallback started (source=%s)", self.solve_fallback_source
        )

    def _cancel_solve_fallback(self, reason: str) -> None:
        """Cancel automatic return, leaving the mount's own tracking alone."""
        self._set_tracking_body(None)
        self._user_goto_pending = False
        self.solve_fallback_armed = False
        self._disable_pulse_align()
        self._disable_tracking_guide(reason)
        self._reset_tracking_recovery()
        self.tracking_target_ra = self.tracking_target_dec = None
        self.phase = "idle"
        self.service_state = "idle"
        self.wait_reason = reason
        self.last_action = "solve recovery canceled"

    def _mount_status_fresh(self, mount: dict[str, Any]) -> bool:
        if not mount.get("available"):
            return False
        if "updated" not in mount:  # Also used by in-process status providers.
            return True
        timestamp = self._finite_float(mount.get("updated"))
        return (
            timestamp is not None
            and 0 <= time.time() - timestamp <= POINTING_STATUS_MAX_AGE_SECONDS
        )

    def _tick_solve_fallback(self) -> bool:
        """Keep native motion through outages; re-acquire on a post-idle solve.

        This belongs to the accepted GoTo lifecycle, independently of the
        optional continuous Tracking Guide checkbox.
        """
        if not self.solve_fallback_armed:
            return False
        if self.config_values.get(
            "indi_goto_method", "mfnavis"
        ) != "mfnavis" or not self.config_values.get("mount_control", True):
            self._cancel_solve_fallback("GoTo mode or mount control changed")
            return True
        if self.tracking_guide_suspended:
            self._cancel_solve_fallback("automatic correction suspended")
            return True
        mount = self._mount_status_summary()
        if not self._mount_status_fresh(mount):
            self._disable_pulse_align()
            self._disable_tracking_guide("mount unavailable")
            return True
        if self._mount_summary_reports_parked(mount):
            self._cancel_solve_fallback("mount parked")
            return True
        if self.active_target_ra is None or self.active_target_dec is None:
            self._cancel_solve_fallback("target cleared")
            return True
        if (
            self.phase in {"complete", "tracking", "native_tracking"}
            and mount.get("tracking_enabled") is False
            # A recovery slew temporarily turns native tracking off while
            # phase still describes the completed observation GoTo. Keep its
            # target until the recovery transaction and arrival have finished.
            and self.tracking_recovery_state != "goto_wait"
        ):
            self._wait_for_tracking_resume()
            return True
        pointing = self._refresh_pointing_status()
        self.pointing_status = pointing
        if self.optical_arrival_confirmed and self.phase in {"complete", "tracking"}:
            # The tracking recovery loop owns its slew and post-stop solve wait.
            # Clouds must not turn a completed acquisition into another GoTo.
            # A completed acquisition owns a measured correction baseline.
            # Its executor keeps residual travel and learned drift through
            # solve loss; it must not be disabled by acquisition fallback.
            return False
        native = self.phase in {"native_pending", "native_goto", "native_tracking"}
        if not native:
            if self._camera_solve_available(pointing):
                return False
            self.solve_fallback_resume_tracking = self.phase in {"complete", "tracking"}
            self.solve_fallback_since_wall = time.time()
            self.solve_fallback_source = "existing_mount_alignment"
            self._disable_pulse_align()
            self._disable_tracking_guide("plate solve lost; retaining native tracking")
            if self.tracking_recovery_state == "goto_wait":
                # Preserve the verified transaction and the already-issued slew.
                self.final_goto_sent_at = self.tracking_recovery_goto_sent_at
                self.final_goto_idle_since = 0.0
                self.tracking_recovery_state = "idle"
                self.phase = "native_goto"
            elif self.phase == "pifinder_goto":
                self.phase = "native_goto"
            elif self.phase == "pifinder_pulse_align":
                self.phase = "native_pending"
                self.final_goto_idle_since = 0.0
            elif self.phase in {"complete", "tracking"}:
                self.phase = "native_tracking"
                self.final_goto_idle_since = 0.0
            else:
                return False
            self.tracking_target_ra, self.tracking_target_dec = (
                self.active_target_ra,
                self.active_target_dec,
            )
            self.wait_reason = "plate solve unavailable; native mount tracking"
            logger.info("Plate solve lost; continuing %s", self.phase)

        if self.phase == "native_pending":
            if self._mount_summary_reports_motion(mount):
                # Existing mount motion must finish before Sync.
                self.final_goto_idle_since = 0.0
                return True
            # Timed guide pulses deliberately do not report manual/slew motion.
            # Their deadline still forbids Sync/GoTo and pre-end arrival solves.
            pulse_boundary = max(
                self._finite_float(mount.get("guide_pulse_until_wall")) or 0.0,
                self._finite_float(mount.get("guide_observation_after_wall")) or 0.0,
            )
            if time.time() < pulse_boundary:
                self.wait_reason = "waiting for guide pulse to finish"
                return True
            if not self._camera_solve_available(pointing):
                self.service_state = "waiting"
                self.wait_reason = "waiting for plate solve; retaining native tracking"
                self.last_action = self.wait_reason
                return True
            # A recovered post-pulse frame can be evaluated immediately. The
            # preceding coarse GoTo's stop timestamp does not describe this
            # pulse; keep the pulse deadline as the observation boundary.
            self.final_goto_idle_since = (
                time.monotonic() - MFNAVIS_FINAL_GOTO_SETTLE_SECONDS
            )
            self.solve_anchor_required_after_wall = max(
                pulse_boundary, self.solve_fallback_since_wall
            )

        if self.phase == "native_goto":
            if not self._verified_sync_goto_ready(mount, recovery=False):
                return True
            if str(mount.get("state", "")).lower() in {
                "goto_failed",
                "sync_goto_failed",
            }:
                self._stop_with_error(str(mount.get("message") or "native GoTo failed"))
                return True
            if (
                time.monotonic() - self.final_goto_sent_at
                < MFNAVIS_FINAL_GOTO_SETTLE_SECONDS
            ):
                return True
        if self._mount_summary_reports_motion(mount):
            self.final_goto_idle_since = 0.0
            return True
        if not self._goto_idle_ready(mount):
            return True
        self.phase = "native_tracking"
        self.service_state = "waiting"
        self.last_action = "native mount tracking; waiting for plate solve"
        current = self._pulse_solve_current(pointing, mount) or {}
        if (
            not self._is_fresh_arrival_solve(current)
            or float(current.get("timestamp") or 0) <= self.solve_fallback_since_wall
        ):
            self._record_arrival_solve_wait(current)
            return True
        if mount.get("tracking_enabled") is False:
            self._wait_for_tracking_resume()
            return True
        if self.solve_fallback_resume_tracking:
            # An outage after arrival is not a new acquisition. Keep the
            # recovery budget and convergence history, and let tracking choose
            # the next correction from this fresh observation. Re-entering
            # acquisition here turned brief solve gaps into repeated GoTos.
            self.solve_fallback_resume_tracking = False
            self.solve_fallback_source = ""
            self.phase = "complete"
            self.service_state = "running"
            self.wait_reason = ""
            self.last_action = "plate solve restored; resuming tracking"
            self.tracking_recovery_solve_after_wall = max(
                self.tracking_recovery_solve_after_wall,
                self.solve_anchor_required_after_wall,
            )
            logger.info("Plate solve restored; resuming completed-target tracking")
            return True
        self._reset_tracking_recovery()
        self.final_sync_sent = False
        self.solve_fallback_source = ""
        # Recovery is an arrival observation, not a new user GoTo. Restarting
        # unconditionally sends a slew even when centered and discards both
        # the retry count and a failed guide-direction/convergence assessment.
        logger.info("Plate solve restored; evaluating post-arrival error")
        self._evaluate_goto_arrival(current, recovered_mount=mount)
        return True

    def _hold_for_mount_limit(self) -> bool:
        mount = self._mount_status_summary()
        pending = self._limit_goto_pending
        if pending is not None:
            from PiFinder.tracking_commands import control_epoch

            acknowledgement = mount.get("motion_limit_ack") or {}
            acknowledged = (
                self._mount_status_fresh(mount)
                and acknowledgement.get("request_id") == pending["request_id"]
            )
            if control_epoch(self.mountcontrol_queue) != pending["control_epoch"] or (
                not acknowledged and time.monotonic() >= pending["deadline"]
            ):
                self._limit_goto_pending = None
                self._cancel_solve_fallback(
                    "limit recovery canceled; request GoTo again"
                )
                return True
            if not acknowledged:
                return True
            self._limit_goto_pending = None
            if not acknowledgement.get("cleared"):
                self._cancel_solve_fallback("mount limit is still active")
        limit = mount.get("motion_limit") or {}
        if not limit.get("latched"):
            return False
        self._user_goto_pending = False
        self.solve_fallback_armed = False
        self.resume_pending = False
        self.user_arrival_pending = False
        self.optical_arrival_confirmed = False
        self.initial_goto_deadline = None
        self.tracking_guide_suspended = True
        self._disable_pulse_align()
        self._disable_tracking_guide("mount motion limit exceeded")
        self._set_tracking_body(None)
        self._reset_tracking_recovery()
        self.tracking_target_ra = self.tracking_target_dec = None
        self.phase = "limit_exceeded"
        self.service_state = "error"
        self.wait_reason = str(limit.get("message") or "Mount motion limit exceeded")
        self.last_action = self.wait_reason
        self.tracking_guide_state = "limit_exceeded"
        return True

    def _confirm_user_arrival(self, command: dict[str, Any]) -> None:
        """Accept a user's centering confirmation, keeping optics unresolved."""
        if self._hold_for_mount_limit():
            return
        if self.config_values.get("indi_goto_method", "mfnavis") != "mfnavis":
            return
        if self.phase not in {
            "manual_retarget",
            "native_pending",
            "native_goto",
            "native_tracking",
            "pifinder_goto",
            "pifinder_pulse_align",
            "arrived_waiting_solve",
        }:
            return
        ra = self._finite_float(command.get("ra"))
        dec = self._finite_float(command.get("dec"))
        requested = self._finite_float(command.get("requested_wall"))
        if ra is None or dec is None or abs(dec) > 90:
            return
        if requested is not None and requested < self.goto_started_wall:
            return
        self._disable_pulse_align()
        self._disable_tracking_guide("user confirmed arrival; waiting for camera solve")
        self._reset_tracking_recovery()
        self._forward_to_mountcontrol({"type": "tracking_alignment_hold"})
        self.sync_goto_request_id = None
        self.initial_goto_deadline = None
        self.solve_fallback_armed = False
        self.resume_pending = False
        self.active_target_ra, self.active_target_dec = ra % 360.0, dec
        self._set_tracking_body(None)
        self.tracking_target_ra = self.tracking_target_dec = None
        self.optical_arrival_confirmed = False
        self.user_arrival_pending = True
        self.user_arrival_after_wall = time.time()
        self.user_arrival_after_mono = time.monotonic()
        self.user_arrival_align_target = bool(command.get("align_target"))
        self.user_arrival_skysafari_request_id = command.get("skysafari_request_id")
        self.phase = "arrived_waiting_solve"
        self.service_state = "waiting"
        self.goto_timing.update(stage="user_arrived", user_arrived_wall=time.time())
        self.wait_reason = (
            "arrival confirmed; native tracking until plate solve returns"
        )
        if self.user_arrival_align_target:
            self.wait_reason = "SkySafari alignment waiting for stationary plate solve"
        self.last_action = self.wait_reason
        self._update_goto_plan()

    def _tick_user_arrival(self) -> None:
        mount = self._mount_status_summary()
        if not self._mount_status_fresh(mount) or self._mount_summary_reports_parked(
            mount
        ):
            return
        if self._mount_summary_reports_motion(mount):
            self.user_arrival_after_wall = time.time()
            self.user_arrival_after_mono = time.monotonic()
            return
        pointing = self._refresh_pointing_status()
        current = self._pulse_solve_current(pointing, mount)
        if current is None or current["timestamp"] <= self.user_arrival_after_wall:
            return
        command = {
            "type": "set_tracking_target",
            "ra": current["ra"],
            "dec": current["dec"],
            "optical_confirmed": True,
        }
        aligned = self.user_arrival_align_target
        if aligned:
            from PiFinder.alignment_projection import current_solved_target_pixel

            cfg = config.Config()
            # Align identifies the catalogue target at the user's eyepiece
            # centre. Adopting the old calibrated coordinate here would leave
            # the camera offset unchanged and undo centring on the next GoTo.
            try:
                pixel = current_solved_target_pixel(
                    self.shared_state,
                    cfg,
                    self.active_target_ra,
                    self.active_target_dec,
                    motion={
                        "moving": False,
                        "origin": "skysafari_align",
                        "completed_mono": self.user_arrival_after_mono,
                    },
                )
            except (
                LookupError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
            ) as exc:
                self.wait_reason = f"SkySafari alignment waiting: {exc}"
                self.last_action = self.wait_reason
                return
            try:
                if self.user_arrival_skysafari_request_id is None:
                    self.shared_state.set_target_pixel(pixel)
                else:
                    self.shared_state.apply_skysafari_alignment(
                        self.user_arrival_skysafari_request_id, pixel
                    )
            except (OSError, ValueError, RuntimeError) as exc:
                self.user_arrival_pending = False
                self.phase = self.service_state = "error"
                self.wait_reason = self.last_action = (
                    f"SkySafari alignment failed: {exc}"
                )
                logger.warning("%s", self.wait_reason)
                return
            if cfg.get_option("mount_control", False) and cfg.get_option(
                "skysafari_indi_sync", True
            ):
                from PiFinder.calc_utils import catalog_to_equinox_of_date

                ra_eod, dec_eod = catalog_to_equinox_of_date(
                    self.active_target_ra,
                    self.active_target_dec,
                    self.shared_state.datetime(),
                )
                self._forward_to_mountcontrol(
                    {
                        "type": "sync",
                        "ra": ra_eod,
                        "dec": dec_eod,
                        "origin": "skysafari_align",
                        "pointing_source": "skysafari_target",
                    }
                )
            command.update(
                ra=self.active_target_ra,
                dec=self.active_target_dec,
                alignment_target_pixel=list(pixel),
            )
            logger.info(
                "Deferred SkySafari Align set target pixel: %s; target %.6f,%.6f",
                pixel,
                self.active_target_ra,
                self.active_target_dec,
            )
        # Bare arrival confirmation still adopts the chosen field once.
        self.handle_command(command)
        self.phase = "complete"
        self.goto_timing.update(stage="complete", completed_wall=time.time())
        self.wait_reason = ""
        self.last_action = (
            "SkySafari alignment applied from recovered plate solve"
            if aligned
            else "tracking target fixed from recovered plate solve"
        )

    def _begin_manual_retarget(self) -> None:
        """User movement replaces the GoTo destination after release/settle."""
        self._set_tracking_body(None)
        self.user_arrival_pending = False
        self.optical_arrival_confirmed = False
        if self.manual_target_origin is None:
            ra = (
                self.active_target_ra
                if self.active_target_ra is not None
                else self.tracking_target_ra
            )
            dec = (
                self.active_target_dec
                if self.active_target_dec is not None
                else self.tracking_target_dec
            )
            if ra is not None and dec is not None:
                self.manual_target_origin = (ra, dec)
        self.solve_fallback_armed = False
        self._disable_pulse_align()
        self._disable_tracking_guide("manual target change")
        self._reset_tracking_recovery()
        self.sync_goto_request_id = None
        self.initial_goto_deadline = None
        self.manual_retarget_idle_since = 0.0
        self.manual_retarget_after_wall = 0.0
        self.phase = "manual_retarget"
        self.service_state = "running"
        self.last_action = "waiting for manual position"

    def _tick_manual_retarget(self) -> None:
        status = self._mount_status_summary()
        if not status.get("available") or self._mount_summary_reports_motion(status):
            self.manual_retarget_idle_since = 0.0
            return
        if self._mount_summary_reports_parked(status):
            return
        stopped_wall = float(status.get("last_user_motion_stopped_wall") or 0.0)
        now = time.monotonic()
        if (
            self.manual_retarget_idle_since == 0.0
            or stopped_wall > self.manual_retarget_after_wall
        ):
            self.manual_retarget_idle_since = now
            self.manual_retarget_after_wall = time.time()
        settle = float(
            self.config_values.get("indi_tracking_guide_settle_seconds", 1.0)
        )
        if now - self.manual_retarget_idle_since < settle:
            self.last_action = "waiting for manual position to settle"
            return
        pointing = self._refresh_pointing_status()
        current = pointing.get("current") or {}
        if (
            not pointing.get("usable_for_goto")
            or not self._is_recent_solve(current)
            or float(current.get("timestamp") or 0.0)
            < self.manual_retarget_after_wall + settle
        ):
            self.last_action = "waiting for solve at manual position"
            if (
                now - self.manual_retarget_idle_since
                >= MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS
            ):
                self.error_notifier.emit(
                    "manual_target_waiting_solve",
                    "No fresh camera solve after manual movement. Correction is paused until a new solve is available.",
                )
            return
        ra, dec = (
            self._finite_float(current.get("ra")),
            self._finite_float(current.get("dec")),
        )
        if ra is None or dec is None:
            return
        self.handle_command(
            {
                "type": "set_tracking_target",
                "ra": ra,
                "dec": dec,
                "manual_retarget": True,
            }
        )
        self.manual_retarget_count += 1
        self.wait_reason = ""
        self.last_action = "target changed to manual position"
        logger.info("Target changed to manual position: RA %.4f Dec %.4f", ra, dec)

    def _cancel_initial_goto_wait(self, reason: str) -> None:
        if self.initial_goto_deadline is None:
            return
        self.initial_goto_deadline = None
        self.service_state = "error"
        self.wait_reason = reason
        self.last_action = "pending GoTo canceled"
        logger.info("MFNavis pending GoTo canceled: %s", reason)

    def _prefer_initial_solve(self, anchor: dict[str, Any]) -> bool:
        # A startup magnetic bearing can be many degrees off. Starting a
        # slew also invalidates the next frame needed to confirm a cold solve.
        if anchor.get("source") != "imu_provisional" or self.config_values.get(
            "indi_goto_allow_unaligned_imu", False
        ):
            return False
        if self.initial_goto_deadline is None:
            return True
        started = self.initial_goto_deadline - MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS
        return time.monotonic() - started < PROVISIONAL_HEADING_WAIT_SECONDS

    def _tick_initial_goto_wait(self) -> None:
        # A rejected click must not become an indefinitely armed future slew.
        # Expiry and cancellation win even if a solve arrives on that tick.
        deadline = self.initial_goto_deadline
        if deadline is None:
            return
        if time.monotonic() >= deadline:
            self._cancel_initial_goto_wait(
                "timed out waiting for a recent plate solve; request GoTo again"
            )
            return
        if self.config_values.get("indi_goto_method", "mfnavis") != "mfnavis":
            self._cancel_initial_goto_wait("GoTo method changed while waiting")
            return
        mount = self._mount_status_summary()
        if self._mount_summary_reports_parked(
            mount
        ) or self._mount_summary_reports_motion(mount):
            self._cancel_initial_goto_wait("mount parked or moved while waiting")
            return
        stopped = self._finite_float(mount.get("last_user_tracking_stopped_wall"))
        if stopped is not None and stopped > self.goto_started_wall:
            self._cancel_initial_goto_wait("tracking stopped while waiting")
            return
        if not self.config_values.get("mount_control", True):
            self._cancel_initial_goto_wait("mount control disabled while waiting")
            return
        if not self._mount_status_fresh(mount):
            self.wait_reason = "waiting for fresh mount status"
            return
        reason = self._pifinder_goto_block_reason()
        if reason:
            anchor = self._imu_goto_anchor(self.pointing_status)
            if anchor is not None and not self._prefer_initial_solve(anchor):
                self._start_native_goto(anchor)
                return
            self.wait_reason = reason
            return
        self.initial_goto_deadline = None
        if self.active_target_ra is None or self.active_target_dec is None:
            return
        logger.info("MFNavis initial GoTo resumed with a recent plate solve")
        self._begin_pifinder_goto(self.active_target_ra, self.active_target_dec)

    def _stop_with_error(self, reason: str) -> None:
        self._user_goto_pending = False
        self.solve_fallback_armed = False
        self._forward_to_mountcontrol({"type": "stop_movement", "origin": "goto_error"})
        self._disable_pulse_align()
        self.service_state = "error"
        self.phase = "error"
        self.wait_reason = reason
        self.last_action = "MFNavis goto stopped"
        self.goto_timing.update(stage="error", failed_wall=time.time())
        self._update_goto_plan()
        logger.warning("MFNavis GoTo stopped: %s", reason)

    def _max_gotos(self) -> int:
        try:
            value = int(
                self.config_values.get(
                    "indi_pifinder_goto_max_gotos", MFNAVIS_DEFAULT_MAX_GOTOS
                )
            )
        except (TypeError, ValueError):
            value = MFNAVIS_DEFAULT_MAX_GOTOS
        return max(1, value)

    def _final_accuracy_arcmin(self) -> float:
        try:
            value = float(
                self.config_values.get("indi_goto_refine_accuracy_arcmin", 1.0)
            )
        except (TypeError, ValueError):
            value = 1.0
        return max(0.1, value)

    def _pulse_align_threshold_arcmin(self) -> float:
        """Return the configured near threshold capped to pulse capacity."""

        try:
            configured = (
                float(
                    self.config_values.get("indi_pifinder_goto_near_threshold_deg", 1.0)
                )
                * 60.0
            )
        except (TypeError, ValueError):
            configured = MFNAVIS_PULSE_ALIGN_MAX_ERROR_ARCMIN
        return min(
            max(self._final_accuracy_arcmin(), configured),
            MFNAVIS_PULSE_ALIGN_MAX_ERROR_ARCMIN,
        )

    def _manual_approach_threshold_arcmin(self) -> float:
        from PiFinder.goto_manual_approach import MANUAL_APPROACH_MAX_ARCMIN

        value = self._finite_float(
            self.config_values.get("indi_pifinder_goto_near_threshold_deg", 1.0)
        )
        return min(
            MANUAL_APPROACH_MAX_ARCMIN,
            max(self._final_accuracy_arcmin(), (value or 1.0) * 60),
        )

    def _is_recent_solve(self, current: dict[str, Any]) -> bool:
        """Require a camera solve with a recent, finite observation epoch."""
        timestamp = self._finite_float(current.get("timestamp"))
        return bool(
            current.get("source") == "solve"
            and current.get("quality") == "high"
            and timestamp is not None
            and 0.0 <= time.time() - timestamp <= MFNAVIS_SOLVE_ANCHOR_MAX_AGE_SECONDS
        )

    def _is_fresh_arrival_solve(self, current: dict[str, Any]) -> bool:
        """Require a recent camera solve captured after the mount became idle."""

        timestamp = self._finite_float(current.get("timestamp"))
        return bool(
            self._is_recent_solve(current)
            and timestamp is not None
            and timestamp >= self.solve_anchor_required_after_wall
        )

    def _confirmed_goto_idle_wall(
        self, mount: dict[str, Any], sent_at: float
    ) -> Optional[float]:
        completed = self._finite_float(mount.get("goto_completed_wall"))
        now_wall = time.time()
        sent_wall = now_wall - (time.monotonic() - sent_at)
        if (
            completed is not None
            and completed > 0
            and sent_at > 0
            and sent_wall <= completed <= now_wall
            and self._mount_status_fresh(mount)
        ):
            return completed
        return None

    def _goto_idle_ready(self, mount: dict[str, Any]) -> bool:
        """Reuse the executor's stable stop; legacy statuses still settle here."""
        now = time.monotonic()
        completed = self._confirmed_goto_idle_wall(mount, self.final_goto_sent_at)
        if not self.final_goto_idle_since:
            self.final_goto_idle_since = now
            self.solve_anchor_required_after_wall = (
                completed if completed is not None else time.time()
            )
            self.goto_timing.update(
                idle_seen_wall=time.time(),
                mount_completed_wall=completed,
                solve_after_wall=self.solve_anchor_required_after_wall,
            )
        return completed is not None or (
            now - self.final_goto_idle_since >= MFNAVIS_FINAL_GOTO_SETTLE_SECONDS
        )

    def _record_arrival_solve_wait(self, current: dict[str, Any]) -> None:
        now = time.monotonic()
        if not self.solve_anchor_wait_since:
            self.solve_anchor_wait_since = now
        waited = now - self.solve_anchor_wait_since
        self.goto_timing.update(
            stage="waiting_solve",
            solve_wait_seconds=round(waited, 3),
            solve_timestamp=current.get("timestamp"),
            solve_source=current.get("source"),
            solve_quality=current.get("quality"),
        )
        if (
            waited >= MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS
            and now - self._arrival_wait_log_at >= MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS
        ):
            self._arrival_wait_log_at = now
            logger.warning("GoTo waiting for post-stop solve: %s", self.goto_timing)

    def _pulse_solve_current(
        self,
        pointing: dict[str, Any],
        mount: Optional[dict[str, Any]] = None,
        *,
        require_finished: bool = True,
    ) -> Optional[dict[str, Any]]:
        """Use accepted, unsmoothed observations during or after guide pulses.

        A newer failed attempt must not relabel or discard this successful
        exposure. Pulse motion needs no additional GoTo settle window.
        """
        current = pointing.get("current") or {}
        if not pointing.get("usable_for_goto"):
            current = {}
        if self.shared_state is not None:
            try:
                solution = self.shared_state.solution()
                projection = getattr(solution, "alignment_projection", None) or {}
                pixel = projection.get("target_pixel")
                if pixel is not None and tuple(pixel) != tuple(
                    self.shared_state.target_pixel()
                ):
                    return None
                solved = solution.pointing.aligned.solve
                raw: dict[str, Any] = {
                    "ra": self._finite_float(solved.RA),
                    "dec": self._finite_float(solved.Dec),
                    "timestamp": self._finite_float(solution.last_solve_success),
                    "source": "solve",
                    "quality": "high",
                }
                if (
                    raw["ra"] is not None
                    and raw["dec"] is not None
                    and abs(raw["dec"]) <= 90
                    and self._is_recent_solve(raw)
                    and (
                        not self._is_recent_solve(current)
                        or raw["timestamp"] >= current["timestamp"]
                    )
                ):
                    current = raw
            except (AttributeError, TypeError, ValueError):
                pass
        if not self._is_recent_solve(current):
            return None
        mount = mount if mount is not None else self._mount_status_summary()
        if not require_finished:
            # The executor advances observation_after after every pulse send.
            # Its last consumed solve remains valid for live progress display,
            # even when that solve has just caused a replacement pulse.
            boundary = (
                self._finite_float(mount.get("guide_observation_after_wall")) or 0.0
            )
            consumed = (
                self._finite_float(mount.get("guide_last_solve_timestamp")) or 0.0
            )
            if current["timestamp"] < boundary and current["timestamp"] != consumed:
                return None
            return current
        boundary = max(
            self._finite_float(mount.get("guide_pulse_until_wall")) or 0.0,
            self._finite_float(mount.get("guide_observation_after_wall")) or 0.0,
        )
        if time.time() < boundary or current["timestamp"] < boundary:
            return None
        return current

    def _send_sync_and_goto(
        self, *, first: bool, origin: str = "pifinder_goto"
    ) -> None:
        """Sync the mount to the current PiFinder coordinate, then GoTo target.

        Used for both the initial iteration and every corrective one; the sync
        re-aligns the mount frame to PiFinder so each GoTo only closes the
        remaining error. Advances to the pifinder_goto wait phase.
        """
        if (
            self.current_ra is None
            or self.current_dec is None
            or self.active_target_ra is None
            or self.active_target_dec is None
        ):
            self._stop_with_error("MFNavis GoTo coordinates unavailable")
            return

        self.sync_goto_request_id = uuid.uuid4().hex
        if not self._forward_to_mountcontrol(
            {
                "type": "sync_and_goto",
                "request_id": self.sync_goto_request_id,
                "sync_ra": self.current_ra,
                "sync_dec": self.current_dec,
                "ra": self.active_target_ra,
                "dec": self.active_target_dec,
                "motion_purpose": "observation" if first else "correction",
                **self._sync_context(
                    origin,
                    self.solve_fallback_source
                    if origin == "imu_goto_fallback"
                    else None,
                ),
            }
        ):
            self.solve_fallback_armed = False
            return
        self._manual_trial = None
        self._slow_manual_steps = 0
        self.correction_count = 1 if first else self.correction_count + 1
        # A corrective slew does not prove that failed guide pulses now work.
        self.previous_goto_error_arcmin = self.last_error_arcmin
        self.final_goto_sent_at = time.monotonic()
        self.goto_timing = {
            "started_wall": self.goto_started_wall,
            "requested_wall": time.time(),
            "stage": "moving",
        }
        self._arrival_wait_log_at = 0.0
        self.final_goto_idle_since = 0.0
        self.solve_anchor_wait_since = 0.0
        self.solve_anchor_required_after_wall = 0.0
        self.service_state = "running"
        self.phase = "pifinder_goto"
        self.wait_reason = ""
        self.last_action = (
            "MFNavis sync + goto sent"
            if first
            else f"MFNavis sync + goto {self.correction_count}/{self._max_gotos()}"
        )
        self._update_goto_plan()
        if self.goto_plan is not None:
            self.goto_plan.update(
                {
                    "stage": "pifinder_goto",
                    "sync_ra": self.current_ra,
                    "sync_dec": self.current_dec,
                    "goto_ra": self.active_target_ra,
                    "goto_dec": self.active_target_dec,
                    "goto_attempt": self.correction_count,
                }
            )
        logger.info(
            "MFNavis sync + GoTo %s/%s: sync RA %.4f Dec %.4f -> target "
            "RA %.4f Dec %.4f (error %.2f arcmin)",
            self.correction_count,
            self._max_gotos(),
            self.current_ra,
            self.current_dec,
            self.active_target_ra,
            self.active_target_dec,
            self.last_error_arcmin if self.last_error_arcmin is not None else -1.0,
        )

    def _begin_pulse_align(self, *, manual_approach: bool = False) -> None:
        """Approach on manual axes when requested, then finish with guide pulses."""
        if self.active_target_ra is None or self.active_target_dec is None:
            self._stop_with_error("pulse align target unavailable")
            return
        accuracy = self._final_accuracy_arcmin()
        self.manual_approach_active = manual_approach
        # Capture this before a manual retry clears the failed-pulse latch.
        acquisition = not self.pulse_alignment_unreliable
        if manual_approach:
            self.pulse_alignment_unreliable = False
        else:
            self._manual_trial = None
            self._slow_manual_steps = 0
        self.tracking_target_ra = self.active_target_ra
        self.tracking_target_dec = self.active_target_dec
        self._forward_to_mountcontrol(
            {
                "type": "toggle_guide_correction",
                "enabled": True,
                "target_ra": self.active_target_ra,
                "target_dec": self.active_target_dec,
                "accuracy_arcmin": accuracy,
                "goto_acquisition": acquisition,
                **({"goto_manual_approach": True} if manual_approach else {}),
            }
        )
        self.pulse_align_sent = True
        self.pulse_align_started_at = time.monotonic()
        self.pulse_align_progress = {}
        self.goto_timing.update(stage="pulse_align", pulse_started_wall=time.time())
        self.service_state = "running"
        self.phase = "pifinder_pulse_align"
        self.wait_reason = ""
        self.last_action = (
            "MFNavis manual approach started"
            if manual_approach
            else "MFNavis pulse align started"
        )
        self._update_goto_plan()
        if self.goto_plan is not None:
            self.goto_plan.update(
                {
                    "stage": "pifinder_pulse_align",
                    "pulse_accuracy_arcmin": accuracy,
                }
            )
        logger.info(
            "MFNavis pulse align: target RA %.4f Dec %.4f accuracy %.2f arcmin "
            "(error %.2f arcmin)",
            self.active_target_ra,
            self.active_target_dec,
            accuracy,
            self.last_error_arcmin if self.last_error_arcmin is not None else -1.0,
        )

    def _tick_pulse_align(self) -> None:
        if self.active_target_ra is None or self.active_target_dec is None:
            self._stop_with_error("pulse align target unavailable")
            return

        mount_status = self._mount_status_summary()
        if not mount_status.get("available"):
            self._stop_with_error("mount status unavailable during pulse align")
            return
        if self._mount_summary_reports_parked(mount_status):
            self._stop_with_error("mount parked during pulse align")
            return
        now = time.monotonic()
        if self._mount_summary_reports_motion(mount_status):
            if mount_status.get("manual_motion_origin") == "user":
                self._begin_manual_retarget()
                return
            self.pulse_align_started_at = now
            self.last_action = "waiting for mount motion"
            return
        correction_mode = mount_status.get("guide_correction_mode")
        if self.manual_approach_active and correction_mode == "manual_approach":
            self.pulse_align_started_at = now
            self.goto_timing["stage"] = "manual_approach"
        if (
            correction_mode in {"reacquire", "unsupported"}
            or self.pulse_alignment_unreliable
        ):
            self.pulse_alignment_unreliable = True
            pointing = self._refresh_pointing_status()
            current = self._pulse_solve_current(pointing, mount_status)
            if current is None:
                self.last_action = "waiting for fresh solve after correction"
                return
            # Stop using the failed actuator, not the user's correction task.
            # The solve above must be newer than the final pulse before SYNC.
            self._disable_pulse_align()
            self._evaluate_goto_arrival(current, measured=True)
            return
        if (
            str(mount_status.get("state", "")).strip().lower()
            == "guide_correction_failed"
            or mount_status.get("guide_correction_mode") == "failed"
        ):
            self._stop_with_error(
                str(mount_status.get("message") or "pulse align failed")
            )
            return

        pointing = self._refresh_pointing_status()
        current = self._pulse_solve_current(
            pointing, mount_status, require_finished=False
        )
        pulse_end = float(mount_status.get("guide_pulse_until_wall") or 0.0)
        observation_after = max(
            pulse_end, float(mount_status.get("guide_observation_after_wall") or 0.0)
        )
        if current is None:
            # Clouds and post-motion settling are recoverable waits. Never
            # complete or correct against an old/estimated coordinate.
            self.pulse_align_started_at = now
            self.last_action = "waiting for fresh solve during pulse alignment"
            return
        self.goto_timing.update(
            pulse_end_wall=pulse_end,
            pulse_solve_timestamp=current.get("timestamp"),
            pulse_evaluated_wall=time.time(),
        )

        # Only time out when usable solves are available but corrections have
        # stopped. Include pulses that completed between service ticks.
        if observation_after > time.time() - (now - self.pulse_align_started_at):
            self.pulse_align_started_at = now
        if now - self.pulse_align_started_at > MFNAVIS_PULSE_ALIGN_TIMEOUT_SECONDS:
            self._wait_to_retry_goto("pulse alignment stalled")
            return

        self.current_ra = self._finite_float(current.get("ra"))
        self.current_dec = self._finite_float(current.get("dec"))
        self.last_error_arcmin = self._target_error_arcmin(
            self.current_ra,
            self.current_dec,
            self.active_target_ra,
            self.active_target_dec,
            measured=True,
        )
        self._update_goto_plan()

        # The executor can hand off to timed pulses without a service restart.
        if self.manual_approach_active and correction_mode == "pulse":
            self.manual_approach_active = False
            self.goto_timing["stage"] = "pulse_align"
        if not self.manual_approach_active and self._pulse_approach_stalled(current):
            # Stop scheduling this ineffective pulse trial. Existing finite
            # pulses finish before the next tick may use a post-pulse SYNC.
            self.pulse_alignment_unreliable = True
            self._disable_pulse_align()
            self.last_action = (
                "pulse progress slow; waiting for solve for native correction"
            )
            logger.info(
                "Pulse approach made no useful progress in %.0fs; switching to native correction",
                MFNAVIS_PULSE_PROGRESS_WINDOW_SECONDS,
            )
            return

        # Live solves update progress while the executor replaces each axis's
        # PID pulse. Sync/GoTo transitions require an observation after stopping.
        # In particular, do not sync merely because a moving frame is on target.
        if time.time() < observation_after or current["timestamp"] < observation_after:
            self.last_action = (
                f"MFNavis pulse align live {self.last_error_arcmin:.1f} arcmin"
                if self.last_error_arcmin is not None
                else "MFNavis pulse align live"
            )
            return

        accuracy = self._final_accuracy_arcmin()
        if self.last_error_arcmin is not None and self.last_error_arcmin > (
            self._manual_approach_threshold_arcmin()
            if self.manual_approach_active
            else self._pulse_align_threshold_arcmin()
        ):
            self._disable_pulse_align()
            self._send_sync_and_goto(first=False)
            return
        pulse_end = float(mount_status.get("guide_pulse_until_wall") or 0.0)
        observation_after = max(
            pulse_end, float(mount_status.get("guide_observation_after_wall") or 0.0)
        )
        if (
            self.last_error_arcmin is not None
            and self.last_error_arcmin <= accuracy
            and self._is_recent_solve(current)
            and float(current.get("timestamp") or 0.0) >= observation_after
            and not self._mount_summary_reports_motion(mount_status)
        ):
            self._disable_pulse_align()
            self._send_final_sync_once()
            return

        self.last_action = (
            f"MFNavis pulse align {self.last_error_arcmin:.1f} arcmin"
            if self.last_error_arcmin is not None
            else "MFNavis pulse align"
        )

    def _pulse_approach_stalled(self, current: dict[str, Any]) -> bool:
        """Bound ineffective fine approach by distinct camera observations."""
        error = self.last_error_arcmin
        timestamp = self._finite_float(current.get("timestamp"))
        if error is None or timestamp is None:
            return False
        progress = self.pulse_align_progress
        if (
            not progress
            or timestamp - progress["last"] > MFNAVIS_SOLVE_ANCHOR_MAX_AGE_SECONDS
        ):
            self.pulse_align_progress = {
                "started": timestamp,
                "last": timestamp,
                "initial": error,
                "best": error,
                "samples": 1,
            }
            return False
        if timestamp <= progress["last"]:
            return False
        progress["last"] = timestamp
        progress["samples"] += 1
        progress["best"] = min(progress["best"], error)
        if timestamp - progress["started"] < MFNAVIS_PULSE_PROGRESS_WINDOW_SECONDS:
            return False
        stalled = (
            progress["samples"] >= 3
            and progress["best"] > self._final_accuracy_arcmin()
            and progress["initial"] - progress["best"]
            < max(0.25, self._final_accuracy_arcmin() * 0.25)
        )
        # Give a progressing approach another window; cloud gaps do not count
        # as a failed response and a successful arrival wins over this budget.
        self.pulse_align_progress = {
            "started": timestamp,
            "last": timestamp,
            "initial": error,
            "best": error,
            "samples": 1,
        }
        return stalled

    def _disable_pulse_align(self) -> None:
        self.manual_approach_active = False
        if self.pulse_align_sent:
            self._forward_to_mountcontrol(
                {"type": "toggle_guide_correction", "enabled": False}
            )
        self.pulse_align_sent = False
        self.pulse_align_started_at = 0.0

    def _tick_goto_wait(self) -> None:
        """Wait for the active sync + GoTo to finish, then branch on the error.

        Completion is decided by the mount motion flags plus a settle window
        (see _mount_summary_reports_motion): the GoTo is done once the mount
        reports no motion for MFNAVIS_FINAL_GOTO_SETTLE_SECONDS, and only after
        the same minimum settle since the command was sent. The arrival error is
        then measured from PointingCoordinateService and drives the branch:
        below the final accuracy -> final sync; within the near threshold ->
        pulse-guide fine alignment; otherwise -> another sync + GoTo (bounded).
        """
        if self.active_target_ra is None or self.active_target_dec is None:
            self._stop_with_error("MFNavis GoTo target unavailable")
            return

        mount_status = self._mount_status_summary()
        if not mount_status.get("available"):
            self._stop_with_error("mount status unavailable during GoTo")
            return
        if self._mount_summary_reports_parked(mount_status):
            self._stop_with_error("mount parked during GoTo")
            return

        if not self._verified_sync_goto_ready(mount_status, recovery=False):
            return

        now = time.monotonic()
        if now - self.final_goto_sent_at < MFNAVIS_FINAL_GOTO_SETTLE_SECONDS:
            return

        if self._mount_summary_reports_motion(mount_status):
            self.final_goto_idle_since = 0.0
            self.last_action = "waiting for INDI GoTo"
            return
        if not self._goto_idle_ready(mount_status):
            self.goto_timing["stage"] = "settling"
            return

        pointing = self._refresh_pointing_status()
        current = self._pulse_solve_current(pointing, mount_status) or {}
        if not self._is_fresh_arrival_solve(current):
            self._record_arrival_solve_wait(current)
            self.last_action = "waiting for solve anchor"
            return
        self.solve_anchor_wait_since = 0.0
        self._evaluate_goto_arrival(current)

    def _slow_manual_correction_due(
        self, mount: Optional[dict[str, Any]], timestamp: float, error: float
    ) -> bool:
        """Count executed steps across solve outages, never the outage itself."""
        previous = self._manual_trial
        self._manual_trial = (timestamp, error)
        if previous is None or not mount or self._slow_manual_retry_used:
            self._slow_manual_steps = 0
            return False
        started, initial = previous
        consumed = self._finite_float(mount.get("guide_last_solve_timestamp"))
        settled = self._finite_float(mount.get("guide_observation_after_wall"))
        if not (
            consumed is not None
            and settled is not None
            and self.goto_started_wall <= started <= consumed < settled <= timestamp
            and timestamp - consumed > MFNAVIS_SOLVE_ANCHOR_MAX_AGE_SECONDS
            and error
            > max(
                SLOW_APPROACH_MIN_ARCMIN,
                MFNAVIS_PULSE_ENTRY_ACCURACY_MULTIPLE * self._final_accuracy_arcmin(),
            )
            and error > initial * (1 - SLOW_APPROACH_MIN_PROGRESS)
            and mount.get("tracking_enabled") is True
            and not mount.get("manual_approach")
            and self.correction_count < self._max_gotos()
        ):
            self._slow_manual_steps = 0
            return False
        self._slow_manual_steps += 1
        if self._slow_manual_steps < 2:
            return False
        logger.info(
            "Slow manual GoTo approach: %.2f to %.2f arcmin in %.1fs; "
            "using one verified sync + GoTo",
            initial,
            error,
            timestamp - consumed,
        )
        self._slow_manual_retry_used = True
        return True

    def _evaluate_goto_arrival(
        self,
        current: dict[str, Any],
        *,
        measured: bool = True,
        recovered_mount: Optional[dict[str, Any]] = None,
    ) -> None:
        """Choose a correction from a verified, fresh post-motion solve."""
        completed = self.goto_timing.get("mount_completed_wall")
        self.goto_timing.update(
            stage="arrival",
            evaluated_wall=time.time(),
            solve_timestamp=current.get("timestamp"),
            solve_source=current.get("source"),
            solve_quality=current.get("quality"),
            post_stop_seconds=(time.time() - completed if completed else None),
        )
        logger.info("GoTo arrival timing: %s", self.goto_timing)
        self.current_ra = self._finite_float(current.get("ra"))
        self.current_dec = self._finite_float(current.get("dec"))
        self.last_error_arcmin = self._target_error_arcmin(
            self.current_ra,
            self.current_dec,
            self.active_target_ra,
            self.active_target_dec,
            measured=measured,
        )
        if self.last_error_arcmin is None:
            # A camera frame can arrive before startup location/time is ready.
            # Missing axis projection is a recoverable wait, not user cancel.
            self._wait_for_tracking_resume()
            self.last_action = "waiting for coordinate context to evaluate arrival"
            self.wait_reason = self.last_action
            return

        self._update_goto_plan()
        near_threshold_arcmin = self._pulse_align_threshold_arcmin()
        final_accuracy_arcmin = self._final_accuracy_arcmin()
        pulse_entry_arcmin = min(
            near_threshold_arcmin,
            manual_approach_pulse_entry(
                final_accuracy_arcmin, acquisition=not self.pulse_alignment_unreliable
            ),
        )
        goto_stalled = (
            self.previous_goto_error_arcmin is not None
            and self.last_error_arcmin
            >= self.previous_goto_error_arcmin - MFNAVIS_MIN_ERROR_IMPROVEMENT_ARCMIN
        )

        if self.last_error_arcmin <= final_accuracy_arcmin:
            # Already at final accuracy straight off the slew: skip pulse guide.
            self._send_final_sync_once()
            return
        if (
            self.last_error_arcmin <= self._manual_approach_threshold_arcmin()
            and self.last_error_arcmin > pulse_entry_arcmin
        ):
            # Only the solve-recovery path supplies the stopped mount and
            # a fresh optical observation newer than the last correction.
            if self._slow_manual_correction_due(
                recovered_mount, current["timestamp"], self.last_error_arcmin
            ):
                self._send_sync_and_goto(first=False)
                return
            self._begin_pulse_align(manual_approach=True)
            return
        if (
            not self.pulse_alignment_unreliable
            and self.last_error_arcmin <= near_threshold_arcmin
            and (
                self.last_error_arcmin <= pulse_entry_arcmin
                or goto_stalled
                or self.correction_count >= self._max_gotos()
            )
        ):
            # Prefer a short pulse finish. If another small native GoTo made
            # no useful progress, use the existing wider pulse capacity rather
            # than cycling against the mount's small-slew resolution forever.
            logger.info(
                "GoTo approach: pulse finish (error %.2f, entry %.2f arcmin; "
                "goto_stalled=%s)",
                self.last_error_arcmin,
                pulse_entry_arcmin,
                goto_stalled,
            )
            self._begin_pulse_align()
            return

        # Outside pulse entry, or pulses failed: correct in bounded batches.
        # A noisy observation must not discard an otherwise working target.
        max_gotos = self._max_gotos()
        if self.correction_count >= max_gotos:
            self._wait_to_retry_goto(f"GoTo batch complete ({max_gotos})")
            return
        if goto_stalled:
            logger.info("GoTo error did not improve; continuing with fresh solve")
        elif self.last_error_arcmin <= near_threshold_arcmin:
            logger.info(
                "GoTo approach: closing residual with native GoTo "
                "(error %.2f, pulse entry %.2f arcmin)",
                self.last_error_arcmin,
                pulse_entry_arcmin,
            )

        self._send_sync_and_goto(first=False)

    def _wait_to_retry_goto(self, reason: str) -> None:
        """Retain the target and require a new observation after a quiet pause."""
        self._disable_pulse_align()
        self.correction_count = 0
        self.previous_goto_error_arcmin = None
        self.sync_goto_request_id = None
        self.final_goto_sent_at = time.monotonic()
        self.final_goto_idle_since = self.final_goto_sent_at
        self.solve_anchor_required_after_wall = (
            time.time() + MFNAVIS_CORRECTION_RETRY_SECONDS
        )
        self.solve_anchor_wait_since = 0.0
        self.service_state = "running"
        self.phase = "pifinder_goto"
        self.wait_reason = ""
        self.last_action = "waiting for fresh solve before retry"
        self._update_goto_plan()
        logger.info("%s; retaining GoTo target for retry", reason)

    def _send_final_sync_once(self) -> None:
        self._user_goto_pending = False
        if self.final_sync_sent:
            return
        self._forward_to_mountcontrol(
            {
                "type": "sync",
                "ra": self.active_target_ra,
                "dec": self.active_target_dec,
                **self._sync_context(
                    "pifinder_final_sync", pointing_source="goto_target"
                ),
            }
        )
        self.final_sync_sent = True
        self._manual_trial = None
        self._slow_manual_steps = 0
        self.optical_arrival_confirmed = True
        # A fresh optical arrival establishes tracking's new baseline. Do not
        # turn an acquisition pulse failure into permanent small GoTo recovery.
        self.pulse_alignment_unreliable = False
        self.tracking_baseline_pending = True
        self.tracking_guide_active_sent = False
        self.goto_timing.update(stage="complete", completed_wall=time.time())
        self.tracking_target_ra = self.active_target_ra
        self.tracking_target_dec = self.active_target_dec
        self.service_state = "idle"
        self.phase = "complete"
        self.wait_reason = ""
        self.last_action = "MFNavis final sync complete"
        self._update_goto_plan()
        if self.goto_plan is not None:
            self.goto_plan.update(
                {
                    "stage": "complete",
                    "final_sync_ra": self.active_target_ra,
                    "final_sync_dec": self.active_target_dec,
                    "final_sync_sent": True,
                    "tracking_target_ra": self.tracking_target_ra,
                    "tracking_target_dec": self.tracking_target_dec,
                }
            )
        logger.info(
            "MFNavis GoTo complete; final sync target RA %.4f Dec %.4f "
            "error %.2f arcmin",
            self.active_target_ra,
            self.active_target_dec,
            self.last_error_arcmin if self.last_error_arcmin is not None else -1.0,
        )

    def _set_tracking_body(self, body: Optional[str]) -> None:
        # Only a GoTo carrying an object identity owns an ephemeris. The mount
        # can still report the previous frequency label after a manual move.
        self.tracking_body = (
            body.strip().upper() if isinstance(body, str) and body.strip() else None
        )
        self._body_session = uuid.uuid4().hex if self.tracking_body else None
        self._body_refresh_at = 0.0
        self.body_position_valid = False

    def _refresh_tracking_body(self) -> bool:
        """Follow a confirmed body's catalog direction without re-arming PID."""
        if not self.tracking_body or not self.optical_arrival_confirmed:
            return True
        now = time.monotonic()
        if now < self._body_refresh_at:
            return self.body_position_valid
        self._body_refresh_at = now + BODY_REFRESH_SECONDS
        try:
            from PiFinder.track_freq_policy import PLANET_MATCH_TOLERANCE_DEG
            from PiFinder.visual_tracking_target import TargetEphemeris

            ephemeris = TargetEphemeris(self.shared_state)
            target = ephemeris.resolve(
                self.tracking_target_ra,
                self.tracking_target_dec,
                body=self.tracking_body,
            )
            ra, dec = ephemeris.position(
                target, self.shared_state.datetime().timestamp()
            )
            if not (0 <= ra < 360 and -90 <= dec <= 90):
                raise ValueError("invalid body coordinates")
            step = self._angular_error_arcmin(target.ra, target.dec, ra, dec)
            if step is None or step > PLANET_MATCH_TOLERANCE_DEG * 60:
                raise ValueError("body position outside match tolerance")
        except Exception as exc:
            if (
                self.body_position_valid
                or self.tracking_guide_state != "waiting_ephemeris"
            ):
                logger.warning("Holding %s guide: %s", self.tracking_body, exc)
            self.body_position_valid = False
            return False

        self.body_position_valid = True
        self.active_target_ra, self.active_target_dec = ra, dec
        self.tracking_target_ra, self.tracking_target_dec = ra, dec
        if self.tracking_guide_active_sent:
            self._forward_to_mountcontrol(
                {
                    "type": "update_guide_target",
                    "body_session": self._body_session,
                    "target_ra": ra,
                    "target_dec": dec,
                }
            )
        return True

    def _aligned_pointing_confirmed(self) -> bool:
        solution = self.shared_state.solution()
        plate = getattr(solution, "alignment_projection", None) or {}
        pointing = self._refresh_pointing_status()
        current = pointing.get("current") or {}
        metadata = current.get("metadata") or {}
        expected: tuple[float, ...] = tuple(self.alignment_target_pixel or ())
        captured = self._finite_float(
            metadata.get("last_solve_success", current.get("timestamp"))
        )
        if (
            tuple(plate.get("target_pixel") or ()) != expected
            or tuple(metadata.get("target_pixel") or ()) != expected
            or not pointing.get("usable_for_goto")
            or not self._is_recent_solve(current)
            or captured is None
            or captured <= self.alignment_set_wall
        ):
            return False
        error = self._angular_error_arcmin(
            self._finite_float(metadata.get("unstabilized_ra", current.get("ra"))),
            self._finite_float(metadata.get("unstabilized_dec", current.get("dec"))),
            self.tracking_target_ra,
            self.tracking_target_dec,
        )
        return error is not None and error <= self._pulse_align_threshold_arcmin()

    def _tick_tracking_guide(self) -> None:
        previous_state = self.tracking_guide_state
        self._tick_tracking_guide_states()
        if self.tracking_guide_state != previous_state:
            logger.info(
                "Tracking guide %s -> %s (%s)",
                previous_state,
                self.tracking_guide_state,
                self.tracking_guide_last_action,
            )

    def _tick_tracking_guide_states(self) -> None:
        if self._hold_for_mount_limit():
            return
        if self.user_arrival_pending:
            self.tracking_guide_state = "waiting_solve"
            return
        if self.resume_pending:
            self.tracking_guide_state = "waiting_solve"
            self.tracking_guide_last_action = "retaining target for automatic resume"
            return
        from PiFinder.smooth_tracking_runtime import tick_policy

        if tick_policy(self):
            return
        if self.smooth_tracking_legacy_suspended:
            self.tracking_guide_state = "suspended"
            self.tracking_guide_last_action = "explicit legacy restart required"
            return
        # B4 mode gate (docs/mf_report/mf_field_test_20260724_analysis_ko.md): the
        # tracking guide is a mfnavis-mode feature. In indi_mount (or off)
        # mode the mount moves only on user-issued GoTo/manual/sync commands
        # and its own tracking -- no pulses, no disturbance recovery, no
        # auto sync. The Tracking Guide setting only has effect in mfnavis
        # mode.
        goto_method = str(self.config_values.get("indi_goto_method", "mfnavis"))
        if goto_method != "mfnavis":
            self._set_tracking_body(None)
            self._disable_tracking_guide(f"tracking guide inactive: {goto_method} mode")
            self._reset_tracking_recovery()
            self.tracking_target_ra = None
            self.tracking_target_dec = None
            self.manual_retarget_pending = False
            self.tracking_guide_state = "off"
            return

        enabled = bool(self.config_values.get("indi_tracking_guide_enabled", True))
        if not enabled:
            self._disable_tracking_guide("disabled in config")
            self._reset_tracking_recovery()
            self.tracking_guide_state = "off"
            return

        if self.tracking_target_ra is None or self.tracking_target_dec is None:
            self._disable_tracking_guide("no tracking target")
            self._reset_tracking_recovery()
            self.tracking_guide_state = "waiting_target"
            self.tracking_guide_last_action = "waiting for tracking target"
            return

        if self.alignment_target_pixel is not None:
            # The integrator immediately reprojects the old estimate onto the
            # new pixel. Wait for optical confirmation before any holdover,
            # guide pulse or recovery slew can undo the user's centring.
            if not self._aligned_pointing_confirmed():
                self._disable_tracking_guide("waiting for aligned pointing")
                self.tracking_guide_state = "settling"
                self.tracking_guide_last_action = "waiting for aligned pointing"
                return
            self.alignment_target_pixel = None

        if self.phase in {"native_pending", "native_goto", "native_tracking"}:
            self._disable_tracking_guide("mount native tracking during solve outage")
            self.tracking_guide_state = "native_tracking"
            return
        if self.phase in {"pifinder_goto", "pifinder_pulse_align", "manual_retarget"}:
            self._disable_tracking_guide(f"paused during {self.phase}")
            self._reset_tracking_recovery()
            self.tracking_guide_state = "paused"
            self.tracking_guide_last_action = f"paused during {self.phase}"
            return

        mount_status = self._mount_status_summary()
        if not mount_status.get("available"):
            if self.tracking_recovery_state == "manual_approach":
                self._end_tracking_near_recovery("mount status unavailable")
            self.tracking_guide_state = "waiting_mount"
            self.tracking_guide_last_action = "mount status unavailable"
            return
        if self._mount_summary_reports_parked(mount_status):
            self._disable_tracking_guide("mount parked")
            self._reset_tracking_recovery()
            self.tracking_guide_state = "paused"
            self.tracking_guide_last_action = "paused because mount is parked"
            return

        if (
            not self.tracking_guide_suspended
            and not self.manual_retarget_pending
            and not self._refresh_tracking_body()
        ):
            self._disable_tracking_guide("waiting for a valid body position")
            self.tracking_guide_error_arcmin = None
            self.tracking_guide_state = "waiting_ephemeris"
            return

        # Drive an in-progress sync + GoTo recovery to completion first, even
        # though the mount reports motion during its own recovery slew.
        if self.tracking_recovery_state == "goto_wait":
            self._tick_tracking_recovery_goto(mount_status)
            return

        if mount_status.get("tracking_enabled") is False:
            self._disable_tracking_guide("mount tracking off")
            self.tracking_recovery_state = "idle"
            self.tracking_guide_state = "paused"
            return

        if self.tracking_recovery_state == "manual_approach":
            if (
                self.tracking_guide_suspended
                or not self.config_values.get(
                    "indi_tracking_guide_goto_recovery_enabled", True
                )
                or self._mount_summary_reports_manual_motion(mount_status)
            ):
                self._disable_tracking_guide("near recovery canceled")
                self.tracking_recovery_state = "idle"
            else:
                self._tick_tracking_near_recovery(mount_status)
                return

        # Any other slew/manual motion (not our recovery) suspends correction.
        if self._mount_summary_reports_motion(mount_status):
            # User motion suspends correction and establishes a new target.
            self._disable_tracking_guide("mount motion")
            self.tracking_motion_ra = None
            self.tracking_motion_dec = None
            self.tracking_last_motion_at = time.monotonic()
            self.tracking_recovery_solve_after_wall = time.time()
            if self._mount_summary_reports_manual_motion(mount_status):
                self.manual_retarget_pending = True
                self.tracking_guide_state = "manual_move"
                self.tracking_guide_last_action = "manual move in progress"
            else:
                self.tracking_guide_state = "paused"
                self.tracking_guide_last_action = "paused during mount motion"
            return

        # Coordinate and its usability are decided by PointingCoordinateService;
        # Tracking Guide trusts usable_for_goto and makes no solve/IMU judgment,
        # with one exception: the recovery goto's SYNC anchor requires a fresh
        # solve (see the goto_threshold branch below).
        pointing = self._refresh_pointing_status()
        current = pointing.get("current") or {}
        if (
            self.optical_arrival_confirmed
            and not self.tracking_guide_suspended
            and not self._camera_solve_available(pointing)
        ):
            if self.pulse_alignment_unreliable:
                self._disable_tracking_guide("recovery waiting for fresh solve")
                self.tracking_guide_state = "waiting_coordinate"
                return
            self._enable_pulse_correction(self._final_accuracy_arcmin())
            self.tracking_guide_state = "solve_holdover"
            self.tracking_guide_last_action = "retaining residual correction and learned drift while waiting for solve"
            return
        metadata = current.get("metadata") or {}
        current_ra = self._finite_float(
            metadata.get("unstabilized_ra", current.get("ra"))
        )
        current_dec = self._finite_float(
            metadata.get("unstabilized_dec", current.get("dec"))
        )
        if (
            not pointing.get("usable_for_goto")
            or current_ra is None
            or current_dec is None
        ):
            self._disable_tracking_guide("pointing coordinate unavailable")
            self.tracking_guide_error_arcmin = None
            self.tracking_guide_state = "waiting_coordinate"
            self.tracking_guide_last_action = str(
                pointing.get("reason") or "pointing coordinate unavailable"
            )
            return

        self.tracking_guide_error_arcmin = self._target_error_arcmin(
            current_ra,
            current_dec,
            self.tracking_target_ra,
            self.tracking_target_dec,
            measured=True,
        )

        # Disturbance detection: while the scope is being moved, suspend all
        # correction and wait for it to stop. We treat BOTH a jump in the fused
        # coordinate AND the IMU's own motion flag as "moving". A hand-push
        # frequently pauses for a moment (the fused-coordinate delta dips below
        # the arcmin threshold) while the scope is clearly still being handled;
        # keying the settle window off the IMU motion flag as well keeps the
        # recovery slew from firing mid-interaction -- it holds off until the
        # scope is genuinely still (the operator's original "correct only once
        # movement stops" intent). The IMU flag alone is bounded by
        # TRACKING_IMU_QUIET_OVERRIDE_MULTIPLE, so residual micro-sway cannot
        # postpone recovery indefinitely.
        imu_moving = bool(
            ((pointing.get("imu") or {}).get("metadata") or {}).get("moving")
        )
        coordinate_moving = self._tracking_coordinate_moving(current_ra, current_dec)
        now = time.monotonic()
        if imu_moving:
            self.tracking_last_imu_motion_at = now

        settle_seconds = float(
            self.config_values.get("indi_tracking_guide_settle_seconds", 1.0)
        )
        coord_quiet = (
            now - self.tracking_last_motion_at
            if self.tracking_last_motion_at
            else settle_seconds
        )
        imu_quiet = (
            now - self.tracking_last_imu_motion_at
            if self.tracking_last_imu_motion_at
            else settle_seconds
        )
        ignore_imu_flag = (
            not coordinate_moving
            and coord_quiet >= settle_seconds * TRACKING_IMU_QUIET_OVERRIDE_MULTIPLE
        )
        if imu_moving and ignore_imu_flag and not self.tracking_imu_flag_overridden:
            self.tracking_imu_flag_overridden = True
            logger.info(
                "Tracking guide: IMU moving flag still set %.1fs after the "
                "coordinate went quiet; proceeding without it",
                coord_quiet,
            )
        if not imu_moving:
            self.tracking_imu_flag_overridden = False

        if coordinate_moving or (imu_moving and not ignore_imu_flag):
            self.tracking_recovery_solve_after_wall = time.time()
            self._disable_tracking_guide("scope moving")
            self.tracking_recovery_attempts = 0
            self.tracking_guide_recovery_mode = "none"
            self.tracking_guide_state = "disturbed"
            self.tracking_guide_last_action = (
                "suspended: coordinate moving"
                if coordinate_moving
                else "suspended: IMU moving"
            )
            return

        # Settle wait: the scope must stay still before we correct again. The
        # window is short (1 s default) for fast recovery; a pause between
        # pushes is still covered because the IMU moving flag keeps re-arming
        # the window while the scope is being handled.
        stable_for = coord_quiet if ignore_imu_flag else min(coord_quiet, imu_quiet)
        self.tracking_guide_settle_remaining = max(0.0, settle_seconds - stable_for)
        if stable_for < settle_seconds:
            self.tracking_guide_state = "settling"
            self.tracking_guide_last_action = (
                f"settling {self.tracking_guide_settle_remaining:.1f}s"
            )
            return

        # Manual re-target: a USER manual move ended and the coordinate settled.
        # Adopt the current coordinate as the new tracking target and hold it,
        # instead of recovering to the old target. Gated by config; when off,
        # clear the flag and fall through to the disturbance recovery bands
        # (which return to the original target).
        if self.manual_retarget_pending:
            self.manual_retarget_pending = False
            if self.tracking_guide_suspended:
                self.tracking_guide_suspended = False
                logger.info("Tracking guide suspension cleared; manual move ended")
            manual_retarget_enabled = bool(
                self.config_values.get(
                    "indi_tracking_guide_manual_retarget_enabled", True
                )
            )
            if manual_retarget_enabled:
                self.manual_retarget_count += 1
                self._set_tracking_body(None)
                self.tracking_target_ra = current_ra
                self.tracking_target_dec = current_dec
                self.active_target_ra = current_ra
                self.active_target_dec = current_dec
                self.goto_plan = None
                self.last_action = "target changed to manual position"
                self.tracking_guide_error_arcmin = 0.0
                self.pulse_alignment_unreliable = False
                self.tracking_recovery_attempts = 0
                self.tracking_near_recovery_attempts = 0
                self.tracking_guide_recovery_mode = "none"
                # Re-arm mount-control guide correction on the NEW target (disable
                # first forces _enable_pulse_correction to re-send with it).
                self._disable_tracking_guide("manual re-target")
                accuracy = self._final_accuracy_arcmin()
                self._enable_pulse_correction(accuracy)
                self.tracking_guide_state = "enabled"
                self.tracking_guide_last_action = (
                    f"re-targeted to manual position (#{self.manual_retarget_count})"
                )
                logger.info(
                    "Tracking guide manual re-target #%s: new target RA %.4f Dec %.4f",
                    self.manual_retarget_count,
                    current_ra,
                    current_dec,
                )
                return

        if self.tracking_guide_error_arcmin is None:
            self.tracking_guide_state = "waiting_coordinate"
            self.tracking_guide_last_action = "tracking error unavailable"
            return

        # User pause gate: no pulse or recovery correction while suspended.
        # Sits after motion/settle handling so a user manual move still arms
        # manual_retarget_pending and its completion lifts the suspension.
        if self.tracking_guide_suspended:
            self._disable_tracking_guide("suspended by user")
            self.tracking_recovery_attempts = 0
            self.tracking_guide_recovery_mode = "none"
            self.tracking_guide_state = "suspended"
            self.tracking_guide_last_action = "suspended until next GoTo or manual move"
            return

        goto_threshold_arcmin = (
            float(
                self.config_values.get("indi_tracking_guide_goto_threshold_deg", 0.25)
            )
            * 60.0
        )
        goto_recovery_enabled = bool(
            self.config_values.get("indi_tracking_guide_goto_recovery_enabled", True)
        )

        pulse_diverged = not self.tracking_baseline_pending and mount_status.get(
            "guide_correction_mode"
        ) in {"reacquire", "unsupported"}
        if pulse_diverged:
            if not self.pulse_alignment_unreliable:
                self.tracking_guide_active_sent = False
            self.pulse_alignment_unreliable = True
        if self.pulse_alignment_unreliable and self.optical_arrival_confirmed:
            recovered = self._pulse_solve_current(pointing, mount_status)
            if (
                recovered is not None
                and recovered["timestamp"] < self.tracking_recovery_solve_after_wall
            ):
                recovered = None
            recovered_error = (
                self._target_error_arcmin(
                    recovered["ra"],
                    recovered["dec"],
                    self.tracking_target_ra,
                    self.tracking_target_dec,
                    measured=True,
                )
                if recovered is not None
                else None
            )
            if (
                recovered_error is not None
                and recovered_error <= self._final_accuracy_arcmin()
            ):
                # Late pulses can finish the correction after the executor
                # requested recovery. A verified arrival is a new baseline,
                # even when no recovery GoTo had to be sent.
                self.pulse_alignment_unreliable = False
                self.tracking_baseline_pending = True
                self.tracking_guide_active_sent = False
                self.tracking_guide_error_arcmin = recovered_error
                self._enable_pulse_correction(self._final_accuracy_arcmin())
                self.tracking_guide_state = "enabled"
                self.tracking_guide_last_action = (
                    "pulse recovery resolved by fresh arrival"
                )
                self.tracking_recovery_attempts = 0
                self.tracking_near_recovery_attempts = 0
                self.tracking_recovery_retry_at = 0.0
                self.tracking_guide_recovery_mode = "pulse"
                return
        # The recovery starts with a mount SYNC, so the anchor must be a fresh
        # plate solve: an IMU estimate here can be degrees off and sends the
        # recovery slew far from the target (observed 2026-08-03: 13 deg misses
        # burning all 5 attempts). Same bounded wait as the pifinder GoTo loop.
        pulse_fallback = (
            self.pulse_alignment_unreliable
            and self.tracking_guide_error_arcmin > self._final_accuracy_arcmin()
        )
        if goto_recovery_enabled and (
            self.tracking_guide_error_arcmin > goto_threshold_arcmin or pulse_fallback
        ):
            recovery_current = self._pulse_solve_current(pointing, mount_status)
            if (
                recovery_current is None
                or not self._is_recent_solve(recovery_current)
                or recovery_current["timestamp"]
                < self.tracking_recovery_solve_after_wall
            ):
                if self.recovery_anchor_wait_since == 0.0:
                    self.recovery_anchor_wait_since = now
                if (
                    now - self.recovery_anchor_wait_since
                    < MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS
                ):
                    self.tracking_guide_state = "settling"
                    self._disable_tracking_guide("recovery waiting for solve anchor")
                    return
                wait_action = "recovery waiting: no fresh solve"
                if self.tracking_guide_last_action != wait_action:
                    logger.warning(
                        "No fresh solve anchor within %.0fs before recovery goto; "
                        "holding correction instead of using %s/%s coordinate",
                        MFNAVIS_SOLVE_ANCHOR_WAIT_SECONDS,
                        current.get("source"),
                        current.get("quality"),
                    )
                self._disable_tracking_guide(wait_action)
                self.tracking_guide_state = "waiting_coordinate"
                return
            self.recovery_anchor_wait_since = 0.0
            recovery_error = self._target_error_arcmin(
                recovery_current.get("ra"),
                recovery_current.get("dec"),
                self.tracking_target_ra,
                self.tracking_target_dec,
                measured=True,
            )
            if recovery_error is None:
                self._disable_tracking_guide("recovery waiting for valid solve")
                self.tracking_guide_state = "waiting_coordinate"
                return
            self.tracking_guide_error_arcmin = recovery_error
            if recovery_error <= self._final_accuracy_arcmin():
                self.tracking_baseline_pending = self.optical_arrival_confirmed
                self._enable_pulse_correction(self._final_accuracy_arcmin())
                self.tracking_guide_recovery_mode = "pulse"
                self.tracking_recovery_attempts = 0
                self.tracking_guide_state = "enabled"
                self.tracking_guide_last_action = "disturbance resolved on fresh solve"
                return
            if (
                self.optical_arrival_confirmed
                and recovery_error <= goto_threshold_arcmin
            ):
                if not self._mount_status_fresh(mount_status):
                    self._disable_tracking_guide(
                        "near recovery waiting for mount status"
                    )
                    self.tracking_guide_state = "waiting_mount"
                    return
                self._begin_tracking_near_recovery(recovery_current)
                return
            self._begin_tracking_recovery_goto(
                recovery_current["ra"], recovery_current["dec"]
            )
            return
        self.recovery_anchor_wait_since = 0.0

        if self.pulse_alignment_unreliable:
            if self.tracking_guide_error_arcmin <= self._final_accuracy_arcmin():
                self._disable_tracking_guide("target within tracking accuracy")
                self.tracking_guide_state = "enabled"
                return
            self._disable_tracking_guide(
                "holding near target; waiting for departure beyond GoTo threshold"
                if goto_recovery_enabled
                else "pulse correction unavailable; goto recovery disabled in config"
            )
            self.tracking_guide_recovery_mode = "none"
            self.tracking_guide_state = "failed"
            return

        # Within the recovery threshold, only timed pulses correct the target.
        accuracy = self._final_accuracy_arcmin()
        self._enable_pulse_correction(accuracy)
        self.tracking_recovery_attempts = 0
        self.tracking_guide_recovery_mode = "pulse"

        mount_state = str(mount_status.get("state", "")).strip().lower()
        if mount_state == "guide_correction_failed":
            self.tracking_guide_state = "failed"
            self.tracking_guide_last_action = str(
                mount_status.get("message") or "guide correction failed"
            )
        else:
            self.tracking_guide_state = "enabled"
            if self.tracking_guide_error_arcmin > goto_threshold_arcmin:
                self.tracking_guide_last_action = (
                    "large error; goto recovery off, bounded correction only"
                )

    def _begin_tracking_near_recovery(self, current: dict[str, Any]) -> None:
        if self.tracking_near_recovery_attempts >= TRACKING_GUIDE_MAX_NEAR_RECOVERIES:
            self._disable_tracking_guide("near recovery failed; new GoTo required")
            self.tracking_guide_state = "failed"
            return
        if time.monotonic() < self.tracking_recovery_retry_at:
            self.tracking_guide_state = "recovery_wait"
            self.tracking_guide_last_action = "waiting before next near recovery"
            return
        self._disable_tracking_guide("starting near recovery")
        self.tracking_near_recovery_started_wall = time.time()
        self.tracking_recovery_solve_after_wall = current["timestamp"]
        self._forward_to_mountcontrol(
            {
                "type": "toggle_guide_correction",
                "enabled": True,
                "target_ra": self.tracking_target_ra,
                "target_dec": self.tracking_target_dec,
                **({"body_session": self._body_session} if self._body_session else {}),
                "accuracy_arcmin": self._final_accuracy_arcmin(),
                "goto_manual_approach": True,
                "continue_on_solve_loss": False,
                "reset_convergence": True,
                "observation_after_wall": current["timestamp"],
            }
        )
        self.tracking_guide_active_sent = True
        self.tracking_near_recovery_attempts += 1
        self.tracking_guide_recovery_count += 1
        self.tracking_recovery_state = "manual_approach"
        self.tracking_guide_recovery_mode = "manual_approach"
        self.tracking_guide_state = "recovering_manual"
        self.tracking_guide_last_action = (
            f"near recovery {self.tracking_near_recovery_attempts}"
            f"/{TRACKING_GUIDE_MAX_NEAR_RECOVERIES}: manual approach then pulses"
        )

    def _end_tracking_near_recovery(self, reason: str) -> None:
        self._disable_tracking_guide(reason)
        self.tracking_recovery_state = "idle"
        self.tracking_recovery_retry_at = (
            time.monotonic() + MFNAVIS_CORRECTION_RETRY_SECONDS
        )
        self.tracking_recovery_solve_after_wall = time.time()
        self.tracking_guide_state = "failed"

    def _tick_tracking_near_recovery(self, mount: dict[str, Any]) -> None:
        if not self._mount_status_fresh(mount):
            self._end_tracking_near_recovery("near recovery lost mount status")
            return
        elapsed = time.time() - self.tracking_near_recovery_started_wall
        if elapsed > MFNAVIS_PULSE_ALIGN_TIMEOUT_SECONDS:
            self._end_tracking_near_recovery("near recovery timed out")
            return
        updated = self._finite_float(mount.get("updated"))
        if elapsed < MFNAVIS_FINAL_GOTO_SETTLE_SECONDS or (
            updated is not None and updated <= self.tracking_near_recovery_started_wall
        ):
            return
        if mount.get("guide_correction_mode") in {"failed", "reacquire", "unsupported"}:
            self._end_tracking_near_recovery(
                str(mount.get("message") or "near recovery did not converge")
            )
            return
        self.tracking_guide_state = "recovering_manual"
        if self._mount_summary_reports_motion(mount) or mount.get("manual_approach"):
            return
        pointing = self._refresh_pointing_status()
        current = self._pulse_solve_current(pointing, mount)
        if (
            current is None
            or current["timestamp"] <= self.tracking_near_recovery_started_wall
        ):
            self.tracking_guide_state = "waiting_coordinate"
            self.tracking_guide_last_action = (
                "near recovery waiting for post-motion solve"
            )
            return
        error = self._target_error_arcmin(
            current["ra"],
            current["dec"],
            self.tracking_target_ra,
            self.tracking_target_dec,
            measured=True,
        )
        self.tracking_guide_error_arcmin = error
        if error is None or error > self._final_accuracy_arcmin():
            return
        self.tracking_recovery_state = "idle"
        self.tracking_near_recovery_attempts = 0
        self.tracking_recovery_retry_at = 0.0
        self.tracking_motion_ra, self.tracking_motion_dec = (
            current["ra"],
            current["dec"],
        )
        self.tracking_recovery_solve_after_wall = current["timestamp"]
        self.pulse_alignment_unreliable = False
        self.tracking_baseline_pending = True
        self._enable_pulse_correction(self._final_accuracy_arcmin())
        self.tracking_guide_recovery_mode = "pulse"
        self.tracking_guide_state = "enabled"
        self.tracking_guide_last_action = (
            "near recovery complete; tracking correction resumed"
        )

    def _enable_pulse_correction(self, accuracy: float) -> None:
        target_changed = not self.tracking_guide_active_sent
        accuracy_changed = self.tracking_guide_accuracy_arcmin != accuracy
        reset_baseline = (
            self.tracking_baseline_pending and self.optical_arrival_confirmed
        )
        if target_changed or accuracy_changed or reset_baseline:
            self._forward_to_mountcontrol(
                {
                    "type": "toggle_guide_correction",
                    "enabled": True,
                    "target_ra": self.tracking_target_ra,
                    "target_dec": self.tracking_target_dec,
                    **(
                        {"body_session": self._body_session}
                        if self._body_session
                        else {}
                    ),
                    "accuracy_arcmin": accuracy,
                    "predictive_tracking": False,
                    "continue_on_solve_loss": self.optical_arrival_confirmed,
                    "observation_after_wall": self.tracking_recovery_solve_after_wall,
                    **({"reset_convergence": True} if reset_baseline else {}),
                }
            )
            self.tracking_guide_active_sent = True
            self.tracking_baseline_pending = False
            self.tracking_guide_accuracy_arcmin = accuracy
            self.tracking_guide_last_action = "guide correction enabled"

    def _tracking_coordinate_moving(
        self, current_ra: float, current_dec: float
    ) -> bool:
        motion_arcmin = float(
            self.config_values.get("indi_tracking_guide_motion_arcmin", 15.0)
        )
        previous_ra = self.tracking_motion_ra
        previous_dec = self.tracking_motion_dec
        self.tracking_motion_ra = current_ra
        self.tracking_motion_dec = current_dec
        if previous_ra is None or previous_dec is None:
            # First sample after acquisition; require a fresh settle window.
            self.tracking_last_motion_at = time.monotonic()
            return False
        delta = self._angular_error_arcmin(
            previous_ra, previous_dec, current_ra, current_dec
        )
        if delta is not None and delta >= motion_arcmin:
            self.tracking_last_motion_at = time.monotonic()
            return True
        return False

    def _tracking_target_altitude_deg(self) -> Optional[float]:
        """Current altitude of the tracking target, or None if not computable.

        Needs the shared-state location and datetime; without them (e.g. no
        GPS fix yet) the guard is skipped rather than blocking the guide.
        The result is cached briefly and keyed by the target coordinates so a
        freshly set target is never judged by a stale altitude.
        """
        if (
            self.shared_state is None
            or self.tracking_target_ra is None
            or self.tracking_target_dec is None
        ):
            return None

        cache = self._target_alt_cache
        now = time.monotonic()
        if (
            cache is not None
            and cache["ra"] == self.tracking_target_ra
            and cache["dec"] == self.tracking_target_dec
            and now - cache["t"] < TRACKING_TARGET_ALT_CACHE_SECONDS
        ):
            return cache["alt"]

        try:
            location = self.shared_state.location()
            dt = self.shared_state.datetime()
        except Exception:
            logger.debug("Could not read location/datetime", exc_info=True)
            return None
        if location is None or dt is None:
            return None

        try:
            sf_utils.set_location(location.lat, location.lon, location.altitude)
            alt, _az = sf_utils.radec_to_altaz(
                self.tracking_target_ra, self.tracking_target_dec, dt
            )
        except Exception:
            logger.debug("Target altitude computation failed", exc_info=True)
            return None

        alt_value = self._finite_float(alt)
        self._target_alt_cache = {
            "ra": self.tracking_target_ra,
            "dec": self.tracking_target_dec,
            "alt": alt_value,
            "t": now,
        }
        return alt_value

    def _abandon_tracking_target(self, reason: str) -> None:
        """Drop the tracking target and halt any in-flight recovery slew.

        Used when correcting toward the target would be wrong no matter what:
        the target set below the altitude limit, or the measured error is too
        large to be a physical disturbance. stop_movement aborts motion only;
        sidereal tracking stays on.
        """
        self.solve_fallback_armed = False
        self._forward_to_mountcontrol({"type": "stop_movement"})
        self._disable_tracking_guide(reason)
        self._reset_tracking_recovery()
        self._set_tracking_body(None)
        self.tracking_target_ra = None
        self.tracking_target_dec = None
        self._target_alt_cache = None
        self.tracking_guide_state = "failed"
        self.tracking_guide_last_action = reason
        logger.warning("Tracking guide target abandoned: %s", reason)

    def _begin_tracking_recovery_goto(
        self, current_ra: float, current_dec: float
    ) -> None:
        if self.tracking_recovery_attempts >= TRACKING_GUIDE_MAX_RECOVERY_GOTOS:
            self._disable_tracking_guide("waiting before next recovery batch")
            self.tracking_recovery_state = "idle"
            self.tracking_guide_recovery_mode = "goto"
            self.tracking_guide_state = "settling"
            now = time.monotonic()
            if not self.tracking_recovery_retry_at:
                self.tracking_recovery_retry_at = now + MFNAVIS_CORRECTION_RETRY_SECONDS
            if now < self.tracking_recovery_retry_at:
                return
            self.tracking_recovery_attempts = 0
            self.tracking_recovery_retry_at = 0.0

        self._disable_tracking_guide("starting goto recovery")
        self.sync_goto_request_id = uuid.uuid4().hex
        self._forward_to_mountcontrol(
            {
                "type": "sync_and_goto",
                "request_id": self.sync_goto_request_id,
                "sync_ra": current_ra,
                "sync_dec": current_dec,
                "ra": self.tracking_target_ra,
                "dec": self.tracking_target_dec,
                **self._sync_context("tracking_recovery", pointing_source="solve"),
                "motion_purpose": "correction",
            }
        )
        self.tracking_recovery_attempts += 1
        self.tracking_recovery_error_before_goto = self.tracking_guide_error_arcmin
        self.tracking_guide_recovery_count += 1
        self.tracking_recovery_state = "goto_wait"
        self.tracking_recovery_goto_sent_at = time.monotonic()
        self.tracking_recovery_goto_idle_since = 0.0
        self.tracking_recovery_solve_after_wall = 0.0
        self.tracking_guide_recovery_mode = "goto"
        self.tracking_guide_state = "recovering_goto"
        self.tracking_guide_last_action = (
            f"goto recovery {self.tracking_recovery_attempts}"
            f"/{TRACKING_GUIDE_MAX_RECOVERY_GOTOS}: sync+goto sent"
        )
        logger.info(
            "Tracking guide recovery %s/%s: sync RA %.4f Dec %.4f then GoTo "
            "RA %.4f Dec %.4f (error %.2f arcmin)",
            self.tracking_recovery_attempts,
            TRACKING_GUIDE_MAX_RECOVERY_GOTOS,
            current_ra,
            current_dec,
            self.tracking_target_ra,
            self.tracking_target_dec,
            self.tracking_guide_error_arcmin
            if self.tracking_guide_error_arcmin is not None
            else -1.0,
        )

    def _tick_tracking_recovery_goto(self, mount_status: dict[str, Any]) -> None:
        self.tracking_guide_state = "recovering_goto"
        if not self._verified_sync_goto_ready(mount_status, recovery=True):
            return
        now = time.monotonic()
        if (
            now - self.tracking_recovery_goto_sent_at
            < MFNAVIS_FINAL_GOTO_SETTLE_SECONDS
        ):
            self.tracking_guide_last_action = "recovery goto settling"
            return
        if self._mount_summary_reports_motion(mount_status):
            self.tracking_recovery_goto_idle_since = 0.0
            self.tracking_recovery_solve_after_wall = 0.0
            self.tracking_guide_last_action = "waiting for recovery goto"
            return
        if self.tracking_recovery_goto_idle_since == 0.0:
            completed = self._confirmed_goto_idle_wall(
                mount_status, self.tracking_recovery_goto_sent_at
            )
            self.tracking_recovery_goto_idle_since = now
            self.tracking_recovery_solve_after_wall = (
                completed if completed is not None else time.time()
            )
            if completed is None:
                return
        if (
            now - self.tracking_recovery_goto_idle_since
            < MFNAVIS_FINAL_GOTO_SETTLE_SECONDS
            and self._confirmed_goto_idle_wall(
                mount_status, self.tracking_recovery_goto_sent_at
            )
            is None
        ):
            return
        # INDI being idle does not make the last camera exposure a measurement
        # of arrival. Using its pre-slew error can kick a centered target out
        # again, either with a guide pulse or another sync + GoTo.
        pointing = self._refresh_pointing_status()
        current = self._pulse_solve_current(pointing, mount_status) or {}
        timestamp = self._finite_float(current.get("timestamp"))
        if (
            not self._is_recent_solve(current)
            or timestamp is None
            or timestamp < self.tracking_recovery_solve_after_wall
            or self._finite_float(current.get("ra")) is None
            or self._finite_float(current.get("dec")) is None
        ):
            self.tracking_guide_last_action = "waiting for post-recovery solve"
            return
        error = self._target_error_arcmin(
            current["ra"],
            current["dec"],
            self.tracking_target_ra,
            self.tracking_target_dec,
            measured=True,
        )
        if error is None:
            self.tracking_guide_last_action = "waiting for recovery coordinate context"
            return
        self.tracking_guide_error_arcmin = error
        pulse_entry = min(
            self._pulse_align_threshold_arcmin(),
            self._final_accuracy_arcmin() * MFNAVIS_PULSE_ENTRY_ACCURACY_MULTIPLE,
        )
        previous_error = self.tracking_recovery_error_before_goto
        stalled = (
            previous_error is not None
            and error >= previous_error - MFNAVIS_MIN_ERROR_IMPROVEMENT_ARCMIN
        )
        if (
            self.config_values.get("indi_tracking_guide_goto_recovery_enabled", True)
            and error > pulse_entry
            and (
                error > self._pulse_align_threshold_arcmin()
                or self.pulse_alignment_unreliable
                or not stalled
            )
        ):
            # A disturbance recovery uses the same short pulse finish as a
            # new GoTo. Do not hand a still-improving 9' residual to slow pulses.
            self._begin_tracking_recovery_goto(current["ra"], current["dec"])
            return
        # Recovery arrival is observed; re-baseline on the next tick. Preserve
        # the observation boundary for mount-control's independent solve read.
        self.tracking_recovery_state = "idle"
        self.tracking_motion_ra = current["ra"]
        self.tracking_motion_dec = current["dec"]
        self.tracking_last_motion_at = now
        self.tracking_guide_last_action = "recovery goto complete"
        if (
            self.optical_arrival_confirmed
            and error is not None
            and error <= pulse_entry
        ):
            # Only a verified recovery arrival can reopen a failed pulse trial;
            # a cloud gap or another tick cannot reset convergence on its own.
            self.pulse_alignment_unreliable = False
            self.tracking_baseline_pending = True
            self.tracking_guide_active_sent = False

    def _verified_sync_goto_ready(self, mount_status, *, recovery: bool) -> bool:
        if self.sync_goto_request_id is None:
            return True
        receipt = mount_status.get("sync_goto") or {}
        matches = receipt.get("request_id") == self.sync_goto_request_id
        state = receipt.get("state") if matches else None
        sent_at = (
            self.tracking_recovery_goto_sent_at if recovery else self.final_goto_sent_at
        )
        reason = str(receipt.get("reason") or "Mount sync verification failed")
        if state == "failed" or time.monotonic() - sent_at > 25.0:
            if state != "failed":
                reason = "No verified sync+GoTo acknowledgement"
            # A failed alignment must not lead to an automatic recovery retry
            # based on the same unconfirmed mount frame.
            if state == "failed" and reason.startswith(
                "Driver rejected waiting_sync_coordinates"
            ):
                self._sync_rejected_wall = time.time()
            self.tracking_guide_suspended = True
            self._disable_tracking_guide(reason)
            self._stop_with_error(reason)
            self.tracking_recovery_state = "idle"
            self.sync_goto_request_id = None
            return False
        if state != "goto_sent":
            if not recovery:
                self.goto_timing["stage"] = "waiting_sync"
                self.last_action = "waiting for mount sync verification"
            self.tracking_guide_last_action = "waiting for mount sync verification"
            return False
        actual_sent = self._finite_float(receipt.get("goto_sent_monotonic"))
        if actual_sent is None:
            return False
        if not recovery:
            self.goto_timing.update(
                stage="moving",
                goto_sent_wall=time.time() - (time.monotonic() - actual_sent),
            )
        if recovery:
            self.tracking_recovery_goto_sent_at = actual_sent
        else:
            self.final_goto_sent_at = actual_sent
        self.sync_goto_request_id = None
        return True

    def _reset_tracking_recovery(self) -> None:
        self.tracking_near_recovery_attempts = 0
        self.tracking_near_recovery_started_wall = 0.0
        self.tracking_recovery_error_before_goto = None
        self.recovery_anchor_wait_since = 0.0
        self.tracking_motion_ra = None
        self.tracking_motion_dec = None
        self.tracking_last_motion_at = 0.0
        self.tracking_last_imu_motion_at = 0.0
        self.tracking_imu_flag_overridden = False
        self.tracking_recovery_state = "idle"
        self.tracking_recovery_goto_sent_at = 0.0
        self.tracking_recovery_goto_idle_since = 0.0
        self.tracking_recovery_solve_after_wall = 0.0
        self.tracking_recovery_attempts = 0
        self.tracking_recovery_retry_at = 0.0
        self.tracking_guide_recovery_mode = "none"
        self.tracking_guide_recovery_count = 0
        self.tracking_guide_settle_remaining = None
        self.tracking_guide_error_arcmin = None
        self.manual_retarget_pending = False
        self.manual_retarget_count = 0

    def _disable_tracking_guide(self, reason: str) -> None:
        if self.tracking_recovery_state == "manual_approach":
            self.tracking_recovery_state = "idle"
        if self.tracking_guide_active_sent:
            self._forward_to_mountcontrol(
                {"type": "toggle_guide_correction", "enabled": False}
            )
        self.tracking_guide_active_sent = False
        self.tracking_guide_accuracy_arcmin = None
        self.tracking_guide_last_action = reason

    def _update_goto_plan(self) -> None:
        if self.goto_plan is None:
            return
        self.goto_plan.update(
            {
                "current_ra": self.current_ra,
                "current_dec": self.current_dec,
                "error_arcmin": self.last_error_arcmin,
                "correction_count": self.correction_count,
                "phase": self.phase,
            }
        )

    def _refresh_pointing_status(self) -> dict[str, Any]:
        self.pointing_status = self._load_pointing_status()
        return self.pointing_status

    def _pifinder_goto_block_reason(self) -> str:
        pointing = self._refresh_pointing_status()
        if not pointing.get("usable_for_goto"):
            if self._sync_rejected_wall is not None:
                return RECENT_SOLVE_REQUIRED
            return str(pointing.get("reason") or "pointing coordinate unavailable")

        mount_status = self._mount_status_summary()
        if not mount_status.get("available"):
            return "mount status unavailable"
        if self._mount_summary_reports_parked(mount_status):
            return "mount is parked"

        current = pointing.get("current") or {}
        if not self._is_recent_solve(current):
            return RECENT_SOLVE_REQUIRED
        if self._finite_float(current.get("ra")) is None:
            return "current RA unavailable"
        if self._finite_float(current.get("dec")) is None:
            return "current Dec unavailable"

        if self._sync_rejected_wall is not None:
            # Reinitialization can restore tracking but lose the coordinate
            # reference. Only a later plate on a ready mount may re-anchor it.
            if (
                not self._mount_status_fresh(mount_status)
                or self._mount_summary_reports_motion(mount_status)
                or mount_status.get("initial_location_sync_state") != "ready"
                or float(current["timestamp"]) <= self._sync_rejected_wall
            ):
                return RECENT_SOLVE_REQUIRED
            self._sync_rejected_wall = None
        return ""

    def _load_pointing_status(self) -> dict[str, Any]:
        try:
            with open(POINTING_STATUS_FILE, encoding="utf-8") as status_in:
                raw_status = json.load(status_in)
        except FileNotFoundError:
            return {
                "available": False,
                "fresh": False,
                "usable_for_goto": False,
                "reason": "pointing coordinate status file not found",
            }
        except (json.JSONDecodeError, OSError):
            logger.debug("Could not read pointing coordinate status", exc_info=True)
            return {
                "available": False,
                "fresh": False,
                "usable_for_goto": False,
                "reason": "pointing coordinate status unreadable",
            }

        updated = self._finite_float(raw_status.get("updated"))
        age_seconds = time.time() - updated if updated is not None else None
        fresh = (
            age_seconds is not None
            and age_seconds >= 0.0
            and age_seconds <= POINTING_STATUS_MAX_AGE_SECONDS
        )

        current = self._coordinate_sample_summary(raw_status.get("current"))
        solved = self._coordinate_sample_summary(raw_status.get("solved"))
        imu = self._coordinate_sample_summary(raw_status.get("imu"))
        mount = self._coordinate_sample_summary(raw_status.get("mount"))
        usable_for_goto = bool(
            fresh
            and current.get("valid")
            and current.get("ra") is not None
            and current.get("dec") is not None
            and not self._sample_reports_parked(current)
        )

        reason = ""
        if not fresh:
            reason = "pointing coordinate status is stale"
        elif not current.get("valid"):
            reason = str(current.get("reason") or "current coordinate invalid")
        elif self._sample_reports_parked(current):
            reason = "current coordinate comes from parked mount"

        return {
            "available": True,
            "fresh": fresh,
            "age_seconds": age_seconds,
            "usable_for_goto": usable_for_goto,
            "reason": reason,
            "selected_source": raw_status.get("selected_source"),
            "mode": raw_status.get("mode"),
            "weights": raw_status.get("weights") or {},
            "current": current,
            "solved": solved,
            "imu": imu,
            "mount": mount,
            "health": raw_status.get("health") or {},
            "updated": updated,
        }

    def _coordinate_sample_summary(self, sample: Any) -> dict[str, Any]:
        if not isinstance(sample, dict):
            return {"valid": False, "reason": "sample unavailable"}

        return {
            "valid": bool(sample.get("valid")),
            "source": sample.get("source"),
            "quality": sample.get("quality"),
            "ra": self._finite_float(sample.get("ra")),
            "dec": self._finite_float(sample.get("dec")),
            "alt": self._finite_float(sample.get("alt")),
            "az": self._finite_float(sample.get("az")),
            "reason": sample.get("reason") or "",
            "aligned": bool(sample.get("aligned")),
            "timestamp": self._finite_float(sample.get("timestamp")),
            "metadata": sample.get("metadata") or {},
        }

    def _sample_reports_parked(self, sample: dict[str, Any]) -> bool:
        metadata = sample.get("metadata")
        if not isinstance(metadata, dict):
            return False
        for key in ("park_state", "driver_mount_status"):
            raw = str(metadata.get(key, "")).strip().lower()
            if raw and "park" in raw and "unpark" not in raw:
                return True
        raw_mount_status = str(metadata.get("raw_mount_status", ""))
        return raw_mount_status.startswith("P")

    def _mount_summary_reports_parked(self, status: dict[str, Any]) -> bool:
        for key in ("park_state", "driver_mount_status"):
            raw = str(status.get(key, "")).strip().lower()
            if raw and "park" in raw and "unpark" not in raw:
                return True
        raw_mount_status = str(status.get("raw_mount_status", ""))
        return raw_mount_status.startswith("P")

    def _mount_summary_reports_motion(self, status: dict[str, Any]) -> bool:
        if bool(status.get("mount_motion_active")):
            return True
        if bool(status.get("goto_motion_active")):
            return True
        if status.get("manual_motion_direction"):
            return True
        state = str(status.get("state", "")).strip().lower()
        return any(token in state for token in ("slew", "goto", "moving", "motion"))

    def _mount_summary_reports_manual_motion(self, status: dict[str, Any]) -> bool:
        origin = str(status.get("manual_motion_origin", "")).strip().lower()
        if origin in {"guide_correction", "goto_approach"}:
            return False
        if origin == "user":
            return True
        # Backward compatibility for a mount-control process/status file from
        # before origin tagging: guide_correction is automatic; all other
        # explicit manual-direction reports came from user input.
        if str(status.get("state", "")).strip().lower() == "guide_correction":
            return False
        if status.get("manual_motion_direction"):
            return True
        return "manual_motion" in str(status.get("state", "")).strip().lower()

    def _target_error_arcmin(self, ra, dec, target_ra, target_dec, *, measured=False):
        separation = self._angular_error_arcmin(ra, dec, target_ra, target_dec)
        if separation is None or self.shared_state is None:
            return separation
        # Arrival/hold must also satisfy the actual LCD axes. Use its raw
        # aligned estimate rather than allowing the moving average to hide
        # a residual that the observer can still see on the push screen.
        if not measured:
            solution = self.shared_state.solution()
            if not solution or not solution.has_pointing():
                return separation
            aligned = solution.pointing.aligned.estimate
            ra, dec = aligned.RA, aligned.Dec
        errors = pointing_axis_errors(
            ra,
            dec,
            target_ra,
            target_dec,
            self.config_values.get("mount_type", "Alt/Az"),
            self.shared_state.location(),
            self.shared_state.datetime(),
        )
        if errors is None:
            return None
        return max(separation, *(abs(value) * 60.0 for value in errors))

    def _angular_error_arcmin(
        self,
        current_ra: Optional[float],
        current_dec: Optional[float],
        target_ra: Optional[float],
        target_dec: Optional[float],
    ) -> Optional[float]:
        if (
            current_ra is None
            or current_dec is None
            or target_ra is None
            or target_dec is None
        ):
            return None

        ra_a = math.radians(current_ra)
        dec_a = math.radians(current_dec)
        ra_b = math.radians(target_ra)
        dec_b = math.radians(target_dec)
        cos_sep = math.sin(dec_a) * math.sin(dec_b) + math.cos(dec_a) * math.cos(
            dec_b
        ) * math.cos(ra_a - ra_b)
        sep_deg = math.degrees(math.acos(max(-1.0, min(1.0, cos_sep))))
        return sep_deg * 60.0

    def _finite_float(self, value: Any) -> Optional[float]:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def _reload_config_if_needed(self) -> None:
        now = time.monotonic()
        if now - self.last_config_load < CONFIG_RELOAD_SECONDS:
            return

        cfg = config.Config()
        cfg.load_config()
        self.config_values = {
            "mount_type": cfg.get_option("mount_type", "Alt/Az"),
            "mount_control": bool(cfg.get_option("mount_control", False)),
            "indi_goto_method": str(cfg.get_option("indi_goto_method", "mfnavis")),
            "indi_goto_allow_unaligned_imu": bool(
                cfg.get_option("indi_goto_allow_unaligned_imu", False)
            ),
            "indi_tracking_guide_enabled": bool(
                cfg.get_option("indi_tracking_guide_enabled", True)
            ),
            "indi_pifinder_goto_near_threshold_deg": float(
                cfg.get_option("indi_pifinder_goto_near_threshold_deg", 1.0)
            ),
            "indi_pifinder_goto_max_gotos": int(
                cfg.get_option(
                    "indi_pifinder_goto_max_gotos", MFNAVIS_DEFAULT_MAX_GOTOS
                )
            ),
            "indi_goto_refine_accuracy_arcmin": float(
                cfg.get_option("indi_goto_refine_accuracy_arcmin", 1.0)
            ),
            "indi_tracking_guide_threshold_arcmin": float(
                cfg.get_option("indi_goto_refine_accuracy_arcmin", 1.0)
            ),
            "indi_tracking_guide_settle_seconds": float(
                cfg.get_option("indi_tracking_guide_settle_seconds", 1.0)
            ),
            "indi_tracking_guide_motion_arcmin": float(
                cfg.get_option("indi_tracking_guide_motion_arcmin", 15.0)
            ),
            "indi_tracking_guide_goto_recovery_enabled": bool(
                cfg.get_option("indi_tracking_guide_goto_recovery_enabled", True)
            ),
            "indi_tracking_guide_goto_threshold_deg": float(
                cfg.get_option("indi_tracking_guide_goto_threshold_deg", 0.25)
            ),
            "indi_tracking_guide_min_target_alt_deg": float(
                cfg.get_option(
                    "indi_tracking_guide_min_target_alt_deg",
                    TRACKING_TARGET_MIN_ALT_DEFAULT_DEG,
                )
            ),
            "indi_tracking_guide_manual_retarget_enabled": bool(
                cfg.get_option("indi_tracking_guide_manual_retarget_enabled", True)
            ),
        }
        if self.runtime_goto_method is not None:
            self.config_values["indi_goto_method"] = self.runtime_goto_method
        self.last_config_load = now

    def _mount_status_summary(self) -> dict[str, Any]:
        try:
            with open(MOUNT_STATUS_FILE, encoding="utf-8") as status_in:
                status = json.load(status_in)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {"available": False}

        return {
            "available": True,
            "state": status.get("state"),
            "message": status.get("message"),
            "updated": status.get("updated"),
            "device": status.get("device"),
            "connection_epoch": status.get("connection_epoch", -1),
            "initial_location_sync_state": status.get("initial_location_sync_state"),
            "alignment_min_altitude": status.get("alignment_min_altitude"),
            "alignment_max_altitude": status.get("alignment_max_altitude"),
            "park_state": status.get("park_state"),
            "driver_mount_status": status.get("driver_mount_status"),
            "raw_mount_status": status.get("raw_mount_status"),
            "tracking_enabled": status.get("tracking_enabled"),
            "mount_motion_active": status.get("mount_motion_active"),
            "goto_motion_active": status.get("goto_motion_active"),
            "goto_completed_wall": status.get("goto_completed_wall"),
            "goto_completion": status.get("goto_completion"),
            "manual_motion_direction": status.get("manual_motion_direction"),
            "manual_motion_origin": status.get("manual_motion_origin"),
            "last_user_motion_started_wall": status.get(
                "last_user_motion_started_wall"
            ),
            "last_user_motion_stopped_wall": status.get(
                "last_user_motion_stopped_wall"
            ),
            "last_user_tracking_stopped_wall": status.get(
                "last_user_tracking_stopped_wall"
            ),
            "guide_pulse_until_wall": status.get("guide_pulse_until_wall"),
            "guide_correction_mode": status.get("guide_correction_mode"),
            "manual_approach": status.get("manual_approach"),
            "guide_observation_after_wall": status.get("guide_observation_after_wall"),
            "guide_last_solve_timestamp": status.get("guide_last_solve_timestamp"),
            "target_ra": status.get("target_ra"),
            "target_dec": status.get("target_dec"),
            "sync_goto": status.get("sync_goto"),
            "motion_limit": status.get("motion_limit"),
            "motion_limit_ack": status.get("motion_limit_ack"),
        }

    def _status_payload(self) -> dict[str, Any]:
        return {
            "solve_fallback_armed": self.solve_fallback_armed,
            "solve_fallback_source": self.solve_fallback_source,
            "solve_fallback_since_wall": self.solve_fallback_since_wall,
            "service_state": self.service_state,
            "phase": self.phase,
            "goto_timing": dict(self.goto_timing),
            "wait_reason": self.wait_reason,
            "last_command": self.last_command,
            "resume_target": (
                {"ra": self.active_target_ra, "dec": self.active_target_dec}
                if (self.solve_fallback_armed or self.resume_pending)
                and not self.tracking_guide_suspended
                and self.active_target_ra is not None
                and self.active_target_dec is not None
                else None
            ),
            "resume_pending": self.resume_pending,
            "active_target_ra": self.active_target_ra,
            "active_target_dec": self.active_target_dec,
            "current_ra": self.current_ra,
            "current_dec": self.current_dec,
            "correction_count": self.correction_count,
            "final_sync_sent": self.final_sync_sent,
            "optical_arrival_confirmed": self.optical_arrival_confirmed,
            "pulse_alignment_unreliable": self.pulse_alignment_unreliable,
            "alignment_pending": bool(
                getattr(getattr(self, "alignment_dispatcher", None), "pending", None)
            ),
            "user_arrival_pending": self.user_arrival_pending,
            "tracking_target_ra": self.tracking_target_ra,
            "tracking_target_dec": self.tracking_target_dec,
            "tracking_body": self.tracking_body,
            "body_position_valid": self.body_position_valid,
            "manual_target_origin": self.manual_target_origin,
            "tracking_guide_state": self.tracking_guide_state,
            "tracking_guide_suspended": self.tracking_guide_suspended,
            "tracking_guide_active_sent": self.tracking_guide_active_sent,
            "tracking_guide_last_action": self.tracking_guide_last_action,
            "tracking_guide_error_arcmin": self.tracking_guide_error_arcmin,
            "tracking_guide_accuracy_arcmin": self.tracking_guide_accuracy_arcmin,
            "tracking_guide_recovery_mode": self.tracking_guide_recovery_mode,
            "tracking_guide_recovery_count": self.tracking_guide_recovery_count,
            "tracking_guide_manual_retarget_count": self.manual_retarget_count,
            "tracking_guide_settle_remaining": self.tracking_guide_settle_remaining,
            "goto_method": self.config_values.get("indi_goto_method", "mfnavis"),
            "tracking_guide_enabled": self.config_values.get(
                "indi_tracking_guide_enabled", True
            ),
            "last_error_arcmin": self.last_error_arcmin,
            "goto_plan": self.goto_plan,
            "last_action": self.last_action,
            "mountcontrol_queue_available": self.mountcontrol_queue is not None,
            "pointing": self._refresh_pointing_status(),
            "mount_status": self._mount_status_summary(),
            "config": self.config_values,
            "started": self.started_at,
            "updated": time.time(),
        }

    def _write_status(self, *, force: bool = False) -> None:
        if self.service_state == "error":
            # An intentional cancel is not an operational failure.
            if (
                self.last_action != "pending GoTo canceled"
                or "timed out" in self.wait_reason
            ):
                self.error_notifier.emit(
                    self.phase, self.wait_reason or self.last_action
                )
        elif self.tracking_guide_state == "failed":
            self.error_notifier.emit("tracking_failed", self.tracking_guide_last_action)
        now = time.monotonic()
        if not force and now - self.updated_at < STATUS_WRITE_SECONDS:
            return

        utils.create_path(utils.runtime_dir)
        payload = self._status_payload()
        from PiFinder.power import guide_mode, notify

        mode = guide_mode(
            dict(payload, initial_pending=self.initial_goto_deadline is not None)
        )
        if mode != getattr(self, "_power_mode", None):
            notify(self.shared_state, "guide", mode)
            self._power_mode = mode
        tmp_path = STATUS_FILE.with_name(f"{STATUS_FILE.name}.{os.getpid()}.tmp")
        with open(tmp_path, "w", encoding="utf-8") as status_out:
            json.dump(payload, status_out, indent=2, sort_keys=True)
            status_out.flush()
        tmp_path.replace(STATUS_FILE)
        self.updated_at = now


def run(
    service_queue: Queue,
    mountcontrol_queue: Optional[Queue],
    shared_state: Any,
    log_queue: Queue,
    alert_queue: Optional[Queue] = None,
) -> None:
    MultiprocLogging.configurer(log_queue)
    service = IndiGotoGuideService(
        service_queue, mountcontrol_queue, shared_state, alert_queue
    )
    service.run()
