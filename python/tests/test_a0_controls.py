"""Exercise actual A0 events, UI routing and the PCB's one-based LED order."""

from multiprocessing import Value
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock
import time

import pytest

import PiFinder.i18n  # noqa: F401
from PiFinder import a0_controls, keyboard_mapping, pos_server
from PiFinder.board_config import A0_MODE
from PiFinder.keyboard_interface import KeyboardInterface as K
from PiFinder.keypad_a0 import A0Keypad, MODE, matrix_keys
from PiFinder.ui.align import UIAlign
from PiFinder.ui.align_daytime import UIAlignDaytime
from PiFinder.ui.chart import UIChart
from PiFinder.ui.dateentry import UIDateEntry
from PiFinder.ui.indi import UIIndiBacklash
from PiFinder.ui.locationentry import UILocationEntry
from PiFinder.ui.sqm_sweep import SweepState, UISQMSweep
from PiFinder.ui.textentry import UITextEntry
from PiFinder.ui.timeentry import UITimeEntry
from PiFinder.ui.indi import UIIndiGuide, UIIndiMultiPointAlign
from PiFinder.ui.object_details import UIObjectDetails
from PiFinder.ui.object_list import UIObjectList
from PiFinder.ui.radec_entry import UIRADecEntry
from PiFinder.ui.text_menu import UITextMenu

pytestmark = pytest.mark.unit


@pytest.fixture
def rig(monkeypatch):
    values = dict(board_mode=A0_MODE, mount_control=True, indi_goto_method="mfnavis")
    config = SimpleNamespace(get_option=values.get, set_option=values.__setitem__)
    queues = {k: Queue() for k in ("mountcontrol", "goto_guide")}
    menu = SimpleNamespace(
        stack=[],
        help_images=None,
        error_dialog=None,
        marking_menu_stack=[],
        message=Mock(),
        key_goto=Mock(),
    )
    mount = dict(state="connected", connection_established=True)
    guide = {}
    monkeypatch.setattr(
        a0_controls,
        "recent_status",
        lambda name: mount if name.startswith("mount") else guide,
    )
    controls = a0_controls.A0Controls(menu, config, queues, Queue())
    manager = keyboard_mapping.KeyboardMappingManager()
    manager.start(Queue(), queues["mountcontrol"], config)
    manager.attach_controls(controls)
    mode = Value("b", False)
    pad = A0Keypad(matrix_keys(), mode)
    now = 0.0

    def press(*indices):
        nonlocal now
        now += 0.2
        pad.update(set(indices), now)
        return [
            manager.handle_event(e, now) for e in pad.update(set(indices), now + 0.04)
        ]

    def tap(index):
        return press(index) + press()

    def screen(cls):
        page = cls.__new__(cls)
        if cls is UIChart:
            page._chart_center = None
        if cls is UIObjectDetails:
            page.object = SimpleNamespace(ra=42, dec=0)
        page.config_object = config
        page.command_queues = queues
        page.message = Mock()
        menu.stack = [page]
        return page

    screen(UITextMenu)
    return SimpleNamespace(
        controls=controls,
        sync=lambda: controls.sync_numeric_mode(mode),
        menu=menu,
        screen=screen,
        values=values,
        press=press,
        tap=tap,
        mount=mount,
        guide=guide,
        manager=manager,
        leds=lambda: controls.function_led_states(manager.bindings),
        commands=queues["mountcontrol"],
        goto=queues["goto_guide"],
    )


LEFT_STICK_DIRECTIONS = [(0, "east"), (5, "north"), (10, "south"), (20, "west")]


@pytest.mark.parametrize("index,direction", LEFT_STICK_DIRECTIONS)
def test_left_stick_is_independent_of_input_page_and_mode(rig, index, direction):
    rig.screen(UIObjectList)
    assert rig.tap(15) == [None, None]
    for _ in range(2):
        assert rig.tap(index) == [None, None]
        assert rig.commands.get_nowait()["direction"] == direction
        assert rig.commands.get_nowait() == {"type": "stop_movement"}
        rig.tap(MODE)
    rig.mount["connection_established"] = False
    rig.tap(index)
    assert rig.commands.empty()


