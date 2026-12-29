"""Tests for the part every D-Bus agent shares (dbus_agent.py): the
background thread that registers, hands over the daemon's calls and
registers again after a restart. The daemon and the bus are stand-ins:
messages go straight into the agent's queue, replies end up in a list.
"""

import time

import pytest
from jeepney import DBusAddress, DBusErrorResponse, HeaderFields, MessageType, new_error, new_method_call, new_signal

from tuicc.connectivity import dbus_agent
from tuicc.connectivity.dbus_agent import DBusAgentBase

DAEMON = DBusAddress("/org/tuicc/TestAgent", bus_name="org.example.Daemon", interface="org.example.Agent")
THE_BUS = DBusAddress("/org/freedesktop/DBus", bus_name="org.freedesktop.DBus", interface="org.freedesktop.DBus")


class _StubRouter:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    def close(self):
        pass


class _Agent(DBusAgentBase):
    BUS_NAME = "org.example.Daemon"
    AGENT_PATH = "/org/tuicc/TestAgent"

    def __init__(self, registration_errors=()):
        super().__init__()
        self.router = _StubRouter()
        self.connections = 0
        self.registration_errors = list(registration_errors)
        self.registrations = 0
        self.unregistered = False
        self.handled = []

    def _connect(self):
        self.connections += 1
        self._router = self.router

    def _register(self):
        if self.registration_errors:
            raise self.registration_errors.pop(0)
        self.registrations += 1

    def _unregister(self):
        self.unregistered = True

    def cancel_current(self):
        self.mailbox.pop_request()

    def _handle_message(self, msg):
        member = msg.header.fields[HeaderFields.member]
        if member == "Broken":
            raise KeyError("Name")
        self.handled.append(member)


def _call(member):
    return new_method_call(DAEMON, member)


def _owner_changed(old, new):
    return new_signal(THE_BUS, "NameOwnerChanged", "sss", ("org.example.Daemon", old, new))


def _refusal(text="Not ready"):
    return DBusErrorResponse(new_error(_call("RegisterAgent"), "org.example.Error.NotReady", "s", (text,)))


def _wait_until(condition):
    deadline = time.monotonic() + 2
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.002)


@pytest.fixture(autouse=True)
def quick_retries(monkeypatch):
    monkeypatch.setattr(dbus_agent, "FIRST_RETRY_SECONDS", 0.01)


@pytest.fixture
def started():
    agents = []

    def start(agent):
        agents.append(agent)
        agent.start()
        return agent

    yield start
    for agent in agents:
        agent.stop()


def test_a_call_that_cannot_be_handled_is_answered_and_the_next_one_still_works(started):
    agent = started(_Agent())
    _wait_until(lambda: agent.registrations == 1)

    broken = _call("Broken")
    agent._messages.put(broken)
    agent._messages.put(_call("RequestPassphrase"))
    _wait_until(lambda: agent.handled == ["RequestPassphrase"])

    [reply] = agent.router.sent
    assert reply.header.message_type == MessageType.error
    assert reply.header.fields[HeaderFields.reply_serial] == broken.header.serial


def test_a_refused_registration_is_shown_and_tried_again(started):
    agent = _Agent(registration_errors=[_refusal(), _refusal()])
    agent._try_to_register()
    assert "Not ready" in agent.get_error()

    started(agent)
    _wait_until(lambda: agent.registrations == 1)
    _wait_until(lambda: agent.get_error() is None)
    assert agent.connections == 1  # the daemon did answer, the connection is fine


def test_no_answer_at_all_starts_over_with_a_new_connection(started):
    agent = started(_Agent(registration_errors=[TimeoutError()]))

    _wait_until(lambda: agent.registrations == 1)
    assert agent.connections == 2


def test_a_restarted_daemon_gets_the_registration_again_and_its_old_question_is_dropped(started):
    agent = started(_Agent())
    _wait_until(lambda: agent.registrations == 1)
    agent.mailbox.publish("a question")

    agent.registration_errors = [_refusal("not running")]
    agent._messages.put(_owner_changed(":1.5", ""))
    _wait_until(lambda: agent.get_error() is not None)
    assert not agent.mailbox.has_pending()

    agent._messages.put(_owner_changed("", ":1.9"))
    _wait_until(lambda: agent.registrations == 2)
    _wait_until(lambda: agent.get_error() is None)


def test_stop_does_not_wait_and_says_goodbye_only_when_registered():
    agent = _Agent()
    agent.start()
    _wait_until(lambda: agent._registered)
    began = time.monotonic()
    agent.stop()
    assert time.monotonic() - began < 0.5
    assert agent.unregistered

    never_registered = _Agent(registration_errors=[_refusal()] * 1000)
    never_registered.start()
    never_registered.stop()
    assert not never_registered.unregistered


def test_nothing_the_daemon_sends_is_dropped_while_a_call_is_being_handled(monkeypatch):
    filters = []

    class _Router(_StubRouter):
        def __init__(self, connection):
            super().__init__()

        def filter(self, rule, *, queue=None, bufsize=1):
            filters.append((rule, queue))

    monkeypatch.setattr(dbus_agent, "open_dbus_connection", lambda bus: object())
    monkeypatch.setattr(dbus_agent, "DBusRouter", _Router)
    added = []
    monkeypatch.setattr(dbus_agent, "dbus_call", lambda *a, **k: added.append(a))
    agent = _Agent()

    DBusAgentBase._connect(agent)

    assert agent._messages.maxsize == 0  # room for any number
    assert [queue for _rule, queue in filters] == [agent._messages] * 2
    calls, restarts = [rule for rule, _queue in filters]
    assert calls.matches(_call("RequestPassphrase"))
    assert restarts.matches(_from_the_bus(_owner_changed(":1.5", "")))
    assert not restarts.matches(_from_the_bus(new_signal(THE_BUS, "NameOwnerChanged", "sss", ("org.other", "", ":1.2"))))
    assert added[0][4] == "AddMatch"


def test_an_agent_without_a_bus_says_so_in_words(monkeypatch, tmp_path):
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", f"unix:path={tmp_path}/no-bus")

    with pytest.raises(ConnectionError, match="^D-Bus is not running$"):
        DBusAgentBase._connect(_Agent())


def _from_the_bus(signal):
    signal.header.fields[HeaderFields.sender] = "org.freedesktop.DBus"
    return signal
