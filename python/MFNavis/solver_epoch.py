"""Anchor a temporal star detection to the latest RAW camera exposure."""

from __future__ import annotations

import math

import numpy as np
from scipy.ndimage import gaussian_filter

from PiFinder.alignment_projection import project_target, target_pixel_pointing
from PiFinder.mf_wide_distortion import (
    distort_global_centroids,
    undistort_global_centroids,
)
from PiFinder.solver_frame_map import rotate_centroids
from PiFinder.solve_acceptance import (
    SIDEREAL_RATE_DEG_PER_SECOND,
    angular_separation_deg,
)


def _latest_centres(raw, points):
    """Find a compact peak close to each catalogued star, without another full-frame pass."""
    radius = 11
    y, x = np.rint(points).astype(int).T
    valid = (
        (y >= radius)
        & (x >= radius)
        & (y < raw.shape[0] - radius)
        & (x < raw.shape[1] - radius)
    )
    index = np.flatnonzero(valid)
    if not len(index):
        return index, points[index]
    y, x = y[index], x[index]
    dy, dx = np.mgrid[-radius : radius + 1, -radius : radius + 1]
    patches = raw[y[:, None, None] + dy, x[:, None, None] + dx].astype(float)
    smooth = gaussian_filter(patches, (0, 1, 1))
    background = np.median(smooth, axis=(1, 2), keepdims=True)
    signal = smooth - background
    noise = np.maximum(1.0, 1.4826 * np.median(abs(signal), axis=(1, 2), keepdims=True))
    search = signal[:, 4:-4, 4:-4]
    peak = search.max(axis=(1, 2))
    py, px = np.unravel_index(
        search.reshape(len(index), -1).argmax(axis=1), search.shape[1:]
    )
    aperture = (dy - (py - 7)[:, None, None]) ** 2 + (
        dx - (px - 7)[:, None, None]
    ) ** 2 <= 16
    weights = np.maximum(0, signal - 2 * noise) * aperture
    weights /= np.maximum(1.0, weights.sum(axis=(1, 2), keepdims=True))
    centres = np.column_stack(
        (y + (weights * dy).sum(axis=(1, 2)), x + (weights * dx).sum(axis=(1, 2)))
    )
    good = (peak > 5 * noise.ravel()) & (
        np.linalg.norm(centres - points[index], axis=1) <= 7
    )
    return index[good], centres[good]


def _latest_plate(solution, raw, rotation, coefficients, *, matches=None):
    """Robustly refit only the attitude. Keep the verified star IDs and plate scale."""
    h, w, _ = solution["_alignment_frame"]
    xy = np.asarray(solution["matched_centroids"], dtype=float)
    stars = np.asarray(solution["matched_stars"], dtype=float)
    minimum = max(7, math.ceil(len(xy) * 0.6))
    if len(xy) < minimum or len(xy) != len(stars) or not np.isfinite(xy).all():
        return None
    native, _ = rotate_centroids(xy, (h, w), -rotation)
    if coefficients:
        native = distort_global_centroids(native, raw.shape, coefficients)
    index, fresh = _latest_centres(raw, native)
    if len(index) < minimum:
        return None
    # Reject isolated hot pixels, neighbours and inconsistent peak motion.
    shifts = fresh - native[index]
    keep = np.linalg.norm(shifts - np.median(shifts, axis=0), axis=1) <= 1.75
    index, fresh = index[keep], fresh[keep]
    if len(index) < minimum:
        return None
    if coefficients:
        fresh = undistort_global_centroids(fresh, raw.shape, coefficients)
    measured, _ = rotate_centroids(fresh, raw.shape, rotation)
    focal = w / (2 * math.tan(math.radians(solution["FOV"]) / 2))
    rays = np.column_stack(
        (np.full(len(index), focal), w / 2 - measured[:, 1], h / 2 - measured[:, 0])
    )
    rays /= np.linalg.norm(rays, axis=1)[:, None]
    ra, dec = np.radians(stars[index, :2].T)
    sky = np.column_stack(
        (np.cos(ra) * np.cos(dec), np.sin(ra) * np.cos(dec), np.sin(dec))
    )
    if not np.isfinite(sky).all() or np.linalg.norm(
        np.std(measured, axis=0)
    ) < 0.07 * min(h, w):
        return None
    # Iteratively downweight residuals above roughly one native pixel.
    pixel_arcsec = math.degrees(1 / focal) * 3600
    weights = np.ones(len(index))
    for _ in range(5):
        u, _, vt = np.linalg.svd((rays * weights[:, None]).T @ sky)
        rot = u @ vt
        residual = np.linalg.norm(rays @ rot - sky, axis=1) * 206264.806
        weights = 1 / (1 + (residual / max(30.0, 1.25 * pixel_arcsec)) ** 2)
    rms = float(np.sqrt(np.mean(residual**2)))
    if np.linalg.det(rot) < 0 or not math.isfinite(rms) or rms > 180:
        return None
    ra = math.degrees(math.atan2(rot[0, 1], rot[0, 0])) % 360
    dec = math.degrees(math.atan2(rot[0, 2], math.hypot(rot[1, 2], rot[2, 2])))
    roll = math.degrees(math.atan2(rot[1, 2], rot[2, 2])) % 360
    change = angular_separation_deg(ra, dec, solution["RA"], solution["Dec"])
    if change * 3600 > 8 * pixel_arcsec:
        return None
    if matches is not None:
        matches.update(
            matched_centroids=measured.tolist(), matched_stars=stars[index].tolist()
        )
        if solution.get("matched_catID") is not None:
            matches["matched_catID"] = np.asarray(solution["matched_catID"])[
                index
            ].tolist()
    return dict(RA=ra, Dec=dec, Roll=roll), len(index), rms


def anchor_solution(
    solution, run, rotation, coefficients, target_pixel, target_sky_coord=None
):
    """Keep exposure_end as the frame identity and report the temporal window separately."""
    times = run.exposure_times
    if len(times) < 2:
        return solution
    mode = run.field_mode
    mean_age = sum(times[-1] - t for t in times) / len(times)
    info = dict(
        mode=mode,
        frames=len(times),
        first_end=times[0],
        last_end=times[-1],
        mean_age_s=mean_age,
        method="unadjusted",
    )
    result = dict(solution, _epoch=info)
    fit = None
    if (
        run.context_frame is not None
        and solution.get("matched_centroids") is not None
        and solution.get("matched_stars") is not None
    ):
        try:
            fit = _latest_plate(solution, run.context_frame, rotation, coefficients)
        except (
            ArithmeticError,
            IndexError,
            ValueError,
            TypeError,
            np.linalg.LinAlgError,
        ):
            fit = None
    if fit is not None:
        attitude, count, rms = fit
        result.update(attitude)
        info.update(method="latest_raw", stars=count, rmse_arcsec=rms)
    elif mode == "fixed" and 0 < mean_age <= 20:
        # Only a known stationary terrestrial field permits this fallback.
        result["RA"] = (solution["RA"] + mean_age * SIDEREAL_RATE_DEG_PER_SECOND) % 360
        info["method"] = "fixed_mean"
    else:
        return result
    plate = dict(result, frame=solution["_alignment_frame"])
    result["RA_target"], result["Dec_target"] = target_pixel_pointing(
        plate, target_pixel
    )
    if target_sky_coord is not None:
        result["y_target"], result["x_target"] = project_target(
            plate, *target_sky_coord[0]
        )
    info["shift_arcsec"] = (
        angular_separation_deg(
            solution["RA"], solution["Dec"], result["RA"], result["Dec"]
        )
        * 3600
    )
    return result
