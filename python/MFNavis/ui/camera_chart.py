"""Project Chart's catalog onto the rotated camera preview in object details."""

import math
import time

import numpy as np
import quaternion
from PIL import Image, ImageChops, ImageDraw

from PiFinder.alignment_projection import _plate_rotation
from PiFinder.pointing_model.imu_dead_reckoning import ImuDeadReckoning
from PiFinder.solver_frame_map import map_frame_pixel_to_target
from PiFinder.types.positioning import Pointing, SolveSource
from PiFinder.ui.camera_guidance import _projection_geometry, preview_crop


def imu_camera_pose(sample, latitude, rotation):
    """Provisional camera pose from the same ENU sample that gave Chart RA/Dec."""
    coords = sample.radec()
    quat = sample.metadata.get("quat")
    if coords is None or quat is None or len(quat) != 4:
        return None
    mount = ImuDeadReckoning._q_imu2cam(
        sample.metadata["imu_mount"], solve_rotation_deg=rotation
    )
    attitude = quaternion.quaternion(*quat) * mount
    # In local east/north/up, the celestial north pole is (0, cos φ, sin φ).
    # Its camera-plane components are proportional to sin and cos of roll.
    lat = math.radians(latitude)
    pole = np.array([0.0, math.cos(lat), math.sin(lat)])
    left, up, _ = quaternion.as_rotation_matrix(attitude).T @ pole
    if not math.hypot(left, up) > 1e-8:
        return None
    return Pointing(*coords, math.degrees(math.atan2(left, up)))


class CameraChart:
    """One cached map per detail view. Never mutate the preloaded Chart."""

    def __init__(self, field, objects, imu_pose=None):
        self.field = field
        self.objects = objects
        self._imu_pose = imu_pose
        self.estimated = False
        self._key = None
        self._layer = None

    def draw(
        self, screen, solution, fov, target, zoom, top, side, selected, config, max_age
    ):
        camera = (
            solution.pointing.camera.estimate
            if solution and solution.has_pointing()
            else None
        )
        stamp = getattr(solution, "estimate_time", None)
        self.estimated = getattr(solution, "solve_source", None) in (
            SolveSource.IMU,
            SolveSource.CAMERA_FAILED,
        )
        if camera is None or stamp is None or not 0 <= time.time() - stamp <= max_age:
            camera = self._imu_pose() if self._imu_pose is not None else None
            if camera is None:
                return False
            self.estimated = True
        pose = camera.RA, camera.Dec, camera.Roll
        if (
            not all(math.isfinite(v) for v in pose)
            or not -90 <= camera.Dec <= 90
            or not 0 < fov < 180
        ):
            return False

        # Camera-axis pointing is at (h/2, w/2) in the solved canvas. Its
        # pixel center need not coincide with the saved eyepiece alignment.
        geometry = _projection_geometry(getattr(solution, "alignment_projection", None))
        h, w, crop = geometry[:3] if geometry else (512, 512, 512)
        cy, cx = map_frame_pixel_to_target((h / 2, w / 2), (h, w), crop)
        x0, y0, size, _ = preview_crop(zoom, target)
        lines = config.get_option("chart_constellations", 64)
        markers = config.get_option("chart_dso", 128)
        key = (
            pose,
            fov,
            cx,
            cy,
            x0,
            y0,
            size,
            side,
            lines,
            markers,
            selected.ra,
            selected.dec,
        )
        if key != self._key:
            rotation = _plate_rotation(
                dict(RA=camera.RA, Dec=camera.Dec, Roll=camera.Roll)
            )
            scale = side / size
            origin = ((cx + 0.5 - x0) * scale - 0.5, (cy + 0.5 - y0) * scale - 0.5)
            focal = 256 * scale / math.tan(math.radians(fov) / 2)
            layer = self._render(
                rotation, origin, focal, side, lines, markers, selected
            )
            # Zoom near a sensor edge pads the preview with black. Clip the
            # sky to the same physical pixels, including constellation lines.
            box = (
                max(0, round(-x0 * scale)),
                max(0, round(-y0 * scale)),
                min(side, round((512 - x0) * scale)),
                min(side, round((512 - y0) * scale)),
            )
            self._layer = Image.new("RGB", (side, side))
            self._layer.paste(layer.crop(box), box)
            self._key = key

        left = (screen.width - side) // 2
        y = top + (screen.height - top - side) // 2
        image = screen.crop((left, y, left + side, y + side))
        screen.paste(ImageChops.add(image, self._layer), (left, y))
        return True

    def _render(self, rotation, origin, focal, side, lines, markers, selected):
        # Gnomonic camera projection, including roll, in the same convention
        # as alignment_projection.project_target. Reject the rear hemisphere.
        def project(vectors):
            z, east, north = np.einsum("ij,jn->in", rotation, vectors)
            factor = np.divide(focal, z, out=np.full_like(z, np.nan), where=z > 0)
            return origin[0] - east * factor, origin[1] - north * factor

        field = self.field
        layer = Image.new("RGB", (side, side))
        draw = ImageDraw.Draw(layer)
        color = field.colors.get
        if lines:
            ax, ay = project(field.const_start_star_positions.position.au)
            bx, by = project(field.const_end_star_positions.position.au)
            # Include segments crossing the frame even when both stars lie outside.
            visible = (
                (np.minimum(ax, bx) < side)
                & (np.maximum(ax, bx) >= 0)
                & (np.minimum(ay, by) < side)
                & (np.maximum(ay, by) >= 0)
            )
            for i in np.flatnonzero(visible):
                draw.line((ax[i], ay[i], bx[i], by[i]), fill=color(lines))

        x, y = project(field.star_positions.position.au)
        mag = field.stars["magnitude"].to_numpy()
        visible = (x >= 0) & (x < side) & (y >= 0) & (y < side)
        for i in np.flatnonzero(visible):
            px, py = round(x[i]), round(y[i])
            if mag[i] < 5:
                r = 2 if mag[i] < 3 else 1
                draw.ellipse((px - r, py - r, px + r, py + r), outline=color(170))
            else:
                draw.point((px, py), fill=color(90))

        # Reuse the ranked Chart markers. Retain the selected object even
        # when the other catalog markers are disabled.
        objects = self.objects if markers else [selected]
        coords = [
            (o.ra, o.dec) for o in objects if o.ra is not None and o.dec is not None
        ]
        if coords:
            ra, dec = np.radians(coords).T
            x, y = project(
                (np.cos(ra) * np.cos(dec), np.sin(ra) * np.cos(dec), np.sin(dec))
            )
            for (ra, dec), px, py in zip(coords, x, y):
                if not (0 <= px < side and 0 <= py < side):
                    continue
                if (ra, dec) == (selected.ra, selected.dec):
                    draw.polygon(
                        [(px - 5, py), (px, py - 5), (px + 5, py), (px, py + 5)],
                        outline=color(255),
                    )
                else:
                    draw.rectangle(
                        (px - 3, py - 3, px + 3, py + 3), outline=color(markers)
                    )
        return layer
