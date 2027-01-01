"""Carrier signatures, bus failures, and startup independence from LEDs."""

import errno
import json
from unittest.mock import Mock

import pytest

from PiFinder import hardware_detect
from PiFinder.board_config import A0_MODE, LEGACY_MODE, get_board_mode

pytestmark = pytest.mark.unit


class ProbeBus:
    def __init__(self, addresses):
        self.addresses = addresses
        self.locked = False
        self.probes = []

    def try_lock(self):
        assert not self.locked
        self.locked = True
        return True

    def unlock(self):
        assert self.locked
        self.locked = False

    def writeto(self, address, data):
        assert self.locked
        assert data == b""  # no FRAM data or IMU commands may be written
        self.probes.append(address)
        if address not in self.addresses:
            raise OSError(errno.EREMOTEIO, "NACK")


@pytest.mark.parametrize(
    "addresses,expected",
    [
        ({0x4B, 0x50}, A0_MODE),
        ({0x4B}, LEGACY_MODE),
        ({0x50}, LEGACY_MODE),
        ({0x5B}, LEGACY_MODE),
        ({0x4B, 0x58}, LEGACY_MODE),
        (set(), LEGACY_MODE),
    ],
)
def test_both_markers_required_without_full_scan(monkeypatch, addresses, expected):
    bus = ProbeBus(addresses)
    monkeypatch.setattr(hardware_detect, "get_i2c", lambda: bus)
    monkeypatch.setattr(hardware_detect.time, "sleep", lambda _: None)
    assert hardware_detect.detect_board_mode() == expected
    assert set(bus.probes) == {0x4B, 0x50}
    assert not bus.locked


@pytest.mark.parametrize(
    "error", [errno.EIO, errno.EACCES, errno.ETIMEDOUT, errno.ENODEV]
)
def test_bus_fault_is_not_a_missing_board(monkeypatch, error):
    bus = ProbeBus({0x4B, 0x50})
    bus.writeto = Mock(side_effect=OSError(error, "bus fault"))
    monkeypatch.setattr(hardware_detect, "get_i2c", lambda: bus)
    with pytest.raises(OSError) as exc:
        hardware_detect.detect_board_mode()
    assert exc.value.errno == error
    assert not bus.locked


def test_transient_nack_is_retried(monkeypatch):
    bus = ProbeBus({0x4B, 0x50})
    write = bus.writeto
    attempts = []

    def flaky(address, data):
        attempts.append(address)
        if len(attempts) == 1:
            raise OSError(errno.ENXIO, "not ready")
        write(address, data)

    bus.writeto = flaky
    monkeypatch.setattr(hardware_detect, "get_i2c", lambda: bus)
    monkeypatch.setattr(hardware_detect.time, "sleep", lambda _: None)
    assert hardware_detect.detect_board_mode() == A0_MODE
    assert attempts == [0x4B, 0x4B, 0x50]


