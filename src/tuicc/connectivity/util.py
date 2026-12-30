"""Shared helpers for connectivity backends."""

import contextlib

from jeepney import DBusAddress, DBusErrorResponse, MessageFlag, MessageType, new_method_call
from jeepney.io import blocking

NOT_RUNNING_ERRORS = (
    "org.freedesktop.DBus.Error.ServiceUnknown",
    "org.freedesktop.DBus.Error.NameHasNoOwner",
)


class DBusCallError(DBusErrorResponse):
    """An error reply of a daemon. The text is only its message, without the
    long D-Bus name, so that it fits in a box.
    """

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
    """Call a D-Bus method and return the body of the reply.

    This works with both connection types of jeepney. The default timeout is
    5 s. A call that waits for the user needs a longer one.

    If the daemon replies with an error, raise a DBusCallError.

    The call never starts a service. A poll must not start a daemon that the
    user stopped, or iwd when a different program controls the WiFi.
    """
    addr = DBusAddress(path, bus_name=bus_name, interface=interface)
    msg = new_method_call(addr, member, signature, body)
    msg.header.flags |= MessageFlag.no_auto_start
    reply = connection.send_and_get_reply(msg, timeout=timeout)
    if reply.header.message_type == MessageType.error:
        raise DBusCallError(reply, bus_name)
    return reply.body


def decode_ssid(ssid_bytes: bytes) -> str:
    """Change the name of a network from bytes into text.

    NetworkManager gives bytes, and they are not always correct UTF-8. Bytes
    that are not correct are replaced.
    """
    return bytes(ssid_bytes).decode("utf-8", errors="replace")
