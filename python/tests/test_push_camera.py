"""Camera push geometry and mode navigation."""

from types import SimpleNamespace
from datetime import datetime, timezone
from unittest.mock import Mock
import time

import pytest
from PIL import Image, ImageDraw, ImageFont

import PiFinder.i18n  # noqa: F401
from PiFinder.state import UIState
from PiFinder.ui.object_details import (
    DM_CAMERA,
    DM_CONTRAST,
    DM_DESC,
    DM_LOCATE,
    DM_POSS,
    UIObjectDetails,
)

pytestmark = pytest.mark.unit


def camera_ui(resolution, target):
    ui = UIObjectDetails.__new__(UIObjectDetails)
    ui.ui_state = UIState()
    width, height = resolution
    ui.display_class = SimpleNamespace(
        resolution=resolution,
        resX=width,
        resY=height,
        titlebar_height=16,
    )
    font = SimpleNamespace(font=ImageFont.load_default(), height=10)
    ui.fonts = SimpleNamespace(base=font, small=font, large=font)
    ui.colors = SimpleNamespace(get=lambda value: (value, 0, 0))
    ui.screen = Image.new("RGB", resolution)
    ui.draw = ImageDraw.Draw(ui.screen, "RGBA")
    ui.camera_image = Image.new("L", (512, 512))
    ui.camera_zoom_level = 0
    ui.object = SimpleNamespace(display_name="Test star", obj_type="*", const="ORI")
    ui.shared_state = SimpleNamespace(
        target_pixel=lambda: target,
        camera_type=lambda: "imx296",
        camera_lens=lambda: "",
        camera_manual_focal_mm=lambda: None,
        solution=lambda: None,
    )
    ui._camera_optics = SimpleNamespace(
        resolve=lambda *args: SimpleNamespace(fov_degrees=10.2)
    )
    ui._draw_camera_pointer = Mock()
    ui._render_pointing_instructions = Mock()
    ui._render_push_status = Mock()
    ui._push_pointing_status = {}
    ui.config_object = SimpleNamespace(get_option=lambda key, default=None: default)
    ui._unmoved = True
    return ui


@pytest.mark.parametrize("resolution", [(128, 128), (176, 176)])
@pytest.mark.parametrize(
    "mount,guide",
    [
        ({"state": "sync_failed"}, {}),
        ({"state": "usb_absent"}, {}),
        ({"state": "invalid_connection_config"}, {}),
        ({"state": "moving"}, {"service_state": "error"}),
        ({"state": "moving"}, {"tracking_guide_state": "failed"}),
    ],
)
def test_push_status_shows_errors_even_while_moving_and_clears_on_recovery(
    resolution, mount, guide
):
    ui = camera_ui(resolution, (256, 256))
    ui._refresh_push_status = Mock()
    ui._push_mount_status = mount
    ui._push_guide_status = guide
    ui._push_last_attempt = None
    ui.shared_state.imu = lambda: SimpleNamespace(is_usable=lambda: True, moving=True)
    ui.shared_state.solution = lambda: SimpleNamespace(last_solve_attempt=None)
    ui.draw = Mock(wraps=ui.draw)
    UIObjectDetails._render_push_status(ui)
    assert ui.draw.text.call_args.args[1].startswith("Error")
    ui._push_mount_status = {"state": "moving"}
    ui._push_guide_status = {}
    UIObjectDetails._render_push_status(ui)
    assert ui.draw.text.call_args.args[1].startswith("Moving")


@pytest.mark.parametrize("resolution", [(128, 128), (320, 240)])
@pytest.mark.parametrize("zoom_level", [0, 1, 2])
def test_alignment_ring_matches_live_star_and_leaves_center_open(
    resolution, zoom_level
):
    ui = camera_ui(resolution, (230, 310))
    ui.camera_zoom_level = zoom_level
    ImageDraw.Draw(ui.camera_image).ellipse((306, 226, 314, 234), fill=255)
    ui._render_camera_push()
    width, height = resolution
    side = min(width, height - 16)
    crop_size = 512 // (2**zoom_level)
    crop_start = (512 - crop_size) // 2
    x = (width - side) // 2 + ((310.5 - crop_start) * side / crop_size) - 0.5
    y = 16 + (height - 16 - side) // 2 + ((230.5 - crop_start) * side / crop_size) - 0.5
    if zoom_level:
        x, y = (width - 1) / 2, 16 + (height - 16 - 1) / 2
    radius = side * (2**zoom_level) / 10.2  # middle (2 degree) segmented circle
    assert ui.screen.getpixel((round(x), round(y)))[0] > 100
    assert any(
        ui.screen.getpixel((px, py))[0] == 255
        for px in range(round(x - radius * 0.7) - 2, round(x - radius * 0.7) + 3)
        for py in range(round(y + radius * 0.7) - 2, round(y + radius * 0.7) + 3)
    )
    ui.camera_image.paste(0, (0, 0, 512, 512))
    ui._render_camera_push()
    assert ui.screen.getpixel((round(x), round(y))) == (0, 0, 0)
    ui._render_pointing_instructions.assert_called_with(compact=True)
    ui._draw_camera_pointer.assert_called_with((x, y), side, (230, 310), 10.2)


