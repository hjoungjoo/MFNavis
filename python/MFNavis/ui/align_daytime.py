#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Daytime alignment screen (issue #455).

A purely manual alignment that works in daylight, with no plate solve. The user
centres a distant object in the eyepiece; the rigidly-mounted camera sees that
object somewhere in its frame; the user marks that pixel by eye and we write it
straight to ``target_pixel`` -- the same destination the solve-based
``ui/align.py::align_on_radec`` writes (``shared_state.set_target_pixel`` +
``config.save_target_pixel(...)``, which stores it on the active telescope),
reached by hand.

See docs/ax/positioning/CONTEXT.md ("Daytime alignment" vs "Solve-based
alignment") for the vocabulary. Both write the same ``target_pixel``, stored as
(Y, X) in the square 512px native camera frame.

Interaction (the screen starts inactive, like the solve-based Align screen):

* SQUARE starts the alignment process.
* Pick a corner (7/9/1/3) or the centre (5) to magnify that part of the
  current view. Three selections reach 8x. An arrow can finish zooming early.
* In fine mode the eight digits around 5 or the screen arrows move the mark
  one display pixel. The mount joystick remains available throughout.
* ``+`` / ``-`` override the exposure manually; the long-press marking menu can
  recentre the selector or hand exposure back to auto.
* SQUARE saves (writes ``target_pixel`` and exits); ``0`` cancels.
"""

from PIL import ImageOps, ImageChops

from PiFinder.ui.lcd_camera import color_enabled, lcd_frame
from PiFinder.camera_controls import canonical_exposure, EXPOSURE_AUTO_STAR
from PiFinder.ui.base import UIModule
from PiFinder.ui.marking_menus import MarkingMenuOption, MarkingMenu

# Native camera/solver frame size. target_pixel is stored in this (square)
# pixel space (see SharedStateObj.target_pixel, documented as 512x512); the
# daytime screen tracks the selector in display space and converts on save.
CAMERA_NATIVE_RES = 512

QUADRANT_KEYS = (7, 9, 1, 3, 5)
# Numeric keypad as viewed on the handset, with display Y increasing down.
FINE_STEPS = {
    7: (-1, -1),
    8: (0, -1),
    9: (1, -1),
    4: (-1, 0),
    6: (1, 0),
    1: (-1, 1),
    2: (0, 1),
    3: (1, 1),
}
FULL_FRAME = (0, 0, CAMERA_NATIVE_RES, CAMERA_NATIVE_RES)
MAX_QUADRANT_ROUNDS = 3


def quadrant_subrect(region, corner):
    """Halve each axis around the requested corner or the current centre."""
    x0, y0, x1, y1 = region
    mx, my = rect_center(region)
    if corner == 7:  # top-left
        return (x0, y0, mx, my)
    if corner == 9:  # top-right
        return (mx, y0, x1, my)
    if corner == 1:  # bottom-left
        return (x0, my, mx, y1)
    if corner == 3:  # bottom-right
        return (mx, my, x1, y1)
    if corner == 5:
        return ((x0 + mx) / 2, (y0 + my) / 2, (mx + x1) / 2, (my + y1) / 2)
    raise ValueError(f"Invalid zoom key: {corner!r}")


def rect_center(region):
    """Centre point ``(x, y)`` of a ``(x0, y0, x1, y1)`` rect."""
    x0, y0, x1, y1 = region
    return ((x0 + x1) / 2, (y0 + y1) / 2)


def display_to_native(
    selector, resolution, native_res=CAMERA_NATIVE_RES, *, region=None
):
    """Map the cursor in the enlarged view to the full camera frame (Y, X)."""
    x0, y0, x1, y1 = region or (0, 0, native_res, native_res)
    x, y = selector
    width, height = resolution
    return (y0 + y * (y1 - y0) / height, x0 + x * (x1 - x0) / width)


class UIAlignDaytime(UIModule):
    image_output = True
    needs_camera = True

    __title__ = "ALIGN DAY"
    __help_name__ = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Exposure config in effect before we entered, restored on inactive().
        self._saved_camera_exp = None
        # "auto" = native (driver) auto-exposure; "manual" = user +/- override.
        self.exposure_mode = "auto"

        self._reset_alignment_state()
        self.last_update = 0.0

        # Long-press marking menu: recentre the selector / hand exposure back to
        # the camera's auto-exposure.
        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(
                label=_("Center"),
                callback=self._mm_reset_center,
            ),
            down=MarkingMenuOption(),
            right=MarkingMenuOption(
                label=_("Exp Auto"),
                callback=self._mm_exposure_auto,
            ),
        )

    # ------------------------------------------------------------------ #
    # State
    # ------------------------------------------------------------------ #

    def _reset_alignment_state(self):
        """Return to the inactive, full-frame starting state."""
        self.started = False
        self._reset_zoom()

    def _reset_zoom(self):
        self.fine_mode = False
        self.quadrant_round = 0
        self.region = FULL_FRAME
        self.selector = (self.display_class.centerX, self.display_class.centerY)

    def active(self):
        """Switch the camera to a daylight exposure and reset the screen.

        The live preview is daytime-exposed immediately so the user can frame a
        distant object; SQUARE then engages the selector. The prior exposure
        mode is restored in inactive().
        """
        self._saved_camera_exp = self.config_object.get_option("camera_exp")
        self.command_queues["camera"].put("set_exp:native")
        self.exposure_mode = "auto"
        self._reset_alignment_state()
        self.last_update = 0.0
        self.update(force=True)

    def inactive(self):
        """Restore the exposure mode that was in effect before we entered."""
        saved = canonical_exposure(self._saved_camera_exp)
        self.command_queues["camera"].put(
            f"set_exp_transient:{saved if saved is not None else EXPOSURE_AUTO_STAR}"
        )

    # ------------------------------------------------------------------ #
    # Rendering
    # ------------------------------------------------------------------ #

    def update(self, force=False):
        if force:
            self.last_update = 0.0

        metadata = self.shared_state.last_image_metadata()
        last_image_time = metadata["exposure_end"]

        if last_image_time > self.last_update or force:
            raw_image = self.camera_image.copy()
            # region is always in the original 512x512 frame. Resample once,
            # even after several off-centre zooms.
            frame = raw_image.resize(
                (self.display_class.resX, self.display_class.resY),
                box=self.region if self.started else None,
            )
            frame = ImageOps.autocontrast(frame.convert("L"))
            if color_enabled(self):
                region = self.region if self.started else FULL_FRAME
                box = tuple(v / CAMERA_NATIVE_RES for v in region)
                frame = lcd_frame(self, frame, box, metadata=metadata)
            else:
                frame = ImageChops.multiply(frame.convert("RGB"), self.colors.red_image)
            self.screen.paste(frame)

            self._draw_overlay()
            self.last_update = last_image_time

        # Hide the title bar once alignment is engaged (full-frame image, like
        # the solve-based align screen); show it in the inactive state.
        return self.screen_update(title_bar=not self.started)

    def _draw_overlay(self):
        if not self.started:
            self._draw_inactive_overlay()
            return

        if not self.fine_mode:
            self._draw_quadrant_grid()
        else:
            # Show the keypad in its physical orientation, away from the mark.
            for digit, (dx, dy) in FINE_STEPS.items():
                self.draw.text(
                    (self.display_class.resX - 17 + dx * 9, 28 + dy * 11),
                    str(digit),
                    font=self.fonts.small.font,
                    anchor="mm",
                    fill=self.colors.get(255),
                    stroke_width=1,
                    stroke_fill="black",
                )
        self._draw_exposure_label()
        self.draw.text(
            (self.display_class.resX - 4, 2),
            f"{2**self.quadrant_round}x",
            anchor="ra",
            font=self.fonts.small.font,
            fill=self.colors.get(255),
            stroke_width=1,
            stroke_fill="black",
        )
        self._draw_hint(_("{icon} SAVE  0 CANCEL").format(icon=self._SQUARE_))
        self._draw_crosshair(self.selector)

    def _draw_inactive_overlay(self):
        # Show the current saved alignment point for context, then the start hint.
        target = self.config_object.active_target_pixel()
        if target:
            sx = target[1] * self.display_class.resX / CAMERA_NATIVE_RES
            sy = target[0] * self.display_class.resY / CAMERA_NATIVE_RES
            self._draw_crosshair((sx, sy))
        # TRANSLATORS: hint bar; preserve leading spaces for layout
        self._draw_hint(_("  {icon} START ALIGN").format(icon=self._SQUARE_))

    def _draw_quadrant_grid(self):
        """Mark the four quadrants and bracket the overlapping centre crop."""
        w, h = self.display_class.resX, self.display_class.resY
        mx, my = w // 2, h // 2
        self.draw.line([mx, 0, mx, h], fill=self.colors.get(128))
        self.draw.line([0, my, w, my], fill=self.colors.get(128))
        for digit, x, y in ((7, 1, 1), (9, 3, 1), (1, 1, 3), (3, 3, 3)):
            cx, cy = x * w // 4, y * h // 4
            self.draw.line(
                [(cx + (2 - x) * 7, cy), (cx, cy), (cx, cy + (2 - y) * 7)],
                fill=self.colors.get(255),
            )
            self._draw_digit(digit, cx + (x - 2) * 10, cy)
        self._draw_digit(5, mx + 13, my - 11)

    def _draw_digit(self, digit, x, y):
        self.draw.text(
            (x, y),
            str(digit),
            anchor="mm",
            font=self.fonts.bold.font,
            fill=self.colors.get(255),
            stroke_width=1,
            stroke_fill="black",
        )

    def _draw_crosshair(self, pos):
        """Draw a centred cross (with a gap) at a display-space point."""
        x = round(pos[0])
        y = round(pos[1])
        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            arm = (x + 3 * dx, y + 3 * dy, x + 8 * dx, y + 8 * dy)
            self.draw.line(arm, fill="black", width=3)
            self.draw.line(arm, fill=self.colors.get(255))

    def _exposure_text(self):
        if self.exposure_mode == "auto":
            return _("AUTO")
        metadata = self.shared_state.last_image_metadata()
        exp = metadata.get("exposure_time")
        if exp:
            exp_sec = exp / 1_000_000
            if exp_sec < 0.1:
                return f"{int(exp_sec * 1000)}ms"
            return f"{exp_sec:.2g}s"
        return "?"

    def _draw_exposure_label(self):
        self.draw.text(
            (2, 1),
            self._exposure_text(),
            font=self.fonts.small.font,
            fill=self.colors.get(255),
            stroke_width=1,
            stroke_fill="black",
        )

    def _draw_hint(self, text):
        self.draw.text(
            (15, self.display_class.resY - self.fonts.base.height - 2),
            text,
            font=self.fonts.base.font,
            fill=self.colors.get(255),
            stroke_width=1,
            stroke_fill="black",
        )

    # ------------------------------------------------------------------ #
    # Selector movement
    # ------------------------------------------------------------------ #

    def _select_quadrant(self, corner):
        self.region = quadrant_subrect(self.region, corner)
        self.selector = (self.display_class.centerX, self.display_class.centerY)
        self.quadrant_round += 1
        if self.quadrant_round >= MAX_QUADRANT_ROUNDS:
            self.fine_mode = True
        self.update(force=True)

    def _move_selector(self, dx, dy):
        x = min(max(self.selector[0] + dx, 0), self.display_class.resX - 1)
        y = min(max(self.selector[1] + dy, 0), self.display_class.resY - 1)
        self.selector = (x, y)

    def _arrow(self, dx, dy):
        """Handle an arrow press: first one switches to fine mode, then nudges."""
        if not self.started:
            return
        if not self.fine_mode:
            # First arrow press switches to fine mode without moving, so the
            # quadrant centre isn't nudged off by accident.
            self.fine_mode = True
        else:
            self._move_selector(dx, dy)
        self.update(force=True)

    # ------------------------------------------------------------------ #
    # Save / cancel
    # ------------------------------------------------------------------ #

    def _save_alignment(self):
        if self.alignment_scope != self.config_object.alignment_scope():
            self.started = False
            self.message(_("Alignment failed"), 2)
            return
        target_pixel = display_to_native(
            self.selector,
            (self.display_class.resX, self.display_class.resY),
            region=self.region,
        )
        try:
            self.config_object.save_target_pixel(target_pixel)
        except ValueError:
            self.started = False
            self.message(_("Alignment failed"), 2)
            return
        self.shared_state.set_target_pixel(target_pixel)
        self.started = False
        self.message(_("Aligned!"), 1)
        if self.remove_from_stack:
            self.remove_from_stack()

    def _cancel(self):
        self.started = False
        if self.remove_from_stack:
            self.remove_from_stack()

    # ------------------------------------------------------------------ #
    # Key handlers
    # ------------------------------------------------------------------ #

    def key_square(self):
        if not self.started:
            self.started = True
            self.alignment_scope = self.config_object.alignment_scope()
            self._reset_zoom()
            self.update(force=True)
        else:
            self._save_alignment()

    def key_number(self, number):
        if number == 0:
            # Cancel / exit without changing the alignment.
            self._cancel()
            return
        if not self.started:
            return
        if self.fine_mode:
            if number in FINE_STEPS:
                self._arrow(*FINE_STEPS[number])
        elif number in QUADRANT_KEYS:
            self._select_quadrant(number)

    def key_up(self):
        self._arrow(0, -1)

    def key_down(self):
        self._arrow(0, 1)

    def key_right(self):
        self._arrow(1, 0)

    def key_left(self):
        if not self.started:
            # Inactive: allow normal back-out navigation.
            return True
        # Active: left arrow is consumed for selector movement, don't pop.
        self._arrow(-1, 0)
        return False

    def key_plus(self):
        self.command_queues["camera"].put("exp_up")
        self.exposure_mode = "manual"

    def key_minus(self):
        self.command_queues["camera"].put("exp_dn")
        self.exposure_mode = "manual"

    # ------------------------------------------------------------------ #
    # Marking menu callbacks
    # ------------------------------------------------------------------ #

    def _mm_reset_center(self, marking_menu, menu_item):
        self._reset_zoom()
        self.update(force=True)
        return True  # exit the marking menu

    def _mm_exposure_auto(self, marking_menu, menu_item):
        self.command_queues["camera"].put("set_exp:native")
        self.exposure_mode = "auto"
        return True  # exit the marking menu
