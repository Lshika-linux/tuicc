"""bluez_agent.py — the D-Bus "Agent" tuicc registers with bluez so
that pairing a new device (driven by bluez.py's connect(), which calls
Device1.Pair() first for an unpaired device) can prompt the user
interactively instead of failing. Structurally mirrors iwd_agent.py —
see that module's docstring and agent_mailbox.py's own module
docstring for the shared cross-thread handoff design and why the
dispatch loop never blocks waiting for an answer. bluez.py's
PAIR_TIMEOUT_SECONDS is the other half of the same round-trip this
file drives.

Registered capability is "KeyboardDisplay" (bluez's own default for
an empty string) — the maximally-compatible choice for a curses TUI,
which can both display text and accept typed input, so every method
bluez might call stays reachable regardless of which one the pairing
negotiation on the remote device's side picks.
"""

import time
from dataclasses import dataclass

from jeepney import HeaderFields, MessageFlag, new_method_return

from tuicc.connectivity.dbus_agent import DBusAgentBase, UNREGISTER_TIMEOUT_SECONDS
from tuicc.connectivity.util import dbus_call

BUS_NAME = "org.bluez"
AGENT_MANAGER_PATH = "/org/bluez"
AGENT_MANAGER_INTERFACE = "org.bluez.AgentManager1"
AGENT_PATH = "/org/tuicc/BluetoothAgent"
AGENT_CAPABILITY = "KeyboardDisplay"

# A device asks for each of its services separately, and when it's
# refused it tries again a while later. Whatever comes within this time
# of the last refusal is still the same attempt.
SAME_ATTEMPT_SECONDS = 60

REJECTED_ERROR = "org.bluez.Error.Rejected"
UNKNOWN_METHOD_ERROR = "org.freedesktop.DBus.Error.UnknownMethod"

# kind values: "confirm" (RequestConfirmation, has a passkey to show
# for the user to compare against the device's own display) or
# "authorize" ("Just Works" pairing, RequestAuthorization, nothing to
# compare — plain accept/reject).
CONFIRM = "confirm"
AUTHORIZE = "authorize"


@dataclass
class PairingRequest:
    kind: str
    device_path: str
    device_name: str
    device_id: str  # the device's Address (MAC) — same identity bluez.py's own BluetoothDevice.id and
    # request_action()'s own pending_key use, needed so main.py's "waiting for the real pair/connect
    # result" state can check StatusWorker.is_pending()/get_action_error_for() against the right key
    passkey: int | None  # only set for kind == CONFIRM
    _msg: object  # the raw jeepney Message this request answers — internal, agent-only


def build_reply_for(member, request, answer):
    """Pure logic, same split as iwd_agent.py's build_reply_for — kept
    separate from the live dispatch loop so it's fixture-testable with
    no D-Bus connection.
    """
    if member in ("RequestConfirmation", "RequestAuthorization"):
        if answer:
            return "return", None, ()
        return "error", REJECTED_ERROR, ()
    if member in ("RequestPasskey", "DisplayPasskey", "RequestPinCode", "DisplayPinCode"):
        # Legacy/rare device-capability combinations, out of MVP scope
        # (VISION.md's R4 section) — a real, honest D-Bus error, not
        # silence.
        return "error", REJECTED_ERROR, ()
    if member == "AuthorizeService":
        # A device that isn't trusted wants to connect by itself. See
        # CLAUDE/NOTES/design-decisions.md#bluetooth-trust for why
        # nobody is asked.
        return "error", REJECTED_ERROR, ()
    return "error", UNKNOWN_METHOD_ERROR, ()


