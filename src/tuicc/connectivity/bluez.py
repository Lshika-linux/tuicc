"""bluez backend — talks to bluez directly over D-Bus (org.bluez)
rather than shelling out to bluetoothctl. Mirrors iwd.py's shape:
short-lived io.blocking connections (one per call), a pure
objects-dict-parsing function kept separate from the D-Bus I/O for
testability, no internal try/except hiding a real failure behind an
empty list (VISION.md's R3 — the bluetoothctl-based version this
replaces already learned that lesson once).

Migrated off bluetoothctl for R4: `bluetoothctl devices Paired` only
ever lists already-paired devices, so a brand-new device could never
be discovered or paired from inside tuicc. GetManagedObjects() walks
every org.bluez.Device1 object bluez currently knows about — paired or
not — and Device1.Pair() (which this backend's connect() now calls
first for an unpaired device) is what actually drives the BluezAgent
registered in bluez_agent.py, the same one-keypress "Connect() just
works, an agent handles the interactive part" shape iwd.py already has
for unknown wifi networks.
"""

import threading
import time

from tuicc.connectivity.base import BluetoothBackend
from tuicc.connectivity.model import BluetoothDevice, BluetoothAdapterInfo
from tuicc.connectivity.util import dbus_call, open_dbus_connection

BUS_NAME = "org.bluez"

# Device1.Pair() blocks until the full BluezAgent round-trip resolves:
# bluez calls our registered agent's RequestConfirmation/
# RequestAuthorization (which publishes an AgentMailbox request and
# returns immediately — see agent_mailbox.py's own module docstring),
# and bluez's Pair() call itself only gets its reply once the user
# actually answers, all the way over in main.py's mode_stack
# "connectivity_pairing" tier — same reasoning as iwd.py's CONNECT_TIMEOUT_SECONDS.
# If the user walks away, bluez's own agent request timeout eventually
# cancels it from bluez's side, sending our agent Cancel — BluezAgent's
# dispatch loop notices that immediately (it never blocks waiting on
# us), so this Pair() call fails with a real bluez error long before
# this deadline matters.
PAIR_TIMEOUT_SECONDS = 120

# Device1.Connect() on an already-paired device is a plain (non-
# interactive) operation, but real devices can be slow to accept a
# connection — more headroom than a plain property read, not the full
# interactive PAIR_TIMEOUT_SECONDS.
CONNECT_TIMEOUT_SECONDS = 30

# How long connect() waits for a powered-off adapter to report
# Powered=true after asking it to power on. bluez normally replies to
# the Set only once the controller is up, but that's not part of its
# documented contract, so connect() confirms by reading the property
# back rather than trusting the reply alone.
POWER_ON_TIMEOUT_SECONDS = 5
POWER_ON_POLL_SECONDS = 0.1

# How long one StartDiscovery() window stays open — see
# start_discovery()'s own docstring for why this needs a dedicated
# background thread at all, not just a plain D-Bus call.
DISCOVERY_WINDOW_SECONDS = 15


NO_ADAPTER = "no Bluetooth adapter found"


def _call(connection, path, interface, member, signature="", body=(), timeout=5):
    return dbus_call(connection, BUS_NAME, path, interface, member, signature, body, timeout)


def find_devices_in_objects(objects):
    """Pure logic half of get_devices(): given the dict returned by
    ObjectManager.GetManagedObjects (path -> {interface: props}),
    return one BluetoothDevice per object implementing
    org.bluez.Device1 — paired or not, per this module's own docstring.
    Testable without any D-Bus connection.
    """
    devices = []
    for interfaces in objects.values():
        device_props = interfaces.get("org.bluez.Device1")
        if device_props is None:
            continue
        devices.append(_device_from_props(device_props, interfaces.get("org.bluez.Battery1")))
    return devices


def _device_from_props(device_props, battery_props):
    # Alias is always present (bluez defaults it to Name, or the
    # address itself if neither the device nor the user ever set one)
    # — Name is optional (only present once bluez has actually learned
    # it from the device), so Alias is the reliable one to display.
    name = device_props["Alias"][1]
    battery = battery_props["Percentage"][1] if battery_props is not None else None
    # Icon/RSSI are genuinely optional in bluez's own reply (Icon: only
    # once bluez has a class-based guess; RSSI: only while the device
    # is actively visible in a scan) — .get() rather than [...], same
    # "absent means unknown, not a KeyError" handling every other
    # optional D-Bus property in this codebase gets.
    icon_prop = device_props.get("Icon")
    address_type_prop = device_props.get("AddressType")
    rssi_prop = device_props.get("RSSI")
    return BluetoothDevice(
        id=device_props["Address"][1],
        name=name,
        connected=device_props["Connected"][1],
        battery=battery,
        paired=device_props["Paired"][1],
        trusted=device_props["Trusted"][1],
        blocked=device_props["Blocked"][1],
        icon=icon_prop[1] if icon_prop is not None else None,
        address_type=address_type_prop[1] if address_type_prop is not None else None,
        rssi=rssi_prop[1] if rssi_prop is not None else None,
    )


