"""iwd backend: uses the D-Bus interface net.connman.iwd.

It does not read the output of iwctl, because that shows the signal only as
1 to 4 stars. D-Bus gives the signal strength as a number.
"""

from tuicc import netinfo
from tuicc.connectivity.base import WifiBackend
from tuicc.connectivity.model import WifiNetwork, AdapterInfo, ConnectionDiagnostics
from tuicc.connectivity.util import DBusCallError, dbus_call, open_dbus_connection

BUS_NAME = "net.connman.iwd"

# The maximum time for Connect(). iwd answers only after the user typed the
# password, so the time must be long. If the user does not answer, iwd
# cancels the request before this time.
CONNECT_TIMEOUT_SECONDS = 120

NO_ADAPTER = "no WiFi adapter found"


def _call(connection, path, interface, member, signature="", body=(), timeout=5):
    return dbus_call(connection, BUS_NAME, path, interface, member, signature, body, timeout)


CANNOT_CONNECT = "Couldn't connect, the password may be wrong"
# The error texts of iwd are "Argument format is invalid" and "Operation
# failed". The user does not understand these.
CONNECT_ERRORS = {
    "net.connman.iwd.InvalidFormat": "A WiFi password has 8 to 63 characters",
    "net.connman.iwd.Failed": CANNOT_CONNECT,
}


def _call_to_connect(connection, path, interface, member, signature="", body=()):
    """Waits for the user to type the password, see CONNECT_TIMEOUT_SECONDS."""
    try:
        return _call(connection, path, interface, member, signature, body, timeout=CONNECT_TIMEOUT_SECONDS)
    except DBusCallError as e:
        if e.name not in CONNECT_ERRORS:
            raise
        raise RuntimeError(CONNECT_ERRORS[e.name]) from e


def find_station_path_in_objects(objects):
    """Pure logic half of _find_station_path: given the dict returned
    by ObjectManager.GetManagedObjects (path -> {interface: props}),
    find the first one implementing net.connman.iwd.Station. Testable
    without any D-Bus connection.
    """
    for path, interfaces in objects.items():
        if "net.connman.iwd.Station" in interfaces:
            return path
    return None


def _find_station_path(connection):
    """The object path of the first device in station mode, found by
    walking net.connman.iwd's ObjectManager tree rather than assuming
    a fixed path (adapter/device numbering isn't guaranteed stable).
    """
    objects = _call(
        connection, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
    )[0]
    return find_station_path_in_objects(objects)


def _station_path_for_action(connection):
    """_find_station_path() for something the user asked for: without a
    station it says why instead of returning None. iwd takes the
    station away while the radio is off, the device itself stays."""
    objects = _call(
        connection, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
    )[0]
    station_path = find_station_path_in_objects(objects)
    if station_path is None:
        raise RuntimeError("WiFi is off" if find_device_path_in_objects(objects) else NO_ADAPTER)
    return station_path


def find_device_path_in_objects(objects):
    """The path of the Device object, or None.

    A Device usually has the same path as its Station. But iwd removes the
    Station when the radio is off, and the Device stays. Thus set_powered()
    and get_adapter_info() must use the Device. The other functions need a
    Station.
    """
    for path, interfaces in objects.items():
        if "net.connman.iwd.Device" in interfaces:
            return path
    return None


def _find_device_path(connection):
    objects = _call(
        connection, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
    )[0]
    return find_device_path_in_objects(objects)


def find_adapter_path_in_objects(objects):
    """The path of the Adapter (the radio, for example "phy0"), or None. Only
    the Adapter has Model, Vendor and SupportedModes.
    """
    for path, interfaces in objects.items():
        if "net.connman.iwd.Adapter" in interfaces:
            return path
    return None


def _find_adapter_path(connection):
    objects = _call(
        connection, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
    )[0]
    return find_adapter_path_in_objects(objects)


