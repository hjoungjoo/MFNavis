"""Camera map navigation and agreement with accepted solver geometry."""

from types import SimpleNamespace as NS
from unittest.mock import Mock
import time

import numpy as np
import pytest
from PIL import Image

import PiFinder.i18n  # noqa: F401
from PiFinder.alignment_projection import target_pixel_pointing
from PiFinder.ui.camera_chart import CameraChart
from PiFinder.ui.camera_guidance import camera_fov
from PiFinder.ui.object_details import DM_CAMERA, DM_POSS, UIObjectDetails, UILog

pytestmark = pytest.mark.unit


def details(from_chart):
    ui = UIObjectDetails.__new__(UIObjectDetails)
    ui.object_display_mode = DM_CAMERA
    ui.object = NS(ra=10, dec=20)
    ui._camera_chart = Mock() if from_chart else None
    ui.shared_state = NS(solution=lambda: NS(has_pointing=lambda: True))
    ui.add_to_stack = Mock()
    ui.maybe_add_to_recents = Mock()
    ui.update_object_info = Mock()
    ui.update = Mock()
    return ui


def test_chart_camera_inserts_overlay_before_log_and_left_unwinds_one_step():
    ui = details(True)
    ui.key_right()
    assert ui._chart_overlay
    ui.add_to_stack.assert_not_called()
    assert ui.key_left() is False
    assert not ui._chart_overlay
    ui.key_right()
    ui.key_right()
    assert ui.add_to_stack.call_args.args[0]["class"] is UILog
    ui.key_square()
    assert not ui._chart_overlay and ui.object_display_mode == DM_POSS
    assert ui.key_left() is True


@pytest.mark.parametrize("from_chart, mode", [(False, DM_CAMERA), (True, DM_POSS)])
def test_other_details_still_open_log_directly(from_chart, mode):
    ui = details(from_chart)
    ui.object_display_mode = mode
    ui.key_right()
    assert ui.add_to_stack.call_args.args[0]["class"] is UILog
    assert not ui._chart_overlay


def field_at(plate, pixels):
    ra, dec = np.radians([target_pixel_pointing(plate, p) for p in pixels]).T
    vectors = np.array(
        [np.cos(ra) * np.cos(dec), np.sin(ra) * np.cos(dec), np.sin(dec)]
    )

    def positions(v):
        return NS(position=NS(au=v))

    return NS(
        colors=NS(get=lambda v: (v, 0, 0)),
        stars={"magnitude": NS(to_numpy=lambda: np.full(len(pixels), 6.0))},
        star_positions=positions(vectors),
        const_start_star_positions=positions(vectors[:, :1]),
        const_end_star_positions=positions(vectors[:, -1:]),
    )


def overlay(plate, pixels):
    camera = NS(RA=plate["RA"], Dec=plate["Dec"], Roll=plate["Roll"])
    solution = NS(
        has_pointing=lambda: True,
        pointing=NS(camera=NS(estimate=camera)),
        estimate_time=time.time(),
        alignment_projection=plate,
    )
    layer = CameraChart(field_at(plate, pixels), [])
    config = NS(get_option=lambda key, default: 0)

    def render(target=(256, 256), zoom=0, resolution=(128, 128)):
        screen = Image.new("RGB", resolution)
        active = layer.draw(
            screen,
            solution,
            camera_fov(solution, 10),
            target,
            zoom,
            16,
            min(screen.width, screen.height - 16),
            NS(ra=0, dec=0),
            config,
            12,
        )
        return active, screen

    return render, layer, solution, config


@pytest.mark.parametrize("zoom", [0, 1, 2])
@pytest.mark.parametrize("resolution", [(128, 128), (176, 176), (320, 240)])
@pytest.mark.parametrize("roll", [0, 87, -134])
def test_map_tracks_rotated_full_frame_and_off_axis_zoom(zoom, resolution, roll):
    plate = dict(RA=359.7, Dec=64.2, Roll=roll, FOV=17, frame=(1200, 1920, 980))
    target = (239.25, 305.75)
    star = (257.25, 282.75)
    render, _, _, _ = overlay(plate, [star])
    active, image = render(target, zoom, resolution)
    assert active
    width, height = resolution
    side = min(width, height - 16)
    cy, cx = (255.5, 255.5) if not zoom else target
    x = (width - side) // 2 + (side - 1) / 2 + (star[1] - cx) * side * 2**zoom / 512
    y = (
        16
        + (height - 16 - side) // 2
        + (side - 1) / 2
        + (star[0] - cy) * side * 2**zoom / 512
    )
    assert image.getpixel((round(x), round(y))) == (90, 0, 0)
    assert image.getchannel("R").histogram()[90] == 1


def test_map_omits_sensor_padding_and_stale_positions_then_recovers():
    plate = dict(RA=12, Dec=10, Roll=10, FOV=10, frame=(512, 512, 512))
    render, layer, solution, config = overlay(plate, [(0, -20), (0, 20)])
    config.get_option = lambda key, default: 128
    active, image = render((0, 0), 2)
    assert active and image.getbbox() is not None
    assert image.crop((0, 0, 64, 128)).getbbox() is None
    layer._render = Mock(wraps=layer._render)
    render((0, 0), 2)
    layer._render.assert_not_called()
    solution.estimate_time = time.time() - 20
    active, image = render((0, 0), 2)
    assert not active and image.getbbox() is None
    solution.estimate_time = time.time()
    solution.pointing.camera.estimate.Roll = 35
    assert render((0, 0), 2)[0]
    layer._render.assert_called_once()
    solution.pointing.camera.estimate = None
    assert not render()[0]


def test_unsolved_camera_draws_provisional_map_and_recovers_without_another_key():
    plate = dict(RA=12, Dec=10, Roll=10, FOV=10, frame=(512, 512, 512))
    render, layer, solution, _ = overlay(plate, [(230, 285)])
    layer._imu_pose = Mock(return_value=NS(RA=12, Dec=10, Roll=10))
    solution.has_pointing = lambda: False
    active, image = render()
    assert active and layer.estimated and image.getbbox()
    layer._imu_pose.return_value = None
    active, image = render()
    assert not active and image.getbbox() is None
    solution.has_pointing = lambda: True
    assert render()[0] and not layer.estimated
    assert layer._imu_pose.call_count == 2