def test_camera_zoom_keys_stop_at_limits_without_changing_equipment():
    ui = camera_ui((320, 240), (256, 256))
    ui.object_display_mode = DM_CAMERA
    ui.update = Mock()
    ui.change_fov = Mock()
    for key, expected in (
        (ui.key_minus, 0),
        (ui.key_plus, 1),
        (ui.key_plus, 2),
        (ui.key_plus, 2),
        (ui.key_minus, 1),
        (ui.key_minus, 0),
        (ui.key_minus, 0),
    ):
        key()
        assert ui.camera_zoom_level == expected
        assert ui.ui_state.push_camera_zoom_level() == expected
        ui.update.assert_called()
    ui.key_plus()
    ui.key_plus()
    assert ui.ui_state.push_camera_zoom_level() == 2
    other = UIObjectDetails.__new__(UIObjectDetails)
    other.ui_state = ui.ui_state
    assert other.camera_zoom_level == 2
    other.camera_zoom_level = 1
    assert ui.camera_zoom_level == 1  # Returning to an older screen also follows it.
    assert UIState().push_camera_zoom_level() == 0  # A new boot starts at 1x.
    ui.change_fov.assert_not_called()
    ui.object_display_mode = DM_LOCATE
    ui.key_plus()
    ui.change_fov.assert_called_with(1)
    ui.key_minus()
    ui.change_fov.assert_called_with(-1)


@pytest.mark.parametrize("zoom_level", [0, 1, 2])
def test_push_reticle_keeps_pixel_center_and_hides_outer_ring_at_max_zoom(
    monkeypatch, zoom_level
):
    from PiFinder.ui import object_details
    from PiFinder.ui.camera_guidance import draw_reticle

    ui = camera_ui((128, 128), (230.25, 310.75))
    ui.camera_zoom_level = zoom_level
    reticle = Mock()
    monkeypatch.setattr(object_details, "draw_reticle", reticle)
    ui._render_camera_push()
    assert reticle.call_args.kwargs["diameters"] == (
        (2, 0.5) if zoom_level == 2 else (4, 2, 0.5)
    )
    # Check the actual raster, not just the requested geometric centre.
    image = Image.new("L", (128, 144))
    draw_reticle(
        ImageDraw.Draw(image),
        (63.5, 71.5),
        112 * 2**zoom_level / 10.2,
        255,
        diameters=(0.5,),
    )
    lit = [(x, y) for y in range(144) for x in range(128) if image.getpixel((x, y))]
    assert sum(x for x, _ in lit) / len(lit) == pytest.approx(63.5)
    assert sum(y for _, y in lit) / len(lit) == pytest.approx(71.5)


@pytest.mark.parametrize("zoom_level", [1, 2])
@pytest.mark.parametrize(
    "target", [(100, 256), (256, 350), (0, 0), (511, 511), (230.25, 310.75)]
)
def test_zoom_centres_alignment_even_near_sensor_edge(zoom_level, target):
    ui = camera_ui((320, 240), target)
    ui.camera_zoom_level = zoom_level
    y, x = target
    ImageDraw.Draw(ui.camera_image).ellipse((x - 4, y - 4, x + 4, y + 4), fill=255)
    ui._render_camera_push()
    ui._draw_camera_pointer.assert_called_with((159.5, 127.5), 224, target, 10.2)
    # The geometric centre lies between four display pixels. At the sensor
    # edge some of those samples legitimately fall in the black padding.
    assert max(ui.screen.crop((159, 127, 161, 129)).getchannel("R").getdata()) > 100


@pytest.mark.parametrize("zoom_level", [1, 2])
def test_zoom_pads_sensor_boundary_without_moving_alignment(zoom_level):
    ui = camera_ui((320, 240), (0, 0))
    ui.camera_zoom_level = zoom_level
    ui.camera_image.paste(255, (0, 0, 512, 512))
    ui._render_camera_push()
    assert ui.screen.getpixel((100, 80)) == (0, 0, 0)
    assert ui.screen.getpixel((200, 150)) == (255, 0, 0)


@pytest.mark.parametrize("zoom_level", [0, 1, 2])
@pytest.mark.parametrize("target", [None, (-1, -1), (float("nan"), 256), (512, 256)])
def test_unavailable_alignment_does_not_invent_center_marker(target, zoom_level):
    ui = camera_ui((128, 128), target)
    ui.camera_zoom_level = zoom_level
    ui._render_camera_push()
    assert ui.screen.crop((30, 45, 100, 85)).getbbox() is None
    ui._draw_camera_pointer.assert_not_called()


