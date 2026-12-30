from PiFinder.power import PowerPolicy, guide_mode


def test_simple_idle_and_blanking():
    policy = PowerPolicy(0)
    policy.evaluate(0, "1m", "5m")
    assert not policy.evaluate(59.99, "1m", "5m")["idle"]
    assert policy.evaluate(60, "1m", "5m")["idle"]
    assert policy.evaluate(300, "1m", "5m")["screen_off_remaining_s"] == 60
    assert policy.evaluate(359.99, "1m", "5m")["screen"] == "dim"
    assert policy.evaluate(360, "1m", "5m")["screen"] == "off"
    assert policy.evaluate(400, "1m", "5m")["screen"] == "off"
    policy.event("input", True, 401)
    assert policy.evaluate(401, "1m", "5m")["screen"] == "on"
    assert not policy.evaluate(1000, "Off", "5m")["idle"]


def test_gps_page_can_stop_camera_without_dimming_or_interrupting_observation():
    p = PowerPolicy(0)

    def gps(**kwargs):
        return p.evaluate(1, "Off", "Off", gps_lock_boost=True, **kwargs)

    assert gps()["idle"] and p.screen == "on"
    assert not p.evaluate(1, "Off", "Off")["idle"]
    for job in ("capture", "livecam", "tracking"):
        assert not gps(jobs=[job])["idle"]
    assert not gps(local=True)["idle"]
    assert not gps(moving=True)["idle"]
    for source, value in (
        ("guide", "tracking"),
        ("guide", "slew"),
        ("motion", "manual"),
    ):
        p.event(source, value, 1)
        assert not gps()["idle"]
        p.event(source, "", 1)
    assert gps()["idle"]
    p.event("connect", "client", 1)
    assert not gps()["idle"]
    p.event("disconnect", "client", 1)
    p.event("stream", "failed", 1)
    assert not gps()["idle"]


def test_gps_page_ignores_polls_and_keys_until_exit_even_after_sleep():
    p = PowerPolicy(0)
    p.event("remote", True, 1)
    assert not p.evaluate(1, "1m", "5m", gps_lock_boost=True)["idle"]
    assert p.evaluate(2, "1m", "5m", gps_page=True)["idle"]
    for source in ("remote", "input", "alert", "remote"):
        p.event(source, True, 3)
        assert p.idle
        assert p.evaluate(3, "1m", "5m", gps_page=True, moving=True)["idle"]
    assert p.epoch == 1
    assert p.evaluate(70, "1m", "5m", gps_page=True)["screen"] == "dim"
    assert p.evaluate(380, "1m", "5m", gps_page=True)["screen"] == "off"
    status = p.evaluate(381, "1m", "5m")
    assert not status["idle"] and status["screen"] == "on"
    assert p.evaluate(441, "1m", "5m")["idle"]


def test_gps_motion_wakes_dim_and_off_panel_but_not_camera():
    p = PowerPolicy(0)

    def gps(t):
        return p.evaluate(t, "1m", "5m", gps_page=True)

    gps(0)
    p.event("stream", "stopped", 1)
    assert gps(60)["screen"] == "dim"
    p.event("imu_motion", True, 61)
    assert gps(61)["screen"] == "on"
    assert gps(121)["screen"] == "dim"
    assert gps(421)["screen"] == "off"
    p.event("imu_motion", True, 422)
    assert p.idle
    status = gps(422)
    assert status["screen"] == "on" and status["camera"] == "stopped"
    assert status["idle"] and status["epoch"] == 1
    assert status["event"] == "imu_motion"
    assert not p.evaluate(423, "1m", "5m")["idle"]
    assert p.evaluate(484, "1m", "5m")["idle"]
    p.event("imu_motion", True, 485)
    assert p.evaluate(485, "1m", "5m")["idle"]


def test_gps_page_protects_active_observations():
    p = PowerPolicy(0)
    for job in ("capture", "livecam", "tracking"):
        assert not p.evaluate(1, "Off", "Off", jobs=[job], gps_page=True)["idle"]
    for source, value in (
        ("guide", "tracking"),
        ("motion", "manual"),
        ("connect", "lx200"),
    ):
        p.event(source, value, 1)
        assert not p.evaluate(1, "Off", "Off", gps_page=True)["idle"]
        p.event(
            "disconnect" if source == "connect" else source,
            value if source == "connect" else "",
            2,
        )
        assert p.evaluate(2, "Off", "Off", gps_page=True)["idle"]


