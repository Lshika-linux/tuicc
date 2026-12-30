"""The agent for NetworkManager: receives the question for a WiFi password.

It works the same as iwd_agent.py. These parts are different:
- The path of the agent is fixed.
- GetSecrets contains the name of the network, so no other call is
  necessary.
- The answer is a dict in a dict.

This is not tested with a real NetworkManager. The tests examine only the
messages.
"""

from dataclasses import dataclass

from jeepney import HeaderFields, MessageFlag, new_error, new_method_return

from tuicc.connectivity.dbus_agent import DBusAgentBase, UNREGISTER_TIMEOUT_SECONDS
from tuicc.connectivity.base import WifiAgent
from tuicc.connectivity.util import dbus_call, decode_ssid

BUS_NAME = "org.freedesktop.NetworkManager"
AGENT_MANAGER_PATH = "/org/freedesktop/NetworkManager/AgentManager"
AGENT_MANAGER_INTERFACE = "org.freedesktop.NetworkManager.AgentManager"
# NetworkManager calls all agents at this path. REGISTER_IDENTIFIER is a
# name, not a path.
AGENT_PATH = "/org/freedesktop/NetworkManager/SecretAgent"
REGISTER_IDENTIFIER = "org.tuicc.WifiAgent"

CANCELED_ERROR = "org.freedesktop.NetworkManager.SecretAgent.Error.UserCanceled"
UNKNOWN_METHOD_ERROR = "org.freedesktop.DBus.Error.UnknownMethod"

SETTING_NAME = "802-11-wireless-security"
SECRET_KEY = "psk"


@dataclass
class PassphraseRequest:
    ssid: str
    network_path: str  # the connection's Settings.Connection path, NOT a device/AP path
    _msg: object  # the D-Bus message that gets the answer


def build_reply_for(member, request, answer):
    """The answer for a D-Bus call, see build_reply_for() in iwd_agent.py.
    NetworkManager needs the password in a dict of type a{sa{sv}}.
    """
    if member == "GetSecrets":
        body = ({SETTING_NAME: {SECRET_KEY: ("s", answer)}},)
        return "return", "a{sa{sv}}", body
    return "error", UNKNOWN_METHOD_ERROR, ()


class NetworkManagerAgent(DBusAgentBase, WifiAgent):
    BUS_NAME = BUS_NAME
    AGENT_PATH = AGENT_PATH

    def _register(self):
        dbus_call(
            self._router, BUS_NAME, AGENT_MANAGER_PATH, AGENT_MANAGER_INTERFACE,
            "RegisterWithCapabilities", "su", (REGISTER_IDENTIFIER, 0),
        )

    def _unregister(self):
        dbus_call(
            self._router, BUS_NAME, AGENT_MANAGER_PATH, AGENT_MANAGER_INTERFACE,
            "Unregister", "", (), timeout=UNREGISTER_TIMEOUT_SECONDS,
        )

    def reply_passphrase(self, passphrase: str) -> None:
        """Send the password to NetworkManager. The main thread calls this."""
        request = self.mailbox.pop_request()
        if request is None:
            return
        kind, sig, body = build_reply_for("GetSecrets", request, passphrase)
        self._send_reply(request._msg, kind, sig, body)

    def cancel_current(self) -> None:
        """Tell NetworkManager that the user canceled the question (Esc)."""
        request = self.mailbox.pop_request()
        if request is None:
            return
        self._send(new_error(request._msg, CANCELED_ERROR))

    def _handle_message(self, msg):
        member = msg.header.fields.get(HeaderFields.member)
        no_reply = bool(msg.header.flags & MessageFlag.no_reply_expected)

        if member == "CancelGetSecrets":
            # NetworkManager canceled its question. Remove it. No answer is
            # necessary.
            self.mailbox.pop_request()
            if not no_reply:
                self._send(new_method_return(msg))
            return

        if member == "GetSecrets":
            connection_settings, connection_path, setting_name, _hints, _flags = msg.body
            ssid = self._ssid_from_connection(connection_settings)
            self.mailbox.publish(PassphraseRequest(ssid=ssid, network_path=connection_path, _msg=msg))
            return

        if member in ("SaveSecrets", "DeleteSecrets"):
            # tuicc supports only the WiFi password. Reply with an error.
            if not no_reply:
                self._send_reply(msg, "error", CANCELED_ERROR, ())
            return

        # An unknown method. Reply with an error, so that NetworkManager
        # does not wait.
        kind, name, body = build_reply_for(member, None, None)
        if not no_reply:
            self._send_reply(msg, kind, name, body)

    def _ssid_from_connection(self, connection_settings):
        """The name of the network. The settings in the call contain it."""
        wireless = connection_settings.get("802-11-wireless", {})
        ssid_prop = wireless.get("ssid")
        if ssid_prop is None:
            return ""
        return decode_ssid(ssid_prop[1])
