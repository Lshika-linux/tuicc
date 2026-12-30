"""Tests for the iwd and bluez connectivity backends' pure logic — both
talk to their daemon directly over D-Bus now (no CLI text to parse for
either), so what's tested here is the pure object-tree-parsing logic,
separate from the D-Bus I/O itself.
"""

import copy
import threading
import time
from types import SimpleNamespace

import pytest
from jeepney import HeaderFields

import tuicc.connectivity.bluez as bluez_module
import tuicc.connectivity.iwd as iwd_module
import tuicc.connectivity.networkmanager as nm_module
from tuicc.connectivity.util import DBusCallError
from tuicc.connectivity.iwd import (
    IwdBackend, find_station_path_in_objects, find_adapter_path_in_objects as iwd_find_adapter_path_in_objects,
    find_device_path_in_objects as iwd_find_device_path_in_objects,
    _signal_to_percent, _connect_succeeded, _build_adapter_info as iwd_build_adapter_info,
    _build_connection_diagnostics as iwd_build_connection_diagnostics,
)
from tuicc.connectivity.networkmanager import (
    NetworkManagerBackend, _nm_wifi_mode_label, _nm_device_state_label,
    _build_adapter_info as nm_build_adapter_info,
)
from tuicc.connectivity.bluez import (
    BluezBackend,
    adapter_to_power_on,
    find_adapter_path_in_objects,
    find_device_path_in_objects,
    find_devices_in_objects,
    _adapter_interface_name,
    _build_bluetooth_adapter_info,
)


# ---------- iwd: find_station_path_in_objects ----------

def test_find_station_path_finds_matching_object():
    objects = {
        "/net/connman/iwd/0": {"net.connman.iwd.Adapter": {}},
        "/net/connman/iwd/0/4": {
            "net.connman.iwd.Device": {},
            "net.connman.iwd.Station": {},
        },
    }

    assert find_station_path_in_objects(objects) == "/net/connman/iwd/0/4"


def test_find_station_path_no_station_returns_none():
    objects = {
        "/net/connman/iwd/0": {"net.connman.iwd.Adapter": {}},
    }

    assert find_station_path_in_objects(objects) is None


def test_find_station_path_empty_objects_returns_none():
    assert find_station_path_in_objects({}) is None


# ---------- iwd: _signal_to_percent ----------

def test_signal_to_percent_strong_signal():
    # -51.00 dBm, centi-dBm as returned by GetOrderedNetworks
    assert _signal_to_percent(-5100) > 50


def test_signal_to_percent_weak_signal():
    assert _signal_to_percent(-8300) < 30


def test_signal_to_percent_clamped_to_0_100():
    assert _signal_to_percent(-20000) == 0  # absurdly weak, must not go negative
    assert _signal_to_percent(0) == 100      # absurdly strong, must not exceed 100


def test_signal_to_percent_exact_midpoint():
    # Per the function's own documented spec (-30 dBm = 100%, -90 dBm =
    # 0%, linear in between): -60 dBm is exactly halfway, so this must
    # read 50%. Derived independently from the spec, not from the
    # implementation's own formula.
    assert _signal_to_percent(-6000) == 50


# ---------- iwd: _connect_succeeded ----------
# See CLAUDE/NOTES/design-decisions.md#iwd-connect-false-success —
# Network.Connect() itself returns cleanly (no D-Bus error) even when
# the passphrase was wrong; ConnectedNetwork simply never becomes the
# attempted network.

def test_connect_succeeded_when_connected_network_matches():
    station_props = {"ConnectedNetwork": ("o", "/net/connman/iwd/0/4/target_psk")}

    assert _connect_succeeded(station_props, "/net/connman/iwd/0/4/target_psk") is True


def test_connect_succeeded_false_when_connected_network_is_a_different_one():
    # The exact wrong-passphrase case — Station stayed on (or reverted
    # to) whatever it was connected to before, not the attempted one.
    station_props = {"ConnectedNetwork": ("o", "/net/connman/iwd/0/4/other_psk")}

    assert _connect_succeeded(station_props, "/net/connman/iwd/0/4/target_psk") is False


def test_connect_succeeded_false_when_connected_network_absent():
    # Not connected to anything at all after the attempt.
    station_props = {}

    assert _connect_succeeded(station_props, "/net/connman/iwd/0/4/target_psk") is False


