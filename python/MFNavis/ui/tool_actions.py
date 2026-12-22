"""LCD Tools actions. The action screen is always entered on Cancel."""

import logging
from typing import TYPE_CHECKING

from PiFinder.board_config import A0_MODE
from PiFinder.power import guide_mode
from PiFinder.tools_settings import manage_preferences
from PiFinder.ui import callbacks
from PiFinder.ui.base import recent_status
from PiFinder.ui.text_menu import UITextMenu

if TYPE_CHECKING:
    from gettext import gettext as _

log = logging.getLogger(__name__)


def observing(ui):
    power = ui.shared_state.power_status()
    if not isinstance(power, dict):
        power = {}
    mount = recent_status("mount_control_status.json")
    guide = recent_status("indi_goto_guide_status.json")
    return bool(
        power.get("guide")
        or power.get("motion")
        or set(power.get("reasons", ()))
        & {"capture", "livecam", "tracking", "slew", "manual", "waiting"}
        or mount.get("tracking_enabled")
        or mount.get("mount_motion_active")
        or guide_mode(guide)
        or guide.get("phase") in ("slewing", "tracking", "correcting", "guiding")
    )


def require_idle(ui):
    if observing(ui):
        ui.message(_("Stop observing\nfirst"), 3)
        return False
    return True


def sleep(ui):
    if ui.config_object.get_option("board_mode") != A0_MODE:
        ui.message(_("Board only"))
        return
    state = ui.shared_state.power_status() or {}
    if state.get("guide") == "slew" or state.get("motion") in ("manual", "slew"):
        ui.message(_("Moving"))
        return
    ui.command_queues["ui_queue"].put("manual_sleep")


def confirm(name, action, **extra):
    return {
        "name": name,
        "class": UITextMenu,
        "select": "single",
        "tool_action": action,
        "items": [
            {"name": "Cancel", "callback": callbacks.go_back},
            {"name": "Confirm", "callback": execute},
        ],
        **extra,
    }


def test_label(ui):
    return " " + (
        _("On")
        if getattr(ui.config_object, "tools_test_mode", False) is True
        else _("Off")
    )


def execute(ui):
    spec = ui.item_definition
    action = spec["tool_action"]
    if action in ("shutdown", "reboot", "restart"):
        if not spec.get("busy_confirmed") and observing(ui):
            ui.add_to_stack(confirm(_("Observing!"), action, busy_confirmed=True))
            return
    elif action not in ("test_off", "backup") and not require_idle(ui):
        return
    cfg = ui.config_object
    try:
        if action in ("test_on", "test_off"):
            enabled = action == "test_on"
            ui.command_queues["camera"].put(
                "test_mode_on" if enabled else "test_mode_off"
            )
            cfg.tools_test_mode = enabled
            ui.remove_from_stack()
            ui.message(_("Test Mode") + "\n" + test_label(ui).strip())
            return
        if action in ("gps_reset", "time_reset"):
            ui.remove_from_stack()
            (
                callbacks.gps_reset
                if action == "gps_reset"
                else callbacks.datetime_reset
            )(ui)
            return
        if hasattr(cfg, "flush_saves"):
            cfg.flush_saves()
        if action in ("backup", "restore", "reset"):
            manage_preferences(cfg, action)
            if action == "backup":
                ui.remove_from_stack()
                ui.message(_("Backup saved"))
                return
            action = "restart"
        {
            "restart": callbacks.restart_pifinder,
            "reboot": callbacks.restart_system,
            "shutdown": callbacks.shutdown,
        }[action](ui)
    except FileNotFoundError:
        ui.message(_("File not found"), 3)
    except Exception:
        log.exception("LCD Tools action failed: %s", action)
        ui.message(_("Action failed"), 3)
