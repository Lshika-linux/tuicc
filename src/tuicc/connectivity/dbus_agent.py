"""Connection, registration and dispatch shared by every D-Bus agent.

An agent is an object a daemon (iwd, bluez, NetworkManager) calls back
into when it needs the user: a password, a pairing confirmation. Only
the mechanical part lives here; which manager to register with and the
answers themselves stay in each agent, since those are what actually
differ per daemon.

One background thread per agent does all of it: it connects, registers,
hands over the daemon's calls, and registers again after the daemon was
restarted, because a daemon forgets its agents when it exits.
"""

import queue
import threading
import time

from jeepney import DBusErrorResponse, MatchRule, MessageFlag, MessageType, new_error, new_method_return
from jeepney.bus_messages import message_bus
from jeepney.io.threading import DBusRouter, open_dbus_connection

from tuicc.connectivity.agent_mailbox import AgentMailbox
from tuicc.connectivity.util import bus_errors_in_words, dbus_call

# A failed registration is tried again after the first of these waits,
# then after twice as long each time, up to the second.
FIRST_RETRY_SECONDS = 1
LONGEST_RETRY_SECONDS = 30

# Saying goodbye happens while tuicc is closing: a daemon that hangs
# must not hold that up.
UNREGISTER_TIMEOUT_SECONDS = 1

FAILED_ERROR = "org.freedesktop.DBus.Error.Failed"


class DBusAgentBase:
    """Not an ABC on purpose: BluezAgent has no interface of its own,
    and the two wifi agents already get theirs from WifiAgent. Listed
    first in their bases so its concrete methods satisfy WifiAgent's
    abstract ones."""

    BUS_NAME = None    # the daemon's name on the system bus
    AGENT_PATH = None  # where our object lives

    def __init__(self):
        self.mailbox = AgentMailbox()
        self._connection = None
        self._router = None
        self._messages = queue.Queue()
        self._registered = False
        self._thread = None
        self._stop = threading.Event()
        self._error = None  # str | None: why the last registration failed

    def _register(self):  # pragma: no cover - each daemon has its own way
        raise NotImplementedError

    def _unregister(self):  # pragma: no cover
        raise NotImplementedError

    def _handle_message(self, msg):  # pragma: no cover - each agent answers its own calls
        raise NotImplementedError

    def cancel_current(self):  # pragma: no cover
        raise NotImplementedError

    def get_error(self):
        """Why the daemon can't ask us anything right now, else None.
        Meant to be shown: without it connecting to an unknown network
        or a new device would just keep failing."""
        return self._error

    def start(self) -> None:
        """No-op if already running. Returns at once; the thread
        registers in the background, so a daemon that is slow or missing
        doesn't delay tuicc's start."""
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """No-op if not running. A request still waiting for the user is
        refused before the connection goes, see
        CLAUDE/NOTES/known-limitations.md#agent-shutdown-cancels-pending
        for why."""
        if self._thread is None:
            return
        self._stop.set()
        self._messages.put(None)  # wakes the thread up
        self._thread.join(timeout=2)
        self.cancel_current()
        if self._registered:
            try:
                self._unregister()
            except Exception:
                pass  # the daemon notices the closed connection anyway
        self._disconnect()
        self._thread = None

    def _connect(self):
        with bus_errors_in_words():
            self._connection = open_dbus_connection(bus="SYSTEM")
        self._router = DBusRouter(self._connection)
        daemon_restarts = MatchRule(
            type="signal", sender=message_bus.bus_name, path=message_bus.object_path,
            interface=message_bus.interface, member="NameOwnerChanged",
        )
        daemon_restarts.add_arg_condition(0, self.BUS_NAME)
        # One queue of our own: router.filter() would make one with room
        # for a single message and drop whatever comes while it's full.
        self._router.filter(MatchRule(type="method_call", path=self.AGENT_PATH), queue=self._messages)
        self._router.filter(daemon_restarts, queue=self._messages)
        dbus_call(
            self._router, message_bus.bus_name, message_bus.object_path, message_bus.interface,
            "AddMatch", "s", (daemon_restarts.serialise(),),
        )

    def _disconnect(self):
        router, connection = self._router, self._connection
        self._router = self._connection = None
        self._registered = False
        if router is not None:
            router.close()
        if connection is not None:
            connection.close()

    def _try_to_register(self):
        try:
            if self._router is None:
                self._connect()
            self._register()
        except Exception as e:
            self._error = str(e) or type(e).__name__
            if not isinstance(e, DBusErrorResponse):
                self._disconnect()  # no answer at all: start over with a new connection
        else:
            self._error = None
            self._registered = True

    def _run(self):
        retry_seconds = FIRST_RETRY_SECONDS
        next_attempt = time.monotonic()
        while not self._stop.is_set():
            wait = None if self._registered else next_attempt - time.monotonic()
            if wait is not None and wait <= 0:
                self._try_to_register()
                next_attempt = time.monotonic() + retry_seconds
                retry_seconds = min(retry_seconds * 2, LONGEST_RETRY_SECONDS)
                continue
            try:
                msg = self._messages.get(timeout=wait)
            except queue.Empty:
                continue
            if msg is None:
                continue  # stop() wants us to look at the flag
            if msg.header.message_type == MessageType.signal:
                # The daemon exited or came back: whoever asked the
                # pending question is gone, and so is our registration.
                self._registered = False
                self.mailbox.pop_request()
                retry_seconds = FIRST_RETRY_SECONDS
                next_attempt = time.monotonic()
                continue
            self._answer(msg)

    def _answer(self, msg):
        """A call that can't be handled is answered with an error: the
        daemon would otherwise wait for its own timeout, and the thread
        has to survive for the next call."""
        try:
            self._handle_message(msg)
        except Exception as e:
            if not msg.header.flags & MessageFlag.no_reply_expected:
                self._send(new_error(msg, FAILED_ERROR, "s", (str(e) or type(e).__name__,)))

    def _send(self, message):
        """Called from both threads (DBusRouter.send() takes a lock).
        When the connection is gone there is nobody left to answer."""
        router = self._router
        if router is None:
            return
        try:
            router.send(message)
        except OSError:
            pass

    def _send_reply(self, msg, kind, name_or_sig, body):
        if kind == "return":
            self._send(new_method_return(msg, name_or_sig, body))
        else:
            self._send(new_error(msg, name_or_sig, None, body))
