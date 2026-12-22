from typing import Any
from PiFinder.obj_types import OBJ_TYPES
from PiFinder.ui.timeentry import UITimeEntry
from PiFinder.ui.text_menu import UITextMenu
from PiFinder.ui.quick_setup import UIQuickSetup
from PiFinder.ui.lens_measurement import UILensMenu
from PiFinder.ui.object_list import UIObjectList
from PiFinder.ui.status import UIStatus
from PiFinder.ui.console import UIConsole
from PiFinder.ui.software import UISoftware
from PiFinder.ui.gpsstatus import UIGPSStatus
from PiFinder.ui.gps_time_sync_status import UIGPSTimeSyncStatus
from PiFinder.ui.chart import UIChart
from PiFinder.ui.align import UIAlign
from PiFinder.ui.align_daytime import UIAlignDaytime
from PiFinder.ui.polar_align import UIPolarAlign
from PiFinder.ui.textentry import UITextEntry
from PiFinder.ui.preview import UIPreview
from PiFinder.ui.sqm import UISQM
from PiFinder.ui.equipment import UIEquipment
from PiFinder.ui.location_list import UILocationList
from PiFinder.ui.obs_list import UIObsList
from PiFinder.ui.locationentry import UILocationEntry
from PiFinder.ui.radec_entry import UIRADecEntry
from PiFinder.ui.telemetry_list import UITelemetryList
from PiFinder.ui.bluetooth_keyboard import UIBluetoothKeyboard
from PiFinder.ui.joystick import UIJoystick
from PiFinder.ui.keyboard_mapping import UIKeyboardMapping
from PiFinder.ui.indi import (
    UIIndiBacklash,
    UIIndiGuide,
    UIIndiMultiPointAlign,
    UIIndiStatus,
)
import PiFinder.ui.callbacks as callbacks


# override locally the gettext marker function, i.e. the strings are not translated on load, but extracted. CHECK END OF FILE
def _(key: str) -> Any:
    return key


s = _("Language: de")  # this way ruff lint and mypy type_hints warnings are silenced
s = _("Language: en")
s = _("Language: es")
s = _("Language: fr")
s = _("Language: ko")
s = _("Language: zh")
s = s
del s