# ---------- iwd: find_device_path_in_objects ----------
# NOT the same as find_station_path_in_objects — net.connman.iwd.Device
# persists on a powered-down device even after iwd removes its
# net.connman.iwd.Station interface, so set_powered()/get_adapter_info()
# need this one specifically to keep reaching a device that's OFF.

def test_find_device_path_finds_matching_object():
    objects = {
        "/net/connman/iwd/0": {"net.connman.iwd.Adapter": {}},
        "/net/connman/iwd/0/4": {
            "net.connman.iwd.Device": {},
            "net.connman.iwd.Station": {},
        },
    }

    assert iwd_find_device_path_in_objects(objects) == "/net/connman/iwd/0/4"


def test_find_device_path_survives_station_interface_being_gone():
    # The exact live-confirmed scenario: radio powered off, iwd removed
    # Station from the device's own interface set, Device itself
    # stays. find_station_path_in_objects would return None here;
    # find_device_path_in_objects must not.
    objects = {
        "/net/connman/iwd/0": {"net.connman.iwd.Adapter": {}},
        "/net/connman/iwd/0/4": {"net.connman.iwd.Device": {}},
    }

    assert iwd_find_device_path_in_objects(objects) == "/net/connman/iwd/0/4"
    assert find_station_path_in_objects(objects) is None


def test_find_device_path_no_device_returns_none():
    objects = {"/net/connman/iwd/0": {"net.connman.iwd.Adapter": {}}}

    assert iwd_find_device_path_in_objects(objects) is None


# ---------- iwd: find_adapter_path_in_objects ----------

def test_iwd_find_adapter_path_finds_matching_object():
    objects = {
        "/net/connman/iwd/0": {"net.connman.iwd.Adapter": {}},
        "/net/connman/iwd/0/4": {
            "net.connman.iwd.Device": {},
            "net.connman.iwd.Station": {},
        },
    }

    assert iwd_find_adapter_path_in_objects(objects) == "/net/connman/iwd/0"


def test_iwd_find_adapter_path_no_adapter_returns_none():
    objects = {"/net/connman/iwd/0/4": {"net.connman.iwd.Device": {}}}

    assert iwd_find_adapter_path_in_objects(objects) is None


# ---------- iwd: _build_adapter_info ----------

def test_iwd_build_adapter_info_combines_all_three_objects():
    adapter_props = {"Model": ("s", "Wireless 8265"), "Vendor": ("s", "Intel Corporation"),
                      "SupportedModes": ("as", ["ad-hoc", "station", "ap"])}
    device_props = {"Name": ("s", "wlan0"), "Address": ("s", "D0:C6:37:61:24:D4"), "Mode": ("s", "station"),
                     "Powered": ("b", True)}
    station_props = {"State": ("s", "connected")}

    info = iwd_build_adapter_info(adapter_props, device_props, station_props)

    assert info.name == "wlan0"
    assert info.address == "D0:C6:37:61:24:D4"
    assert info.model == "Wireless 8265"
    assert info.vendor == "Intel Corporation"
    assert info.supported_modes == ["ad-hoc", "station", "ap"]
    assert info.mode == "station"
    assert info.powered is True
    assert info.state == "connected"


def test_iwd_build_adapter_info_device_powered_wins_over_adapter_powered():
    adapter_props = {"Powered": ("b", False)}
    device_props = {"Powered": ("b", True)}

    info = iwd_build_adapter_info(adapter_props, device_props, {})

    assert info.powered is True


def test_iwd_build_adapter_info_falls_back_to_adapter_powered_when_device_lacks_it():
    adapter_props = {"Powered": ("b", False)}

    info = iwd_build_adapter_info(adapter_props, {}, {})

    assert info.powered is False


def test_iwd_build_adapter_info_missing_props_are_none():
    info = iwd_build_adapter_info({}, {}, {})

    assert info.name is None
    assert info.address is None
    assert info.model is None
    assert info.vendor is None
    assert info.supported_modes is None
    assert info.mode is None
    assert info.powered is None
    assert info.state is None


# ---------- iwd: _build_connection_diagnostics ----------
# net.connman.iwd.StationDiagnostic.GetDiagnostics()'s own reply —
# same (type_code, value) shape as every GetAll() reply, confirmed
# live against a real AP in WPA2/WPA3 transition mode (this exact
# fixture, trimmed to the fields this module actually keeps).

