"""bluez backend: uses the D-Bus interface org.bluez.

It does not use bluetoothctl, because that lists only paired devices.
GetManagedObjects() gives all devices that bluez knows. For a new device,
connect() calls Pair() first, and bluez asks our agent (bluez_agent.py).

Each call opens its own connection. Errors are not caught here, the
StatusWorker shows them.
"""

import threading
import time

from tuicc.connectivity.base import BluetoothBackend
from tuicc.connectivity.model import BluetoothDevice, BluetoothAdapterInfo
from tuicc.connectivity.util import dbus_call, open_dbus_connection

BUS_NAME = "org.bluez"

# The maximum time for Pair(). bluez answers only after the user answered
# the question, so the time must be long. If the user does not answer, bluez
# cancels the request before this time.
PAIR_TIMEOUT_SECONDS = 120

# The maximum time for Connect() with a paired device. Some devices are
# slow.
CONNECT_TIMEOUT_SECONDS = 30

# The maximum time to wait until the adapter is on. connect() reads the
# property again, because bluez does not promise that the adapter is on
# after the reply.
POWER_ON_TIMEOUT_SECONDS = 5
POWER_ON_POLL_SECONDS = 0.1

# How long a search for devices runs, see start_discovery().
DISCOVERY_WINDOW_SECONDS = 15


NO_ADAPTER = "no Bluetooth adapter found"


def _call(connection, path, interface, member, signature="", body=(), timeout=5):
    return dbus_call(connection, BUS_NAME, path, interface, member, signature, body, timeout)


def find_devices_in_objects(objects):
    """Make one BluetoothDevice for each org.bluez.Device1 in the reply of
    GetManagedObjects(), paired or not.
    """
    devices = []
    for interfaces in objects.values():
        device_props = interfaces.get("org.bluez.Device1")
        if device_props is None:
            continue
        devices.append(_device_from_props(device_props, interfaces.get("org.bluez.Battery1")))
    return devices


def _device_from_props(device_props, battery_props):
    # Alias always exists. Name exists only if the device gave one.
    name = device_props["Alias"][1]
    battery = battery_props["Percentage"][1] if battery_props is not None else None
    # Icon and RSSI are optional. RSSI exists only during a search.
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
    """The path of the device with this address, or None. The path contains the
    adapter, which is not always hci0, so all objects are examined.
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
    """The path of the adapter of this device if it is off, or None.

    The path comes from Device1.Adapter, because a computer can have more
    than one adapter. If the device does not have it, the first adapter is
    used.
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
    """The name of the interface ("hci0"), which is the last part of the path.
    The "Name" property of the adapter is the name of the computer.
    """
    return path.rsplit("/", 1)[-1]


def _build_bluetooth_adapter_info(path, props):
    """Make a BluetoothAdapterInfo from the properties of Adapter1."""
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
        # Set while a search runs. stop_discovery() uses it to stop the
        # search, and start_discovery() to not start a second one.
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
            # A paired device is also in the list when the radio is off.
            # Turn the adapter on first, or Connect() fails.
            adapter_path = adapter_to_power_on(objects, device_path)
            if adapter_path is not None:
                _power_on_and_wait(connection, adapter_path)
            device_props = objects[device_path]["org.bluez.Device1"]
            if not device_props["Paired"][1]:
                # Pair() waits for the answer of the user.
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
        """Start a search for devices. If one already runs, do nothing.

        The start is here, so that its error belongs to this action. A
        thread then waits and stops the search. The connection must stay
        open for all of this time, see
        CLAUDE/NOTES/design-decisions.md#bluez-discovery-connection.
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
        """True while bluez searches, also if a different program started the
        search.

        This is a separate domain. start_discovery() ends immediately, so
        its pending state is much too short.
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
