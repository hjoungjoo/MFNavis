#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module contains the shared state
object.
"""

import time
import datetime
import pickle
import pytz
import threading
import uuid
from PiFinder import config
from PiFinder.power import PowerPolicy
import logging
from typing import Any, List
from PiFinder.composite_object import CompositeObject
from PiFinder.types.positioning import PointingEstimate
from typing import Optional
from dataclasses import dataclass, asdict
import json
from timezonefinder import TimezoneFinder

logger = logging.getLogger("SharedState")


@dataclass
class _SkySafariAlignment:
    request_id: str
    scope: tuple


class RecentCompositeObjectList(list):
    """keeps the recent list of composite_objects,
    handling duplicates"""

    def __init__(self):
        super().__init__()

    def append(self, item: CompositeObject) -> None:
        # Remove the item if it's already in the list
        try:
            super().remove(item)
        except ValueError:
            pass

        # Add the item to the end of the list
        super().append(item)

    def __iter__(self):
        return super().__iter__()

    def __repr__(self) -> str:
        return f"RecentList({super().__repr__()})"

    def __str__(self) -> str:
        return super().__str__()


class UIState:
    def __init__(self):
        self.__observing_list = []
        self.__recent = RecentCompositeObjectList()
        self.__target = None
        self.__message_timeout = 0
        self.__hint_timeout = 0
        self.__show_fps = False
        self.__push_camera_zoom_level = 0  # RAM only; shared across pushed targets.
        # Set to true when an object is pushed
        # to the recent list from the pos_server
        # proccess (i.e. skysafari goto).  Used
        # to jump from object list to object details
        self.__new_pushto = False

    def observing_list(self):
        return self.__observing_list

    def set_observing_list(self, v):
        self.__observing_list = v

    def recent_list(self) -> List[CompositeObject]:
        return list(reversed(self.__recent))

    def add_recent(self, v: CompositeObject):
        self.__recent.append(v)

    def set_new_pushto(self, v: bool):
        self.__new_pushto = v

    def new_pushto(self) -> bool:
        return self.__new_pushto

    def target(self):
        return self.__target

    def set_target(self, v):
        self.__target = v

    def message_timeout(self):
        return self.__message_timeout

    def set_message_timeout(self, v):
        self.__message_timeout = v

    def hint_timeout(self):
        return self.__hint_timeout

    def set_hint_timeout(self, v):
        self.__hint_timeout = v

    def show_fps(self):
        return self.__show_fps

    def set_show_fps(self, v: bool):
        self.__show_fps = v

    def push_camera_zoom_level(self) -> int:
        return self.__push_camera_zoom_level

    def set_push_camera_zoom_level(self, level: int):
        self.__push_camera_zoom_level = max(0, min(2, int(level)))

    def __str__(self):
        return str(
            {
                "recent": self.__recent,
                "hint_timeout": self.__hint_timeout,
                "show_fps": self.__show_fps,
                "observing_list": self.__observing_list,
                "target": self.__target,
                "message_timeout": self.__message_timeout,
            }
        )

    def __repr__(self):
        return self.__str__()


"""
Example shared_state object:

