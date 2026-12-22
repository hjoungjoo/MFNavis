#!/usr/bin/python
# -*- coding:utf-8 -*-
"""Tests for the shared config file's cross-process write behaviour.

config.json is written by several processes (main/UI, camera, web), each
holding its own long-lived ``Config`` instance. A write therefore has to merge
onto the current file instead of dumping a snapshot taken at process start --
otherwise saving one setting silently reverts every setting another process
changed in the meantime (the camera process saving ``camera_exp`` used to undo
the LiveCam settings the web UI had just written).
"""

import json
from pathlib import Path

import pytest

from PiFinder import config
from PiFinder.livecam_config import display_rotation_degrees
from PiFinder.mf_wide_calibration import CalibrationProfileStore
from PiFinder.solver_frame_map import stage5_rotation_deg
from PiFinder.sqm.camera_profiles import get_camera_profile


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    """Point Config at a throwaway data dir with an empty user config."""
    data_dir = tmp_path / "PiFinder_data"
    data_dir.mkdir()
    (data_dir / "config.json").write_text("{}")
    monkeypatch.setattr(config.utils, "data_dir", data_dir)
    return data_dir


def _on_disk(config_dir: Path) -> dict:
    return json.loads((config_dir / "config.json").read_text())


@pytest.mark.unit
@pytest.mark.parametrize(
    "stored,expected",
    [
        ({}, ("ublox", 9600)),
        ({"board_mode": "legacy"}, ("ublox", 9600)),
        ({"board_mode": "MFNavis_A0"}, ("ublox", 115200)),
        (
            {"board_mode": "MFNavis_A0", "gps_type": "gpsd", "gps_baud_rate": 9600},
            ("gpsd", 9600),
        ),
    ],
)
def test_gps_defaults_follow_carrier_and_allow_saved_overrides(
    config_dir, stored, expected
):
    (config_dir / "config.json").write_text(json.dumps(stored))
    cfg = config.Config()
    assert (cfg.get_option("gps_type"), cfg.get_option("gps_baud_rate")) == expected
    assert _on_disk(config_dir) == stored


@pytest.mark.unit
@pytest.mark.parametrize(
    "stored,expected_clockwise,expected_ccw",
    [
        ({}, None, 90),
        ({"board_mode": "legacy"}, None, 90),
        ({"board_mode": "MFNavis_A0"}, None, 90),
        ({"board_mode": "MFNavis_A0", "screen_direction": "left"}, None, 270),
        ({"board_mode": "MFNavis_A0", "camera_rotation": 90}, 90, 270),
        ({"board_mode": "MFNavis_A0", "camera_rotation": 0}, 0, 0),
        ({"board_mode": "MFNavis_A0", "camera_rotation": None}, None, 90),
    ],
)
def test_camera_rotation_follows_screen_direction_and_allows_saved_overrides(
    config_dir, stored, expected_clockwise, expected_ccw
):
    stored = {"screen_direction": "right", **stored}
    (config_dir / "config.json").write_text(json.dumps(stored))
    cfg = config.Config()
    camera_rotation = cfg.get_option("camera_rotation")
    assert camera_rotation == expected_clockwise
    assert (
        stage5_rotation_deg(cfg.get_option("screen_direction"), camera_rotation)
        == expected_ccw
    )
    assert display_rotation_degrees(cfg) == expected_ccw
    assert _on_disk(config_dir) == stored


@pytest.mark.unit
@pytest.mark.parametrize("config_exists", [False, True])
def test_new_install_uses_measured_imx462_color_optics(config_dir, config_exists):
    if not config_exists:
        (config_dir / "config.json").unlink()
    cfg = config.Config()
    assert cfg.get_option("camera_variant") == "color"
    assert cfg.get_option("camera_lens") == "manual"
    assert cfg.get_option("camera_lens_focal_length_mm") == 8.2409

    active = CalibrationProfileStore(cfg).load_active(
        "imx462_color", "manual", get_camera_profile("imx462_color")
    )
    assert active is not None
    assert active["id"] == "auto-imx462_color-manual-8.2409mm-1"
    assert active["verified_from_sky"] is True
    assert active["coefficients"] == {
        "k1": -0.12,
        "k2": 0.0,
        "k3": 0.0,
        "p1": 0.0,
        "p2": 0.0,
    }
    assert (config_dir / "config.json").exists() is config_exists
    if config_exists:
        assert _on_disk(config_dir) == {}


