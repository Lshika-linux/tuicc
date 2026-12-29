"""Tests for providers/ipc_events.py, with a fake i3ipc connection."""

import threading

from tuicc.providers import ipc_events
from tuicc.providers.ipc_events import SUBSCRIBED_EVENTS


class _FakeEventConn:
    def __init__(self, socket_path=None):
        self.socket_path = socket_path
        self.handlers = {}
        self.release = threading.Event()

    def on(self, event, handler):
        self.handlers[event] = handler

    def main(self):
        for handler in self.handlers.values():
            handler(self, None)
        self.release.wait(2)


def test_subscribe_calls_on_change_per_event_and_on_lost_when_the_loop_ends():
    changes, lost = [], threading.Event()
    made = []

    def factory(socket_path):
        conn = _FakeEventConn(socket_path)
        made.append(conn)
        return conn

    assert ipc_events.subscribe("/tmp/sock", lambda: changes.append(1), lost.set, factory)

    made[0].release.set()
    assert lost.wait(2)
    assert made[0].socket_path == "/tmp/sock"
    assert set(made[0].handlers) == set(SUBSCRIBED_EVENTS)
    assert len(changes) == len(SUBSCRIBED_EVENTS)


def test_subscribe_reports_false_when_it_cannot_connect():
    def failing(socket_path):
        raise OSError("no socket")

    assert ipc_events.subscribe("/tmp/sock", lambda: None, lambda: None, failing) is False
