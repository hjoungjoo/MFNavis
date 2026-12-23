"""Chart-style reticle and camera-plane target direction."""

import math
from functools import lru_cache

from PIL import Image, ImageChops, ImageFilter, ImageOps

from PiFinder.ui.lcd_camera import color_enabled, lcd_frame
from PiFinder import utils
from PiFinder.solver_frame_map import map_target_pixel_to_frame


def preview_crop(zoom_level, target_pixel):
    """Origin and size of the square sampled from the rotated 512px frame."""
    valid_target = (
        target_pixel is not None
        and len(target_pixel) == 2
        and all(math.isfinite(v) and 0 <= v < 512 for v in target_pixel)
    )
    size = 512 / 2**zoom_level
    if zoom_level > 0 and valid_target:
        y, x = target_pixel
        return x + 0.5 - size / 2, y + 0.5 - size / 2, size, True
    return (512 - size) / 2, (512 - size) / 2, size, valid_target


def render_camera_view(
    screen, camera_image, color, zoom_level, target_pixel, *, top=0, ui=None
):
    """Draw the rotated 512-space preview; return (reticle centre, image side).

    Zoom stays centred on the saved alignment pixel, padding sensor edges in
    black. ``top`` reserves space for the Push title bar.
    """
    width, height = screen.size
    side = min(width, height - top)
    left = (width - side) // 2
    image_top = top + (height - top - side) // 2
    crop_x, crop_y, crop_size, valid_target = preview_crop(zoom_level, target_pixel)
    frame = camera_image.copy().convert("L")
    if zoom_level > 0:
        scale = crop_size / side
        frame = frame.transform(
            (side, side),
            Image.Transform.AFFINE,
            (scale, 0, crop_x, 0, scale, crop_y),
            resample=Image.Resampling.BILINEAR,
            fillcolor=0,
        )
    else:
        frame = frame.resize((side, side))
    frame = ImageOps.autocontrast(frame)
    if color_enabled(ui):
        box = tuple(
            v / 512 for v in (crop_x, crop_y, crop_x + crop_size, crop_y + crop_size)
        )
        frame = lcd_frame(ui, frame, box)
    else:
        frame = ImageChops.multiply(
            frame.convert("RGB"), Image.new("RGB", (side, side), color)
        )
    screen.paste(frame, (left, image_top))
    center = None
    if valid_target:
        y, x = target_pixel
        center = (
            left + (x - crop_x + 0.5) * side / crop_size - 0.5,
            image_top + (y - crop_y + 0.5) * side / crop_size - 0.5,
        )
    return center, side


@lru_cache(maxsize=1)
def _pointer_image():
    with Image.open(utils.pifinder_dir / "markers" / "pointer.png") as image:
        return image.convert("RGB").crop((64, 64, 192, 192))


def draw_pointer(image, center, side, angle, color, *, outline=None):
    """Paint the chart/Push pointer on an image, leaving its background visible."""
    side = max(1, round(side))
    pointer = _pointer_image().resize((side, side)).rotate(-(angle + 180))
    origin = (round(center[0] - side / 2), round(center[1] - side / 2))
    if outline is not None:
        # Paint over the camera image rather than adding light to it: an
        # additive pointer disappears on saturated backgrounds.
        mask = Image.new("L", image.size)
        mask.paste(pointer.convert("L"), origin)
        image.paste(outline, (0, 0), mask.filter(ImageFilter.MaxFilter(3)))
        image.paste(color, (0, 0), mask)
        return
    pointer = ImageChops.multiply(pointer, Image.new("RGB", pointer.size, color))
    layer = Image.new("RGB", image.size)
    layer.paste(pointer, origin)
    image.paste(ImageChops.add(image, layer))


def reticle_diameters(fov, zoom=1):
    """Choose angular diameters for the visible field, including camera crops."""
    visible = (
        fov
        if zoom == 1
        else math.degrees(2 * math.atan(math.tan(math.radians(fov) / 2) / zoom))
    )
    if visible >= 32:
        return (16, 8, 4)
    if visible >= 16:
        return (8, 4, 2)
    return tuple(d for d in (4, 2, 0.5) if d < visible)


def eyepiece_fov(config):
    """Read the selected equipment without a disk load or a new optical model."""
    equipment = getattr(config, "equipment", None)
    if equipment is None or not config.get_option("chart_eyepiece_fov", True):
        return None
    try:
        if equipment.active_telescope_index < 0 or equipment.active_eyepiece_index < 0:
            return None
        field = float(equipment.calc_tfov())
    except (AttributeError, TypeError, ValueError, ArithmeticError):
        return None
    return field if 0 < field < 180 else None