@pytest.mark.unit
def test_mfnavis_board_uses_measured_imx678_optics(config_dir):
    stored = {"board_mode": "MFNavis_A0"}
    (config_dir / "config.json").write_text(json.dumps(stored))
    cfg = config.Config()
    assert cfg.get_option("camera_variant") == "color"
    assert cfg.get_option("camera_lens") == "manual"
    assert cfg.get_option("camera_lens_focal_length_mm") == 5.1017
    assert cfg.get_option("board_defaults") is None
    store = CalibrationProfileStore(cfg)
    active = store.load_active(
        "imx678_color", "manual", get_camera_profile("imx678_color")
    )
    assert active["verified_from_sky"] is True
    assert active["id"] == "auto-imx678_color-manual-5.1017mm-1"
    assert active["coefficients"] == {
        "k1": -0.34560580899149906,
        "k2": 0.15047408603074738,
        "k3": 0.0,
        "p1": 0.0,
        "p2": 0.0,
    }
    assert (
        store.load_active("imx462_color", "manual", get_camera_profile("imx462_color"))
        is None
    )
    assert _on_disk(config_dir) == stored
    cfg.set_option("camera_lens_focal_length_mm", 5.1)
    assert (
        store.load_active("imx678_color", "manual", get_camera_profile("imx678_color"))
        is None
    )


@pytest.mark.unit
def test_a0_named_lens_without_manual_option_uses_its_own_scale(config_dir):
    (config_dir / "config.json").write_text(
        json.dumps({"board_mode": "MFNavis_A0", "camera_lens": "6mm"})
    )
    cfg = config.Config()
    assert cfg.get_option("camera_lens_focal_length_mm") is None


@pytest.mark.unit
@pytest.mark.parametrize("board", ["legacy", "MFNavis_A0"])
def test_saved_camera_optics_override_new_defaults(config_dir, board):
    saved = {
        "board_mode": board,
        "camera_variant": "mono",
        "camera_lens": "6mm",
        "camera_lens_focal_length_mm": None,
        "wide_solver_calibration_store_v1": {},
    }
    (config_dir / "config.json").write_text(json.dumps(saved))

    cfg = config.Config()
    assert cfg.get_option("camera_variant") == "mono"
    assert cfg.get_option("camera_lens") == "6mm"
    assert cfg.get_option("camera_lens_focal_length_mm") is None
    assert (
        CalibrationProfileStore(cfg).load_active(
            "imx462_color", "manual", get_camera_profile("imx462_color")
        )
        is None
    )
    assert _on_disk(config_dir) == saved


@pytest.mark.unit
def test_retired_tile_settings_removed_without_losing_lens_calibration(config_dir):
    calibration = {"profiles": {"imx462:6mm": {"coefficients": {"k1": -0.11}}}}
    retained = {
        "wide_solver_calibration_store_v1": calibration,
        "camera_exp": 123000,
        "target_pixel": [220, 240],
    }
    (config_dir / "config.json").write_text(
        json.dumps(
            {
                **retained,
                "wide_solver_enabled": True,
                "mf_wide_excluded_tiles_by_optics": {"imx462:6mm": ["C"]},
            }
        )
    )

    cfg = config.Config()
    assert _on_disk(config_dir) == {
        **retained,
        "source_version": config.get_source_version(),
    }
    assert cfg.get_option("wide_solver_enabled") is None
    assert cfg.get_option("mf_wide_excluded_tiles_by_optics") is None
    assert cfg.get_option("wide_solver_calibration_store_v1") == calibration
    # Loading again must not rewrite an already migrated configuration.
    stamp = (config_dir / "config.json").stat().st_mtime_ns
    config.Config()
    assert (config_dir / "config.json").stat().st_mtime_ns == stamp


