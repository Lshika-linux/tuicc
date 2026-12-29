"""iwd_agent.py — the D-Bus "Agent" tuicc registers with iwd so that
Network.Connect() on an unknown/credential-needing network can prompt
the user interactively (RequestPassphrase) instead of failing. See
agent_mailbox.py's own module docstring for the cross-thread handoff
design and why the dispatch loop never blocks waiting for an answer.
iwd.py's CONNECT_TIMEOUT_SECONDS is the other half of the same
round-trip this file drives.

Why this can't be a StatusWorker Domain, and why it needs
jeepney.io.threading (not io.blocking, which the rest of connectivity/
uses): see VISION.md's R4 section — a Domain.poll() call can't listen
indefinitely without stalling every other domain on StatusWorker's one
shared thread, and RegisterAgent needs a connection that stays open
for as long as the daemon should be able to call back into it, which
io.blocking's per-call open/close pattern doesn't provide.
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
    _msg: object  # the raw jeepney Message this request answers — internal, agent-only


def build_reply_for(member, request, answer):
    """Pure logic: given the incoming method's name and (for
    RequestPassphrase specifically) the user's typed answer, decide
    what to send back. Returns ("return", signature, body) for a
    normal reply, or ("error", error_name, body) for a D-Bus error
    reply. Kept separate from the live dispatch loop's socket/thread
    glue so it's fixture-testable with no D-Bus connection — same
    split iwd.py's own find_station_path_in_objects gets.
    """
    if member == "RequestPassphrase":
        return "return", "s", (answer,)
    if member in ("RequestPrivateKeyPassphrase", "RequestUserNameAndPassword", "RequestUserPassword"):
        # Rare EAP/enterprise cases, out of MVP scope (VISION.md's R4
        # section) — a real, honest D-Bus error, not silence.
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
        """Called from the render thread once the UI has a typed
        passphrase. Builds and sends the real D-Bus reply directly —
        safe from this thread (DBusRouter.send() is lock-protected,
        see agent_mailbox.py's module docstring for why nothing needs
        to block waiting for this call).
        """
        request = self.mailbox.pop_request()
        if request is None:
            return
        kind, sig, body = build_reply_for("RequestPassphrase", request, passphrase)
        self._send_reply(request._msg, kind, sig, body)

    def cancel_current(self) -> None:
        """User pressed Escape — replies with a real Canceled error.
        Distinct from the daemon-initiated Cancel/Release path in
        _handle_message below, which sends no reply at all (the
        daemon already gave up waiting for one by the time it sends
        that).
        """
        request = self.mailbox.pop_request()
        if request is None:
            return
        self._send(new_error(request._msg, CANCELED_ERROR))

    def _handle_message(self, msg):
        member = msg.header.fields.get(HeaderFields.member)
        no_reply = bool(msg.header.flags & MessageFlag.no_reply_expected)

        if member in ("Cancel", "Release"):
            # The daemon itself is giving up on whatever's currently
            # pending (network went away, iwd's own timeout fired,
            # ...) — clear it without replying to the original
            # RequestPassphrase; nothing is waiting for that reply
            # anymore.
            self.mailbox.pop_request()
            return

        if member == "RequestPassphrase":
            network_path = msg.body[0]
            ssid = self._lookup_network_name(network_path)
            self.mailbox.publish(PassphraseRequest(ssid=ssid, network_path=network_path, _msg=msg))
            return

        # Rare/unimplemented method — reply with a real error rather
        # than silence, per VISION.md's R3 discipline.
        kind, name, body = build_reply_for(member, None, None)
        if not no_reply:
            self._send_reply(msg, kind, name, body)

    def _lookup_network_name(self, network_path):
        props = dbus_call(
            self._router, BUS_NAME, network_path, "org.freedesktop.DBus.Properties", "GetAll",
            "s", ("net.connman.iwd.Network",),
        )[0]
        return props["Name"][1]