@pytest.mark.parametrize("index,direction", LEFT_STICK_DIRECTIONS)
def test_left_jog_keeps_corrected_axis_until_release(rig, index, direction):
    rig.press(index)
    rig.manager.tick(0.7)
    rig.manager.tick(9)
    rig.press()
    for kind in ("manual_movement", "manual_movement_keepalive", "manual_movement"):
        assert rig.commands.get_nowait() == {
            "type": kind,
            "direction": direction,
            "lease_seconds": keyboard_mapping.MANUAL_MOTION_LEASE_SECONDS,
        }
    assert rig.commands.get_nowait() == {"type": "stop_movement"}
    rig.manager.tick(20)
    assert rig.commands.empty()


def test_day_align_numeric_marker_during_left_joystick_motion(rig):
    day = rig.screen(UIAlignDaytime)
    day.display_class = SimpleNamespace(resX=128, resY=128, centerX=64, centerY=64)
    day.update = Mock()
    day.started = True
    day._reset_zoom()
    assert rig.sync()
    for _ in range(3):
        press, release = rig.tap(13)
        assert release == K.number_release_key(5)
        day.key_number_press(K.number_from_press_keycode(press))
    assert day.fine_mode
    rig.press(5)
    assert rig.commands.get_nowait()["direction"] == "north"
    for index, digit in ((14, 6), (7, 1), (18, 8), (17, 7)):
        assert rig.press(5, index) == [K.number_press_key(digit)]
        day.key_number_press(digit)
        assert rig.press(5) == [K.number_release_key(digit)]
    assert day.selector == (63, 63)
    assert rig.commands.empty() and rig.goto.empty()
    rig.press()
    assert rig.commands.get_nowait() == {"type": "stop_movement"}
    assert rig.commands.empty()


@pytest.fixture
def indi_guide(rig, monkeypatch):
    from PiFinder.ui import indi

    monkeypatch.setattr(indi, "recent_status", lambda name: rig.mount)
    display = Mock(resolution=(128, 128))
    page = UIIndiGuide(
        display, Mock(), Mock(), rig.controls.queues, rig.controls.config, None
    )
    rig.menu.stack = [page]
    page.message = Mock()
    page.screen_update = Mock()
    page._draw_camera_background = Mock()
    page._draw_a0_hints = Mock()
    page.shared_state.last_image_metadata.return_value = {"exposure_end": 1}
    rig.mount.update(manual_slew_rate=5, slew_rate=9, guide_correction_enabled=True)
    assert not rig.sync()
    return page


def test_guide_x_only_stops_and_zero_toggles(rig, indi_guide):
    page = indi_guide
    assert rig.tap(6) == [None, K.RIGHT]
    page.key_right()
    assert rig.commands.empty() and rig.goto.empty()
    for correction in (True, False):
        rig.mount["guide_correction_enabled"] = correction
        assert rig.tap(3) == [None, None]
        assert (
            rig.commands.get_nowait()
            == rig.goto.get_nowait()
            == {
                "type": "stop_movement",
                "stop_tracking": True,
            }
        )
        assert rig.commands.empty() and rig.goto.empty()
    rig.tap(MODE)
    assert rig.sync()
    assert rig.tap(3) == [K.number_press_key(0), K.number_release_key(0)]
    page.key_number_press(0)
    page.key_number_release(0)
    assert rig.commands.get_nowait() == {
        "type": "toggle_guide_correction",
        "accuracy_arcmin": 1.0,
    }
    assert rig.commands.empty() and rig.goto.empty()


def test_guide_hints_follow_mode_mount_and_frame(rig, indi_guide):
    page = indi_guide
    page.update()
    page.update()
    assert page._draw_camera_background.call_count == 1
    top, middle, bottom = page._a0_hints()
    assert top[0].startswith("L ") and top[1] == "< > 8x"
    assert "Sync" in middle[0] and bottom[1].startswith("X ")
    assert not any(page._RIGHT_ARROW in t for row in (top, middle, bottom) for t in row)
    rig.tap(MODE)
    rig.sync()
    page.update()
    assert page._draw_camera_background.call_count == 2
    top, middle, bottom = page._a0_hints()
    assert "8/2/4/6" in top[0] and top[1] == "8x"
    assert middle[1].startswith("0 ") and bottom[1] == "M Fn"
    rig.mount["guide_correction_enabled"] = False
    page.update()
    assert page._a0_hints()[1][1] != middle[1]
    page.shared_state.last_image_metadata.return_value = {"exposure_end": 2}
    page.update()
    assert page._draw_camera_background.call_count == 4