def test_slew_arrival_tracking_recovery_stop():
    p = PowerPolicy(0)
    p.event("goto", True, 1)
    assert p.evaluate(150, "1m", "Off")["screen"] == "on"
    p.event("guide", "tracking", 151)
    assert p.evaluate(210, "1m", "Off")["screen"] == "on"
    assert p.evaluate(211, "1m", "Off")["screen"] == "dim"
    assert not p.evaluate(600, "1m", "Off", moving=True)["idle"]
    p.event("guide", "slew", 610)
    assert p.evaluate(610, "1m", "Off")["screen"] == "on"
    p.event("stop", True, 611)
    assert not p.evaluate(670, "1m", "Off")["idle"]
    assert p.evaluate(671, "1m", "Off")["idle"]


def test_stop_does_not_override_remote_clients_or_livecam():
    p = PowerPolicy(0)
    for client in ("a", "b"):
        p.event("connect", client, 1)
    p.event("stop", True, 4)
    p.event("disconnect", "a", 40)
    assert p.evaluate(200, "1m", "Off")["screen"] == "dim" and not p.idle
    p.event("disconnect", "b", 201)
    p.event("remote", True, 250)
    assert not p.evaluate(309, "1m", "Off")["idle"]
    assert not p.evaluate(310, "1m", "Off", jobs=["livecam"])["idle"]
    assert p.evaluate(311, "1m", "Off")["idle"]
    p.event("remote", True, 312)
    assert not p.idle and p.screen == "dim"


def test_manual_movement_and_filtered_imu():
    p = PowerPolicy(0)
    p.event("motion", "manual", 2)
    assert p.evaluate(160, "1m", "Off")["screen"] == "on"
    p.event("motion", "", 161)
    assert p.evaluate(221, "1m", "Off", moving=True)["idle"]
    assert not p.evaluate(221.2, "1m", "Off", moving=True)["idle"]


def test_guide_phases():
    assert guide_mode({"phase": "complete", "tracking_target_ra": 0}) == "tracking"
    assert guide_mode({"phase": "pifinder_pulse_align"}) == "slew"
    assert guide_mode({"phase": "arrived_waiting_solve"}) == "slew"
    assert (
        guide_mode(
            {
                "phase": "arrived_waiting_solve",
                "mount_status": {"available": True, "mount_motion_active": False},
            }
        )
        == "waiting"
    )
    assert guide_mode({"phase": "pifinder_goto_blocked"}) == ""


def test_wake_before_binding_and_keep_stop():
    from PiFinder.power import WakeKeys
    from PiFinder.keyboard_interface import KeyboardInterface as K

    keys = WakeKeys()
    event = {"key_id": "A0_F5", "pressed": True, "keycode": 0}
    assert keys.suppress(event, True)
    assert keys.suppress(event, False)
    assert keys.suppress(dict(event, pressed=False), False)
    assert keys.suppress(K.number_press_key(0), True)
    assert keys.suppress(K.number_release_key(0), False)
    assert not keys.suppress(K.number_press_key(0), True, zero_is_stop=True)
    assert not keys.suppress(K.number_release_key(0), False)
    assert not keys.suppress(K.number_release_key(2), True)
    assert not keys.down


def test_camera_fifty_cycles_do_not_restart_explicit_stop():
    import queue
    from unittest.mock import Mock
    from PiFinder.camera_interface import CameraInterface

    camera = CameraInterface()
    camera._camera_started = True
    camera.stop_camera = Mock(
        side_effect=lambda: setattr(camera, "_camera_started", False)
    )
    camera.start_camera = Mock(
        side_effect=lambda: setattr(camera, "_camera_started", True)
    )
    ss = Mock()
    ss.power_work.return_value = (True, 1)
    console = queue.Queue()
    for _ in range(50):
        camera._sync_idle_stream(True, ss, console)
        camera._sync_idle_stream(True, ss, console)
        assert not camera._camera_started
        camera._sync_idle_stream(False, ss, console)
        camera._sync_idle_stream(False, ss, console)
        assert camera._camera_started
    camera._camera_started = False
    camera._sync_idle_stream(True, ss, console)
    camera._sync_idle_stream(False, ss, console)
    assert camera.stop_camera.call_count == camera.start_camera.call_count == 50
    assert not camera._camera_started


