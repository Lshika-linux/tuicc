"""iwd backend — talks to iwd directly over D-Bus (net.connman.iwd)
rather than parsing iwctl's terminal output. iwctl's get-networks
table only shows signal quality as 1-4 colored asterisks meant for
terminal display — the real signal strength (in centi-dBm) is only
available this way, via Station.GetOrderedNetworks().
"""

from tuicc import netinfo
from tuicc.connectivity.base import WifiBackend
from tuicc.connectivity.model import WifiNetwork, AdapterInfo, ConnectionDiagnostics
from tuicc.connectivity.util import DBusCallError, dbus_call, open_dbus_connection

BUS_NAME = "net.connman.iwd"

# Network.Connect() on a network needing credentials it doesn't have
# cached blocks until iwd's own agent round-trip resolves: iwd calls
# our registered IwdAgent's RequestPassphrase (which publishes an
# AgentMailbox request and returns immediately — see agent_mailbox.py's
# own module docstring for why nothing blocks waiting for an answer),
# and iwd's Connect() call itself only gets its reply once the user
# actually types something and confirms, all the way over in main.py's
# mode_stack "connectivity_passphrase" tier. That can legitimately
# take much longer than a plain property read. Generous but bounded:
# if the user just walks away without answering, iwd's own agent-
# request timeout (not under this codebase's control) eventually
# cancels the request from iwd's side, sending our agent Cancel —
# IwdAgent's dispatch loop notices that immediately (it never blocks
# waiting on us), so this Connect() call itself fails with a real iwd
# error long before this deadline matters.
CONNECT_TIMEOUT_SECONDS = 120

NO_ADAPTER = "no WiFi adapter found"


def _call(connection, path, interface, member, signature="", body=(), timeout=5):
    return dbus_call(connection, BUS_NAME, path, interface, member, signature, body, timeout)


CANNOT_CONNECT = "Couldn't connect, the password may be wrong"
# iwd's own words for these are "Argument format is invalid" and
# "Operation failed".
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
    """Same shape as find_station_path_in_objects above, but for
    net.connman.iwd.Device specifically — NOT the same thing as
    "station path" despite normally living on the identical object
    path. Confirmed against a real reference implementation (impala's
    own iwdrs crate: its is_powered()/set_power() both target exactly
    this interface, and its session cache has to handle
    InterfacesAdded/InterfacesRemoved as a matter of course): iwd
    removes the net.connman.iwd.Station interface from a device when
    it powers down (nothing to run a station on with the radio off),
    but the net.connman.iwd.Device interface itself — Powered, Name,
    Address, Adapter, Mode — stays on that same path regardless.
    set_powered()/get_adapter_info() both need this one specifically,
    since they have to keep reaching the device while it's OFF — every
    other method here (get_networks/connect/disconnect/scan/
    is_scanning/forget/connect_hidden) genuinely has nothing to do
    without a live Station and is correctly degraded-empty by
    _find_station_path alone.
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
    """Same shape as find_station_path_in_objects above, for the
    PARENT net.connman.iwd.Adapter object (the physical radio, e.g.
    "phy0") rather than the Device/Station object underneath it —
    needed by get_adapter_info() for Model/Vendor/SupportedModes,
    which live on the Adapter, not the Device.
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
    """A GetAll reply's props dict has each value as a (type_code,
    value) tuple (jeepney's variant convention) — this pulls just the
    value, None if the property is absent entirely rather than KeyError,
    same "degrade honestly" tolerance _security_label()'s unknown-value
    fallback already uses elsewhere in this module.
    """
    entry = props.get(name)
    return entry[1] if entry is not None else None


