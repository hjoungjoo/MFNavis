"""The selected gain mode survives reboots and variable Auto(Star) gains."""

from types import SimpleNamespace
import json
import queue

import pytest

from PiFinder import config
from PiFinder.camera_interface import CameraInterface
from PiFinder.ui import callbacks

pytestmark = pytest.mark.unit


class Camera(CameraInterface):
    profile = SimpleNamespace(analog_gain=30)
    gain = 20
    exposure_time = 432100
    _gain_mode = "manual"
    _auto_exposure_enabled = True

    def set_camera_config(self, exposure_time, gain):
        return exposure_time, gain

    def reset_framewise_auto_star(self, *, gain_locked=False):
        self.locked = gain_locked


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(config.utils, "data_dir", tmp_path)
    monkeypatch.setattr(config.utils, "runtime_dir", tmp_path)
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "camera_exp": "auto_star",
                "camera_gain": 20,
                "camera_lens_focal_length_mm": 5.1017,
            }
        )
    )
    return config.Config()


def test_gain_menu_profile_clears_saved_manual_lock_and_restarts(cfg):
    commands = queue.Queue()
    ui = SimpleNamespace(
        _menu_items=["Profile"],
        _current_item_index=0,
        get_item=lambda _: {"value": "profile"},
        command_queues={"camera": commands},
    )
    callbacks.set_gain(ui)
    command = commands.get_nowait()
    assert command == "set_gain:profile"
    camera = Camera()
    camera._select_gain(cfg, command.split(":")[1])
    assert cfg.get_stored_option("camera_gain") == "profile"
    assert cfg.get_option("camera_exp") == "auto_star"
    assert cfg.get_option("camera_lens_focal_length_mm") == 5.1017
    restarted = Camera()
    restarted._restore_saved_gain(config.Config())
    assert (restarted._gain_mode, restarted.gain, restarted.locked) == (
        "profile",
        30,
        False,
    )


def test_auto_gain_is_not_a_manual_lock_on_exp_save(cfg):
    camera = Camera()
    camera._select_gain(cfg, "profile")
    camera.gain = 8
    camera._save_exposure(cfg)
    saved = config.Config()
    assert saved.get_option("camera_gain") == "profile"
    assert saved.get_option("camera_exp") == 432100
    assert not camera._auto_exposure_enabled


def test_explicit_numeric_gain_is_temporary_until_saved_without_rounding(cfg):
    camera = Camera()
    camera._select_gain(cfg, "profile")
    camera._select_gain(cfg, "17.5")
    assert cfg.get_option("camera_gain") == "profile"
    assert camera.locked
    camera._save_exposure(cfg)
    restarted = Camera()
    restarted._restore_saved_gain(config.Config())
    assert (restarted._gain_mode, restarted.gain, restarted.locked) == (
        "manual",
        17.5,
        True,
    )


@pytest.mark.parametrize("failure", ["driver", "storage"])
def test_profile_failure_does_not_fake_an_unlock(cfg, monkeypatch, failure):
    camera = Camera()

    def fail(*args):
        raise OSError("unavailable")

    if failure == "driver":
        monkeypatch.setattr(camera, "set_camera_config", fail)
    else:
        monkeypatch.setattr(cfg, "set_option", fail)
    with pytest.raises(OSError):
        camera._select_gain(cfg, "profile")
    assert camera._gain_mode == "manual"
    assert camera.gain == 20
    assert config.Config().get_option("camera_gain") == 20


@pytest.mark.parametrize(
    "metadata,expected",
    [
        ({"gain_mode": "profile", "gain": 8.0}, "profile"),
        ({"gain_mode": "manual", "gain": 30.0}, 30),
        ({"gain": 30.0}, "profile"),
        ({}, 20),
    ],
)
def test_gain_checkmark_uses_mode_then_legacy_fallback(
    cfg, monkeypatch, metadata, expected
):
    monkeypatch.setattr(callbacks, "_get_profile_camera_gain", lambda _: 30.0)
    ui = SimpleNamespace(
        config_object=cfg,
        shared_state=SimpleNamespace(last_image_metadata=lambda: metadata),
    )
    assert callbacks.get_camera_gain_selection(ui) == [expected]
