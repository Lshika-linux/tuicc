"""Shared helpers for connectivity backends."""

import contextlib

from jeepney import DBusAddress, DBusErrorResponse, MessageFlag, MessageType, new_method_call
from jeepney.io import blocking

NOT_RUNNING_ERRORS = (
    "org.freedesktop.DBus.Error.ServiceUnknown",
    "org.freedesktop.DBus.Error.NameHasNoOwner",
)


class DBusCallError(DBusErrorResponse):
    """An error reply said in words. jeepney's own text starts with the
    error's long name in brackets, which is all of it that fits in a
    box."""

    def __init__(self, reply, bus_name):
        super().__init__(reply)
        self._service = bus_name.rpartition(".")[2]

    def __str__(self):
        if self.name in NOT_RUNNING_ERRORS:
            return f"{self._service} is not running"
        text = self.data[0] if self.data and isinstance(self.data[0], str) else ""
        return text or self.name


@contextlib.contextmanager
def bus_errors_in_words():
    """For opening a connection: without a D-Bus to connect to, all one
    gets is "[Errno 2] No such file or directory", or a KeyError when
    the environment doesn't say where the session's bus is."""
    try:
        yield
    except (FileNotFoundError, ConnectionRefusedError, KeyError) as e:
        raise ConnectionError("D-Bus is not running") from e


def open_dbus_connection(bus):
    """For backends that open a connection for one request."""
    with bus_errors_in_words():
        return blocking.open_dbus_connection(bus=bus)


def dbus_call(connection, bus_name, path, interface, member, signature="", body=(), timeout=5):
    """Make one D-Bus method call and return its reply body. Shared by
    iwd.py/bluez.py (short-lived `io.blocking.DBusConnection`) and the
    agents (persistent `io.threading.DBusRouter`) — both expose the
    same `send_and_get_reply(msg, timeout=...)` shape, so this stays
    connection-type-agnostic. `timeout` defaults to 5s; a call that can
    legitimately take much longer (e.g. iwd.py's Network.Connect()
    waiting on a full agent passphrase round-trip) must pass its own,
    longer value explicitly.

    Raises DBusCallError when the daemon answers with an error. Its body
    is a plain string, which must never be handed to a caller as data.

    Never makes the bus start the service: with the usual activation
    files a mere poll would bring back a daemon the user has stopped,
    or run iwd next to another program that manages the wifi.
    """
    addr = DBusAddress(path, bus_name=bus_name, interface=interface)
    msg = new_method_call(addr, member, signature, body)
    msg.header.flags |= MessageFlag.no_auto_start
    reply = connection.send_and_get_reply(msg, timeout=timeout)
    if reply.header.message_type == MessageType.error:
        raise DBusCallError(reply, bus_name)
    return reply.body


def decode_ssid(ssid_bytes: bytes) -> str:
    """NetworkManager's AccessPoint.Ssid (and a saved profile's
    802-11-wireless.ssid) is `ay`, a raw byte array — unlike iwd, which
    already hands back a decoded Name string. 802.11 doesn't guarantee
    valid UTF-8, so this tolerantly decodes (replacing anything
    invalid) rather than letting a malformed SSID crash enumeration.
    Shared between networkmanager.py and networkmanager_agent.py — a
    deliberate exception to iwd.py/iwd_agent.py's usual "don't share
    constants between backend and agent" precedent, since this is real
    tested logic with an edge case, not a bare constant.
    """
    return bytes(ssid_bytes).decode("utf-8", errors="replace")