def _build_adapter_info(adapter_props, device_props, station_props):
    """Pure logic half of get_adapter_info() — testable without a real
    D-Bus connection. Combines all three objects' own property sets
    into one flat AdapterInfo, same "modules/connectivity.py doesn't
    need to know these are 3 separate D-Bus objects" reasoning
    AdapterInfo's own docstring gives. Device's own Powered wins over
    Adapter's when both are present — confirmed live (`busctl
    introspect`, see get_adapter_info()'s own docstring) these are two
    genuinely SEPARATE writable booleans, not the same property seen
    from two objects; Device's is the narrower, station-scoped one,
    the more useful one to *display* here regardless of which one
    set_powered() itself targets for writing.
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
    """Pure logic half of get_connection_diagnostics() — testable
    without a real D-Bus connection. `diagnostics_props` is
    net.connman.iwd.StationDiagnostic.GetDiagnostics()'s own a{sv}
    reply — same (type_code, value) shape as every GetAll() reply
    already parsed in this module, so the existing _prop() helper
    works unchanged even though this came from a method call, not a
    property read. Deliberately narrower than the full real reply —
    see ConnectionDiagnostics' own docstring for which fields were left
    out and why. `ip_address` is passed in rather than looked up here
    (this function stays pure/D-Bus-free) — the caller resolves it via
    netinfo.get_ipv4_address(), a real subprocess call.

    TxBitrate/RxBitrate arrive as u32 in nl80211's own 100kbit/s units
    (see ConnectionDiagnostics' own docstring for the live confirmation)
    — divided by 10 here to land in ConnectionDiagnostics' documented
    Mb/s unit.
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
    """Pure logic half of connect()'s own post-attempt check: given
    Station's Properties.GetAll reply (read immediately after
    Connect() returns) and the network path just attempted, whether the
    connection actually took. See
    CLAUDE/NOTES/design-decisions.md#iwd-connect-false-success for why
    this check exists at all. Testable without any D-Bus connection.
    """
    connected_network = station_props.get("ConnectedNetwork")
    return connected_network is not None and connected_network[1] == network_path


def _network_name_connected_known(connection, network_path):
    """'known' means iwd has stored credentials for this network —
    Connect() works without a password prompt for these; an unknown
    network connects via an interactive passphrase prompt instead (see
    agent_mailbox.py/iwd_agent.py), so `known` is threaded through
    rather than used to filter networks out. Deliberately lighter than
    _build_wifi_network: connect() below only needs a name to match, so
    it skips the extra KnownNetwork round trip.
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
    """Everything get_networks() surfaces per network, for the row
    itself AND modules/connectivity.py's hover-preview info. `Type`
    (security)/`Name`/`Connected`/`KnownNetwork` all come from the ONE
    Properties.GetAll call below (no extra round trip beyond what this
    backend already made before the preview feature existed) — only
    for networks that ARE known does this make one further GetAll, to
    the KnownNetwork object itself, for AutoConnect/Hidden/
    LastConnectedTime (meaningless for a network with no stored
    profile at all).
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
        """No internal try/except Exception here — a D-Bus failure (iwd
        not running, SYSTEM bus unreachable, ...) propagates naturally,
        so status_worker.StatusWorker's poll wrapper can catch it and
        record last_error instead of it vanishing into a bare `[]`
        indistinguishable from "no networks around" (see CLAUDE/VISION.md's
        R3, no-silent-failure). Only resource cleanup (closing the
        connection) needs its own try/finally — it must run whether
        get_networks succeeds, raises, or returns early.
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
        """Raises on failure — StatusWorker's action-dispatch wrapper
        catches it and records it via get_action_error_for(), which is
        what modules/connectivity.py's hover-preview and the
        passphrase-entry overlay both surface to the user.

        Does its own post-attempt verification rather than trusting a
        clean Connect() return — see
        CLAUDE/NOTES/design-decisions.md#iwd-connect-false-success for
        why: iwd's Connect() can return successfully even when the
        actual authentication attempt failed.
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
                    # See this method's own docstring — Connect()
                    # returning cleanly is NOT proof the connection
                    # actually succeeded.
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
        """Fire-and-forget: Station.Scan() schedules iwd's own scan and
        returns immediately — it does NOT wait for the scan to finish
        or return fresh results. See is_scanning() below for how
        modules/connectivity.py actually knows when the real scan
        (whatever its real duration turns out to be) is still running;
        this call itself being "pending" on StatusWorker only lasts as
        long as this one D-Bus round trip, nowhere near the real scan
        window.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            _call(connection, _station_path_for_action(connection), "net.connman.iwd.Station", "Scan")
        finally:
            connection.close()

    def is_scanning(self) -> bool:
        """Station.Scanning — the real ground truth for whether iwd's
        scan (triggered by scan() or anything else, e.g. iwctl) is
        still in progress. Polled as its own StatusWorker Domain rather
        than folded into get_networks()'s poll: is_pending("wifi", ...)
        alone clears almost immediately since scan() itself returns
        fast, which would make the "Scanning…" label flicker.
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
        """KnownNetwork.Forget() — deletes iwd's own stored credentials
        for this network. Same "walk GetOrderedNetworks, match by name"
        pattern connect() already uses to find the right network path;
        a network with no KnownNetwork object at all (never was known
        to begin with) is silently a no-op, matching connect()'s own
        "not found, nothing happens" tolerance rather than raising.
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
        """Station.ConnectHiddenNetwork() — same agent-passphrase round
        trip as connect() if the network needs credentials (hence the
        same generous CONNECT_TIMEOUT_SECONDS), just addressed by a
        typed name instead of a network object path since a hidden
        network never shows up in GetOrderedNetworks() to begin with.

        KNOWN GAP, deliberately unfixed for now (backlogged, no way to
        test it live currently — see CLAUDE/NOTES/known-limitations.md
        #connect-hidden-silent-failure): unlike connect() above, this
        does NOT verify ConnectedNetwork afterward, so if
        ConnectHiddenNetwork() shares connect()'s own false-success
        quirk on a wrong passphrase (unconfirmed but plausible — same
        Station auth machinery), a wrong passphrase here would silently
        report success instead of raising.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            _call_to_connect(
                connection, _station_path_for_action(connection), "net.connman.iwd.Station", "ConnectHiddenNetwork", "s", (ssid,),
            )
        finally:
            connection.close()

    def get_adapter_info(self) -> AdapterInfo | None:
        """None only when no adapter/device could be found at all —
        see this method's own "genuinely nothing there" contract on
        WifiBackend. The Adapter-vs-Device property split is confirmed
        for real via `busctl introspect net.connman.iwd <path>` (Rafi's
        own machine, 2026-08-15) — Adapter carries Model/Name("phy0")/
        Powered/SupportedModes/Vendor; Device carries Address/Mode/
        Name("wlan0")/Powered (a SEPARATE writable bool from Adapter's
        own — see set_powered()'s own docstring for why that
        distinction turned out to matter a lot).

        Uses _find_device_path (net.connman.iwd.Device), NOT
        _find_station_path (net.connman.iwd.Station), to locate the
        device itself — see find_device_path_in_objects()'s own
        docstring for why: Station gets removed from a powered-down
        device, Device doesn't, and this method's whole point is
        showing accurate info (Powered: no, in particular) exactly
        while the radio is off. Station properties (State/Scanning)
        are still read separately when a Station happens to exist —
        legitimately absent (empty station_props) when it doesn't,
        which _build_adapter_info() already tolerates field-by-field.

        Reuses the Device's own "Adapter" property (its parent
        adapter's object path, present in the same GetAll reply) to
        find the adapter, instead of a second independent
        GetManagedObjects() tree walk — found live: an earlier version
        did two full tree walks per poll, needlessly doubling D-Bus
        round trips on every "wifi_adapter" domain poll. Falls back to
        the tree walk only when there's no device to read "Adapter"
        off of (device_path is None) or it's unexpectedly absent.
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
                # Station may legitimately not exist right now (radio
                # off) — a separate lookup, not assumed to share
                # device_path's own liveness.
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
        """Properties.Set on the DEVICE's own Powered property
        (net.connman.iwd.Device, the wlan0 station object), NOT the
        Adapter's — confirmed live via `busctl introspect` that these
        are two SEPARATE writable booleans, not one property visible
        from two angles, and confirmed against a real reference
        implementation too (impala's own iwdrs crate: is_powered()/
        set_power() both target exactly net.connman.iwd.Device). This
        targets Device deliberately, after an earlier version targeted
        Adapter.Powered and, live-confirmed on Rafi's own machine, took
        the whole physical radio down hard enough that nothing (no
        rescan, no re-init, silence in both the kernel and iwd's own
        log for 2.5 minutes) brought it back without a reboot — see
        CLAUDE/NOTES/known-limitations.md#wifi-power-toggle-disabled
        for the full incident.

        Uses _find_device_path, NOT _find_station_path — the bug that
        made turning the radio back ON silently do nothing in the
        first live retest: iwd removes the Station interface from a
        device once it's powered off (see find_device_path_in_objects()'s
        own docstring), so _find_station_path() returned None the
        moment the radio went off, and set_powered(True) — meant to
        turn it back on — silently no-opped for exactly the same
        reason. net.connman.iwd.Device itself persists regardless of
        power state, which is the whole reason this method needs it
        specifically instead.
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
        """None when nothing is currently connected — checked via
        Station.ConnectedNetwork (the same property _connect_succeeded()
        already relies on as trustworthy) BEFORE calling
        StationDiagnostic.GetDiagnostics() at all, rather than calling
        it unconditionally and hoping it degrades gracefully with
        nothing connected — not verified live whether it does. A real
        failure once actually connected still propagates normally,
        same "no internal try/except" discipline every other method in
        this class has; "not connected" is the only case this method
        treats as expected rather than a failure.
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
            # station_path IS the device's own object path in iwd
            # (Device and Station live on the same object — confirmed
            # live via busctl introspect) — no second path lookup
            # needed to read the interface name off it.
            device_props = _call(
                connection, station_path, "org.freedesktop.DBus.Properties", "GetAll",
                "s", ("net.connman.iwd.Device",),
            )[0]
            iface_name = _prop(device_props, "Name")
            ip_address = netinfo.get_ipv4_address(iface_name) if iface_name else None
            return _build_connection_diagnostics(diagnostics_props, ip_address=ip_address)
        finally:
            connection.close()