def test_guide_speed_sync_and_exit_during_left_jog(rig, indi_guide):
    for index, command in [(18, "reduce_slew_rate"), (19, "increase_slew_rate")]:
        rig.tap(index)
        assert rig.commands.get_nowait() == {"type": command, "notify_ui": True}
    indi_guide._current_pointing_radec = lambda: (10, -12)
    indi_guide.key_square()
    assert rig.commands.get_nowait() == {"type": "sync", "ra": 10, "dec": -12}
    rig.press(5)
    assert rig.commands.get_nowait()["direction"] == "north"
    assert indi_guide.key_left()
    indi_guide.inactive()
    rig.screen(UITextMenu)
    rig.manager.tick(2)
    assert rig.commands.get_nowait() == {"type": "stop_movement"}
    rig.manager.tick(30)
    rig.press()
    assert rig.commands.empty()


def test_guide_offline_blocks_correction_sync_and_jog_but_allows_stop(rig, indi_guide):
    rig.mount.clear()
    indi_guide.key_number_press(0)
    indi_guide.key_number_press(8)
    indi_guide.key_number_release(8)
    indi_guide.key_square()
    assert rig.commands.empty()
    assert indi_guide._a0_hints()[0][1] == "< > --"
    assert indi_guide.message.call_count == 3
    rig.tap(3)
    assert rig.commands.get_nowait()["stop_tracking"] is True


@pytest.mark.parametrize("reason", ["remote", "error", "disconnect", "X"])
def test_guide_held_number_does_not_restart_after_stop(rig, indi_guide, reason):
    page = indi_guide
    rig.commands.stop_epoch = SimpleNamespace(value=0)
    page.key_number_press(8)
    assert rig.commands.get_nowait()["direction"] == "north"
    if reason == "remote":
        rig.commands.stop_epoch.value += 1
    elif reason == "error":
        page._guide_stop_motion_if_active()
    elif reason == "disconnect":
        rig.mount.clear()
    else:
        rig.tap(3)
    page._next_motion_restart_at = 0
    page.update()
    page.key_number_release(8)
    if reason != "remote":
        assert rig.commands.get_nowait()["type"] == "stop_movement"
    assert rig.commands.empty()
    assert page._active_motion_direction is None


def test_loss_during_jog_stops_keepalives_and_does_not_restart(rig):
    rig.press(20)
    rig.commands.get_nowait()
    rig.mount["state"] = "disconnected"
    rig.manager.tick(1)
    rig.mount["state"] = "connected"
    rig.manager.tick(20)
    rig.press()
    assert rig.commands.get_nowait() == {"type": "stop_movement"}
    assert rig.commands.empty()


@pytest.mark.parametrize(
    "cls",
    [
        UIAlignDaytime,
        UIObjectList,
        UITextEntry,
        UIRADecEntry,
        UILocationEntry,
        UIDateEntry,
        UITimeEntry,
        UIIndiBacklash,
    ],
)
def test_input_page_selects_numbers_once_and_restores_on_exit(rig, cls):
    assert not rig.sync()
    page = rig.screen(cls)
    assert rig.sync()
    for index, digit in [(17, 7), (13, 5), (14, 6), (9, 3), (3, 0)]:
        assert rig.tap(index) == [
            K.number_press_key(digit),
            K.number_release_key(digit),
        ]
    assert rig.goto.empty() and rig.commands.empty()
    rig.tap(MODE)
    rig.menu.marking_menu_stack.append(object())
    assert not rig.sync()
    rig.menu.marking_menu_stack.clear()
    assert not rig.sync()
    assert rig.tap(14) == [None, K.PLUS]
    rig.tap(MODE)
    assert rig.sync()
    rig.screen(UIObjectDetails)
    assert not rig.sync()
    rig.menu.stack = [page]
    assert rig.sync()


def test_adjacent_inputs_and_existing_manual_mode(rig):
    rig.tap(MODE)
    for cls in (UIChart, UIObjectDetails, UIIndiGuide, UIAlign, UITextMenu):
        rig.screen(cls)
        assert rig.sync()
    rig.screen(UITextEntry)
    assert rig.sync()
    rig.tap(MODE)
    assert not rig.sync()
    rig.screen(UIObjectList)
    assert rig.sync()
    rig.tap(MODE)
    assert not rig.sync()
    rig.screen(UIChart)
    assert rig.sync()


