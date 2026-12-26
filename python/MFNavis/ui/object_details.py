#!/usr/bin/python
# -*- coding:utf-8 -*-
# mypy: ignore-errors
"""
This module contains all the UI code for the object details screen

"""

from copy import copy
from datetime import datetime, timezone

from pydeepskylog.exceptions import InvalidParameterError

from PiFinder.ui.camera_chart import CameraChart
from PiFinder.ui.camera_guidance import (
    camera_fov,
    draw_pointer,
    draw_reticle,
    reticle_diameters,
    eyepiece_fov,
    target_direction,
    render_camera_view,
)
from PiFinder.optics import OpticalTrainResolver
from PiFinder.mf_manual_lens import manual_focal_from_state

from PiFinder import cat_images
from PiFinder.board_config import get_imu_mount
from PiFinder.display_pointing import DisplayPointing
from PiFinder.mount_status import goto_readback_active, mount_uses_catalog_coordinates
from PiFinder.state import Location
from PiFinder.composite_object import MagnitudeObject
from PiFinder.ui.marking_menus import MarkingMenuOption, MarkingMenu
from PiFinder.obj_types import OBJ_TYPES
from PiFinder.ui.align import align_on_radec
from PiFinder.ui.base import INDI_PROBLEM_STATES, UIModule
from PiFinder.ui.log import UILog
from PiFinder.ui.ui_utils import (
    TextLayouterScroll,
    TextLayouter,
    TextLayouterSimple,
    SectionedTextLayouter,
    SpaceCalculatorFixed,
    name_deduplicate,
    draw_pointing_instructions,
    pointing_arrows,
)
from PiFinder import calc_utils, utils
import functools
import json
import logging
import math

from PiFinder.db.observations_db import ObservationsDatabase
from PiFinder.db.objects_db import ObjectsDatabase
import time
from typing import Optional
import pydeepskylog as pds

logger = logging.getLogger("UI.ObjectDetails")

# Match the optical observation age accepted by mount guide correction.
PUSH_SOLVE_STALE_SECONDS = 12.0
PUSH_BORDER_BLINK_SECONDS = 0.5


# Read-only handle to the catalog DB, opened once and shared across detail
# views. Used by _other_catalog_descriptions() to pull an object's listings in
# its *other* catalogs (this always runs on the description view). Like the
# ObservationsDatabase below, this read connection lives for the life of the UI
# process and is closed when that process exits.
_objects_db = None


def _catalog_db() -> ObjectsDatabase:
    global _objects_db
    if _objects_db is None:
        _objects_db = ObjectsDatabase()
    return _objects_db


# Handle to the observations DB, opened once and shared across detail views.
# Constructing one builds the observed-objects cache, so a per-view instance
# rebuilds that cache on every entry into this screen.
_observations_db = None


def _obs_db() -> ObservationsDatabase:
    global _observations_db
    if _observations_db is None:
        _observations_db = ObservationsDatabase()
    return _observations_db


def _listing_index(object_list, listing, hint: Optional[int] = None) -> Optional[int]:
    """
    Where ``listing`` sits in ``object_list`` (a list or a NumPy array), or
    None if it isn't there.

    Matched by catalog listing, never by ``==``: CompositeObject equality
    compares object_id, and several catalog listings can share one sky object
    (M 31 and NGC 224), so ``list.index`` or ``np.where(... == ...)`` finds
    whichever sibling listing comes first.

    ``hint`` is the caller's own idea of the position. It wins when that slot
    holds this very instance, which is the only way to tell apart a listing
    that appears twice (an observing list naming M 31 twice resolves both
    entries to one shared CompositeObject). Otherwise the first slot holding
    this instance, then the first holding this listing's
    (catalog_code, sequence).
    """
    if hint is not None and 0 <= hint < len(object_list):
        if object_list[hint] is listing:
            return hint
    for index, candidate in enumerate(object_list):
        if candidate is listing:
            return index
    key = (listing.catalog_code, listing.sequence)
    for index, candidate in enumerate(object_list):
        if (candidate.catalog_code, candidate.sequence) == key:
            return index
    return None


# Constants for display modes
DM_DESC = 0  # Display mode for description
DM_LOCATE = 1  # Display mode for LOCATE
DM_POSS = 2  # Display mode for POSS
DM_SDSS = 3  # Display mode for SDSS
DM_CONTRAST = 4  # Display mode for Contrast Reserve explanation
DM_CAMERA = 5  # Live camera with compact push guidance and alignment ring
PUSH_MARGIN = 3  # Leave room for the two-tone tracking frame.


def _same_push_target(obj, ra, dec):
    try:
        return (
            abs((float(ra) - obj.ra + 180) % 360 - 180) <= 1e-6
            and abs(float(dec) - obj.dec) <= 1e-6
        )
    except (AttributeError, TypeError, ValueError):
        return False


def _push_display_target(obj, guide):
    """Follow an identified planet only on its original GoTo page."""
    if not (
        guide.get("tracking_body")
        and guide.get("phase") in {"complete", "tracking"}
        and guide.get("optical_arrival_confirmed")
    ):
        return obj
    plan = guide.get("goto_plan") or {}
    if not _same_push_target(obj, plan.get("target_ra"), plan.get("target_dec")):
        return obj
    try:
        ra = float(guide["tracking_target_ra"])
        dec = float(guide["tracking_target_dec"])
    except (KeyError, TypeError, ValueError):
        return obj
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        return obj
    # Preserve the catalog and alignment reference for later key presses.
    target = copy(obj)
    target.ra, target.dec = ra, dec
    return target