def test_timeout_worker_never_stopped_or_overlapped():
    from unittest.mock import Mock
    from PiFinder.camera_interface import CameraInterface

    camera = CameraInterface()
    camera._camera_started = True
    camera._capture_thread = Mock()
    camera._capture_thread.is_alive.return_value = True
    camera.stop_camera = Mock()
    camera._sync_idle_stream(True, Mock(), Mock())
    camera.stop_camera.assert_not_called()


def test_gps_converter_waits_for_power_down_and_handles_early_exit(tmp_path):
    from unittest.mock import Mock
    from PiFinder.camera_pi import CameraPI, _converter_pm_status

    sensor = tmp_path / "27-001a"
    node = tmp_path / "base/axi/imx678@1a"
    node.mkdir(parents=True)
    (sensor / "power").mkdir(parents=True)
    (sensor / "of_node").symlink_to(node)
    camera_id = "/base/axi/imx678@1a"
    (node / "compatible").write_bytes(b"sony,imx678\0")
    assert _converter_pm_status(camera_id, tmp_path) is None
    (node / "compatible").write_bytes(b"mfnavis,imx678-cm5-converter\0")
    pm = _converter_pm_status(camera_id, tmp_path)
    assert pm == sensor / "power/runtime_status"
    cam = CameraPI.__new__(CameraPI)
    cam._converter_pm = pm
    cam.camera = Mock()
    cam._camera_started = True
    cam._native_ae_enabled = True
    ss, console = Mock(), Mock()
    ss.power_work.return_value = (True, 1)
    for state in ("suspended", "suspending", None):
        pm.write_text("active")
        cam._sync_idle_stream(True, ss, console)
        ss.power_event.assert_called_with("stream", "stopping")
        if state:
            pm.write_text(state)
        else:
            pm.unlink()
        cam._sync_idle_stream(True, ss, console)
        ss.power_event.assert_called_with(
            "stream",
            {None: "unverified", "suspended": "stopped", "suspending": "stopping"}[
                state
            ],
        )
        cam._sync_idle_stream(False, ss, console)
        assert cam._camera_started
    assert cam.camera.stop.call_count == cam.camera.start.call_count == 3
    console.put.assert_not_called()


def test_manager_generation_disallows_old_buffers_and_estimates(monkeypatch):
    from PiFinder.state import SharedStateObj
    from types import SimpleNamespace

    ss = SharedStateObj.__new__(SharedStateObj)
    ss._SharedStateObj__imu = None
    ss._SharedStateObj__smooth_tracking = SimpleNamespace(request=None)
    ss._SharedStateObj__camera_align = False
    ss._SharedStateObj__solver_raw = None
    ss._SharedStateObj__livecam_settings = {}
    ss.set_lens_measurement_status({})
    ss.set_distortion_calibration_status({})
    ss.enable_power_policy()
    ss._power.last_input -= 61
    assert ss.power_tick("1m", "Off", False, False)["idle"]
    ss.power_event("connect", "client")
    assert not ss.power_tick("1m", "Off", False, False)["idle"]
    assert ss.power_work() == (False, 1)
    assert ss.power_state() == 0
    ss.set_solver_frame({"metadata": {"power_epoch": 0}})
    assert ss.solver_frame_reference() is None
    ss.set_observed_solution(SimpleNamespace(has_pointing=lambda: True), 0)
    assert not ss.solve_state()
    ss.set_solver_frame({"metadata": {"power_epoch": 1}})
    assert ss.solver_frame_reference()["metadata"]["power_epoch"] == 1
    ss.set_observed_solution(SimpleNamespace(has_pointing=lambda: True), 1)
    assert ss.solve_state()


