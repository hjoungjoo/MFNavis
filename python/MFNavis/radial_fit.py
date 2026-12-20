"""Fit the wide-angle projection to paired sensor and catalogue positions."""

from __future__ import annotations

import math

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation


def safe_radial_model(k1: float, k2: float) -> bool:
    """Check invertibility and convergence of the production fixed-point inverse."""
    if not (abs(k1) < 1 and abs(k2) < 1):
        return False
    # r is in units of the sensor corner radius. Follow the inverse up to
    # the corner, rejecting folds and solutions with large round-trip error.
    observed = np.linspace(0, 1, 65)
    r = observed.copy()
    for _ in range(8):
        derivative = 1 + 3 * k1 * r**2 + 5 * k2 * r**4
        if np.any((derivative <= 0) | (derivative >= 2)):
            return False
        r += observed - r * (1 + k1 * r**2 + k2 * r**4)
    return bool(np.max(np.abs(observed - r * (1 + k1 * r**2 + k2 * r**4))) < 0.002)


def fit_radial_pair(solution, seed_points, observed, canvas, *, minimum):
    """Estimate attitude, focal length and two Brown terms jointly.

    Tetra3 returns corrected pixels. Recover the corresponding uncorrected
    measurements by index, preserving the ordering of matched_stars.
    """
    matched = np.asarray(solution.get("matched_centroids", []), dtype=float)
    stars = np.asarray(solution.get("matched_stars", []), dtype=float)
    if (
        matched.ndim != 2
        or matched.shape[1] != 2
        or len(matched) < minimum
        or stars.shape != (len(matched), 3)
        or not np.isfinite(stars[:, :2]).all()
        or not np.isfinite(matched).all()
    ):
        return None
    distances = np.linalg.norm(matched[:, None] - seed_points, axis=2)
    indices = distances.argmin(axis=1)
    if len(np.unique(indices)) != len(matched) or distances.min(axis=1).max() > 0.01:
        return None

    centre = np.asarray(canvas) / 2
    corner2 = float(centre @ centre)
    pixels = observed[indices] - centre
    ra, dec = np.radians(stars[:, :2]).T
    sky = np.column_stack(
        (np.cos(ra) * np.cos(dec), np.sin(ra) * np.cos(dec), np.sin(dec))
    )
    fov = float(solution.get("FOV") or 0)
    if not 0 < fov < 150:
        return None
    focal = canvas[1] / (2 * math.tan(math.radians(fov / 2)))
    # Camera axes are boresight, left, up. Initialise orientation with a
    # least-squares rotation before robustly fitting in the original pixels.
    rays = np.column_stack((np.ones(len(matched)), (centre - matched)[:, ::-1] / focal))
    rays /= np.linalg.norm(rays, axis=1)[:, None]
    u, _, vt = np.linalg.svd(rays.T @ sky)
    rotation = u @ vt
    if np.linalg.det(rotation) <= 0:
        return None
    rotated = sky @ rotation.T
    if np.min(rotated[:, 0]) < 0.2:
        return None

    def residual(params):
        vectors = Rotation.from_rotvec(params[:3]).apply(rotated)
        plane = -vectors[:, 2:0:-1] / vectors[:, :1] * params[3]
        r2 = np.sum(plane**2, axis=1, keepdims=True) / corner2
        return (plane * (1 + params[4] * r2 + params[5] * r2**2) - pixels).ravel()

    result = least_squares(
        residual,
        [0, 0, 0, focal, 0, 0],
        loss="soft_l1",
        f_scale=1.0,
        max_nfev=50,
        bounds=([-0.1] * 3 + [0.7 * focal, -1, -1], [0.1] * 3 + [1.3 * focal, 1, 1]),
    )
    k1, k2 = map(float, result.x[-2:])
    if not result.success or not safe_radial_model(k1, k2):
        return None
    return k1, k2
