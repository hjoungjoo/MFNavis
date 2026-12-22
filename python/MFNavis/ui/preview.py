#!/usr/bin/python
# -*- coding:utf-8 -*-
"""Camera preview and magnified star views for focusing."""

import math
import sys
import time
import uuid
from collections import deque
from typing import Any, Optional, TYPE_CHECKING

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageOps

from PiFinder.ui.lcd_camera import color_enabled, lcd_frame, reference_for
from PiFinder.camera_controls import exposure_mode as exposure_mode_name
from PiFinder import focus, mf_wide_focus, utils
from PiFinder.focus_worker import FocusWorker
from PiFinder.raw_frame_transport import camera_raw
from PiFinder.ui.base import GuideKeyMixin, UIModule
from PiFinder.ui.camera_render import crop_for_zoom
from PiFinder.ui.marking_menus import MarkingMenu, MarkingMenuOption

sys.path.append(str(utils.tetra3_dir))

# Ten times the apparent size of the old full-frame preview. On a square panel
# this maps a 26x26 patch from the 512x512 camera frame into each half-screen
# tile. The crop expands for a broad blob so a defocused star remains visible.
FOCUS_NOMINAL_ZOOM = 10
FOCUS_MIN_ZOOM = 4
FOCUS_MAX_ZOOM = 16
FOCUS_ZOOM_STEP = 2
IMAGE_MAX_ZOOM_LEVEL = 2
FOCUS_BLOB_MARGIN = 1.35
FOCUS_VISUAL_MAX_BLOB_PX = 128
FOCUS_TILE_COUNT = 4
FOCUS_WINDOW_S = 10.0
FOCUS_MEASURE_INTERVAL = 0.5
HFD_MIN_DISPLAY_SPAN = 1.0
HFD_RANGE_PADDING = 1.15
# MF: processed-frame background level (0-255) above which the Image view
# switches to rendering the raw sensor frame directly. The processed preview
# chain assumes a dark sky; daytime or saturated frames wash it out, while
# the 12-bit raw frame still holds a usable scene for daytime alignment.
STRETCH_BRIGHT_BACKGROUND = 220.0

DISPLAY_STARS = "stars"
DISPLAY_IMAGE = "image"
DISPLAY_STATS = "stats"
DISPLAY_SINGLE = "single"

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# Exposures the screen steps between while it holds the exposure, in
# microseconds. These are exactly the values the Camera Exp menu offers, so a
# nudge here always lands on one the user can also select -- and persist --
# from that menu. tests/test_focus_preview.py pins the two lists together.
FOCUS_EXPOSURE_LADDER = (
    25_000,
    50_000,
    100_000,
    200_000,
    400_000,
    800_000,
    1_000_000,
)
# Exposure to hold when no exposure is known yet. Matches the starting point
# the camera processes use for auto-exposure.
FOCUS_DEFAULT_EXPOSURE = 400_000
# Height of the bottom status bar at 128px, scaled with the panel. Derived from
# the resolution rather than the small font so that tile geometry stays
# independent of font metrics; tests/test_focus_preview.py pins that this is
# still tall enough for the small font on every shipped layout.
#
# The bar is reserved out of the camera area rather than drawn over it, so no
# raw pixel is ever hidden by it -- the whole point of the star tiles is that
# what you see is the sensor.
FOCUS_STATUS_BAR_H_128 = 13


def step_exposure(
    current_us: int,
    direction: int,
    ladder: tuple[int, ...] = FOCUS_EXPOSURE_LADDER,
) -> int:
    """Return the adjacent ladder rung above (+1) or below (-1) ``current_us``.

    Stepping to a neighbouring rung rather than by a fixed multiple means the
    first nudge away from an auto-settled exposure -- which sits wherever the
    controller left it -- lands on a value the Camera Exp menu also offers. At
    either end of the ladder the exposure holds where it is.
    """
    if direction > 0:
        return next((rung for rung in ladder if rung > current_us), current_us)
    return next((rung for rung in reversed(ladder) if rung < current_us), current_us)


def focus_crop_size(
    frame_size: tuple[int, int],
    tile_size: tuple[int, int],
    blob_extent: int,
    nominal_zoom: int = FOCUS_NOMINAL_ZOOM,
) -> tuple[int, int]:
    """Return an aspect-correct native crop size for one magnified star tile.

    ``nominal_zoom`` is relative to the old full-frame preview. The nominal
    crop is used for compact, focused stars. Broad stars get a larger crop with
    a small margin, reducing the effective zoom instead of clipping the blob.
    """
    frame_w, frame_h = frame_size
    tile_w, tile_h = tile_size
    if frame_w <= 0 or frame_h <= 0 or tile_w <= 0 or tile_h <= 0:
        raise ValueError("frame and tile dimensions must be positive")
    if nominal_zoom <= 0:
        raise ValueError("nominal_zoom must be positive")

    crop_h = max(
        math.ceil(frame_h / (2 * nominal_zoom)),
        math.ceil(blob_extent * FOCUS_BLOB_MARGIN),
    )
    crop_w = math.ceil(crop_h * tile_w / tile_h)

    if crop_w > frame_w:
        crop_w = frame_w
        crop_h = max(1, round(crop_w * tile_h / tile_w))
    if crop_h > frame_h:
        crop_h = frame_h
        crop_w = max(1, round(crop_h * tile_w / tile_h))
    return crop_w, crop_h


