"""The agent for iwd: receives the question for a WiFi password.

connect() in iwd.py calls Connect(), and iwd then calls RequestPassphrase of
this agent. The user answers in the main thread, see agent_mailbox.py.

An agent is not a domain, because it must wait for calls all the time. Its
connection must stay open, so it uses jeepney.io.threading and not
io.blocking.
"""

from dataclasses import dataclass

from jeepney import HeaderFields, MessageFlag, new_error

from tuicc.connectivity.dbus_agent import DBusAgentBase, UNREGISTER_TIMEOUT_SECONDS
from tuicc.connectivity.base import WifiAgent
from tuicc.connectivity.util import dbus_call

BUS_NAME = "net.connman.iwd"
AGENT_MANAGER_PATH = "/net/connman/iwd"
AGENT_MANAGER_INTERFACE = "net.connman.iwd.AgentManager"
AGENT_PATH = "/org/tuicc/WifiAgent"

CANCELED_ERROR = "net.connman.iwd.Agent.Error.Canceled"
UNKNOWN_METHOD_ERROR = "org.freedesktop.DBus.Error.UnknownMethod"


@dataclass
class PassphraseRequest:
    ssid: str
    network_path: str
    _msg: object  # the D-Bus message that gets the answer


def build_reply_for(member, request, answer):
    """The answer for a D-Bus call: ("return", signature, body) or ("error",
    name, body).

    `answer` is the text of the user, for RequestPassphrase only. This
    function does not use D-Bus, so that tests can call it.
    """
    if member == "RequestPassphrase":
        return "return", "s", (answer,)
    if member in ("RequestPrivateKeyPassphrase", "RequestUserNameAndPassword", "RequestUserPassword"):
        # Networks with a user name and password (EAP) are not supported.
        # Reply with an error.
        return "error", CANCELED_ERROR, ()
    return "error", UNKNOWN_METHOD_ERROR, ()


class IwdAgent(DBusAgentBase, WifiAgent):
    BUS_NAME = BUS_NAME
    AGENT_PATH = AGENT_PATH

    def _register(self):
        dbus_call(
            self._router, BUS_NAME, AGENT_MANAGER_PATH, AGENT_MANAGER_INTERFACE,
            "RegisterAgent", "o", (AGENT_PATH,),
        )

    def _unregister(self):
        dbus_call(
            self._router, BUS_NAME, AGENT_MANAGER_PATH, AGENT_MANAGER_INTERFACE,
            "UnregisterAgent", "o", (AGENT_PATH,), timeout=UNREGISTER_TIMEOUT_SECONDS,
        )

    def reply_passphrase(self, passphrase: str) -> None:
        """Send the password to iwd. The main thread calls this, which is safe
        because DBusRouter.send() has a lock.
        """
        request = self.mailbox.pop_request()
        if request is None:
            return
        kind, sig, body = build_reply_for("RequestPassphrase", request, passphrase)
        self._send_reply(request._msg, kind, sig, body)

    def cancel_current(self) -> None:
        """Tell iwd that the user canceled the question (Esc)."""
        request = self.mailbox.pop_request()
        if request is None:
            return
        self._send(new_error(request._msg, CANCELED_ERROR))

    def _handle_message(self, msg):
        member = msg.header.fields.get(HeaderFields.member)
        no_reply = bool(msg.header.flags & MessageFlag.no_reply_expected)

        if member in ("Cancel", "Release"):
            # iwd canceled its question, for example because the network is
            # gone. Remove the question. iwd does not wait for an answer to
            # it.
            self.mailbox.pop_request()
            return

        if member == "RequestPassphrase":
            network_path = msg.body[0]
            ssid = self._lookup_network_name(network_path)
            self.mailbox.publish(PassphraseRequest(ssid=ssid, network_path=network_path, _msg=msg))
            return

        # An unknown method. Reply with an error, so that iwd does not wait.
        kind, name, body = build_reply_for(member, None, None)
        if not no_reply:
            self._send_reply(msg, kind, name, body)

    def _lookup_network_name(self, network_path):
        props = dbus_call(
            self._router, BUS_NAME, network_path, "org.freedesktop.DBus.Properties", "GetAll",
            "s", ("net.connman.iwd.Network",),
        )[0]
        return props["Name"][1]