def _prop(props, name):
    """Get a value from the properties of a GetAll reply, or None. jeepney
    gives each value as (type_code, value).
    """
    entry = props.get(name)
    return entry[1] if entry is not None else None


def _build_adapter_info(adapter_props, device_props, station_props):
    """Make an AdapterInfo from the properties of the Adapter, Device and
    Station.

    Adapter and Device each have their own Powered value. The one from the
    Device is used, because set_powered() changes that one.
    """
    return AdapterInfo(
        name=_prop(device_props, "Name"),
        address=_prop(device_props, "Address"),
        model=_prop(adapter_props, "Model"),
        vendor=_prop(adapter_props, "Vendor"),
        supported_modes=_prop(adapter_props, "SupportedModes"),
        mode=_prop(device_props, "Mode"),
        powered=_prop(device_props, "Powered") if _prop(device_props, "Powered") is not None else _prop(adapter_props, "Powered"),
        state=_prop(station_props, "State"),
    )


def _build_connection_diagnostics(diagnostics_props, ip_address=None):
    """Make a ConnectionDiagnostics from the reply of GetDiagnostics().

    iwd gives TxBitrate and RxBitrate in units of 100 kbit/s, so they are
    divided by 10. The caller finds ip_address. For the values that are not
    used, see ConnectionDiagnostics.
    """
    tx_bitrate = _prop(diagnostics_props, "TxBitrate")
    rx_bitrate = _prop(diagnostics_props, "RxBitrate")
    return ConnectionDiagnostics(
        frequency=_prop(diagnostics_props, "Frequency"),
        channel=_prop(diagnostics_props, "Channel"),
        security=_prop(diagnostics_props, "Security"),
        rssi=_prop(diagnostics_props, "RSSI"),
        cipher=_prop(diagnostics_props, "PairwiseCipher"),
        tx_bitrate=tx_bitrate / 10 if tx_bitrate is not None else None,
        rx_bitrate=rx_bitrate / 10 if rx_bitrate is not None else None,
        ip_address=ip_address,
    )


def _signal_to_percent(centi_dbm):
    """Rough dBm -> percent mapping: -30 dBm (excellent, very close to
    the AP) is 100%, -90 dBm (unusable) is 0%, linear in between.
    """
    dbm = centi_dbm / 100
    percent = round((dbm + 90) / (90 - 30) * 100)
    return max(0, min(100, percent))


def _connect_succeeded(station_props, network_path):
    """True if the Station is connected to this network. See
    CLAUDE/NOTES/design-decisions.md#iwd-connect-false-success.
    """
    connected_network = station_props.get("ConnectedNetwork")
    return connected_network is not None and connected_network[1] == network_path


def _network_name_connected_known(connection, network_path):
    """Get (name, connected, known) of a network.

    "known" means that iwd has saved this network and does not ask for a
    password. connect() uses this function, because it needs only the name.
    """
    props = _call(
        connection, network_path, "org.freedesktop.DBus.Properties", "GetAll",
        "s", ("net.connman.iwd.Network",),
    )[0]
    name = props["Name"][1]
    connected = props["Connected"][1]
    known = "KnownNetwork" in props
    return name, connected, known


def _build_wifi_network(connection, network_path, signal):
    """Make a WifiNetwork with all data for the row and the preview.

    One GetAll call gives most of the data. A known network needs a second
    call for AutoConnect, Hidden and LastConnectedTime.
    """
    props = _call(
        connection, network_path, "org.freedesktop.DBus.Properties", "GetAll",
        "s", ("net.connman.iwd.Network",),
    )[0]
    known_network = props.get("KnownNetwork")

    auto_connect = hidden = last_connected = None
    if known_network is not None:
        kn_props = _call(
            connection, known_network[1], "org.freedesktop.DBus.Properties", "GetAll",
            "s", ("net.connman.iwd.KnownNetwork",),
        )[0]
        auto_connect = kn_props["AutoConnect"][1]
        hidden = kn_props["Hidden"][1]
        last_connected_prop = kn_props.get("LastConnectedTime")
        last_connected = last_connected_prop[1] if last_connected_prop is not None else None

    return WifiNetwork(
        ssid=props["Name"][1],
        connected=props["Connected"][1],
        signal=signal,
        known=known_network is not None,
        security=props["Type"][1],
        auto_connect=auto_connect,
        hidden=hidden,
        last_connected=last_connected,
    )


