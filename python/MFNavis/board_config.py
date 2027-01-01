from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path


# Retain the persisted name for revised MFNavis carriers (BNO086 + FRAM).
A0_MODE = "MFNavis_A0"
LEGACY_MODE = "legacy"
A0_GPS_DEFAULTS = {"gps_type": "ublox", "gps_baud_rate": 115200}


def installed_board_mode(data_dir: Path) -> str | None:
    """Read the installation preference before config.json or FRAM is loaded."""
    try:
        mode = (data_dir / "board_mode.txt").read_text().strip()
    except FileNotFoundError:
        return None
    return A0_MODE if mode == A0_MODE else None


def split_board_defaults(defaults: dict) -> tuple[dict, dict]:
    """Keep carrier-specific defaults out of saved configuration snapshots."""
    common = defaults.copy()
    carriers = common.pop("board_defaults", {})
    return common, {**A0_GPS_DEFAULTS, **carriers.get(A0_MODE, {})}


def a0_default(option: str, overrides: dict, saved: dict):
    """A saved named lens must not inherit a manual focal length."""
    if (
        option == "camera_lens_focal_length_mm"
        and saved.get("camera_lens", "manual") != "manual"
    ):
        return None
    return overrides[option]


MODEL_PATH = Path("/proc/device-tree/model")
PWM_SYSFS_ROOT = Path("/sys/class/pwm")
# RP1 PWM0 block (the PWM overlay routes channel 1 to GPIO13).
RP1_PWM0_DEVICE = "1f00098000.pwm"


@dataclass(frozen=True)
class BoardProfile:
    name: str
    gps_device: str
    uart_overlay: str
    # Fallback sysfs PWM chip index for the keypad backlight PWM.  Pi 1-4
    # expose the SoC PWM block as pwmchip0.  Pi 5 / CM5 drive PWM through the
    # RP1 controller, whose chip index depends on the kernel (2 on 6.6, 0 on
    # 6.12+), so get_pwm_chip() resolves it from sysfs and only uses this
    # value when the scan finds nothing.
    pwm_chip: int


PI5_CLASS = BoardProfile(
    name="pi5_class",
    gps_device="/dev/ttyAMA2",
    uart_overlay="dtoverlay=uart2-pi5",
    pwm_chip=2,
)
PI4 = BoardProfile(
    name="pi4",
    gps_device="/dev/ttyAMA3",
    uart_overlay="dtoverlay=uart3",
    pwm_chip=0,
)
LEGACY = BoardProfile(
    name="legacy",
    gps_device="/dev/ttyAMA1",
    uart_overlay="dtoverlay=uart3",
    pwm_chip=0,
)


def read_board_model(model_path: Path = MODEL_PATH) -> str:
    try:
        return model_path.read_bytes().decode(errors="ignore").strip("\x00")
    except OSError:
        return ""


def get_board_profile(model: str | None = None) -> BoardProfile:
    model = read_board_model() if model is None else model
    if "Raspberry Pi 5" in model or "Compute Module 5" in model:
        return PI5_CLASS
    if "Raspberry Pi 4" in model:
        return PI4
    return LEGACY


def get_default_gpsd_device(model: str | None = None) -> str:
    return get_board_profile(model).gps_device


def get_uart_overlay(model: str | None = None) -> str:
    return get_board_profile(model).uart_overlay


def _find_rp1_pwm_chip(sysfs_root: Path = PWM_SYSFS_ROOT) -> int | None:
    for chip in sorted(sysfs_root.glob("pwmchip*")):
        try:
            device = (chip / "device").resolve().name
        except OSError:
            continue
        if device == RP1_PWM0_DEVICE:
            return int(chip.name.removeprefix("pwmchip"))
    return None


def get_pwm_chip(model: str | None = None) -> int:
    profile = get_board_profile(model)
    if profile.name != PI5_CLASS.name:
        return profile.pwm_chip
    chip = _find_rp1_pwm_chip()
    return profile.pwm_chip if chip is None else chip


def get_board_mode(cfg) -> str:
    """Last detected carrier mode; independent of the Raspberry Pi CPU model.

    Startup identification updates this value before hardware workers start.
    Consumers of future A0-specific behavior should use this shared accessor.
    No saved mode means the existing legacy behavior, not an inferred A0.
    """
    mode = cfg.get_stored_option("board_mode")
    return mode if mode in (A0_MODE, LEGACY_MODE) else LEGACY_MODE


def get_imu_mount(get_option) -> str:
    """Select the camera-relative IMU mount used by pointing consumers."""
    if get_option("board_mode", LEGACY_MODE) == A0_MODE:
        return A0_MODE
    return get_option("screen_direction", "right")