def test_square_cycles_camera_and_existing_modes():
    ui = UIObjectDetails.__new__(UIObjectDetails)
    ui.object_display_mode = DM_LOCATE
    ui.update_object_info = Mock()
    ui.update = Mock()
    for expected in (DM_CAMERA, DM_POSS, DM_DESC, DM_CONTRAST, DM_LOCATE):
        ui.key_square()
        assert ui.object_display_mode == expected


def test_camera_without_any_coordinate_keeps_one_line_placeholder():
    ui = camera_ui((128, 128), (256, 256))
    del ui._render_pointing_instructions
    ui._refresh_push_status = Mock()
    ui.shared_state.solution = lambda: SimpleNamespace(has_pointing=lambda: False)
    ui._elipsis_count = 0
    ui.draw = Mock(wraps=ui.draw)
    ui._render_camera_push()
    texts = [call.args[1] for call in ui.draw.text.call_args_list]
    assert texts[-1] == "--  --"
    assert not any("solve" in text.lower() for text in texts)
    assert ui._elipsis_count == 0


@pytest.mark.parametrize(
    "mount_type,reverse,expected",
    [
        ("Alt/Az", "Default", "S L0.005° U1.2°"),
        ("Alt/Az", "Reverse", "S R0.005° U1.2°"),
        ("EQ", "Default", "S -0.005° +1.2°"),
    ],
)
def test_compact_guidance_preserves_signs_and_fine_precision(
    monkeypatch, mount_type, reverse, expected
):
    ui = camera_ui((128, 128), (256, 256))
    del ui._render_pointing_instructions
    ui._refresh_push_status = Mock()
    ui.shared_state.solution = lambda: SimpleNamespace(has_pointing=lambda: True)
    ui.shared_state.altaz_ready = lambda: True
    ui._check_catalog_initialized = lambda: True
    ui._push_guidance_coordinates = lambda: ("S", 10, 20)
    ui.object.ra, ui.object.dec = 11, 21
    ui.shared_state.location = lambda: None
    ui.shared_state.datetime = lambda: None
    ui.mount_type = mount_type
    ui.screen_direction = "right"
    ui._unmoved = True
    ui.config_object = SimpleNamespace(get_option=lambda *args: reverse)
    ui._LEFT_ARROW, ui._RIGHT_ARROW = "L", "R"
    ui._UP_ARROW, ui._DOWN_ARROW = "U", "D"
    ui.draw = Mock(wraps=ui.draw)
    monkeypatch.setattr(
        "PiFinder.ui.object_details.calc_utils.pointing_axis_errors",
        lambda *a, **k: (-0.005, 1.2),
    )
    ui._render_pointing_instructions(compact=True)
    assert [call.args[1] for call in ui.draw.text.call_args_list] == [expected]


def coordinate_sample(source, ra=10.0, dec=20.0, age=0):
    return dict(valid=True, source=source, ra=ra, dec=dec, timestamp=time.time() - age)


@pytest.mark.parametrize("mode,expected", [("mfnavis", "I"), ("indi_mount", "M")])
def test_unsolved_push_uses_coordinate_for_selected_mode(mode, expected):
    ui = camera_ui((128, 128), (256, 256))
    ui.config_object.get_option = (
        lambda key, default=None: mode if key == "indi_goto_method" else default
    )
    ui._push_pointing_status = {
        "imu": coordinate_sample("imu_fallback", 12, 22),
        "mount": coordinate_sample("mount", 13, 23),
    }
    assert ui._push_guidance_coordinates() == (
        ("I", 12, 22) if expected == "I" else ("M", 13, 23)
    )


def test_solve_and_live_imu_prediction_are_labelled_by_actual_source():
    ui = camera_ui((128, 128), (256, 256))
    ui._push_pointing_status = {
        "solved": coordinate_sample("solve"),
        "imu": coordinate_sample("imu_fallback", 12, 22),
    }
    assert ui._push_guidance_coordinates() == ("S", 10, 20)
    ui._push_pointing_status["display"] = coordinate_sample(
        "pifinder_imu_estimate", 11, 21
    )
    assert ui._push_guidance_coordinates() == ("I", 11, 21)
    ui._push_pointing_status.pop("display")
    ui._push_pointing_status["solved"]["timestamp"] -= 13
    assert ui._push_guidance_coordinates() == ("I", 12, 22)


@pytest.mark.parametrize("source", ["solve", "pifinder_imu_estimate"])
def test_stationary_push_keeps_observed_plate_frame_when_solve_expires(source):
    ui = camera_ui((176, 176), (256, 256))
    solved = coordinate_sample(source, 114.164, -14.505, age=22)
    solved["metadata"] = {
        "target_pixel": [256, 256],
        "has_plate_anchor": True,
        "imu_observed_time": time.time() - 1,
    }
    ui._push_pointing_status = {
        "solved": solved,
        "display": coordinate_sample("pifinder_imu_estimate", 114.15, -14.50, age=6),
        "imu": coordinate_sample("imu_fallback", 103.32, -17.64),
    }
    before = solved.copy()
    assert ui._push_guidance_coordinates() == ("I", 114.164, -14.505)
    assert solved == before
    solved["metadata"]["target_pixel"] = [100, 100]
    assert ui._push_guidance_coordinates() is None


