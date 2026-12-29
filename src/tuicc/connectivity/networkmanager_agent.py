"""networkmanager_agent.py — the D-Bus "secret agent" tuicc registers
with NetworkManager so that activating an unknown/credential-needing
network can prompt the user interactively (GetSecrets) instead of
failing. Mirrors iwd_agent.py's shape closely — same AgentMailbox
cross-thread handoff, same io.threading persistent connection + one
dispatch thread, same stop()-replies-before-disconnect discipline —
see iwd_agent.py's own module docstring for the reasoning behind both
of those, unchanged here.

Differs from IwdAgent only where NetworkManager's own protocol
genuinely differs — see each site below (AGENT_PATH being fixed
rather than self-chosen, GetSecrets carrying the connection dict
inline so no follow-up lookup call is needed, the nested-variant reply
shape).

Honesty note, same as networkmanager.py's own: NetworkManager isn't
installed on the machine this was built on, so build_reply_for() is
fixture-tested the same way iwd_agent.py's own is, but the live
dispatch loop and RegisterWithCapabilities/GetSecrets round trip
against a real NetworkManager have NOT been confirmed.
"""

from dataclasses import dataclass

from jeepney import HeaderFields, MessageFlag, new_error, new_method_return

from tuicc.connectivity.dbus_agent import DBusAgentBase, UNREGISTER_TIMEOUT_SECONDS
from tuicc.connectivity.base import WifiAgent
from tuicc.connectivity.util import dbus_call, decode_ssid

BUS_NAME = "org.freedesktop.NetworkManager"
AGENT_MANAGER_PATH = "/org/freedesktop/NetworkManager/AgentManager"
AGENT_MANAGER_INTERFACE = "org.freedesktop.NetworkManager.AgentManager"
# Fixed/conventional path, NOT self-chosen like iwd's AGENT_PATH —
# confirmed against NetworkManager's own first-party test suite
# (src/tests/test-secret-agent.py). REGISTER_IDENTIFIER is a separate
# reverse-DNS string, not a path.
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
    _msg: object  # the raw jeepney Message this request answers — internal, agent-only


def build_reply_for(member, request, answer):
    """Pure logic: mirrors iwd_agent.py's own build_reply_for exactly
    in shape, different only in the reply's D-Bus signature —
    NetworkManager expects a nested a{sa{sv}} secrets dict, not a bare
    string. Kept separate from the live dispatch loop so it's
    fixture-testable with no D-Bus connection.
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
        """Called from the render thread once the UI has a typed
        passphrase. Same shape as IwdAgent.reply_passphrase() — safe
        from this thread, DBusRouter.send() is lock-protected.
        """
        request = self.mailbox.pop_request()
        if request is None:
            return
        kind, sig, body = build_reply_for("GetSecrets", request, passphrase)
        self._send_reply(request._msg, kind, sig, body)

    def cancel_current(self) -> None:
        """User pressed Escape — replies with a real UserCanceled
        error. Distinct from the daemon-initiated CancelGetSecrets path
        in _handle_message below, which sends no reply at all.
        """
        request = self.mailbox.pop_request()
        if request is None:
            return
        self._send(new_error(request._msg, CANCELED_ERROR))

    def _handle_message(self, msg):
        member = msg.header.fields.get(HeaderFields.member)
        no_reply = bool(msg.header.flags & MessageFlag.no_reply_expected)

        if member == "CancelGetSecrets":
            # NetworkManager itself is giving up on whatever's
            # currently pending — clear it without replying to the
            # original GetSecrets; nothing is waiting for that reply
            # anymore. Same as iwd's Cancel/Release handling.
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
            # Out of MVP scope, same honest-error treatment as iwd's
            # rare EAP methods — a real D-Bus error, not silence.
            if not no_reply:
                self._send_reply(msg, "error", CANCELED_ERROR, ())
            return

        # Rare/unimplemented method — reply with a real error rather
        # than silence, per VISION.md's R3 discipline.
        kind, name, body = build_reply_for(member, None, None)
        if not no_reply:
            self._send_reply(msg, kind, name, body)

    def _ssid_from_connection(self, connection_settings):
        """GetSecrets' own call body already carries the full
        connection settings dict — unlike IwdAgent._lookup_network_name(),
        no follow-up D-Bus round trip is needed to find the ssid.
        """
        wireless = connection_settings.get("802-11-wireless", {})
        ssid_prop = wireless.get("ssid")
        if ssid_prop is None:
            return ""
        return decode_ssid(ssid_prop[1])
