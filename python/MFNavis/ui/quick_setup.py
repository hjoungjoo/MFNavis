"""Guided LCD settings. Navigation only edits a private draft."""

import logging
from typing import TYPE_CHECKING

from PiFinder.board_config import A0_MODE
from PiFinder.ui import callbacks
from PiFinder.ui.base import GuideKeyMixin, UIModule
from PiFinder.ui.text_menu import brightness_choices, screen_off_menu

if TYPE_CHECKING:
    from gettext import gettext as _

logger = logging.getLogger(__name__)

_STEPS = (
    "language",
    "screen_direction",
    "mount_type",
    "mount_control",
    "indi_goto_method",
    "indi_tracking_guide_enabled",
    "camera_exp",
    "chart_center_object",
    "display_brightness",
    "keypad_brightness",
    "sleep_timeout",
    "screen_off_timeout",
)


class UIQuickSetup(GuideKeyMixin, UIModule):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from PiFinder.ui.menu_structure import QUICK_OPTIONS

        self.options = {**QUICK_OPTIONS, "screen_off_timeout": screen_off_menu()}
        self.a0 = self.config_object.get_option("board_mode") == A0_MODE
        self.initial = {}
        self.choices = {}
        for key in _STEPS:
            items = self.options[key]["items"]
            value = self.config_object.get_option(key, items[0]["value"])
            self.initial[key] = value
            if key == "display_brightness":
                items = brightness_choices(items, value)
            # Preserve custom exposures and other values between preset levels.
            self.choices[key] = {item["value"]: item["name"] for item in items}
            if value not in self.choices[key]:
                self.choices[key][value] = (
                    f"{value/1e6:g}s"
                    if key == "camera_exp" and isinstance(value, (int, float))
                    else str(value)
                )
        self.draft = self.initial.copy()
        self.index = 0
        self.review_index = 0

    @property
    def steps(self):
        # Dependencies always precede their children, so the cursor stays
        # on the same question even when the number of steps changes.
        return [
            key
            for key in _STEPS
            if not (key == "screen_direction" and self.a0)
            and not (key.startswith("indi_") and not self.draft["mount_control"])
            and not (
                key == "screen_off_timeout"
                and (not self.a0 or self.draft["sleep_timeout"] == "Off")
            )
        ]

    @property
    def changes(self):
        return {
            key: self.draft[key]
            for key in self.steps
            if self.draft[key] != self.initial[key]
        }

    def _restart(self):
        return any(self.options[key].get("restart") for key in self.changes)

    def _move(self, delta):
        if self.index == len(self.steps):
            self.review_index = (self.review_index + delta) % max(1, len(self.changes))
            return
        key = self.steps[self.index]
        values = list(self.choices[key])
        pos = values.index(self.draft[key])
        self.draft[key] = values[(pos + delta) % len(values)]

    def key_up(self):
        self._move(-1)

    def key_down(self):
        self._move(1)

    def key_left(self):
        if self.index == 0:
            return True
        self.index -= 1
        self.review_index = 0
        return False

    def key_right(self):
        if self.index < len(self.steps):
            self.index += 1

    def key_square(self):
        if self.index < len(self.steps):
            self.key_right()
            return
        changes = self.changes
        if changes:
            cfg = self.config_object
            try:
                # An older debounced edit must not overwrite this transaction.
                if hasattr(cfg, "flush_saves"):
                    cfg.flush_saves()
                cfg.set_options(changes)
            except Exception:
                logger.exception("Failed to save Quick settings")
                self.message(_("Save failed"), 2)
                return
            if self._restart():
                callbacks.restart_pifinder(self)
            else:
                if "camera_exp" in changes:
                    callbacks.set_exposure(self)
                if {"display_brightness", "keypad_brightness"} & changes.keys():
                    callbacks.apply_brightness(self)
                if {"indi_goto_method", "indi_tracking_guide_enabled"} & changes.keys():
                    callbacks.reload_config(self)
                else:
                    self.message(_("Saved"), 1)
        self.remove_from_stack()

    def _line(self, fraction, text, font, light=255):
        width, height = self.display_class.resolution
        top = self.display_class.titlebar_height
        for face in (font, self.fonts.base, self.fonts.small):
            left, upper, right, lower = face.font.getbbox(text)
            if right - left <= width - 4:
                break
        x = (width - right - left) // 2
        y = top + round((height - top) * fraction) - (upper + lower) // 2
        self.draw.text((x, y), text, font=face.font, fill=self.colors.get(light))

    def update(self, force=False):
        self.clear_screen()
        steps = self.steps
        review = self.index == len(steps)
        if review:
            changes = list(self.changes)
            if not changes:
                self._line(0.36, _("No changes"), self.fonts.bold)
                self._line(0.72, _(" Finish"), self.fonts.bold)
                self._line(0.91, _(" Back"), self.fonts.base, 160)
                return self.screen_update(button_hints=False)
            key = changes[self.review_index]
            heading = _("Review") + f" {self.review_index+1}/{len(changes)}"
            action = _(" Save + restart") if self._restart() else _(" Save")
            navigation = _(" Back   View")
        else:
            key = steps[self.index]
            heading = f"{self.index+1} / {len(steps)}"
            action = _(" Change")
            navigation = _(" Exit  Next ") if self.index == 0 else _(" Back  Next ")
        self._line(0.1, heading, self.fonts.base, 180)
        self._line(0.3, _(self.options[key]["name"]), self.fonts.bold)
        width, height = self.display_class.resolution
        top = self.display_class.titlebar_height
        mid = top + (height - top) // 2
        radius = (height - top) // 9
        self.draw.rectangle(
            (3, mid - radius, width - 4, mid + radius), outline=self.colors.get(160)
        )
        value = self.draft[key]
        text = _(self.choices[key][value])
        if key == "display_brightness":
            text += "/255"
        self._line(0.5, text, self.fonts.large)
        self._line(0.73, action, self.fonts.bold)
        self._line(0.91, navigation, self.fonts.base, 180)
        self.screen_update(button_hints=False)
