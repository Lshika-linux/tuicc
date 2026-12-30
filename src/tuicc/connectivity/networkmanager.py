"""NetworkManager backend: uses the D-Bus interface
org.freedesktop.NetworkManager. It is for users who do not run iwd.

It is different from iwd.py in important ways, for example in how it finds
networks and waits for a connection. Read
CLAUDE/NOTES/design-decisions.md#networkmanager-vs-iwd before you change
this file. For a known problem with failure reasons, see
CLAUDE/NOTES/known-limitations.md#nm-failure-reason-race.
"""

import re
import subprocess
import time
from datetime import datetime, timezone

from jeepney import DBusErrorResponse

from tuicc import netinfo
from tuicc.connectivity.base import WifiBackend
from tuicc.connectivity.model import WifiNetwork, AdapterInfo, ConnectionDiagnostics
from tuicc.connectivity.util import dbus_call, decode_ssid, open_dbus_connection

BUS_NAME = "org.freedesktop.NetworkManager"
ROOT_PATH = "/org/freedesktop/NetworkManager"
SETTINGS_PATH = "/org/freedesktop/NetworkManager/Settings"
IFACE_ROOT = "org.freedesktop.NetworkManager"
IFACE_DEVICE = "org.freedesktop.NetworkManager.Device"
IFACE_WIRELESS = "org.freedesktop.NetworkManager.Device.Wireless"
IFACE_AP = "org.freedesktop.NetworkManager.AccessPoint"
IFACE_SETTINGS = "org.freedesktop.NetworkManager.Settings"
IFACE_CONNECTION = "org.freedesktop.NetworkManager.Settings.Connection"
IFACE_ACTIVE_CONNECTION = "org.freedesktop.NetworkManager.Connection.Active"
IFACE_PROPERTIES = "org.freedesktop.DBus.Properties"

NM_DEVICE_TYPE_WIFI = 2

# NM80211ApFlags (nm-dbus-types.html)
NM_AP_FLAG_PRIVACY = 0x1

# NM80211ApSecurityFlags. WpaFlags and RsnFlags use the same bits.
NM_AP_SEC_KEY_MGMT_PSK = 0x100
NM_AP_SEC_KEY_MGMT_802_1X = 0x200
NM_AP_SEC_KEY_MGMT_SAE = 0x400  # WPA3-Personal
NM_AP_SEC_KEY_MGMT_OWE = 0x800
NM_AP_SEC_KEY_MGMT_OWE_TM = 0x1000
NM_AP_SEC_KEY_MGMT_EAP_SUITE_B_192 = 0x2000

# NMActiveConnectionState
NM_ACTIVE_CONNECTION_STATE_ACTIVATING = 1
NM_ACTIVE_CONNECTION_STATE_ACTIVATED = 2
NM_ACTIVE_CONNECTION_STATE_DEACTIVATING = 3
NM_ACTIVE_CONNECTION_STATE_DEACTIVATED = 4

# NM80211Mode (nm-dbus-types.html), the "Mode" of Device.Wireless.
# _nm_wifi_mode_label() changes it into the words that iwd uses.
NM_802_11_MODE_ADHOC = 1
NM_802_11_MODE_INFRA = 2
NM_802_11_MODE_AP = 3
NM_802_11_MODE_MESH = 4

# NMDeviceState (nm-dbus-types.html), only the values that
# get_adapter_info() needs.
NM_DEVICE_STATE_UNKNOWN = 0
NM_DEVICE_STATE_UNMANAGED = 10
NM_DEVICE_STATE_UNAVAILABLE = 20
NM_DEVICE_STATE_DISCONNECTED = 30
NM_DEVICE_STATE_ACTIVATED = 100
NM_DEVICE_STATE_DEACTIVATING = 110
NM_DEVICE_STATE_FAILED = 120

# NMDeviceStateReason (the wifi-auth-relevant subset)
NM_DEVICE_STATE_REASON_NO_SECRETS = 7
NM_DEVICE_STATE_REASON_SUPPLICANT_DISCONNECT = 8
NM_DEVICE_STATE_REASON_SUPPLICANT_CONFIG_FAILED = 9
NM_DEVICE_STATE_REASON_SUPPLICANT_FAILED = 10
NM_DEVICE_STATE_REASON_SUPPLICANT_TIMEOUT = 11
NM_DEVICE_STATE_REASON_SSID_NOT_FOUND = 53