@pytest.mark.parametrize("age", [None, 6, -1, float("nan")])
def test_stale_plate_does_not_jump_to_startup_heading(age):
    ui = camera_ui((176, 176), (256, 256))
    solved = coordinate_sample("pifinder_imu_estimate", age=20)
    solved["metadata"] = {
        "has_plate_anchor": True,
        "imu_observed_time": time.time() - age if age is not None else None,
    }
    imu = coordinate_sample("imu_fallback", 103, -17)
    ui._push_pointing_status = {"solved": solved, "imu": imu}
    assert ui._push_guidance_coordinates() is None
    imu["metadata"] = {"alignment_applied": True}
    assert ui._push_guidance_coordinates() == ("I", 103, -17)


def test_push_tracks_aligned_goto_then_returns_to_post_stop_solve():
    ui = camera_ui((176, 176), (256, 256))
    meta = {
        "goto_motion_active": True,
        "state": "connected",
        "position_received_monotonic": time.monotonic(),
        "coordinate_sync": {"origin": "pifinder_goto"},
    }
    mount = dict(coordinate_sample("mount", 114.3, -14.4), aligned=True, metadata=meta)
    ui._push_pointing_status = {
        "mount": mount,
        "display": coordinate_sample("pifinder_imu_estimate", 115, -14.2),
    }
    assert ui._push_guidance_coordinates() == ("M", 114.3, -14.4)
    meta.update(goto_motion_active=False, goto_completed_wall=time.time() - 1)
    assert ui._push_guidance_coordinates() == ("M", 114.3, -14.4)
    ui._push_pointing_status.update(
        display=None,
        solved=dict(
            coordinate_sample("solve"), metadata={"last_solve_success": time.time()}
        ),
    )
    assert ui._push_guidance_coordinates() == ("S", 10, 20)


@pytest.mark.parametrize(
    "change",
    [
        {"aligned": False},
        {"valid": False},
        {"age": 7},
        {"position_received_monotonic": None},
        {"position_received_monotonic": 0},
        {"mount_motion_type": "manual"},
        {"mount_motion_type": "guide_correction"},
        {"coordinate_sync": {"origin": "skysafari_align"}},
        {"goto_motion_active": False},
    ],
)
def test_push_rejects_unsuitable_goto_readback(change):
    ui = camera_ui((176, 176), (256, 256))
    meta = {
        "goto_motion_active": True,
        "position_received_monotonic": time.monotonic(),
        "coordinate_sync": {"origin": "pifinder_goto"},
        **change,
    }
    mount = coordinate_sample("mount", age=change.get("age", 0))
    mount.update(
        valid=change.get("valid", True),
        aligned=change.get("aligned", True),
        metadata=meta,
    )
    ui._push_pointing_status = {
        "mount": mount,
        "display": coordinate_sample("pifinder_imu_estimate", 115, -14.2),
    }
    assert ui._push_guidance_coordinates() == ("I", 115, -14.2)


@pytest.mark.parametrize(
    "invalid",
    [
        {"valid": False},
        {"ra": float("nan")},
        {"dec": 91},
        {"timestamp_offset": -20},
        {"timestamp_offset": 100},
        {"metadata": {"target_pixel": [100, 100]}},
    ],
)
def test_push_does_not_display_invalid_or_old_alignment_coordinates(invalid):
    ui = camera_ui((128, 128), (256, 256))
    invalid = invalid.copy()
    if "timestamp_offset" in invalid:
        # Collection can precede this test by minutes in the full suite.
        invalid["timestamp"] = time.time() + invalid.pop("timestamp_offset")
    ui._push_pointing_status = {"solved": {**coordinate_sample("solve"), **invalid}}
    assert ui._push_guidance_coordinates() is None


@pytest.mark.parametrize(
    "source,mode", [("imu_fallback", "mfnavis"), ("mount", "indi_mount")]
)
def test_unsolved_eq_push_calculates_real_distances_without_gps(source, mode):
    ui = camera_ui((128, 128), (256, 256))
    ui._push_pointing_status = {
        "imu" if source == "imu_fallback" else "mount": coordinate_sample(
            source, 359.9, 20
        )
    }
    ui.config_object.get_option = (
        lambda key, default=None: mode if key == "indi_goto_method" else default
    )
    ui.mount_type = "EQ"
    ui.object.ra, ui.object.dec = 0.1, 21.2
    ui._check_catalog_initialized = lambda: True
    ui.shared_state.location = lambda: None
    ui.shared_state.datetime = lambda: None
    ui.draw = Mock(wraps=ui.draw)
    ui._render_compact_guidance()
    assert len(ui.draw.text.call_args_list) == 1
    text = ui.draw.text.call_args.args[1]
    assert text.startswith("I " if mode == "mfnavis" else "M ")
    assert "+0.2" in text and "+1.2°" in text


