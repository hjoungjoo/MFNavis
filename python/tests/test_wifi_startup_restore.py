"""Exercise startup reconciliation through the NetworkManager command boundary."""

import subprocess
from types import SimpleNamespace

import pytest

from PiFinder import sys_utils

pytestmark = pytest.mark.unit
SECURITY = "802-11-wireless-security."
BAND = "802-11-wireless.band"
CHANNEL = "802-11-wireless.channel"
AUTO = "connection.autoconnect"
PRIORITY = "connection.autoconnect-priority"


def profile(ssid, *, name=None, interface="wlan0", mode="infrastructure", **settings):
    values = dict.fromkeys(sys_utils.NM_WIFI_PROFILE_FIELDS, "")
    values.update(
        {
            "connection.id": name or f"MFNavis {ssid}",
            "connection.interface-name": interface,
            "802-11-wireless.mode": mode,
            "802-11-wireless.ssid": ssid,
            AUTO: "yes",
            PRIORITY: "0",
            CHANNEL: "0",
            **settings,
        }
    )
    return values


@pytest.fixture
def wifi(monkeypatch, tmp_path):
    path = tmp_path / "wpa_supplicant.conf"
    path.write_text(
        'network={\nssid="Home"\nkey_mgmt=WPA-PSK\npsk="fixture-secret"\npriority=5\n}\n'
        'network={\nssid="Field"\nkey_mgmt=NONE\npriority=1\n}\n'
    )
    monkeypatch.setattr(sys_utils, "WPA_SUPPLICANT_PATH", str(path))
    monkeypatch.setattr(sys_utils, "BOOT_WPA_SUPPLICANT_PATHS", [])
    network = sys_utils.Network.__new__(sys_utils.Network)
    network._wifi_mode = sys_utils.WIFI_MODE_APSTA
    network.sta_dirty = False
    profiles, writes = {}, []
    monkeypatch.setattr(network, "get_sta_band_preference", lambda: "5")
    monkeypatch.setattr(sys_utils.Network, "_networkmanager_active", lambda: True)

    def nmcli(args, *, read_only=False):
        if read_only:
            if args[-1] == "show":
                # An Ethernet profile is also present on the device.
                rows = ["wired:ethernet", *(f"{uuid}:wifi" for uuid in profiles)]
                return subprocess.CompletedProcess(args, 0, "\n".join(rows))
            assert args[:2] == ["--show-secrets", "-t"]
            fields = args[args.index("-f") + 1].split(",")
            values = profiles[args[-1]]
            rows = [
                f"{key}:{values[key]}"
                for key in fields
                if not key.startswith(SECURITY) or values[SECURITY + "key-mgmt"]
            ]
            return subprocess.CompletedProcess(args, 0, "\n".join(rows) + "\n")

        writes.append(args[:4])
        if args[1] == "add":
            ssid = args[args.index("ssid") + 1]
            values = profile(ssid)
            profiles[f"added-{ssid}"] = values
            options = args[args.index("ssid") + 2 :]
        elif args[1] == "modify":
            values = profiles[args[3]]
            options = args[4:]
        else:
            assert args[1:3] == ["delete", "uuid"]
            del profiles[args[3]]
            return subprocess.CompletedProcess(args, 0)
        for key, value in zip(options[::2], options[1::2]):
            if key == "remove":
                assert value == "802-11-wireless-security"
                for field in values:
                    if field.startswith(SECURITY):
                        values[field] = ""
            else:
                values[key] = value
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(sys_utils.Network, "_nmcli", nmcli)
    return network, path, profiles, writes


def test_updates_existing_adds_missing_and_removes_obsolete(wifi):
    network, _, profiles, writes = wifi
    profiles.update(
        home=profile(
            "Home",
            **{
                AUTO: "no",
                BAND: "bg",
                CHANNEL: "1",
                SECURITY + "key-mgmt": "wpa-psk",
                SECURITY + "psk": "old-fixture-password",
            },
        ),
        duplicate=profile("Home"),
        stale=profile("Stale"),
        other=profile("Other", name="Independent Wi-Fi"),
        hotspot=profile("Hotspot", mode="ap"),
        usb=profile("USB", interface="wlan1"),
    )
    assert network.restore_saved_wifi_profiles() == 4
    assert set(profiles) == {"home", "added-Field", "other", "hotspot", "usb"}
    assert profiles["home"][SECURITY + "psk"] == "fixture-secret"
    assert profiles["home"][PRIORITY] == "5"
    assert profiles["home"][AUTO] == "yes"
    assert profiles["home"][BAND] == "a"
    assert profiles["home"][CHANNEL] == ""
    assert profiles["added-Field"][PRIORITY] == "1"
    assert writes == [
        ["con", "modify", "uuid", "home"],
        ["con", "add", "type", "wifi"],
        ["con", "delete", "uuid", "duplicate"],
        ["con", "delete", "uuid", "stale"],
    ]
    writes.clear()
    assert network.restore_saved_wifi_profiles() == 0
    assert not writes