_FAILURE_REASON_MESSAGES = {
    NM_DEVICE_STATE_REASON_NO_SECRETS: "wrong passphrase (no valid secrets)",
    NM_DEVICE_STATE_REASON_SUPPLICANT_DISCONNECT: "disconnected during authentication (often a wrong passphrase)",
    NM_DEVICE_STATE_REASON_SUPPLICANT_CONFIG_FAILED: "wpa_supplicant configuration failed",
    NM_DEVICE_STATE_REASON_SUPPLICANT_FAILED: "wpa_supplicant failed",
    NM_DEVICE_STATE_REASON_SUPPLICANT_TIMEOUT: "authentication timed out",
    NM_DEVICE_STATE_REASON_SSID_NOT_FOUND: "network not found",
}

# The wait contains the time in which the user types the password, see
# CONNECT_TIMEOUT_SECONDS in iwd.py.
CONNECT_TIMEOUT_SECONDS = 120
CONNECT_POLL_INTERVAL_SECONDS = 0.5

# The maximum time for a scan. RequestScan() can do nothing and give no
# error, for example if the radio is blocked, see is_scanning().
SCAN_TIMEOUT_SECONDS = 15


def _call(connection, path, interface, member, signature="", body=(), timeout=5):
    return dbus_call(connection, BUS_NAME, path, interface, member, signature, body, timeout)


def frequency_to_channel(freq_mhz):
    """Calculate the channel number from the frequency in MHz.

    NetworkManager gives only the frequency. If it is not in one of the
    three WiFi bands, the result is None.
    """
    if freq_mhz is None:
        return None
    if freq_mhz == 2484:
        return 14
    if 2412 <= freq_mhz <= 2472:
        return (freq_mhz - 2407) // 5
    if 5000 <= freq_mhz <= 5895:
        return (freq_mhz - 5000) // 5
    if 5955 <= freq_mhz <= 7115:  # 6 GHz, Wi-Fi 6E
        return (freq_mhz - 5950) // 5
    return None


_IW_SIGNAL_RE = re.compile(r"^\s*signal:\s*(-?\d+)\s*dBm", re.MULTILINE)
_IW_RX_BITRATE_RE = re.compile(r"^\s*rx bitrate:\s*([\d.]+)\s*MBit/s", re.MULTILINE)


def parse_iw_link_output(output):
    """Read (rssi in dBm, rx_bitrate in Mb/s) from the output of `iw dev
    <iface> link`.

    A value that is not in the output is None.
    """
    signal_match = _IW_SIGNAL_RE.search(output)
    rssi = int(signal_match.group(1)) if signal_match else None
    rx_match = _IW_RX_BITRATE_RE.search(output)
    rx_bitrate = float(rx_match.group(1)) if rx_match else None
    return rssi, rx_bitrate


def _read_iw_link(iface):
    """Get (rssi, rx_bitrate) from `iw dev <iface> link`.

    NetworkManager does not have these two values on D-Bus, but the kernel
    does. `iw` is optional: if it is not installed or fails, the result is
    (None, None), and all other values still show.
    """
    try:
        result = subprocess.run(["iw", "dev", iface, "link"], capture_output=True, text=True, timeout=2)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None, None
    if result.returncode != 0:
        return None, None
    return parse_iw_link_output(result.stdout)


def find_wifi_device_path(device_types):
    """The path of the first WiFi device, or None.

    The input is [(path, device_type), ...] for all devices of
    NetworkManager.
    """
    for path, device_type in device_types:
        if device_type == NM_DEVICE_TYPE_WIFI:
            return path
    return None


def classify_security(flags, wpa_flags, rsn_flags):
    """Change the security flags of an access point into the words that iwd
    uses: "open", "psk", "8021x". iwd has no words for "wep", "sae" and
    "owe".

    Some access points support WPA2 and WPA3 at the same time. Then the
    result is "psk", because each client can use that.
    """
    combined = wpa_flags | rsn_flags
    if combined & NM_AP_SEC_KEY_MGMT_SAE:
        if combined & NM_AP_SEC_KEY_MGMT_PSK:
            return "psk"
        return "sae"
    if combined & (NM_AP_SEC_KEY_MGMT_802_1X | NM_AP_SEC_KEY_MGMT_EAP_SUITE_B_192):
        return "8021x"
    if combined & NM_AP_SEC_KEY_MGMT_PSK:
        return "psk"
    if combined & (NM_AP_SEC_KEY_MGMT_OWE | NM_AP_SEC_KEY_MGMT_OWE_TM):
        return "owe"
    if flags & NM_AP_FLAG_PRIVACY:
        return "wep"
    return "open"


