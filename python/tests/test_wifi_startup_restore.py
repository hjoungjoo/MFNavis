"""Recover the imported WPA-only installation without replacing existing profiles."""

from types import SimpleNamespace

import pytest

from PiFinder import sys_utils

pytestmark = pytest.mark.unit


@pytest.fixture
def wifi(monkeypatch):
    network = sys_utils.Network.__new__(sys_utils.Network)
    network._wifi_mode = sys_utils.WIFI_MODE_APSTA
    network.sta_dirty = False
    network._wifi_networks = [
        {"ssid": "Home", "key_mgmt": "WPA-PSK", "psk": "fixture-secret", "priority": 5},
        {"ssid": "Field", "key_mgmt": "NONE", "priority": 1},
    ]
    profiles, calls = [], []
    monkeypatch.setattr(network, "get_sta_band_preference", lambda: "5")
    monkeypatch.setattr(sys_utils.Network, "_networkmanager_active", lambda: True)
    monkeypatch.setattr(
        sys_utils.Network, "_networkmanager_wifi_profiles", lambda: profiles
    )

    def nmcli(args):
        calls.append(args)
        assert args[:2] == ["con", "add"]
        profiles.append(
            {"uuid": str(len(profiles)), "ssid": args[args.index("ssid") + 1]}
        )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(sys_utils.Network, "_nmcli", nmcli)
    return network, profiles, calls


def test_saved_credentials_band_and_priorities_restored_once(wifi):
    network, profiles, calls = wifi
    assert network.restore_saved_wifi_profiles() == 2
    assert [p["ssid"] for p in profiles] == ["Home", "Field"]
    assert calls[0][calls[0].index("wifi-sec.psk") + 1] == "fixture-secret"
    assert calls[0][calls[0].index("connection.autoconnect-priority") + 1] == "5"
    assert calls[0][calls[0].index("802-11-wireless.band") + 1] == "a"
    assert network.restore_saved_wifi_profiles() == 0
    assert len(calls) == 2


def test_existing_profiles_leave_pending_edits_untouched(wifi):
    network, profiles, calls = wifi
    profiles.append({"uuid": "existing", "ssid": "Unrelated"})
    assert network.restore_saved_wifi_profiles() == 0
    assert calls == []
    assert profiles == [{"uuid": "existing", "ssid": "Unrelated"}]


@pytest.mark.parametrize("skip", ["ap", "no-networks", "inactive"])
def test_non_sta_startup_is_not_provisioned(wifi, monkeypatch, skip):
    network, _profiles, calls = wifi
    if skip == "ap":
        network._wifi_mode = sys_utils.WIFI_MODE_AP
    elif skip == "no-networks":
        network._wifi_networks = []
    else:
        monkeypatch.setattr(sys_utils.Network, "_networkmanager_active", lambda: False)
    assert network.restore_saved_wifi_profiles() == 0
    assert calls == []


def test_profile_read_failure_does_not_mean_empty_list(wifi, monkeypatch, caplog):
    network, _profiles, calls = wifi

    def fail():
        raise OSError("fixture-secret")

    monkeypatch.setattr(sys_utils.Network, "_networkmanager_wifi_profiles", fail)
    assert network.restore_saved_wifi_profiles() == 0
    assert calls == []
    assert network.sta_dirty
    assert "fixture-secret" not in caplog.text


@pytest.mark.parametrize("security, psk", [("WPA-EAP", None), ("WPA-PSK", None)])
def test_invalid_security_never_creates_open_profile(wifi, security, psk):
    network, _profiles, calls = wifi
    network._wifi_networks[1].update(key_mgmt=security, psk=psk)
    assert network.restore_saved_wifi_profiles() == 0
    assert calls == []
    assert network.sta_dirty


def test_web_service_start_runs_recovery_before_serving(monkeypatch):
    from PiFinder import server

    instance = server.Server.__new__(server.Server)
    calls = []
    instance.network = SimpleNamespace(
        restore_saved_wifi_profiles=lambda: calls.append("restore")
    )
    instance.app = object()
    monkeypatch.setattr(
        server, "waitress_serve", lambda *a, **kw: calls.append("serve")
    )
    instance.run()
    assert calls == ["restore", "serve"]
