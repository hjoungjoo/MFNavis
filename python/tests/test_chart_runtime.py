"""Exercise the real Chart UI with a deterministic, disk-free starfield."""

import time
from queue import Queue
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import quaternion
from PIL import Image, ImageDraw

import PiFinder.i18n  # noqa: F401
from PiFinder.displays import DisplayHeadless, DisplayHeadless176, DisplayHeadless320
from PiFinder.types.positioning import ImuSample, PointingEstimate, SolveSource
from PiFinder.ui import chart as chart_module, menu_structure
from PiFinder.ui.menu_manager import MenuManager

pytestmark = pytest.mark.unit


def marker(identity, ra=0.0):
    return SimpleNamespace(
        object_id=identity,
        ra=ra,
        dec=0.0,
        obj_type="Gx",
        display_name=f"NGC {identity}",
        names=[],
        size=SimpleNamespace(is_vertices=False),
    )


class FakeStarfield:
    def __init__(self, colors, resolution):
        self.resolution = resolution
        self.calls = []
        self.frames = 0

    def set_fov(self, fov):
        self.fov = fov

    def plot_starfield(self, *args):
        self.frames += 1
        return Image.new("RGB", self.resolution), []

    def plot_markers(self, markers):
        self.calls.append(markers)
        image = Image.new("RGB", self.resolution)
        ImageDraw.Draw(image).point(
            (self.resolution[0] // 2, self.resolution[1] // 2), fill=(255, 0, 0)
        )
        return image

    def radec_to_xy_many(self, ras, decs):
        return (
            [self.resolution[0] / 2 + ra for ra in ras],
            [self.resolution[1] / 2 + dec for dec in decs],
        )

    def radec_to_xy(self, ra, dec):
        xs, ys = self.radec_to_xy_many([ra], [dec])
        return xs[0], ys[0]


@pytest.fixture(params=(DisplayHeadless, DisplayHeadless176, DisplayHeadless320))
def chart(request, monkeypatch):
    monkeypatch.setattr(chart_module.plot, "Starfield", FakeStarfield)
    settings = {
        "chart_center_object": "On",
        "chart_dso": 128,
        "chart_radec": "Off",
        "chart_coord_sys": "eq_north_up",
        "chart_reticle": 0,
        "text_scroll_speed": "Off",
    }
    config = SimpleNamespace(
        get_option=lambda key, default=None: settings.get(key, default)
    )
    ui = SimpleNamespace(target_obj=None, objects=[marker(1), marker(2, 8.0)])
    ui.target = lambda: ui.target_obj
    ui.observing_list = lambda: ui.objects
    estimate = SimpleNamespace(RA=0.0, Dec=0.0)
    solution = SimpleNamespace(
        estimate_time=time.time(),
        has_pointing=lambda: True,
        pointing=SimpleNamespace(aligned=SimpleNamespace(estimate=estimate)),
    )
    shared = SimpleNamespace(
        ui_state=lambda: ui,
        solution=lambda: solution,
        solve_state=lambda: True,
        location=lambda: None,
        datetime=lambda: None,
    )
    screen = chart_module.UIChart(
        request.param(), None, shared, {}, config, None, add_to_stack=MagicMock()
    )
    screen.screen_update = lambda: screen.screen
    screen.test_settings = settings
    screen.active()
    return screen


def test_chart_constructs_draws_center_and_opens_ranked_details(chart):
    chart.update()
    state = chart.serialize_ui_state()
    assert state["center_object"]["object_id"] == 1
    assert chart._chart_backdrop is not None
    chart.key_right()
    pushed = chart.add_to_stack.call_args.args[0]
    assert pushed["chart_starfield"] is chart.starfield
    assert pushed["object"].object_id == 1
    assert [obj.object_id for obj in pushed["object_list"]] == [1, 2]


def test_standalone_chart_long_right_still_opens_recent_object(chart):
    obj = marker(9)
    manager = MenuManager.__new__(MenuManager)
    manager.stack = [chart]
    manager.ui_state = SimpleNamespace(recent_list=lambda: [obj])
    manager.add_to_stack = MagicMock()
    manager.key_long_right()
    assert manager.add_to_stack.call_args.args[0]["object"] is obj


def test_target_remains_visible_when_dso_markers_are_off(chart):
    chart.test_settings["chart_dso"] = 0
    chart.ui_state.target_obj = marker(9)
    chart.update()
    assert chart.starfield.calls == [[(0.0, 0.0, "target")]]
    assert chart.serialize_ui_state()["center_object"]["object_id"] == 9
    center = (chart.display_class.centerX, chart.display_class.centerY)
    assert chart.screen.getpixel(center)[0] == 255


def test_disabled_center_readout_clears_pick_and_right_is_inert(chart):
    chart.update()
    chart.test_settings["chart_center_object"] = "Off"
    chart.active()  # Settings return, same pointing timestamp.
    chart.update()
    assert chart.serialize_ui_state()["center_object"] is None
    chart.key_right()
    chart.add_to_stack.assert_not_called()


def test_return_from_details_redraws_new_target_without_new_solve(chart):
    chart.ui_state.objects = []
    chart.update()
    chart.ui_state.target_obj = marker(9)
    chart.active()
    chart.update()
    assert chart.starfield.frames == 2
    assert chart.starfield.calls[-1] == [(0.0, 0.0, "target")]
    assert chart.serialize_ui_state()["center_object"]["object_id"] == 9


def test_no_solve_clears_readout_and_right_is_inert(chart):
    chart.update()
    chart.shared_state.solve_state = lambda: False
    chart.shared_state.solution = lambda: None
    chart.update()
    assert chart.serialize_ui_state()["center_object"] is None
    assert chart._chart_backdrop is None
    chart.key_right()
    chart.add_to_stack.assert_not_called()


@pytest.mark.parametrize("radec", ("Off", "HH:MM", "Degr"))
def test_readout_draws_on_each_panel_without_covering_coordinate_row(chart, radec):
    chart.test_settings["chart_radec"] = radec
    chart.update()
    assert chart._center_scroller is not None
    strip_y = chart._center_readout_y()
    if radec != "Off":
        assert strip_y + chart.fonts.base.height < (
            chart.display_class.resY - chart.fonts.base.height - 3
        )
    frame_count = chart.starfield.frames
    chart.update()  # Readout continues without rebuilding the sky.
    assert chart.starfield.frames == frame_count


def test_center_object_setting_is_only_in_chart_settings():
    paths = []

    def walk(node, path):
        path = path + [node.get("label")]
        if node.get("config_option") == "chart_center_object":
            paths.append(path)
        for child in node.get("items", []):
            walk(child, path)

    walk(menu_structure.pifinder_menu, [])
    assert len(paths) == 1
    assert "chart_settings" in paths[0]


def test_chart_follows_start_in_main_menu():
    items = menu_structure.pifinder_menu["items"]
    assert items[1]["class"] is chart_module.UIChart
    assert all(item.get("label") != "finder" for item in items)


def test_square_restores_default_chart_field_of_view(chart):
    chart.key_plus()
    assert chart.fov == 5
    chart.key_square()
    assert chart.fov == 10.2
    chart.add_to_stack.assert_not_called()


@pytest.fixture
def imu_only(chart):
    chart.test_plate = chart.shared_state.solution()
    chart.test_settings.update(chart_dso=0, chart_center_object="Off")
    chart.shared_state.solution = lambda: PointingEstimate()
    chart.shared_state.solve_state = lambda: False
    chart.shared_state.location = lambda: SimpleNamespace(
        lat=37.5, lon=127.0, altitude=30.0, lock=True
    )
    chart.shared_state.datetime = lambda: datetime(2026, 10, 14, tzinfo=timezone.utc)
    chart.test_imu = ImuSample(quaternion.quaternion(1, 0, 0, 0), time.time(), status=3)
    chart.shared_state.imu = lambda: chart.test_imu
    chart.test_settings["skysafari_imu_fallback"] = False
    return chart


def test_chart_recovers_to_solve_and_keeps_plate_anchored_imu(imu_only):
    chart = imu_only
    chart.update()
    assert chart._chart_pointing_source == "imu"
    assert chart._chart_backdrop is not None
    plate = chart.test_plate
    plate.solve_source = SolveSource.CAMERA
    chart.shared_state.solution = lambda: plate
    chart.update()
    assert chart._chart_pointing_source == "solve"
    for source in (SolveSource.IMU, SolveSource.CAMERA_FAILED):
        plate.solve_source = source
        plate.pointing.aligned.estimate.RA = 124.0
        chart.update()
        assert chart._chart_pointing_source == "imu"
        assert chart._chart_center == (124.0, 0.0)


@pytest.mark.parametrize("failure", ("stale", "unhealthy", "uncalibrated", "location"))
def test_chart_clears_stale_imu_pointing(imu_only, failure):
    chart = imu_only
    chart.update()
    assert chart._chart_backdrop is not None
    if failure == "stale":
        chart.test_imu = replace(chart.test_imu, timestamp=time.time() - 60)
    elif failure == "unhealthy":
        chart.test_imu = replace(chart.test_imu, sensor_healthy=False)
    elif failure == "uncalibrated":
        chart.test_imu = replace(chart.test_imu, status=0)
    else:
        chart.shared_state.location = lambda: None
    chart.update()
    assert chart._chart_backdrop is None
    assert chart._chart_pointing_source is None


def test_horizontal_chart_uses_imu_epoch_without_gps(imu_only):
    chart = imu_only
    chart.shared_state.location = lambda: None
    chart.shared_state.datetime = lambda: None
    chart.test_settings.update(chart_coord_sys="horiz", board_mode="MFNavis_A0")
    chart.test_settings["locations.default"] = SimpleNamespace(
        latitude=37.5, longitude=127.0, height=30.0
    )
    chart.test_imu = replace(
        chart.test_imu,
        quat=quaternion.quaternion(0.0165, -0.8067, -0.5908, -0.0045).normalized(),
    )
    chart._imu_coordinates.imu_sample = MagicMock(
        wraps=chart._imu_coordinates.imu_sample
    )
    chart._draw_orientation_indicator = MagicMock()
    chart.update()
    epoch = chart._imu_coordinates.imu_sample.call_args.args[1]
    ra, dec = chart._chart_center
    angle = -chart_module.calc_utils.sf_utils.radec_to_pa(ra, dec, epoch)
    assert 45 < angle < 60
    chart._draw_orientation_indicator.assert_called_with(
        chart_module.ChartOrientation(angle, "Zenith", False)
    )
    assert chart.shared_state.datetime() is None
    assert chart.shared_state.location() is None


@pytest.mark.parametrize("trusted", [False, True])
def test_recovered_solve_does_not_reuse_imu_epoch(imu_only, monkeypatch, trusted):
    chart = imu_only
    chart.test_settings["chart_coord_sys"] = "horiz"
    chart.shared_state.datetime = lambda: None
    monkeypatch.setattr(chart_module.gps_time_sync, "clock_is_trusted", lambda: trusted)
    chart._draw_orientation_indicator = MagicMock()
    chart.update()
    chart.shared_state.solution = lambda: chart.test_plate
    chart.update()
    orientation = chart._draw_orientation_indicator.call_args.args[0]
    assert orientation.up_label == ("Zenith" if trusted else "NCP")
    assert orientation.is_fallback is not trusted


@pytest.mark.parametrize("rotation, expected_roll", [(90, 0), (180, 90), (270, 180)])
def test_camera_map_uses_chart_imu_pose_before_first_solve(
    imu_only, rotation, expected_roll
):
    chart = imu_only
    chart.test_settings.update(board_mode="MFNavis_A0")
    chart.shared_state.location = lambda: None
    chart.shared_state.datetime = lambda: None
    chart.shared_state.solve_image_rotation = lambda: rotation
    chart.test_settings["locations.default"] = SimpleNamespace(
        latitude=37.5, longitude=127.0, height=30.0
    )
    reference = chart._chart_solution().pointing.aligned.estimate
    pose = chart._camera_imu_pose()
    assert pose.RA == pytest.approx(reference.RA, abs=0.01)
    assert pose.Dec == pytest.approx(reference.Dec, abs=0.01)
    assert (pose.Roll - expected_roll + 180) % 360 - 180 == pytest.approx(0, abs=1e-6)
    assert not chart.shared_state.solution().has_pointing()
    chart.test_imu = replace(chart.test_imu, timestamp=time.time() - 60)
    assert chart._camera_imu_pose() is None


@pytest.fixture
def mount(chart, monkeypatch):
    chart.test_settings.update(mount_control=True, indi_goto_method="mfnavis")
    chart.command_queues = {"mountcontrol": Queue(), "goto_guide": Queue()}
    chart.message = MagicMock()
    status = {"state": "connected", "connection_established": True}
    monkeypatch.setattr(chart_module, "recent_status", lambda name: status)
    return chart.command_queues["goto_guide"]


@pytest.mark.parametrize("enabled,picked", [("On", True), ("Off", True), ("On", False)])
def test_imu_chart_goto_uses_displayed_target(
    imu_only, mount, enabled, picked, monkeypatch
):
    chart = imu_only
    obj = marker(11, 1.25)
    chart.test_settings["chart_center_object"] = enabled
    chart.ui_state.target_obj = obj if picked else None
    chart.update()
    assert chart._chart_pointing_source == "imu"
    assert not chart.shared_state.solution().has_pointing()
    chosen = obj if enabled == "On" and picked else None
    target = (obj.ra, obj.dec) if chosen else chart._chart_center
    assert chart._chart_center != (obj.ra, obj.dec)
    freq = MagicMock(return_value=None)
    monkeypatch.setattr(
        "PiFinder.track_freq_policy.track_freq_command_for_target", freq
    )
    chart.key_goto()
    assert mount.get_nowait() == {
        "type": "goto_target",
        "ra": target[0],
        "dec": target[1],
    }
    freq.assert_called_once_with(chosen, chart.shared_state)
    assert mount.empty()


def test_chart_numeric_goto_stop_and_menu_guard(chart, mount):
    chart.ui_state.objects[0].ra = 1.0
    chart.update()
    manager = MenuManager.__new__(MenuManager)
    manager.stack = [chart]
    manager.help_images = None
    manager.marking_menu_stack = [object()]
    manager.key_number_press(5)
    manager.key_number(5)
    assert mount.empty()
    manager.marking_menu_stack.clear()
    manager.key_number_press(5)
    manager.key_number_release(5)
    assert mount.get_nowait() == dict(type="goto_target", ra=1.0, dec=0.0)
    assert mount.empty()
    manager.key_number(0)
    for q in (mount, chart.command_queues["mountcontrol"]):
        assert q.get_nowait() == dict(type="stop_movement", stop_tracking=True)
        assert q.empty()


def test_chart_stale_solution_uses_live_imu_then_blocks_lost_sensor(imu_only, mount):
    chart = imu_only
    chart.test_plate.estimate_time = time.time() - 30
    chart.shared_state.solution = lambda: chart.test_plate
    chart.update()
    assert chart._chart_pointing_source == "imu"
    chart.key_goto()
    assert mount.get_nowait()["ra"] == chart._chart_center[0]
    chart.test_imu = replace(chart.test_imu, sensor_healthy=False)
    chart.key_goto()
    chart.update()
    assert chart.goto_target() is None
    chart.key_goto()
    assert mount.empty()


def test_chart_goto_rejects_stale_or_invalid_target(chart, mount):
    chart.update()
    chart._center_tracker.center_object.dec = 91
    chart.key_goto()
    chart.test_settings["chart_center_object"] = "Off"
    chart.solution.estimate_time -= 30
    chart.key_number(5)
    assert mount.empty()
    chart.solution.imu_observed_time = time.time()
    chart.key_number(5)
    assert mount.get_nowait() == dict(type="goto_target", ra=0, dec=0)


def test_chart_number_five_respects_connection_and_session(chart, mount, monkeypatch):
    chart.update()
    chart.test_settings["session.indi_goto_method"] = "off"
    chart.key_number(5)
    chart.test_settings.update(
        mount_control=False, **{"session.indi_goto_method": "mfnavis"}
    )
    chart.key_number(5)
    chart.test_settings.update(mount_control=True)
    monkeypatch.setattr(chart_module, "recent_status", lambda name: {})
    chart.key_number(5)
    assert mount.empty()


def test_camera_scale_is_the_chart_home_and_preserves_manual_zoom(chart):
    state = chart.shared_state
    state.camera_type = lambda: "imx678_color"
    state.camera_lens = lambda: "manual"
    state.camera_lens_focal_length_mm = lambda: 5.1017
    chart.active()
    assert chart.fov == pytest.approx(46.275, abs=0.01)
    assert chart.fov_list == sorted(set(chart.fov_list))
    chart.key_plus()
    assert chart.fov == 30
    # The first solve and a return from details must respect the user's zoom.
    state.solution().alignment_projection = {"frame": (2180, 2180, 2180), "FOV": 45.5}
    chart.update()
    chart.active()
    assert chart.fov == 30
    chart.key_square()
    assert chart.fov == 45.5
    chart.key_minus()
    assert chart.fov == 60


def test_default_chart_follows_first_plate_without_zoom_jitter(chart):
    solution = chart.shared_state.solution()
    solution.alignment_projection = {"frame": (512, 512, 512), "FOV": 20.1}
    chart.update()
    assert chart.fov == pytest.approx(20.1)
    assert len([f for f in chart.fov_list if abs(f - 20) < 0.3]) == 1
    solution.alignment_projection["FOV"] = 20.2
    chart.update()
    assert chart.fov == pytest.approx(20.1)
    chart.key_square()
    assert chart.fov == pytest.approx(20.2)