def test_auto_mode_preserves_held_keys_across_page_changes(rig):
    assert rig.press(14) == [None]
    rig.screen(UIAlignDaytime)
    assert rig.sync()
    assert rig.press() == [K.PLUS]
    assert rig.press(14) == [K.number_press_key(6)]
    rig.screen(UITextMenu)
    assert not rig.sync()
    assert rig.press() == [K.number_release_key(6)]


def test_only_numeric_stages_prefer_numbers(rig):
    page = rig.screen(UIIndiMultiPointAlign)
    page._stage = page._STAGE_POINTS
    assert rig.sync()
    rig.tap(MODE)
    page._stage = page._STAGE_MODE
    assert not rig.sync()
    rig.tap(MODE)
    page._stage = page._STAGE_ADJUST
    assert not rig.sync()
    page._stage = page._STAGE_POINTS
    assert rig.sync()
    page._stage = page._STAGE_STAR
    assert not rig.sync()
    page = rig.screen(UISQMSweep)
    page.state = SweepState.ASK_SQM
    assert rig.sync()
    page.state = SweepState.CONFIRM
    assert not rig.sync()


def test_corner_keys_only_block_mount_shortcuts(rig):
    rig.tap(MODE)
    for index, digit in [(17, 7), (19, 9), (7, 1), (9, 3)]:
        for cls in (UIObjectDetails, UITextMenu, UIIndiGuide):
            rig.screen(cls)
            assert rig.tap(index) == [None, None]
        for cls in (UIObjectList, UIRADecEntry):
            rig.screen(cls)
            assert rig.tap(index) == [
                K.number_press_key(digit),
                K.number_release_key(digit),
            ]
        page = rig.screen(UIIndiMultiPointAlign)
        page._stage = page._STAGE_POINTS
        assert rig.tap(index)[0] == K.number_press_key(digit)
        page._stage = page._STAGE_ADJUST
        assert rig.tap(index) == [None, None]
    rig.screen(UITextMenu)
    assert rig.manager.handle_event(
        keyboard_mapping.make_event(2, True, K.number_press_key(1))
    ) == K.number_press_key(1)
    for index, digit in [(18, 8), (12, 4), (13, 5), (14, 6), (8, 2), (3, 0)]:
        assert rig.tap(index)[0] == K.number_press_key(digit)


def test_method_switch_and_led_locations(rig):
    for expected in ["off", "indi_mount", "mfnavis"]:
        rig.tap(7)
        assert rig.values["session.indi_goto_method"] == expected
        assert rig.values["indi_goto_method"] == "mfnavis"
        assert rig.goto.get_nowait() == dict(
            type="set_goto_method", goto_method=expected
        )
    rig.tap(18)
    rig.tap(19)
    assert [rig.commands.get_nowait()["type"] for _ in range(2)] == [
        "reduce_slew_rate",
        "increase_slew_rate",
    ]
    assert rig.leds() == {
        1: "on",
        2: "on",
        3: "off",
        4: "dim",
        5: "dim",
        6: "off",
        7: "dim",
        8: "on",
        9: "on",
        10: "dim",
        11: "dim",
        12: "on",
        13: "on",
        16: "on",
    }


def test_alignment_and_goto_follow_target_and_connection(rig):
    page = rig.screen(UIObjectDetails)
    page.object = SimpleNamespace(ra=12.0, dec=0.0)
    rig.guide.update(phase="pifinder_goto", active_target_ra=3, active_target_dec=4)
    assert rig.leds()[7] == "blink" and rig.leds()[5] == "on"
    rig.values["mount_control"] = False
    rig.tap(17)
    assert rig.controls.align_queue.get_nowait()[1] == (12, 0)
    for i in [5, 7, 8, 12, 16]:
        assert rig.leds()[i] == "dim"
    assert rig.leds()[4] == "blink"
    rig.controls.alignment_result(1, "Coordinates matched.")
    assert rig.leds()[4] == "on"
    rig.values["mount_control"] = True
    rig.screen(UITextMenu)
    rig.tap(17)
    assert rig.controls.align_queue.get_nowait()[1] == (3, 4)
    rig.guide.update(
        phase="native_tracking", tracking_target_ra=33, tracking_target_dec=44
    )
    assert rig.controls.alignment_target() == (33, 44)
    assert rig.leds()[7] == "blink" and rig.leds()[5] == "on"
    rig.mount.update(state="usb_absent")
    assert all(rig.leds()[i] == "dim" for i in [5, 7, 8, 12])
    rig.mount.update(state="connected")
    rig.guide.clear()
    assert rig.leds()[7] == rig.leds()[5] == "dim"


