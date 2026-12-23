"""Shared snapshot checks for keypad input and the position server."""

import time

INDI_PROBLEM_STATES = {
    "limit_exceeded",
    "backlash_failed",
    "device_connect_failed",
    "disconnected",
    "error",
    "goto_failed",
    "manual_failed",
    "missing_pyindi",
    "no_telescope",
    "park_failed",
    "server_unavailable",
    "slew_rate_failed",
    "stop_failed",
    "sync_failed",
    "usb_absent",
    "invalid_connection_config",
}


def status_fresh(data):
    """Idle mount snapshots have a two-second heartbeat."""
    try:
        return isinstance(data, dict) and 0 <= time.time() - float(data["updated"]) < 5
    except (ValueError, TypeError, KeyError):
        return False


def mount_ready(mount):
    state = str(mount.get("state", ""))
    return (
        mount.get("connection_established") is True
        and mount.get("mount_connected", True) is True
        and state not in INDI_PROBLEM_STATES
        and state
        not in {"", "idle", "connecting", "recovering", "unknown", "stopped_service"}
        and not state.endswith("_failed")
        and not mount.get("sync_fault_recovery_pending")
    )