def test_lock_timeout_does_not_unlock_another_owner(monkeypatch):
    bus = Mock()
    bus.try_lock.return_value = False
    ticks = iter([0.0, 0.05, 0.2])
    monkeypatch.setattr(hardware_detect, "get_i2c", lambda: bus)
    monkeypatch.setattr(hardware_detect.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(hardware_detect.time, "sleep", lambda _: None)
    with pytest.raises(TimeoutError):
        hardware_detect.detect_board_mode()
    bus.unlock.assert_not_called()
    bus.writeto.assert_not_called()


def test_missing_bus_is_not_legacy(monkeypatch):
    monkeypatch.setattr(hardware_detect, "get_i2c", None)
    with pytest.raises(RuntimeError):
        hardware_detect.detect_board_mode()


@pytest.mark.parametrize(
    "selection,probe,expected,sync",
    [
        (A0_MODE, LEGACY_MODE, A0_MODE, False),
        (A0_MODE, OSError("bus fault"), A0_MODE, False),
        (A0_MODE, A0_MODE, A0_MODE, True),
        ("auto", LEGACY_MODE, LEGACY_MODE, False),
    ],
)
def test_installed_board_profile_is_independent_of_fram_detection(
    monkeypatch, tmp_path, selection, probe, expected, sync
):
    from PiFinder import config, fram_config, main

    monkeypatch.setattr(main.utils, "data_dir", tmp_path)
    monkeypatch.setattr(main.utils, "runtime_dir", tmp_path / "runtime")
    monkeypatch.setattr(main, "_detected_board_mode", None)
    (tmp_path / "board_mode.txt").write_text(selection + "\n")
    (tmp_path / "config.json").write_text('{"board_mode":"legacy","language":"ko"}')
    monkeypatch.setattr(hardware_detect, "detect_board_mode", Mock(side_effect=[probe]))
    startup = Mock()
    monkeypatch.setattr(fram_config, "startup_sync", startup)
    main.prepare_hardware_settings()
    assert startup.called is sync
    main._save_detected_board_mode(config.Config())
    cfg = config.Config()
    assert get_board_mode(cfg) == expected
    assert cfg.get_option("language") == "ko"
    if expected == A0_MODE:
        assert cfg.get_option("gps_baud_rate") == 115200
        assert cfg.get_option("camera_lens_focal_length_mm") == 5.1017


def test_board_changes_persist_without_losing_user_settings(monkeypatch, tmp_path):
    from PiFinder import config, keypad_led, main

    monkeypatch.setattr(config.utils, "data_dir", tmp_path)
    monkeypatch.setattr(config.utils, "runtime_dir", tmp_path / "runtime")
    monkeypatch.setattr(main, "hardware_platform", "Pi")
    monkeypatch.setattr(main, "keypad_led", None)
    monkeypatch.setattr(main, "_detected_board_mode", None)
    factory = Mock(return_value=Mock())
    monkeypatch.setattr(keypad_led, "create_keypad_led", factory)
    settings = {"camera_exp": 123000, "display_brightness": 64}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(settings))
    for mode in (A0_MODE, LEGACY_MODE, A0_MODE):
        main._detected_board_mode = None
        main.keypad_led = None
        probe = Mock(return_value=mode)
        monkeypatch.setattr(hardware_detect, "detect_board_mode", probe)
        cfg = config.Config()
        main.init_keypad_led(cfg)
        main.init_keypad_led(cfg)  # reuse startup result, not LED identity
        probe.assert_called_once()
        factory.assert_called_with(mode)
        assert get_board_mode(config.Config()) == mode
        assert json.loads(path.read_text()) == {
            **settings,
            "board_mode": mode,
            "source_version": config.get_source_version(),
        }


def test_probe_failure_preserves_config_and_skips_gpio(monkeypatch):
    from PiFinder import keypad_led, main

    cfg, factory = Mock(), Mock()
    monkeypatch.setattr(main, "hardware_platform", "Pi")
    monkeypatch.setattr(main, "keypad_led", None)
    monkeypatch.setattr(main, "_detected_board_mode", None)
    monkeypatch.setattr(keypad_led, "create_keypad_led", factory)
    monkeypatch.setattr(
        hardware_detect, "detect_board_mode", Mock(side_effect=OSError("bus fault"))
    )
    main.init_keypad_led(cfg)
    cfg.set_option.assert_not_called()
    factory.assert_not_called()


def test_bootstrap_probe_failure_disables_fram_without_loading_config(
    monkeypatch, tmp_path
):
    from PiFinder import fram_config, main

    monkeypatch.setattr(main.utils, "runtime_dir", tmp_path)
    monkeypatch.setattr(main, "_detected_board_mode", A0_MODE)
    monkeypatch.setattr(
        hardware_detect, "detect_board_mode", Mock(side_effect=OSError("bus fault"))
    )
    sync = Mock()
    monkeypatch.setattr(fram_config, "startup_sync", sync)
    marker = tmp_path / fram_config.READY_FILE
    marker.write_text("stale")
    main.prepare_hardware_settings()
    assert main._detected_board_mode is None
    assert not marker.exists()
    sync.assert_not_called()


def test_fram_sync_failure_keeps_confirmed_carrier(monkeypatch, tmp_path):
    from PiFinder import fram_config, keypad_led, main

    monkeypatch.setattr(main.utils, "runtime_dir", tmp_path)
    monkeypatch.setattr(main, "hardware_platform", "Pi")
    monkeypatch.setattr(main, "keypad_led", None)
    monkeypatch.setattr(main, "_detected_board_mode", None)
    probe = Mock(return_value=A0_MODE)
    monkeypatch.setattr(hardware_detect, "detect_board_mode", probe)
    monkeypatch.setattr(
        fram_config, "startup_sync", Mock(side_effect=OSError("FRAM read failed"))
    )
    factory, cfg = Mock(), Mock()
    monkeypatch.setattr(keypad_led, "create_keypad_led", factory)
    main.prepare_hardware_settings()
    main.init_keypad_led(cfg)
    probe.assert_called_once()
    cfg.set_option.assert_called_once_with("board_mode", A0_MODE)
    factory.assert_called_once_with(A0_MODE)