def test_a0_factory_and_saved_options():
    import json
    from pathlib import Path
    from PiFinder.fram_config import _a0_settings

    defaults = json.loads(
        (Path(__file__).resolve().parents[2] / "default_config.json").read_text()
    )
    assert defaults["screen_off_timeout"] == "Off"
    assert _a0_settings(defaults, {})["screen_off_timeout"] == "5m"
    for value in ("Off", "30s", "10m"):
        assert (
            _a0_settings(defaults, {"screen_off_timeout": value})["screen_off_timeout"]
            == value
        )
    assert defaults["sleep_timeout"] == "30s"
    assert _a0_settings(defaults, {})["sleep_timeout"] == "1m"
    assert _a0_settings(defaults, {"sleep_timeout": "Off"})["sleep_timeout"] == "Off"


def test_legacy_display_does_not_throttle_active_a0(monkeypatch):
    from unittest.mock import Mock
    from PiFinder import state_utils

    shared = Mock()
    shared.power_work.return_value = (False, 2)
    shared.power_state.return_value = 0
    sleep = Mock()
    monkeypatch.setattr(state_utils.time, "sleep", sleep)
    monkeypatch.setattr(state_utils, "_last_wake", None)
    assert state_utils.observation_cycle(shared) == (False, 2)
    sleep.assert_not_called()
    shared.power_work.return_value = None
    assert state_utils.observation_cycle(shared) == (False, None)
    sleep.assert_called_once_with(0.5)