def test_hidden_existing_psk_and_security_change_are_reconciled(wifi):
    network, _, profiles, _ = wifi
    profiles["home"] = profile("Home", **{SECURITY + "key-mgmt": "wpa-psk"})
    profiles["field"] = profile(
        "Field",
        name="netplan-Field",
        interface="",
        **{SECURITY + "key-mgmt": "wpa-psk", SECURITY + "psk": "old-password"},
    )
    assert network.restore_saved_wifi_profiles() == 2
    assert set(profiles) == {"home", "field"}
    assert profiles["home"][SECURITY + "psk"] == "fixture-secret"
    assert profiles["field"][SECURITY + "key-mgmt"] == ""
    assert profiles["field"][SECURITY + "psk"] == ""


def test_empty_saved_list_only_removes_managed_profiles(wifi):
    network, path, profiles, _ = wifi
    path.write_text("# No saved networks\n")
    profiles["stale"] = profile("Stale")
    profiles["manual"] = profile("Manual", name="Manual")
    network._wifi_networks = [
        {"ssid": "Stale"}
    ]  # Last loaded UI list is not authoritative.
    assert network.restore_saved_wifi_profiles() == 1
    assert set(profiles) == {"manual"}


@pytest.mark.parametrize("skip", ["ap", "missing", "inactive"])
def test_startup_skips_when_not_applicable(wifi, monkeypatch, skip):
    network, path, profiles, writes = wifi
    profiles["stale"] = profile("Stale")
    if skip == "ap":
        network._wifi_mode = sys_utils.WIFI_MODE_AP
    elif skip == "missing":
        path.unlink()
    else:
        monkeypatch.setattr(sys_utils.Network, "_networkmanager_active", lambda: False)
    assert network.restore_saved_wifi_profiles() == 0
    assert not writes


def test_failed_profile_read_does_not_modify_anything(wifi, monkeypatch, caplog):
    network, _, _, writes = wifi

    def fail(**kwargs):
        raise OSError("fixture-secret")

    monkeypatch.setattr(sys_utils.Network, "_networkmanager_wifi_profiles", fail)
    assert network.restore_saved_wifi_profiles() == 0
    assert not writes
    assert network.sta_dirty
    assert "fixture-secret" not in caplog.text


@pytest.mark.parametrize(
    "invalid",
    [
        'network={\nssid="broken"\n',
        'network={\nssid="Enterprise"\nkey_mgmt=WPA-EAP\n}\n',
        'network={\nssid="Secured"\nkey_mgmt=WPA-PSK\n}\n',
    ],
)
def test_invalid_saved_file_cannot_delete_or_provision_profiles(wifi, invalid):
    network, path, profiles, writes = wifi
    profiles["stale"] = profile("Stale")
    with path.open("a") as saved:
        saved.write(invalid)
    assert network.restore_saved_wifi_profiles() == 0
    assert not writes
    assert network.sta_dirty


def test_partial_failure_leaves_stale_profiles_until_successful_retry(
    wifi, monkeypatch
):
    network, _, profiles, _ = wifi
    profiles["stale"] = profile("Stale")
    nmcli = sys_utils.Network._nmcli

    def fail(args, **kwargs):
        if args[:2] == ["con", "add"] and "Field" in args:
            return subprocess.CompletedProcess(args, 1)
        return nmcli(args, **kwargs)

    monkeypatch.setattr(sys_utils.Network, "_nmcli", fail)
    assert network.restore_saved_wifi_profiles() == 1
    assert set(profiles) == {"stale", "added-Home"}
    assert network.sta_dirty
    monkeypatch.setattr(sys_utils.Network, "_nmcli", nmcli)
    assert network.restore_saved_wifi_profiles() == 2
    assert set(profiles) == {"added-Home", "added-Field"}
    assert not network.sta_dirty


def test_saved_quotes_and_backslashes_round_trip(wifi):
    network, path, profiles, _ = wifi
    path.write_text(
        r"network = { # saved"
        "\n"
        r'ssid = "Lab: \"North\"" # comment'
        "\n"
        r'psk = "quoted\"slash\\password"'
        "\n"
        "}\n"
    )
    assert network.restore_saved_wifi_profiles() == 1
    assert profiles['added-Lab: "North"'][SECURITY + "psk"] == 'quoted"slash\\password'


def test_web_service_start_runs_reconciliation_before_serving(monkeypatch):
    from PiFinder import server

    instance = server.Server.__new__(server.Server)
    calls = []
    instance.network = SimpleNamespace(
        restore_saved_wifi_profiles=lambda: calls.append("sync")
    )
    instance.app = object()
    monkeypatch.setattr(
        server, "waitress_serve", lambda *a, **kw: calls.append("serve")
    )
    instance.run()
    assert calls == ["sync", "serve"]