def merge_access_points_by_ssid(entries):
    """Make one entry for each network name from the list of access points.

    A network can have more than one access point. The strongest one
    represents the network. "connected" is True if one of them is connected.
    Access points without a name are left out.
    """
    groups = {}
    for entry in entries:
        ssid = entry["ssid"]
        if not ssid:
            continue
        groups.setdefault(ssid, []).append(entry)

    merged = []
    for ssid, group in groups.items():
        strongest = max(group, key=lambda e: e["strength"])
        merged.append({
            "ssid": ssid,
            "strength": strongest["strength"],
            "security": strongest["security"],
            "path": strongest["path"],
            "connected": any(e["connected"] for e in group),
        })
    return merged


def find_known_profile_for_ssid(connections, ssid):
    """The path of the saved profile for this network name, or None.

    NetworkManager has no link from an access point to a profile, so the
    names are compared. Profiles that are not for WiFi are left out.
    """
    for path, settings in connections:
        wireless = settings.get("802-11-wireless")
        if wireless is None:
            continue
        ssid_prop = wireless.get("ssid")
        if ssid_prop is None:
            continue
        if decode_ssid(ssid_prop[1]) == ssid:
            return path
    return None


def known_profile_fields(settings_dict):
    """Get (auto_connect, hidden, last_connected_iso) from the settings of a
    profile.

    If `autoconnect` is not in the settings, it is True. If `hidden` is not
    there, it is False.
    """
    connection = settings_dict.get("connection", {})
    wireless = settings_dict.get("802-11-wireless", {})

    autoconnect_prop = connection.get("autoconnect")
    auto_connect = autoconnect_prop[1] if autoconnect_prop is not None else True

    hidden_prop = wireless.get("hidden")
    hidden = hidden_prop[1] if hidden_prop is not None else False

    timestamp_prop = connection.get("timestamp")
    timestamp = timestamp_prop[1] if timestamp_prop is not None else 0
    last_connected = _epoch_to_iso(timestamp) if timestamp else None

    return auto_connect, hidden, last_connected


def _epoch_to_iso(epoch_seconds):
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_wifi_network(merged_ap, known_profile_settings):
    """Make a WifiNetwork from an access point entry and the settings of its
    profile, or None if there is no profile.
    """
    if known_profile_settings is not None:
        auto_connect, hidden, last_connected = known_profile_fields(known_profile_settings)
        known = True
    else:
        auto_connect = hidden = last_connected = None
        known = False
    return WifiNetwork(
        ssid=merged_ap["ssid"],
        connected=merged_ap["connected"],
        signal=merged_ap["strength"],
        known=known,
        security=merged_ap["security"],
        auto_connect=auto_connect,
        hidden=hidden,
        last_connected=last_connected,
    )


def _scan_completed(baseline, live):
    """True if a scan completed after `baseline`.

    NetworkManager does not tell if a scan is in progress. It gives only the
    time of the last completed scan. `baseline` is that time from before the
    scan started.
    """
    if baseline is None:
        return True
    if live is None:
        return False
    return live > baseline


def _scan_timed_out(started, now, timeout=SCAN_TIMEOUT_SECONDS):
    if started is None:
        return False
    return (now - started) > timeout


def _activation_outcome(state):
    """Pure logic: NMActiveConnectionState -> "pending"/"success"/
    "failure". Testable without any D-Bus connection."""
    if state == NM_ACTIVE_CONNECTION_STATE_ACTIVATED:
        return "success"
    if state == NM_ACTIVE_CONNECTION_STATE_DEACTIVATED:
        return "failure"
    return "pending"


def _failure_reason_message(reason_code):
    """Change an NMDeviceStateReason into a message. For an unknown reason, the
    message contains its number.
    """
    return _FAILURE_REASON_MESSAGES.get(reason_code, f"connection failed (reason {reason_code})")


def _nm_wifi_mode_label(mode_code):
    """Change an NM80211Mode into the word that iwd uses, or None if it is
    unknown.
    """
    return {
        NM_802_11_MODE_ADHOC: "ad-hoc",
        NM_802_11_MODE_INFRA: "station",
        NM_802_11_MODE_AP: "ap",
        NM_802_11_MODE_MESH: "mesh",
    }.get(mode_code)


