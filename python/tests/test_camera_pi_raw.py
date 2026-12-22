"""Tests for normalizing delivered raw frames to profile bit-depth units.

Pi 5 / CM5 (PiSP frontend) delivers raw only as 16-bit samples with the
sensor's bits MSB-aligned — a SRGGB12 request comes back as SRGGB16 with
values x16 — while Pi 4's Unicam returns true profile-depth values. Every
downstream consumer (bias offsets, the 8-bit stretch, saturation checks,
SQM calibration) assumes profile units, so CameraPI downshifts at capture.
"""

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from PiFinder.camera_pi import (
    CONTINUOUS_BUFFER_COUNT,
    CameraPI,
    _stretch_table,
    estimate_sensor_drops,
    raw_downshift,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("bits,bias,gain", [(12, 0, 1), (12, 238, 2.5), (10, 64, 1)])
def test_preview_table_preserves_every_input_level(bits, bias, gain):
    old = np.arange(65536, dtype=np.float32)
    old -= bias
    old *= gain
    old *= 255
    old /= 2**bits - bias - 1
    np.testing.assert_array_equal(
        _stretch_table(bits, bias, gain), np.clip(old, 0, 255).astype(np.uint8)
    )


@pytest.mark.parametrize("shift", [0, 4])
def test_raw_copy_excludes_padding_and_survives_request_release(shift):
    camera = _camera_without_hardware()
    camera._raw_shift = shift
    camera._raw_size = (4, 3)
    pixels = np.arange(18, dtype=np.uint16).reshape(3, 6)
    dma = pixels << shift
    result = camera._raw_array(
        SimpleNamespace(make_array=lambda name: dma.view(np.uint8))
    )
    assert not np.shares_memory(result, dma)
    dma.fill(0)
    np.testing.assert_array_equal(result, pixels[:, :4])


def test_pisp_msb_aligned_16bit_is_shifted_down_to_profile_depth():
    assert raw_downshift("SRGGB16", 12) == 4  # Pi 5, imx462/imx290
    assert raw_downshift("R16", 10) == 6  # Pi 5, mono imx296
    assert raw_downshift("SBGGR16", 10) == 6  # Pi 5, colour imx296


def test_true_profile_depth_formats_pass_through_unshifted():
    assert raw_downshift("SRGGB12", 12) == 0  # Pi 4 Unicam
    assert raw_downshift("R10", 10) == 0
    # Packed CSI2P names carry the sensor depth as their first digit run.
    assert raw_downshift("SRGGB12_CSI2P", 12) == 0


def test_unparseable_formats_are_treated_as_profile_depth():
    assert raw_downshift("", 12) == 0
    assert raw_downshift("MONO", 12) == 0


def test_a_shallower_delivery_never_shifts_negative():
    assert raw_downshift("SRGGB10", 12) == 0


class FakeCamera:
    def __init__(self):
        self.configuration_kwargs = None
        self.configured = None
        self.controls = []
        self.started = False

    def create_still_configuration(self, main, **kwargs):
        self.configuration_kwargs = {"main": main, **kwargs}
        return self.configuration_kwargs

    def configure(self, configuration):
        self.configured = configuration

    def camera_configuration(self):
        return {"raw": {"format": "SRGGB12"}}

    def set_controls(self, controls):
        self.controls.append(controls)

    def start(self):
        self.started = True

    def stop(self):
        self.started = False


def _camera_without_hardware():
    camera = CameraPI.__new__(CameraPI)
    camera.camera = FakeCamera()
    camera.profile = SimpleNamespace(
        raw_size=(1920, 1080), format="SRGGB12", bit_depth=12
    )
    camera.exposure_time = 200_000
    camera.gain = 30.0
    return camera


@pytest.mark.parametrize(
    "sensor, override, expected",
    [
        ("imx462", None, "legacy"),
        ("imx462", "hybrid", "legacy"),
        ("imx678", None, "hybrid"),
        ("imx678", "compare", "compare"),
        ("imx678", "legacy", "legacy"),
    ],
)
def test_framewise_metering_selection(monkeypatch, sensor, override, expected):
    driver = FakeCamera()
    driver.camera = SimpleNamespace(id=sensor)
    driver.sensor_modes = [{"size": (3856, 2180), "bit_depth": 12, "format": "SRGGB12"}]
    monkeypatch.setitem(
        sys.modules, "picamera2", SimpleNamespace(Picamera2=lambda: driver)
    )
    monkeypatch.delenv("MFNAVIS_IMX678_METERING", raising=False)
    if override:
        monkeypatch.setenv("MFNAVIS_IMX678_METERING", override)
    cfg = SimpleNamespace(get_option={"camera_auto_star_framewise": True}.get)
    camera = CameraPI(200_000, cfg)
    camera._native_ae_enabled = False
    camera._auto_exposure_mode = "auto_star"
    camera._auto_exposure_enabled = False
    raw = np.full((480, 480), 500, dtype=np.uint16)
    camera._process_framewise_auto_star(raw, {})
    assert camera.last_auto_star_control["peripheral_p999_adu"] is None
    camera._auto_exposure_enabled = True
    camera._process_framewise_auto_star(raw, {})
    status = camera.last_auto_star_control
    assert status["metering_mode"] == expected
    assert status["hybrid_active"] is (expected == "hybrid")
    assert status["peripheral_p999_adu"] == 500
    assert (status["hybrid_p999_adu"] == 500) == (expected != "legacy")


def test_still_configuration_is_triple_buffered_without_completed_cache():
    camera = _camera_without_hardware()

    camera.initialize()

    assert camera.camera.configuration_kwargs["buffer_count"] == (
        CONTINUOUS_BUFFER_COUNT
    )
    assert camera.camera.configuration_kwargs["queue"] is False
    assert camera.camera.started is True


def test_manual_exposure_and_gain_are_submitted_atomically():
    camera = _camera_without_hardware()
    camera._camera_started = True

    camera.set_camera_config(100_000, 15.0)

    assert camera.camera.controls == [
        {"AeEnable": False, "AnalogueGain": 15.0, "ExposureTime": 100_000}
    ]


@pytest.mark.parametrize(
    ("previous_ns", "current_ns", "duration_us", "expected"),
    [
        (1_000_000_000, 1_200_000_000, 200_000, 0),
        (1_000_000_000, 1_600_000_000, 200_000, 2),
        (None, 1_600_000_000, 200_000, 0),
        (1_000_000_000, 900_000_000, 200_000, 0),
        (1_000_000_000, 1_600_000_000, None, 0),
    ],
)
def test_sensor_drop_estimate_uses_timestamp_intervals(
    previous_ns, current_ns, duration_us, expected
):
    assert estimate_sensor_drops(previous_ns, current_ns, duration_us) == expected


def test_capture_releases_request_when_raw_copy_fails():
    class Request:
        released = False

        def release(self):
            self.released = True

    request = Request()
    camera = _camera_without_hardware()
    camera.camera.capture_request = lambda: request

    def fail_copy(_request):
        raise RuntimeError("copy failed")

    camera._raw_array = fail_copy

    with pytest.raises(RuntimeError, match="copy failed"):
        camera.capture()

    assert request.released is True


@pytest.mark.parametrize("exposure", [1000, 20_000, 100_000, 400_000, 1_000_000])
@pytest.mark.parametrize("native", [False, True])
def test_a0_caps_rate_without_clipping_exposure_on_start_or_resume(exposure, native):
    camera = _camera_without_hardware()
    camera.exposure_time = exposure
    camera._limit_capture_rate = True
    camera._native_ae_enabled = native
    camera.initialize()
    assert camera.camera.controls[-1] == {
        "FrameDurationLimits": (100_000, 1_000_000_000)
    }
    assert camera.camera.controls[-2]["ExposureTime"] == exposure
    camera.stop_camera()
    camera.resume_idle_camera()
    assert camera.camera.controls[-1] == {
        "FrameDurationLimits": (100_000, 1_000_000_000)
    }
    if native:
        assert camera.camera.controls[-2] == {"AeEnable": True}
    else:
        assert camera.camera.controls[-2]["ExposureTime"] == exposure
    assert camera.exposure_time == exposure
