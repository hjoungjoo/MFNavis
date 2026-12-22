"""Offline LCD palette and RAW preview isolation, including crop and rotation."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from PIL import Image
import pytest

import PiFinder.i18n  # noqa: F401
from PiFinder.displays import Colors, RED_RGB
from PiFinder.raw_frame_transport import RawFramePublisher, read_frame
from PiFinder.state import SharedStateObj
from PiFinder.ui import lcd_camera
from PiFinder.ui.camera_guidance import render_camera_view
from PiFinder.ui.menu_structure import QUICK_OPTIONS

pytestmark = pytest.mark.unit


def theme(ui, name, ir=False):
    values = {"display_theme": name, "soft_ir_cut": ir}
    ui.config_object = SimpleNamespace(get_option=values.get)
    QUICK_OPTIONS["display_theme"]["post_callback"](ui)


@pytest.fixture
def ui():
    publisher = RawFramePublisher(slots=2)
    page = SimpleNamespace(
        colors=Colors(RED_RGB, (176, 176)), shared_state=SharedStateObj()
    )
    page.publisher = publisher
    yield page
    publisher.close()


def publish(ui, raw, *, turns=0, crop=(0, 0, 0, 0), pattern="SRGGB12", number=1):
    ref = ui.publisher.publish(raw)
    ref.update(cfa=pattern, bias=0, frame_id=number, crop=crop, rotation=turns)
    ui.shared_state.set_camera_raw_refs(ref, None)
    ui.shared_state.set_last_image_metadata(dict(frame_id=number))
    return ref


def test_palette_round_trip_and_menu_defaults(ui):
    assert [v["value"] for v in QUICK_OPTIONS["display_theme"]["items"]] == [
        "Night",
        "Red",
        "White",
        "Gray",
    ]
    assert [v["value"] for v in QUICK_OPTIONS["soft_ir_cut"]["items"]] == [False, True]
    colors = ui.colors
    assert not colors.soft_ir_cut
    for name, expected in [
        ("Night", (255, 0, 0)),
        ("Red", (255, 0, 0)),
        ("White", (255, 255, 255)),
        ("Gray", (160, 160, 160)),
        ("Night", (255, 0, 0)),
    ]:
        theme(ui, name)
        assert colors.color_camera == (name != "Night")
        assert colors.get(255) == expected
        assert colors.red_image.getpixel((0, 0)) == expected
        assert colors.get(0) == (0, 0, 0)


def test_red_matches_night_palette_and_white_camera(ui):
    raw = np.tile(np.array([[400, 700], [700, 1200]], dtype=np.uint16), (32, 32))
    publish(ui, raw)
    preview = Image.new("L", (16, 16), 128)
    theme(ui, "Night", True)
    palette = [ui.colors.get(i) for i in range(256)]
    theme(ui, "Red", True)
    assert [ui.colors.get(i) for i in range(256)] == palette
    red = lcd_camera.lcd_frame(ui, preview)
    r, g, b = red.getpixel((8, 8))
    assert 0 < r < g < b
    theme(ui, "White", True)
    ui._lcd_camera_cache = None
    assert lcd_camera.lcd_frame(ui, preview) == red
    theme(ui, "Night", True)
    assert lcd_camera.lcd_frame(ui, preview) is preview


def test_night_never_reads_raw_or_runs_ir(ui, monkeypatch):
    theme(ui, "Night", True)
    ui.shared_state.lcd_camera_reference = Mock(side_effect=AssertionError)
    monkeypatch.setattr(lcd_camera, "soft_ir_cut", Mock(side_effect=AssertionError))
    camera = Image.linear_gradient("L").resize((512, 512))
    frame = Image.new("RGB", (176, 176))
    render_camera_view(frame, camera, ui.colors.get(255), 0, (256, 256), ui=ui)
    assert frame.getchannel("R").getbbox()
    assert not frame.getchannel("G").getbbox() and not frame.getchannel("B").getbbox()


@pytest.mark.parametrize("turns", [0, 1, 2, 3])
@pytest.mark.parametrize("pattern", ["RGGB", "GRBG", "GBRG", "BGGR"])
def test_bayer_phase_and_zoom_after_sensor_and_display_rotation(ui, turns, pattern):
    theme(ui, "White")
    # Left red, right blue before display rotation. Odd crop changes CFA phase.
    raw = np.empty((34, 34), np.uint16)
    for i, c in enumerate(pattern):
        raw[i // 2 :: 2, i % 2 :: 2] = {"R": 900, "G": 300, "B": 100}[c]
        raw[i // 2 :: 2, 18 + i % 2 :: 2] = {"R": 100, "G": 300, "B": 900}[c]
    ui.shared_state.set_solve_image_rotation(90)
    publish(ui, raw, turns=turns, crop=(1, 1, 1, 1), pattern="S" + pattern + "12")
    frame = Image.new("L", (8, 8), 128)
    result = np.asarray(lcd_camera.lcd_frame(ui, frame))
    original = np.rot90(result, -(turns + 1))
    assert original[2, 1, 0] > original[2, 1, 1] > original[2, 1, 2]
    assert original[2, 7, 0] < original[2, 7, 1] < original[2, 7, 2]
    zoom = lcd_camera.lcd_frame(ui, frame, (0, 0, 0.5, 0.5))
    assert zoom.getpixel((4, 4)) == tuple(result[2, 2])


@pytest.mark.parametrize("name", ["Red", "White", "Gray"])
def test_ir_runs_once_at_lcd_resolution_and_preserves_raw(ui, name, monkeypatch):
    raw = np.tile(np.array([[1200, 600], [600, 990]], dtype=np.uint16), (160, 160))
    ref = publish(ui, raw)
    camera = Image.linear_gradient("L").resize((512, 512))
    before = camera.copy()
    frame = Image.new("RGB", (176, 176))
    spy = Mock(wraps=lcd_camera.soft_ir_cut)
    monkeypatch.setattr(lcd_camera, "soft_ir_cut", spy)
    theme(ui, name, False)
    render_camera_view(frame, camera, ui.colors.get(255), 1, (256, 256), top=20, ui=ui)
    original = frame.getpixel((88, 98))
    spy.assert_not_called()
    theme(ui, name, True)
    for _ in range(2):
        render_camera_view(
            frame, camera, ui.colors.get(255), 1, (256, 256), top=20, ui=ui
        )
    r, g, b = frame.getpixel((88, 98))
    assert original[0] > r > g and original[2] > b > g and original[1] == g
    spy.assert_called_once()
    assert spy.call_args.args[0].shape == (156, 156)
    np.testing.assert_array_equal(read_frame(ref), raw)
    assert camera == before


def test_monochrome_expired_and_unmatched_raw_are_neutral(ui):
    theme(ui, "White", True)
    gray = Image.new("L", (32, 32), 128)
    raw = np.zeros((64, 64), np.uint16)
    publish(ui, raw, pattern=None)
    assert lcd_camera.lcd_frame(ui, gray) == gray.convert("RGB")
    publish(ui, raw)
    assert lcd_camera.lcd_frame(ui, gray, metadata={"frame_id": 9}) == gray.convert(
        "RGB"
    )
    ui.publisher.publish(raw)
    ui.publisher.publish(raw)
    assert lcd_camera.lcd_frame(ui, gray) == gray.convert("RGB")
    ui.shared_state.set_last_image_metadata(dict(frame_id=-1, synthetic=True))
    assert ui.shared_state.lcd_camera_reference() is None


def test_soft_ir_preserves_gray_and_green():
    for pixel in ((128, 128, 128), (10, 130, 40), (0, 0, 0), (255, 255, 255)):
        planes = np.array(pixel, dtype=np.float32).reshape((3, 1, 1))
        lcd_camera.soft_ir_cut(*planes)
        assert tuple(planes.ravel()) == pixel


@pytest.mark.parametrize("name", ["Red", "White", "Gray"])
@pytest.mark.parametrize("ir", [False, True])
def test_imx678_paper_balance_over_luminance_range(ui, name, ir):
    theme(ui, name, ir)
    ui.shared_state.set_camera_type("imx678_color")
    # Effective Bayer ratios inferred from the residual green in the first pass.
    raw = np.tile(np.array([[613, 1000], [1000, 588]], dtype=np.uint16), (32, 32))
    ref = publish(ui, raw)
    ramp = np.array([[0, 64, 180, 211, 236, 245, 255]], np.uint8)
    out = np.asarray(lcd_camera.lcd_frame(ui, Image.fromarray(ramp))).astype(int)
    assert np.ptp(out, axis=-1).max() <= 2
    assert np.all(out[0, 0] == 0)
    np.testing.assert_allclose(
        out[:, :5], np.repeat(ramp[:, :5, None], 3, axis=-1), atol=2
    )
    assert np.all(np.diff(out, axis=1) > 0)
    assert out[0, -1].min() > 240 and out.max() < 255
    np.testing.assert_array_equal(read_frame(ref), raw)


def test_imx678_highlights_keep_colour_ratios_after_ir():
    rgb = np.array([[2100], [700], [1300]], dtype=np.float32)
    balanced = rgb[:, 0] * [1.63, 1.0, 1.70]
    mean = np.average(balanced, weights=[1, 2, 1])
    expected = 255 + (balanced - mean) * 200 / (mean + 16)
    lcd_camera.soft_ir_cut(*expected.reshape(3, 1))
    assert expected.max() > 255
    lcd_camera._display_rgb(rgb, np.array([255], np.float32), "imx678_color", True)
    assert 236 < rgb.max() < 254
    np.testing.assert_allclose(
        rgb[:, 0] / rgb.max(), expected / expected.max(), atol=1e-5
    )


def test_other_sensor_does_not_use_imx678_gains(ui):
    theme(ui, "White", True)
    ui.shared_state.set_camera_type("imx462_color")
    publish(ui, np.full((64, 64), 1000, np.uint16))
    assert lcd_camera.lcd_frame(ui, Image.new("L", (8, 8), 210)).getpixel((1, 1)) == (
        210,
        210,
        210,
    )