def draw_reticle(
    draw,
    center,
    pixels_per_degree,
    color,
    *,
    outline=None,
    diameters=(4, 2, 0.5),
    eyepiece=None,
    field=None,
    camera=False,
):
    """Broken angular guides and a solid eyepiece field at the same optical axis."""
    cx, cy = center

    def radius_px(diameter):
        if field is None:
            return diameter * pixels_per_degree / 2
        # Camera images are gnomonic, Chart uses a stereographic projection.
        divisor = 2 if camera else 4
        scale = math.tan(math.radians(diameter) / divisor) / math.tan(
            math.radians(field) / divisor
        )
        return scale * field * pixels_per_degree / 2

    def bounds_for(radius):
        # PIL truncates floating arc bounds separately, shifting half-pixel
        # centres up/left. Round one edge and reflect it about the centre so
        # the reticle agrees with the camera resize/zoom pixel convention.
        left, top = round(cx - radius), round(cy - radius)
        return (left, top, round(2 * cx - left), round(2 * cy - top))

    # Do not inflate a subpixel field or replace the target with a solid dot.
    ep_radius = radius_px(eyepiece) if eyepiece else 0
    show_field = 1 <= ep_radius and (
        field is None or ep_radius <= pixels_per_degree * field * 1.5
    )
    for diameter in diameters:
        radius = radius_px(diameter)
        if show_field and abs(radius - ep_radius) < (3 if outline is not None else 2):
            continue
        bounds = bounds_for(radius)
        for start in (20, 110, 200, 290):
            if outline is not None:
                draw.arc(
                    (bounds[0] - 1, bounds[1] - 1, bounds[2] + 1, bounds[3] + 1),
                    start,
                    start + 50,
                    fill=outline,
                    width=3,
                )
            draw.arc(bounds, start, start + 50, fill=color)
    if show_field:
        left, top, right, bottom = bounds_for(ep_radius)
        if outline is not None:
            draw.ellipse(
                (left - 1, top - 1, right + 1, bottom + 1), outline=outline, width=2
            )
        draw.ellipse((left, top, right, bottom), outline=color)


def _projection_geometry(projection):
    if not projection:
        return None
    try:
        h, w, crop = map(float, projection["frame"])
        fov = float(projection["FOV"])
        if (
            all(math.isfinite(v) for v in (h, w, crop, fov))
            and min(h, w, crop) > 0
            and 0 < fov < 180
        ):
            return h, w, crop, fov
    except (KeyError, TypeError, ValueError):
        pass
    return None


def camera_fov(solution, fallback_fov):
    """Use the accepted plate's measured scale for the cropped camera image."""
    geometry = _projection_geometry(getattr(solution, "alignment_projection", None))
    if geometry is None:
        return fallback_fov
    _, w, crop, fov = geometry
    return math.degrees(2 * math.atan(crop / w * math.tan(math.radians(fov) / 2)))


def target_direction(camera, ra, dec, target_pixel, fov, *, projection=None):
    """Screen-space bearing from the saved alignment point to a sky target.

    Uses the rotated camera basis, not mount Alt/Az arrows. Homogeneous
    coordinates keep far-offscreen targets finite; rear targets retain their
    tangent direction instead of reversing the pointer.
    """
    ra0, dec0, roll, ra, dec = map(
        math.radians, (camera.RA, camera.Dec, camera.Roll, ra, dec)
    )
    delta = ra - ra0
    forward = math.sin(dec0) * math.sin(dec) + math.cos(dec0) * math.cos(
        dec
    ) * math.cos(delta)
    east = math.cos(dec) * math.sin(delta)
    north = math.cos(dec0) * math.sin(dec) - math.sin(dec0) * math.cos(dec) * math.cos(
        delta
    )
    horizontal = math.cos(roll) * east + math.sin(roll) * north
    vertical = -math.sin(roll) * east + math.cos(roll) * north
    geometry = _projection_geometry(projection)
    if geometry is None:
        h = w = crop = 512.0
        y, x = target_pixel
    else:
        h, w, crop, fov = geometry
        y, x = map_target_pixel_to_frame(target_pixel, (h, w), crop)
    focal = w / (2 * math.tan(math.radians(fov) / 2))
    # Match alignment projection exactly, including full-frame crop mapping
    # and its pixel-centre convention. Compare the deadband in 512-space.
    dx = ((w / 2 - x) * max(0, forward) - focal * horizontal) * 512 / crop
    dy = ((h / 2 - y) * max(0, forward) - focal * vertical) * 512 / crop
    if not all(math.isfinite(v) for v in (dx, dy)) or math.hypot(dx, dy) < 0.5:
        return None
    return math.degrees(math.atan2(dy, dx))
