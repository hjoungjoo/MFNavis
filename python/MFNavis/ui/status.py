#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module contains the UI Status class

"""

import shutil
import math
import time

import quaternion

from PiFinder.board_config import get_imu_mount
from PiFinder.pointing_model.imu_dead_reckoning import ImuDeadReckoning
from PiFinder.ui.base import GuideKeyMixin, UIModule, recent_status, mount_ready
from PiFinder.source_version import get_source_version
from PiFinder import calc_utils
from PiFinder import utils
from PiFinder.ui.ui_utils import TextLayouter, TextLayouterScroll, SpaceCalculatorFixed
from PiFinder.ui.layout import rows_below_titlebar

sys_utils = utils.get_sys_utils()


def _format_comms_age(seconds: float) -> str:
    """Age of the last GPS event, bucketed to stay within 5 characters.

    Seconds carry a decimal because that is the range where the number is
    doing the work (is it live, or a second stale?); past that only the order
    of magnitude matters.
    """
    seconds = max(0.0, seconds)
    if seconds < 99.95:
        return f"{seconds:.1f}s"
    if seconds < 6000:
        return f"{seconds / 60:.0f}m"
    return f"{seconds / 3600:.0f}h"


def _format_gps_comms(comms) -> str:
    """Render the comms row value from shared_state.gps_comms().

    A churning name with a near-zero age means events are flowing; a frozen
    name with a climbing age means the link died doing that; a ``?`` name
    means bytes arrived that we could not decode. See docs/ax/gps/CONTEXT.md.
    """
    if not comms:
        return "--"
    name, stamp = comms
    # Monotonic, because the GPS is what sets the wall clock and a wall-clock
    # age inverts the instant a fix lands. main.py takes the stamp with this
    # same process's clock; the age is time since main received the event.
    age = _format_comms_age(time.monotonic() - stamp)
    # NAV-TIMEGPS would not fit the 14-character value column; TIMEGPS does.
    if name.startswith("NAV-"):
        name = name[4:]
    return f"{name} {age}"


class UIStatus(GuideKeyMixin, UIModule):
    """
    Displays various status information
    """

    __title__ = "STATUS"
    pages: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("Overview", ("LAST SLV", "GPS", "MOUNT", "CAMERA", "IP", "CPU TMP", "POWER")),
        (
            "Camera",
            (
                "SENSOR",
                "EXPOS",
                "GAIN",
                "FPS",
                "SOLVE",
                "SUCCESS",
                "LAST SLV",
                "CAMERA",
            ),
        ),
        ("Mount", ("MOUNT", "LINK", "GOTO", "TRACK", "GUIDE", "ERROR", "RATE")),
        (
            "Position",
            (
                "RA/DEC",
                "AZ/ALT",
                "LAST SLV",
                "IMU",
                "IMU AGE",
                "IMU CAL",
                "IMU qw,qx",
                "IMU qy,qz",
                "T.ALT",
                "T.TILT",
                "T.HDG",
                "GPS",
                "GPS ALT",
                "GPS LCK",
                "GPS MSG",
                "LCL TM",
                "UTC TM",
            ),
        ),
        ("Network", ("WIFI", "IP", "SSID", "REMOTE")),
        ("Power", ("POWER", "CAMERA", "AWAKE", "REMOTE", "DIM", "OFF", "CPU TMP")),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.page = 0
        self._refresh_at = 0.0
        self._new_page = True
        self._last_capture = None
        self._draw_pos = (0, self.display_class.titlebar_height)
        self.spacecalc = SpaceCalculatorFixed(self.fonts.base.line_length)
        # Horizontal scrollers for values too long for their column (e.g. a long
        # IP address), keyed by status_dict key. Created lazily on overflow so
        # the value scrolls instead of being truncated off the right edge.
        self.value_scrollers = {}
        self.status_dict = {
            "LAST SLV": "--",
            "RA/DEC": "--",
            "AZ/ALT": "--",
            "WIFI": "--",
            "IP": "--",
            "SSID": "--",
            "IMU": "--",
            "IMU AGE": "--",
            "IMU CAL": "--",
            "IMU qw,qx": "--",
            "IMU qy,qz": "--",
            "T.ALT": "--",
            "T.TILT": "--",
            "T.HDG": "--",
            "GPS": "--",
            "GPS ALT": "--",
            "GPS LCK": "--",
            "GPS MSG": "--",
            "LCL TM": "--",
            "UTC TM": "--",
            "CPU TMP": "--",
        }

        wifi_mode = utils.read_wifi_mode()
        self.status_dict["WIFI"] = wifi_mode if wifi_mode else "--"

        self.last_temp_time = 0
        self.last_IP_time = 0
        self._q_imu2cam = None
        self._q_imu2cam_direction = None
        self.net = sys_utils.Network()
        self.text_layout = TextLayouter(
            "",
            draw=self.draw,
            color=self.colors.get(255),
            colors=self.colors,
            font=self.fonts.base,
            # As many base-font rows as fit below the title bar (9 on the 128
            # panel, more on taller displays).
            available_lines=rows_below_titlebar(self.display_class, gap=1).max_visible,
        )

    def update_status_dict(self):
        """
        Updates all the status dict values
        """
        power_status = getattr(self.shared_state, "power_status", lambda: None)()
        if isinstance(power_status, dict):
            self.status_dict["POWER"] = power_status["screen"]
            self.status_dict["CAMERA"] = power_status["camera"]
            self.status_dict["AWAKE"] = ",".join(power_status["reasons"]) or "--"
            self.status_dict["REMOTE"] = str(power_status["connections"])
        self._read_device_status()
        for key in ("LAST SLV", "RA/DEC", "AZ/ALT", "UTC TM", "LCL TM"):
            self.status_dict[key] = "--"
        if self.shared_state.solve_state():
            solution = self.shared_state.solution()

            # Time since last solve
            if solution.last_solve_success:
                time_since_solve = f"{time.time() - solution.last_solve_success:.1f}"
            else:
                time_since_solve = "--"
            # Number of matched stars
            if solution.is_camera_solve():
                stars_matched = solution.diagnostics.Matches
            else:
                stars_matched = "--"
            # Solve source
            source = solution.solve_source
            if source is None:
                solve_source = "-"
            elif source == "CAM":
                solve_source = "C"
            elif source == "CAM_FAILED":
                solve_source = "F"
            else:
                solve_source = str(source.value[0])
            # Collect togethers
            self.status_dict["LAST SLV"] = (
                time_since_solve + "s " + solve_source + f" {stars_matched: >2}"
            )

            # RA/DEC
            aligned = solution.pointing.aligned.estimate
            if aligned is None:
                self.status_dict["RA/DEC"] = "--/--"
            else:
                hh, mm, _ = calc_utils.ra_to_hms(aligned.RA)
                self.status_dict["RA/DEC"] = (
                    f"{hh:02.0f}h{mm:02.0f}m/{aligned.Dec :.2f}"
                )

            # AZ/ALT
            if solution.Az is None or solution.Alt is None:
                self.status_dict["AZ/ALT"] = "--/--"
            else:
                self.status_dict["AZ/ALT"] = (
                    f"{solution.Az : >6.2f}/{solution.Alt : >6.2f}"
                )

        imu = self.shared_state.imu()
        # IMU Status & reading
        if imu:
            if imu.quat is not None:
                usable = imu.is_usable()
                if not imu.sensor_healthy:
                    mtext = "Error"
                elif not imu.is_fresh():
                    mtext = "Stale"
                elif imu.moving:
                    mtext = "Moving"
                else:
                    mtext = "Static"
                self.status_dict["IMU"] = f"{mtext : >11}" + " " + str(imu.status)
                age = imu.age_seconds()
                self.status_dict["IMU AGE"] = f"{age:.2f}s" if age is not None else "--"
                cal = getattr(imu, "calibration_status", None)
                mode = getattr(imu, "fusion_mode", "")
                if cal:
                    self.status_dict["IMU CAL"] = (
                        f"{mode[:3].upper()} S{cal[0]} G{cal[1]} A{cal[2]} M{cal[3]}"
                    )
                else:
                    self.status_dict["IMU CAL"] = "--"

                self.status_dict["IMU qw,qx"] = f"{imu.quat.w:>.2f},{imu.quat.x : >.2f}"
                self.status_dict["IMU qy,qz"] = f"{imu.quat.y:>.2f},{imu.quat.z : >.2f}"
                tube = self._tube_attitude_degrees(imu.quat) if usable else None
                if tube is None:
                    self.status_dict["T.ALT"] = "--"
                    self.status_dict["T.TILT"] = "--"
                    self.status_dict["T.HDG"] = "--"
                else:
                    alt, tilt, hdg = tube
                    self.status_dict["T.ALT"] = f"{alt:+.1f}"
                    self.status_dict["T.TILT"] = f"{tilt:+.1f}"
                    self.status_dict["T.HDG"] = f"{hdg:.1f}"
        else:
            self.status_dict["IMU"] = "--"
            self.status_dict["IMU AGE"] = "--"
            self.status_dict["IMU CAL"] = "--"
            self.status_dict["IMU qw,qx"] = "--"
            self.status_dict["IMU qy,qz"] = "--"
            self.status_dict["T.ALT"] = "--"
            self.status_dict["T.TILT"] = "--"
            self.status_dict["T.HDG"] = "--"

        location = self.shared_state.location()
        sats = self.shared_state.sats()
        self.status_dict["GPS"] = [
            f"GPS {sats[0]}/{sats[1]}" if sats else "GPS 0/0",
            f"{location.lat:.2f}/{location.lon:.2f}",
        ]

        self.status_dict["GPS ALT"] = f"{location.altitude:.1f}m"
        last_lock = location.last_gps_lock
        self.status_dict["GPS LCK"] = last_lock if last_lock else "--"
        self.status_dict["GPS MSG"] = _format_gps_comms(self.shared_state.gps_comms())

        # use datetimes explictly converted to the timezone we want to print
        # datetime() can be in any timezone and time() will just ignore TZ
        utc_dt = self.shared_state.utc_datetime()
        local_dt = self.shared_state.local_datetime()
        if utc_dt:
            self.status_dict["UTC TM"] = utc_dt.time().isoformat()[:8]
        if local_dt:
            self.status_dict["LCL TM"] = local_dt.time().isoformat()[:8]

        # only update some things periodically....
        if time.time() - self.last_temp_time > 5:
            # temp
            self.last_temp_time = time.time()
            try:
                with open("/sys/class/thermal/thermal_zone0/temp", "r") as f:
                    raw_temp = int(f.read().strip())
                self.status_dict["CPU TMP"] = f"{raw_temp / 1000 : >13.1f}"
            except FileNotFoundError:
                self.status_dict["CPU TMP"] = "Error"

        if time.time() - self.last_IP_time > 20:
            self.last_IP_time = time.time()
            # IP address
            self.status_dict["IP"] = self.net.local_ip()
            if self.net.wifi_mode() == "AP":
                self.status_dict["SSID"] = self.net.get_ap_name()
            else:
                self.status_dict["SSID"] = self.net.get_connected_ssid()

    def _tube_attitude_degrees(self, imu_quat):
        """Gravity-referenced telescope-tube attitude from the IMU quaternion.

        Applies the IMU mounting rotation, then reports the tube
        boresight altitude/heading and the lateral tilt — the roll a spirit
        level laid across the tube would show. Unlike body-frame Euler angles
        these do not mix under pitch and stay finite near the zenith, so they
        can be cross-checked directly against a phone level/compass on the
        tube. Heading shares the IMU's relative yaw reference (no
        magnetometer), so only heading *changes* are meaningful.
        """
        try:
            imu_mount = get_imu_mount(self.config_object.get_option)
            if self._q_imu2cam is None or self._q_imu2cam_direction != imu_mount:
                self._q_imu2cam = ImuDeadReckoning._q_imu2cam(imu_mount)
                self._q_imu2cam_direction = imu_mount
            q = (imu_quat * self._q_imu2cam).normalized()
            bore = q * quaternion.quaternion(0, 0, 0, 1) * q.conj()
            lateral = q * quaternion.quaternion(0, 1, 0, 0) * q.conj()
        except (ValueError, ZeroDivisionError):
            return None
        if not all(math.isfinite(v) for v in (bore.z, bore.x, bore.y, lateral.z)):
            return None
        alt = math.degrees(math.asin(max(-1.0, min(1.0, bore.z))))
        hdg = math.degrees(math.atan2(bore.x, bore.y)) % 360.0
        tilt = math.degrees(math.asin(max(-1.0, min(1.0, lateral.z))))
        return alt, tilt, hdg

    def _read_device_status(self):
        mount = recent_status("mount_control_status.json")
        guide = recent_status("indi_goto_guide_status.json")
        solve = recent_status("solver_scheduling_status.json")
        error = guide.get("tracking_guide_error_arcmin")
        if error is None:
            error = guide.get("last_error_arcmin")
        md = self.shared_state.last_image_metadata() or {}
        exp = md.get("actual_exposure_us") or md.get("exposure_time")
        gain = md.get("actual_gain") or md.get("gain")
        seq, end = md.get("capture_sequence"), md.get("exposure_end")
        epoch = md.get("capture_epoch")
        fps = "--"
        if seq is not None and end:
            if self._last_capture:
                prev, stamp, prev_epoch = self._last_capture
                if epoch == prev_epoch and seq > prev and end > stamp:
                    fps = f"{(seq-prev)/(end-stamp):.1f}"
            self._last_capture = seq, end, epoch
        attempts = solve.get("recent_attempts")
        ms = solve.get("processing_ms")

        def flag(key):
            return {True: "On", False: "Off"}.get(mount.get(key), "--")

        self.status_dict.update(
            {
                "MOUNT": mount.get("state") or "--",
                "LINK": ("OK" if mount_ready(mount) else "Off") if mount else "--",
                "GOTO": guide.get("phase") or "--",
                "TRACK": flag("tracking_enabled"),
                "GUIDE": flag("guide_correction_enabled"),
                "ERROR": f"{error:.2f}'" if isinstance(error, (float, int)) else "--",
                "RATE": mount.get("manual_slew_rate", "--"),
                "SENSOR": self.shared_state.camera_type(),
                "EXPOS": f"{exp/1000:.2f}ms"
                if isinstance(exp, (float, int)) and end
                else "--",
                "GAIN": f"{gain:.1f}" if isinstance(gain, (float, int)) else "--",
                "FPS": fps,
                "SOLVE": f"{ms:.0f}ms" if ms is not None else "--",
                "SUCCESS": f"{solve['recent_accepted']/attempts:.0%} ({attempts})"
                if attempts
                else "--",
                "DIM": self.config_object.get_option("sleep_timeout"),
                "OFF": self.config_object.get_option("screen_off_timeout"),
            }
        )

    def key_right(self):
        self.page = (self.page + 1) % len(self.pages)
        self._new_page = True

    def key_left(self):
        if not self.page:
            return True
        self.page -= 1
        self._new_page = True
        return False

    def update(self, force=False):
        # Keep scrolling responsive without polling sensors at the display rate.
        if time.monotonic() >= self._refresh_at:
            self.update_status_dict()
            self._refresh_at = time.monotonic() + 1
        title, keys = self.pages[self.page]
        self.title = title
        self.clear_screen()
        lines = [self._render_row(k, self.status_dict.get(k, "--")) for k in keys]
        self.text_layout.set_text("\n".join(lines), reset_pointer=self._new_page)
        self._new_page = False
        self.text_layout.draw(pos=self._draw_pos)
        return self.screen_update()

    def _render_row(self, k, v) -> str:
        """
        Render one status row as ``key`` followed by its value.

        The value is justified into its column with SpaceCalculatorFixed when it
        fits, or rendered through a per-row horizontal scroller (see
        _scrolled_value) when it overflows, so long values (a long IP address or
        SSID) stay readable instead of being truncated. The scroller is dropped
        again as soon as the value fits, so a row flips between static and
        scrolling as its value changes.
        """
        key = f"{k:<7}"
        if isinstance(v, list):
            # Rows with a runtime-computed label (e.g. GPS, whose label embeds
            # the live satellite count) carry [label, value] and supply their
            # own label instead of the padded dict key.
            key = v[0]
            v = v[1]
        value = str(v)
        field = self.spacecalc.width - len(key)
        if 0 < field < len(value):
            return key + self._scrolled_value(k, value, field)
        self.value_scrollers.pop(k, None)
        _, result = self.spacecalc.calculate_spaces(key, v, empty_if_exceeds=False)
        return result

    def _scrolled_value(self, row_key: str, value: str, field: int) -> str:
        """
        Return a `field`-wide window of `value` that advances each frame so a
        long value scrolls horizontally within its column. Reuses one
        TextLayouterScroll per row, recreated when the value or column width
        changes.
        """
        scroller = self.value_scrollers.get(row_key)
        if scroller is None or scroller.text != value or scroller.width != field:
            scroller = TextLayouterScroll(
                value,
                draw=self.draw,
                color=self.colors.get(255),
                font=self.fonts.base,
                width=field,
                scrollspeed=TextLayouterScroll.MEDIUM,
            )
            self.value_scrollers[row_key] = scroller
        scroller.layout()
        return scroller.object_text[0] if scroller.object_text else value[:field]

    def key_up(self):
        self.text_layout.previous()

    def key_down(self):
        self.text_layout.next()


class UISystemInfo(UIStatus):
    """Read-only board and storage information."""

    pages = (
        ("Information", ("VERSION", "COMMIT", "BOARD", "SENSOR", "FREE", "TOTAL")),
    )

    def update_status_dict(self):
        source = get_source_version()
        self.status_dict.update(
            {
                "VERSION": source["version"],
                "COMMIT": (source["git_commit"] or "--")[:8],
                "BOARD": self.config_object.get_option("board_mode") or "legacy",
                "SENSOR": self.shared_state.camera_type(),
            }
        )
        try:
            usage = shutil.disk_usage(utils.data_dir)
            self.status_dict["FREE"] = f"{usage.free/2**30:.1f} GiB"
            self.status_dict["TOTAL"] = f"{usage.total/2**30:.1f} GiB"
        except OSError:
            self.status_dict.update(FREE="--", TOTAL="--")