def find_device_path_in_objects(objects, device_id):
    """The object path of the Device1 object whose Address matches
    device_id (a MAC address) — device paths are derived from the
    owning adapter's own path (which isn't guaranteed to be `hci0`),
    so this walks the tree rather than assuming a fixed prefix, same
    reasoning as iwd.py's find_station_path_in_objects.
    """
    for path, interfaces in objects.items():
        device_props = interfaces.get("org.bluez.Device1")
        if device_props is not None and device_props["Address"][1] == device_id:
            return path
    return None


def find_adapter_path_in_objects(objects):
    for path, interfaces in objects.items():
        if "org.bluez.Adapter1" in interfaces:
            return path
    return None


def adapter_to_power_on(objects, device_path):
    """Pure logic half of connect()'s power-on step: the object path of
    the adapter that owns device_path if that adapter is currently
    powered off, else None (already on, or no adapter found — in the
    latter case Connect() itself fails with bluez's own error, which is
    more accurate than anything guessed here).

    The owning adapter comes from Device1.Adapter, not
    find_adapter_path_in_objects(): with more than one adapter, the
    first one found isn't necessarily the one this device belongs to.
    Falls back to it only when the property is absent.
    """
    adapter_prop = objects[device_path]["org.bluez.Device1"].get("Adapter")
    adapter_path = adapter_prop[1] if adapter_prop is not None else find_adapter_path_in_objects(objects)
    adapter_props = objects.get(adapter_path, {}).get("org.bluez.Adapter1")
    if adapter_props is None:
        return None
    powered_prop = adapter_props.get("Powered")
    if powered_prop is not None and powered_prop[1]:
        return None
    return adapter_path


def _adapter_interface_name(path):
    """The adapter's own interface id (e.g. "hci0") — the last segment
    of its D-Bus object path (e.g. "/org/bluez/hci0"). Deliberately NOT
    Adapter1's own "Name" property, which is the machine's Bluetooth
    broadcast name (its hostname, by default — confirmed live,
    "node1" on this machine's own adapter), not an interface
    identifier — see BluetoothAdapterInfo.name's own docstring.
    """
    return path.rsplit("/", 1)[-1]


def _build_bluetooth_adapter_info(path, props):
    """Pure logic half of get_adapter_info() — testable without a real
    D-Bus connection. `props` is Adapter1's own GetAll reply.
    """
    address_prop = props.get("Address")
    powered_prop = props.get("Powered")
    pairable_prop = props.get("Pairable")
    return BluetoothAdapterInfo(
        name=_adapter_interface_name(path),
        address=address_prop[1] if address_prop is not None else None,
        powered=powered_prop[1] if powered_prop is not None else None,
        pairable=pairable_prop[1] if pairable_prop is not None else None,
    )


