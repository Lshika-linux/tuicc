"""Tests for combined_status.py's CombinedStatus — pure routing logic,
tested against small fake pull/push worker doubles rather than real
StatusWorker/PushWorker instances (no threads, no timing, this class
owns no state of its own to race on).
"""

import pytest

from tuicc.combined_status import CombinedStatus


class _FakeWorker:
    """Implements just enough of StatusWorker/PushWorker's shared shape
    to test CombinedStatus's own dispatch — records every call it
    receives so tests can assert routing without needing real domains.
    """
    def __init__(self, names, has_pending_value=False):
        self._names = set(names)
        self.calls = []
        self.started = False
        self.stopped = False
        self.paused = False
        self._has_pending = has_pending_value

    def domain_names(self):
        return self._names

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def pause(self):
        self.paused = True

    def resume(self):
        was_paused, self.paused = self.paused, False
        return was_paused

    def get(self, name):
        self.calls.append(("get", name))
        return f"value:{name}"

    def get_error(self, name):
        self.calls.append(("get_error", name))
        return f"error:{name}"

    def get_action_error(self, name):
        self.calls.append(("get_action_error", name))
        return f"action_error:{name}"

    def get_action_error_for(self, name, key):
        self.calls.append(("get_action_error_for", name, key))
        return f"action_error:{name}:{key}"

    def is_pending(self, name, key):
        self.calls.append(("is_pending", name, key))
        return True

    def has_pending(self):
        return self._has_pending

    def request_action(self, name, action, arg=None, pending_key=None):
        self.calls.append(("request_action", name, action, arg, pending_key))


def _combined(pull_names=("wifi",), push_names=("battery",), **kwargs):
    pull = _FakeWorker(pull_names, **kwargs.get("pull_kwargs", {}))
    push = _FakeWorker(push_names, **kwargs.get("push_kwargs", {}))
    return CombinedStatus(pull, push), pull, push


# ---------- construction ----------

def test_overlapping_domain_names_raises():
    pull = _FakeWorker(["battery"])
    push = _FakeWorker(["battery"])
    with pytest.raises(ValueError):
        CombinedStatus(pull, push)


def test_no_overlap_constructs_fine():
    combined, pull, push = _combined()
    assert combined is not None


# ---------- domain_names ----------

def test_domain_names_combines_both_workers():
    combined, pull, push = _combined(pull_names=("wifi", "bluetooth"), push_names=("battery",))
    assert combined.domain_names() == {"wifi", "bluetooth", "battery"}


def test_domain_names_lets_a_caller_check_before_querying_an_optional_domain():
    # The actual regression this exists to prevent: a domain that's
    # only SOMETIMES registered (weather.py's own "weather", only
    # added when [weather] is configured — see app_setup.py) must be
    # checkable without calling get()/get_error() first, since those
    # raise for a name neither worker ever registered (see
    # test_get_raises_for_a_name_neither_worker_registered below).
    combined, pull, push = _combined(pull_names=("wifi",), push_names=("battery",))
    assert "weather" not in combined.domain_names()
    assert "wifi" in combined.domain_names()


# ---------- routing: get/get_error/get_action_error/is_pending ----------

def test_get_routes_to_the_owning_worker():
    combined, pull, push = _combined(pull_names=("wifi",), push_names=("battery",))
    assert combined.get("wifi") == "value:wifi"
    assert ("get", "wifi") in pull.calls
    assert combined.get("battery") == "value:battery"
    assert ("get", "battery") in push.calls


def test_get_error_routes_to_the_owning_worker():
    combined, pull, push = _combined()
    assert combined.get_error("battery") == "error:battery"
    assert ("get_error", "battery") in push.calls
    assert ("get_error", "battery") not in pull.calls


def test_get_action_error_routes_to_the_owning_worker():
    combined, pull, push = _combined()
    assert combined.get_action_error("wifi") == "action_error:wifi"
    assert ("get_action_error", "wifi") in pull.calls


def test_get_action_error_for_routes_to_the_owning_worker():
    # battery.py's pyudev push domain has no actions, so this never
    # fires in practice today — but CombinedStatus's own contract has
    # to hold for every domain regardless of which worker owns it, not
    # just the ones that happen to exercise it yet.
    combined, pull, push = _combined()
    assert combined.get_action_error_for("battery", "x") == "action_error:battery:x"
    assert ("get_action_error_for", "battery", "x") in push.calls


def test_is_pending_routes_to_the_owning_worker():
    combined, pull, push = _combined()
    assert combined.is_pending("battery", "key") is True
    assert ("is_pending", "battery", "key") in push.calls
    assert push.calls  # only push touched, not pull
    assert not pull.calls


def test_request_action_routes_to_the_owning_worker():
    combined, pull, push = _combined()
    combined.request_action("wifi", "connect", "Home", pending_key="Home")
    assert ("request_action", "wifi", "connect", "Home", "Home") in pull.calls
    assert not push.calls


# ---------- has_pending: combines both ----------

def test_has_pending_true_if_either_worker_has_pending():
    pull = _FakeWorker(["wifi"], has_pending_value=True)
    push = _FakeWorker(["battery"], has_pending_value=False)
    combined = CombinedStatus(pull, push)
    assert combined.has_pending() is True


def test_has_pending_false_if_neither_has_pending():
    combined, pull, push = _combined()
    assert combined.has_pending() is False


# ---------- start/stop: both workers, pause/resume: the polling one ----------

def test_start_starts_both_workers():
    combined, pull, push = _combined()
    combined.start()
    assert pull.started is True
    assert push.started is True


def test_stop_stops_both_workers():
    combined, pull, push = _combined()
    combined.stop()
    assert pull.stopped is True
    assert push.stopped is True


def test_pause_and_resume_leave_the_event_driven_one_alone():
    # A charger plugged in while tuicc is hidden is an event it would miss.
    combined, pull, push = _combined()
    combined.pause()
    assert pull.paused is True
    assert push.paused is False
    assert combined.resume() is True
    assert pull.paused is False
    assert combined.resume() is False