@pytest.mark.unit
def test_set_option_persists(config_dir):
    cfg = config.Config()
    cfg.set_option("camera_exp", 400000)
    assert _on_disk(config_dir)["camera_exp"] == 400000
    assert cfg.get_option("camera_exp") == 400000


@pytest.mark.unit
def test_set_options_persists_batch_without_losing_other_changes(config_dir):
    stale = config.Config()
    config.Config().set_option("camera_exp", 123000)

    stale.set_options(
        {
            "onstep_connection_type": "usb",
            "onstep_serial_port": "/dev/serial/by-id/test",
            "onstep_serial_baud": 115200,
        }
    )

    saved = _on_disk(config_dir)
    assert saved["camera_exp"] == 123000
    assert saved["onstep_connection_type"] == "usb"
    assert saved["onstep_serial_port"] == "/dev/serial/by-id/test"
    assert saved["onstep_serial_baud"] == 115200


@pytest.mark.unit
def test_set_options_rejects_special_namespaces(config_dir):
    cfg = config.Config()
    with pytest.raises(ValueError, match="plain persistent options"):
        cfg.set_options({"session.test": True})


@pytest.mark.unit
def test_get_stored_option_does_not_use_default_config(config_dir):
    cfg = config.Config()
    assert cfg.get_option("camera_exp") == "auto_star"
    assert cfg.get_stored_option("camera_exp") is None


@pytest.mark.unit
def test_goto_method_defaults_to_mfnavis(config_dir):
    """New and legacy configs without the key use MFNavis GoTo."""
    cfg = config.Config()
    assert cfg.get_stored_option("indi_goto_method") is None
    assert cfg.get_option("indi_goto_method") == "mfnavis"


@pytest.mark.unit
def test_legacy_goto_method_reads_without_write_and_migrates_on_save(config_dir):
    saved = {"indi_goto_method": "pifinder", "camera_exp": 123000}
    path = config_dir / "config.json"
    path.write_text(json.dumps(saved))
    stamp = path.stat().st_mtime_ns

    cfg = config.Config()
    assert cfg.get_option("indi_goto_method") == "mfnavis"
    assert _on_disk(config_dir) == saved
    assert path.stat().st_mtime_ns == stamp

    cfg.set_option("camera_exp", 200000)
    assert _on_disk(config_dir) == {
        "indi_goto_method": "mfnavis",
        "camera_exp": 200000,
        "source_version": config.get_source_version(),
    }


@pytest.mark.unit
@pytest.mark.parametrize("method", ["pifinder", "mfnavis", "off", "indi_mount"])
@pytest.mark.parametrize("batch", [False, True])
def test_goto_method_saves_canonical_value(config_dir, method, batch):
    cfg = config.Config()
    if batch:
        cfg.set_options({"indi_goto_method": method})
    else:
        cfg.set_option("indi_goto_method", method)
    expected = "mfnavis" if method == "pifinder" else method
    assert _on_disk(config_dir)["indi_goto_method"] == expected
    assert cfg.get_option("indi_goto_method") == expected


@pytest.mark.unit
def test_legacy_session_goto_method_is_canonical_and_not_persisted(config_dir):
    cfg = config.Config()
    cfg.set_option("session.indi_goto_method", "pifinder")
    assert cfg.get_option("session.indi_goto_method") == "mfnavis"
    assert _on_disk(config_dir) == {}
    cfg.set_option("session.indi_goto_method", None)
    assert cfg.get_option("session.indi_goto_method") is None


@pytest.mark.unit
def test_write_keeps_another_process_changes(config_dir):
    """The camera process saving an exposure must not revert LiveCam settings."""
    camera_cfg = config.Config()  # loaded at camera start

    web_cfg = config.Config()  # a later web request
    web_cfg.set_option("livecam_low_percentile", 33.0)

    camera_cfg.set_option("camera_exp", 200000)

    saved = _on_disk(config_dir)
    assert saved["camera_exp"] == 200000
    assert saved["livecam_low_percentile"] == 33.0