def test_remote_and_goto_restore_panel_without_restarting_tracking(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from PiFinder import main

    state = Mock()
    display = Mock()
    leds = Mock()
    monkeypatch.setattr(main, "display_device", display, raising=False)
    monkeypatch.setattr(main, "keypad_led", leds)
    monkeypatch.setattr(main.utils, "runtime_dir", tmp_path)
    cfg = SimpleNamespace(
        get_option={
            "sleep_timeout": "1m",
            "screen_off_timeout": "5m",
            "display_brightness": 255,
            "keypad_brightness": "0",
        }.get
    )
    menu = SimpleNamespace(
        stack=[object()], error_dialog=None, invalidate_output=Mock()
    )
    policy = PowerPolicy(0)
    now = 0
    state.power_tick.side_effect = (
        lambda sleep, blank, local, capture, **kw: policy.evaluate(
            now, sleep, blank, local=local, **kw
        )
    )
    manager = main.BoardPowerManager(cfg, state, display)
    manager.update(menu)
    menu.stack.append(SimpleNamespace(gps_lock_boost=True))
    manager.update(menu)
    assert menu.output_idle and manager.screen == "on"
    menu.error_dialog = object()
    manager.update(menu)
    assert menu.output_idle
    menu.error_dialog = None
    menu.stack.pop()
    manager.update(menu)
    assert not menu.output_idle
    now = 60
    manager.update(menu)
    display.set_brightness.assert_called_with(63)
    now = 359.99
    manager.update(menu)
    display.device.hide.assert_not_called()
    now = 360
    manager.update(menu)
    manager.update(menu)
    display.device.hide.assert_called_once()
    leds.set_brightness.assert_called_with(63 * 0.05)
    leds.set_power_mode.assert_called_with("off")
    policy.event("connect", "lx200", now)
    manager.update(menu)
    assert manager.screen == "off" and not menu.output_idle
    leds.set_brightness.assert_called_with(63 * 0.05)
    policy.event("goto", True, now)
    manager.update(menu)
    now += 125
    manager.update(menu)
    display.set_brightness.assert_called_with(255)
    leds.set_brightness.assert_called_with(12.75)
    policy.event("guide", "tracking", now)
    now += 60
    manager.update(menu)
    display.set_brightness.assert_called_with(63)
    assert not menu.output_idle
    assert (tmp_path / "power_status.json").is_file()


def test_adaptive_menu_output_does_not_delay_keepalive(monkeypatch):
    from unittest.mock import Mock
    from PiFinder.ui import menu_manager

    manager = menu_manager.MenuManager.__new__(menu_manager.MenuManager)
    manager.adaptive_output = True
    manager.error_dialog = manager.help_images = None
    manager.marking_menu_stack = []
    manager._stack_anim_counter = 0
    page = Mock(image_output=False)
    manager.stack = [page]
    manager.update_screen = Mock()
    for tick in range(30):
        monkeypatch.setattr(menu_manager.time, "monotonic", lambda: tick / 30)
        manager.update()
    assert 9 <= manager.update_screen.call_count <= 10
    assert page._guide_send_motion_keepalive.call_count >= 30
    page.image_output = True
    manager.invalidate_output()
    manager.update_screen.reset_mock()
    for tick in range(30):
        manager.update()
    assert manager.update_screen.call_count == 30


def test_focus_exposure_yields_to_observation():
    from unittest.mock import Mock
    from PiFinder.ui.preview import UIPreview

    page = UIPreview.__new__(UIPreview)
    page._exposure_hold_active = True
    page._focus_hold_token = "test"
    page.shared_state = Mock()
    page.command_queues = {"camera": Mock()}
    page.set_observation_priority(True)
    page.set_observation_priority(True)
    page.shared_state.set_focus_active.assert_called_once_with(False)
    page.command_queues["camera"].put.assert_called_once_with("focus_end:test")


def test_tracking_correction_toggles_do_not_relight_panel():
    p = PowerPolicy(0)
    p.event("guide", "tracking", 0)
    p.event("motion", "tracking", 70)
    p.event("motion", "", 71)
    assert p.evaluate(72, "1m", "Off")["screen"] == "dim"
    assert not p.idle
    p.event("alert", True, 73)
    assert p.evaluate(74, "1m", "Off")["screen"] == "on"


def test_camera_failure_reports_once_until_recovered():
    p = PowerPolicy(0)
    p.event("stream", "failed", 80)
    p.event("stream", "starting", 85)
    p.event("stream", "failed", 86)
    assert p.last_input == 80
    assert p.snapshot(86)["camera"] == "failed"
    assert p.failure == "camera"
    p.event("stream", "running", 90)
    assert not p.failure


def test_remote_silent_timeout_keeps_client_until_disconnect(monkeypatch):
    import socket
    import select
    from unittest.mock import Mock, call
    from PiFinder import pos_server

    client, state, listener = Mock(), Mock(), Mock()
    state.power_status.return_value = {"screen": "dim"}
    client.recv.side_effect = [socket.timeout(), socket.timeout(), b""]
    monkeypatch.setattr(select, "select", lambda *args: ([], [], []))
    pos_server.handle_client(client, state, listener=listener)
    assert client.recv.call_count == 3
    assert state.power_event.call_args_list == [
        call("connect", "lx200"),
        call("disconnect", "lx200"),
    ]
    client.close.assert_called_once()


def test_stop_key_is_screen_specific():
    from PiFinder.ui.indi import UIIndiGuide
    from PiFinder.ui.text_menu import UITextMenu
    from PiFinder.ui.object_details import UIObjectDetails

    assert UITextMenu.zero_is_stop
    assert UIObjectDetails.zero_is_stop
    # INDI Guide uses zero to toggle correction, which requires a second press.
    assert not getattr(UIIndiGuide, "zero_is_stop", False)


def test_two_stages_are_independent_and_restart_on_input():
    p = PowerPolicy(0)
    # A delayed display tick must still show the full dim interval.
    assert p.evaluate(80, "2m", "30s")["screen"] == "on"
    assert p.evaluate(140, "2m", "30s")["screen"] == "dim"
    assert p.evaluate(169.99, "2m", "30s")["screen"] == "dim"
    assert p.evaluate(170, "2m", "30s")["screen"] == "off"
    p.event("input", True, 171)
    assert p.evaluate(171, "2m", "30s")["screen_off_remaining_s"] is None
    assert p.evaluate(291, "2m", "30s")["screen_off_remaining_s"] == 30
    p.event("alert", True, 320)
    assert p.evaluate(320, "2m", "30s")["screen"] == "on"
    assert p.evaluate(440, "2m", "30s")["screen"] == "dim"
    assert p.evaluate(470, "2m", "30s")["screen"] == "off"
    assert p.evaluate(471, "2m", "Off")["screen"] == "on"
    assert p.evaluate(999, "2m", "Off")["screen"] == "dim"
    assert p.evaluate(1000, "Off", "5m")["screen"] == "on"
    assert p.evaluate(5000, "Off", "5m")["screen"] == "on"


def test_automatic_blanking_never_suspends_observation_or_slew():
    p = PowerPolicy(0)
    p.event("goto", True, 10)
    assert p.evaluate(700, "1m", "5m")["screen"] == "on"
    p.event("guide", "tracking", 701)
    assert p.evaluate(761, "1m", "5m")["screen"] == "dim"
    p.event("remote", True, 990)
    p.event("connect", "lx200", 1000)
    assert p.evaluate(1061, "1m", "5m")["screen"] == "off"
    assert not p.idle and p.epoch == 0
    p.event("disconnect", "lx200", 1100)
    assert p.evaluate(1200, "1m", "5m")["screen"] == "off"
    assert not p.idle
    p.event("guide", "slew", 1201)
    assert p.evaluate(1201, "1m", "5m")["screen"] == "on"
    assert not p.idle


def test_screen_off_menu_selects_and_saves_delay(monkeypatch):
    from unittest.mock import Mock
    from PiFinder.ui.text_menu import UITextMenu
    from PiFinder.ui.base import UIModule

    cfg = Mock()
    cfg.get_option.side_effect = {
        "board_mode": "MFNavis_A0",
        "screen_off_timeout": "5m",
    }.get

    def init(menu, definition):
        menu.config_object = cfg
        menu.item_definition = definition

    monkeypatch.setattr(UIModule, "__init__", init)
    prefs = {
        "items": [{"config_option": "sleep_timeout", "name": "Sleep Time"}],
        "select": "single",
    }
    entry = UITextMenu(prefs).item_definition["items"][-1]
    assert entry["config_option"] == "screen_off_timeout"
    sub = UITextMenu(entry)
    assert sub._menu_items[sub._current_item_index] == "5m"
    sub._current_item_index = sub._menu_items.index("10m")
    sub.key_right()
    cfg.set_option.assert_called_once_with("screen_off_timeout", "10m")
    cfg.get_option.side_effect = {"board_mode": "legacy"}.get
    assert len(UITextMenu(prefs)._menu_items) == 1


def test_each_timer_combination_uses_the_full_dim_interval():
    from PiFinder.power import BLANK, SLEEP

    for sleep, delay in SLEEP.items():
        for blank, duration in BLANK.items():
            p = PowerPolicy(0)
            assert p.evaluate(0, sleep, blank)["screen"] == "on"
            if not delay:
                assert p.evaluate(86400, sleep, blank)["screen"] == "on"
                continue
            assert p.evaluate(delay - 0.001, sleep, blank)["screen"] == "on"
            assert p.evaluate(delay, sleep, blank)["screen"] == "dim"
            if not duration:
                assert p.evaluate(86400, sleep, blank)["screen"] == "dim"
                continue
            deadline = delay + duration
            assert p.evaluate(deadline - 0.001, sleep, blank)["screen"] == "dim"
            assert p.evaluate(deadline, sleep, blank)["screen"] == "off"


def test_startup_gps_quiet_period_ends_on_input_or_timeout(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from PiFinder import main

    state = Mock()
    state.power_tick.return_value = None
    menu = SimpleNamespace(stack=[object()], error_dialog=None)
    clock = Mock(return_value=10.0)
    monkeypatch.setattr(main.time, "monotonic", clock)
    monkeypatch.setattr(
        "PiFinder.solver_capture.capture_status", lambda: {"requested_active": False}
    )

    def quiet(manager):
        manager.update(menu)
        return state.power_tick.call_args.kwargs["gps_lock_boost"]

    assert not quiet(main.BoardPowerManager(Mock(), state, Mock()))
    manager = main.BoardPowerManager(Mock(), state, Mock(), acquiring_gps=True)
    assert quiet(manager)
    manager.register_activity()
    assert not quiet(manager)
    manager = main.BoardPowerManager(Mock(), state, Mock(), acquiring_gps=True)
    clock.return_value = 70.0
    assert not quiet(manager)