def _nm_device_state_label(state_code):
    """Change an NMDeviceState into "connected", "disconnected" or
    "connecting".

    All states between "disconnected" and "activated" are "connecting". For
    an unknown state, the result contains its number.
    """
    if state_code == NM_DEVICE_STATE_UNKNOWN:
        return "unknown"
    if state_code == NM_DEVICE_STATE_UNMANAGED:
        return "unmanaged"
    if state_code == NM_DEVICE_STATE_UNAVAILABLE:
        return "unavailable"
    if state_code == NM_DEVICE_STATE_DISCONNECTED:
        return "disconnected"
    if NM_DEVICE_STATE_DISCONNECTED < state_code < NM_DEVICE_STATE_ACTIVATED:
        return "connecting"
    if state_code == NM_DEVICE_STATE_ACTIVATED:
        return "connected"
    if state_code == NM_DEVICE_STATE_DEACTIVATING:
        return "disconnecting"
    if state_code == NM_DEVICE_STATE_FAILED:
        return "failed"
    return f"state {state_code}"


def _last_scan_to_iso(last_scan_ms, boottime_offset):
    """Change Device.Wireless.LastScan into an ISO 8601 time.

    LastScan is in milliseconds since the start of the computer
    (CLOCK_BOOTTIME), not since 1970. boottime_offset is the difference
    between the two clocks in seconds. If there was no scan (-1), the result
    is None.
    """
    if last_scan_ms is None or last_scan_ms < 0:
        return None
    return _epoch_to_iso(boottime_offset + last_scan_ms / 1000)


def _build_adapter_info(device_props, wireless_props, wireless_enabled, boottime_offset):
    """Make an AdapterInfo from the D-Bus properties.

    NetworkManager does not have model, vendor and supported_modes, so they
    are None. For boottime_offset, see _last_scan_to_iso().
    """
    return AdapterInfo(
        name=device_props.get("Interface", (None, None))[1],
        address=wireless_props.get("PermHwAddress", (None, None))[1],
        mode=_nm_wifi_mode_label(wireless_props.get("Mode", (None, None))[1]),
        powered=wireless_enabled,
        state=_nm_device_state_label(device_props.get("State", (None, NM_DEVICE_STATE_UNKNOWN))[1]),
        last_scan=_last_scan_to_iso(wireless_props.get("LastScan", (None, -1))[1], boottime_offset),
    )