def test_iwd_build_connection_diagnostics_reads_every_field():
    # TxBitrate/RxBitrate: real values captured live off this session's
    # own machine (2026-08-15) — 100kbit/s units, so 1444/1300 divide
    # down to 144.4/130.0 Mb/s.
    diagnostics_props = {
        "ConnectedBss": ("s", "50:91:e3:3d:7a:cc"),
        "Frequency": ("u", 2427),
        "Channel": ("q", 4),
        "Security": ("s", "WPA3-Personal"),
        "PairwiseCipher": ("s", "CCMP-128"),
        "RSSI": ("n", -67),
        "TxBitrate": ("u", 1444),
        "RxBitrate": ("u", 1300),
    }

    info = iwd_build_connection_diagnostics(diagnostics_props, ip_address="192.168.0.2")

    assert info.frequency == 2427
    assert info.channel == 4
    assert info.security == "WPA3-Personal"
    assert info.rssi == -67
    assert info.cipher == "CCMP-128"
    assert info.tx_bitrate == 144.4
    assert info.rx_bitrate == 130.0
    assert info.ip_address == "192.168.0.2"


def test_iwd_build_connection_diagnostics_missing_props_are_none():
    info = iwd_build_connection_diagnostics({})

    assert info.frequency is None
    assert info.channel is None
    assert info.security is None
    assert info.rssi is None
    assert info.cipher is None
    assert info.tx_bitrate is None
    assert info.rx_bitrate is None
    assert info.ip_address is None


# ---------- networkmanager: _nm_wifi_mode_label / _nm_device_state_label ----------

def test_nm_wifi_mode_label_known_values():
    assert _nm_wifi_mode_label(1) == "ad-hoc"
    assert _nm_wifi_mode_label(2) == "station"
    assert _nm_wifi_mode_label(3) == "ap"
    assert _nm_wifi_mode_label(4) == "mesh"


def test_nm_wifi_mode_label_unknown_is_none():
    assert _nm_wifi_mode_label(0) is None
    assert _nm_wifi_mode_label(99) is None


def test_nm_device_state_label_settled_states():
    assert _nm_device_state_label(30) == "disconnected"
    assert _nm_device_state_label(100) == "connected"
    assert _nm_device_state_label(110) == "disconnecting"
    assert _nm_device_state_label(120) == "failed"


def test_nm_device_state_label_in_between_states_collapse_to_connecting():
    # PREPARE/CONFIG/NEED_AUTH/IP_CONFIG/... — the fine-grained NM
    # transition states between DISCONNECTED (30) and ACTIVATED (100).
    for code in (40, 50, 60, 70, 80, 90):
        assert _nm_device_state_label(code) == "connecting"


def test_nm_device_state_label_unknown_code_falls_back_honestly():
    assert _nm_device_state_label(12345) == "state 12345"


# ---------- networkmanager: _build_adapter_info ----------

def test_nm_build_adapter_info_reads_device_and_wireless_props():
    device_props = {"Interface": ("s", "wlan0"), "State": ("u", 100)}
    wireless_props = {"PermHwAddress": ("s", "D0:C6:37:61:24:D4"), "Mode": ("u", 2)}

    info = nm_build_adapter_info(device_props, wireless_props, True, boottime_offset=0)

    assert info.name == "wlan0"
    assert info.address == "D0:C6:37:61:24:D4"
    assert info.mode == "station"
    assert info.state == "connected"
    assert info.powered is True


def test_nm_build_adapter_info_model_vendor_supported_modes_always_none():
    # No NetworkManager D-Bus property carries any of the three — a
    # real backend gap (see AdapterInfo's own docstring), not a bug.
    info = nm_build_adapter_info({}, {}, False, boottime_offset=0)

    assert info.model is None
    assert info.vendor is None
    assert info.supported_modes is None


# ---------- bluez: find_devices_in_objects ----------
# Fixture trimmed from a real `org.bluez` GetManagedObjects() reply
# captured live against this machine's bluez (GATT service/characteristic
# sub-objects stripped out — find_devices_in_objects only looks at
# org.bluez.Device1/org.bluez.Battery1, same "real, live-captured
# fixture" discipline R5's mpris.py fixture used). The Battery1 entry
# on the second device is NOT from that live capture — no currently-
# connected device on this machine exposes one — it's synthesized
# from bluez's documented org.bluez.Battery1 shape (a single
# `Percentage` byte property) to exercise that code path.

