"""Shared snapshot checks for keypad input and the position server."""

import time

GOTO_SLEW_STATES = {"slewing", "refine_wait", "refine_sent"}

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


def mount_uses_catalog_coordinates(metadata):
    """MFNavis syncs in catalog axes, while native LX200 uses date axes."""
    sync = metadata.get("coordinate_sync")
    return isinstance(sync, dict) and sync.get("origin") in {
        "pifinder_goto",
        "pifinder_final_sync",
        "imu_goto_fallback",
        "tracking_recovery",
    }


def goto_readback_active(metadata, timestamp, last_solve_success):
    """Use a live position during GoTo and briefly until a post-stop solve.

    Callers must also check that the mount sample is valid and aligned.
    """
    if not status_fresh({"updated": timestamp}):
        return False
    if metadata.get("manual_motion_direction") or metadata.get("mount_motion_type") in {
        "manual",
        "guide_correction",
        "backlash_auto",
    }:
        return False
    try:
        received = float(metadata.get("position_received_monotonic"))
        if not (received > 0 and 0 <= time.monotonic() - received < 5):
            return False
        if (
            metadata.get("goto_motion_active")
            or metadata.get("state") in GOTO_SLEW_STATES
        ):
            return True
        completed = float(metadata.get("goto_completed_wall"))
        return (
            completed > 0
            and 0 <= time.time() - completed < 5
            and (last_solve_success is None or float(last_solve_success) < completed)
        )
    except (TypeError, ValueError):
        return False
