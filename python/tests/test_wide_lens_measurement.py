"""Wide-angle calibration uses native coordinates and leaves live rankings alone."""

from dataclasses import replace
import math
from types import SimpleNamespace

import numpy as np
import pytest

from PiFinder.lens_measurement import measure_lens_frame
from PiFinder.mf_distortion_calibration import (
    DistortionCalibrationSession,
    measure_distortion_frame,
)
from PiFinder.mf_wide_distortion import distort_global_centroids, projected_fov
from PiFinder.radial_fit import safe_radial_model
from PiFinder.solver import _calibration_input_from_run
from PiFinder.ui.distortion_calibration import distortion_progress_values

pytestmark = pytest.mark.unit
HW = (2180, 3856)
FOV = math.degrees(2 * math.atan(2.18 / 5.1))


@pytest.mark.parametrize("base,expected", [(FOV, 127), (29.63, 48)])
def test_expanded_candidates_and_raw_glare_filter_are_wide_only(base, expected):
    frame = np.zeros(HW, np.uint16)
    points = np.array([[100 + i * 10, 150] for i in range(130)], float)
    points[0] = [200, 400]
    points[1] = [300, 600]
    frame[189:211, 389:411] = 4095
    frame[299:302, 599:602] = 4095
    run = SimpleNamespace(
        frame_id=12,
        frame_hw=HW,
        detection=SimpleNamespace(
            centroids=points[:48], overlay_centroids=points, backend="mf"
        ),
    )
    geometry = dict(
        base_fov_degrees=base,
        rotation_deg=90,
        crop_width_px=2180,
        saturation_level=4095,
    )
    payload = _calibration_input_from_run(
        run, geometry, expected_frame_id=12, source="preprocessed", raw_frame=frame
    )
    assert len(run.detection.centroids) == 48
    assert len(payload["centroids"]) == expected
    np.testing.assert_equal(payload["centroids"][0], points[int(base == FOV)])


@pytest.mark.parametrize("success_index", [0, 1, 2])
def test_wide_lens_expands_and_converts_to_full_crop(success_index):
    calls = []

    def solve(points, shape, **kw):
        side = shape[1]
        calls.append(side)
        assert side == (1090, 1453, 2180)[len(calls) - 1]
        if side == 2180:
            assert kw["fov_estimate"] is None
        else:
            assert kw["fov_estimate"] == pytest.approx(
                math.degrees(2 * math.atan(side * 0.001 / 5.1))
            )
        if len(calls) <= success_index:
            return {}
        k = -0.025 if side != 2180 else 0
        edge = math.degrees(2 * math.atan(side * 0.001 * (1 - k) / 5.1))
        return dict(
            RA=25, Dec=-5, Matches=10, RMSE=60, FOV=edge, distortion=k, Prob=1e-10
        )

    payload = dict(
        centroids=np.arange(20).reshape(10, 2) + [1000, 1800],
        frame_hw=HW,
        base_fov_degrees=FOV,
    )
    result = measure_lens_frame(
        SimpleNamespace(solve_from_centroids=solve), payload, "imx678_color"
    )
    assert len(calls) == success_index + 1
    assert result["focal_length_mm"] == pytest.approx(5.1)
    assert result["fov_deg"] == pytest.approx(FOV)


def _sky():
    # Fixed pinhole projection with stars at three radii. The fitter gets
    # stellar coordinates only, never the generating coefficients.
    radii = np.repeat([350, 950, 1750], 16)
    angles = np.tile(np.linspace(-0.5, 0.5, 16), 3)
    offsets = np.column_stack((np.sin(angles), np.cos(angles))) * radii[:, None]
    offsets[::2] *= -1
    observed = distort_global_centroids(
        offsets + np.array(HW) / 2, HW, dict(k1=-0.32, k2=0.14)
    )
    rays = np.column_stack((np.ones(len(offsets)), -offsets[:, ::-1] / 2550))
    ra = np.degrees(np.arctan2(rays[:, 1], rays[:, 0]))
    dec = np.degrees(np.arctan2(rays[:, 2], np.hypot(rays[:, 0], rays[:, 1])))
    return observed, np.column_stack((ra, dec, np.ones(len(dec))))


def _measure(*, edge=True, ra=0, rmse=90):
    observed, stars = _sky()

    def solve(points, shape, **kw):
        if (
            "match_radius" in kw
            and len(points) > 48
            and np.array_equal(points, observed)
        ):
            return {}
        seed = "match_radius" not in kw
        take = 48 if seed or edge else 32
        return dict(
            RA=0 if seed else ra,
            Dec=0,
            FOV=projected_fov(FOV, 3856, 2180),
            RMSE=350 if seed else rmse,
            Matches=take,
            matched_centroids=points[:take],
            matched_stars=stars[:take],
        )

    # More points are available for replay than for the seed solve.
    observed = np.vstack((observed, observed[:10] + 5))
    return measure_distortion_frame(
        SimpleNamespace(solve_from_centroids=solve),
        observed,
        HW,
        rotation_deg=0,
        crop_width_px=2180,
        base_fov_degrees=FOV,
    )


def test_wide_fit_recovers_both_coefficients_and_requires_stability():
    result = _measure()
    assert result.accepted
    assert result.measurement.k1 == pytest.approx(-0.32, abs=0.002)
    assert result.measurement.k2 == pytest.approx(0.14, abs=0.002)
    session = DistortionCalibrationSession("imx678_color", "manual-5.1000mm", 42)
    for _ in range(4):
        session.add(result)
    assert not session.ready()
    session.add(result)
    coeffs, summary = session.profile_values()
    assert coeffs["k2"] == result.measurement.k2
    assert summary["k2_mad"] == 0
    assert distortion_progress_values(coeffs, 42)["k2"] == coeffs["k2"]
    session.samples = [
        replace(result.measurement, k2=k) for k in (0.02, 0.06, 0.14, 0.21, 0.3)
    ]
    assert not session.ready()


@pytest.mark.parametrize(
    "options,reason",
    [
        ({"edge": False}, "not_enough_field_coverage"),
        ({"ra": 0.5}, "corrected_coordinate_mismatch"),
        ({"rmse": 185}, "distortion_fit_failed"),
    ],
)
def test_wide_fit_requires_valid_replay(options, reason):
    result = _measure(**options)
    assert not result.accepted
    assert result.reason == reason


def test_noninvertible_model_rejected():
    assert not safe_radial_model(-0.55, 0.01)
    assert not safe_radial_model(np.nan, 0.1)