BLUEZ_MANAGED_OBJECTS = {
    "/org/bluez": {
        "org.bluez.AgentManager1": {},
        "org.bluez.ProfileManager1": {},
    },
    "/org/bluez/hci0": {
        "org.bluez.Adapter1": {
            "Address": ("s", "D0:C6:37:61:24:D8"),
            "Alias": ("s", "node1"),
            "Powered": ("b", True),
        },
    },
    "/org/bluez/hci0/dev_00_00_00_06_5A_52": {
        "org.bluez.Device1": {
            "Adapter": ("o", "/org/bluez/hci0"),
            "Address": ("s", "00:00:00:06:5A:52"),
            "AddressType": ("s", "public"),
            "Alias": ("s", "SLRB 30 A1"),
            "Name": ("s", "SLRB 30 A1"),
            "Icon": ("s", "audio-headset"),
            "Paired": ("b", True),
            "Connected": ("b", False),
            "Trusted": ("b", False),
            "Blocked": ("b", False),
        },
    },
    "/org/bluez/hci0/dev_1C_6E_4C_9C_D0_41": {
        "org.bluez.Device1": {
            "Adapter": ("o", "/org/bluez/hci0"),
            "Address": ("s", "1C:6E:4C:9C:D0:41"),
            "AddressType": ("s", "public"),
            "Alias": ("s", "MAJOR IV"),
            "Name": ("s", "MAJOR IV"),
            "Icon": ("s", "audio-headphones"),
            "Paired": ("b", True),
            "Connected": ("b", True),
            "Trusted": ("b", True),
            "Blocked": ("b", False),
        },
        "org.bluez.Battery1": {
            "Percentage": ("y", 60),
        },
    },
    "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF": {
        "org.bluez.Device1": {
            "Adapter": ("o", "/org/bluez/hci0"),
            "Address": ("s", "AA:BB:CC:DD:EE:FF"),
            "AddressType": ("s", "random"),
            "Alias": ("s", "AA-BB-CC-DD-EE-FF"),
            "Paired": ("b", False),
            "Connected": ("b", False),
            "Trusted": ("b", False),
            "Blocked": ("b", False),
        },
    },
}


def test_find_devices_returns_one_per_device1_object():
    devices = find_devices_in_objects(BLUEZ_MANAGED_OBJECTS)

    assert {d.id for d in devices} == {
        "00:00:00:06:5A:52", "1C:6E:4C:9C:D0:41", "AA:BB:CC:DD:EE:FF",
    }


def test_find_devices_ignores_non_device_objects():
    # /org/bluez and /org/bluez/hci0 have no org.bluez.Device1 interface
    # at all — must not show up as (broken) devices.
    devices = find_devices_in_objects(BLUEZ_MANAGED_OBJECTS)

    assert all(d.id != "D0:C6:37:61:24:D8" for d in devices)


def test_find_devices_includes_unpaired_devices():
    # The whole point of the D-Bus rewrite (see bluez.py's own module
    # docstring): unlike the old bluetoothctl-based `devices Paired`
    # call, an unpaired device must still show up, marked as such.
    devices = find_devices_in_objects(BLUEZ_MANAGED_OBJECTS)
    unpaired = next(d for d in devices if d.id == "AA:BB:CC:DD:EE:FF")

    assert unpaired.paired is False
    assert unpaired.connected is False


def test_find_devices_reads_paired_connected_correctly():
    devices = find_devices_in_objects(BLUEZ_MANAGED_OBJECTS)
    major_iv = next(d for d in devices if d.id == "1C:6E:4C:9C:D0:41")

    assert major_iv.name == "MAJOR IV"
    assert major_iv.paired is True
    assert major_iv.connected is True


def test_find_devices_reads_hover_preview_fields():
    # Trusted/Blocked/Icon/AddressType — modules/connectivity.py's
    # hover-preview info, zero extra D-Bus round trips (already in the
    # same GetManagedObjects reply, see _device_from_props' own
    # docstring).
    devices = find_devices_in_objects(BLUEZ_MANAGED_OBJECTS)
    major_iv = next(d for d in devices if d.id == "1C:6E:4C:9C:D0:41")

    assert major_iv.trusted is True
    assert major_iv.blocked is False
    assert major_iv.icon == "audio-headphones"
    assert major_iv.address_type == "public"


