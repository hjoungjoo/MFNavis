"""Fresh camera defaults must preserve any existing camera choice."""

import pytest

from PiFinder import switch_camera


pytestmark = pytest.mark.unit


def test_default_boot_adds_imx462_once(monkeypatch, tmp_path):
    boot = tmp_path / "config.txt"
    boot.write_text("camera_auto_detect=1\n")
    monkeypatch.setattr(switch_camera, "get_boot_config_path", lambda: boot)

    assert switch_camera.ensure_default_boot() is True
    expected = "#camera_auto_detect=1\n" "dtoverlay=imx462,clock-frequency=74250000\n"
    assert boot.read_text() == expected
    assert switch_camera.ensure_default_boot() is False
    assert boot.read_text() == expected


def test_cm5_converter_and_firmware_detection_coexist(monkeypatch, tmp_path):
    boot = tmp_path / "config.txt"
    boot.write_text("camera_auto_detect=1\n[all]\ndtparam=spi=on\n")
    (tmp_path / "overlays").mkdir()
    (tmp_path / "overlays/imx678-mfnavis-cm5-converter.dtbo").touch()
    monkeypatch.setattr(switch_camera, "get_boot_config_path", lambda: boot)
    monkeypatch.setattr(
        switch_camera, "_default_imx678_overlay", lambda: "imx678-mfnavis-cm5-converter"
    )
    assert switch_camera.ensure_default_boot("imx678")
    selected = boot.read_text()
    assert selected.count("camera_auto_detect=") == 1
    assert "dtparam=spi=on\n" in selected
    assert selected.endswith(
        "[all]\ncamera_auto_detect=1\ndtoverlay=imx678-mfnavis-cm5-converter\n"
    )
    assert not switch_camera.ensure_default_boot("imx678")
    switch_camera.switch_boot("imx678")
    assert boot.read_text() == selected


@pytest.mark.parametrize("sensor", ["imx477", "ov5647", "imx678-mfnavis,cam0,4lane"])
def test_default_boot_preserves_selected_camera(monkeypatch, tmp_path, sensor):
    boot = tmp_path / "config.txt"
    existing = f"#camera_auto_detect=1\ndtoverlay={sensor}\n"
    boot.write_text(existing)
    monkeypatch.setattr(switch_camera, "get_boot_config_path", lambda: boot)

    assert switch_camera.ensure_default_boot() is False
    assert switch_camera.ensure_default_boot("imx678") is False
    assert boot.read_text() == existing