@pytest.mark.parametrize(
    "mode,source,key",
    [
        ("mfnavis", "imu_fallback", "imu"),
        ("indi_mount", "mount", "mount"),
    ],
)
@pytest.mark.parametrize("live_fix", [False, True])
@pytest.mark.parametrize("shared_time", [False, True])
def test_altaz_guidance_uses_live_or_saved_site_without_changing_gps(
    monkeypatch, mode, source, key, live_fix, shared_time
):
    from PiFinder import calc_utils
    from PiFinder.state import Location

    ui = camera_ui((176, 176), (256, 256))
    ui._push_pointing_status = {key: coordinate_sample(source, 332.6, 32.8)}
    saved = SimpleNamespace(latitude=37.5, longitude=127.1, height=30, name="Home")
    ui.config_object.get_option = lambda name, default=None: {
        "indi_goto_method": mode,
        "locations.default": saved,
    }.get(name, default)
    live = Location(lat=35, lon=129, altitude=20, lock=live_fix)
    ui.shared_state.location = lambda: live
    epoch = datetime(2026, 10, 11, 15, tzinfo=timezone.utc)
    clock = Mock()
    clock.now.return_value = epoch
    monkeypatch.setattr("PiFinder.ui.object_details.datetime", clock)
    ui.shared_state.datetime = lambda: epoch if shared_time else None
    ui.mount_type = "Alt/Az"
    ui.object.ra, ui.object.dec = 332.5, 33.2
    ui._check_catalog_initialized = lambda: True
    ui._LEFT_ARROW, ui._RIGHT_ARROW = "L", "R"
    ui._UP_ARROW, ui._DOWN_ARROW = "U", "D"
    ui._unmoved = False
    ui.draw = Mock(wraps=ui.draw)
    before = vars(live).copy()
    ui._render_compact_guidance()
    text = ui.draw.text.call_args.args[1]
    assert text.startswith("I " if mode == "mfnavis" else "M ")
    assert text.count("°") == 2
    assert ui.draw.text.call_args.kwargs["fill"] == (255, 0, 0)
    assert vars(live) == before
    assert ui.shared_state.datetime() == (epoch if shared_time else None)
    if shared_time:
        clock.now.assert_not_called()
    else:
        clock.now.assert_called_once_with(timezone.utc)
    selected = ui._push_observer_location()
    assert (selected.lat, selected.lon) == ((35, 129) if live_fix else (37.5, 127.1))
    # Check actual coordinate conversion, not a stubbed pair of errors.
    expected_site = Location(
        lat=35 if live_fix else 37.5,
        lon=129 if live_fix else 127.1,
        altitude=20 if live_fix else 30,
        lock=True,
    )
    errors = calc_utils.pointing_axis_errors(
        332.6, 32.8, 332.5, 33.2, "Alt/Az", expected_site, epoch
    )
    for value in errors:
        value = abs(value)
        decimals = 3 if value < 0.2 else 2 if value < 1 else 1
        assert f"{value:.{decimals}f}°" in text


@pytest.mark.parametrize(
    "saved",
    [
        None,
        SimpleNamespace(latitude=float("nan"), longitude=127, height=0, name="Invalid"),
    ],
)
def test_altaz_guidance_without_valid_site_keeps_placeholder(saved):
    from PiFinder.state import Location

    ui = camera_ui((176, 176), (256, 256))
    ui._push_pointing_status = {"imu": coordinate_sample("imu_fallback")}
    ui.config_object.get_option = lambda key, default=None: (
        saved if key == "locations.default" else default
    )
    ui.shared_state.location = lambda: Location(lock=False)
    ui.shared_state.datetime = lambda: datetime(2026, 10, 11, tzinfo=timezone.utc)
    ui.mount_type = "Alt/Az"
    ui.object.ra, ui.object.dec = 11, 21
    ui._check_catalog_initialized = lambda: True
    ui.draw = Mock(wraps=ui.draw)
    ui._render_compact_guidance()
    assert ui.draw.text.call_args.args[1] == "--  --"


@pytest.mark.parametrize(
    "ra,dec,roll,expected",
    [(1, 0, 0, 180), (-1, 0, 0, 0), (0, 1, 0, -90), (1, 0, 90, 90)],
)
def test_pointer_follows_camera_rotation(ra, dec, roll, expected):
    from PiFinder.ui.camera_guidance import target_direction

    camera = SimpleNamespace(RA=0, Dec=0, Roll=roll)
    angle = target_direction(camera, ra, dec, (256, 256), 10.2)
    assert (angle - expected + 180) % 360 - 180 == pytest.approx(0)