def test_find_devices_icon_and_rssi_none_when_absent():
    # AA:BB:CC:DD:EE:FF's fixture has no Icon/RSSI key at all — bluez
    # only reports them once it actually has a value (a class-based
    # guess, or an active scan sighting respectively).
    devices = find_devices_in_objects(BLUEZ_MANAGED_OBJECTS)
    unknown = next(d for d in devices if d.id == "AA:BB:CC:DD:EE:FF")

    assert unknown.icon is None
    assert unknown.rssi is None


def test_find_devices_reads_battery_when_battery1_present():
    devices = find_devices_in_objects(BLUEZ_MANAGED_OBJECTS)
    major_iv = next(d for d in devices if d.id == "1C:6E:4C:9C:D0:41")

    assert major_iv.battery == 60


def test_find_devices_battery_none_when_battery1_absent():
    devices = find_devices_in_objects(BLUEZ_MANAGED_OBJECTS)
    slrb = next(d for d in devices if d.id == "00:00:00:06:5A:52")

    assert slrb.battery is None


def test_find_devices_empty_objects_returns_empty_list():
    assert find_devices_in_objects({}) == []


# ---------- bluez: find_device_path_in_objects ----------

def test_find_device_path_matches_by_address():
    path = find_device_path_in_objects(BLUEZ_MANAGED_OBJECTS, "1C:6E:4C:9C:D0:41")

    assert path == "/org/bluez/hci0/dev_1C_6E_4C_9C_D0_41"


def test_find_device_path_no_match_returns_none():
    assert find_device_path_in_objects(BLUEZ_MANAGED_OBJECTS, "FF:FF:FF:FF:FF:FF") is None


# ---------- bluez: find_adapter_path_in_objects ----------

def test_find_adapter_path_finds_matching_object():
    assert find_adapter_path_in_objects(BLUEZ_MANAGED_OBJECTS) == "/org/bluez/hci0"


def test_find_adapter_path_no_adapter_returns_none():
    assert find_adapter_path_in_objects({"/org/bluez": {"org.bluez.AgentManager1": {}}}) is None


# ---------- bluez: adapter_to_power_on / connect() powering the adapter on ----------

MAJOR_IV_PATH = "/org/bluez/hci0/dev_1C_6E_4C_9C_D0_41"


def _objects_with_adapter_powered(powered):
    objects = copy.deepcopy(BLUEZ_MANAGED_OBJECTS)
    objects["/org/bluez/hci0"]["org.bluez.Adapter1"]["Powered"] = ("b", powered)
    return objects


def test_adapter_to_power_on_none_when_adapter_already_powered():
    assert adapter_to_power_on(_objects_with_adapter_powered(True), MAJOR_IV_PATH) is None


def test_adapter_to_power_on_returns_owning_adapter_when_powered_off():
    assert adapter_to_power_on(_objects_with_adapter_powered(False), MAJOR_IV_PATH) == "/org/bluez/hci0"


def test_adapter_to_power_on_follows_device_adapter_property_not_first_adapter():
    # With two adapters, the device's own Device1.Adapter decides which
    # one gets powered on, not whichever adapter happens to come first.
    objects = _objects_with_adapter_powered(True)
    objects = {"/org/bluez/hci1": {"org.bluez.Adapter1": {"Powered": ("b", True)}}, **objects}
    objects["/org/bluez/hci0"]["org.bluez.Adapter1"]["Powered"] = ("b", False)

    assert adapter_to_power_on(objects, MAJOR_IV_PATH) == "/org/bluez/hci0"


def test_adapter_to_power_on_falls_back_to_first_adapter_without_adapter_property():
    objects = _objects_with_adapter_powered(False)
    del objects[MAJOR_IV_PATH]["org.bluez.Device1"]["Adapter"]

    assert adapter_to_power_on(objects, MAJOR_IV_PATH) == "/org/bluez/hci0"


def test_adapter_to_power_on_none_when_no_adapter_object_exists():
    # Connect() itself then fails with bluez's own, more accurate error.
    objects = _objects_with_adapter_powered(False)
    del objects["/org/bluez/hci0"]

    assert adapter_to_power_on(objects, MAJOR_IV_PATH) is None


class _FakeBluezConnection:
    def close(self):
        pass