def _get_managed_objects(connection):
    return _call(connection, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")[0]


def _power_on_and_wait(connection, adapter_path):
    """Sets Adapter1.Powered=true, then reads it back until it reports
    true. Raises TimeoutError if it never does, so the failed connect
    shows up as an action error instead of a confusing NotReady from
    the Connect() that would follow.
    """
    _call(
        connection, adapter_path, "org.freedesktop.DBus.Properties", "Set",
        "ssv", ("org.bluez.Adapter1", "Powered", ("b", True)),
    )
    deadline = time.monotonic() + POWER_ON_TIMEOUT_SECONDS
    while True:
        powered = _call(
            connection, adapter_path, "org.freedesktop.DBus.Properties", "Get",
            "ss", ("org.bluez.Adapter1", "Powered"),
        )[0][1]
        if powered:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Bluetooth adapter did not power on within {POWER_ON_TIMEOUT_SECONDS}s")
        time.sleep(POWER_ON_POLL_SECONDS)


class BluezBackend(BluetoothBackend):
    def __init__(self):
        # Set only while a discovery window (see start_discovery()) is
        # currently running — lets stop_discovery() cut it short, and
        # lets a redundant start_discovery() while one's already
        # running be a no-op instead of opening a second, overlapping
        # StartDiscovery() session.
        self._discovery_stop = None

    def get_devices(self) -> list[BluetoothDevice]:
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            return find_devices_in_objects(_get_managed_objects(connection))
        finally:
            connection.close()

    def connect(self, device_id: str) -> None:
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            objects = _get_managed_objects(connection)
            device_path = find_device_path_in_objects(objects, device_id)
            if device_path is None:
                raise RuntimeError("the device is no longer in range")
            # A remembered device stays listed while the radio is off,
            # so Enter on it should just work instead of failing with
            # bluez's NotReady: power the adapter on first, in this same
            # action, so Connect() can't run before the radio is up.
            adapter_path = adapter_to_power_on(objects, device_path)
            if adapter_path is not None:
                _power_on_and_wait(connection, adapter_path)
            device_props = objects[device_path]["org.bluez.Device1"]
            if not device_props["Paired"][1]:
                # See PAIR_TIMEOUT_SECONDS' own comment — an unpaired
                # device's Pair() blocks on the full BluezAgent
                # round-trip, not just a plain D-Bus call.
                _call(connection, device_path, "org.bluez.Device1", "Pair", timeout=PAIR_TIMEOUT_SECONDS)
            _call(connection, device_path, "org.bluez.Device1", "Connect", timeout=CONNECT_TIMEOUT_SECONDS)
        finally:
            connection.close()

    def disconnect(self, device_id: str) -> None:
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = find_device_path_in_objects(_get_managed_objects(connection), device_id)
            if device_path:
                _call(connection, device_path, "org.bluez.Device1", "Disconnect")
        finally:
            connection.close()

    def start_discovery(self) -> None:
        """Starts the discovery right here, so a refusal is this
        action's own error; only the waiting and the StopDiscovery
        happen on a thread. It keeps the connection open meanwhile, see
        CLAUDE/NOTES/design-decisions.md#bluez-discovery-connection for
        why that's required, not a style choice. No-op if a discovery
        window is already running.
        """
        if self._discovery_stop is not None:
            return
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            objects = _get_managed_objects(connection)
            adapter_path = find_adapter_path_in_objects(objects)
            if adapter_path is None:
                raise RuntimeError(NO_ADAPTER)
            if not objects[adapter_path]["org.bluez.Adapter1"].get("Powered", ("b", True))[1]:
                raise RuntimeError("Bluetooth is off")
            _call(connection, adapter_path, "org.bluez.Adapter1", "StartDiscovery")
        except BaseException:
            connection.close()
            raise
        self._discovery_stop = threading.Event()
        threading.Thread(
            target=self._end_discovery_later, args=(connection, adapter_path, self._discovery_stop), daemon=True,
        ).start()

    def _end_discovery_later(self, connection, adapter_path, stop_event):
        try:
            # Ends early if stop_discovery() sets the event.
            stop_event.wait(timeout=DISCOVERY_WINDOW_SECONDS)
            _call(connection, adapter_path, "org.bluez.Adapter1", "StopDiscovery")
        except Exception:
            pass  # the radio went off or bluetoothd exited, and the discovery ended with it
        finally:
            connection.close()
            self._discovery_stop = None

    def stop_discovery(self) -> None:
        if self._discovery_stop is not None:
            self._discovery_stop.set()

    def is_discovering(self) -> bool:
        """Adapter1.Discovering — the real ground truth, not this
        backend's own _discovery_stop tracking (which wouldn't know
        about discovery started by bluetoothctl or another app).
        Polled as its own StatusWorker Domain, same reason
        IwdBackend.is_scanning() is: is_pending("bluetooth", ...) alone
        clears almost immediately since start_discovery() itself
        returns fast, which would make the "Discovering…" label flicker.
        """
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            adapter_path = find_adapter_path_in_objects(_get_managed_objects(connection))
            if adapter_path is None:
                return False
            props = _call(connection, adapter_path, "org.freedesktop.DBus.Properties", "GetAll",
                           "s", ("org.bluez.Adapter1",))[0]
            discovering_prop = props.get("Discovering")
            return discovering_prop[1] if discovering_prop is not None else False
        finally:
            connection.close()

    def get_adapter_info(self) -> BluetoothAdapterInfo | None:
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            adapter_path = find_adapter_path_in_objects(_get_managed_objects(connection))
            if adapter_path is None:
                return None
            props = _call(connection, adapter_path, "org.freedesktop.DBus.Properties", "GetAll",
                           "s", ("org.bluez.Adapter1",))[0]
            return _build_bluetooth_adapter_info(adapter_path, props)
        finally:
            connection.close()

    def set_powered(self, powered: bool) -> None:
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            adapter_path = find_adapter_path_in_objects(_get_managed_objects(connection))
            if adapter_path is None:
                raise RuntimeError(NO_ADAPTER)
            _call(
                connection, adapter_path, "org.freedesktop.DBus.Properties", "Set",
                "ssv", ("org.bluez.Adapter1", "Powered", ("b", powered)),
            )
        finally:
            connection.close()

    def set_pairable(self, pairable: bool) -> None:
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            adapter_path = find_adapter_path_in_objects(_get_managed_objects(connection))
            if adapter_path is None:
                raise RuntimeError(NO_ADAPTER)
            _call(
                connection, adapter_path, "org.freedesktop.DBus.Properties", "Set",
                "ssv", ("org.bluez.Adapter1", "Pairable", ("b", pairable)),
            )
        finally:
            connection.close()

    def set_trusted(self, device_id: str, trusted: bool) -> None:
        connection = open_dbus_connection(bus="SYSTEM")
        try:
            device_path = find_device_path_in_objects(_get_managed_objects(connection), device_id)
            if device_path is None:
                raise RuntimeError("the device is no longer paired")
            _call(
                connection, device_path, "org.freedesktop.DBus.Properties", "Set",
                "ssv", ("org.bluez.Device1", "Trusted", ("b", trusted)),
            )
        finally:
            connection.close()
