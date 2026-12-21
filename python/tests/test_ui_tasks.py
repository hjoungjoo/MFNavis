"""Exercise the actual popup compositor and main-loop save jobs without hardware."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

import PiFinder.i18n  # noqa: F401
from PiFinder import ui_tasks
from PiFinder.displays import DisplayHeadless176
from PiFinder.state import UIState
from PiFinder.ui import callbacks
from PiFinder.ui.menu_manager import MenuManager
from PiFinder.ui.text_menu import UITextMenu

pytestmark = pytest.mark.unit


@pytest.fixture
def menu():
    manager = MenuManager.__new__(MenuManager)
    manager.stack = []
    manager.shared_state = Mock()
    manager.ui_state = UIState()
    manager.shared_state.ui_state.return_value = manager.ui_state
    manager.shared_state.imu.return_value = None
    manager.shared_state.solve_state.return_value = None
    manager.display_class = DisplayHeadless176()
    manager.error_dialog = manager.help_images = None
    manager.camera_image = manager.catalogs = None
    manager.command_queues = {}
    manager.config_object = Mock()
    manager.config_object.get_option.side_effect = lambda key, default=None: default
    manager.marking_menu_stack = []
    manager._stack_anim_counter = 0
    manager.adaptive_output = True
    manager.add_to_stack(
        {
            "name": "Menu",
            "class": UITextMenu,
            "select": "menu",
            "items": [{"name": "First"}, {"name": "Second"}],
        }
    )
    page = manager.stack[-1]
    page._clock_untrusted = lambda: False
    page._indi_indicator_spec = lambda: ("M", "ok")
    manager.update()
    return manager


def test_popup_composites_over_live_pixels_and_expires(menu):
    page = menu.stack[-1]
    base = page.screen.copy()
    page.message("OLED 100/255", 1.5)
    assert page.screen.tobytes() == base.tobytes()
    screen = menu.shared_state.set_screen
    first = screen.call_args.args[0]
    assert first.tobytes() != base.tobytes()
    base.putpixel((1, 1), (255, 0, 0))
    menu.update_screen(base)
    second = screen.call_args.args[0]
    assert second.getpixel((1, 1)) == (255, 0, 0)
    assert second.getpixel((88, 88)) == first.getpixel((88, 88))
    menu.message("OLED 120/255", 1.5)
    assert screen.call_args.args[0].tobytes() != first.tobytes()
    menu._overlay_until = 0
    menu.update()
    assert not menu.overlay_active
    assert screen.call_args.args[0].tobytes() == page.screen.tobytes()


def test_menu_input_shows_new_selection_without_waiting(menu):
    menu.message("Speed", 5)
    menu.dismiss_overlay()
    menu.key_down()
    menu.update()
    page = menu.stack[-1]
    assert page._current_item_index == 1
    assert (
        menu.shared_state.set_screen.call_args.args[0].tobytes()
        == page.screen.tobytes()
    )
    assert menu.ui_state.message_timeout() == 0


def test_exposure_is_persisted_by_one_owner(menu):
    page = menu.stack[-1]
    page.command_queues["camera"] = camera = Mock()
    page.config_object.get_option.side_effect = None
    page.config_object.get_option.return_value = "auto_star"
    for deferred, prefix in [(True, "set_exp_ui"), (False, "set_exp")]:
        page.config_object.deferred_saves = deferred
        callbacks.set_exposure(page)
        camera.put.assert_called_with(f"{prefix}:auto_star")


@pytest.mark.parametrize("debug", [False, True])
def test_snapshot_countdown_does_not_block_navigation(
    menu, tmp_path, monkeypatch, debug
):
    now = 1.0
    monkeypatch.setattr(ui_tasks, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(ui_tasks.utils, "debug_dump_dir", tmp_path)
    image = Image.new("RGB", (32, 32))
    state = menu.shared_state
    state.datetime.return_value = datetime(2026, 12, 22, tzinfo=timezone.utc)
    with ThreadPoolExecutor(max_workers=1) as pool:
        jobs = ui_tasks.SnapshotJobs(pool)
        jobs.request(menu, debug=debug)
        menu.key_down()
        assert menu.stack[-1]._current_item_index == 1
        now += 1.9
        jobs.poll(menu, image, state, menu.ui_state)
        assert jobs.future is None
        now += 0.2
        image.putpixel((1, 1), (201, 0, 0))
        jobs.poll(menu, image, state, menu.ui_state)
        image.putpixel((1, 1), (1, 0, 0))
        jobs.future.result(timeout=4)
        jobs.poll(menu, image, state, menu.ui_state)
        assert jobs.future is None
    with Image.open(next(tmp_path.glob("*_raw.png"))) as raw:
        assert raw.getpixel((1, 1)) == (201, 0, 0)
    assert len(list(tmp_path.iterdir())) == (7 if debug else 2)


def test_screenshot_keeps_requested_frame_and_reports_failure(menu, tmp_path):
    menu.ss_count = 0
    menu.ss_path = str(tmp_path)
    frame = Image.new("RGB", (16, 16), (80, 0, 0))
    menu.shared_state.screen.return_value = frame
    with ThreadPoolExecutor(max_workers=1) as pool:
        jobs = ui_tasks.SnapshotJobs(pool)
        jobs.request(menu, screen_only=True)
        frame.putpixel((0, 0), (10, 0, 0))
        jobs.future.result(timeout=3)
        jobs.poll(menu, None, None, None)
        with Image.open(next(tmp_path.glob("*.png"))) as saved:
            assert saved.getpixel((0, 0)) == (80, 0, 0)
        menu.ss_path = str(tmp_path / "missing")
        menu.message = Mock()
        jobs.request(menu, screen_only=True)
        with pytest.raises(OSError):
            jobs.future.result(timeout=3)
        jobs.poll(menu, None, None, None)
        menu.message.assert_called_with("Save failed", 2)
        assert jobs.future is None
