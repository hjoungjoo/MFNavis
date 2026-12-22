from __future__ import annotations
import pytest

import PiFinder.i18n  # noqa: F401
from PiFinder.ui import menu_structure


@pytest.mark.smoke
def test_menu_valid():
    assert type(menu_structure.pifinder_menu) is dict


@pytest.mark.smoke
def test_important_top_level_menu_entries_exist():
    """Test that important top-level menu entries exist."""
    menu = menu_structure.pifinder_menu
    menu_items = menu["items"]

    menu_names = [item["name"] for item in menu_items]

    assert "Start" in menu_names
    assert "Chart" in menu_names
    assert "Objects" in menu_names


@pytest.mark.smoke
def test_important_catalog_entries_exist():
    """Test that important catalog entries exist under Objects menu."""
    menu = menu_structure.pifinder_menu

    objects_menu = None
    for item in menu["items"]:
        if item["name"] == "Objects":
            objects_menu = item
            break

    assert objects_menu is not None, "Objects menu not found"

    by_catalog_menu = None
    for item in objects_menu["items"]:
        if item["name"] == "By Catalog":
            by_catalog_menu = item
            break

    assert by_catalog_menu is not None, "By Catalog menu not found"

    catalog_names = [item["name"] for item in by_catalog_menu["items"]]

    assert "Planets" in catalog_names
    assert "Comets" in catalog_names
    assert "NGC" in catalog_names
    assert "Messier" in catalog_names

    stars_menu = None
    for item in by_catalog_menu["items"]:
        if item["name"] == "Stars...":
            stars_menu = item
            break

    assert stars_menu is not None, "Stars menu not found"

    star_catalog_names = [item["name"] for item in stars_menu["items"]]

    assert "SAC Doubles" in star_catalog_names
    assert "RASC Doubles" in star_catalog_names


@pytest.mark.smoke
def test_status_and_restart_menu_entries_exist():
    """Test that Status and Restart menu entries exist."""
    menu = menu_structure.pifinder_menu

    tools_menu = None
    for item in menu["items"]:
        if item["name"] == "Tools":
            tools_menu = item
            break

    assert tools_menu is not None, "Tools menu not found"

    tools_menu_names = [item["name"] for item in tools_menu["items"]]

    assert "Status" in tools_menu_names

    power_menu = None
    for item in tools_menu["items"]:
        if item["name"] == "Power":
            power_menu = item
            break

    assert power_menu is not None, "Power menu not found"

    power_menu_names = [item["name"] for item in power_menu["items"]]

    assert power_menu_names == ["Sleep", "Restart App", "Reboot", "Shutdown"]
    assert tools_menu_names == [
        "Status",
        "Equipment",
        "Place & Time",
        "Polar Align",
        "Diagnostics",
        "System",
        "Power",
    ]
    for action in power_menu["items"][1:]:
        assert [option["name"] for option in action["items"]] == ["Cancel", "Confirm"]


@pytest.mark.smoke
def test_imu_settings_menu_entries_exist():
    """Test that IMU compass and calibration controls are discoverable."""
    menu = menu_structure.pifinder_menu
    settings_menu = None
    for item in menu["items"]:
        if item["name"] == "Settings":
            settings_menu = item
            break

    assert settings_menu is not None, "Settings menu not found"

    assert [entry["name"] for entry in settings_menu["items"]] == [
        "Quick",
        "Display",
        "Chart & View",
        "Camera",
        "Mount & GoTo",
        "Controls",
        "Connections",
        "Sensors",
    ]
    sensors = settings_menu["items"][-1]
    imu_menu = next(entry for entry in sensors["items"] if entry["name"] == "IMU")

    imu_menu_names = [item["name"] for item in imu_menu["items"]]
    assert "Sensitivity" in imu_menu_names
    assert "Compass" in imu_menu_names
    assert "Calibration" in imu_menu_names


@pytest.mark.smoke
def test_indi_settings_menu_entries_exist():
    menu = menu_structure.pifinder_menu
    settings_menu = next(item for item in menu["items"] if item["name"] == "Settings")
    setting_menu = next(
        item for item in settings_menu["items"] if item["name"] == "Mount & GoTo"
    )

    setting_names = [item["name"] for item in setting_menu["items"]]
    assert "Multi Align" in setting_names
    assert "Backlash" in setting_names


@pytest.mark.unit
def test_indi_menus_are_hidden_unless_mount_control_is_on():
    """
    The INDI menus track the Mount Control switch.

    Without it main.py never starts the mount-control process and every
    command answers "Mount Control Off", so the entries would be actions the
    hardware cannot carry out.

    Pruning must also be reversible: the menu tree is module-level state
    shared by every MenuManager in the process, so a prune that could not be
    undone would leave later managers -- and the UI sweep tests -- with a tree
    that quietly lost its INDI modules.
    """
    from PiFinder.ui import menu_manager

    class _Cfg:
        def __init__(self, enabled):
            self.enabled = enabled

        def get_option(self, key, default=None):
            return self.enabled if key == "mount_control" else default

    def present():
        return tuple(
            menu_manager.find_menu_by_label(label) is not None
            for label in menu_manager.INDI_MENU_LABELS
        )

    def start_menu_names():
        for item in menu_structure.pifinder_menu["items"]:
            if item["name"] == "Start":
                return [child["name"] for child in item["items"]]
        raise AssertionError("Start menu missing")

    original_order = start_menu_names()
    assert present() == (True,) * len(menu_manager.INDI_MENU_LABELS)

    try:
        menu_manager.dyn_menu_indi(_Cfg(False))
        assert present() == (False,) * len(menu_manager.INDI_MENU_LABELS)
        # Re-running must not prune anything else or lose the cached entries.
        menu_manager.dyn_menu_indi(_Cfg(False))
        assert present() == (False,) * len(menu_manager.INDI_MENU_LABELS)

        menu_manager.dyn_menu_indi(_Cfg(True))
        assert present() == (True,) * len(menu_manager.INDI_MENU_LABELS)
        menu_manager.dyn_menu_indi(_Cfg(True))
        assert present() == (True,) * len(menu_manager.INDI_MENU_LABELS)
        # Restored in place, not appended to the end.
        assert start_menu_names() == original_order
    finally:
        menu_manager.dyn_menu_indi(_Cfg(True))


@pytest.mark.unit
def test_mount_type_stays_visible_without_mount_control():
    """
    Mount Type is not INDI-only -- pos_server and telemetry read it with no
    mount attached -- so it must survive the INDI prune.
    """
    from PiFinder.ui import menu_manager

    class _Off:
        def get_option(self, key, default=None):
            return False if key == "mount_control" else default

    class _On:
        def get_option(self, key, default=None):
            return True if key == "mount_control" else default

    def settings_names():
        for item in menu_structure.pifinder_menu["items"]:
            if item["name"] == "Settings":
                mount = next(
                    entry for entry in item["items"] if entry["name"] == "Mount & GoTo"
                )
                return [child["name"] for child in mount["items"]]
        raise AssertionError("Settings menu missing")

    try:
        menu_manager.dyn_menu_indi(_Off())
        names = settings_names()
        assert names == ["Mount Control", "Mount Type"]
    finally:
        menu_manager.dyn_menu_indi(_On())
    assert settings_names() == [
        "Mount Control",
        "Mount Type",
        "GoTo Type",
        "Track Guide",
        "Guide Setup",
        "Multi Align",
        "Backlash",
    ]
