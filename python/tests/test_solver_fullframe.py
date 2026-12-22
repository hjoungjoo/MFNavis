#!/usr/bin/python
# -*- coding:utf-8 -*-
"""Full-frame crop counts, centre-first solve ordering and motion recovery."""

import numpy as np
import pytest

from PiFinder import solver, solver_frame_map
from PiFinder.mf_wide_distortion import undistort_global_centroids

FULL_H, FULL_W = 1080, 1920
CROP_W = 980
TARGET_512 = (300.0, 340.0)


@pytest.mark.unit
@pytest.mark.parametrize("rotation", [0, 90, 180, 270, 32])
@pytest.mark.parametrize("coefficients", [None, {"k1": -0.345606, "k2": 0.150474}])
def test_matched_centroids_return_to_sensor_for_photometry(rotation, coefficients):
    shape = (2180, 3856)
    stars = np.array([[410.3, 1010.5], [1089.5, 1927.5], [1740.8, 2900.2]])
    corrected = (
        undistort_global_centroids(stars, shape, coefficients)
        if coefficients
        else stars
    )
    solved, _ = solver_frame_map.rotate_centroids(corrected, shape, rotation)
    restored = solver_frame_map.matched_centroids_to_raw(
        solved, shape, rotation, coefficients
    )
    np.testing.assert_allclose(restored, stars, atol=0.01, rtol=0)


@pytest.mark.unit
def test_count_in_crop_uses_centred_window():
    # imx462: crop window is y 50..1030, x 470..1450
    centroids = [
        (540.0, 960.0),  # dead centre -> in
        (51.0, 471.0),  # just inside both edges -> in
        (49.0, 960.0),  # above the crop -> out
        (540.0, 1451.0),  # right of the crop -> out
        (1035.0, 960.0),  # below the crop -> out
    ]
    assert solver._count_in_crop(centroids, (FULL_H, FULL_W), CROP_W) == 2
    assert solver._count_in_crop([], (FULL_H, FULL_W), CROP_W) == 0
    assert solver._count_in_crop(None, (FULL_H, FULL_W), CROP_W) == 0


@pytest.mark.unit
def test_post_motion_raw_fast_path_releases_two_stationary_solves():
    bypass, remaining = solver._post_motion_raw_fast_path(
        frame_moving=True, raw_solved=False, remaining=0
    )
    assert bypass is False
    assert remaining == solver.POST_MOTION_RAW_FAST_FRAMES

    bypass, remaining = solver._post_motion_raw_fast_path(
        frame_moving=False, raw_solved=True, remaining=remaining
    )
    assert bypass is True
    assert remaining == 1

    bypass, remaining = solver._post_motion_raw_fast_path(
        frame_moving=False, raw_solved=True, remaining=remaining
    )
    assert bypass is True
    assert remaining == 0

    bypass, remaining = solver._post_motion_raw_fast_path(
        frame_moving=False, raw_solved=True, remaining=remaining
    )
    assert bypass is False


@pytest.mark.unit
def test_post_motion_fast_budget_waits_for_a_valid_raw_solve():
    bypass, remaining = solver._post_motion_raw_fast_path(
        frame_moving=False,
        raw_solved=False,
        remaining=solver.POST_MOTION_RAW_FAST_FRAMES,
    )
    assert bypass is False
    assert remaining == solver.POST_MOTION_RAW_FAST_FRAMES


@pytest.mark.unit
def test_fresh_mount_motion_status_marks_solver_frame_moving():
    status = {
        "updated": 100.0,
        "mount_motion_active": True,
        "goto_motion_active": True,
    }

    assert solver._mount_status_reports_motion(status, now=101.0) is True


@pytest.mark.unit
def test_stale_mount_motion_status_is_ignored():
    status = {"updated": 100.0, "mount_motion_active": True}

    assert solver._mount_status_reports_motion(status, now=106.0) is False


@pytest.mark.unit
def test_center_square_subset_selects_max_centered_square():
    # 1920x1080 -> square side 1080, x in [420, 1500)
    pts = [
        (540.0, 960.0),  # centre -> in
        (0.0, 420.0),  # on the left edge of the square -> in
        (1079.0, 1499.0),  # bottom-right inside corner -> in
        (540.0, 419.0),  # just left of the square -> out
        (540.0, 1500.0),  # just right of the square -> out
    ]
    kept = solver._center_square_subset(pts, (1080, 1920))
    assert len(kept) == 3
    assert solver._center_square_subset([], (1080, 1920)).shape == (0, 2)


@pytest.mark.unit
def test_center_first_remainder_prefers_sep_center_before_any_full_frame():
    calls = []

    def stage(name, solution):
        def run():
            calls.append(name)
            return solution

        return run

    solution, path = solver._solve_center_first_remainder(
        (
            ("sep_center", stage("sep_center", {"RA": 1.0})),
            ("cedar_full", stage("cedar_full", {"RA": 2.0})),
            ("sep_full", stage("sep_full", {"RA": 3.0})),
        )
    )

    assert path == "sep_center"
    assert solution["RA"] == 1.0
    assert calls == ["sep_center"]


@pytest.mark.unit
def test_center_first_remainder_uses_full_paths_only_after_center_failure():
    calls = []

    def stage(name, solution):
        def run():
            calls.append(name)
            return solution

        return run

    solution, path = solver._solve_center_first_remainder(
        (
            ("sep_center", stage("sep_center", {})),
            ("cedar_full", stage("cedar_full", {"RA": 2.0})),
            ("sep_full", stage("sep_full", {"RA": 3.0})),
        )
    )

    assert path == "cedar_full"
    assert solution["RA"] == 2.0
    assert calls == ["sep_center", "cedar_full"]


@pytest.mark.unit
def test_center_first_remainder_uses_sep_full_as_last_resort():
    calls = []

    def stage(name, solution):
        def run():
            calls.append(name)
            return solution

        return run

    solution, path = solver._solve_center_first_remainder(
        (
            ("sep_center", stage("sep_center", {})),
            ("cedar_full", stage("cedar_full", {})),
            ("sep_full", stage("sep_full", {"RA": 3.0})),
        )
    )

    assert path == "sep_full"
    assert solution["RA"] == 3.0
    assert calls == ["sep_center", "cedar_full", "sep_full"]