class UIObjectDetails(UIModule):
    """
    Shows details about an object
    """

    zero_is_stop = True
    __help_name__ = "object_details"
    __title__ = "OBJECT"
    __ACTIVATION_TIMEOUT = 10

    _camera_chart = None
    _chart_overlay = False
    _chart_visible = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.contrast = None
        self.screen_direction = self.config_object.get_option("screen_direction")
        self.mount_type = self.config_object.get_option("mount_type")
        self.object = self.item_definition["object"]
        self.object_list = self.item_definition["object_list"]
        # The cursor's slot in object_list. A caller that knows it passes
        # "object_index"; see _listing_index for why it is kept.
        self.object_index = _listing_index(
            self.object_list, self.object, self.item_definition.get("object_index")
        )
        self.object_display_mode = DM_CAMERA
        field = self.item_definition.get("chart_starfield")
        if field is not None:
            self._camera_chart = CameraChart(
                field, self.object_list, self.item_definition.get("chart_imu_pose")
            )
        self.object_image = None

        # Marking Menu - Just default help for now
        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            right=MarkingMenuOption(),
            down=MarkingMenuOption(
                label=_("ALIGN"),
                callback=MarkingMenu(
                    up=MarkingMenuOption(),
                    left=MarkingMenuOption(label=_("CANCEL"), callback=self.mm_cancel),
                    down=MarkingMenuOption(),
                    right=MarkingMenuOption(label=_("ALIGN"), callback=self.mm_align),
                ),
            ),
        )

        # Used for displaying observation counts
        self.observations_db = _obs_db()

        self.simpleTextLayout = functools.partial(
            TextLayouterSimple,
            draw=self.draw,
            color=self.colors.get(255),
            font=self.fonts.base,
        )
        self.descTextLayout: TextLayouter = SectionedTextLayouter(
            "",
            draw=self.draw,
            color=self.colors.get(160),  # body text dimmer; rules drawn at 255
            colors=self.colors,
            font=self.fonts.base,
        )
        self.ScrollTextLayout = functools.partial(
            TextLayouterScroll,
            draw=self.draw,
            color=self.colors.get(255),
            font=self.fonts.base,
        )
        self.space_calculator = SpaceCalculatorFixed(18)
        self.texts = {
            "type-const": self.simpleTextLayout(
                _("No Object Found"),
                font=self.fonts.bold,
                color=self.colors.get(255),
            ),
        }

        # Two-line status messages ("No solve", "Searching for GPS"...) shown in
        # place of the az/alt readout; positions derive from resolution + font.
        msg_x = round(self.display_class.resX * 10 / 128)
        msg_y1 = round(self.display_class.resY * 70 / 128)
        self._pointing_msg_anchor_1 = (msg_x, msg_y1)
        self._pointing_msg_anchor_2 = (msg_x, msg_y1 + self.fonts.large.height + 2)
        self._elipsis_count = 0

        self.active()  # fill in activation time
        self.update_object_info()

    @property
    def camera_zoom_level(self):
        return self.ui_state.push_camera_zoom_level()

    @camera_zoom_level.setter
    def camera_zoom_level(self, level):
        self.ui_state.set_push_camera_zoom_level(level)

    def _layout_designator(self):
        """
        Generates designator layout object
        If there is a selected object which
        is in the catalog, but not in the filtered
        catalog, dim the designator out
        """
        designator_color = 255
        if not self.object.last_filtered_result:
            designator_color = 128

        # layout the name - contrast reserve line
        space_calculator = SpaceCalculatorFixed(14)

        _, typeconst = space_calculator.calculate_spaces(
            self.object.display_name, self.contrast
        )
        return self.simpleTextLayout(
            typeconst,
            font=self.fonts.large,
            color=self.colors.get(designator_color),
        )

    def refresh_designator(self):
        self.texts["designator"] = self._layout_designator()

    def _get_scrollspeed_config(self):
        scroll_dict = {
            "Off": 0,
            "Fast": TextLayouterScroll.FAST,
            "Med": TextLayouterScroll.MEDIUM,
            "Slow": TextLayouterScroll.SLOW,
        }
        scrollspeed = self.config_object.get_option("text_scroll_speed", "Med")
        return scroll_dict[scrollspeed]

    def update_config(self):
        if self.texts.get("aka"):
            self.texts["aka"].set_scrollspeed(self._get_scrollspeed_config())

    def _other_catalog_descriptions(self) -> dict:
        """
        Descriptions from the object's *other* catalog listings (an object can
        live in NGC, M, Collinder, ...), keyed by designation and ordered as
        stored in the DB.  Empty for virtual objects (planets, comets,
        coordinate list entries), which have no DB row.
        """
        if self.object.object_id is None or self.object.object_id < 0:
            return {}
        rows = _catalog_db().get_catalog_objects_by_object_id(self.object.object_id)
        out: dict = {}
        for row in sorted(rows, key=lambda r: r["id"]):
            if (
                row["catalog_code"] == self.object.catalog_code
                and row["sequence"] == self.object.sequence
            ):
                continue  # the home listing is shown first, unlabeled
            desc = (row["description"] or "").strip()
            if desc:
                out[f"{row['catalog_code']} {row['sequence']}"] = desc
        return out

    def update_object_info(self):
        """
        Generates object text and loads object images
        """
        # Mirror the just-selected object into UIState as the chart/telemetry
        # "target" (see docs/ax/ui/CONTEXT.md). This is the single chokepoint
        # where the displayed object is (re)set -- open, scroll, eyepiece cycle
        # and display-mode cycle all route through here -- so the chart's target
        # cross and the telemetry poller track the last-viewed object.
        self.ui_state.set_target(self.object)

        # Title...
        self.title = self.object.display_name

        # text stuff....

        self.texts = {}
        # Type / Constellation
        object_type = OBJ_TYPES.get(self.object.obj_type, self.object.obj_type)

        # layout the type - constellation line
        discarded, typeconst = self.space_calculator.calculate_spaces(  # noqa: F841
            object_type, self.object.const
        )
        self.texts["type-const"] = self.simpleTextLayout(
            _(typeconst),
            font=self.fonts.bold,
            color=self.colors.get(255),
        )
        # Magnitude / Size
        # try to get object mag to float
        obj_mag = self.object.mag_str

        size = str(self.object.size).strip()
        size = "-" if size == "" else size
        # Only construct mag/size if at least one is present
        magsize = ""
        if size != "-" or obj_mag != "-":
            spaces, magsize = self.space_calculator.calculate_spaces(
                _("Mag:{obj_mag}").format(
                    obj_mag=obj_mag
                ),  # TRANSLATORS: object info magnitude
                _("Sz:{size}").format(size=size),  # TRANSLATORS: object info size
            )
            if spaces == -1:
                spaces, magsize = self.space_calculator.calculate_spaces(
                    _("Mag:{obj_mag}").format(obj_mag=obj_mag), size
                )
            if spaces == -1:
                spaces, magsize = self.space_calculator.calculate_spaces(obj_mag, size)

        self.texts["magsize"] = self.simpleTextLayout(
            magsize, font=self.fonts.bold, color=self.colors.get(255)
        )

        if self.object.names:
            # first deduplicate the aka's
            dedups = name_deduplicate(self.object.names, [self.object.display_name])
            self.texts["aka"] = self.ScrollTextLayout(
                ", ".join(dedups),
                font=self.fonts.base,
                scrollspeed=self._get_scrollspeed_config(),
            )

        # Get the SQM from the shared state
        sqm = self.shared_state.get_sky_brightness()

        # Check if a telescope and eyepiece are set
        if (
            self.config_object.equipment.active_eyepiece is None
            or self.config_object.equipment.active_eyepiece is None
        ):
            self.contrast = ""
        else:
            # Calculate contrast reserve. The object diameters are given in arc seconds.
            magnification = self.config_object.equipment.calc_magnification(
                self.config_object.equipment.active_telescope,
                self.config_object.equipment.active_eyepiece,
            )
            mag = self.object.mag
            magnitude = (
                mag.filter_mag
                if mag is not None and mag.filter_mag != MagnitudeObject.UNKNOWN_MAG
                else None
            )
            if magnitude is None:
                self.contrast = ""
            else:
                try:
                    size = self.object.size
                    if (
                        size
                        and size.extents
                        and not size.is_vertices
                        and not size.is_segments
                    ):
                        # SizeObject.extents are stored in arcseconds.
                        if len(size.extents) >= 2:
                            diameter1 = float(size.extents[0])
                            diameter2 = float(size.extents[1])
                        else:
                            diameter1 = diameter2 = float(size.extents[0])
                    else:
                        diameter1 = diameter2 = None

                    if diameter1 is None or diameter2 is None:
                        # No usable object size: pydeepskylog can't compute a
                        # contrast reserve without diameters — it logs an ERROR
                        # and *returns* (doesn't raise), so the except below
                        # can't suppress it. Skip the call and leave the
                        # contrast line blank.
                        self.contrast = ""
                    else:
                        self.contrast = pds.contrast_reserve(
                            sqm=sqm,
                            telescope_diameter=self.config_object.equipment.active_telescope.aperture_mm,
                            magnification=magnification,
                            surf_brightness=None,
                            magnitude=magnitude,
                            object_diameter1=diameter1,
                            object_diameter2=diameter2,
                        )
                except (ValueError, TypeError, InvalidParameterError) as e:
                    # mag_str / size are not always plain numbers: double stars
                    # carry component mags like "7.0/9.5", asterisms a size like
                    # "3°", and some objects have no magnitude. float() then
                    # raises ValueError/TypeError; treat it like the "-"
                    # magnitude case above and skip the contrast calc.
                    print(f"Error calculating contrast reserve: {e}")
                    self.contrast = ""
        if self.contrast is not None and self.contrast != "":
            self.contrast = f"{self.contrast: .1f}"
        else:
            self.contrast = ""

        # Add contrast reserve line to details with interpretation
        if self.contrast:
            contrast_val = float(self.contrast)
            if contrast_val < -0.2:
                contrast_str = "Object is not visible"
            elif -0.2 <= contrast_val < 0.1:
                contrast_str = "Questionable detection"
            elif 0.1 <= contrast_val < 0.35:
                contrast_str = "Difficult to see"
            elif 0.35 <= contrast_val < 0.5:
                contrast_str = "Quite difficult to see"
            elif 0.5 <= contrast_val < 1.0:
                contrast_str = "Easy to see"
            elif contrast_val >= 1.0:
                contrast_str = "Very easy to see"
            else:
                contrast_str = ""
            self.texts["contrast_reserve"] = self.ScrollTextLayout(
                contrast_str,
                font=self.fonts.base,
                color=self.colors.get(255),
                scrollspeed=self._get_scrollspeed_config(),
            )

        # Home description (plus other-catalog and observing list descriptions).
        logs = self.observations_db.get_logs_for_object(self.object)
        sections = [
            (label, text.replace("\t", " "))  # I18N: descriptions not translated
            for label, text in self.object.composed_sections(
                extra_descriptions=self._other_catalog_descriptions()
            )
        ]
        if len(logs) == 0:
            sections.append((None, _("  Not Logged")))
        else:
            sections.append((None, _("  {logs} Logs").format(logs=len(logs))))

        self.descTextLayout.set_sections(sections)
        self.texts["desc"] = self.descTextLayout

        solution = self.shared_state.solution()
        roll = 0
        if solution and solution.has_pointing():
            roll = solution.pointing.aligned.estimate.Roll

        magnification = self.config_object.equipment.calc_magnification()
        flip_image, flop_image = (
            self.config_object.equipment.active_telescope_image_orientation()
        )
        self.object_image = cat_images.get_display_image(
            self.object,
            str(self.config_object.equipment.active_eyepiece),
            self.config_object.equipment.calc_tfov(),
            roll,
            self.display_class,
            burn_in=self.object_display_mode in [DM_POSS, DM_SDSS],
            magnification=magnification,
            show_nsew=self.config_object.get_option("image_nsew", True),
            show_bbox=self.config_object.get_option("image_bbox", True),
            flip_image=flip_image,
            flop_image=flop_image,
        )

    def active(self):
        self.activation_time = time.time()
        self._push_status_next_read = 0.0
        self._push_mount_status = {}
        self._push_guide_status = {}
        self._push_pointing_status = {}
        self._push_last_attempt = None
        self._push_solve_interval = None

    def _tracking_status_label(self, guide):
        if guide.get("phase") == "arrived_waiting_solve":
            return _("Arrived; waiting for solve")
        if (guide.get("mount_status") or {}).get("tracking_enabled") is False:
            return _("Paused")
        tracking_state = guide.get("tracking_guide_state")
        if tracking_state in {"failed", "waiting_coordinate", "waiting_mount"}:
            return _("WAIT")
        if tracking_state in {"suspended", "paused", "off", "waiting_target"}:
            return _("Paused")
        if tracking_state in {"settling", "disturbed", "manual_move"}:
            return _("Settling")
        target_ra, target_dec = (
            guide.get("tracking_target_ra"),
            guide.get("tracking_target_dec"),
        )
        target = _push_display_target(self.object, guide)
        if target_ra is None or target_dec is None:
            return _("WAIT")
        if not _same_push_target(target, target_ra, target_dec):
            return _("Other target")
        errors = calc_utils.aim_degrees(
            self.shared_state, self.mount_type, self.screen_direction, target
        )
        if any(value is None for value in errors):
            return _("WAIT")
        accuracy = (
            self.config_object.get_option("indi_goto_refine_accuracy_arcmin", 1.0)
            / 60.0
        )
        if all(abs(value) <= accuracy for value in errors):
            if guide.get("phase") == "complete" and guide.get(
                "optical_arrival_confirmed"
            ):
                return _("Complete")
            return (
                _("Tracking") if guide.get("tracking_guide_enabled") else _("Complete")
            )
        return _("Adjusting") if tracking_state == "enabled" else _("Off target")

    def _refresh_push_status(self):
        # Manual retargeting changes the mount's tracking destination only.
        # Preserve the selected Push/chart object and explicit alignment point.
        now = time.time()
        if time.monotonic() >= self._push_status_next_read:
            self._push_status_next_read = time.monotonic() + 0.5
            for attr, filename in (
                ("_push_mount_status", "mount_control_status.json"),
                ("_push_guide_status", "indi_goto_guide_status.json"),
                ("_push_pointing_status", "pointing_coordinate_status.json"),
            ):
                try:
                    status = json.loads((utils.runtime_dir / filename).read_text())
                    updated = float(status.get("updated", 0))
                    if not math.isfinite(updated) or not 0 <= now - updated < 5:
                        status = {}
                except (OSError, ValueError, TypeError, AttributeError):
                    status = {}
                setattr(self, attr, status)

    def _render_push_status(self):
        self._refresh_push_status()
        now = time.time()
        mount, guide = self._push_mount_status, self._push_guide_status
        phase = guide.get("phase")
        imu = self.shared_state.imu()
        moving = bool(imu and imu.is_usable() and imu.moving)
        if (
            phase == "error"
            or guide.get("service_state") == "error"
            or guide.get("tracking_guide_state") == "failed"
            or mount.get("state") in INDI_PROBLEM_STATES
            or str(mount.get("state", "")).endswith("_failed")
        ):
            movement = _("Error")
        elif (
            mount.get("mount_motion_active")
            or mount.get("state") in {"moving", "slewing"}
            or moving
        ):
            movement = _("Moving")
        elif phase == "pifinder_pulse_align":
            movement = _("Adjusting")
        elif (guide.get("tracking_guide_settle_remaining") or 0) > 0:
            movement = _("Settling")
        elif phase in {
            "pifinder_goto",
            "pifinder_goto_blocked",
            "native_pending",
            "waiting_solve_resume",
            "native_goto",
        }:
            movement = _("WAIT")
        elif phase == "native_tracking":
            movement = _("WAIT")
        elif phase == "arrived_waiting_solve":
            movement = _("Arrived; waiting for solve")
        elif phase == "stopped":
            movement = _("Stopped")
        elif phase in {"complete", "tracking"}:
            movement = self._tracking_status_label(guide)
        elif mount or (imu and imu.is_usable()):
            movement = _("Idle")
        else:
            movement = _("No status")

        attempt = self.shared_state.solution().last_solve_attempt
        if isinstance(attempt, (int, float)) and math.isfinite(attempt) and attempt > 0:
            if attempt != self._push_last_attempt:
                previous = self._push_last_attempt
                self._push_solve_interval = (
                    attempt - previous
                    if previous is not None and attempt > previous
                    else None
                )
                self._push_last_attempt = attempt
        else:
            self._push_last_attempt = None
            self._push_solve_interval = None
        interval = "--"
        if self._push_last_attempt is not None:
            age = max(0.0, now - self._push_last_attempt)
            if age > max(5.0, 2 * (self._push_solve_interval or 0)):
                interval = f">{min(age, 999):.0f}s"
            elif self._push_solve_interval is not None:
                seconds = min(self._push_solve_interval, 999)
                interval = f"{seconds:.1f}s" if seconds < 100 else f"{seconds:.0f}s"

        def speed_text(value, minimum, maximum):
            try:
                value = float(value)
                if math.isfinite(value) and minimum <= value <= maximum:
                    return f"{value:g}"
            except (TypeError, ValueError):
                pass
            return "--"

        manual = speed_text(mount.get("manual_slew_rate"), 0, 9)
        saved_guide = speed_text(mount.get("pulse_guide_rate"), 0.25, 1)
        waiting = bool(mount.get("guide_rate_waiting"))
        applied_guide = speed_text(
            mount.get(
                "pulse_guide_rate_requested" if waiting else "pulse_guide_rate_active"
            ),
            0.25,
            1,
        )
        guide_speed = saved_guide
        if applied_guide != "--" and applied_guide != saved_guide:
            guide_speed += ">" + applied_guide
        if waiting:
            guide_speed += "?"
        suffix = f" S{interval} M{manual} G{guide_speed}"
        # Retain the numerical fields on narrow displays / long translations.
        # Only the movement label is shortened when the small font won't fit.
        font = self.fonts.small.font
        width = self.display_class.resX - 2 * PUSH_MARGIN
        while movement and self.draw.textlength(movement + suffix, font=font) > width:
            movement = movement[:-1]
        text = movement + suffix
        self.draw.text(
            (
                PUSH_MARGIN,
                self._push_footer_layout()[1],
            ),
            text,
            font=font,
            fill=self.colors.get(192),
            anchor="lt",
        )

    def _render_push_tracking_border(self):
        """Mark optical arrival; blink while its solve confirmation is stale."""
        mount = getattr(self, "_push_mount_status", {})
        guide = getattr(self, "_push_guide_status", {})
        state = str(mount.get("state", ""))
        recovering = (
            guide.get("tracking_guide_state") == "recovering_goto"
            and guide.get("tracking_guide_recovery_mode") == "goto"
            and not guide.get("tracking_guide_suspended")
        )
        if (
            guide.get("phase") not in {"complete", "tracking"}
            or not guide.get("optical_arrival_confirmed")
            or (mount.get("tracking_enabled") is not True and not recovering)
            or (mount.get("mount_motion_active") and not recovering)
            or (mount.get("goto_motion_active") and not recovering)
            or mount.get("manual_motion_direction")
            or state in INDI_PROBLEM_STATES
            or (state in {"moving", "slewing"} and not recovering)
            or state.endswith("_failed")
            or guide.get("service_state") == "error"
            or guide.get("tracking_guide_state") == "failed"
        ):
            return
        for key in ("park_state", "driver_mount_status"):
            value = str(mount.get(key, "")).lower()
            if "park" in value and "unpark" not in value:
                return
        target = _push_display_target(self.object, guide)
        if not _same_push_target(
            target, guide.get("tracking_target_ra"), guide.get("tracking_target_dec")
        ):
            return

        # IMU estimates may remain fresh during cloud cover. Only a successful
        # camera solve renews the arrival indicator's optical confirmation.
        solution = self.shared_state.solution()
        try:
            success = float(getattr(solution, "last_solve_success", 0.0))
            age = time.time() - success
            solve_fresh = (
                math.isfinite(age)
                and success > 0
                and 0 <= age <= PUSH_SOLVE_STALE_SECONDS
            )
        except (TypeError, ValueError):
            solve_fresh = False
        # Arrival is retained during automatic recovery. Blink until its
        # movement/solve check finishes instead of making it look cancelled.
        if (not solve_fresh or recovering) and (
            time.monotonic() % (2 * PUSH_BORDER_BLINK_SECONDS)
            >= PUSH_BORDER_BLINK_SECONDS
        ):
            return

        # The dark outer edge survives bright camera backgrounds; the bright
        # inner edge survives dark ones. Use the display palette for night mode.
        right, bottom = self.display_class.resX - 1, self.display_class.resY - 1
        top = self.display_class.titlebar_height + 1
        self.draw.rectangle((0, top, right, bottom), outline=self.colors.get(0))
        self.draw.rectangle(
            (1, top + 1, right - 1, bottom - 1), outline=self.colors.get(255)
        )

    def _check_catalog_initialized(self):
        code = self.object.catalog_code
        if code in ["PUSH", "USER", "OBS"]:
            # In-memory objects with no backing catalog: pushed from a
            # planetarium app such as SkySafari or Stellarium (PUSH),
            # user-created (USER), or observing-list coordinate objects (OBS).
            # They're always "ready"; there's no catalog to initialize.
            return True
        catalog = self.catalogs.get_catalog_by_code(code)
        return catalog and catalog.initialized

    @staticmethod
    def _push_text_height(font, text="Ag012°"):
        box = font.getbbox(text)
        return box[3] - box[1]

    def _push_footer_layout(self):
        status_y = (
            self.display_class.resY
            - PUSH_MARGIN
            - self._push_text_height(self.fonts.small.font)
        )
        guidance_y = (
            status_y
            - PUSH_MARGIN
            - self._push_text_height(
                self.fonts.base.font,
                "Ag012°"
                + "".join(
                    getattr(self, name, "")
                    for name in (
                        "_LEFT_ARROW",
                        "_RIGHT_ARROW",
                        "_UP_ARROW",
                        "_DOWN_ARROW",
                    )
                ),
            )
        )
        return guidance_y, status_y

    def _push_guidance_coordinates(self):
        """Select display coordinates only; never change control or tracking."""
        status = getattr(self, "_push_pointing_status", {})
        mount = status.get("mount")
        if self._effective_goto_method() == "indi_mount":
            return self._push_coordinate(mount)

        solved = status.get("solved")
        solve_meta = self._push_metadata(solved)
        mount_meta = self._push_metadata(mount)
        if (
            mount_uses_catalog_coordinates(mount_meta)
            and mount.get("aligned")
            and goto_readback_active(
                mount_meta, mount.get("timestamp"), solve_meta.get("last_solve_success")
            )
        ):
            coordinate = self._push_coordinate(mount)
            if coordinate is not None:
                return coordinate

        for sample in (status.get("display"), solved):
            coordinate = self._push_coordinate(sample)
            if coordinate is not None:
                return coordinate

        # The startup heading can be many degrees away from the optical frame.
        # Never switch back to it when a plate anchor goes stale.
        imu = status.get("imu")
        if solve_meta.get("has_plate_anchor") and not self._push_metadata(imu).get(
            "alignment_applied"
        ):
            return None
        return self._push_coordinate(imu)

    @staticmethod
    def _push_metadata(sample):
        meta = sample.get("metadata") if isinstance(sample, dict) else None
        return meta if isinstance(meta, dict) else {}

    def _push_coordinate(self, sample):
        if not isinstance(sample, dict) or not sample.get("valid"):
            return None
        sources = {
            "solve": "S",
            "imu_fallback": "I",
            "pifinder_imu_estimate": "I",
            "mount": "M",
            "visual_estimate": "V",
        }
        try:
            source = sources.get(sample.get("source"))
            if source is None:
                return None
            meta = self._push_metadata(sample)
            now = time.time()
            stamp = float(sample["timestamp"])
            max_age = PUSH_SOLVE_STALE_SECONDS if source == "S" else 5
            if not 0 <= now - stamp <= max_age:
                # A stationary IMU keeps observing without advancing the
                # estimate timestamp. This confirms an estimate, never a solve.
                observed = meta.get("imu_observed_time")
                if not (
                    sample["source"] in {"solve", "pifinder_imu_estimate"}
                    and meta.get("has_plate_anchor")
                    and observed is not None
                    and 0 < stamp <= observed
                    and 0 <= now - observed <= 5
                ):
                    return None
                source = "I"
            pixel = meta.get("target_pixel")
            if pixel is not None and tuple(pixel) != tuple(
                self.shared_state.target_pixel()
            ):
                return None
            ra, dec = float(sample["ra"]), float(sample["dec"])
            if not (
                math.isfinite(ra)
                and math.isfinite(dec)
                and 0 <= ra < 360
                and -90 <= dec <= 90
            ):
                return None
            return source, ra, dec
        except (KeyError, TypeError, ValueError):
            return None

    def _push_observer_location(self):
        """Use the saved observing site for display when GPS has no fix."""
        location = self.shared_state.location()
        if location is not None and location.lock:
            return location
        configured = self.config_object.get_option("locations.default", None)
        if configured is None:
            return None
        try:
            lat = float(configured.latitude)
            lon = float(configured.longitude)
            altitude = float(configured.height)
            if not (
                math.isfinite(lat)
                and -90 <= lat <= 90
                and math.isfinite(lon)
                and -180 <= lon <= 180
                and math.isfinite(altitude)
            ):
                return None
            # A local calculation context only: never set the shared GPS lock.
            return Location(
                lat=lat,
                lon=lon,
                altitude=altitude,
                source=f"CONFIG: {configured.name}",
                lock=True,
            )
        except (AttributeError, TypeError, ValueError):
            return None

    def _render_compact_guidance(self):
        coordinate = self._push_guidance_coordinates()
        text = "--  --"
        if (
            coordinate is not None
            and self._check_catalog_initialized()
            and self.object.ra is not None
            and self.object.dec is not None
        ):
            source, ra, dec = coordinate
            # Match the coordinate publisher's epoch before GPS/manual time
            # initializes shared state. Do not change the shared clock or lock.
            dt = self.shared_state.datetime()
            if dt is None:
                dt = datetime.now(timezone.utc)
            target = _push_display_target(
                self.object, getattr(self, "_push_guide_status", {})
            )
            errors = calc_utils.pointing_axis_errors(
                ra,
                dec,
                target.ra,
                target.dec,
                self.mount_type,
                self._push_observer_location(),
                dt,
            )
            if errors is not None and all(
                v is not None and math.isfinite(v) for v in errors
            ):
                az_arrow, az, alt_arrow, alt = pointing_arrows(
                    self, *errors, self.mount_type
                )

                def amount(value):
                    decimals = 3 if value < 0.2 else 2 if value < 1 else 1
                    return f"{value:.{decimals}f}°"

                text = f"{source} {az_arrow}{amount(az)} {alt_arrow}{amount(alt)}"
        available = self.display_class.resX - 2 * PUSH_MARGIN
        font = self.fonts.base.font
        if self.draw.textlength(text, font=font) > available:
            font = self.fonts.small.font
        # Keep both signed distances intact; the optional source goes first.
        if self.draw.textlength(text, font=font) > available and coordinate is not None:
            text = text[2:]
        self.draw.text(
            (PUSH_MARGIN, self._push_footer_layout()[0]),
            text,
            font=font,
            fill=self.colors.get(255),
            anchor="lt",
        )

    def _render_pointing_instructions(self, compact=False):
        self._refresh_push_status()
        if compact:
            self._render_compact_guidance()
            return
        font = self.fonts.large
        anchor_1 = self._pointing_msg_anchor_1
        anchor_2 = self._pointing_msg_anchor_2
        # Pointing Instructions
        if not self.shared_state.solution().has_pointing():
            self.draw.text(
                anchor_1,
                _("No solve"),  # TRANSLATORS: No solve yet... (Part 1/2)
                font=font.font,
                fill=self.colors.get(255),
            )
            self.draw.text(
                anchor_2,
                _("yet{elipsis}").format(
                    elipsis="." * int(self._elipsis_count / 10)
                ),  # TRANSLATORS: No solve yet... (Part 2/2)
                font=font.font,
                fill=self.colors.get(255),
            )
            self._elipsis_count += 1
            if self._elipsis_count > 39:
                self._elipsis_count = 0
            return

        if not self.shared_state.altaz_ready():
            self.draw.text(
                anchor_1,
                _("Searching"),  # TRANSLATORS: Searching for GPS (Part 1/2)
                font=font.font,
                fill=self.colors.get(255),
            )
            self.draw.text(
                anchor_2,
                _("for GPS{elipsis}").format(
                    elipsis="." * int(self._elipsis_count / 10)
                ),  # TRANSLATORS: Searching for GPS (Part 2/2)
                font=font.font,
                fill=self.colors.get(255),
            )
            self._elipsis_count += 1
            if self._elipsis_count > 39:
                self._elipsis_count = 0
            return

        if not self._check_catalog_initialized():
            self.draw.text(
                anchor_1,
                _("Calculating"),
                font=font.font,
                fill=self.colors.get(255),
            )
            self.draw.text(
                anchor_2,
                _("positions") + "." * int(self._elipsis_count / 10),
                font=font.font,
                fill=self.colors.get(255),
            )
            self._elipsis_count += 1
            if self._elipsis_count > 39:
                self._elipsis_count = 0
            return

        indicator_color = 255 if self._unmoved else 128
        display_solution = self._push_display_solution()
        point_az, point_alt = calc_utils.aim_degrees(
            self.shared_state,
            self.mount_type,
            self.screen_direction,
            _push_display_target(self.object, self._push_guide_status),
            solution=display_solution,
        )

        # Check if aim_degrees returned valid values
        if point_az is None or point_alt is None:
            # No valid pointing data available
            self.draw.text(
                anchor_1,
                _("Calculating"),
                font=font.font,
                fill=self.colors.get(255),
            )
            self.draw.text(
                anchor_2,
                _("position") + "." * int(self._elipsis_count / 10),
                font=font.font,
                fill=self.colors.get(255),
            )
            self._elipsis_count += 1
            if self._elipsis_count > 39:
                self._elipsis_count = 0
            return

        draw_pointing_instructions(
            self,
            point_az,
            point_alt,
            indicator_color,
            self.mount_type,
            bottom_padding=self.fonts.small.height + 2 * PUSH_MARGIN,
            horizontal_padding=PUSH_MARGIN,
        )

    def _render_camera_push(self):
        """Overlay guidance on the already rotated, 512-space camera preview."""
        width, height = self.display_class.resolution
        top = self.display_class.titlebar_height
        zoom_factor = 2**self.camera_zoom_level
        target = self.shared_state.target_pixel()
        center, side = render_camera_view(
            self.screen,
            self.camera_image,
            self.colors.get(255),
            self.camera_zoom_level,
            target,
            top=top,
            ui=self,
        )

        self._chart_visible = False
        if center is not None or self._chart_overlay:
            if not hasattr(self, "_camera_optics"):
                self._camera_optics = OpticalTrainResolver()
            fov = self._camera_optics.resolve(
                self.shared_state.camera_type(),
                self.shared_state.camera_lens(),
                manual_focal_from_state(self.shared_state),
            ).fov_degrees
            solution = self.shared_state.solution()
            fov = camera_fov(solution, fov)
            if self._chart_overlay:
                self._chart_visible = self._camera_chart.draw(
                    self.screen,
                    solution,
                    fov,
                    target,
                    self.camera_zoom_level,
                    top,
                    side,
                    _push_display_target(
                        self.object, getattr(self, "_push_guide_status", {})
                    ),
                    self.config_object,
                    PUSH_SOLVE_STALE_SECONDS,
                )

        # Dim the text bands enough for readability while retaining the image.
        header = (
            f"{zoom_factor}x  "
            f"{_(OBJ_TYPES.get(self.object.obj_type, 'Unknown'))}  {self.object.const}"
        )
        if self._chart_overlay:
            label = "IMU MAP" if self._camera_chart.estimated else "MAP"
            header = (label if self._chart_visible else "MAP?") + " " + header
        header_bottom = (
            top
            + self._push_text_height(self.fonts.small.font, header)
            + 2 * PUSH_MARGIN
            - 1
        )
        footer_top = self._push_footer_layout()[0] - PUSH_MARGIN
        for y0, y1 in ((top, header_bottom), (footer_top, height - 1)):
            self.draw.rectangle((0, y0, width - 1, y1), fill=(0, 0, 0, 144))

        def fitted_text(text, y, font):
            while (
                text and self.draw.textlength(text, font=font) > width - 2 * PUSH_MARGIN
            ):
                text = text[:-1]
            self.draw.text(
                (PUSH_MARGIN, y),
                text,
                font=font,
                fill=self.colors.get(255),
                anchor="lt",
            )

        fitted_text(
            header,
            top + PUSH_MARGIN,
            self.fonts.small.font,
        )
        self._render_pointing_instructions(compact=True)
        self._render_push_status()

        # target_pixel is (Y, X) in the SAME rotated 512x512 space as frame;
        # no extra camera or telescope rotation should be applied here.
        if center is not None:
            cx, cy = center
            draw_reticle(
                self.draw,
                (cx, cy),
                side * zoom_factor / fov,
                self.colors.get(255),
                outline=self.colors.get(0),
                diameters=reticle_diameters(fov, zoom_factor),
                eyepiece=eyepiece_fov(self.config_object),
                field=fov,
                camera=True,
            )
            # Direction uses the original target pixel and full camera FOV.
            self._draw_camera_pointer((cx, cy), side, target, fov)

        self._render_push_tracking_border()

    def _draw_camera_pointer(self, center, side, target_pixel, fov):
        solution = self.shared_state.solution()
        if not solution or not solution.has_pointing():
            return
        camera = solution.pointing.camera.estimate
        if camera is None or self.object.ra is None or self.object.dec is None:
            return
        target = _push_display_target(
            self.object, getattr(self, "_push_guide_status", {})
        )
        angle = target_direction(
            camera,
            target.ra,
            target.dec,
            target_pixel,
            fov,
            projection=getattr(solution, "alignment_projection", None),
        )
        if angle is None:
            return
        draw_pointer(
            self.screen,
            center,
            side,
            angle,
            self.colors.get(255),
            outline=self.colors.get(0),
        )

    def update(self, force=True):
        # Clear Screen
        self.clear_screen()

        if self.object_display_mode == DM_CAMERA:
            self._render_camera_push()
            return self.screen_update()

        # paste image
        if self.object_display_mode in [DM_POSS, DM_SDSS]:
            self.screen.paste(self.object_image)

        if self.object_display_mode == DM_DESC or self.object_display_mode == DM_LOCATE:
            # catalog and entry field i.e. NGC-311
            self.refresh_designator()
            desc_available_lines = 4
            # Header lines sit just below the title bar; type/const stacks one
            # large-font line below the designator (derived so they track res).
            desig_y = self.display_class.titlebar_height + 3
            typeconst_y = desig_y + self.fonts.large.height
            desig = self.texts["designator"]
            left = PUSH_MARGIN if self.object_display_mode == DM_LOCATE else 0
            desig.draw((left, desig_y))

            # Object TYPE and Constellation i.e. 'Galaxy    PER'
            typeconst = self.texts.get("type-const")
            if typeconst:
                typeconst.draw((left, typeconst_y))

        if self.object_display_mode == DM_LOCATE:
            self._render_pointing_instructions()
            self._render_push_status()
            self._render_push_tracking_border()

        elif self.object_display_mode == DM_DESC:
            # Object Magnitude and size i.e. 'Mag:4.0   Sz:7"'
            magsize = self.texts.get("magsize")
            # Start just below the type/const header (derived; 52 on the 128
            # panel, lower on taller panels so it doesn't crowd the header).
            posy = typeconst_y + self.fonts.bold.height + 3
            if magsize and magsize.text.strip():
                if self.object:
                    # check for visibility and adjust mag/size text color
                    obj_altitude = calc_utils.calc_object_altitude(
                        self.shared_state, self.object
                    )

                    if obj_altitude:
                        if obj_altitude < 10:
                            # Not really visible
                            magsize.set_color = self.colors.get(128)
                magsize.draw((0, posy))
                posy += 17
            else:
                posy += 3
                desc_available_lines += 1  # extra lines for description

            # Common names for this object, i.e. M13 -> Hercules cluster
            aka = self.texts.get("aka")
            if aka and aka.text.strip():
                aka.draw((0, posy))
                posy += 11
            else:
                desc_available_lines += 1  # extra lines for description

            # Remaining lines with object description
            desc = self.texts.get("desc")
            if desc:
                desc.set_available_lines(desc_available_lines)
                desc.draw((0, posy))

        elif self.object_display_mode == DM_CONTRAST:
            # Display contrast reserve explanation page
            y_pos = 20

            # Title
            self.draw.text(
                (0, y_pos),
                _("Contrast Reserve"),
                font=self.fonts.base.font,
                fill=self.colors.get(255),
            )
            y_pos += 14

            # Display the contrast value
            contrast = self.texts.get("contrast_reserve")

            if self.contrast:
                contrast_display = f"CR: {self.contrast}"
                self.draw.text(
                    (0, y_pos),
                    contrast_display,
                    font=self.fonts.bold.font,
                    fill=self.colors.get(255),
                )
                y_pos += 17

                # Display the interpretation
                if contrast and contrast.text.strip():
                    contrast.draw((0, y_pos))
                    y_pos += 17
            else:
                self.draw.text(
                    (0, y_pos),
                    _("No contrast data"),
                    font=self.fonts.base.font,
                    fill=self.colors.get(128),
                )
                y_pos += 14

            # Add explanation about what CR means
            explanation_lines = [
                _(
                    "CR measures object"
                ),  # TRANSLATORS: Contrast reserve explanation line 1
                _(
                    "visibility based on"
                ),  # TRANSLATORS: Contrast reserve explanation line 2
                _(
                    "sky brightness,"
                ),  # TRANSLATORS: Contrast reserve explanation line 3
                _(
                    "telescope, and EP."
                ),  # TRANSLATORS: Contrast reserve explanation (EP = entrance pupil) line 4
            ]

            for line in explanation_lines:
                self.draw.text(
                    (0, y_pos),
                    line,
                    font=self.fonts.base.font,
                    fill=self.colors.get(200),
                )
                y_pos += 11

        return self.screen_update()

    def cycle_display_mode(self):
        """
        Cycle through available display modes
        for a module.  Invoked when the square
        key is pressed
        """
        self._chart_overlay = self._chart_visible = False
        # Cycle: LOCATE -> CAMERA -> POSS -> DESC -> CONTRAST -> LOCATE
        if self.object_display_mode == DM_LOCATE:
            self.object_display_mode = DM_CAMERA
        elif self.object_display_mode == DM_CAMERA:
            self.object_display_mode = DM_POSS
        elif self.object_display_mode == DM_POSS:
            self.object_display_mode = DM_DESC
        elif self.object_display_mode == DM_DESC:
            self.object_display_mode = DM_CONTRAST
        else:  # DM_CONTRAST or any other mode
            self.object_display_mode = DM_LOCATE
        self.update_object_info()
        self.update()

    def maybe_add_to_recents(self):
        if self.activation_time < time.time() - self.__ACTIVATION_TIMEOUT:
            self.ui_state.add_recent(self.object)
            self.active()  # reset activation time

    def scroll_object(self, direction: int) -> None:
        current_index = _listing_index(self.object_list, self.object, self.object_index)
        if current_index is None:
            # Not in the list it was opened with: nothing to step from.
            return
        current_index += direction
        if current_index < 0:
            current_index = 0
        if current_index >= len(self.object_list):
            current_index = len(self.object_list) - 1

        self.object_index = current_index
        self.object = self.object_list[current_index]
        self.update_object_info()
        self.update()

    def mm_cancel(self, _marking_menu, _menu_item) -> bool:
        """
        Do nothing....
        """
        return True

    def mm_align(self, _marking_menu, _menu_item) -> bool:
        """
        Called from marking menu to align on curent object
        """
        self.message(_("Aligning..."), 0.1)
        if align_on_radec(
            self.object.ra,
            self.object.dec,
            self.command_queues,
            self.config_object,
            self.shared_state,
            body=(
                self.object.names[0].upper()
                if self.object.catalog_code == "PL" and self.object.names
                else None
            ),
            identify_planets=False,
        ):
            self.message(
                _("Alignment requested")
                if self.config_object.get_option(
                    "smooth_tracking_target_integration_enabled", False
                )
                else _("Aligned!"),
                1,
            )
        else:
            self.message(_("Too Far"), 2)

        return True

    def _mount_control_queue(self):
        if not self.config_object.get_option("mount_control", False):
            return None
        return self.command_queues.get("mountcontrol")

    def _current_pointing_radec(self):
        solution = self.shared_state.solution()
        if not solution or not solution.has_pointing():
            return None
        aligned = solution.pointing.aligned.estimate
        if aligned is None:
            return None
        return aligned.RA, aligned.Dec

    def _push_display_solution(self):
        if not hasattr(self, "_display_pointing"):
            self._display_pointing = DisplayPointing()
        return self._display_pointing.solution(
            self.shared_state.solution(),
            self.shared_state.imu(),
            get_imu_mount(self.config_object.get_option),
            self._push_mount_status
            if self.config_object.get_option("mount_control", False)
            else {},
            solve_rotation_deg=getattr(
                self.shared_state, "solve_image_rotation", lambda: None
            )(),
        )

    def key_number(self, number):
        """Cardinal keys nudge the mount, 0/5/7 are discrete commands (GoTo uses
        this object) and 9/3 adjust the slew rate. Held cardinal keys move for
        as long as they are held."""
        self._mount_key(
            number,
            target=(self.object.ra, self.object.dec),
            target_object=self.object,
        )

    def key_number_press(self, number=None):
        self._mount_key_press(
            number,
            target=(self.object.ra, self.object.dec),
            target_object=self.object,
        )

    def key_number_release(self, number=None):
        self._mount_key_release(number)

    def key_goto(self):
        self.key_number_press(5)

    def key_text(self, char: str = ""):
        self._guide_key_text(char)

    def key_text_press(self, char: str = ""):
        self._guide_key_text_press(char)

    def key_text_release(self, char: str = ""):
        self._guide_key_text_release(char)

    def key_down(self):
        self.maybe_add_to_recents()
        self.scroll_object(1)

    def key_up(self):
        self.maybe_add_to_recents()
        self.scroll_object(-1)

    def key_left(self):
        if self._chart_overlay:
            self._chart_overlay = self._chart_visible = False
            self.update()
            return False
        self.maybe_add_to_recents()
        return True

    def key_right(self):
        """From Chart, insert the mapped camera view before the log."""
        if (
            self._camera_chart is not None
            and self.object_display_mode == DM_CAMERA
            and not self._chart_overlay
        ):
            self._chart_overlay = True
            self.update()
            return
        self.maybe_add_to_recents()
        solution = self.shared_state.solution()
        if solution is None or not solution.has_pointing():
            return
        object_item_definition = {
            "name": _("LOG"),
            "class": UILog,
            "object": self.object,
        }
        self.add_to_stack(object_item_definition)

    def change_fov(self, direction):
        self.config_object.equipment.cycle_eyepieces(direction)
        self.update_object_info()
        self.update()

    def key_plus(self):
        if self.object_display_mode == DM_CAMERA:
            self.camera_zoom_level = min(2, self.camera_zoom_level + 1)
            self.update()
        elif self.object_display_mode == DM_DESC:
            self.descTextLayout.next()
            typeconst = self.texts.get("type-const")
            if typeconst and isinstance(typeconst, TextLayouter):
                typeconst.next()
        else:
            self.change_fov(1)

    def key_minus(self):
        if self.object_display_mode == DM_CAMERA:
            self.camera_zoom_level = max(0, self.camera_zoom_level - 1)
            self.update()
        elif self.object_display_mode == DM_DESC:
            self.descTextLayout.previous()
            typeconst = self.texts.get("type-const")
            if typeconst and isinstance(typeconst, TextLayouter):
                typeconst.previous()
        else:
            self.change_fov(-1)

    def serialize_ui_state(self) -> dict:
        """
        Serialize the current state of the object details for inter-process communication
        """
        try:
            # Get display mode name
            display_modes = {
                DM_DESC: "description",
                DM_LOCATE: "locate",
                DM_CAMERA: "camera",
                DM_CONTRAST: "contrast",
                DM_POSS: "poss_image",
                DM_SDSS: "sdss_image",
            }

            # Serialize the object information safely
            object_info = {}
            if self.object:
                object_info = {
                    "display_name": getattr(
                        self.object, "display_name", str(self.object)
                    ),
                    "object_type": getattr(self.object, "obj_type", "Unknown"),
                    "catalog": getattr(self.object, "catalog", "Unknown"),
                    "sequence": getattr(self.object, "sequence", ""),
                    "ra": getattr(self.object, "ra", None),
                    "dec": getattr(self.object, "dec", None),
                    "magnitude": str(getattr(self.object, "magnitude", "Unknown")),
                    "size": str(getattr(self.object, "size", "Unknown")),
                    "const": getattr(self.object, "const", "Unknown"),
                }

            # Get observation count safely
            observation_count = 0
            try:
                if hasattr(self, "observations_db") and self.object:
                    observation_count = (
                        self.observations_db.get_observation_count(
                            self.object.catalog, self.object.sequence
                        )
                        if hasattr(self.object, "catalog")
                        and hasattr(self.object, "sequence")
                        else 0
                    )
            except Exception:
                observation_count = 0

            # Get pointing instructions based on mount type
            pointing_info = {}
            try:
                if self.object:
                    point_val1, point_val2 = calc_utils.aim_degrees(
                        self.shared_state,
                        self.mount_type,
                        self.screen_direction,
                        self.object,
                    )

                    if point_val1 is not None and point_val2 is not None:
                        if self.mount_type == "Alt/Az":
                            pointing_info = {
                                "point_az": round(point_val1, 2),
                                "point_alt": round(point_val2, 2),
                                "mount_type": "Alt/Az",
                            }
                        else:  # EQ Mount
                            pointing_info = {
                                "point_ra": round(point_val1, 2),
                                "point_dec": round(point_val2, 2),
                                "mount_type": "EQ",
                            }
            except Exception:
                pointing_info = {"error": "Could not calculate pointing instructions"}

            return {
                "object": object_info,
                "display_mode": display_modes.get(self.object_display_mode, "unknown"),
                "chart_overlay": self._chart_overlay,
                "chart_overlay_visible": self._chart_visible,
                "chart_overlay_estimated": self._chart_visible
                and self._camera_chart.estimated,
                # `is not None`, not truthiness: a Nearby-sorted list arrives as
                # the NumPy object array get_closest_objects returns, and
                # bool() on a multi-element array raises. The raise was caught
                # below, so every object opened from a Nearby list serialised
                # as an error instead of state.
                "object_list_length": len(self.object_list)
                if self.object_list is not None
                else 0,
                "observation_count": observation_count,
                "has_image": self.object_image is not None,
                "screen_direction": self.screen_direction,
                "mount_type": self.mount_type,
                "pointing": pointing_info,
            }
        except Exception as e:
            return {"error": f"Failed to serialize object details state: {str(e)}"}