pifinder_menu = {
    "name": "MFNavis",
    "class": UITextMenu,
    "select": "single",
    "start_index": 2,
    "items": [
        {
            "name": _("Start"),
            "class": UITextMenu,
            "select": "single",
            "items": [
                {
                    "name": _("Focus"),
                    "class": UIPreview,
                },
                {
                    "name": _("Align"),
                    "class": UIAlign,
                    "label": "align",
                    "stateful": True,
                    "preload": True,
                },
                {
                    "name": _("Align (Day)"),
                    "class": UIAlignDaytime,
                    "stateful": True,
                    "preload": True,
                },
                {
                    "name": _("GPS Status"),
                    "class": UIGPSStatus,
                },
                {
                    "name": _("INDI"),
                    "class": UITextMenu,
                    "select": "single",
                    # Pruned by dyn_menu_indi() unless Mount Control is on.
                    "label": "indi_actions",
                    "items": [
                        {
                            "name": _("STATUS"),
                            "class": UIIndiStatus,
                        },
                        {
                            "name": _("INIT"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Connect"),
                                    "callback": callbacks.indi_init,
                                },
                                {
                                    "name": _("Set Location"),
                                    "callback": callbacks.indi_sync_location_time,
                                },
                                {
                                    "name": _("Reset Pointing"),
                                    "callback": callbacks.reset_pointing,
                                },
                                {
                                    "name": _("Park"),
                                    "callback": callbacks.indi_park,
                                },
                                {
                                    "name": _("Unpark"),
                                    "callback": callbacks.indi_unpark,
                                },
                                {
                                    "name": _("Set Home"),
                                    "callback": callbacks.indi_set_home,
                                },
                                {
                                    "name": _("Return Home"),
                                    "callback": callbacks.indi_return_home,
                                },
                                {
                                    "name": _("Set-Park"),
                                    "callback": callbacks.indi_set_park,
                                },
                                {
                                    "name": _("Restart INDI"),
                                    "callback": callbacks.indi_restart_driver,
                                },
                            ],
                        },
                        {
                            "name": _("Guide"),
                            "class": UIIndiGuide,
                        },
                    ],
                },
            ],
        },
        {
            "name": _("Chart"),
            "class": UIChart,
            "stateful": True,
            "preload": True,
        },
        {
            "name": _("Objects"),
            "class": UITextMenu,
            "select": "single",
            "items": [
                {
                    "name": _("All Filtered"),
                    "class": UIObjectList,
                    "objects": "catalogs.filtered",
                },
                {
                    "name": _("By Catalog"),
                    "class": UITextMenu,
                    "select": "single",
                    "items": [
                        {
                            "name": _("Planets"),
                            "class": UIObjectList,
                            "objects": "catalog",
                            "value": "PL",
                        },
                        {
                            "name": _("Comets"),
                            "class": UIObjectList,
                            "objects": "catalog",
                            "value": "CM",
                        },
                        {
                            "name": _("NGC"),
                            "class": UIObjectList,
                            "objects": "catalog",
                            "value": "NGC",
                        },
                        {
                            "name": _("Messier"),
                            "class": UIObjectList,
                            "objects": "catalog",
                            "value": "M",
                        },
                        {
                            "name": _("DSO..."),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Abell Pn"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Abl",
                                },
                                {
                                    "name": _("Arp Galaxies"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Arp",
                                },
                                {
                                    "name": _("Barnard"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "B",
                                },
                                {
                                    "name": _("Caldwell"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "C",
                                },
                                {
                                    "name": _("Collinder"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Col",
                                },
                                {
                                    "name": _("E.G. Globs"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "EGC",
                                },
                                {
                                    "name": _("Harris Globs"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Har",
                                },
                                {
                                    "name": _("Herschel 400"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "H",
                                },
                                {
                                    "name": _("IC"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "IC",
                                },
                                {
                                    "name": _("Lynga Opn Cl"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Lyn",
                                },
                                {
                                    "name": _("Messier"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "M",
                                },
                                {
                                    "name": _("NGC"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "NGC",
                                },
                                {
                                    "name": _("Sharpless"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Sh2",
                                },
                                {
                                    "name": _("TAAS 200"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Ta2",
                                },
                            ],
                        },
                        {
                            "name": _("Stars..."),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Bright Named"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Str",
                                },
                                {
                                    "name": _("Named Stars"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Nam",
                                },
                                {
                                    "name": _("SAC Doubles"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "SaM",
                                },
                                {
                                    "name": _("SAC Asterisms"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "SaA",
                                },
                                {
                                    "name": _("SAC Red Stars"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "SaR",
                                },
                                {
                                    "name": _("RASC Doubles"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "RDS",
                                },
                                {
                                    "name": _("WDS Doubles"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "WDS",
                                },
                                {
                                    "name": _("TLK 90 Variables"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "TLK",
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Recent"),
                    "class": UIObjectList,
                    "objects": "recent",
                    "label": "recent",
                },
                {
                    "name": _("Obs Lists"),
                    "class": UIObsList,
                },
                {
                    "name": _("Custom"),
                    "class": UIRADecEntry,
                    "custom_callback": callbacks.handle_radec_entry,
                },
                {
                    "name": _("Name Search"),
                    "class": UITextEntry,
                },
                {
                    "name": _("Set Filters"),
                    "class": UITextMenu,
                    "select": "single",
                    "label": "filter_options",
                    "items": [
                        {
                            "name": _("Reset All"),
                            "class": UITextMenu,
                            "select": "Single",
                            "items": [
                                {
                                    "name": _("Confirm"),
                                    "callback": callbacks.reset_filters,
                                },
                                {"name": _("Cancel"), "callback": callbacks.go_back},
                            ],
                        },
                        {
                            "name": _("Catalogs"),
                            "class": UITextMenu,
                            "select": "multi",
                            "config_option": "filter.selected_catalogs",
                            "items": [
                                {
                                    "name": _("Planets"),
                                    "value": "PL",
                                },
                                {
                                    "name": _("Comets"),
                                    "value": "CM",
                                },
                                {
                                    "name": _("NGC"),
                                    "value": "NGC",
                                },
                                {
                                    "name": _("Messier"),
                                    "value": "M",
                                },
                                {
                                    "name": _("DSO..."),
                                    "class": UITextMenu,
                                    "select": "multi",
                                    "config_option": "filter.selected_catalogs",
                                    "items": [
                                        {
                                            "name": _("Abell Pn"),
                                            "value": "Abl",
                                        },
                                        {
                                            "name": _("Arp Galaxies"),
                                            "value": "Arp",
                                        },
                                        {
                                            "name": _("Barnard"),
                                            "value": "B",
                                        },
                                        {
                                            "name": _("Caldwell"),
                                            "value": "C",
                                        },
                                        {
                                            "name": _("Collinder"),
                                            "value": "Col",
                                        },
                                        {
                                            "name": _("E.G. Globs"),
                                            "value": "EGC",
                                        },
                                        {
                                            "name": _("Harris Globs"),
                                            "value": "Har",
                                        },
                                        {
                                            "name": _("Herschel 400"),
                                            "value": "H",
                                        },
                                        {
                                            "name": _("IC"),
                                            "value": "IC",
                                        },
                                        {
                                            "name": _("Lynga Opn Cl"),
                                            "value": "Lyn",
                                        },
                                        {
                                            "name": _("Messier"),
                                            "value": "M",
                                        },
                                        {
                                            "name": _("NGC"),
                                            "value": "NGC",
                                        },
                                        {
                                            "name": _("Sharpless"),
                                            "value": "Sh2",
                                        },
                                        {
                                            "name": _("TAAS 200"),
                                            "value": "Ta2",
                                        },
                                    ],
                                },
                                {
                                    "name": _("Stars..."),
                                    "class": UITextMenu,
                                    "select": "multi",
                                    "config_option": "filter.selected_catalogs",
                                    "items": [
                                        {
                                            "name": _("Bright Named"),
                                            "value": "Str",
                                        },
                                        {
                                            "name": _("Named Stars"),
                                            "value": "Nam",
                                        },
                                        {
                                            "name": _("SAC Doubles"),
                                            "value": "SaM",
                                        },
                                        {
                                            "name": _("SAC Asterisms"),
                                            "value": "SaA",
                                        },
                                        {
                                            "name": _("SAC Red Stars"),
                                            "value": "SaR",
                                        },
                                        {
                                            "name": _("RASC Doubles"),
                                            "value": "RDS",
                                        },
                                        {
                                            "name": _("TLK 90 Variables"),
                                            "value": "TLK",
                                        },
                                    ],
                                },
                            ],
                        },
                        {
                            "name": _("Type"),
                            "class": UITextMenu,
                            "select": "multi",
                            "config_option": "filter.object_types",
                            # Items are generated from the single OBJ_TYPES source
                            # so the code set and labels can't drift. Labels are
                            # the English msgids (extracted via obj_types.py) and
                            # translated at render time by UITextMenu.
                            "items": [
                                {"name": label, "value": code}
                                for code, label in OBJ_TYPES.items()
                            ],
                        },
                        {
                            "name": _("Altitude"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "filter.altitude",
                            "items": [
                                {
                                    "name": _("None"),
                                    "value": -1,
                                },
                                {
                                    "name": "0",
                                    "value": 0,
                                },
                                {
                                    "name": "10",
                                    "value": 10,
                                },
                                {
                                    "name": "20",
                                    "value": 20,
                                },
                                {
                                    "name": "30",
                                    "value": 30,
                                },
                                {
                                    "name": "40",
                                    "value": 40,
                                },
                            ],
                        },
                        {
                            "name": _("Magnitude"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "filter.magnitude",
                            "items": [
                                {
                                    "name": _("None"),
                                    "value": -1,
                                },
                                {
                                    "name": "6",
                                    "value": 6,
                                },
                                {
                                    "name": "7",
                                    "value": 7,
                                },
                                {
                                    "name": "8",
                                    "value": 8,
                                },
                                {
                                    "name": "9",
                                    "value": 9,
                                },
                                {
                                    "name": "10",
                                    "value": 10,
                                },
                                {
                                    "name": "11",
                                    "value": 11,
                                },
                                {
                                    "name": "12",
                                    "value": 12,
                                },
                                {
                                    "name": "13",
                                    "value": 13,
                                },
                                {
                                    "name": "14",
                                    "value": 14,
                                },
                                {
                                    "name": "15",
                                    "value": 15,
                                },
                            ],
                        },
                        {
                            "name": _("Observed"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "filter.observed",
                            "items": [
                                {
                                    "name": _("Any"),
                                    "value": "Any",
                                },
                                {
                                    "name": _("Observed"),
                                    "value": "Yes",
                                },
                                {
                                    "name": _("Not Observed"),
                                    "value": "No",
                                },
                            ],
                        },
                    ],
                },
            ],
        },
        {
            "name": "SQM",
            "class": UISQM,
        },
        {
            "name": _("Settings"),
            "class": UITextMenu,
            "select": "single",
            "items": [
                {"name": _("Quick"), "class": UIQuickSetup},
                {
                    "name": _("Display"),
                    "class": UITextMenu,
                    "select": "single",
                    "show_values": True,
                    "items": [
                        {
                            "name": _("Theme"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "display_theme",
                            "post_callback": callbacks.apply_lcd_theme,
                            "items": [
                                {"name": _("Night"), "value": "Night"},
                                {"name": _("Red"), "value": "Red"},
                                {"name": _("White"), "value": "White"},
                                {"name": _("Gray"), "value": "Gray"},
                            ],
                        },
                        {
                            "name": _("Soft IR Cut"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "soft_ir_cut",
                            "post_callback": callbacks.apply_lcd_theme,
                            "items": [
                                {"name": _("Off"), "value": False},
                                {"name": _("On"), "value": True},
                            ],
                        },
                        {
                            "name": _("Key Light"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "keypad_brightness",
                            "post_callback": callbacks.apply_brightness,
                            "items": [
                                {
                                    "name": "-4",
                                    "value": "-4",
                                },
                                {
                                    "name": "-3",
                                    "value": "-3",
                                },
                                {
                                    "name": "-2",
                                    "value": "-2",
                                },
                                {
                                    "name": "-1",
                                    "value": "-1",
                                },
                                {
                                    "name": "0",
                                    "value": "0",
                                },
                                {
                                    "name": "1",
                                    "value": "+1",
                                },
                                {
                                    "name": "2",
                                    "value": "+2",
                                },
                                {
                                    "name": "3",
                                    "value": "+3",
                                },
                            ],
                        },
                        {
                            "name": _("OLED Bright"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "display_brightness",
                            "post_callback": callbacks.apply_brightness,
                            "items": [
                                {"name": str(level), "value": level}
                                for level in (
                                    8,
                                    16,
                                    32,
                                    64,
                                    96,
                                    128,
                                    160,
                                    192,
                                    224,
                                    255,
                                )
                            ],
                        },
                        {
                            "name": _("Dim After"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "sleep_timeout",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "Off",
                                },
                                {
                                    "name": "10s",
                                    "value": "10s",
                                },
                                {
                                    "name": "20s",
                                    "value": "20s",
                                },
                                {
                                    "name": "30s",
                                    "value": "30s",
                                },
                                {
                                    "name": "1m",
                                    "value": "1m",
                                },
                                {
                                    "name": "2m",
                                    "value": "2m",
                                },
                            ],
                        },
                        {
                            "name": _("Menu Anim"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "menu_anim_speed",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": 0,
                                },
                                {
                                    "name": _("Fast"),
                                    "value": 0.05,
                                },
                                {
                                    "name": _("Medium"),
                                    "value": 0.1,
                                },
                                {
                                    "name": _("Slow"),
                                    "value": 0.2,
                                },
                            ],
                        },
                        {
                            "name": _("Scroll Speed"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "text_scroll_speed",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "Off",
                                },
                                {
                                    "name": _("Fast"),
                                    "value": "Fast",
                                },
                                {
                                    "name": _("Medium"),
                                    "value": "Med",
                                },
                                {
                                    "name": _("Slow"),
                                    "value": "Slow",
                                },
                            ],
                        },
                        {
                            "restart": "language",
                            "name": _("Language"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "language",
                            "post_callback": callbacks.switch_language,
                            "items": [
                                {
                                    "name": _("English"),
                                    "value": "en",
                                },
                                {
                                    "name": _("German"),
                                    "value": "de",
                                },
                                {
                                    "name": _("French"),
                                    "value": "fr",
                                },
                                {
                                    "name": _("Spanish"),
                                    "value": "es",
                                },
                                {
                                    "name": _("Korean"),
                                    "value": "ko",
                                },
                                {
                                    "name": _("Chinese"),
                                    "value": "zh",
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Chart & View"),
                    "class": UITextMenu,
                    "select": "single",
                    "show_values": True,
                    "label": "chart_settings",
                    "items": [
                        {
                            # TRANSLATORS: chart setting — names the object
                            # nearest the middle of the chart
                            "name": _("Center Object"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_center_object",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "Off",
                                },
                                {
                                    "name": _("On"),
                                    "value": "On",
                                },
                            ],
                        },
                        {
                            "name": _("Object Image"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("NSEW Labels"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "image_nsew",
                                    "items": [
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                    ],
                                },
                                {
                                    "name": _("Object Size"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "image_bbox",
                                    "items": [
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                    ],
                                },
                            ],
                        },
                        {
                            "name": _("Coordinates"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_coord_sys",
                            "items": [
                                {
                                    "name": _("Horizontal"),
                                    "value": "horiz",
                                },
                                {
                                    "name": _("EQ (Auto)"),
                                    "value": "eq_auto",
                                },
                                {
                                    "name": _("EQ (North-up)"),
                                    "value": "eq_north_up",
                                },
                                {
                                    "name": _("EQ (South-up)"),
                                    "value": "eq_south_up",
                                },
                            ],
                        },
                        {
                            "name": _("Reticle"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_reticle",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": 0,
                                },
                                {
                                    "name": _("Low"),
                                    "value": 64,
                                },
                                {
                                    "name": _("Medium"),
                                    "value": 128,
                                },
                                {
                                    "name": _("High"),
                                    "value": 192,
                                },
                            ],
                        },
                        {
                            "name": _("Constellation"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_constellations",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": 0,
                                },
                                {
                                    "name": _("Low"),
                                    "value": 64,
                                },
                                {
                                    "name": _("Medium"),
                                    "value": 128,
                                },
                                {
                                    "name": _("High"),
                                    "value": 192,
                                },
                            ],
                        },
                        {
                            "name": _("DSO Display"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_dso",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": 0,
                                },
                                {
                                    "name": _("Low"),
                                    "value": 64,
                                },
                                {
                                    "name": _("Medium"),
                                    "value": 128,
                                },
                                {
                                    "name": _("High"),
                                    "value": 192,
                                },
                            ],
                        },
                        {
                            "name": _("RA/DEC Disp."),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_radec",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "Off",
                                },
                                {
                                    "name": _("HH:MM"),
                                    "value": "HH:MM",
                                },
                                {
                                    "name": _("Degrees"),
                                    "value": "Degr",
                                },
                            ],
                        },
                        {
                            "name": _("Az Arrows"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "pushto_az_arrows",
                            "label": "pushto_az_arrows",
                            "items": [
                                {
                                    "name": _("Default"),
                                    "value": "Default",
                                },
                                {
                                    "name": _("Reverse"),
                                    "value": "Reverse",
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Camera"),
                    "class": UITextMenu,
                    "select": "single",
                    "show_values": True,
                    "items": [
                        {
                            "name": _("Exposure"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "camera_exp",
                            "label": "camera_exposure",
                            "post_callback": callbacks.set_exposure,
                            "items": [
                                {
                                    "name": _("Auto"),
                                    "value": "auto_star",
                                    "name_suffix_callback": callbacks.get_camera_exposure_display,
                                },
                                {
                                    "name": _("0.025s"),
                                    "value": 25000,
                                },
                                {
                                    "name": _("0.05s"),
                                    "value": 50000,
                                },
                                {
                                    "name": _("0.1s"),
                                    "value": 100000,
                                },
                                {
                                    "name": _("0.2s"),
                                    "value": 200000,
                                },
                                {
                                    "name": _("0.4s"),
                                    "value": 400000,
                                },
                                {
                                    "name": _("0.8s"),
                                    "value": 800000,
                                },
                                {
                                    "name": _("1s"),
                                    "value": 1000000,
                                },
                            ],
                        },
                        {
                            "name": _("Gain"),
                            "class": UITextMenu,
                            "select": "single",
                            "label": "camera_gain",
                            "value_callback": callbacks.get_camera_gain_selection,
                            "post_callback": callbacks.set_gain,
                            "items": [
                                {
                                    "name": _("Profile"),
                                    "value": "profile",
                                    "name_suffix_callback": callbacks.get_camera_profile_gain_display,
                                },
                                {
                                    "name": _("1x"),
                                    "value": 1,
                                },
                                {
                                    "name": _("2x"),
                                    "value": 2,
                                },
                                {
                                    "name": _("4x"),
                                    "value": 4,
                                },
                                {
                                    "name": _("8x"),
                                    "value": 8,
                                },
                                {
                                    "name": _("12x"),
                                    "value": 12,
                                },
                                {
                                    "name": _("15x"),
                                    "value": 15,
                                },
                                {
                                    "name": _("16x"),
                                    "value": 16,
                                },
                                {
                                    "name": _("20x"),
                                    "value": 20,
                                },
                                {
                                    "name": _("22x"),
                                    "value": 22,
                                },
                                {
                                    "name": _("24x"),
                                    "value": 24,
                                },
                                {
                                    "name": _("30x"),
                                    "value": 30,
                                },
                            ],
                        },
                        {
                            "name": _("Lens"),
                            "class": UILensMenu,
                            "select": "single",
                            "config_option": "camera_lens",
                            "post_callback": callbacks.set_camera_lens,
                            "items": [
                                {
                                    "name": _("Auto (Measure)"),
                                    "value": "",
                                    "callback": callbacks.start_lens_measurement,
                                },
                                {
                                    "name": _("4mm"),
                                    "value": "4mm",
                                },
                                {
                                    "name": _("6mm"),
                                    "value": "6mm",
                                },
                                {
                                    "name": _("8mm"),
                                    "value": "8mm",
                                },
                                {
                                    "name": _("10mm"),
                                    "value": "10mm",
                                },
                                {
                                    "name": _("12mm"),
                                    "value": "12mm",
                                },
                                {
                                    "name": _("16mm"),
                                    "value": "16mm",
                                },
                                {
                                    "name": _("25mm"),
                                    "value": "25mm",
                                },
                                {
                                    "name": _("Manual (mm)"),
                                    "value": "manual",
                                    "callback": callbacks.edit_manual_lens_focal_length,
                                    "name_suffix_callback": callbacks.manual_lens_focal_length_suffix,
                                },
                            ],
                        },
                        {
                            "name": _("Distortion"),
                            "class": UITextMenu,
                            "select": "single",
                            "name_suffix_callback": callbacks.distortion_status_suffix,
                            "items": [
                                {
                                    "name": _("Status"),
                                    "callback": callbacks.show_distortion_status,
                                },
                                {
                                    "name": _("Measure Sky"),
                                    "callback": callbacks.start_distortion_calibration,
                                },
                                {
                                    "name": _("Cancel Measurement"),
                                    "callback": callbacks.cancel_distortion_calibration,
                                },
                                {
                                    "name": _("Reset"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "items": [
                                        {
                                            "name": _("Confirm"),
                                            "callback": callbacks.reset_distortion_calibration,
                                        },
                                        {
                                            "name": _("Cancel"),
                                            "callback": callbacks.go_back,
                                        },
                                    ],
                                },
                            ],
                        },
                        {
                            "restart": "system",
                            "name": _("Camera Type"),
                            "class": UITextMenu,
                            "select": "single",
                            "value_callback": callbacks.get_camera_type,
                            "items": [
                                {
                                    "name": _("IMX678 (Auto)"),
                                    "callback": callbacks.switch_cam_imx678,
                                    "value": "imx678",
                                },
                                {
                                    "name": _("v2 - imx477"),
                                    "callback": callbacks.switch_cam_imx477,
                                    "value": "imx477",
                                },
                                {
                                    "name": _("v3 - imx296 Mono"),
                                    "callback": callbacks.switch_cam_imx296_mono,
                                    "value": "imx296_mono",
                                },
                                {
                                    "name": _("v3 - imx296 Color"),
                                    "callback": callbacks.switch_cam_imx296_color,
                                    "value": "imx296_color",
                                },
                                {
                                    "name": _("v3 - imx462 Mono"),
                                    "callback": callbacks.switch_cam_imx462_mono,
                                    "value": "imx462_mono",
                                },
                                {
                                    "name": _("v3 - imx462 Color"),
                                    "callback": callbacks.switch_cam_imx462_color,
                                    "value": "imx462_color",
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Mount & GoTo"),
                    "class": UITextMenu,
                    "select": "single",
                    "show_values": True,
                    "items": [
                        {
                            "restart": "app",
                            "name": _("Mount Control"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "mount_control",
                            "post_callback": callbacks.mount_control_toggle,
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": False,
                                },
                                {
                                    "name": _("On"),
                                    "value": True,
                                },
                            ],
                        },
                        {
                            "restart": "app",
                            "name": _("Mount Type"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "mount_type",
                            "post_callback": callbacks.restart_pifinder,
                            "items": [
                                {
                                    "name": _("Alt/Az"),
                                    "value": "Alt/Az",
                                },
                                {
                                    "name": _("Equatorial"),
                                    "value": "EQ",
                                },
                            ],
                        },
                        {
                            "label": "indi_goto_type",
                            "name": _("GoTo Type"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "indi_goto_method",
                            "post_callback": callbacks.reload_config,
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "off",
                                },
                                {
                                    "name": _("INDI Mount"),
                                    "value": "indi_mount",
                                },
                                {
                                    "name": _("MFNavis"),
                                    "value": "mfnavis",
                                },
                            ],
                        },
                        {
                            "label": "indi_tracking",
                            "name": _("Track Guide"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "indi_tracking_guide_enabled",
                            "post_callback": callbacks.reload_config,
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": False,
                                },
                                {
                                    "name": _("On"),
                                    "value": True,
                                },
                            ],
                        },
                        {
                            "name": _("Guide Setup"),
                            "class": UITextMenu,
                            "select": "single",
                            "show_values": True,
                            "label": "indi_settings",
                            "items": [
                                {
                                    "name": _("GoTo Recovery"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "indi_tracking_guide_goto_recovery_enabled",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                    ],
                                },
                                {
                                    "name": _("Retry Angle"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "indi_tracking_guide_goto_threshold_deg",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {"name": "0.25°", "value": 0.25},
                                        {"name": "0.5°", "value": 0.5},
                                        {"name": "1°", "value": 1.0},
                                        {"name": "2°", "value": 2.0},
                                        {"name": "3°", "value": 3.0},
                                    ],
                                },
                                {
                                    "name": _("Retarget"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "indi_tracking_guide_manual_retarget_enabled",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                    ],
                                },
                                {
                                    "name": _("Max GoTos"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "indi_pifinder_goto_max_gotos",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {"name": "3", "value": 3},
                                        {"name": "5", "value": 5},
                                        {"name": "10", "value": 10},
                                        {"name": "15", "value": 15},
                                        {"name": "20", "value": 20},
                                    ],
                                },
                                {
                                    "name": _("Flip RA/Az"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "indi_guide_pulse_invert_we",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                    ],
                                },
                                {
                                    "name": _("Flip Dec/Alt"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "indi_guide_pulse_invert_ns",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                    ],
                                },
                            ],
                        },
                        {
                            "label": "indi_multi",
                            "name": _("Multi Align"),
                            "class": UIIndiMultiPointAlign,
                        },
                        {
                            "label": "indi_backlash",
                            "name": _("Backlash"),
                            "class": UIIndiBacklash,
                        },
                    ],
                },
                {
                    "name": _("Controls"),
                    "class": UITextMenu,
                    "select": "single",
                    "show_values": True,
                    "items": [
                        {
                            "name": _("Key Mapping"),
                            "class": UIKeyboardMapping,
                            "label": "keyboard_mapping_settings",
                        },
                        {
                            "name": _("Gamepad"),
                            "class": UIJoystick,
                            "label": "joystick_settings",
                        },
                        {
                            "name": _("Search Input"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "search_input_method",
                            "label": "search_input_method",
                            "items": [
                                {
                                    "name": _("Multi-Tap"),
                                    "value": "multi_tap",
                                },
                                {
                                    "name": _("T9"),
                                    "value": "t9",
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Connections"),
                    "class": UITextMenu,
                    "select": "single",
                    "show_values": True,
                    "items": [
                        {
                            "restart": "system",
                            "name": _("WiFi Mode"),
                            "class": UITextMenu,
                            "select": "single",
                            "value_callback": callbacks.get_wifi_mode,
                            "items": [
                                {
                                    "name": _("Client Mode"),
                                    "value": "Client",
                                    "callback": callbacks.go_wifi_cli,
                                },
                                {
                                    "name": _("AP Mode"),
                                    "value": "AP",
                                    "callback": callbacks.go_wifi_ap,
                                },
                                {
                                    "name": _("AP+STA Mode"),
                                    "value": "AP+STA",
                                    "callback": callbacks.go_wifi_apsta,
                                },
                            ],
                        },
                        {
                            "name": _("Bluetooth"),
                            "class": UIBluetoothKeyboard,
                            "label": "keyboard_settings",
                        },
                        {
                            # MF: reload the Wi-Fi driver after a BT-coex
                            # firmware wedge (STA/AP dead, restarts useless).
                            "name": _("WiFi Recover"),
                            "class": UITextMenu,
                            "select": "Single",
                            "label": "wifi_recover",
                            "items": [
                                {
                                    "name": _("Confirm"),
                                    "callback": callbacks.recover_wifi,
                                },
                                {"name": _("Cancel"), "callback": callbacks.go_back},
                            ],
                        },
                    ],
                },
                {
                    "name": _("Sensors"),
                    "class": UITextMenu,
                    "select": "single",
                    "show_values": True,
                    "items": [
                        {
                            "name": _("GPS Settings"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("GPS Type"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "gps_type",
                                    "restart": "app",
                                    "label": "gps_type",
                                    "post_callback": callbacks.restart_pifinder,
                                    "items": [
                                        {
                                            "name": _("UBlox"),
                                            "value": "ublox",
                                        },
                                        {
                                            "name": _("GPSD (generic)"),
                                            "value": "gpsd",
                                        },
                                    ],
                                },
                                {
                                    "name": _("GPS Baud Rate"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "gps_baud_rate",
                                    "label": "gps_baud_rate",
                                    "post_callback": callbacks.update_gpsd_baud_rate,
                                    "items": [
                                        {
                                            "name": _("9600 (standard)"),
                                            "value": 9600,
                                        },
                                        {
                                            "name": _("115200 (UBlox-10)"),
                                            "value": 115200,
                                        },
                                    ],
                                },
                                {
                                    "name": _("GPS Port"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "gps_port",
                                    "label": "gps_port",
                                    "post_callback": callbacks.update_gpsd_baud_rate,
                                    "items": [
                                        {
                                            "name": _("Auto"),
                                            "value": "auto",
                                        },
                                        {
                                            "name": _("ttyAMA1"),
                                            "value": "/dev/ttyAMA1",
                                        },
                                        {
                                            "name": _("ttyAMA2"),
                                            "value": "/dev/ttyAMA2",
                                        },
                                        {
                                            "name": _("ttyAMA3"),
                                            "value": "/dev/ttyAMA3",
                                        },
                                        {
                                            "name": _("serial0"),
                                            "value": "/dev/serial0",
                                        },
                                        {
                                            "name": _("ttyAMA0"),
                                            "value": "/dev/ttyAMA0",
                                        },
                                        {
                                            "name": _("ttyAMA10"),
                                            "value": "/dev/ttyAMA10",
                                        },
                                        {
                                            "name": _("ttyS0"),
                                            "value": "/dev/ttyS0",
                                        },
                                        {
                                            "name": _("ttyACM0"),
                                            "value": "/dev/ttyACM0",
                                        },
                                        {
                                            "name": _("ttyUSB0"),
                                            "value": "/dev/ttyUSB0",
                                        },
                                    ],
                                },
                            ],
                        },
                        {
                            "name": _("Time Sync"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Time Sync"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "time_sync_enabled",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                    ],
                                },
                                {
                                    "name": _("Chrony Source"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "chrony_time_sync",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                    ],
                                },
                                {
                                    "name": _("GPS Source"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "gps_time_sync",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                    ],
                                },
                                {
                                    "name": _("RTC Sync"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "rtc_sync",
                                    "post_callback": callbacks.reload_config,
                                    "items": [
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                    ],
                                },
                            ],
                        },
                        {
                            "name": _("IMU"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Sensitivity"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "imu_threshold_scale",
                                    "restart": "app",
                                    "post_callback": callbacks.restart_pifinder,
                                    "items": [
                                        {
                                            "name": _(
                                                "Off"
                                            ),  # TRANSLATORS: IMU sensitivity setting
                                            "value": 100,
                                        },
                                        {
                                            "name": _(
                                                "Very Low"
                                            ),  # TRANSLATORS: IMU sensitivity setting
                                            "value": 3,
                                        },
                                        {
                                            "name": _(
                                                "Low"
                                            ),  # TRANSLATORS: IMU sensitivity setting
                                            "value": 2,
                                        },
                                        {
                                            "name": _(
                                                "Medium"
                                            ),  # TRANSLATORS: IMU sensitivity setting
                                            "value": 1,
                                        },
                                        {
                                            "name": _(
                                                "High"
                                            ),  # TRANSLATORS: IMU sensitivity setting
                                            "value": 0.5,
                                        },
                                    ],
                                },
                                {
                                    "name": _("Compass"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "imu_use_magnetometer",
                                    "restart": "app",
                                    "post_callback": callbacks.restart_pifinder,
                                    "items": [
                                        {
                                            "name": _("Off"),
                                            "value": False,
                                        },
                                        {
                                            "name": _("On"),
                                            "value": True,
                                        },
                                    ],
                                },
                                {
                                    "name": _("Calibration"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "items": [
                                        {
                                            "name": _("Save"),
                                            "callback": callbacks.imu_save_calibration,
                                        },
                                        {
                                            "name": _("Load"),
                                            "callback": callbacks.imu_load_calibration,
                                        },
                                        {
                                            "name": _("Clear"),
                                            "callback": callbacks.imu_clear_calibration,
                                        },
                                    ],
                                },
                            ],
                        },
                        {
                            "restart": "app",
                            "name": _("Body Type"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "screen_direction",
                            "post_callback": callbacks.restart_pifinder,
                            "items": [
                                {
                                    "name": _("Left"),
                                    "value": "left",
                                },
                                {
                                    "name": _("Right"),
                                    "value": "right",
                                },
                                {
                                    "name": _("Straight"),
                                    "value": "straight",
                                },
                                {
                                    "name": _("Flat v3"),
                                    "value": "flat3",
                                },
                                {
                                    "name": _("Flat v2"),
                                    "value": "flat",
                                },
                                {
                                    "name": _("AS Bloom"),
                                    "value": "as_bloom",
                                },
                            ],
                        },
                    ],
                },
            ],
        },
        {
            "name": _("Tools"),
            "class": UITextMenu,
            "select": "single",
            "items": [
                {"name": _("Status"), "class": UIStatus},
                {"name": _("Equipment"), "class": UIEquipment, "label": "equipment"},
                {
                    "name": _("Place & Time"),
                    "class": UITextMenu,
                    "select": "single",
                    "items": [
                        {
                            "name": _("GPS Status"),
                            "class": UIGPSStatus,
                        },
                        {
                            "name": _("Time Sync"),
                            "class": UIGPSTimeSyncStatus,
                        },
                        {
                            "name": _("Set Location"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Enter Coords"),
                                    "class": UILocationEntry,
                                },
                                {
                                    "name": _("Load Location"),
                                    "class": UILocationList,
                                },
                                {
                                    "name": _("Save Location"),
                                    "callback": callbacks.save_location,
                                },
                            ],
                        },
                        {
                            "name": _("Set Time/Date"),
                            # UITimeEntry self-gates on a location fix (it needs
                            # the observer's zone); it shows a "set location
                            # first" notice and the user backs out. See ADR 0019.
                            "class": UITimeEntry,
                            "custom_callback": callbacks.set_time,
                        },
                        {"name": _("Reset Location"), "callback": callbacks.gps_reset},
                        {
                            "name": _("Reset Time/Date"),
                            "callback": callbacks.datetime_reset,
                        },
                    ],
                },
                {"name": _("Console"), "class": UIConsole},
                {"name": _("Software Upd"), "class": UISoftware},
                {"name": _("Test Mode"), "callback": callbacks.activate_debug},
                {
                    "name": _("Experimental"),
                    "class": UITextMenu,
                    "select": "Single",
                    "items": [
                        {
                            "name": _("Polar Align"),
                            "class": UIPolarAlign,
                            "stateful": True,
                        },
                        {
                            "name": _("Dev Tools"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Telemetry"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "items": [
                                        {
                                            "name": _("Record"),
                                            "class": UITextMenu,
                                            "select": "single",
                                            "config_option": "telemetry_record",
                                            "post_callback": callbacks.telemetry_record_toggle,
                                            "items": [
                                                {
                                                    "name": _("Off"),
                                                    "value": False,
                                                },
                                                {
                                                    "name": _("On"),
                                                    "value": True,
                                                },
                                            ],
                                        },
                                        {
                                            "name": _("Images"),
                                            "class": UITextMenu,
                                            "select": "single",
                                            "config_option": "telemetry_images",
                                            "items": [
                                                {
                                                    "name": _("Off"),
                                                    "value": False,
                                                },
                                                {
                                                    "name": _("On"),
                                                    "value": True,
                                                },
                                            ],
                                        },
                                        {
                                            "name": _("Load"),
                                            "class": UITelemetryList,
                                        },
                                    ],
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Power"),
                    "class": UITextMenu,
                    "select": "Single",
                    "label": "power",
                    "items": [
                        {
                            "name": _("Shutdown"),
                            "class": UITextMenu,
                            "select": "Single",
                            "label": "shutdown",
                            "items": [
                                {"name": _("Confirm"), "callback": callbacks.shutdown},
                                {"name": _("Cancel"), "callback": callbacks.go_back},
                            ],
                        },
                        {
                            "name": _("Restart"),
                            "class": UITextMenu,
                            "select": "Single",
                            "label": "restart",
                            "items": [
                                {
                                    "name": _("Confirm"),
                                    "callback": callbacks.restart_system,
                                },
                                {"name": _("Cancel"), "callback": callbacks.go_back},
                            ],
                        },
                    ],
                },
            ],
        },
    ],
}


# Resolve shared choices before dyn_menu_indi prunes inactive mount settings.
# Quick can enable mount control and configure GoTo within the same session.
_settings = next(item for item in pifinder_menu["items"] if item["name"] == "Settings")
QUICK_OPTIONS = {
    option["config_option"]: option
    for group in _settings["items"]
    for option in group.get("items", [])
    if "config_option" in option
}

del _
