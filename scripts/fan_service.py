#!/usr/bin/python3
"""Root-owned fan2go handover and constrained JSON settings endpoint."""

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time

from fan_control import (
    BINARY,
    CONFIG,
    DATABASE,
    DEFAULTS,
    RUNTIME,
    UNIT,
    discover,
    load_settings,
    render_config,
    validate_settings,
)


SYSTEMCTL = "/usr/bin/systemctl"


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def systemctl(*args):
    return subprocess.run(
        [SYSTEMCTL, *args], check=True, timeout=20, capture_output=True, text=True
    )


def restore():
    state = RUNTIME / "handover.json"
    if not state.exists():
        return
    saved = json.loads(state.read_text())
    fan, _, zone = discover()
    # Only one owner controls PWM at a time. Start high while the kernel resumes.
    try:
        (fan / "pwm1").write_text("255")
    finally:
        (zone / "mode").write_text(saved["mode"])
    state.unlink()


def prepare():
    settings = load_settings()
    fan, sensor, zone = discover()
    if (zone / "mode").read_text().strip() != "enabled":
        raise RuntimeError("Kernel thermal control must be enabled before handover")
    config = RUNTIME / "fan2go.yaml"
    atomic_json(config, render_config(settings, fan))
    subprocess.run(
        [BINARY, "-c", str(config), "config", "validate"], check=True, timeout=15
    )
    atomic_json(
        RUNTIME / "handover.json",
        {
            "mode": (zone / "mode").read_text().strip(),
        },
    )
    try:
        (zone / "mode").write_text("disabled")
        (fan / "pwm1").write_text("255")
        marker = DATABASE.with_suffix(".calibrated")
        # fan2go 0.16.0 CLI tries to plot an empty RPM curve and panics for
        # PWM-only fans. The daemon handles these without RPM calibration.
        if settings["rpm_feedback"] and (not DATABASE.exists() or not marker.exists()):
            marker.unlink(missing_ok=True)
            # Calibration temporarily stops the fan. Guard temperature and time
            # here; no Python watchdog remains resident during normal control.
            process = subprocess.Popen(
                [
                    BINARY,
                    "--no-color",
                    "--no-style",
                    "-c",
                    str(config),
                    "--id",
                    "mfnavis_fan",
                    "fan",
                    "init",
                    "--assume-pwm-map-identity",
                ]
            )
            try:
                deadline = time.monotonic() + 300
                while process.poll() is None:
                    if int((sensor / "temp1_input").read_text()) >= 65000:
                        raise RuntimeError("Calibration stopped: CPU reached 65 C")
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Fan calibration timed out")
                    time.sleep(0.5)
                if process.returncode:
                    raise RuntimeError("Fan calibration failed")
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
            atomic_json(marker, {"rpm_feedback": settings["rpm_feedback"]})
    except BaseException:
        restore()
        raise


def apply(payload):
    if (
        not isinstance(payload, dict)
        or set(payload) != {"settings", "recalibrate"}
        or not isinstance(payload["recalibrate"], bool)
    ):
        raise ValueError("Invalid fan settings request")
    settings = validate_settings(payload["settings"])
    previous = load_settings()
    if settings["enabled"]:
        fan, _, _ = discover()
        render_config(settings, fan)  # Reject unsupported RPM before stopping.
    recalibrate = (
        payload["recalibrate"] or settings["rpm_feedback"] != previous["rpm_feedback"]
    )
    # Stop synchronously: ExecStopPost returns thermal control before editing.
    systemctl("stop", UNIT)
    backup = DATABASE.with_suffix(".db.previous")
    try:
        if recalibrate and DATABASE.exists():
            os.replace(DATABASE, backup)
        atomic_json(CONFIG, settings)
        if settings["enabled"]:
            systemctl("enable", UNIT)
            systemctl("--no-block", "start", UNIT)
        else:
            systemctl("disable", UNIT)
    except BaseException:
        atomic_json(CONFIG, previous)
        if backup.exists():
            os.replace(backup, DATABASE)
        if previous["enabled"]:
            systemctl("enable", UNIT)
            systemctl("--no-block", "start", UNIT)
        else:
            systemctl("disable", UNIT)
        raise
    else:
        backup.unlink(missing_ok=True)


def main():
    if os.geteuid() != 0:
        raise RuntimeError("Administrator privileges required")
    action = sys.argv[1] if len(sys.argv) == 2 else ""
    if action == "available":
        if not load_settings()["enabled"]:
            return 1
        discover()
    elif action == "defaults":
        if not CONFIG.exists():
            atomic_json(CONFIG, DEFAULTS)
    elif action == "prepare":
        prepare()
    elif action == "restore":
        restore()
    elif action == "apply":
        # This is the sole sudoers entry. It accepts no paths or shell commands.
        with open("/run/lock/mfnavis-fan.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            data = sys.stdin.read(8193)
            if len(data) > 8192:
                raise ValueError("Fan settings request too large")
            apply(json.loads(data))
    else:
        raise ValueError("Unsupported operation")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
