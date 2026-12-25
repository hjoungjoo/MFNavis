from __future__ import annotations
import PiFinder.i18n  # noqa: F401

from PiFinder.ui.gps_time_sync_status import UIGPSTimeSyncStatus
from PiFinder.ui import menu_structure


def _screen():
    return object.__new__(UIGPSTimeSyncStatus)


def _iter_menu_nodes(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _iter_menu_nodes(value)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_menu_nodes(item)


def test_gps_time_sync_status_menu_entry_exists():
    entries = [
        node
        for node in _iter_menu_nodes(menu_structure.pifinder_menu)
        if node.get("class") is UIGPSTimeSyncStatus
    ]

    assert len(entries) == 1
    assert entries[0]["name"] == "Sync Status"


def test_gps_time_sync_settings_menu_entries_exist():
    expected_options = {
        "time_sync_enabled",
        "chrony_time_sync",
        "gps_time_sync",
        "rtc_sync",
    }
    removed_options = {
        "time_sync_source_mode",
        "time_sync_clock_manager",
        "ntp_time_sync",
        "ntp_server",
        "software_pps",
    }
    entries = {
        node.get("config_option"): node
        for node in _iter_menu_nodes(menu_structure.pifinder_menu)
        if node.get("config_option") in expected_options | removed_options
    }

    assert set(entries) == expected_options

    for option in expected_options:
        node = entries[option]
        assert [item["value"] for item in node["items"]] == [False, True]
        assert node["items"][0]["name"] == "Off"
        assert node["items"][1]["name"] == "On"
        assert node["post_callback"] is menu_structure.callbacks.reload_config


def test_gps_time_sync_status_summary_lines():
    screen = _screen()
    status = {
        "state": "low_quality",
        "clock_manager": "chrony",
        "selected": None,
        "chrony": {
            "state": "stable",
            "reference_name": "121.134.215.104",
        },
        "latest": {
            "valid": False,
            "source": "GPS",
            "message_class": "NAV-PVT",
            "tAcc_ns": 4_294_967_295,
        },
        "rtc_sync": {"state": "disabled"},
    }
    helper = {"state": "idle"}

    lines = screen._summary_lines(status, helper, request_present=False)

    assert "State: low_quality" in lines
    assert "Clock: chrony" in lines
    assert "Selected: --" in lines
    assert "Chrony: stable" in lines
    assert "Ref: 121.134.215.104" in lines
    assert "GPS valid: No" in lines
    assert "Source: GPS NAV-PVT" in lines
    assert "RTC: disabled" in lines
    assert "Helper: idle" in lines
    assert "Request: No" in lines
    assert not any(line.startswith("NTP") for line in lines)
    assert not any(line.startswith("Sys") for line in lines)
    assert not any(line.startswith("PPS") for line in lines)


def test_gps_time_sync_status_detail_lines_include_helper_results():
    screen = _screen()
    status = {
        "state": "stable",
        "message": "Selected Chrony time source",
        "clock_manager": "chrony",
        "selected": {
            "source": "Chrony",
            "time": "2026-06-27T01:58:23+00:00",
        },
        "latest": {
            "gps_time": "2026-06-27T01:58:23+00:00",
            "age_seconds": 3.2,
            "valid": True,
            "tAcc_ns": 10_000,
            "offset_seconds": 0.1,
            "system_offset_seconds": 5.0,
        },
        "chrony": {
            "state": "stable",
            "reference_id": "7986D768 (121.134.215.104)",
            "reference_name": "121.134.215.104",
            "system_time_offset_seconds": 0.000058,
        },
        "samples": {"count": 5, "min_required": 5},
        "rtc_sync": {"state": "requested"},
    }
    helper = {
        "state": "completed",
        "effective_uid": 0,
        "message": "Time sync request processed",
        "results": {
            "rtc": {"state": "synced"},
        },
    }

    lines = screen._detail_lines(status, helper, request_present=True)

    assert "State: stable" in lines
    assert "Clock: chrony" in lines
    assert "Selected: Chrony" in lines
    assert "Sel time: 2026-06-27 01:58:23" in lines
    assert "GPS: 2026-06-27 01:58:23" in lines
    assert "Chrony: stable" in lines
    assert "Chrony ref: 121.134.215.104" in lines
    assert "Chrony off: 0ms" in lines
    assert "Valid: Yes" in lines
    assert "RTC req: requested" in lines
    assert "Helper: completed" in lines
    assert "Helper UID: 0" in lines
    assert "Req file: Yes" in lines
    assert "RTC result: synced" in lines
    assert not any(line.startswith("NTP") for line in lines)
    assert not any(line.startswith("Sys re") for line in lines)