def test_stop_cancels_held_jog_on_chart_even_without_connection(rig):
    rig.screen(UIChart)
    rig.press(0)
    rig.commands.get_nowait()
    rig.mount["connection_established"] = False
    assert rig.manager.is_stop(dict(type="physical_keyboard", key_id="A0_F0"))
    rig.press(0, 3)
    rig.manager.tick(25)
    rig.press()
    for q in (rig.commands, rig.goto):
        assert q.get_nowait() == dict(type="stop_movement", stop_tracking=True)
        assert q.empty()


def test_non_target_does_not_align_or_slew_and_capture_suppresses_stop(rig):
    rig.tap(17)
    assert rig.controls.align_queue.empty()
    rig.manager.start_capture()
    rig.tap(3)
    assert rig.manager.take_captured() == "A0_F0"
    assert rig.goto.empty() and rig.commands.empty()


@pytest.mark.parametrize("source", ["imu", "solve"])
def test_chart_goto_and_led_use_the_same_target_without_changing_align(
    rig, source, monkeypatch
):
    page = rig.screen(UIChart)
    rig.menu.key_goto.side_effect = page.key_goto
    monkeypatch.setattr("PiFinder.ui.chart.recent_status", lambda name: rig.mount)
    assert rig.leds()[7] == "dim"
    rig.tap(13)
    assert rig.goto.empty()
    page._chart_center = (12, 20)
    page._chart_imu_epoch = time.time() if source == "imu" else None
    page.solution = SimpleNamespace(estimate_time=time.time())
    page.shared_state = SimpleNamespace(
        imu=lambda: SimpleNamespace(is_usable=lambda: True)
    )
    page._center_tracker = SimpleNamespace(center_object=SimpleNamespace(ra=13, dec=21))
    assert rig.leds()[7] == "on"
    assert rig.controls.alignment_target() is None
    rig.tap(13)
    assert rig.goto.get_nowait() == dict(type="goto_target", ra=13, dec=21)
    rig.values["chart_center_object"] = "Off"
    rig.tap(13)
    assert rig.goto.get_nowait() == dict(type="goto_target", ra=12, dec=20)
    rig.values["session.indi_goto_method"] = "off"
    assert rig.leds()[7] == "dim"
    rig.tap(13)
    rig.mount["tracking_enabled"] = True
    assert rig.leds()[7] == "blink"
    rig.mount["connection_established"] = False
    rig.values["session.indi_goto_method"] = "mfnavis"
    assert rig.leds()[7] == "dim"
    rig.tap(13)
    assert rig.goto.empty() and rig.commands.empty()


@pytest.fixture
def keypad_pos(rig, monkeypatch):
    """Drive SW6 through the POS worker without touching any board services."""
    rig.screen(UIObjectDetails)
    rig.mount["updated"] = time.time()
    replies = Queue()
    for name, value in {
        "keypad_align_queue": rig.controls.align_queue,
        "ui_queue": replies,
        "mountcontrol_queue": rig.commands,
        "goto_guide_queue": rig.goto,
        "console_queue": None,
        "_get_config_option": rig.values.get,
        "_mount_control_status": lambda: rig.mount,
        "projection_context": lambda *_: (),
        "cached_target_pixel": Mock(return_value=(133, 244)),
    }.items():
        monkeypatch.setattr(pos_server, name, value, raising=False)
    shared = Mock()
    shared.begin_skysafari_alignment.return_value = "ram"
    shared.solution.return_value.has_pointing.return_value = True
    shared.solution.return_value.last_solve_success = time.time()
    shared.target_pixel.return_value = (133, 244)

    def run():
        assert rig.leds()[4] == "on"
        rig.tap(17)
        assert rig.leds()[4] == "blink"
        pos_server._poll_keypad_alignment(shared)
        kind, token, result = replies.get_nowait()
        assert kind == "keypad_align"
        rig.controls.alignment_result(token, result)
        assert rig.leds()[4] == "on"
        return result

    return shared, run


