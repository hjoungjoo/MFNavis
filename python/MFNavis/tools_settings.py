"""Board-local preferences. This is intentionally separate from the full Web ZIP."""

import hashlib
import json
import os
from pathlib import Path
import tempfile

from PiFinder.board_config import A0_MODE, split_board_defaults

# Never replace identity, observations, saved equipment, pointing or calibration.
PRESERVE = {
    "equipment",
    "locations",
    "board_mode",
    "target_pixel",
    "imu_auto_calibration_store",
    "wide_solver_calibration_store_v1",
    "camera_lens",
    "camera_lens_focal_length_mm",
    "camera_variant",
}
BACKUP = "lcd-settings.json"


def _encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False).encode()


def _save(path, settings):
    record = {
        "settings": settings,
        "sha256": hashlib.sha256(_encode(settings)).hexdigest(),
    }
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temp = Path(output.name)
        try:
            output.write(_encode(record))
            output.flush()
            os.fsync(output.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _read(path, board, keys):
    record = json.loads(path.read_bytes())
    data = record["settings"]
    if (
        record["sha256"] != hashlib.sha256(_encode(data)).hexdigest()
        or data["version"] != 1
        or data["board"] != board
        or not isinstance(data["options"], dict)
        or not data["options"].keys() <= keys
    ):
        raise ValueError("Invalid LCD settings backup")
    return data["options"]


def manage_preferences(cfg, action):
    """One lock protects the backup, read/merge and verified FRAM + SD commit."""
    if action not in ("backup", "restore", "reset"):
        raise ValueError(action)
    path = cfg.config_file_path.with_name(BACKUP)
    defaults, overrides = split_board_defaults(
        json.loads(cfg.default_file_path.read_text())
    )
    with cfg._write_lock():
        cfg._refresh_from_disk()
        saved = cfg._config_dict
        board = saved.get("board_mode", "legacy")
        if board == A0_MODE:
            defaults.update(overrides)
        keys = (defaults.keys() - PRESERVE) | {
            "language",
            "joystick_mapping",
            "pushto_az_arrows",
            "filter.observed",
            "filter.altitude",
            "filter.magnitude",
        }
        current = {k: saved[k] for k in keys if k in saved}
        data = {"version": 1, "board": board, "options": current}
        if action == "backup":
            _save(path, data)
            return
        options = _read(path, board, keys) if action == "restore" else {}
        # Keep the user's explicit backup. Preserve the previous state separately.
        _save(path.with_name("lcd-settings-previous.json"), data)
        if action == "reset" and not path.exists():
            _save(path, data)
        # Removing overrides also respects carrier defaults after restart.
        cfg._config_dict = {k: v for k, v in saved.items() if k not in keys}
        cfg._config_dict.update(options)
        try:
            cfg.dump_config()
        except Exception:
            cfg._config_dict = saved
            raise