def _fake_bluez_dbus(monkeypatch, objects, powered_reads):
    """Replaces bluez's D-Bus I/O for connect(): GetManagedObjects
    returns `objects`, each Properties.Get for Powered returns the next
    value from `powered_reads`, and every _call is recorded as
    (interface, member, body) so tests can assert on order.
    """
    calls = []
    reads = iter(powered_reads)

    def fake_call(connection, path, interface, member, signature="", body=(), timeout=5):
        calls.append((interface, member, body))
        if member == "Get":
            return (("b", next(reads)),)
        return ()

    monkeypatch.setattr(bluez_module, "open_dbus_connection", lambda **kwargs: _FakeBluezConnection())
    monkeypatch.setattr(bluez_module, "_get_managed_objects", lambda connection: objects)
    monkeypatch.setattr(bluez_module, "_call", fake_call)
    monkeypatch.setattr(bluez_module.time, "sleep", lambda seconds: None)
    return calls


def test_connect_powers_adapter_on_before_connecting_when_off(monkeypatch):
    calls = _fake_bluez_dbus(monkeypatch, _objects_with_adapter_powered(False), powered_reads=[False, True])

    BluezBackend().connect("1C:6E:4C:9C:D0:41")

    members = [member for _interface, member, _body in calls]
    assert members == ["Set", "Get", "Get", "Connect"]
    assert calls[0][2] == ("org.bluez.Adapter1", "Powered", ("b", True))


def test_connect_skips_power_on_when_adapter_already_on(monkeypatch):
    calls = _fake_bluez_dbus(monkeypatch, _objects_with_adapter_powered(True), powered_reads=[])

    BluezBackend().connect("1C:6E:4C:9C:D0:41")

    assert [member for _interface, member, _body in calls] == ["Connect"]


def test_connect_raises_and_never_connects_when_adapter_wont_power_on(monkeypatch):
    # No silent failure: a radio that never comes up must surface as the
    # action's own error, not as a NotReady from a Connect() sent anyway.
    calls = _fake_bluez_dbus(monkeypatch, _objects_with_adapter_powered(False), powered_reads=[False] * 100)
    monkeypatch.setattr(bluez_module, "POWER_ON_TIMEOUT_SECONDS", 0)

    with pytest.raises(TimeoutError):
        BluezBackend().connect("1C:6E:4C:9C:D0:41")

    assert "Connect" not in [member for _interface, member, _body in calls]


# ---------- an action that can't be done says why ----------

def _discovery(monkeypatch, powered=True, objects=None, refuse=None):
    """BluezBackend with its D-Bus calls recorded; the discovery window
    ends as soon as it is told to."""
    calls = []

    def fake_call(connection, path, interface, member, signature="", body=(), timeout=5):
        calls.append(member)
        if member == refuse:
            raise RuntimeError("Operation already in progress")
        return ()

    monkeypatch.setattr(bluez_module, "open_dbus_connection", lambda **kwargs: _FakeBluezConnection())
    objects = _objects_with_adapter_powered(powered) if objects is None else objects
    monkeypatch.setattr(bluez_module, "_get_managed_objects", lambda connection: objects)
    monkeypatch.setattr(bluez_module, "_call", fake_call)
    return BluezBackend(), calls


def _wait_for(condition):
    deadline = time.monotonic() + 2
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.002)


@pytest.mark.parametrize("setup, reason", [
    ({"powered": False}, "Bluetooth is off"),
    ({"objects": {}}, "no Bluetooth adapter found"),
    ({"refuse": "StartDiscovery"}, "Operation already in progress"),
])
def test_a_scan_that_cannot_start_raises_and_can_be_tried_again(monkeypatch, setup, reason):
    backend, calls = _discovery(monkeypatch, **setup)

    for _attempt in range(2):
        with pytest.raises(RuntimeError, match=reason):
            backend.start_discovery()

    assert "StopDiscovery" not in calls


def test_a_scan_ends_quietly_even_when_the_radio_went_off_meanwhile(monkeypatch):
    raised = []
    monkeypatch.setattr(threading, "excepthook", raised.append)
    backend, calls = _discovery(monkeypatch, refuse="StopDiscovery")

    backend.start_discovery()
    backend.start_discovery()  # already running
    backend.stop_discovery()
    _wait_for(lambda: backend._discovery_stop is None)

    assert calls == ["StartDiscovery", "StopDiscovery"]
    assert raised == []