@pytest.mark.unit
def test_write_keeps_own_earlier_changes(config_dir):
    """Merging in the file's state must not drop what this process wrote."""
    cfg = config.Config()
    cfg.set_option("camera_exp", 100000)
    cfg.set_option("camera_gain", 4.0)

    saved = _on_disk(config_dir)
    assert saved["camera_exp"] == 100000
    assert saved["camera_gain"] == 4.0


@pytest.mark.unit
def test_reset_filters_keeps_another_process_changes(config_dir):
    seed = config.Config()
    seed.set_option("filter.magnitude", 12)
    seed.set_option("camera_exp", 50000)

    stale = config.Config()
    config.Config().set_option("livecam_high_percentile", 98.0)

    stale.reset_filters()

    saved = _on_disk(config_dir)
    assert "filter.magnitude" not in saved
    assert saved["camera_exp"] == 50000
    assert saved["livecam_high_percentile"] == 98.0


@pytest.mark.unit
def test_dump_is_atomic(config_dir):
    """A reader never sees a partial file, and no temp files are left behind."""
    cfg = config.Config()
    cfg.set_option("camera_exp", 25000)

    assert json.loads((config_dir / "config.json").read_text())
    leftovers = [p.name for p in config_dir.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


@pytest.mark.unit
def test_unreadable_file_does_not_wipe_settings(config_dir, caplog):
    """A corrupt config.json must not turn a single write into a full reset."""
    cfg = config.Config()
    cfg.set_option("camera_exp", 800000)
    (config_dir / "config.json").write_text("{ this is not json")

    cfg.set_option("camera_gain", 8.0)

    saved = _on_disk(config_dir)
    assert saved["camera_gain"] == 8.0
    assert saved["camera_exp"] == 800000


@pytest.mark.unit
def test_read_picks_up_another_process_write(config_dir, monkeypatch):
    """The UI must see an exposure the web/camera process just saved."""
    monkeypatch.setattr(config, "REFRESH_INTERVAL", 0)
    ui_cfg = config.Config()  # loaded when the main process started
    assert ui_cfg.get_option("camera_exp") == "auto_star"  # default_config value

    config.Config().set_option("camera_exp", 25000)
    assert ui_cfg.get_option("camera_exp") == 25000


@pytest.mark.unit
def test_legacy_auto_uses_star_exposure_without_rewriting_settings(config_dir):
    cfg = config.Config()
    cfg.set_option("camera_exp", "auto")
    assert cfg.get_option("camera_exp") == "auto_star"
    assert cfg.get_stored_option("camera_exp") == "auto"


@pytest.mark.unit
def test_read_is_not_rechecked_within_the_interval(config_dir, monkeypatch):
    """get_option() runs in draw loops, so it must not stat on every call."""
    monkeypatch.setattr(config, "REFRESH_INTERVAL", 3600)
    ui_cfg = config.Config()
    ui_cfg.get_option("camera_exp")

    config.Config().set_option("camera_exp", 25000)

    # Still the value from our last read: the file is only re-checked once
    # the interval has passed.
    assert ui_cfg.get_option("camera_exp") == "auto_star"


@pytest.mark.unit
def test_own_write_is_visible_immediately(config_dir, monkeypatch):
    """A process always sees its own write, whatever the recheck interval."""
    monkeypatch.setattr(config, "REFRESH_INTERVAL", 3600)
    cfg = config.Config()
    cfg.set_option("camera_exp", 50000)
    assert cfg.get_option("camera_exp") == 50000


@pytest.mark.unit
def test_session_options_are_not_persisted(config_dir):
    cfg = config.Config()
    cfg.set_option("session.foo", "bar")
    assert cfg.get_option("session.foo") == "bar"
    assert "session.foo" not in _on_disk(config_dir)