class BluezAgent(DBusAgentBase):
    BUS_NAME = BUS_NAME
    AGENT_PATH = AGENT_PATH

    def __init__(self):
        super().__init__()
        self._refused = {}  # device id -> its name, until the user is told
        self._last_refusals = {}  # device id -> time.monotonic()

    def take_refused(self):
        """(id, name) of a paired device that wanted to connect by itself
        and was refused, once per attempt, else None. Only the render
        thread takes, the agent's thread only adds."""
        return self._refused.popitem() if self._refused else None

    def _note_refused(self, device_path):
        """Paired devices only: anybody in range can ask, under any
        name they like."""
        props = self._device_props(device_path)
        if not props["Paired"][1]:
            return
        device_id, now = props["Address"][1], time.monotonic()
        last = self._last_refusals.get(device_id)
        self._last_refusals[device_id] = now
        if last is None or now - last > SAME_ATTEMPT_SECONDS:
            self._refused[device_id] = props["Alias"][1]

    def _register(self):
        dbus_call(
            self._router, BUS_NAME, AGENT_MANAGER_PATH, AGENT_MANAGER_INTERFACE,
            "RegisterAgent", "os", (AGENT_PATH, AGENT_CAPABILITY),
        )
        dbus_call(
            self._router, BUS_NAME, AGENT_MANAGER_PATH, AGENT_MANAGER_INTERFACE,
            "RequestDefaultAgent", "o", (AGENT_PATH,),
        )

    def _unregister(self):
        dbus_call(
            self._router, BUS_NAME, AGENT_MANAGER_PATH, AGENT_MANAGER_INTERFACE,
            "UnregisterAgent", "o", (AGENT_PATH,), timeout=UNREGISTER_TIMEOUT_SECONDS,
        )

    def reply_pairing(self, accept: bool) -> None:
        """Called from the render thread once the UI has a yes/no
        answer. Works for both RequestConfirmation and
        RequestAuthorization — same reply shape (empty return on
        accept, Rejected error on reject) for either kind.
        """
        request = self.mailbox.pop_request()
        if request is None:
            return
        member = "RequestConfirmation" if request.kind == CONFIRM else "RequestAuthorization"
        kind, name_or_sig, body = build_reply_for(member, request, accept)
        self._send_reply(request._msg, kind, name_or_sig, body)

    def cancel_current(self) -> None:
        """User pressed Escape — same as an explicit reject. Distinct
        from the daemon-initiated Cancel/Release path in
        _handle_message below, which sends no reply at all."""
        self.reply_pairing(False)

    def _handle_message(self, msg):
        member = msg.header.fields.get(HeaderFields.member)
        # Unlike iwd's Cancel(reason)/Release(), bluez's Cancel()/
        # Release() aren't necessarily [noreply] in every bluez
        # version — checked generically via the message's own header
        # flag rather than assumed per interface, same as iwd_agent.py.
        no_reply = bool(msg.header.flags & MessageFlag.no_reply_expected)

        if member in ("Cancel", "Release"):
            self.mailbox.pop_request()
            if not no_reply:
                self._send(new_method_return(msg))
            return

        if member in ("RequestConfirmation", "RequestAuthorization"):
            device_path = msg.body[0]
            passkey = msg.body[1] if member == "RequestConfirmation" else None
            props = self._device_props(device_path)
            kind = CONFIRM if member == "RequestConfirmation" else AUTHORIZE
            self.mailbox.publish(PairingRequest(
                kind=kind, device_path=device_path, device_name=props["Alias"][1],
                device_id=props["Address"][1], passkey=passkey, _msg=msg,
            ))
            return

        if member == "AuthorizeService":
            self._note_refused(msg.body[0])

        # Rare/unimplemented method — reply with a real error rather
        # than silence, per VISION.md's R3 discipline.
        kind, name, body = build_reply_for(member, None, None)
        if not no_reply:
            self._send_reply(msg, kind, name, body)

    def _device_props(self, device_path):
        # Alias is always present (bluez defaults it to Name, or the
        # address itself) — same reasoning as bluez.py's own
        # _device_from_props. Address is always present too — it's the
        # same MAC-as-id identity bluez.py's BluetoothDevice.id uses.
        return dbus_call(
            self._router, BUS_NAME, device_path, "org.freedesktop.DBus.Properties", "GetAll",
            "s", ("org.bluez.Device1",),
        )[0]
