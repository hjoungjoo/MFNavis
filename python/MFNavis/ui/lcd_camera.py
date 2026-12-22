"""LCD-only colour. Never convert or filter the full sensor or solver frame."""

from functools import lru_cache

import numpy as np
from PIL import Image

from PiFinder.raw_frame_transport import read_frame

FULL = (0.0, 0.0, 1.0, 1.0)

# White paper under the test lighting. The initial inverse preview ratios
# (1.59, 1.66) left green ~5/200 high after mixing with the preview luma.
# Fixed gains avoid chasing stars and moving scenes.
_IMX678_RED_GAIN = 1.63
_IMX678_BLUE_GAIN = 1.70


def soft_ir_cut(red, green, blue):
    """Reduce red/magenta cast in the final display planes, in place.

    RGB alone cannot separate visible light and IR. Only reduce red above
    green and the blue component shared by that excess, preserving neutrals.
    """
    excess = np.maximum(red - green, 0)
    blue -= 0.30 * np.minimum(excess, np.maximum(blue - green, 0))
    red -= 0.45 * excess


def color_enabled(ui):
    return getattr(getattr(ui, "colors", None), "color_camera", False) is True


def reference_for(ui, metadata=None):
    if not color_enabled(ui):
        return None
    ref = ui.shared_state.lcd_camera_reference()
    if not isinstance(ref, dict):
        return None
    if metadata and metadata.get("frame_id") != ref["frame_id"]:
        return None
    return ref


def _pairs(length, count, start, end):
    # Sample complete Bayer cells. A zoom can extend beyond the sensor, where
    # the matching padded luminance is zero and must stay black.
    positions = start + (np.arange(count) + 0.5) * ((end - start) / count)
    cells = np.clip((positions * (length // 2)).astype(np.intp), 0, length // 2 - 1)
    return (cells[:, None] * 2 + [0, 1]).ravel()


@lru_cache(maxsize=32)
def _sampling(shape, crop, turns, pattern, size, box):
    top, bottom, left, right = crop
    h, w = shape[0] - top - bottom, shape[1] - left - right
    if min(h, w) < 2 or h % 2 or w % 2:
        return None
    phase = np.array(list(pattern)).reshape(2, 2)
    phase = np.roll(phase, (-top, -left), axis=(0, 1))
    phase = np.rot90(phase, turns).ravel().tolist()
    if turns % 2:
        h, w = w, h
    x0, y0, x1, y1 = box
    rows = _pairs(h, size[1], y0, y1)
    cols = _pairs(w, size[0], x0, x1)
    return (rows, cols), [
        phase.index("R"),
        phase.index("G"),
        3 - phase.index("G"),
        phase.index("B"),
    ]


def _sample_rgb(ref, size, box):
    pattern = next(
        (p for p in ("RGGB", "BGGR", "GRBG", "GBRG") if p in ref["cfa"]), None
    )
    if pattern is None or ref["display_rotation"] % 90:
        return None
    turns = (ref["rotation"] + int(ref["display_rotation"] // 90)) % 4
    plan = _sampling(ref["shape"], ref["crop"], turns, pattern, size, box)
    if plan is None:
        return None
    indices, order = plan
    samples = read_frame({**ref, "rotation": turns}, sample_indices=indices)
    if samples is None:
        return None
    samples = samples.astype(np.float32)
    samples -= ref["bias"]
    np.maximum(samples, 0, out=samples)
    r, g1, g2, b = (samples[i // 2 :: 2, i % 2 :: 2] for i in order)
    return r.copy(), (g1 + g2) * 0.5, b.copy()


def lcd_frame(ui, frame, box=FULL, *, metadata=None):
    """Colour the already scaled luminance before drawing any reticle or text.

    box is the visible fraction of the oriented camera image. Focus uses the
    descriptor from its measurement, never a newer exposure's colours.
    """
    if not color_enabled(ui):
        return frame
    if metadata is not None and "_lcd_ref" in metadata:
        ref = metadata["_lcd_ref"]
    else:
        ref = reference_for(ui, metadata)
    if ref is None:
        return frame.convert("RGB")
    key = (
        ref["token"],
        ref["sequence"],
        ref.get("camera_type"),
        frame.size,
        box,
        ui.colors.soft_ir_cut,
    )
    cache = getattr(ui, "_lcd_camera_cache", None)
    if cache is not None and cache[0] == key:
        return cache[1]
    rgb = _sample_rgb(ref, frame.size, box)
    if rgb is None:
        return frame.convert("RGB")

    luma = np.asarray(frame.convert("L"), dtype=np.float32)
    _display_rgb(rgb, luma, ref.get("camera_type"), ui.colors.soft_ir_cut)
    result = Image.merge("RGB", tuple(Image.fromarray(p.astype(np.uint8)) for p in rgb))
    ui._lcd_camera_cache = key, result
    return result


def _display_rgb(rgb, luma, camera_type, ir_cut):
    """Colour LCD-sized luminance using private float planes, never sensor controls."""
    r, g, b = rgb
    balance = camera_type == "imx678_color"
    if balance:
        r *= _IMX678_RED_GAIN
        b *= _IMX678_BLUE_GAIN

    # Keep existing detail and suppress chroma noise in the shadows. Compute
    # the mean AFTER balancing so neutral surfaces retain preview luminance.
    mean = (r + 2 * g + b) * 0.25
    scale = np.minimum(luma, 200) / (mean + 16)
    for plane in rgb:
        plane -= mean
        plane *= scale
        plane += luma
        if not balance:
            np.clip(plane, 0, 255, out=plane)
    if ir_cut:
        soft_ir_cut(r, g, b)
    if balance:
        # Above 236, roll the peak smoothly toward 254. One multiplier for
        # all three channels preserves hue instead of clipping green first.
        peak = np.maximum(np.maximum(r, g), b)
        excess = np.maximum(peak - 236, 0)
        factor = 1 - (excess * excess) / ((18 + excess) * np.maximum(peak, 1))
        for plane in rgb:
            plane *= factor