def test_pointer_suppressed_at_alignment_point():
    from PiFinder.ui.camera_guidance import target_direction

    camera = SimpleNamespace(RA=0, Dec=0, Roll=0)
    assert target_direction(camera, 0, 0, (256, 256), 10.2) is None
    assert target_direction(camera, 0, 0, (256, 300), 10.2) == pytest.approx(180)


@pytest.mark.parametrize(
    "frame", [(512, 512, 512), (1920, 1080, 980), (1080, 1920, 980)]
)
def test_push_arrow_uses_same_projection_as_saved_alignment(monkeypatch, frame):
    from PiFinder.alignment_projection import target_pixel_pointing
    from PiFinder.ui import object_details
    from PiFinder.ui.camera_guidance import camera_fov, target_direction

    pixel = (206.36, 250.41)
    camera = SimpleNamespace(RA=12.5, Dec=0.55, Roll=40.8)
    plate = {**vars(camera), "FOV": 27.0, "frame": frame}
    ra, dec = target_pixel_pointing(plate, pixel)
    solution = SimpleNamespace(
        alignment_projection=plate,
        has_pointing=lambda: True,
        pointing=SimpleNamespace(camera=SimpleNamespace(estimate=camera)),
    )
    ui = camera_ui((128, 128), pixel)
    ui.shared_state.solution = lambda: solution
    ui.object.ra, ui.object.dec = ra, dec
    del ui._draw_camera_pointer
    pointer = Mock()
    reticle = Mock()
    monkeypatch.setattr(object_details, "draw_pointer", pointer)
    monkeypatch.setattr(object_details, "draw_reticle", reticle)

    # Regression: the nominal lens scale pointed elsewhere immediately after
    # a successful off-centre alignment with a different measured FOV.
    assert target_direction(camera, ra, dec, pixel, 10.2) is not None
    ui._render_camera_push()
    pointer.assert_not_called()
    assert reticle.call_args.args[2] == pytest.approx(112 / camera_fov(solution, 10.2))

    # A real target displacement must still produce the correct image bearing.
    ui.object.ra, ui.object.dec = target_pixel_pointing(
        plate, (pixel[0], pixel[1] + 10)
    )
    ui._render_camera_push()
    assert pointer.call_args.args[3] == pytest.approx(0.0, abs=1e-8)


@pytest.mark.parametrize(
    "phase,confirmed,visible",
    [
        ("native_tracking", False, False),
        ("native_tracking", True, False),
        ("arrived_waiting_solve", False, False),
        ("complete", False, False),
        ("complete", True, True),
        ("tracking", True, True),
    ],
)
def test_arrival_border_requires_optical_confirmation(phase, confirmed, visible):
    ui = camera_ui((176, 176), (256, 256))
    ui.object.ra, ui.object.dec = 100.0, 20.0
    ui._push_mount_status = {"state": "connected", "tracking_enabled": True}
    ui._push_guide_status = {
        "phase": phase,
        "optical_arrival_confirmed": confirmed,
        "active_target_ra": 100.0,
        "active_target_dec": 20.0,
        "tracking_target_ra": 100.0,
        "tracking_target_dec": 20.0,
    }
    ui.draw = Mock(wraps=ui.draw)
    ui.shared_state.solution = lambda: SimpleNamespace(last_solve_success=time.time())
    ui._render_push_tracking_border()
    assert ui.draw.rectangle.call_count == (2 if visible else 0)


@pytest.mark.parametrize("phase", ["native_tracking", "waiting_solve_resume"])
def test_unsolved_native_tracking_shows_wait(phase):
    ui = camera_ui((176, 176), (256, 256))
    ui._refresh_push_status = Mock()
    ui._push_mount_status = {"state": "connected", "tracking_enabled": True}
    ui._push_guide_status = {"phase": phase}
    ui._push_last_attempt = None
    ui.shared_state.imu = lambda: None
    ui.shared_state.solution = lambda: SimpleNamespace(last_solve_attempt=None)
    ui.draw = Mock(wraps=ui.draw)
    UIObjectDetails._render_push_status(ui)
    assert ui.draw.text.call_args.args[1].startswith("WAIT")


def arrived_ui(monkeypatch, *, success=1000.0):
    ui = camera_ui((176, 176), (256, 256))
    ui.object.ra, ui.object.dec = 100.0, 20.0
    ui._push_mount_status = {"state": "connected", "tracking_enabled": True}
    ui._push_guide_status = {
        "phase": "tracking",
        "optical_arrival_confirmed": True,
        "tracking_target_ra": 100.0,
        "tracking_target_dec": 20.0,
    }
    # A fresh failed attempt or IMU estimate must not renew optical success.
    solution = SimpleNamespace(last_solve_success=success, last_solve_attempt=1013.0)
    ui.shared_state.solution = lambda: solution
    ui.draw = Mock(wraps=ui.draw)
    monkeypatch.setattr("PiFinder.ui.object_details.time.time", lambda: 1013.0)
    return ui, solution