def test_bluez_actions_without_an_adapter_or_the_device_say_so(monkeypatch):
    backend, _calls = _discovery(monkeypatch, objects={})

    with pytest.raises(RuntimeError, match="no longer in range"):
        backend.connect("1C:6E:4C:9C:D0:41")
    with pytest.raises(RuntimeError, match="no Bluetooth adapter"):
        backend.set_powered(True)
    with pytest.raises(RuntimeError, match="no Bluetooth adapter"):
        backend.set_pairable(True)
    with pytest.raises(RuntimeError, match="no longer paired"):
        backend.set_trusted("1C:6E:4C:9C:D0:41", True)


def test_trusting_a_device_only_sets_its_trusted_flag(monkeypatch):
    calls = _fake_bluez_dbus(monkeypatch, _objects_with_adapter_powered(False), powered_reads=[])

    BluezBackend().set_trusted("1C:6E:4C:9C:D0:41", True)
    BluezBackend().set_trusted("1C:6E:4C:9C:D0:41", False)

    assert calls == [
        ("org.freedesktop.DBus.Properties", "Set", ("org.bluez.Device1", "Trusted", ("b", trusted)))
        for trusted in (True, False)
    ]


def _iwd(monkeypatch, objects, networks=()):
    def fake_call(connection, path, interface, member, signature="", body=(), timeout=5):
        return {"GetManagedObjects": (objects,), "GetOrderedNetworks": (list(networks),)}[member]

    monkeypatch.setattr(iwd_module, "open_dbus_connection", lambda **kwargs: _FakeBluezConnection())
    monkeypatch.setattr(iwd_module, "_call", fake_call)
    return IwdBackend()


def test_iwd_actions_with_the_radio_off_or_no_adapter_say_so(monkeypatch):
    # iwd takes the Station interface away while the radio is off.
    for objects, reason in (({"/net/connman/iwd/0/4": {"net.connman.iwd.Device": {}}}, "WiFi is off"), ({}, "no WiFi adapter")):
        backend = _iwd(monkeypatch, objects)
        for action in (backend.scan, lambda: backend.connect("Home"), lambda: backend.connect_hidden("Home")):
            with pytest.raises(RuntimeError, match=reason):
                action()
    with pytest.raises(RuntimeError, match="no WiFi adapter"):
        _iwd(monkeypatch, {}).set_powered(True)


def test_networkmanager_actions_that_cannot_be_done_say_so(monkeypatch):
    monkeypatch.setattr(nm_module, "open_dbus_connection", lambda **kwargs: _FakeBluezConnection())
    backend = NetworkManagerBackend()

    monkeypatch.setattr(backend, "_find_wifi_device", lambda connection: None)
    for action in (backend.scan, lambda: backend.connect("Home"), lambda: backend.connect_hidden("Home")):
        with pytest.raises(RuntimeError, match="no WiFi adapter"):
            action()

    monkeypatch.setattr(backend, "_find_wifi_device", lambda connection: "/device")
    monkeypatch.setattr(backend, "_list_access_point_entries", lambda connection, device_path: [])
    with pytest.raises(RuntimeError, match="Home is no longer in range"):
        backend.connect("Home")


def test_iwd_connect_to_a_network_that_left_says_so(monkeypatch):
    backend = _iwd(monkeypatch, {"/net/connman/iwd/0/4": {"net.connman.iwd.Station": {}}})

    with pytest.raises(RuntimeError, match="Home is no longer in range"):
        backend.connect("Home")


@pytest.mark.parametrize("name, iwds_words, shown", [
    ("InvalidFormat", "Argument format is invalid", "A WiFi password has 8 to 63 characters"),
    ("Failed", "Operation failed", "Couldn't connect, the password may be wrong"),
    ("NoAgent", "No Agent registered", "No Agent registered"),
])
def test_iwd_says_in_words_why_it_did_not_connect(monkeypatch, name, iwds_words, shown):
    header = SimpleNamespace(fields={HeaderFields.error_name: f"net.connman.iwd.{name}"})

    def fake_call(connection, path, interface, member, signature="", body=(), timeout=5):
        if member in ("Connect", "ConnectHiddenNetwork"):
            assert timeout == iwd_module.CONNECT_TIMEOUT_SECONDS  # the user is typing the password
            raise DBusCallError(SimpleNamespace(header=header, body=(iwds_words,)), "net.connman.iwd")
        return {"GetManagedObjects": ({"/4": {"net.connman.iwd.Station": {}}},), "GetOrderedNetworks": ([("/4/home", -5000)],)}[member]

    monkeypatch.setattr(iwd_module, "open_dbus_connection", lambda **kwargs: _FakeBluezConnection())
    monkeypatch.setattr(iwd_module, "_call", fake_call)
    monkeypatch.setattr(iwd_module, "_network_name_connected_known", lambda connection, path: ("Home", False, False))
    for connect in (IwdBackend().connect, IwdBackend().connect_hidden):
        with pytest.raises(Exception) as raised:
            connect("Home")
        assert str(raised.value) == shown


