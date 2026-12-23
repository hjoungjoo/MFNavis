"""Main-process routing and indicators for the physical MFNavis keypad."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from PiFinder import power
from PiFinder.keyboard_interface import KeyboardInterface as K
from PiFinder.keypad_a0 import KEYS
from PiFinder.pointing_coordinate_service import valid_radec
from PiFinder.tracking_commands import control_epoch
from PiFinder.ui.align_daytime import UIAlignDaytime
from PiFinder.ui.base import GuideKeyMixin, UIModule, mount_ready, recent_status
from PiFinder.ui.chart import UIChart
from PiFinder.ui.dateentry import UIDateEntry
from PiFinder.ui.indi import UIIndiBacklash, UIIndiGuide, UIIndiMultiPointAlign
from PiFinder.ui.locationentry import UILocationEntry
from PiFinder.ui.object_details import UIObjectDetails
from PiFinder.ui.object_list import UIObjectList
from PiFinder.ui.radec_entry import UIRADecEntry
from PiFinder.ui.sqm_sweep import SweepState, UISQMSweep
from PiFinder.ui.textentry import UITextEntry
from PiFinder.ui.timeentry import UITimeEntry

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


def prefers_numbers(page):
    # A numeric shortcut (e.g. 0 to cancel) alone doesn't make an input page.
    if isinstance(page, UIIndiMultiPointAlign):
        return page._stage in (page._STAGE_POINTS, page._STAGE_MODE)
    if isinstance(page, UISQMSweep):
        return page.state == SweepState.ASK_SQM
    return isinstance(
        page,
        (
            UIAlignDaytime,
            UIObjectList,
            UITextEntry,
            UIRADecEntry,
            UILocationEntry,
            UIDateEntry,
            UITimeEntry,
            UIIndiBacklash,
        ),
    )


def number_role(page):
    """Catalog search and data entry must keep all ten digits."""
    if isinstance(page, UIIndiMultiPointAlign):
        return "guide" if page._stage == page._STAGE_ADJUST else "input"
    if isinstance(page, UIIndiGuide):
        return "guide"
    if (
        isinstance(page, (UIObjectDetails, UIChart))
        or type(page).key_number_press is GuideKeyMixin.key_number_press
    ):
        return "mount"
    if type(page).key_number is UIModule.key_number:
        return "unused"
    return "input"


class A0Controls:
    _ENDED_GUIDE_PHASES = ("error", "stopped", "limit_exceeded")

    def __init__(self, menu, config, queues, align_queue):
        self.menu = menu
        self.config = config
        self.queues = queues
        self.align_queue = align_queue
        self.mount: dict = {}
        self.guide: dict = {}
        self.next_poll = 0.0
        self.align_until = 0.0
        self.align_id = 0
        self.next_led = 0.0
        self.previous_rate = None
        self.changing_rate = None
        self._numeric_page = None
        self._previous_mode = False

    def sync_numeric_mode(self, mode):
        # Apply once per entry. M remains authoritative on redraws and while
        # overlays are open. Adjacent input pages share the same return mode.
        page = self.page
        target = page if prefers_numbers(page) else None
        if target is not self._numeric_page:
            with mode.get_lock():
                if self._numeric_page is None:
                    self._previous_mode = bool(mode.value)
                mode.value = target is not None or self._previous_mode
            self._numeric_page = target
        numeric = bool(mode.value)
        if self.guide_page is not None:
            page.keypad_numeric_mode = numeric
        return numeric

    @property
    def page(self):
        return self.menu.stack[-1]

    @property
    def guide_page(self):
        # Multi Align has its own stages and controls.
        return self.page if type(self.page) is UIIndiGuide else None

    def poll(self, *, force=False):
        now = time.monotonic()
        if force or now >= self.next_poll:
            self.next_poll = now + 0.2
            self.mount = recent_status("mount_control_status.json")
            self.guide = recent_status("indi_goto_guide_status.json")

    def connected(self):
        self.poll()
        return self.config.get_option("mount_control", False) and mount_ready(
            self.mount
        )

    def block_number(self, code):
        if K.is_number_press_key(code):
            digit = K.number_from_press_keycode(code)
        elif K.is_number_release_key(code):
            digit = K.number_from_release_keycode(code)
        else:
            return False
        return digit in (1, 3, 7, 9) and number_role(self.page) in ("mount", "guide")

    def alignment_target(self):
        if isinstance(self.page, UIObjectDetails):
            obj = getattr(self.page, "object", None)
            return valid_radec(obj.ra, obj.dec) if obj is not None else None
        guide = self.guide
        if guide.get("phase") in self._ENDED_GUIDE_PHASES:
            return None
        if power.guide_mode(guide) or guide.get("phase") == "indi_mount_goto":
            for prefix in ("tracking_target", "active_target"):
                target = valid_radec(
                    guide.get(prefix + "_ra"), guide.get(prefix + "_dec")
                )
                if target is not None:
                    return target
        return None

    def aligning(self):
        if time.monotonic() < self.align_until:
            return True
        # A finished guide job cannot keep SW6 blocked or LED4 blinking.
        return self.guide.get("phase") not in self._ENDED_GUIDE_PHASES and bool(
            self.guide.get("user_arrival_pending")
            or self.guide.get("alignment_pending")
        )

    def execute(self, action):
        page = self.page
        self.poll(force=True)
        if action == "goto_method":
            page._toggle_goto_method()
        elif action == "goto_start":
            if not isinstance(page, (UIObjectDetails, UIChart)):
                return
            if not self.connected():
                self.menu.message(_("Mount offline"), 1)
                return
            self.menu.key_goto()
        elif action == "temporary_align":
            if self.aligning():
                return
            target = self.alignment_target()
            if target is None:
                self.menu.message(_("No target"), 1)
                return
            self.align_id += 1
            self.align_until = time.monotonic() + 5
            self.align_queue.put(
                (
                    self.align_id,
                    target,
                    page._effective_goto_method(),
                    control_epoch(self.queues["mountcontrol"]),
                    self.align_until,
                )
            )

    def alignment_result(self, request_id, result):
        if request_id != self.align_id:
            return
        # Allow the guide worker to publish the pending state.
        pending = result == "Alignment requested."
        self.align_until = time.monotonic() + (1.2 if pending else 0)
        if self.menu.error_dialog is None:
            self.menu.message(
                _("Alignment requested")
                if pending
                else _("Aligned!")
                if result == "Coordinates matched."
                else _("Alignment failed"),
                1,
            )

    def stop_all(self):
        # Do not let an outstanding jog or pending result re-arm motion.
        self.align_id += 1
        self.align_until = 0.0
        for page in self.menu.stack:
            page._guide_active_motion_direction = None
            if isinstance(page, UIIndiGuide):
                page._active_motion_direction = None
        command = {"type": "stop_movement", "stop_tracking": True}
        for key in ("mountcontrol", "goto_guide"):
            self.queues[key].put(command)
        if self.menu.error_dialog is None:
            self.menu.message(_("Mount Stop"), 1)

    def function_led_states(self, bindings):
        """Keep function and joystick states current, even during numeric entry."""
        online = self.connected()
        page = self.page
        mount, guide = self.mount, self.guide
        moving = mount.get("manual_motion_direction")
        running = bool(
            power.guide_mode(guide)
            or mount.get("goto_motion_active")
            or mount.get("mount_motion_type")
            in ("goto", "align_goto", "goto_refine_settle")
            or mount.get("tracking_enabled")
            or mount.get("guide_correction_enabled")
        )
        can_goto = (
            isinstance(page, (UIObjectDetails, UIChart))
            and page._effective_goto_method() != "off"
            and self.menu.help_images is None
            and not self.menu.marking_menu_stack
            and (
                page.goto_target()
                if isinstance(page, UIChart)
                else self.alignment_target()
            )
            is not None
        )
        actions = {
            "temporary_align": "blink"
            if self.aligning()
            else "on"
            if self.alignment_target() is not None
            else "dim",
            "goto_start": "blink" if running else "on" if can_goto else "dim",
            "stop_all": "on"
            if running or moving or mount.get("mount_motion_active")
            else "dim",
            "speed_up": "on",
            "speed_down": "on",
        }
        rate = mount.get("manual_slew_rate")
        if online and isinstance(rate, int):
            if mount.get("manual_speed_apply_state") in ("pending", "waiting_ack"):
                if self.previous_rate is not None and rate != self.previous_rate:
                    self.changing_rate = (
                        "speed_up" if rate > self.previous_rate else "speed_down"
                    )
                if self.changing_rate:
                    actions[self.changing_rate] = "blink"
            else:
                self.changing_rate = None
                if rate == 0:
                    actions["speed_down"] = "dim"
                if rate == 9:
                    actions["speed_up"] = "dim"
            self.previous_rate = rate
        if not online:
            self.previous_rate = self.changing_rate = None
            for action in ("speed_down", "speed_up", "goto_start", "stop_all"):
                actions[action] = "dim"
        # SW1 (L) has LED16, SW2 (R) has LED13.
        lights = {16: ("blink" if moving else "on") if online else "dim", 13: "on"}
        for sw in range(3, 15):
            key = KEYS[f"SW{sw}"]
            digit = key.number
            identity = key.identifier
            if digit not in (None, 3, 6):
                identity = f"A0_F{digit}"
            action = bindings.get(identity)
            if action:
                state = actions.get(action, "on")
                if action.startswith("mount_"):
                    state = "on" if online else "dim"
            elif digit is None:
                state = "on"  # Mode and Square
            elif digit in (3, 6):
                handler = "key_plus" if digit == 6 else "key_minus"
                state = (
                    "dim"
                    if getattr(type(page), handler) is getattr(UIModule, handler)
                    else "on"
                )
            else:
                state = "off"
            # The board routes SW3..SW14 to LED1..LED12 in switch order.
            lights[sw - 2] = state
        return lights