def test_arrival_border_blinks_through_solve_loss_and_recovers(monkeypatch):
    ui, solution = arrived_ui(monkeypatch, success=1010.0)

    def visible_at(stamp):
        monkeypatch.setattr("PiFinder.ui.object_details.time.monotonic", lambda: stamp)
        ui.draw.reset_mock()
        ui._render_push_tracking_border()
        return ui.draw.rectangle.call_count == 2

    # Brief failures retain the solid confirmation during the 12 s grace.
    assert visible_at(100.1) and visible_at(100.6)
    solution.last_solve_success = 1001.0
    assert visible_at(100.6)  # Exactly 12 seconds is still valid.
    solution.last_solve_success = 1000.0
    assert visible_at(100.1)
    assert not visible_at(100.6)
    assert visible_at(101.1)
    assert not visible_at(101.6)
    # Recovery during the dark half-cycle restores a steady border at once.
    solution.last_solve_success = solution.last_solve_attempt = 1013.0
    assert visible_at(101.6) and visible_at(102.1)


@pytest.mark.parametrize("success", [None, 0, float("nan"), float("inf"), 1014.0])
def test_arrival_border_blinks_when_success_timestamp_is_unusable(monkeypatch, success):
    ui, _ = arrived_ui(monkeypatch, success=success)
    monkeypatch.setattr("PiFinder.ui.object_details.time.monotonic", lambda: 100.6)
    ui._render_push_tracking_border()
    assert not ui.draw.rectangle.called
    monkeypatch.setattr("PiFinder.ui.object_details.time.monotonic", lambda: 101.1)
    ui._render_push_tracking_border()
    assert ui.draw.rectangle.call_count == 2


@pytest.mark.parametrize("success", [1000.0, 1013.0])
@pytest.mark.parametrize("stop", ["idle", "stopped", "tracking_off", "target_cleared"])
def test_stop_hides_solid_and_blinking_arrival_border(monkeypatch, success, stop):
    ui, _ = arrived_ui(monkeypatch, success=success)
    if stop == "tracking_off":
        ui._push_mount_status["tracking_enabled"] = False
    elif stop == "target_cleared":
        ui._push_guide_status["tracking_target_ra"] = None
    else:
        # Cancel can clear the GoTo phase before native tracking turns off.
        ui._push_guide_status["phase"] = stop
    for stamp in (100.1, 100.6, 101.1):
        monkeypatch.setattr("PiFinder.ui.object_details.time.monotonic", lambda: stamp)
        ui._render_push_tracking_border()
    assert not ui.draw.rectangle.called


@pytest.mark.parametrize("fresh", [True, False])
def test_completed_border_blinks_during_automatic_recovery(monkeypatch, fresh):
    ui, _ = arrived_ui(monkeypatch, success=1013.0 if fresh else 1000.0)
    ui._push_guide_status.update(
        tracking_guide_state="recovering_goto", tracking_guide_recovery_mode="goto"
    )
    ui._push_mount_status.update(
        tracking_enabled=False,
        mount_motion_active=True,
        goto_motion_active=True,
        state="slewing",
    )
    for stamp, visible in [(100.1, True), (100.6, False), (101.1, True)]:
        monkeypatch.setattr("PiFinder.ui.object_details.time.monotonic", lambda: stamp)
        ui.draw.reset_mock()
        ui._render_push_tracking_border()
        assert (ui.draw.rectangle.call_count == 2) is visible


@pytest.mark.parametrize(
    "block", ["manual", "suspended", "parked", "failed", "new_target"]
)
def test_recovery_border_does_not_hide_real_cancellation_or_failure(monkeypatch, block):
    ui, _ = arrived_ui(monkeypatch, success=1013.0)
    ui._push_guide_status.update(
        tracking_guide_state="recovering_goto", tracking_guide_recovery_mode="goto"
    )
    ui._push_mount_status.update(tracking_enabled=False, mount_motion_active=True)
    if block == "manual":
        ui._push_mount_status["manual_motion_direction"] = "north"
    elif block == "suspended":
        ui._push_guide_status["tracking_guide_suspended"] = True
    elif block == "parked":
        ui._push_mount_status["park_state"] = "Parked"
    elif block == "failed":
        ui._push_mount_status["state"] = "goto_failed"
    else:
        ui._push_guide_status["tracking_target_ra"] = 101.0
    monkeypatch.setattr("PiFinder.ui.object_details.time.monotonic", lambda: 100.1)
    ui._render_push_tracking_border()
    assert not ui.draw.rectangle.called