class IwdBackend(WifiBackend):
    def get_networks(self) -> list[WifiNetwork]:
        """Return all visible networks.

        D-Bus errors are not caught here. The StatusWorker catches them and
        shows them. If they were changed into an empty list, the user would
        think that there are no networks.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            station_path = _find_station_path(connection)
            if station_path is None:
                return []

            ordered = _call(
                connection, station_path, "net.connman.iwd.Station", "GetOrderedNetworks"
            )[0]

            networks = []
            for network_path, centi_dbm in ordered:
                networks.append(_build_wifi_network(connection, network_path, _signal_to_percent(centi_dbm)))
            return networks
        finally:
            connection.close()

    def connect(self, ssid: str) -> None:
        """Connect to a network. If this fails, raise an error.

        Connect() of iwd can succeed when the password is incorrect. Thus
        this function looks at the Station after the call. See
        CLAUDE/NOTES/design-decisions.md#iwd-connect-false-success.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            station_path = _station_path_for_action(connection)
            ordered = _call(
                connection, station_path, "net.connman.iwd.Station", "GetOrderedNetworks"
            )[0]
            for network_path, _signal in ordered:
                name, _connected, _known = _network_name_connected_known(connection, network_path)
                if name == ssid:
                    _call_to_connect(connection, network_path, "net.connman.iwd.Network", "Connect")
                    # Connect() without an error does not mean that the
                    # connection succeeded.
                    station_props = _call(
                        connection, station_path, "org.freedesktop.DBus.Properties", "GetAll",
                        "s", ("net.connman.iwd.Station",),
                    )[0]
                    if not _connect_succeeded(station_props, network_path):
                        raise RuntimeError(CANNOT_CONNECT)
                    break
            else:
                raise RuntimeError(f"{ssid} is no longer in range")
        finally:
            connection.close()

    def disconnect(self) -> None:
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            station_path = _find_station_path(connection)
            if station_path:
                _call(connection, station_path, "net.connman.iwd.Station", "Disconnect")
        finally:
            connection.close()

    def scan(self) -> None:
        """Start a scan. It does not wait for the result, see is_scanning()."""
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            _call(connection, _station_path_for_action(connection), "net.connman.iwd.Station", "Scan")
        finally:
            connection.close()

    def is_scanning(self) -> bool:
        """True while iwd scans, also if a different program started the scan.

        This is a separate StatusWorker domain. The scan() call ends
        immediately, so its pending state is much too short.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            station_path = _find_station_path(connection)
            if station_path is None:
                return False
            props = _call(
                connection, station_path, "org.freedesktop.DBus.Properties", "GetAll",
                "s", ("net.connman.iwd.Station",),
            )[0]
            scanning_prop = props.get("Scanning")
            return scanning_prop[1] if scanning_prop is not None else False
        finally:
            connection.close()

    def forget(self, ssid: str) -> None:
        """Delete the saved data of this network. If iwd does not know it, do
        nothing.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            station_path = _find_station_path(connection)
            if station_path is None:
                return
            ordered = _call(
                connection, station_path, "net.connman.iwd.Station", "GetOrderedNetworks"
            )[0]
            for network_path, _signal in ordered:
                props = _call(
                    connection, network_path, "org.freedesktop.DBus.Properties", "GetAll",
                    "s", ("net.connman.iwd.Network",),
                )[0]
                if props["Name"][1] != ssid:
                    continue
                known_network = props.get("KnownNetwork")
                if known_network is not None:
                    _call(connection, known_network[1], "net.connman.iwd.KnownNetwork", "Forget")
                break
        finally:
            connection.close()

    def connect_hidden(self, ssid: str) -> None:
        """Connect to a hidden network by its name. iwd can ask for the
        password, the same as in connect().

        This function does not examine the result as connect() does. An
        incorrect password can thus look like a success, see
        CLAUDE/NOTES/known-limitations.md#connect-hidden-silent-failure.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            _call_to_connect(
                connection, _station_path_for_action(connection), "net.connman.iwd.Station", "ConnectHiddenNetwork", "s", (ssid,),
            )
        finally:
            connection.close()

    def get_adapter_info(self) -> AdapterInfo | None:
        """Return an AdapterInfo, or None if there is no device.

        This starts from the Device, not the Station, so it also works when
        the radio is off. The Station data are then empty. The Device gives
        the path of its Adapter, so a second search is not necessary.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = _find_device_path(connection)
            device_props = {}
            station_props = {}
            adapter_path = None
            if device_path is not None:
                device_props = _call(
                    connection, device_path, "org.freedesktop.DBus.Properties", "GetAll",
                    "s", ("net.connman.iwd.Device",),
                )[0]
                adapter_prop = device_props.get("Adapter")
                adapter_path = adapter_prop[1] if adapter_prop is not None else None
                # There is no Station when the radio is off.
                station_path = _find_station_path(connection)
                if station_path is not None:
                    station_props = _call(
                        connection, station_path, "org.freedesktop.DBus.Properties", "GetAll",
                        "s", ("net.connman.iwd.Station",),
                    )[0]
            if adapter_path is None:
                adapter_path = _find_adapter_path(connection)
            if device_path is None and adapter_path is None:
                return None
            adapter_props = {}
            if adapter_path is not None:
                adapter_props = _call(
                    connection, adapter_path, "org.freedesktop.DBus.Properties", "GetAll",
                    "s", ("net.connman.iwd.Adapter",),
                )[0]
            return _build_adapter_info(adapter_props, device_props, station_props)
        finally:
            connection.close()

    def set_powered(self, powered: bool) -> None:
        """Turn the radio on or off.

        This changes Powered of the Device, not of the Adapter. When the
        Adapter was turned off, the radio came back only after a restart of
        the computer, see
        CLAUDE/NOTES/known-limitations.md#wifi-power-toggle-disabled.

        The path must come from the Device. The Station does not exist when
        the radio is off, so it could not be turned on again.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = _find_device_path(connection)
            if device_path is None:
                raise RuntimeError(NO_ADAPTER)
            _call(
                connection, device_path, "org.freedesktop.DBus.Properties", "Set",
                "ssv", ("net.connman.iwd.Device", "Powered", ("b", powered)),
            )
        finally:
            connection.close()

    def get_connection_diagnostics(self) -> ConnectionDiagnostics | None:
        """Return data about the current connection, or None if there is none.

        ConnectedNetwork is examined before the call to GetDiagnostics().
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            station_path = _find_station_path(connection)
            if station_path is None:
                return None
            station_props = _call(
                connection, station_path, "org.freedesktop.DBus.Properties", "GetAll",
                "s", ("net.connman.iwd.Station",),
            )[0]
            if station_props.get("ConnectedNetwork") is None:
                return None
            diagnostics_props = _call(
                connection, station_path, "net.connman.iwd.StationDiagnostic", "GetDiagnostics",
            )[0]
            # Station and Device have the same path, so this path also gives
            # the name of the interface.
            device_props = _call(
                connection, station_path, "org.freedesktop.DBus.Properties", "GetAll",
                "s", ("net.connman.iwd.Device",),
            )[0]
            iface_name = _prop(device_props, "Name")
            ip_address = netinfo.get_ipv4_address(iface_name) if iface_name else None
            return _build_connection_diagnostics(diagnostics_props, ip_address=ip_address)
        finally:
            connection.close()