@pytest.mark.parametrize("method", ["off", "indi_mount", "mfnavis"])
@pytest.mark.parametrize("status", ["disabled", "usb_absent", "stale"])
def test_keypad_align_without_mount(rig, keypad_pos, method, status):
    shared, run = keypad_pos
    rig.values.update(
        mount_control=status != "disabled",
        indi_goto_method=method,
        smooth_tracking_target_integration_enabled=True,
    )
    if status == "usb_absent":
        rig.mount.update(state=status, connection_established=False)
    if status == "stale":
        rig.mount["updated"] -= 10
    # Last known motion or multi-point session must not hijack local alignment.
    rig.mount.update(mount_motion_active=True, multipoint_align={"active": True})
    assert run() == "Coordinates matched."
    shared.apply_skysafari_alignment.assert_called_once_with("ram", (133, 244))
    assert rig.commands.empty() and rig.goto.empty()


@pytest.mark.parametrize("imu_ok", [True, False])
def test_keypad_unsolved_offline_uses_only_imu(rig, keypad_pos, monkeypatch, imu_ok):
    shared, run = keypad_pos
    rig.mount.update(state="usb_absent", mount_connected=False)
    shared.solution.return_value.has_pointing.return_value = False
    imu = Mock(return_value=imu_ok)
    monkeypatch.setattr(pos_server, "_set_imu_alignment_from_target_if_no_solve", imu)
    assert run() == ("Coordinates matched." if imu_ok else "Alignment unavailable.")
    imu.assert_called_once_with(shared, 42, 0)
    assert rig.commands.empty() and rig.goto.empty()


@pytest.mark.parametrize("phase", ["stopped", "error", "limit_exceeded"])
def test_ended_guide_cannot_block_a_or_keep_led_blinking(rig, keypad_pos, phase):
    shared, run = keypad_pos
    rig.values.update(mount_control=False, skysafari_pifinder_align=False)
    rig.guide.update(phase=phase, alignment_pending=True, user_arrival_pending=True)
    assert run() == "Coordinates matched."
    shared.apply_skysafari_alignment.assert_called_once()
    rig.screen(UITextMenu)
    assert rig.leds()[4] == "dim"
    rig.tap(17)
    assert rig.controls.align_queue.empty()


@pytest.mark.parametrize("method", ["off", "indi_mount", "mfnavis"])
def test_keypad_connected_always_aligns_locally_before_followup(
    rig, keypad_pos, method
):
    shared, run = keypad_pos
    rig.values["session.indi_goto_method"] = method
    assert run() == "Coordinates matched."
    shared.apply_skysafari_alignment.assert_called_once_with("ram", (133, 244))
    if method == "mfnavis":
        assert rig.commands.get_nowait() == {
            "type": "toggle_guide_correction",
            "enabled": False,
        }
        assert rig.goto.get_nowait()["type"] == "set_tracking_target"
    if method != "off":
        assert rig.commands.get_nowait()["type"] == "sync"
    assert rig.commands.empty() and rig.goto.empty()


def test_keypad_sync_alone_cannot_report_success(rig, keypad_pos, monkeypatch):
    shared, run = keypad_pos
    rig.values["indi_goto_method"] = "indi_mount"
    shared.solution.return_value.has_pointing.return_value = False
    monkeypatch.setattr(
        pos_server, "_set_imu_alignment_from_target_if_no_solve", lambda *_: False
    )
    assert run() == "Alignment unavailable."
    assert rig.commands.empty() and rig.goto.empty()


def test_keypad_alignment_is_session_only_and_ignores_socket_target(monkeypatch):
    requests, replies = Queue(), Queue()
    monkeypatch.setattr(pos_server, "keypad_align_queue", requests)
    monkeypatch.setattr(pos_server, "ui_queue", replies, raising=False)
    monkeypatch.setattr(pos_server, "mountcontrol_queue", None)
    monkeypatch.setattr(pos_server, "last_target_coordinates", (222, 55))
    monkeypatch.setattr(pos_server, "_get_config_option", lambda name, default: default)
    monkeypatch.setattr(pos_server, "_multipoint_align_active", lambda: False)
    monkeypatch.setattr(pos_server, "_has_solved_pointing", lambda shared: True)
    align = Mock(return_value=True)
    monkeypatch.setattr(pos_server, "_align_pifinder_if_enabled", align)
    shared = Mock()
    shared.begin_skysafari_alignment.return_value = "ram"
    requests.put((10, (12, 4), "mfnavis", 0, time.monotonic() + 5))
    pos_server._poll_keypad_alignment(shared)
    align.assert_called_once_with(shared, 12, 4, "ram", {})
    assert replies.get_nowait() == ("keypad_align", 10, "Coordinates matched.")
    assert pos_server.last_target_coordinates == (222, 55)
    requests.put((11, (12, 4), "mfnavis", 1, time.monotonic() + 5))
    pos_server._poll_keypad_alignment(shared)
    assert replies.get_nowait()[2] == "Alignment cancelled."
    assert align.call_count == 1