# ---------- bluez: _adapter_interface_name / _build_bluetooth_adapter_info ----------
# org.bluez.Adapter1's own property shape, confirmed live (2026-08-16)
# via `busctl call org.bluez / ... GetManagedObjects` against a real
# adapter — the same "node1"/"D0:C6:37:61:24:D8" data BLUEZ_MANAGED_
# OBJECTS above already uses, extended with Pairable/Discovering here.

def test_adapter_interface_name_extracts_last_path_segment():
    assert _adapter_interface_name("/org/bluez/hci0") == "hci0"


def test_build_bluetooth_adapter_info_reads_every_field():
    props = {
        "Address": ("s", "D0:C6:37:61:24:D8"),
        "Name": ("s", "node1"),  # the broadcast name — deliberately NOT what .name ends up as
        "Powered": ("b", True),
        "Pairable": ("b", True),
        "Discoverable": ("b", False),
        "Discovering": ("b", False),
    }

    info = _build_bluetooth_adapter_info("/org/bluez/hci0", props)

    assert info.name == "hci0"  # from the path, not Adapter1's own "Name" property
    assert info.address == "D0:C6:37:61:24:D8"
    assert info.powered is True
    assert info.pairable is True


def test_build_bluetooth_adapter_info_missing_props_are_none():
    info = _build_bluetooth_adapter_info("/org/bluez/hci0", {})

    assert info.name == "hci0"  # always derivable from the path alone
    assert info.address is None
    assert info.powered is None
    assert info.pairable is None


# ---------- no-silent-failure: real exceptions must propagate ----------
# VISION.md's R3: both backends used to have their OWN internal
# except-and-hide-behind-[] before status_worker.StatusWorker's poll
# wrapper ever got a chance to see a failure, making its last_error
# mechanism unreachable for these two domains specifically. bluez.py's
# D-Bus rewrite (R4) inherits iwd.py's own "no internal try/except"
# discipline rather than reintroducing bluetoothctl's old one — this
# guards against that creeping back in for bluez.py too.

def test_iwd_get_networks_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(iwd_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        IwdBackend().get_networks()


def test_bluez_get_devices_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(bluez_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        BluezBackend().get_devices()


def test_iwd_is_scanning_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(iwd_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        IwdBackend().is_scanning()


def test_bluez_is_discovering_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(bluez_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        BluezBackend().is_discovering()


def test_bluez_get_adapter_info_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(bluez_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        BluezBackend().get_adapter_info()


def test_bluez_set_powered_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(bluez_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        BluezBackend().set_powered(True)


def test_bluez_set_pairable_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(bluez_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        BluezBackend().set_pairable(True)


# ---------- same discipline for the four newer WifiBackend methods, both backends ----------

def test_iwd_forget_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(iwd_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        IwdBackend().forget("Home")


def test_iwd_connect_hidden_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(iwd_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        IwdBackend().connect_hidden("Home")


def test_iwd_get_adapter_info_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(iwd_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        IwdBackend().get_adapter_info()


def test_iwd_set_powered_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(iwd_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        IwdBackend().set_powered(True)


def test_nm_forget_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(nm_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        NetworkManagerBackend().forget("Home")


def test_nm_connect_hidden_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(nm_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        NetworkManagerBackend().connect_hidden("Home")


def test_nm_get_adapter_info_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(nm_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        NetworkManagerBackend().get_adapter_info()


def test_nm_set_powered_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(nm_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        NetworkManagerBackend().set_powered(True)


def test_iwd_get_connection_diagnostics_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(iwd_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        IwdBackend().get_connection_diagnostics()


def test_nm_get_connection_diagnostics_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SYSTEM bus unreachable")

    monkeypatch.setattr(nm_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        NetworkManagerBackend().get_connection_diagnostics()