class UIPreview(GuideKeyMixin, UIModule):
    image_output = True
    needs_camera = True

    from PiFinder import tetra3

    __title__ = "CAMERA"
    __help_name__ = "camera"
    _display_mode_list = [DISPLAY_IMAGE, DISPLAY_STARS, DISPLAY_SINGLE, DISPLAY_STATS]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_update = time.time()
        self.focus_zoom = FOCUS_NOMINAL_ZOOM
        self.image_zoom_level = 0
        self.last_focus_result = None
        self._tracked_focus_blobs: tuple[focus.Blob, ...] = ()
        self._focus_slot_catalog_ids: tuple[Optional[object], ...] = ()
        self._last_focus_catalog_time = 0.0
        self._last_focus_frame_time = 0.0
        self.focus_history: deque[tuple[float, float]] = deque()
        self._wide_focus_mode = False
        self._focus_frame_hw = (512, 512)
        self._reset_focus_cache()

        # Exposure hold state. See _begin_exposure_hold for why the screen
        # takes the exposure away from auto-exposure while it is open.
        self._exposure_hold_active = False
        self._saved_camera_exp: Optional[object] = None
        self._held_exposure_us: Optional[int] = None

        self.marking_menu = self._build_marking_menu()

    @staticmethod
    def _build_marking_menu() -> MarkingMenu:
        """Keep Help and MF Gain; exposure is adjusted with UP/DOWN.

        UP/DOWN adjust the exposure directly here, so the jump was a second,
        slower route to the same thing -- and taking it buried this screen
        without ``inactive()``, stranding the exposure hold and with it
        auto-exposure for the rest of the session. The status bar advertises
        the keys that replaced it.

        The menu itself stays rather than becoming None: ``MarkingMenu.up``
        defaults to HELP and this screen has help pages
        (``__help_name__ = "camera"``), so dropping the menu would take the
        help with it.
        """
        return MarkingMenu(
            left=MarkingMenuOption(),
            down=MarkingMenuOption(),
            right=MarkingMenuOption(
                label=_("Gain"),
                menu_jump="camera_gain",
            ),
        )

    def active(self):
        """Discard stale measurements when the Focus screen is entered."""
        self.last_focus_result = None
        self._tracked_focus_blobs = ()
        self._focus_slot_catalog_ids = ()
        self._last_focus_catalog_time = 0.0
        self._last_focus_frame_time = 0.0
        self.focus_history.clear()
        self._wide_focus_mode = False
        self._focus_frame_hw = (512, 512)
        self._close_focus_worker()
        self._reset_focus_cache()
        self._observation_priority = False
        self._begin_exposure_hold()
        setter = getattr(self.shared_state, "set_focus_active", None)
        if callable(setter):
            setter(True)

    def inactive(self):
        """Release once, including MF guide key cleanup."""
        super().inactive()
        self._close_focus_worker()
        self._reset_focus_cache()
        setter = getattr(self.shared_state, "set_focus_active", None)
        if callable(setter):
            setter(False)
        if not self._exposure_hold_active:
            return
        self._exposure_hold_active = False
        self.command_queues["camera"].put(f"focus_end:{self._focus_hold_token}")

    def set_observation_priority(self, required):
        # Camera controls and motion-critical solve requests must not compete
        # with a Focus exposure hold. Continue displaying the latest image.
        if required and self._exposure_hold_active:
            self.shared_state.set_focus_active(False)
            self._exposure_hold_active = False
            self.command_queues["camera"].put(f"focus_end:{self._focus_hold_token}")
            self._observation_priority = True
        elif not required and getattr(self, "_observation_priority", False):
            self._observation_priority = False
            self._begin_exposure_hold()
            self.shared_state.set_focus_active(True)

    def covered(self):
        """Release when another screen covers or discards Focus."""
        self.inactive()

    def _begin_exposure_hold(self) -> None:
        if self._exposure_hold_active:
            return
        self._saved_camera_exp = self.config_object.get_option("camera_exp")
        self._focus_hold_token = uuid.uuid4().hex
        self._held_exposure_us = self._entry_exposure()
        self._exposure_hold_active = True
        self.command_queues["camera"].put(
            f"focus_begin:{self._focus_hold_token}:{self._held_exposure_us}"
        )

    def _entry_exposure(self) -> int:
        """Pick the exposure to hold when the screen opens.

        A numeric ``camera_exp`` is the exposure the user chose, so hold that
        -- and prefer it over the last frame's metadata, which still reports
        the previous exposure until the camera process works through its
        command queue. Under auto-exposure there is no chosen value, so hold
        wherever the controller has settled.
        """
        saved = self._saved_camera_exp
        if isinstance(saved, (int, float)) and saved > 0:
            return int(saved)
        metadata = self.shared_state.last_image_metadata() or {}
        exposure = metadata.get("exposure_time")
        if isinstance(exposure, (int, float)) and exposure > 0:
            return int(exposure)
        return FOCUS_DEFAULT_EXPOSURE

    def _apply_hold_exposure(self, exposure_us: int) -> None:
        """Hold the camera at one exposure and show the value on screen."""
        self._held_exposure_us = int(exposure_us)
        self._exposure_hold_active = True
        self.command_queues["camera"].put(
            f"focus_set:{self._focus_hold_token}:{self._held_exposure_us}"
        )

    def _nudge_exposure(self, direction: int) -> None:
        """Step the held exposure one rung along the Camera Exp ladder."""
        if not self._exposure_hold_active or self._held_exposure_us is None:
            return
        new_exposure = step_exposure(self._held_exposure_us, direction)
        if new_exposure != self._held_exposure_us:
            self._apply_hold_exposure(new_exposure)
        # Redraw either way. At the end of the ladder the value is unchanged,
        # but the status bar is standing so there is nothing to re-flash --
        # the repaint just keeps the screen current with the key press.
        self.update(force=True)

    def _focus_input_image(self, processed_image: Image.Image) -> Image.Image:
        """Keep native pixels for wide lenses; preserve the legacy fallback."""

        self._wide_focus_mode = False
        self._focus_frame_hw = (processed_image.height, processed_image.width)
        try:
            lens_key = self.config_object.get_option("camera_lens")
            manual_focal = self.config_object.get_option("camera_lens_focal_length_mm")
            if not mf_wide_focus.wide_focus_enabled(lens_key, manual_focal):
                return processed_image
            raw = camera_raw(self.shared_state)
            if raw is None:
                return processed_image

            from PiFinder.optics import resolve_camera_profile

            profile = resolve_camera_profile(self.shared_state.camera_type())
            native = mf_wide_focus.native_focus_frame(
                np.asarray(raw),
                bias_offset=profile.bias_offset,
                bit_depth=profile.bit_depth,
            )
            native_image = self._orient_camera_image(Image.fromarray(native, mode="L"))
            self._wide_focus_mode = True
            self._focus_frame_hw = (native_image.height, native_image.width)
            return native_image
        except (AttributeError, TypeError, ValueError):
            return processed_image

    def _apply_focus_result(self, result: focus.FocusResult) -> None:
        """Adopt a completed measurement without doing image analysis in UI."""
        self.last_focus_result = result
        candidates = tuple(
            blob
            for blob in self.last_focus_result.blobs
            if blob.extent <= FOCUS_VISUAL_MAX_BLOB_PX
        )
        previous_ids = self._focus_slot_catalog_ids
        tracked_slots = focus.track_blob_slots(
            self._tracked_focus_blobs,
            candidates,
            n=FOCUS_TILE_COUNT,
            max_candidates=FOCUS_TILE_COUNT,
        )
        self._tracked_focus_blobs = tuple(blob for blob, _index in tracked_slots)
        self._focus_slot_catalog_ids = tuple(
            previous_ids[previous_index]
            if previous_index is not None and previous_index < len(previous_ids)
            else None
            for _blob, previous_index in tracked_slots
        )
        self._record_focus_sample(self.last_focus_result.median_hfd)

    def _reset_focus_cache(self):
        self._focus_worker = None
        self._focus_pending = None
        self._focus_image = None
        self._focus_metadata = {}
        self._processed_image = None
        self._last_submitted_time = 0.0
        self._last_submit_at = -float("inf")
        self._bright_preview = None
        self._focus_context = None

    def _close_focus_worker(self):
        worker = getattr(self, "_focus_worker", None)
        if worker is not None:
            worker.close()
            self._focus_worker = None
        self._focus_pending = None

    def _poll_focus(self):
        if self._focus_worker is None:
            return False
        completed = self._focus_worker.poll()
        if completed is None:
            return False
        pending, self._focus_pending = self._focus_pending, None
        result, error, _seconds = completed
        if error or pending is None:
            self.last_focus_result = None
            self._tracked_focus_blobs = ()
            self._focus_slot_catalog_ids = ()
            return True
        self._adopt_solved_catalog_ids(self._last_focus_frame_time)
        image, metadata, wide_mode = pending
        self._focus_image = image
        self._focus_metadata = metadata
        self._wide_focus_mode = wide_mode
        self._focus_frame_hw = (image.height, image.width)
        self._apply_focus_result(result)
        self._last_focus_frame_time = metadata["exposure_end"]
        self._adopt_solved_catalog_ids(self._last_focus_frame_time)
        return True

    def _submit_focus(self, metadata):
        frame_time = metadata["exposure_end"]
        now = time.monotonic()
        if (
            frame_time <= self._last_submitted_time
            or now - self._last_submit_at < FOCUS_MEASURE_INTERVAL
        ):
            return
        if self._focus_worker is None:
            self._focus_worker = FocusWorker()
        if not self._focus_worker.available:
            return
        # Read RAW only when a worker slot is free. Never queue old frames.
        previous_mode, previous_hw = self._wide_focus_mode, self._focus_frame_hw
        image = self._focus_input_image(self._processed_image)
        wide_mode = self._wide_focus_mode
        self._wide_focus_mode, self._focus_frame_hw = previous_mode, previous_hw
        sigma_k = mf_wide_focus.WIDE_FOCUS_SIGMA_K if wide_mode else 5.0
        context = (
            metadata.get("exposure_time"),
            metadata.get("gain"),
            wide_mode,
            image.size,
        )
        moving = bool(getattr(metadata.get("imu"), "moving", False))
        try:
            moving = moving or abs(float(metadata.get("imu_delta") or 0)) > 0.1
        except (TypeError, ValueError):
            moving = True
        if self._focus_worker.submit(
            np.asarray(image.convert("L")),
            sigma_k=sigma_k,
            reset=moving or context != self._focus_context,
        ):
            self._focus_context = context
            pending_metadata = dict(metadata)
            if color_enabled(self):
                pending_metadata["_lcd_ref"] = reference_for(self, metadata)
            self._focus_pending = (image, pending_metadata, wide_mode)
            self._last_submitted_time = frame_time
            self._last_submit_at = now

    def _adopt_solved_catalog_ids(self, frame_time: float) -> None:
        """Attach HIP identities only to blobs from the solved exposure."""
        if frame_time <= 0 or frame_time == self._last_focus_catalog_time:
            return
        solution = self.shared_state.solution()
        if solution.last_solve_success != frame_time:
            return
        centroids = solution.matched_centroids
        catalog_ids = solution.matched_catID
        if not centroids or not catalog_ids:
            return

        if getattr(self, "_wide_focus_mode", False):
            centroids = mf_wide_focus.scale_solver_centroids(
                centroids, native_hw=getattr(self, "_focus_frame_hw", (512, 512))
            )
        matched = focus.match_catalog_ids(
            self._tracked_focus_blobs, centroids, catalog_ids
        )

        # Correct a geometric slot swap whenever the solved identities prove
        # that a known HIP star has landed in another slot. Unmatched blobs keep
        # their geometric identity because focus must also work when tetra3 did
        # not use every visible star in its solution.
        previous_ids = self._focus_slot_catalog_ids
        source_for_slot: list[Optional[int]] = [None] * len(matched)
        used_sources = set()
        for slot, expected_id in enumerate(previous_ids):
            if expected_id is None:
                continue
            source = next(
                (
                    index
                    for index, solved_id in enumerate(matched)
                    if index not in used_sources and solved_id == expected_id
                ),
                None,
            )
            if source is not None:
                source_for_slot[slot] = source
                used_sources.add(source)

        remaining_sources = (
            index for index in range(len(matched)) if index not in used_sources
        )
        for slot, source in enumerate(source_for_slot):
            if source is None:
                source_for_slot[slot] = next(remaining_sources)

        old_blobs = self._tracked_focus_blobs
        self._tracked_focus_blobs = tuple(
            old_blobs[source] for source in source_for_slot if source is not None
        )
        self._focus_slot_catalog_ids = tuple(
            matched[source]
            if matched[source] is not None
            else previous_ids[source]
            if source < len(previous_ids)
            else None
            for source in source_for_slot
            if source is not None
        )
        self._last_focus_catalog_time = frame_time

    def _record_focus_sample(self, hfd: Optional[float]) -> None:
        """Record a numeric HFD; missing measurements leave history frozen."""
        if hfd is None:
            return
        now = time.time()
        self.focus_history.append((now, hfd))
        cutoff = now - FOCUS_WINDOW_S
        while self.focus_history and self.focus_history[0][0] < cutoff:
            self.focus_history.popleft()

    def _display_blobs(self) -> tuple[focus.Blob, ...]:
        """Return the four brightest visual blobs from anywhere in the frame."""
        tracked = getattr(self, "_tracked_focus_blobs", None)
        if tracked is not None:
            return tracked
        if self.last_focus_result is None:
            return ()
        return tuple(self.last_focus_result.blobs[:FOCUS_TILE_COUNT])

    def _status_bar_height(self) -> int:
        """Rows reserved at the bottom for the exposure and key readout."""
        res_y = self.display_class.resolution[1]
        return max(FOCUS_STATUS_BAR_H_128, round(res_y * FOCUS_STATUS_BAR_H_128 / 128))

    def _content_bottom(self) -> int:
        """First row belonging to the status bar rather than the camera.

        Every camera-area layout measures down to this instead of the panel
        height, so the bar takes its space from the render rather than
        covering it.
        """
        res_y = self.display_class.resolution[1]
        content_top = min(self.display_class.titlebar_height + 1, res_y)
        return max(content_top + 1, res_y - self._status_bar_height())

    def _focus_center(self) -> tuple[int, int]:
        """Return the center of the visible area below the title bar."""
        res_x, res_y = self.display_class.resolution
        content_top = min(self.display_class.titlebar_height + 1, res_y)
        content_bottom = self._content_bottom()
        return res_x // 2, content_top + (content_bottom - content_top) // 2

    def _tile_boxes(self) -> tuple[tuple[int, int, int, int], ...]:
        """Split the visible camera area into four equally sized quadrants."""
        res_x, res_y = self.display_class.resolution
        content_top = min(self.display_class.titlebar_height + 1, res_y)
        content_bottom = self._content_bottom()
        mid_x = res_x // 2
        mid_y = self._focus_center()[1]
        return (
            (0, content_top, mid_x, mid_y),
            (mid_x, content_top, res_x, mid_y),
            (0, mid_y, mid_x, content_bottom),
            (mid_x, mid_y, res_x, content_bottom),
        )

    def _render_focus_tiles(self, raw_image: Image.Image) -> Image.Image:
        """Render four raw star crops with nearest-neighbour enlargement.

        The camera data receives no contrast stretch, filtering, sharpening,
        or interpolating resample. Conversion to luminance only normalizes RGB
        debug frames to the hardware camera's native single-channel shape.
        """
        raw_l = raw_image.convert("L")
        res_x, res_y = self.display_class.resolution
        mosaic = Image.new("RGB" if color_enabled(self) else "L", (res_x, res_y), 0)

        for blob, box in zip(self._display_blobs(), self._tile_boxes()):
            left, top, right, bottom = box
            tile_size = (right - left, bottom - top)
            crop_w, crop_h = focus_crop_size(
                raw_l.size,
                tile_size,
                blob.extent,
                self.focus_zoom,
            )
            # Keep the crop wholly inside the sensor frame. PIL pads an
            # out-of-bounds crop with black, which otherwise appears as a bar
            # when a selected star is close to an edge.
            crop_left = min(max(round(blob.x - crop_w / 2), 0), raw_l.width - crop_w)
            crop_top = min(max(round(blob.y - crop_h / 2), 0), raw_l.height - crop_h)
            crop = raw_l.crop(
                (crop_left, crop_top, crop_left + crop_w, crop_top + crop_h)
            )
            if getattr(self, "_wide_focus_mode", False):
                crop = mf_wide_focus.stretch_star_crop(
                    crop, background=blob.background, peak=blob.peak
                )
            enlarged = crop.resize(tile_size, resample=Image.Resampling.NEAREST)
            if color_enabled(self):
                enlarged = self._color_star_crop(
                    enlarged, raw_l.size, crop_left, crop_top, crop_w, crop_h
                )
            mosaic.paste(enlarged, (left, top))

        if color_enabled(self):
            return mosaic
        # Apply the display's red/grey channel mask without changing luminance.
        return ImageChops.multiply(mosaic.convert("RGB"), self.colors.red_image)

    def _color_star_crop(self, image, source_size, x, y, w, h):
        width, height = source_size
        box = (x / width, y / height, (x + w) / width, (y + h) / height)
        return lcd_frame(self, image, box, metadata=self._focus_metadata)

    def _render_brightest_star(self, raw_image: Image.Image) -> Image.Image:
        """Fill the panel with the brightest detected star's raw crop."""
        raw_l = raw_image.convert("L")
        # Stops above the status bar for the same reason the tiles do: these
        # are raw sensor pixels and the bar must not sit on any of them.
        target_size = (self.display_class.resolution[0], self._content_bottom())
        rendered = Image.new("L", target_size, 0)
        blobs = self._display_blobs()
        if blobs:
            blob = blobs[0]
            # Reuse a tile's native crop across the full panel, giving Single
            # twice the apparent magnification selected by +/- in Stars.
            crop_w, crop_h = focus_crop_size(
                raw_l.size,
                target_size,
                blob.extent,
                self.focus_zoom,
            )
            crop_left = min(max(round(blob.x - crop_w / 2), 0), raw_l.width - crop_w)
            crop_top = min(max(round(blob.y - crop_h / 2), 0), raw_l.height - crop_h)
            crop = raw_l.crop(
                (crop_left, crop_top, crop_left + crop_w, crop_top + crop_h)
            )
            if getattr(self, "_wide_focus_mode", False):
                crop = mf_wide_focus.stretch_star_crop(
                    crop, background=blob.background, peak=blob.peak
                )
            rendered = crop.resize(target_size, resample=Image.Resampling.NEAREST)
            if color_enabled(self):
                return self._color_star_crop(
                    rendered, raw_l.size, crop_left, crop_top, crop_w, crop_h
                )

        return ImageChops.multiply(rendered.convert("RGB"), self.colors.red_image)

    def _render_image_frame(self, raw_image: Image.Image) -> Image.Image:
        """Zoom and autocontrast the camera image for display only."""
        cropped = crop_for_zoom(raw_image.convert("L"), self.image_zoom_level)
        resized = cropped.resize(
            (self.display_class.resolution[0], self._content_bottom()),
            resample=Image.Resampling.NEAREST,
        )
        if color_enabled(self):
            return ImageOps.autocontrast(resized)
        red = ImageChops.multiply(resized.convert("RGB"), self.colors.red_image)
        return ImageOps.autocontrast(red)

    def _orient_camera_image(self, image_obj: Image.Image) -> Image.Image:
        """MF: rotate a raw sensor frame to match the processed preview."""
        camera_rotation = self.config_object.get_option("camera_rotation")
        if camera_rotation is not None:
            return image_obj.rotate(int(camera_rotation) * -1)

        screen_direction = self.config_object.get_option("screen_direction")
        if screen_direction in ["right", "straight", "flat3", "as_bloom"]:
            return image_obj.rotate(90)
        return image_obj.rotate(270)

    def _render_raw_bright_frame(self) -> Optional[Image.Image]:
        """MF: render a daylit/saturated scene from the raw sensor frame.

        The processed preview is exposed and stretched for a dark sky, so a
        bright background washes it out. The 12-bit raw frame still carries
        the scene; a percentile stretch of its Bayer-quad average (which also
        removes the checker pattern a mono sensor shows through an RGGB
        driver, docs/history/development/solver.md#mf_sep_fullframe_impl_ko §6.4) keeps the
        Image view usable for daytime alignment without touching
        exposure/gain.
        """
        raw = camera_raw(self.shared_state)
        if raw is None:
            return None

        arr = np.asarray(raw)
        if arr.ndim != 2:
            return None

        arr = arr.astype(np.float32, copy=False)
        arr = arr[: arr.shape[0] // 2 * 2, : arr.shape[1] // 2 * 2]
        if arr.shape[0] >= 2 and arr.shape[1] >= 2:
            arr = (
                arr[0::2, 0::2] + arr[0::2, 1::2] + arr[1::2, 0::2] + arr[1::2, 1::2]
            ) * 0.25

        low = float(np.percentile(arr, 1.0))
        high = float(np.percentile(arr, 99.5))
        if high <= low + 1.0:
            # A saturated or nearly flat bright raw frame has no percentile
            # span; stretching it from low to low+1 would map the whole image
            # to black. Keep it bright instead.
            scaled: np.ndarray = np.full(arr.shape, 255, dtype=np.float32)
        else:
            scaled = (arr - low) * (255.0 / (high - low))
        np.clip(scaled, 0, 255, out=scaled)
        image_obj = Image.fromarray(scaled.astype(np.uint8), mode="L")
        image_obj = self._orient_camera_image(image_obj)
        image_obj = crop_for_zoom(image_obj, self.image_zoom_level)
        resized = image_obj.resize(
            (self.display_class.resolution[0], self._content_bottom()),
            resample=Image.Resampling.NEAREST,
        )
        if color_enabled(self):
            return resized
        return ImageChops.multiply(resized.convert("RGB"), self.colors.red_image)

    def _focus_readout_text(self) -> str:
        """Format current HFD, using one unmistakable unavailable value."""
        result = self.last_focus_result
        if result is not None and result.median_hfd is not None:
            return f"{result.median_hfd:.1f}"
        return "?.?"

    def _focus_history_gap(self, center, text, font) -> tuple[int, int]:
        """Return signal endpoints with equal padding from rendered outline."""
        mask = Image.new("1", self.display_class.resolution)
        mask_draw = ImageDraw.Draw(mask)
        mask_draw.text(
            center,
            text,
            font=font,
            fill=1,
            anchor="mm",
            stroke_width=1,
            stroke_fill=1,
        )
        ink_box = mask.getbbox()
        if ink_box is None:
            return center[0], center[0]

        # Endpoints are inclusive. Leave exactly three blank pixels between
        # each endpoint and the first/last rendered outline pixel.
        padding = 3
        return ink_box[0] - padding - 1, ink_box[2] + padding

    def _draw_focus_overlay(self) -> None:
        """Draw quadrant separators, HFD history, and the current HFD."""
        res_x, res_y = self.display_class.resolution
        content_top = min(self.display_class.titlebar_height + 1, res_y)
        content_bottom = self._content_bottom()
        center = self._focus_center()
        separator = self.colors.get(64)
        self.draw.line(
            [(center[0], content_top), (center[0], content_bottom - 1)], fill=separator
        )
        self.draw.line([(0, center[1]), (res_x - 1, center[1])], fill=separator)

        text = self._focus_readout_text()

        font = self.fonts.large.font
        gap_left, gap_right = self._focus_history_gap(center, text, font)
        self._draw_focus_history(center[1], gap_left, gap_right)
        self.draw.text(
            center,
            text,
            font=font,
            fill=self.colors.get(255),
            anchor="mm",
            stroke_width=1,
            stroke_fill=self.colors.get(0),
        )

    def _draw_single_focus_overlay(self) -> None:
        """Draw HFD and history over a translucent lower-third panel."""
        res_x = self.display_class.resolution[0]
        content_bottom = self._content_bottom()
        overlay_top = math.ceil(content_bottom * 2 / 3)
        center = (res_x // 2, overlay_top + (content_bottom - overlay_top) // 2)
        self.draw.rectangle(
            # rectangle() includes its far corner, so stop one row short of the
            # reserved status bar rather than shading its first row.
            (0, overlay_top, res_x, content_bottom - 1),
            fill=(0, 0, 0, 128),
        )

        text = self._focus_readout_text()

        font = self.fonts.large.font
        gap_left, gap_right = self._focus_history_gap(center, text, font)
        self._draw_focus_history(center[1], gap_left, gap_right)
        self.draw.text(
            center,
            text,
            font=font,
            fill=self.colors.get(255),
            anchor="mm",
            stroke_width=1,
            stroke_fill=self.colors.get(0),
        )

    def _draw_focus_history(self, center_y: int, gap_left: int, gap_right: int) -> None:
        """Draw the centered rolling HFD signal across the middle divider.

        The time axis passes through an omitted center interval, leaving the
        outlined numeric readout unobstructed while older and newer samples
        appear to its left and right. The recent value range is centered on the
        divider; lower HFD is below it. A minimum span prevents measurement
        noise from filling the plot height.
        """
        res_x, res_y = self.display_class.resolution
        plot_half_height = max(8, round(res_y * 10 / 128))
        left_edge = 2
        right_edge = res_x - 3
        gap_left = max(left_edge, gap_left)
        gap_right = min(right_edge, gap_right)
        left_width = max(gap_left - left_edge, 0)
        right_width = max(right_edge - gap_right, 0)
        drawable_width = left_width + right_width
        if drawable_width <= 0:
            return

        # Wall time makes stale measurements visibly recede during missing
        # frames. Missing frames add no samples; the next numeric sample prunes
        # expired history and starts drawing immediately at the right edge.
        now = time.time()
        window_start = now - FOCUS_WINDOW_S
        while self.focus_history and self.focus_history[0][0] < window_start:
            self.focus_history.popleft()
        samples = [hfd for _timestamp, hfd in self.focus_history]
        if samples:
            range_center = (min(samples) + max(samples)) / 2
            half_span = max(
                (max(samples) - min(samples)) * HFD_RANGE_PADDING / 2,
                HFD_MIN_DISPLAY_SPAN / 2,
            )
        else:
            range_center = 0.0
            half_span = HFD_MIN_DISPLAY_SPAN / 2

        def y_of(hfd: float) -> int:
            relative = min(max((hfd - range_center) / half_span, -1.0), 1.0)
            return round(center_y - relative * plot_half_height)

        def x_of(timestamp: float) -> tuple[int, bool, float]:
            fraction = min(max((timestamp - window_start) / FOCUS_WINDOW_S, 0), 1)
            offset = fraction * drawable_width
            if offset <= left_width:
                return round(left_edge + offset), False, offset
            return round(gap_right + offset - left_width), True, offset

        bright = self.colors.get(255)

        def draw_segment(start: tuple[int, int], end: tuple[int, int]) -> None:
            self.draw.line((start, end), fill=bright)

        def draw_isolated_sample(point: tuple[int, int], right_side: bool) -> None:
            """Make the first sample after a gap visible without bridging it."""
            x, y = point
            side_left = gap_right if right_side else left_edge
            side_right = right_edge if right_side else gap_left
            self.draw.line(
                (max(side_left, x - 1), y, min(side_right, x + 1), y),
                fill=bright,
            )

        previous: Optional[tuple[tuple[int, int], bool, float]] = None
        for timestamp, hfd in self.focus_history:
            x, right_side, offset = x_of(timestamp)
            current = (
                (x, y_of(hfd)),
                right_side,
                offset,
            )
            if previous is not None and previous[1] == right_side:
                draw_segment(previous[0], current[0])
            elif previous is not None:
                # Clip a segment crossing the number at equal left/right gap
                # boundaries. Dropping the whole segment makes the apparent
                # spacing depend on the camera sample interval.
                span = current[2] - previous[2]
                fraction = (left_width - previous[2]) / span
                crossing_y = round(
                    previous[0][1] + fraction * (current[0][1] - previous[0][1])
                )
                draw_segment(previous[0], (gap_left, crossing_y))
                draw_segment((gap_right, crossing_y), current[0])
            else:
                draw_isolated_sample(current[0], right_side)
            previous = current

    def _status_bar_hint(self) -> str:
        """Advertise exposure and zoom controls for the current view."""
        hint = f"{self._UP_ARROW}{self._DOWN_ARROW}EXP"
        if self.display_mode == DISPLAY_IMAGE:
            hint = f"{hint} {2**self.image_zoom_level}x +/-ZOOM"
        elif self.display_mode in (DISPLAY_STARS, DISPLAY_SINGLE):
            hint = f"{hint} +/-ZOOM"
        return hint

    def _draw_status_bar(self) -> None:
        """Draw the standing exposure and key readout along the bottom.

        Persistent rather than a flash, and one bar rather than a value in one
        corner and a legend in another: the exposure is worth watching for as
        long as the screen is open, and the keys that change it are not
        discoverable any other way now that the Quick Menu jump is gone.

        Stats is excluded because it already reports the exposure and its
        regime in full, and its histogram owns the bottom of the panel.
        """
        if self.display_mode == DISPLAY_STATS:
            return
        res_x, res_y = self.display_class.resolution
        bar_top = self._content_bottom()
        font = self.fonts.small.font
        # Opaque, so the bar stays legible whatever the view under it renders.
        self.draw.rectangle((0, bar_top, res_x, res_y), fill=self.colors.get(0))

        text_y = bar_top + max(
            0, (self._status_bar_height() - self.fonts.small.height) // 2
        )
        exposure = (
            self._format_exposure(self._held_exposure_us)
            if self._held_exposure_us is not None
            else ""
        )
        hint = self._status_bar_hint()

        # The exposure changes width as it changes value, so it is pinned left
        # and the hint pinned right rather than laid out as one string. If a
        # long off-ladder exposure would collide with the hint on a narrow
        # panel, the hint gives way -- the measurement outranks the legend.
        exposure_w = self.draw.textlength(exposure, font=font) if exposure else 0
        hint_w = self.draw.textlength(hint, font=font)
        if exposure_w + hint_w + 6 > res_x:
            hint = f"{self._UP_ARROW}{self._DOWN_ARROW}EXP"
            hint_w = self.draw.textlength(hint, font=font)
        if exposure:
            self.draw.text((2, text_y), exposure, font=font, fill=self.colors.get(255))
        if exposure_w + hint_w + 6 <= res_x:
            self.draw.text(
                (res_x - 2, text_y),
                hint,
                font=font,
                fill=self.colors.get(128),
                anchor="ra",
            )

    @staticmethod
    def _format_exposure(exposure_us) -> str:
        try:
            exposure_us = float(exposure_us)
        except (TypeError, ValueError):
            return "—"
        if exposure_us < 1000:
            return f"{exposure_us:.0f}us"
        if exposure_us < 100_000:
            return f"{exposure_us / 1000:g}ms"
        return f"{exposure_us / 1_000_000:g}s"

    def _draw_stats(self, raw_np: np.ndarray, metadata: dict) -> None:
        """Draw focus/exposure statistics and a raw histogram."""
        res_x, res_y = self.display_class.resolution
        self.draw.rectangle((0, 0, res_x, res_y), fill=self.colors.get(0))
        bright = self.colors.get(255)
        medium = self.colors.get(128)
        dim = self.colors.get(64)
        result = self.last_focus_result

        hfd = self._focus_readout_text()
        fwhm = (
            f"{result.median_fwhm:.1f} px"
            if result is not None and result.median_fwhm is not None
            else "—"
        )
        detected = (
            (
                result.detected_count
                if result.detected_count is not None
                else len(result.blobs)
            )
            if result is not None
            else 0
        )
        if self._exposure_hold_active:
            # The saved setting may still be automatic during the hold. Reporting
            # it would contradict the exposure sitting next to it.
            exposure_mode = "HOLD"
        else:
            exposure_setting = self.config_object.get_option("camera_exp")
            exposure_mode = (
                "MANUAL" if exposure_mode_name(exposure_setting) == "manual" else "AUTO"
            )
        exposure = self._format_exposure(metadata.get("exposure_time"))
        gain = metadata.get("gain")
        gain_text = f"{gain:g}" if isinstance(gain, (int, float)) else "—"

        # screen_update() draws the standard title bar after this method. Keep
        # the hero value below it so the bar never masks the HFD number.
        top = self.display_class.titlebar_height + 4
        self.draw.text((2, top), "HFD", font=self.fonts.base.font, fill=medium)
        self.draw.text(
            (res_x - 2, top),
            hfd,
            font=self.fonts.huge.font,
            fill=bright,
            anchor="rt",
        )

        line_h = self.fonts.small.height + 1
        stats_y = top + self.fonts.huge.height
        lines = (
            f"FWHM {fwhm}  {'Targets' if result and result.measurement_mode != 'full' else 'Stars'} {detected}",
            f"{exposure_mode} {exposure}  Gain {gain_text}",
        )
        for line in lines:
            self.draw.text((2, stats_y), line, font=self.fonts.small.font, fill=medium)
            stats_y += line_h

        label_h = self.fonts.small.height
        plots_top = min(stats_y + 1, res_y - label_h - 4)
        label_xy = (2, plots_top)
        self.draw.text(label_xy, "RAW HIST", font=self.fonts.small.font, fill=dim)
        label_box = self.draw.textbbox(label_xy, "RAW HIST", font=self.fonts.small.font)
        plot_left, plot_top, plot_right, plot_bottom = (
            2,
            min(label_box[3] + 2, res_y - 2),
            res_x - 2,
            res_y - 1,
        )
        plot_height = max(plot_bottom - plot_top, 1)
        plot_width = max(plot_right - plot_left + 1, 1)
        bins = min(32, plot_width)
        counts, _bin_edges = np.histogram(raw_np, bins=bins, range=(0, 256))
        heights = np.log1p(counts.astype(np.float64))
        peak = float(heights.max())
        if peak > 0:
            heights *= plot_height / peak
        for index, height in enumerate(heights):
            x0 = plot_left + round(index * plot_width / bins)
            x1 = max(x0, plot_left + round((index + 1) * plot_width / bins) - 1)
            y = plot_bottom - round(float(height))
            self.draw.rectangle((x0, y, x1, plot_bottom), fill=medium)

    def update(self, force: bool = False):
        metadata = self.shared_state.last_image_metadata()
        last_image_time = metadata["exposure_end"]
        image_updated = (
            last_image_time > self.last_update or self._processed_image is None
        )
        if image_updated:
            self._processed_image = self.camera_image.copy()
            self._bright_preview = None
            self.last_update = last_image_time
        result_updated = False
        if self.display_mode == DISPLAY_IMAGE:
            if self._focus_worker is not None:
                self._close_focus_worker()
                self._last_submitted_time = 0.0
                self._focus_image = None
                self._focus_metadata = {}
                self.last_focus_result = None
                self._tracked_focus_blobs = ()
                self._focus_slot_catalog_ids = ()
        else:
            result_updated = self._poll_focus()
            self._submit_focus(metadata)

        # Forced redraws (zoom/mode/exposure keys) reuse the captured frame and
        # its result. New results render with their own frame, never a newer
        # image that may have moved while the worker was measuring it.
        redraw = (
            force
            or result_updated
            or (image_updated and self.display_mode == DISPLAY_IMAGE)
        )
        if redraw:
            raw_image = self._processed_image
            focus_image = (
                self._focus_image if self._focus_image is not None else raw_image
            )
            if self.display_mode == DISPLAY_STARS:
                self.screen.paste(self._render_focus_tiles(focus_image))
            elif self.display_mode == DISPLAY_IMAGE:
                # MF: a daylit/saturated processed frame washes out; render
                # the raw sensor frame instead (daytime alignment path).
                rendered = None
                if (
                    float(np.median(np.asarray(raw_image.convert("L"))))
                    >= STRETCH_BRIGHT_BACKGROUND
                ):
                    # This depends on zoom, so reuse only the focus analysis;
                    # render the bright preview again when explicitly forced.
                    if self._bright_preview is None or force:
                        self._bright_preview = self._render_raw_bright_frame()
                    rendered = self._bright_preview
                if rendered is None:
                    rendered = self._render_image_frame(raw_image)
                if color_enabled(self):
                    span = 1 / 2**self.image_zoom_level
                    lo, hi = (1 - span) / 2, (1 + span) / 2
                    rendered = lcd_frame(
                        self, rendered, (lo, lo, hi, hi), metadata=metadata
                    )
                self.screen.paste(rendered)
            elif self.display_mode == DISPLAY_STATS:
                self._draw_stats(
                    np.asarray(focus_image.convert("L")),
                    self._focus_metadata or metadata,
                )
            else:
                self.screen.paste(self._render_brightest_star(focus_image))

        if redraw and self.display_mode == DISPLAY_STARS:
            self._draw_focus_overlay()
        elif redraw and self.display_mode == DISPLAY_SINGLE:
            self._draw_single_focus_overlay()

        if redraw:
            self._draw_status_bar()

        return self.screen_update()

    def key_plus(self):
        """Increase camera or focused-star magnification."""
        if self.display_mode == DISPLAY_IMAGE:
            self.image_zoom_level = min(IMAGE_MAX_ZOOM_LEVEL, self.image_zoom_level + 1)
        elif self.display_mode in (DISPLAY_STARS, DISPLAY_SINGLE):
            self.focus_zoom = min(FOCUS_MAX_ZOOM, self.focus_zoom + FOCUS_ZOOM_STEP)
        else:
            return
        self.update(force=True)

    def key_minus(self):
        """Decrease camera or focused-star magnification."""
        if self.display_mode == DISPLAY_IMAGE:
            self.image_zoom_level = max(0, self.image_zoom_level - 1)
        elif self.display_mode in (DISPLAY_STARS, DISPLAY_SINGLE):
            self.focus_zoom = max(FOCUS_MIN_ZOOM, self.focus_zoom - FOCUS_ZOOM_STEP)
        else:
            return
        self.update(force=True)

    def key_up(self):
        """Hold a longer exposure, one rung up the Camera Exp ladder."""
        self._nudge_exposure(1)

    def key_down(self):
        """Hold a shorter exposure, one rung down the Camera Exp ladder."""
        self._nudge_exposure(-1)

    def key_square(self):
        """Cycle Image -> Stars -> Single -> Stats using the display-mode key."""
        self.cycle_display_mode()
        self.update(force=True)
