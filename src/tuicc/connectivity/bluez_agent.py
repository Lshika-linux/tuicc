"""The agent for bluez: receives the questions about pairing.

connect() in bluez.py calls Pair() for a new device, and bluez then calls
this agent. The user answers in the main thread, see agent_mailbox.py.

The capability is "KeyboardDisplay", because tuicc can show text and read
keys. bluez can then use all pairing methods.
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

# "confirm": the user compares the number with the one on the device.
# "authorize": there is no number, the user only accepts or rejects.
CONFIRM = "confirm"
AUTHORIZE = "authorize"


@dataclass
class PairingRequest:
    kind: str
    device_path: str
    device_name: str
    device_id: str  # the address, the same as BluetoothDevice.id
    passkey: int | None  # only set for kind == CONFIRM
    _msg: object  # the D-Bus message that gets the answer


def build_reply_for(member, request, answer):
    """The answer for a D-Bus call, see build_reply_for() in iwd_agent.py."""
    if member in ("RequestConfirmation", "RequestAuthorization"):
        if answer:
            return "return", None, ()
        return "error", REJECTED_ERROR, ()
    if member in ("RequestPasskey", "DisplayPasskey", "RequestPinCode", "DisplayPinCode"):
        # These methods are for old or rare devices. tuicc does not support
        # them and replies with an error.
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
        """Send the answer of the user: accept or reject. The main thread calls
        this.
        """
        request = self.mailbox.pop_request()
        if request is None:
            return
        member = "RequestConfirmation" if request.kind == CONFIRM else "RequestAuthorization"
        kind, name_or_sig, body = build_reply_for(member, request, accept)
        self._send_reply(request._msg, kind, name_or_sig, body)

    def cancel_current(self) -> None:
        """Reject the pairing, because the user pressed Esc."""
        self.reply_pairing(False)

    def _handle_message(self, msg):
        member = msg.header.fields.get(HeaderFields.member)
        # Some versions of bluez wait for a reply to Cancel() and Release(),
        # so the flag in the message is examined.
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

        # An unknown method. Reply with an error, so that bluez does not
        # wait.
        kind, name, body = build_reply_for(member, None, None)
        if not no_reply:
            self._send_reply(msg, kind, name, body)

    def _device_props(self, device_path):
        # Alias and Address always exist.
        return dbus_call(
            self._router, BUS_NAME, device_path, "org.freedesktop.DBus.Properties", "GetAll",
            "s", ("org.bluez.Device1",),
        )[0]
