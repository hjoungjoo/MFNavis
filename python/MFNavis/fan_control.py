"""Validated fan settings shared by the web server and installed root helper.

Keep this module standard-library-only: the installer copies it outside the
user-writable checkout before granting access to the privileged helper.
"""

import copy
import json
from pathlib import Path
import subprocess

CONFIG = Path("/etc/mfnavis/fan.json")
RUNTIME = Path("/run/mfnavis-fan")
DATABASE = Path("/var/lib/mfnavis-fan/fan2go.db")
BINARY = "/usr/local/bin/fan2go"
HELPER = "/usr/local/lib/mfnavis/fan_service.py"
UNIT = "mfnavis-fan.service"
DEFAULTS = {
    "enabled": True,
    "rpm_feedback": True,
    "min_pwm": 64,
    "start_pwm": 100,
    "interval": 1,
    "curve": [[40, 80], [50, 110], [60, 170], [70, 230], [75, 255]],
}


def validate_settings(data):
    if not isinstance(data, dict) or set(data) != set(DEFAULTS):
        raise ValueError("Expected exactly the supported fan settings")
    for key in ("enabled", "rpm_feedback"):
        if type(data[key]) is not bool:
            raise ValueError(f"{key} must be a boolean")
    for key, low, high in (
        ("min_pwm", 1, 255),
        ("start_pwm", 1, 255),
        ("interval", 1, 5),
    ):
        if type(data[key]) is not int or not low <= data[key] <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
    if data["start_pwm"] < data["min_pwm"]:
        raise ValueError("Start output must be at least the minimum output")
    curve = data["curve"]
    if not isinstance(curve, list) or len(curve) != 5:
        raise ValueError("Exactly five temperature/output points are required")
    previous_temp, previous_pwm = -1, data["min_pwm"]
    for point in curve:
        if not isinstance(point, list) or len(point) != 2:
            raise ValueError("Each curve point needs a temperature and output")
        temp, pwm = point
        if type(temp) is not int or not 20 <= temp <= 75:
            raise ValueError("Temperatures must be integers from 20 to 75 C")
        if type(pwm) is not int or not data["min_pwm"] <= pwm <= 255:
            raise ValueError("Curve output must be between minimum output and 255")
        if temp <= previous_temp or pwm < previous_pwm:
            raise ValueError("Temperatures must increase; output must not decrease")
        previous_temp, previous_pwm = temp, pwm
    if curve[-1][1] != 255:
        raise ValueError("The last point must use full output (255)")
    return copy.deepcopy(data)


def load_settings(path=CONFIG):
    return validate_settings(json.loads(path.read_text()))


def discover(sys=Path("/sys")):
    fans, sensors, zones = [], [], []
    for path in (sys / "class/hwmon").glob("hwmon*"):
        try:
            name = (path / "name").read_text().strip()
            if name == "pwmfan" and (path / "pwm1").exists():
                fans.append(path)
            elif name == "cpu_thermal" and (path / "temp1_input").exists():
                sensors.append(path)
        except OSError:
            continue
    for path in (sys / "class/thermal").glob("thermal_zone*"):
        try:
            if (path / "type").read_text().strip() == "cpu-thermal":
                zones.append(path)
        except OSError:
            continue
    if len(fans) != 1 or len(sensors) != 1 or len(zones) != 1:
        raise RuntimeError("One Raspberry Pi PWM fan and CPU thermal sensor required")
    if not (zones[0] / "mode").exists():
        raise RuntimeError("Kernel thermal control cannot be handed over safely")
    return fans[0], sensors[0], zones[0]


def render_config(settings, fan, db=DATABASE):
    settings = validate_settings(settings)
    if settings["rpm_feedback"]:
        if not (fan / "fan1_input").exists():
            raise ValueError("No RPM input is available; disable RPM feedback")
        hwmon = {"platform": "^pwmfan-", "rpmChannel": 1, "pwmChannel": 1}
    else:
        # libsensors lists fan1 first (if present), then the PWM-only feature.
        hwmon = {
            "platform": "^pwmfan-",
            "index": 2 if (fan / "fan1_input").exists() else 1,
        }
    interval = f"{settings['interval']}s"
    return {
        "dbPath": str(db),
        "runFanInitializationInParallel": False,
        "maxRpmDiffForSettledFan": 50,
        "fanResponseDelay": 2,
        "tempSensorPollingRate": interval,
        "tempRollingWindowSize": 2,
        "rpmPollingRate": interval,
        "rpmRollingWindowSize": 5,
        "analysis": {
            "coarseStep": 24,
            "sampleCount": 3,
            "sampleDelay": "1s",
            "settleTimeout": "8s",
        },
        "fanController": {"adjustmentTickRate": interval, "pwmSetDelay": "5ms"},
        "fans": [
            {
                "id": "mfnavis_fan",
                "hwmon": hwmon,
                "curve": "cpu_curve",
                "neverStop": True,
                "minPwm": settings["min_pwm"],
                "startPwm": settings["start_pwm"],
                "maxPwm": 255,
                "pwmMap": "identity",
                "setPwmToGetPwmMap": "identity",
                "useUnscaledCurveValues": True,
                "controlAlgorithm": "direct",
                "controlMode": {"active": 1, "onExit": "restore"},
            }
        ],
        "sensors": [
            {"id": "cpu_temp", "hwmon": {"platform": "^cpu_thermal-", "index": 1}}
        ],
        "curves": [
            {
                "id": "cpu_curve",
                "linear": {
                    "sensor": "cpu_temp",
                    "steps": [{str(t): p} for t, p in settings["curve"]],
                },
            }
        ],
        "statistics": {"enabled": False},
        "api": {"enabled": False},
        "profiling": {"enabled": False},
    }


class FanControl:
    def snapshot(self):
        state = {
            "defaults": copy.deepcopy(DEFAULTS),
            "settings": None,
            "available": False,
            "installed": Path(HELPER).is_file(),
            "temperature": None,
            "rpm": None,
            "pwm": None,
            "service": "unavailable",
            "error": None,
        }
        try:
            state["settings"] = load_settings()
            fan, sensor, zone = discover()
            state["available"] = state["installed"]
            state["temperature"] = int((sensor / "temp1_input").read_text()) / 1000
            state["pwm"] = int((fan / "pwm1").read_text())
            if state["settings"]["rpm_feedback"] and (fan / "fan1_input").exists():
                state["rpm"] = int((fan / "fan1_input").read_text())
            state["kernel_control"] = (zone / "mode").read_text().strip()
            result = subprocess.run(
                [
                    "/usr/bin/systemctl",
                    "show",
                    UNIT,
                    "--property=ActiveState",
                    "--value",
                ],
                capture_output=True,
                text=True,
                timeout=3,
                check=True,
            )
            state["service"] = result.stdout.strip()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            state["error"] = str(exc)
        return state

    def apply(self, settings, recalibrate=False):
        settings = validate_settings(settings)
        result = subprocess.run(
            ["/usr/bin/sudo", "-n", "/usr/bin/python3", HELPER, "apply"],
            input=json.dumps({"settings": settings, "recalibrate": recalibrate}),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode:
            raise RuntimeError(
                result.stderr.strip() or "Fan settings could not be applied"
            )
        return self.snapshot()
