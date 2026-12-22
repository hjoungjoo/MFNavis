"""Pace new optical attempts without delaying camera, IMU or mount control."""

from __future__ import annotations

import math


class SolverCadence:
    """A0 only. Monotonic deadlines, wall time for camera and status timestamps."""

    def __init__(self):
        self.skipped = 0
        self.last_attempt = None
        self.attempt_gap = None
        self.reset()

    def reset(self, reason="acquiring"):
        self.reason = reason
        self.interval = 0.0
        self.key = None
        self.stable_since = None
        self.last_success = None
        self.last_exposure = None

    def _plan(self, now, wall, activity, mount, guide, mode):
        reasons = set(activity["reasons"])
        allowed = {"activity", "disabled", "remote", "tracking"}
        if (
            activity["guide"] in ("slew", "waiting") or activity["motion"] == "slew"
        ) and (
            activity["motion"] != "manual"
            and not reasons - allowed - {"slew", "waiting"}
        ):
            return ("goto", activity["guide"], activity["motion"]), 0.5, "goto"
        if (
            not activity["guide"]
            and not activity["motion"]
            and not mount.get("guide_correction_enabled")
        ):
            if not reasons - {"activity", "disabled", "local", "livecam", "remote"}:
                if "livecam" in reasons or activity.get("view") in {
                    "UIChart",
                    "UIObjectDetails",
                }:
                    return ("chart",), 1.0, "chart"
                if "remote" in reasons and "local" not in reasons:
                    return ("remote",), 1.0, "remote"
                if "local" not in reasons:
                    return ("menu",), 2.0, "menu"
            return None
        if set(activity["reasons"]) - allowed or activity["motion"] in (
            "manual",
            "slew",
        ):
            return None
        if (
            activity["guide"] != "tracking"
            or guide.get("tracking_guide_state") != "enabled"
            or not guide.get("optical_arrival_confirmed")
            or guide.get("tracking_guide_suspended")
            or guide.get("resume_pending")
            or guide.get("user_arrival_pending")
            or not 0 <= wall - float(guide["updated"]) <= 3
            or mount.get("guide_correction_mode") != "complete"
            or mount.get("guide_correction_enabled") is not True
            or mount.get("tracking_enabled") is not True
            or mount.get("connection_established") is not True
            or not 0 <= wall - float(mount["updated"]) <= 5
            or not 0 <= wall - float(mount["guide_last_solve_timestamp"]) <= 5
            or not float(mount["guide_pulse_until_wall"]) <= wall
        ):
            return None

        ra, dec = (
            float(guide["tracking_target_ra"]),
            float(guide["tracking_target_dec"]),
        )
        if not (
            0 <= ra < 360
            and -90 <= dec <= 90
            and ra == mount["guide_correction_target_ra"]
            and dec == mount["guide_correction_target_dec"]
        ):
            return None
        # Require agreement between the controller and the guide service.
        # The latter also accounts for the individual display axes.
        accuracy = float(guide["tracking_guide_accuracy_arcmin"])
        error = float(guide["tracking_guide_error_arcmin"])
        if not (
            math.isfinite(accuracy)
            and accuracy > 0
            and 0 <= error <= min(0.5, accuracy / 2)
        ):
            return None
        key = ("tracking", ra, dec, accuracy, mount.get("connection_epoch"))
        elapsed = now - self.stable_since if self.stable_since is not None else 0
        if mode == "extended" and elapsed >= 120:
            return key, 3.0, "long_tracking"
        if elapsed >= 30:
            return key, 2.0, "stable_tracking"
        return key, 1.0, "confirming"

    def due(self, now, wall, *, activity, mount, guide, priority=False, mode="auto"):
        """On uncertainty run at full speed and require new evidence to slow down."""
        plan = None
        if not priority and mode in ("auto", "extended") and activity:
            try:
                plan = self._plan(now, wall, activity, mount, guide, mode)
            except (KeyError, TypeError, ValueError, OverflowError):
                # Partial status during a worker restart must not block a solve.
                pass
        if plan is None:
            self.reset("priority" if priority else "full")
        else:
            key, interval, reason = plan
            if (
                key != self.key
                or self.last_success is None
                or not 0 <= now - self.last_success <= 5
                or not 0 <= wall - self.last_exposure <= 5
            ):
                self.reset()
                self.key = key
            else:
                self.reason, self.interval = reason, interval
                if self.last_attempt is not None and now - self.last_attempt < interval:
                    self.skipped += 1
                    return False
        self.attempt_gap = (
            None if self.last_attempt is None else now - self.last_attempt
        )
        self.last_attempt = now
        return True

    def observe(self, result, now, wall):
        """Only fresh, independent successful exposures count toward stability."""
        if self.key is None:
            return
        try:
            exposure = float(result.last_solve_success)
            if (
                result.last_solve_attempt != exposure
                or not 0 <= wall - exposure <= 5
                or not result.diagnostics.Matches >= 7
                or (
                    self.last_exposure is not None
                    and not 0 < exposure - self.last_exposure <= 5
                )
            ):
                self.reset("quality")
                return
            if self.key[0] == "tracking":
                from PiFinder.mountcontrol_indi import radec_separation_arcmin

                _, ra, dec, accuracy, _ = self.key
                observed = result.aligned
                if not (
                    math.isfinite(observed.RA)
                    and math.isfinite(observed.Dec)
                    and radec_separation_arcmin(observed.RA, observed.Dec, ra, dec)
                    <= min(0.5, accuracy / 2)
                ):
                    self.reset("departure")
                    return
                if self.stable_since is None:
                    self.stable_since = now
            self.last_success = now
            self.last_exposure = exposure
        except (AttributeError, TypeError, ValueError, OverflowError):
            self.reset("quality")

    def status(self, now):
        return {
            "reason": self.reason,
            "interval_s": self.interval,
            "attempt_gap_s": None
            if self.attempt_gap is None
            else round(self.attempt_gap, 3),
            "stable_s": round(now - self.stable_since, 2)
            if self.stable_since is not None
            else 0.0,
            "skipped_frames": self.skipped,
        }