@pytest.mark.parametrize(
    "zoom,expected", [(0, (16, 8, 4)), (1, (8, 4, 2)), (2, (4, 2, 0.5))]
)
def test_wide_camera_reticle_and_eyepiece_follow_zoom(monkeypatch, zoom, expected):
    from PiFinder.ui import object_details, camera_guidance
    from PiFinder.equipment import Equipment, Eyepiece

    ui = camera_ui((176, 176), (256, 256))
    ui.display_class.titlebar_height = 20
    ui._camera_optics.resolve = lambda *_: SimpleNamespace(fov_degrees=46.274865)
    ui.camera_zoom_level = zoom
    ui.config_object.equipment = Equipment(
        [SimpleNamespace(focal_length_mm=1300)],
        [Eyepiece("Generic", "Plossl", 25, 50, 21.2)],
        0,
        0,
    )
    render = Mock(wraps=camera_guidance.draw_reticle)
    monkeypatch.setattr(object_details, "draw_reticle", render)
    ui._render_camera_push()
    assert render.call_args.kwargs["diameters"] == expected
    assert render.call_args.kwargs["eyepiece"] == pytest.approx(0.93436, abs=0.0001)
    center = render.call_args.args[1]
    assert ui.screen.getpixel(tuple(map(round, center))) == (0, 0, 0)
    assert render.call_args.args[2] == pytest.approx(156 * 2**zoom / 46.274865)
    ui.config_object.equipment.active_eyepiece.field_stop = 0
    assert camera_guidance.eyepiece_fov(ui.config_object) == pytest.approx(50 / 52)
    ui.config_object.get_option = lambda key, default=None: False
    ui._render_camera_push()
    assert render.call_args.kwargs["eyepiece"] is None


def test_solid_field_replaces_overlapping_guide_without_hiding_star():
    from PiFinder.ui.camera_guidance import draw_reticle

    image = Image.new("L", (176, 176))
    draw = Mock(wraps=ImageDraw.Draw(image))
    draw_reticle(draw, (88, 88), 10, 255, diameters=(4, 2, 0.5), eyepiece=2.1)
    assert draw.arc.call_count == 8
    draw.ellipse.assert_called_once()
    assert image.getpixel((88, 88)) == 0
    assert image.getpixel((98, 88)) == 255
    draw.reset_mock()
    draw_reticle(draw, (88, 88), 10, 255, diameters=(4, 2, 0.5), eyepiece=0.08)
    draw.ellipse.assert_not_called()
    assert draw.arc.call_count == 12


@pytest.mark.parametrize("resolution", [(128, 128), (176, 176)])
@pytest.mark.parametrize(
    "case,expected,border",
    [
        ("arrived", "Complete", True),
        ("other", "Other target", False),
        ("unconfirmed", "Other target", False),
        ("manual", "Other target", False),
        ("adjusting", "Adjusting", True),
        ("lost", "WAIT", False),
    ],
)
def test_push_planet_uses_original_goto_for_identity_and_live_position_for_aim(
    monkeypatch, resolution, case, expected, border
):
    ui = camera_ui(resolution, (256, 256))
    ui._refresh_push_status = Mock()
    ui._push_last_attempt = None
    ui.mount_type = "AltAz"
    ui.screen_direction = "flat3"
    ui.shared_state.imu = lambda: None
    ui.shared_state.solution = lambda: SimpleNamespace(
        last_solve_success=time.time(), last_solve_attempt=time.time()
    )
    ui._push_mount_status = {"state": "guide_correction", "tracking_enabled": True}
    original = (148.89075512565347, 13.59169179066156)
    live = (148.892421464635, 13.59028123095549)
    ui.object.ra, ui.object.dec = original
    ui._push_guide_status = {
        "phase": "complete",
        "tracking_body": "JUPITER",
        "optical_arrival_confirmed": case != "unconfirmed",
        "tracking_target_ra": live[0],
        "tracking_target_dec": live[1],
        "tracking_guide_enabled": True,
        "tracking_guide_state": "enabled",
        "goto_plan": {"target_ra": original[0], "target_dec": original[1]},
    }
    if case == "other":
        ui._push_guide_status["goto_plan"]["target_ra"] += 0.001
    if case == "manual":
        ui._push_guide_status["tracking_body"] = None
    if case == "lost":
        ui._push_guide_status["tracking_target_dec"] = None
    aim = Mock(return_value=(0.03 if case == "adjusting" else 0.005, 0.0))
    monkeypatch.setattr("PiFinder.ui.object_details.calc_utils.aim_degrees", aim)
    ui.draw = Mock(wraps=ui.draw)
    UIObjectDetails._render_push_status(ui)
    ui._render_push_tracking_border()
    assert ui.draw.text.call_args.args[1].startswith(expected)
    assert ui.draw.rectangle.call_count == (2 if border else 0)
    if border:
        target = aim.call_args.args[3]
        assert (target.ra, target.dec) == live
    assert (ui.object.ra, ui.object.dec) == original