SharedStateObj(
    power_state=1,
    solve_state=True,
    solution=PointingEstimate(
        pointing=PointingMatrix(
            camera=PointingAxis(
                solve=Pointing(RA=22.866, Dec=15.347, Roll=306.295),
                estimate=Pointing(RA=22.866, Dec=15.347, Roll=306.295),
            ),
            aligned=PointingAxis(
                solve=Pointing(RA=22.866, Dec=15.347, Roll=306.295),
                estimate=Pointing(RA=22.866, Dec=15.347, Roll=306.295),
            ),
        ),
        imu_anchor=<quaternion>,
        Alt=None, Az=None,
        solve_source=SolveSource.CAMERA,
        estimate_time=1695297930.5532792,
        constellation='Psc',
        diagnostics=SolveDiagnostics(Matches=12, RMSE=21.99, FOV=10.20, ...),
        alignment=AlignmentResult(x_target=None, y_target=None),
    ),
    imu=ImuSample(quat=<quaternion>, timestamp=1695297930.55, status=3, moving=False),
    location=Location(lat=59.05, lon=7.99, altitude=151.4, source='GPS', ...),
    datetime=None,
    screen=<PIL.Image.Image image mode=RGB size=128x128 at 0xE693C910>,
    target_pixel=[305.697, 351.944]
)
"""


@dataclass
class SQM:
    """
    Sky Quality Meter - represents the sky brightness measurement.
    """

    value: float = 20.15  # mag/arcsec² - default typical dark sky value
    source: str = "None"  # "None", "Radiometer", "Manual", legacy "Calculated"
    last_update: Optional[str] = None  # ISO timestamp of last update

    def __str__(self):
        return (
            f"SQM(value={self.value:.2f} mag/arcsec², "
            f"source={self.source}, "
            f"last_update={self.last_update or 'Never'})"
        )

    def to_dict(self):
        """Convert the SQM object to a dictionary."""
        return asdict(self)

    def to_json(self):
        """Convert the SQM object to a JSON string."""
        return json.dumps(self.to_dict())

    @classmethod
    def from_dict(cls, data):
        """Create an SQM object from a dictionary."""
        return cls(**data)

    @classmethod
    def from_json(cls, json_str):
        """Create an SQM object from a JSON string."""
        data = json.loads(json_str)
        return cls.from_dict(data)


@dataclass
class Location:
    """
    the location of the observer, lat/lon/altitude and the source of the data.
    """

    lat: float = 0.0
    lon: float = 0.0
    altitude: float = 0.0
    source: str = "None"
    lock: bool = False  # lock means: we received a good enough location, not a GPS Fix
    lock_type: int = 0  # limited, basic, accurate, precise
    error_in_m: float = 0.0
    timezone: Optional[str] = "UTC"
    last_gps_lock: Optional[str] = None

    def __str__(self):
        return (
            f"Location(lat={self.lat:.6f}, "
            f"lon={self.lon:.6f}, "
            f"alt={self.altitude:.1f}m, "
            f"source={self.source}, "
            f"error={self.error_in_m:.1f}m, "
            f"lock={'Yes' if self.lock else 'No'} "
            f"lock_type={self.lock_type}, "
            f"{f', tz={self.timezone}' if self.timezone else ''}"
            f"{f', last_lock={self.last_gps_lock}' if self.last_gps_lock else ''})"
        )

    @staticmethod
    def make_fix(
        lat: float, lon: float, altitude: float = 0, source: str = "MANUAL"
    ) -> tuple:
        """Build a GPS fix message tuple for the gps_queue."""
        return (
            "fix",
            {
                "lat": lat,
                "lon": lon,
                "altitude": altitude,
                "error_in_m": 0,
                "source": source,
                "lock": True,
                "lock_type": 2,
            },
        )

    def reset(self):
        self.lat = 0.0
        self.lon = 0.0
        self.altitude = 0.0
        self.source = "None"
        self.lock = False
        self.lock_type = 0
        self.error_in_m = 0
        self.timezone = "UTC"
        self.last_gps_lock = None

    def to_dict(self):
        """Convert the Location object to a dictionary."""
        return asdict(self)

    def to_json(self):
        """Convert the Location object to a JSON string."""
        return json.dumps(self.to_dict())

    @classmethod
    def from_dict(cls, data):
        """Create a Location object from a dictionary."""
        return cls(**data)

    @classmethod
    def from_json(cls, json_str):
        """Create a Location object from a JSON string."""
        data = json.loads(json_str)
        return cls.from_dict(data)


class SharedStateObj:
    _alignment_lock = threading.Lock()
    _power_lock = threading.RLock()
    _power: Optional[PowerPolicy] = None

    def __init__(self) -> None:
        self.__power_state = 1  # 0 = sleep state, 1 = awake state
        # self.__solve_state
        # None = No solve attempted yet
        # True = Valid solve data from either IMU or Camera
        # False = Invalid solve data
        self.__solve_state: Optional[bool] = None
        self.__ui_state = None
        self.__last_image_metadata = {
            "exposure_start": 0,
            "exposure_end": 0,
            "exposure_time": 500000,  # Default exposure time in microseconds (0.5s)
            "imu": None,
            "imu_delta": 0.0,  # Angle between quaternion at start and end of exposure [deg]
        }
        self.__solution: PointingEstimate = PointingEstimate()
        self.__sats = None
        self.__gps_comms = None
        self.__imu = None
        self.__location: Location = Location()
        self.__sqm: SQM = SQM()
        # Processed 8-bit background floor used by the camera controller.
        # Raw SQM thresholds use different units and must not be stored here.
        self.__noise_floor: float = 10.0
        self.__sqm_details: dict = {}  # Full SQM calculation details for calibration
        # Degrees the camera process rotates the solve/display image relative
        # to the stored raw frame (PIL CCW). None until the camera reports.
        self.__solve_image_rotation = None
        self.__sqm_radiometer_sample = None
        self.__datetime = None
        self.__datetime_time = None
        self.__datetime_manual = False  # True when manually set, blocks GPS overrides
        self.__screen = None
        self.__target_pixel = config.Config().active_target_pixel()
        self.__skysafari_alignment: Optional[_SkySafariAlignment] = None
        self.__arch = None
        self.__camera_align = False
        self.__camera_type = "imx296"  # Default, will be set by camera process
        # Empty means no user statement: optics may use a safe profile default,
        # but future FOV gating must keep the wider "assumed lens" policy.
        self.__camera_lens = config.Config().get_option("camera_lens", "")
        self.__camera_lens_focal_length_mm = config.Config().get_option(
            "camera_lens_focal_length_mm", None
        )
        self.__cam_raw = None
        self._lcd_reference = None
        # Atomic latest-wins 512 frame, metadata and matching full RAW.
        # One manager payload preserves the exposure when capture outruns solve.
        self.__solver_frame = None
        # Latest uncropped sensor frame; the camera publishes this before
        # the corresponding 512 envelope. MFDS uses the frozen envelope copy.
        self.__solver_raw = None
        # Latest frame produced by the actual solver-side star-only
        # preprocessor. LiveCam reads this cache instead of starting a second
        # camera-side accumulator when solver preprocessing is enabled.
        self.__solver_preprocessed_frame = None
        self.__solver_preprocess_status: dict[str, Any] = {
            "enabled": False,
            "state": "disabled",
            "frame_count": 0,
            "error": None,
        }
        self.__distortion_calibration_status: dict[str, Any] = {
            "state": "idle",
            "accepted_frames": 0,
            "required_frames": 5,
        }
        self.__lens_measurement_status: dict[str, Any] = {"state": "idle"}
        self.__raw_live_frame = None
        # Latest SEP detection (small dict) for the LiveCam overlay
        self.__sep_overlay = None
        self.__livecam_settings: dict[str, Any] = {}
        # Are we prepared to do alt/az math
        # We need gps lock and datetime
        self.__tz_finder = TimezoneFinder()
        self.__current_ui_state = None
        from PiFinder.tracking_mailbox import TrackingMailbox

        self.__smooth_tracking = TrackingMailbox()
        from PiFinder.tracking_alignment import AlignmentLedger

        self.__tracking_alignment = AlignmentLedger()

    def tracking_alignment(self, action="snapshot", value=None):
        return self.__tracking_alignment.update(action, value)

    def smooth_tracking(self, action="snapshot", value=None):
        """Small bounded messages; all mutation ordering lives in the mailbox."""
        mailbox = self.__smooth_tracking
        if action == "snapshot":
            return mailbox.snapshot()
        operations = {
            "arm": mailbox.arm,
            "stop": mailbox.stop,
            "reference": mailbox.publish_reference,
            "revoke": mailbox.revoke,
            "active_reference": mailbox.activate_reference,
            "recovery_permission": mailbox.grant_recovery,
            "measurement": mailbox.publish,
            "fault": mailbox.fail,
            "permission": mailbox.grant,
            "status": mailbox.set_status,
            "rois": mailbox.set_rois,
        }
        if action not in operations:
            raise ValueError("unknown tracking mailbox operation")
        return operations[action](value)

    def smooth_tracking_frame(self):
        """Return a matching exposure's copied ROIs, never an entire RAW over IPC."""
        from PiFinder.tracking_quality import extract_rois

        rois = self.__smooth_tracking.get_rois()
        frame = self.__solver_frame
        if not rois or not frame or not frame.get("raw"):
            return None
        metadata, raw = frame["metadata"], frame["raw"]
        if metadata.get("capture_epoch") != rois["capture_epoch"] or metadata.get(
            "frame_id"
        ) != raw.get("frame_id"):
            return None
        max_radius = 256 if rois.get("kind") == "body" else 32
        max_centers = 1 if rois.get("kind") == "body" else 128
        if len(rois["centers"]) > max_centers or not 2 <= rois["radius"] <= max_radius:
            raise ValueError("unbounded tracking ROI request")
        return {
            "metadata": metadata,
            "reference": rois["reference"],
            "raw_shape": tuple(raw["frame"].shape),
            "patches": extract_rois(raw["frame"], rois["centers"], rois["radius"]),
            "body_patch": extract_rois(
                raw["frame"], [rois["body_center"]], rois["body_radius"]
            )[0]
            if rois.get("body_center") is not None and 2 <= rois["body_radius"] <= 256
            else None,
        }

    def serialize(self, output_file):
        with open(output_file, "wb") as f:
            pickle.dump(self, f)

    def altaz_ready(self):
        return bool(self.__location.lock and self.datetime())

    def target_pixel(self, screen_space=False):
        """
        target_pixel is (Y,X) in camera image (512x512) space

        if screen_space=True, this is returned as (X,Y) in screen (128x128) space
        """
        if screen_space:
            return (int(self.__target_pixel[1] / 4), int(self.__target_pixel[0] / 4))
        return self.__target_pixel

    def set_target_pixel(self, coords):
        with self._alignment_lock:
            self.__skysafari_alignment = None
            self.__target_pixel = coords

    def begin_skysafari_alignment(self):
        """Tie a pending optical result to the current alignment and telescope."""
        with self._alignment_lock:
            request = _SkySafariAlignment(
                uuid.uuid4().hex, config.Config().alignment_scope()
            )
            self.__skysafari_alignment = request
            return request.request_id

    def apply_skysafari_alignment(self, request_id, coords):
        """Apply the latest optical result to the session once."""
        with self._alignment_lock:
            request = self.__skysafari_alignment
            if request is None or request.request_id != request_id:
                raise ValueError("SkySafari alignment superseded")
            self.__skysafari_alignment = None
            if request.scope != config.Config().alignment_scope():
                raise ValueError("Active telescope changed during alignment")
            self.__target_pixel = coords

    def enable_power_policy(self):
        # Only the main process enables this after physical A0 detection.
        self._power = PowerPolicy(time.monotonic())

    def power_event(self, source, value=True):
        with self._power_lock:
            if self._power is not None:
                self._power.event(source, value, time.monotonic())

    def power_status(self):
        with self._power_lock:
            if not self._power:
                return None
            status = self._power.snapshot(time.monotonic())
            view = self.__current_ui_state
            status["view"] = view.get("ui_type") if isinstance(view, dict) else None
            return status

    def power_work(self):
        with self._power_lock:
            return (self._power.idle, self._power.epoch) if self._power else None

    def power_tick(
        self, sleep, blank, local, capture, *, gps_lock_boost=False, gps_page=False
    ):
        with self._power_lock:
            policy = self._power
            if policy is None:
                return None
            now = time.monotonic()
            imu = self.__imu
            imu_usable = bool(imu and imu.is_usable())
            jobs = []
            if self.__livecam_settings.get("processing_enabled"):
                jobs.append("livecam")
            if self.__smooth_tracking.request:
                jobs.append("tracking")
            if capture:
                jobs.append("capture")
            if any(
                v.get("state")
                in ("requested", "waiting_stars", "measuring", "collecting")
                for v in (
                    self.__distortion_calibration_status,
                    self.__lens_measurement_status,
                )
            ):
                local = True
            previous = policy.epoch
            status = policy.evaluate(
                now,
                sleep,
                blank,
                local=local or self.__camera_align,
                moving=bool(imu_usable and imu.moving),
                jobs=jobs,
                gps_lock_boost=gps_lock_boost,
                gps_page=gps_page,
            )
            # Record transport freshness separately from the pointing gate.
            # A healthy sensor can still be acquiring orientation accuracy.
            last_io = getattr(imu, "last_success_time", None)
            status["imu_age_s"] = (
                round(max(0.0, time.time() - last_io), 3) if last_io else None
            )
            status["imu_healthy"] = bool(imu and imu.sensor_healthy)
            status["imu_usable"] = imu_usable
            self.__power_state = int(status["screen"] == "on")
            if previous != policy.epoch:
                # Never publish a retained pointing or buffer as a new observation.
                self.__solver_frame = self.__solver_raw = (
                    self.__solver_preprocessed_frame
                ) = None
                self._camera_raw_reference = self.__cam_raw = self.__raw_live_frame = (
                    None
                )
                self._lcd_reference = None
                self.__solution = PointingEstimate()
                self.__solve_state = False
            return status

    def power_state(self):
        return self.__power_state

    def set_power_state(self, v):
        """
        Sets the power_state. Allowed states are 0 (sleep) or 1 (awake). If
        the input v is any other value, power_state will be unchanged.
        """
        if v in (0, 1):
            self.__power_state = v
        else:
            logger.error(
                f"Invalid value for set_power_state: {v}. power_state not changed."
            )

    def arch(self):
        return self.__arch

    def set_arch(self, v):
        self.__arch = v

    def solve_state(self):
        return self.__solve_state

    def set_solve_state(self, v):
        self.__solve_state = v

    def camera_align(self):
        return self.__camera_align

    def set_camera_align(self, v: bool):
        self.__camera_align = v

    def camera_type(self):
        return self.__camera_type

    def set_camera_type(self, v: str):
        self.__camera_type = v

    def camera_lens(self) -> str:
        return self.__camera_lens

    def set_camera_lens(self, v: str):
        self.__camera_lens = v

    def camera_lens_focal_length_mm(self):
        return self.__camera_lens_focal_length_mm

    def set_camera_lens_focal_length_mm(self, v):
        self.__camera_lens_focal_length_mm = v

    def sats(self):
        return self.__sats

    def set_sats(self, v):
        self.__sats = v

    def gps_comms(self):
        """Last GPS event and main-process monotonic arrival time, or None."""
        return self.__gps_comms

    def set_gps_comms(self, v):
        self.__gps_comms = v

    def imu(self):
        return self.__imu

    def set_imu(self, v):
        self.__imu = v

    def solution(self) -> PointingEstimate:
        return self.__solution

    def set_observed_solution(self, v, epoch):
        with self._power_lock:
            if (
                self._power is not None
                and not self._power.idle
                and self._power.epoch == epoch
            ):
                self.set_solution(v)

    def set_solution(self, v: PointingEstimate):
        self.__solution = v
        # solve_state is the cheap-to-poll cache of "does a current pointing
        # exist?" -- exactly solution().has_pointing(). Derive it here so the
        # two can never drift and callers can't forget to update it.
        self.__solve_state = v.has_pointing()

    def location(self):
        """Return the current location"""
        return self.__location

    def set_location(self, v):
        # if value is not none, set the timezone
        # before saving the value.
        #
        # timezone_at() returns None for coordinates it cannot resolve, and
        # assigning that raw would overwrite Location's "UTC" default with a
        # value every reader has to guard: pytz.timezone(None) raises
        # UnknownTimeZoneError, so an unresolved zone would crash the manual
        # time-entry callbacks rather than degrade. UTC is already the
        # documented fallback for an unknown zone (see local_datetime /
        # ADR-0018), so settle it here and keep the field a usable zone name.
        if v:
            v.timezone = self.__tz_finder.timezone_at(lat=v.lat, lng=v.lon) or "UTC"
        self.__location = v

    def sqm(self):
        """Return the current SQM object"""
        return self.__sqm

    def set_sqm(self, sqm: SQM):
        """Update the SQM value"""
        self.__sqm = sqm

    def noise_floor(self) -> float:
        """Return the processed-image background floor in 8-bit ADU."""
        return self.__noise_floor

    def set_noise_floor(self, v: float):
        """Update the processed-image background floor in 8-bit ADU."""
        self.__noise_floor = v

    def solve_image_rotation(self):
        return self.__solve_image_rotation

    def set_solve_image_rotation(self, v):
        self.__solve_image_rotation = v

    def sqm_radiometer_sample(self):
        return self.__sqm_radiometer_sample

    def set_sqm_radiometer_sample(self, v):
        self.__sqm_radiometer_sample = v

    def sqm_details(self) -> dict:
        """Return the full SQM calculation details"""
        return self.__sqm_details

    def set_sqm_details(self, v: dict):
        """Update the SQM calculation details"""
        self.__sqm_details = v

    def get_sky_brightness(self):
        """Return just the numeric SQM value for convenience"""
        return self.__sqm.value

    def last_image_metadata(self):
        return self.__last_image_metadata

    def set_last_image_metadata(self, v):
        self.__last_image_metadata = v
        # The next RAW may already be arriving while the LCD is still showing
        # this preview. Retain its descriptor, never another copy of the RAW.
        ref = self.camera_raw_reference()
        self._lcd_reference = (
            ref
            if isinstance(ref, dict)
            and ref.get("cfa")
            and isinstance(v, dict)
            and not v.get("synthetic")
            and ref.get("frame_id") == v.get("frame_id")
            else None
        )

    def lcd_camera_reference(self):
        ref = self._lcd_reference
        if ref is None:
            return None
        return {
            **ref,
            "camera_type": self.__camera_type,
            "display_rotation": self.__solve_image_rotation or 0,
        }

    def datetime(self):
        """The civil datetime (astronomical epoch), timezone-aware in UTC.

        Always UTC-aware: ``set_datetime`` normalises every input to UTC, so
        the value is safe to feed to skyfield/ephemeris math. ``None`` until a
        time is known. Prefer ``utc_datetime()`` / ``local_datetime()`` in new
        code so the intended zone is explicit at the call site. See ADR-0018.
        """
        if self.__datetime is None:
            return self.__datetime
        # Elapsed time must not use the civil wall clock.  On boot, chrony can
        # step a Raspberry Pi from an untrusted RTC value to the real time;
        # adding that wall-clock jump here advances the astronomical epoch a
        # second time.  monotonic() advances continuously across clock syncs.
        return self.__datetime + datetime.timedelta(
            seconds=time.monotonic() - self.__datetime_time
        )

    def local_datetime(self):
        """The civil datetime in the active location's timezone (UTC fallback).

        Same absolute instant as ``utc_datetime()``, expressed in the
        observer's zone; falls back to UTC if no/invalid timezone. ``None``
        until a time is known. See ADR-0018.
        """
        if self.__datetime is None:
            return self.__datetime
        dt = self.datetime()
        if self.__location and self.__location.timezone:
            try:
                return dt.astimezone(pytz.timezone(self.__location.timezone))
            except (pytz.exceptions.UnknownTimeZoneError, AttributeError):
                # Fall back to UTC if timezone is invalid or None
                return dt.astimezone(pytz.utc)
        return dt.astimezone(pytz.utc)

    def utc_datetime(self):
        """The civil datetime in UTC, timezone-aware. ``None`` until known.

        The explicit UTC accessor. See ADR-0018.
        """
        if self.__datetime is None:
            return self.__datetime
        dt = self.datetime()
        return dt.astimezone(pytz.utc)

    def set_datetime(self, dt, force=False):
        """Store the civil datetime, normalised to timezone-aware UTC.

        The single write boundary for the stored civil datetime. Callers must
        pass a timezone-aware datetime; a naive value is interpreted as UTC
        (a safety net, not the contract). Aware inputs are converted to UTC.
        This keeps ``datetime()`` / ``utc_datetime()`` always UTC-aware. See
        ADR-0018.
        """
        if dt.utcoffset() is None:  # naive, assume it's UTC
            # we could use replace() instead since UTC has
            # no DST, but the idiom is dangerous for non-UTC
            dt = pytz.utc.localize(dt)
        else:  # timezone-aware -> convert to UTC
            dt = dt.astimezone(pytz.utc)

        if force:
            self.__datetime_time = time.monotonic()
            self.__datetime = dt
            self.__datetime_manual = True
            return

        # Skip GPS time updates when time was manually set
        if self.__datetime_manual:
            return

        if self.__datetime is None:
            self.__datetime_time = time.monotonic()
            self.__datetime = dt
        else:
            # only reset if there is some significant diff
            # as some gps recievers send multiple updates that can
            # rewind and fastforward the clock
            curtime = self.__datetime + datetime.timedelta(
                seconds=time.monotonic() - self.__datetime_time
            )
            # Ignore small out-of-order receiver samples, but allow a real
            # correction in either direction (e.g. an RTC restored in future).
            if curtime < dt or (curtime - dt).total_seconds() >= 2.0:
                self.__datetime_time = time.monotonic()
                self.__datetime = dt

    def datetime_is_manual(self):
        """True while the civil datetime was set manually by the user.

        A manual time blocks GPS overrides (see ``set_datetime``) and takes
        priority over the chrony clock-trust gate for mount time sync. The
        flag lives in this process-shared object only, so it resets whenever
        the service restarts -- and therefore on every reboot, as required.
        """
        return self.__datetime_manual and self.__datetime is not None

    def reset_datetime(self):
        """Clear manual datetime override, allowing GPS time updates again."""
        self.__datetime = None
        self.__datetime_time = None
        self.__datetime_manual = False

    def screen(self):
        return self.__screen

    def set_screen(self, v):
        self.__screen = v

    def cam_raw(self):
        from PiFinder.raw_frame_transport import read_frame

        if getattr(self, "_camera_raw_reference", None) is not None:
            return read_frame(self._camera_raw_reference)
        return self.__cam_raw

    def set_cam_raw(self, v):
        self._lcd_reference = None
        self._camera_raw_reference = None
        self.__cam_raw = v

    def raw_frame_transport(self):
        return "memfd-v1"

    def camera_raw_reference(self):
        return getattr(self, "_camera_raw_reference", None)

    def set_camera_raw_refs(self, camera_reference, solver_entry):
        self._camera_raw_reference = camera_reference
        self.__cam_raw = None
        self.__solver_raw = solver_entry

    def focus_active(self):
        return getattr(self, "_focus_active", False)

    def set_focus_active(self, active):
        self._focus_active = bool(active)

    def solver_frame_reference(self, newer_than=None):
        entry = self.__solver_frame
        if (
            newer_than is not None
            and isinstance(entry, dict)
            and (entry.get("metadata") or {}).get("exposure_end", 0) <= newer_than
        ):
            # The solver's 30 Hz idle poll needs no repeated 512px image either.
            return {"image": None, "metadata": entry["metadata"], "raw": None}
        return entry

    def solver_frame(self):
        from PiFinder.raw_frame_transport import materialize_raw

        if isinstance(self.__solver_frame, dict):
            return {
                **self.__solver_frame,
                "raw": materialize_raw(self.__solver_frame.get("raw")),
            }
        return self.__solver_frame

    def set_solver_frame(self, v):
        # One immutable-by-convention envelope keeps this exposure's RAW even
        # after the camera publishes the following RAW in its separate slot.
        # The manager serializes the complete pair in one getter call.
        if isinstance(v, dict):
            raw = self.__solver_raw
            frame_id = (v.get("metadata") or {}).get("frame_id")
            v = {
                **v,
                "raw": raw
                if isinstance(raw, dict)
                and frame_id is not None
                and raw.get("frame_id") == frame_id
                else None,
            }
        with self._power_lock:
            if self._power is not None and isinstance(v, dict):
                if (
                    self._power.idle
                    or v["metadata"].get("power_epoch") != self._power.epoch
                ):
                    return
                if not v["metadata"].get("synthetic"):
                    self._power.last_frame = time.monotonic()
                    self._power.event("stream", "running", self._power.last_frame)
            self.__solver_frame = v

    def solver_raw(self):
        from PiFinder.raw_frame_transport import materialize_raw

        return materialize_raw(self.__solver_raw)

    def set_solver_raw(self, v):
        self.__solver_raw = v

    def solver_preprocessed_frame(self):
        return self.__solver_preprocessed_frame

    def solver_preprocessed_frame_info(self):
        entry = self.__solver_preprocessed_frame
        if not entry or not isinstance(entry, dict):
            return None
        return entry.get("info")

    def set_solver_preprocessed_frame(self, v):
        self.__solver_preprocessed_frame = v

    def solver_preprocess_status(self):
        return dict(self.__solver_preprocess_status)

    def set_solver_preprocess_status(self, v):
        self.__solver_preprocess_status = dict(v or {})

    def lens_measurement_status(self):
        return dict(self.__lens_measurement_status)

    def set_lens_measurement_status(self, v):
        self.__lens_measurement_status = dict(v or {})

    def distortion_calibration_status(self):
        return dict(self.__distortion_calibration_status)

    def set_distortion_calibration_status(self, v):
        self.__distortion_calibration_status = dict(v or {})

    def sep_overlay(self):
        return self.__sep_overlay

    def set_sep_overlay(self, v):
        """Latest SEP detection for the LiveCam overlay: a small dict of
        centroids (full-frame y,x), frame shape and timestamp -- kilobytes,
        published by the solver each shadow detect."""
        self.__sep_overlay = v

    def raw_live_frame(self):
        return self.__raw_live_frame

    def raw_live_frame_info(self):
        """Metadata of the published LiveCam frame WITHOUT the frame.

        Status polls only need the info dict; returning the full entry
        would pickle the multi-MB frame through the state manager on
        every poll (raw_live_stack._shared_info).
        """
        entry = self.__raw_live_frame
        if not entry or not isinstance(entry, dict):
            return None
        return entry.get("info")

    def set_raw_live_frame(self, v):
        self.__raw_live_frame = v

    def livecam_settings(self):
        return dict(self.__livecam_settings)

    def set_livecam_settings(self, v):
        self.__livecam_settings = dict(v or {})
        if self.__livecam_settings.get("processing_enabled"):
            self.power_event("remote")

    def ui_state(self):
        return self.__ui_state

    def set_ui_state(self, v):
        self.__ui_state = v

    def current_ui_state(self):
        return self.__current_ui_state

    def set_current_ui_state(self, v):
        self.__current_ui_state = v

    def __repr__(self):
        # A simple representation showing key attributes (adjust as needed)
        return (
            f"SharedStateObj("
            f"power_state={self.__power_state}, "
            f"solve_state={self.__solve_state}, "
            f"UI_state={self.__ui_state})"
            f"solution={self.__solution}, "
            f"imu={self.__imu}, "
            f"location={self.__location}, "
            f"datetime={self.datetime()}, "
            f"screen={self.__screen}, "
            f"target_pixel={self.__target_pixel})"
        )

    def __str__(self):
        # A more human-friendly representation (adjust as needed)
        return (
            f"Shared State Object:\n"
            f"Power State: {self.__power_state}\n"
            f"Solve State: {self.__solve_state}\n"
            f"UI_state={self.__ui_state})"
            f"Solution: {self.__solution}\n"
            f"IMU: {self.__imu}\n"
            f"Location: {self.__location}\n"
            f"Date-Time: {self.datetime()}\n"
            f"Screen: {self.__screen}\n"
            f"Target Pixel: {self.__target_pixel}"
        )
