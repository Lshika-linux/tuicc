"""Data for the WiFi and Bluetooth backends. The two have no common state,
because the user selects their backends separately.
"""

from dataclasses import dataclass


@dataclass
class WifiNetwork:
    ssid: str
    connected: bool
    signal: int | None = None  # 0-100, None if the backend can't report it
    known: bool = True  # False for a freshly-scanned network never connected to before
    # The values below are for the preview. Each backend changes its data
    # into these units and words.
    security: str | None = None  # "open"/"psk"/"8021x"/"wep"/"sae"/"owe", or None if unknown
    auto_connect: bool | None = None  # only meaningful when known=True
    hidden: bool | None = None  # only meaningful when known=True
    last_connected: str | None = None  # ISO 8601 UTC time, or None


@dataclass
class AdapterInfo:
    """The WiFi adapter. The preview shows it for the WiFi header.

    NetworkManager does not have model, vendor and supported_modes, so they
    are None there. Data about the current connection are in
    ConnectionDiagnostics.
    """
    name: str | None = None  # the interface, for example "wlan0"
    address: str | None = None  # MAC
    model: str | None = None
    vendor: str | None = None
    supported_modes: list[str] | None = None
    mode: str | None = None  # "station"/"ap"/"ad-hoc"
    powered: bool | None = None
    state: str | None = None  # raw backend string ("connected"/"disconnected"/...), not normalized
    # ISO 8601 UTC time. Only NetworkManager gives this, for iwd it is None.
    # A scan is often complete before the next poll, so is_scanning() alone
    # does not show that it occurred.
    last_scan: str | None = None


@dataclass
class ConnectionDiagnostics:
    """Data about the current connection.

    `security` is what the two sides agreed on. It can be different from
    WifiNetwork.security: an access point with WPA2 and WPA3 is "psk" there,
    but the connection can use WPA3.

    iwd has more values (RxMode, RxMCS and others). They are not here,
    because their units are not known.

    With NetworkManager, rssi and rx_bitrate come from `iw`, and cipher is
    None. ip_address comes from the system for both backends, see
    netinfo.py.
    """
    frequency: int | None = None  # MHz
    channel: int | None = None
    security: str | None = None  # the text of the backend, for example "WPA3-Personal"
    rssi: int | None = None  # signed dBm
    cipher: str | None = None  # for example "CCMP-128"
    tx_bitrate: float | None = None  # Mb/s
    rx_bitrate: float | None = None  # Mb/s
    ip_address: str | None = None  # IPv4, see netinfo.get_ipv4_address()


@dataclass
class BluetoothDevice:
    id: str
    name: str
    connected: bool
    battery: int | None = None  # 0-100, None if the device doesn't report it
    paired: bool = True  # False for a freshly-discovered, unpaired device
    # The values below are for the preview. They need no more D-Bus calls.
    trusted: bool = False
    blocked: bool = False
    icon: str | None = None  # for example "audio-headphones"
    address_type: str | None = None  # "public" | "random"
    rssi: int | None = None  # dBm, only while bluez searches for devices


@dataclass
class BluetoothAdapterInfo:
    """The Bluetooth adapter. It contains only the values that the user can
    change. For Discoverable there is no action, so it is not here.
    """
    name: str | None = None  # the interface, for example "hci0"
    address: str | None = None  # MAC
    powered: bool | None = None
    pairable: bool | None = None
    # "discovering" is not here. It is the separate domain
    # bluetooth_discovering, because it must be read more often.