@pytest.mark.parametrize("screen", ["dim", "off"])
def test_first_stop_reaches_both_workers_but_normal_actions_only_wake(rig, screen):
    from PiFinder import main

    manager = main.BoardPowerManager(None, Mock(), Mock())
    manager.screen = screen
    pad = A0Keypad(matrix_keys())
    for n, index in enumerate([7, 3]):
        pad.update({index}, n)
        (event,) = pad.update({index}, n + 0.04)
        main.route_keypad_input(event, rig.manager, manager, rig.menu)
        pad.update(set(), n + 0.1)
        (event,) = pad.update(set(), n + 0.14)
        main.route_keypad_input(event, rig.manager, manager, rig.menu)
    assert "session.indi_goto_method" not in rig.values
    assert (
        rig.goto.get_nowait()
        == rig.commands.get_nowait()
        == {"type": "stop_movement", "stop_tracking": True}
    )
    assert rig.goto.empty() and rig.commands.empty()


def test_remote_stop_does_not_restart_held_left_stick(rig):
    rig.commands.stop_epoch = SimpleNamespace(value=3)
    rig.press(20)
    rig.commands.get_nowait()
    rig.commands.stop_epoch.value = 4
    rig.manager.tick(20)
    rig.press()
    assert rig.commands.empty()


def test_inactive_mount_never_starts_left_jog_or_changes_speed(rig):
    rig.values["mount_control"] = False
    for index in [20, 18, 19]:
        rig.tap(index)
    rig.values["mount_control"] = True
    rig.mount["mount_connected"] = False
    for index in [20, 18, 19]:
        rig.tap(index)
    assert rig.commands.empty()


def test_capture_stops_held_left_stick_before_consuming_release(rig):
    rig.press(20)
    rig.manager.start_capture()
    rig.press()
    rig.manager.tick(25)
    assert rig.commands.get_nowait()["type"] == "manual_movement"
    assert rig.commands.get_nowait() == {"type": "stop_movement"}
    assert rig.commands.empty()


def test_speed_change_led_tracks_request_and_stops_at_limit(rig):
    rig.mount.update(manual_slew_rate=0)
    assert rig.leds()[8] == "dim"
    rig.mount.update(manual_slew_rate=1, manual_speed_apply_state="pending")
    assert rig.leds()[12] == "blink"
    rig.mount.update(manual_slew_rate=9, manual_speed_apply_state="applied")
    assert rig.leds()[12] == "dim" and rig.leds()[8] == "on"


def test_stop_and_jog_release_during_slow_settings_commit(rig, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from PiFinder import ui_tasks

    monkeypatch.setattr(ui_tasks.utils, "data_dir", tmp_path)
    cfg = ui_tasks.UIConfig()
    entered, resume = Event(), Event()
    saved = []

    def blocked_save(batch):
        entered.set()
        assert resume.wait(4)
        saved.append(batch.copy())

    monkeypatch.setattr(cfg, "_commit", blocked_save)
    with ThreadPoolExecutor(max_workers=1) as pool:
        cfg.enable_deferred_saves(pool)
        cfg.set_option("display_brightness", 70)
        cfg._due = 0
        cfg.poll_saves()
        try:
            assert entered.wait(2)
            cfg.set_option("display_brightness", 90)
            assert cfg.get_option("display_brightness") == 90
            assert cfg.poll_saves()
            rig.tap(5)
            assert rig.commands.get_nowait()["direction"] == "north"
            assert rig.commands.get_nowait() == {"type": "stop_movement"}
            rig.tap(3)
            for q in (rig.commands, rig.goto):
                assert q.get_nowait() == {
                    "type": "stop_movement",
                    "stop_tracking": True,
                }
            assert not cfg._save.done()
        finally:
            resume.set()
        cfg.flush_saves()
    assert saved == [{"display_brightness": 70}, {"display_brightness": 90}]