class NetworkManagerBackend(WifiBackend):
    def __init__(self):
        # The state of the last scan, because NetworkManager does not give
        # it. See is_scanning().
        self._scan_baseline = None
        self._scan_started = None

    def _find_wifi_device(self, connection):
        device_paths = _call(connection, ROOT_PATH, IFACE_ROOT, "GetAllDevices")[0]
        device_types = []
        for path in device_paths:
            device_type = _call(
                connection, path, IFACE_PROPERTIES, "Get", "ss", (IFACE_DEVICE, "DeviceType"),
            )[0][1]
            device_types.append((path, device_type))
        return find_wifi_device_path(device_types)

    def _wifi_device_for_action(self, connection):
        """For something the user asked for: says why it can't be done
        instead of returning None."""
        device_path = self._find_wifi_device(connection)
        if device_path is None:
            raise RuntimeError("no WiFi adapter found")
        return device_path

    def _list_access_point_entries(self, connection, device_path):
        ap_paths = _call(connection, device_path, IFACE_WIRELESS, "GetAllAccessPoints")[0]
        active_ap_path = _call(
            connection, device_path, IFACE_PROPERTIES, "Get", "ss", (IFACE_WIRELESS, "ActiveAccessPoint"),
        )[0][1]
        entries = []
        for ap_path in ap_paths:
            props = _call(connection, ap_path, IFACE_PROPERTIES, "GetAll", "s", (IFACE_AP,))[0]
            ssid = decode_ssid(props["Ssid"][1])
            entries.append({
                "ssid": ssid,
                "strength": props["Strength"][1],
                "security": classify_security(props["Flags"][1], props["WpaFlags"][1], props["RsnFlags"][1]),
                "path": ap_path,
                "connected": ap_path == active_ap_path,
            })
        return entries

    def _list_connections_with_settings(self, connection):
        connection_paths = _call(connection, SETTINGS_PATH, IFACE_SETTINGS, "ListConnections")[0]
        result = []
        for path in connection_paths:
            settings = _call(connection, path, IFACE_CONNECTION, "GetSettings")[0]
            result.append((path, settings))
        return result

    def get_networks(self) -> list[WifiNetwork]:
        """Return all visible networks.

        D-Bus errors are not caught here. The StatusWorker catches them and
        shows them to the user.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = self._find_wifi_device(connection)
            if device_path is None:
                return []

            entries = self._list_access_point_entries(connection, device_path)
            merged = merge_access_points_by_ssid(entries)

            connections = self._list_connections_with_settings(connection)
            settings_by_path = dict(connections)

            networks = []
            for ap in merged:
                profile_path = find_known_profile_for_ssid(connections, ap["ssid"])
                profile_settings = settings_by_path.get(profile_path) if profile_path else None
                networks.append(_build_wifi_network(ap, profile_settings))
            return networks
        finally:
            connection.close()

    def connect(self, ssid: str) -> None:
        """Connect to a network. If this fails, raise an error.

        NetworkManager answers before the connection is complete, so this
        waits for the result.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = self._wifi_device_for_action(connection)

            entries = self._list_access_point_entries(connection, device_path)
            target = next((e for e in entries if e["ssid"] == ssid), None)
            if target is None:
                raise RuntimeError(f"{ssid} is no longer in range")

            connections = self._list_connections_with_settings(connection)
            profile_path = find_known_profile_for_ssid(connections, ssid)

            if profile_path is not None:
                active_path = _call(
                    connection, ROOT_PATH, IFACE_ROOT, "ActivateConnection",
                    "ooo", (profile_path, device_path, target["path"]),
                )[0]
            else:
                # A new profile with only the name of the network.
                # NetworkManager asks our agent for the password
                # (GetSecrets).
                new_settings = {"802-11-wireless": {"ssid": ("ay", ssid.encode("utf-8"))}}
                reply = _call(
                    connection, ROOT_PATH, IFACE_ROOT, "AddAndActivateConnection",
                    "a{sa{sv}}oo", (new_settings, device_path, target["path"]),
                )
                active_path = reply[1]

            self._wait_for_activation(connection, active_path, device_path, ssid)
        finally:
            connection.close()

    def _wait_for_activation(self, connection, active_connection_path, device_path, ssid):
        deadline = time.monotonic() + CONNECT_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            try:
                props = _call(
                    connection, active_connection_path, IFACE_PROPERTIES, "GetAll", "s", (IFACE_ACTIVE_CONNECTION,),
                )[0]
            except DBusErrorResponse:
                # After a failure, NetworkManager removes this object almost
                # immediately, and then the call gives "UnknownMethod". This
                # also means that the connection failed. The reason is on
                # the device, which still exists.
                outcome = "failure"
            else:
                outcome = _activation_outcome(props["State"][1])
            if outcome == "success":
                return
            if outcome == "failure":
                _state, reason = _call(
                    connection, device_path, IFACE_PROPERTIES, "Get", "ss", (IFACE_DEVICE, "StateReason"),
                )[0][1]
                raise RuntimeError(f"Failed to connect to {ssid} — {_failure_reason_message(reason)}")
            time.sleep(CONNECT_POLL_INTERVAL_SECONDS)
        raise TimeoutError(f"Connecting to {ssid} timed out after {CONNECT_TIMEOUT_SECONDS}s")

    def disconnect(self) -> None:
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = self._find_wifi_device(connection)
            if device_path:
                _call(connection, device_path, IFACE_DEVICE, "Disconnect")
        finally:
            connection.close()

    def scan(self) -> None:
        """Start a scan. It does not wait for the result, see is_scanning()."""
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = self._wifi_device_for_action(connection)
            # The baseline last: with it is_scanning(), polled on another
            # thread, starts to look at both.
            self._scan_started = time.monotonic()
            self._scan_baseline = self._get_last_scan(connection, device_path)
            _call(connection, device_path, IFACE_WIRELESS, "RequestScan", "a{sv}", ({},))
        finally:
            connection.close()

    def is_scanning(self) -> bool:
        """True while a scan from this backend is in progress.

        A scan that a different program started is not known here, because
        NetworkManager does not tell.
        """
        if self._scan_baseline is None:
            return False
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = self._find_wifi_device(connection)
            if device_path is None:
                self._scan_baseline = None
                self._scan_started = None
                return False
            live = self._get_last_scan(connection, device_path)
            if _scan_completed(self._scan_baseline, live) or _scan_timed_out(self._scan_started, time.monotonic()):
                self._scan_baseline = None
                self._scan_started = None
                return False
            return True
        finally:
            connection.close()

    def _get_last_scan(self, connection, device_path):
        return _call(connection, device_path, IFACE_PROPERTIES, "Get", "ss", (IFACE_WIRELESS, "LastScan"))[0][1]

    def forget(self, ssid: str) -> None:
        """Delete the saved profile of this network. If there is none, do
        nothing.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            connections = self._list_connections_with_settings(connection)
            profile_path = find_known_profile_for_ssid(connections, ssid)
            if profile_path is not None:
                _call(connection, profile_path, IFACE_CONNECTION, "Delete")
        finally:
            connection.close()

    def connect_hidden(self, ssid: str) -> None:
        """Connect to a hidden network.

        This is the same as connect() for a new network, but with
        hidden=True. The call needs an access point, so it uses the first
        one that has no name.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = self._wifi_device_for_action(connection)
            entries = self._list_access_point_entries(connection, device_path)
            target = next((e for e in entries if not e["ssid"]), None)
            target_path = target["path"] if target is not None else "/"
            new_settings = {"802-11-wireless": {
                "ssid": ("ay", ssid.encode("utf-8")),
                "hidden": ("b", True),
            }}
            reply = _call(
                connection, ROOT_PATH, IFACE_ROOT, "AddAndActivateConnection",
                "a{sa{sv}}oo", (new_settings, device_path, target_path),
            )
            self._wait_for_activation(connection, reply[1], device_path, ssid)
        finally:
            connection.close()

    def get_adapter_info(self) -> AdapterInfo | None:
        """Return an AdapterInfo, or None if there is no WiFi device."""
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = self._find_wifi_device(connection)
            if device_path is None:
                return None
            device_props = _call(connection, device_path, IFACE_PROPERTIES, "GetAll", "s", (IFACE_DEVICE,))[0]
            wireless_props = _call(connection, device_path, IFACE_PROPERTIES, "GetAll", "s", (IFACE_WIRELESS,))[0]
            wireless_enabled = _call(
                connection, ROOT_PATH, IFACE_PROPERTIES, "Get", "ss", (IFACE_ROOT, "WirelessEnabled"),
            )[0][1]
            # LastScan uses a different clock, see _last_scan_to_iso().
            boottime_offset = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
            return _build_adapter_info(device_props, wireless_props, wireless_enabled, boottime_offset)
        finally:
            connection.close()

    def set_powered(self, powered: bool) -> None:
        """Turn WiFi on or off. NetworkManager has one switch for all WiFi
        devices.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            _call(
                connection, ROOT_PATH, IFACE_PROPERTIES, "Set",
                "ssv", (IFACE_ROOT, "WirelessEnabled", ("b", powered)),
            )
        finally:
            connection.close()

    def get_connection_diagnostics(self) -> ConnectionDiagnostics | None:
        """Return data about the current connection, or None if there is none.

        - frequency, security: from the active access point.
        - channel: calculated from the frequency.
        - tx_bitrate: from Device.Wireless, changed from Kb/s to Mb/s.
        - rssi, rx_bitrate: from `iw`, see _read_iw_link().
        - ip_address: from netinfo.get_ipv4_address().
        - cipher: None, because NetworkManager does not give it.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = self._find_wifi_device(connection)
            if device_path is None:
                return None
            active_ap_path = _call(
                connection, device_path, IFACE_PROPERTIES, "Get", "ss", (IFACE_WIRELESS, "ActiveAccessPoint"),
            )[0][1]
            if active_ap_path in (None, "/"):
                return None
            ap_props = _call(connection, active_ap_path, IFACE_PROPERTIES, "GetAll", "s", (IFACE_AP,))[0]
            wireless_props = _call(connection, device_path, IFACE_PROPERTIES, "GetAll", "s", (IFACE_WIRELESS,))[0]
            iface_name = _call(
                connection, device_path, IFACE_PROPERTIES, "Get", "ss", (IFACE_DEVICE, "Interface"),
            )[0][1]
            bitrate_kbps = wireless_props.get("Bitrate", (None, None))[1]
            frequency = ap_props.get("Frequency", (None, None))[1]
            rssi, rx_bitrate = _read_iw_link(iface_name) if iface_name else (None, None)
            return ConnectionDiagnostics(
                frequency=frequency,
                channel=frequency_to_channel(frequency),
                security=classify_security(
                    ap_props.get("Flags", (None, 0))[1],
                    ap_props.get("WpaFlags", (None, 0))[1],
                    ap_props.get("RsnFlags", (None, 0))[1],
                ),
                rssi=rssi,
                tx_bitrate=bitrate_kbps / 1000 if bitrate_kbps else None,
                rx_bitrate=rx_bitrate,
                ip_address=netinfo.get_ipv4_address(iface_name) if iface_name else None,
            )
        finally:
            connection.close()
