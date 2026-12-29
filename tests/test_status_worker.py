"""Tests for status_worker.py — Domain/StatusWorker, VISION.md's R3.

Pending-tracking tests never call .start() (same reasoning
ConnectivityWorker's own tests used to state explicitly: never
starting the background thread means _run() never touches anything).
The no-silent-failure (last_error, None vs []) and action-dispatch
behavior needs the real poll loop running, so those tests do call
start()/stop() against fake domains with no real I/O — _wait_until
polls for the expected state instead of a fixed sleep, so the common
case resolves as soon as the worker's own loop actually gets there
(bounded below by its internal 0.2s per-iteration `time.sleep`, not by
this file's own guess at a "safe enough" delay) while still tolerating
a slow/loaded CI machine within the timeout, instead of being flaky
either way a fixed sleep would be.
"""

import threading
import time

import pytest

from tuicc.status_worker import StatusWorker, Domain, PAUSED_POLL_SECONDS


def _domain(name, poll=None, actions=None, poll_interval=None):
    return Domain(name=name, poll=poll or (lambda: []), actions=actions or {}, poll_interval=poll_interval)


def _wait_until(predicate, timeout=2.0, interval=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


# ---------- get/get_error on a name never registered ----------
#
# Deliberately raises (direct dict indexing, not .get()-with-default) —
# CombinedStatus._worker_for()'s own docstring treats an unregistered
# domain name as a caller bug that should stay loud, not degrade
# silently. That's the right default for domains that are ALWAYS
# registered (wifi/bluetooth/audio/...), but wrong for a genuinely
# OPTIONAL one (weather.py's "weather", only added when [weather] is
# configured — see app_setup.py). Found live: modules/rwb.py called
# .get("weather") unconditionally, assuming it would safely return
# None the way a registered-but-not-yet-polled domain does — instead
# this KeyError crashed draw() on every frame for the packaged default
# config as shipped (weather commented out). The fix is
# domain_names() (StatusWorker's own, and combined_status.py's new
# passthrough) — check membership BEFORE calling get()/get_error(),
# never assume; these two tests document the exact crash a caller
# skips by doing that.

def test_get_raises_for_a_name_never_registered():
    worker = StatusWorker([_domain("wifi")])
    with pytest.raises(KeyError):
        worker.get("weather")


def test_get_error_raises_for_a_name_never_registered():
    worker = StatusWorker([_domain("wifi")])
    with pytest.raises(KeyError):
        worker.get_error("weather")


def test_domain_names_omits_a_name_never_registered():
    worker = StatusWorker([_domain("wifi")])
    assert "weather" not in worker.domain_names()
    assert "wifi" in worker.domain_names()


# ---------- pending tracking (no thread started) ----------

def test_request_action_marks_pending():
    worker = StatusWorker([_domain("wifi")])
    worker.request_action("wifi", "connect", "Home")
    assert worker.is_pending("wifi", "Home") is True


def test_pending_is_per_key():
    worker = StatusWorker([_domain("wifi")])
    worker.request_action("wifi", "connect", "Home")
    assert worker.is_pending("wifi", "Office") is False


def test_pending_is_per_domain():
    # Same key, different domain — must not collide (mirrors
    # ConnectivityWorker's old "wifi"/"bt" tuple-prefix distinction).
    worker = StatusWorker([_domain("wifi"), _domain("bluetooth")])
    worker.request_action("wifi", "connect", "AA")
    assert worker.is_pending("bluetooth", "AA") is False


def test_has_pending_reflects_any_request():
    worker = StatusWorker([_domain("wifi")])
    assert worker.has_pending() is False
    worker.request_action("wifi", "connect", "Home")
    assert worker.has_pending() is True


# ---------- get() / get_error(): initial state ----------

def test_get_is_none_before_first_poll():
    worker = StatusWorker([_domain("wifi")])
    assert worker.get("wifi") is None


def test_get_error_is_none_before_first_poll():
    # Not yet attempted is not the same as "attempted and failed" —
    # see modules/connectivity.py's _build_rows for why that
    # distinction matters (cold-start must not look like an error).
    worker = StatusWorker([_domain("wifi")])
    assert worker.get_error("wifi") is None


# ---------- no-silent-failure: poll success/failure ----------

def test_successful_poll_populates_snapshot_and_clears_error():
    worker = StatusWorker([_domain("wifi", poll=lambda: ["net1", "net2"])], poll_interval=0)
    worker.start()
    try:
        _wait_until(lambda: worker.get("wifi") is not None)
        assert worker.get("wifi") == ["net1", "net2"]
        assert worker.get_error("wifi") is None
    finally:
        worker.stop()


def test_failing_poll_sets_none_snapshot_and_captures_error():
    def _raise():
        raise RuntimeError("D-Bus unreachable")

    worker = StatusWorker([_domain("wifi", poll=_raise)], poll_interval=0)
    worker.start()
    try:
        _wait_until(lambda: worker.get_error("wifi") is not None)
        assert worker.get("wifi") is None
        assert worker.get_error("wifi") == "D-Bus unreachable"
    finally:
        worker.stop()


def test_empty_list_is_distinct_from_a_failed_poll():
    # The whole point of None vs [] — a domain that genuinely has
    # nothing to report is not an error.
    worker = StatusWorker([_domain("wifi", poll=lambda: [])], poll_interval=0)
    worker.start()
    try:
        _wait_until(lambda: worker.get("wifi") == [])
        assert worker.get("wifi") == []
        assert worker.get_error("wifi") is None
    finally:
        worker.stop()


def test_one_domains_poll_failure_does_not_affect_another():
    def _raise():
        raise RuntimeError("bluetoothctl timeout")

    worker = StatusWorker(
        [_domain("wifi", poll=lambda: ["net1"]), _domain("bluetooth", poll=_raise)],
        poll_interval=0,
    )
    worker.start()
    try:
        _wait_until(lambda: worker.get_error("bluetooth") is not None)
        assert worker.get("wifi") == ["net1"]
        assert worker.get_error("wifi") is None
        assert worker.get("bluetooth") is None
        assert worker.get_error("bluetooth") == "bluetoothctl timeout"
    finally:
        worker.stop()


def test_a_slow_domain_does_not_hide_what_the_others_found():
    answered = threading.Event()

    def _slow():
        answered.wait(5)
        return ["late"]

    worker = StatusWorker([_domain("wifi", poll=lambda: ["net1"]), _domain("bluetooth", poll=_slow)])
    worker.start()
    try:
        assert _wait_until(lambda: worker.get("wifi") == ["net1"])
        assert worker.get("bluetooth") is None
        answered.set()
        assert _wait_until(lambda: worker.get("bluetooth") == ["late"])
    finally:
        answered.set()
        worker.stop()


# ---------- action dispatch ----------

def test_action_runs_the_registered_callable_with_its_arg():
    calls = []
    worker = StatusWorker(
        [_domain("wifi", actions={"connect": lambda ssid: calls.append(ssid)})],
        poll_interval=999,
    )
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: calls == ["Home"])
        assert calls == ["Home"]
    finally:
        worker.stop()


def test_action_clears_pending_once_processed():
    worker = StatusWorker(
        [_domain("wifi", actions={"connect": lambda ssid: None})],
        poll_interval=999,
    )
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: not worker.is_pending("wifi", "Home"))
        assert worker.is_pending("wifi", "Home") is False
    finally:
        worker.stop()


def test_action_exception_does_not_crash_the_worker_and_still_clears_pending():
    # An action failure must never crash the worker thread or leave a
    # pending spinner stuck forever, whether or not anyone's watching
    # get_action_error() for it (see the dedicated action-error tests
    # below for that part — this test is just "the thread survives").
    def _raise(arg):
        raise RuntimeError("connect failed")

    worker = StatusWorker(
        [_domain("wifi", actions={"connect": _raise})],
        poll_interval=999,
    )
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: not worker.is_pending("wifi", "Home"))
        assert worker.is_pending("wifi", "Home") is False
    finally:
        worker.stop()


def test_unregistered_action_name_is_a_noop_not_a_crash():
    worker = StatusWorker([_domain("wifi", actions={})], poll_interval=999)
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: not worker.is_pending("wifi", "Home"))  # must not raise / hang
        assert worker.is_pending("wifi", "Home") is False
    finally:
        worker.stop()


class _Gate:
    """An action that takes until the test lets it end."""

    def __init__(self):
        self.running, self.let_go = threading.Event(), threading.Event()

    def __call__(self, arg):
        self.running.set()
        self.let_go.wait(5)


def test_a_long_action_holds_up_neither_polls_nor_the_actions_of_other_domains():
    connect, polls, played = _Gate(), [], []
    worker = StatusWorker([
        _domain("bluetooth", actions={"connect": connect}),
        _domain("audio", poll=lambda: polls.append(1) or ["speakers"], poll_interval=0),
        _domain("media", actions={"play_pause": played.append}),
    ])
    worker.start()
    try:
        worker.request_action("bluetooth", "connect", "AA:BB")
        assert connect.running.wait(2)
        before = len(polls)

        worker.request_action("media", "play_pause", "firefox")

        assert _wait_until(lambda: played == ["firefox"])
        assert _wait_until(lambda: len(polls) > before)
        assert worker.is_pending("bluetooth", "AA:BB")
        assert not worker.is_pending("media", "firefox")
    finally:
        connect.let_go.set()
        worker.stop()


def test_the_actions_of_one_domain_run_one_after_another_in_order():
    first, order = _Gate(), []

    def _set_volume(percent):
        order.append(f"{percent} begins")
        if percent == 10:
            first(percent)
        order.append(f"{percent} ends")

    worker = StatusWorker([_domain("audio", actions={"set_volume": _set_volume})])
    worker.start()
    try:
        worker.request_action("audio", "set_volume", 10)
        assert first.running.wait(2)
        worker.request_action("audio", "set_volume", 20)
        worker.request_action("audio", "set_volume", 30)
        time.sleep(0.3)  # more than a tick: time enough to start the next too early
        assert order == ["10 begins"]

        first.let_go.set()

        assert _wait_until(lambda: not worker.has_pending())
        assert order == [f"{percent} {what}" for percent in (10, 20, 30) for what in ("begins", "ends")]
    finally:
        first.let_go.set()
        worker.stop()


# ---------- get_action_error() ----------
# No direct tests existed for this before — found while touching this
# file for the per-domain poll_interval tests below, closing a real gap
# (the mechanism itself was built earlier, for the live gammastep bug,
# but only ever exercised indirectly through other tests).

def test_get_action_error_is_none_before_any_action():
    worker = StatusWorker([_domain("wifi")])
    assert worker.get_action_error("wifi") is None


def test_get_action_error_set_after_a_failing_action():
    def _raise(arg):
        raise RuntimeError("connect failed")

    worker = StatusWorker([_domain("wifi", actions={"connect": _raise})], poll_interval=999)
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: worker.get_action_error("wifi") is not None)
        assert worker.get_action_error("wifi") == "connect failed"
    finally:
        worker.stop()


def test_get_action_error_cleared_by_a_subsequent_successful_action():
    calls = {"n": 0}

    def _flaky(arg):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("connect failed")

    worker = StatusWorker([_domain("wifi", actions={"connect": _flaky})], poll_interval=999)
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: worker.get_action_error("wifi") is not None)

        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: worker.get_action_error("wifi") is None)
        assert worker.get_action_error("wifi") is None
    finally:
        worker.stop()


def test_get_action_error_is_per_domain():
    def _raise(arg):
        raise RuntimeError("connect failed")

    worker = StatusWorker(
        [_domain("wifi", actions={"connect": _raise}), _domain("bluetooth")],
        poll_interval=999,
    )
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: worker.get_action_error("wifi") is not None)
        assert worker.get_action_error("bluetooth") is None
    finally:
        worker.stop()


def test_get_action_error_survives_a_successful_poll_on_the_same_domain():
    # The core reasoning from status_worker.py's own module docstring:
    # _run() always re-polls every due domain in the same loop
    # iteration right after processing actions, so an action error
    # sharing a slot with poll's own _errors would get silently
    # clobbered by that very poll's own (likely successful) result
    # before any caller read it.
    def _raise(arg):
        raise RuntimeError("connect failed")

    worker = StatusWorker(
        [_domain("wifi", poll=lambda: ["net1"], actions={"connect": _raise})],
        poll_interval=0,  # always due, exercises the "clobbered by poll" risk on every tick
    )
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: worker.get_action_error("wifi") is not None)
        time.sleep(0.5)  # several more poll ticks worth of runway
        assert worker.get_action_error("wifi") == "connect failed"
        assert worker.get_error("wifi") is None  # poll itself never failed
    finally:
        worker.stop()


# ---------- get_action_error_for() ----------
# Unlike control.py (each [[control.toggle]] gets its own domain, one
# item per domain — plain get_action_error() is already correctly
# scoped there), wifi/bluetooth share ONE domain across many networks/
# devices, so a plain per-domain error can't tell which item it
# belongs to — see modules/connectivity.py's hover-preview.

def test_get_action_error_for_is_none_before_any_action():
    worker = StatusWorker([_domain("wifi")])
    assert worker.get_action_error_for("wifi", "Home") is None


def test_get_action_error_for_matching_key_returns_the_error():
    def _raise(arg):
        raise RuntimeError("connect failed")

    worker = StatusWorker([_domain("wifi", actions={"connect": _raise})], poll_interval=999)
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: worker.get_action_error_for("wifi", "Home") is not None)
        assert worker.get_action_error_for("wifi", "Home") == "connect failed"
    finally:
        worker.stop()


def test_get_action_error_for_different_key_is_none():
    # The exact bug this exists to fix: selecting a DIFFERENT network
    # after an earlier one's connect failed must not show that
    # earlier network's stale error misattributed to the new selection.
    def _raise(arg):
        raise RuntimeError("connect failed")

    worker = StatusWorker([_domain("wifi", actions={"connect": _raise})], poll_interval=999)
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: worker.get_action_error("wifi") is not None)
        assert worker.get_action_error_for("wifi", "Office") is None
    finally:
        worker.stop()


def test_get_action_error_for_a_later_successful_action_on_a_different_key_clears_it():
    def _flaky(arg):
        if arg == "Home":
            raise RuntimeError("connect failed")

    worker = StatusWorker([_domain("wifi", actions={"connect": _flaky})], poll_interval=999)
    worker.start()
    try:
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: worker.get_action_error_for("wifi", "Home") is not None)

        worker.request_action("wifi", "connect", "Office")
        _wait_until(lambda: not worker.is_pending("wifi", "Office"))
        assert worker.get_action_error_for("wifi", "Office") is None
        # Home's own error is also gone now — the ONE domain-wide error
        # slot has moved on to Office's (successful) attempt, same
        # "one slot, whoever acted most recently owns it" semantics
        # get_action_error() itself already had.
        assert worker.get_action_error_for("wifi", "Home") is None
    finally:
        worker.stop()


# ---------- Domain.poll_interval: per-domain due checks ----------

def test_domain_with_no_poll_interval_uses_the_shared_default():
    worker = StatusWorker([_domain("wifi", poll=lambda: ["net1"])], poll_interval=999)
    worker.start()
    try:
        _wait_until(lambda: worker.get("wifi") is not None)  # the first poll always runs immediately
        assert worker.get("wifi") == ["net1"]
    finally:
        worker.stop()


def test_first_poll_fires_even_when_monotonic_starts_near_zero(monkeypatch):
    # time.monotonic()'s reference point is undefined — on a freshly-
    # started container it can start near 0 instead of the large value
    # a long-uptime machine gives. _last_poll's own init must not
    # assume "large enough to already exceed poll_interval". Shifted
    # (not fixed) so it still advances at the real rate — _wait_until
    # below needs a genuinely ticking clock for its own deadline.
    import tuicc.status_worker as status_worker_module
    real_monotonic = time.monotonic
    offset = real_monotonic() - 0.05
    monkeypatch.setattr(status_worker_module.time, "monotonic", lambda: real_monotonic() - offset)

    worker = StatusWorker([_domain("wifi", poll=lambda: ["net1"])], poll_interval=999)
    worker.start()
    try:
        _wait_until(lambda: worker.get("wifi") is not None)
        assert worker.get("wifi") == ["net1"]
    finally:
        worker.stop()


def test_domain_with_a_short_poll_interval_refreshes_independently_of_the_shared_default():
    call_count = {"n": 0}

    def _poll():
        call_count["n"] += 1
        return [call_count["n"]]

    worker = StatusWorker(
        [
            _domain("wifi", poll=lambda: ["static"]),  # shared default (999s) — effectively never refreshes again
            _domain("media", poll=_poll, poll_interval=0.1),
        ],
        poll_interval=999,
    )
    worker.start()
    try:
        _wait_until(lambda: call_count["n"] >= 3, timeout=2.0)
        assert call_count["n"] >= 3  # "media" kept refreshing on its own short interval
        assert worker.get("wifi") == ["static"]  # "wifi" only got its one initial poll
    finally:
        worker.stop()


def test_acting_on_a_domain_forces_an_immediate_repoll_regardless_of_its_own_interval():
    poll_calls = []

    def _poll():
        poll_calls.append(len(poll_calls))
        return poll_calls

    worker = StatusWorker(
        [_domain("media", poll=_poll, actions={"noop": lambda arg: None}, poll_interval=999)],
    )
    worker.start()
    try:
        _wait_until(lambda: worker.get("media") is not None)
        calls_after_first_poll = len(poll_calls)

        worker.request_action("media", "noop", None)
        _wait_until(lambda: len(poll_calls) > calls_after_first_poll)
        assert len(poll_calls) > calls_after_first_poll  # re-polled despite the 999s interval
    finally:
        worker.stop()


# ---------- pause/resume ----------

def _counted_polls():
    polls = []
    return polls, lambda: polls.append(1) or len(polls)


def test_paused_worker_polls_once_and_then_leaves_it():
    # Started hidden, there has to be something to show on the first
    # summon; an interval of 0 would otherwise be polled on every turn.
    polls, poll = _counted_polls()
    worker = StatusWorker([_domain("wifi", poll=poll)], poll_interval=0)
    worker.pause()
    worker.start()
    try:
        _wait_until(lambda: worker.get("wifi") == 1)
        worker._wake.set()  # another turn of the loop, not a second later
        time.sleep(0.2)
        assert len(polls) == 1
    finally:
        worker.stop()


def test_paused_worker_still_polls_now_and_then(monkeypatch):
    monkeypatch.setattr("tuicc.status_worker.PAUSED_POLL_SECONDS", 0.05)
    polls, poll = _counted_polls()
    worker = StatusWorker([_domain("wifi", poll=poll)], poll_interval=0)
    worker.pause()
    worker.start()
    try:
        _wait_until(lambda: len(polls) == 1)
        time.sleep(0.1)
        worker._wake.set()
        _wait_until(lambda: len(polls) == 2)
        assert len(polls) == 2
    finally:
        worker.stop()


def test_a_domain_polled_more_rarely_than_that_stays_so():
    worker = StatusWorker([], poll_interval=5)
    assert worker._interval(_domain("a", poll_interval=900), paused=True) == 900
    assert worker._interval(_domain("a", poll_interval=1), paused=True) == PAUSED_POLL_SECONDS
    assert worker._interval(_domain("a"), paused=True) == PAUSED_POLL_SECONDS
    assert worker._interval(_domain("a"), paused=False) == 5


def test_resume_polls_everything_at_once():
    polls, poll = _counted_polls()
    worker = StatusWorker([_domain("wifi", poll=poll)], poll_interval=999)
    worker.pause()
    worker.start()
    try:
        _wait_until(lambda: len(polls) == 1)
        started = time.monotonic()
        assert worker.resume() is True
        _wait_until(lambda: len(polls) == 2)
        assert len(polls) == 2
        assert time.monotonic() - started < 0.5  # a paused loop turns once a second
    finally:
        worker.stop()


def test_resume_says_whether_it_was_paused():
    # Called every frame: only the first one after a pause is news.
    worker = StatusWorker([_domain("wifi")])
    assert worker.resume() is False
    worker.pause()
    worker.pause()
    assert worker.resume() is True
    assert worker.resume() is False


def test_action_runs_while_paused():
    done = []
    polls, poll = _counted_polls()
    worker = StatusWorker(
        [_domain("wifi", poll=poll, actions={"connect": done.append})], poll_interval=999,
    )
    worker.pause()
    worker.start()
    try:
        _wait_until(lambda: len(polls) == 1)
        worker.request_action("wifi", "connect", "Home")
        _wait_until(lambda: len(polls) == 2)
        assert done == ["Home"]
        assert len(polls) == 2  # and what came of it is known
    finally:
        worker.stop()


# ---------- request_action: pending_key ----------
# audio's set_volume(sink_id, percent) needs two pieces of data, but
# "is THIS SINK being adjusted" (the pending identity the UI actually
# cares about) has to stay just sink_id, not the whole (sink_id,
# percent) tuple, which would never match a second, different volume
# request for the same sink still in flight.

def test_pending_key_defaults_to_arg_when_omitted():
    # Backward compatible — every existing wifi/bluetooth call site
    # never passes pending_key, and must keep working exactly as before.
    worker = StatusWorker([_domain("wifi")])
    worker.request_action("wifi", "connect", "Home")
    assert worker.is_pending("wifi", "Home") is True


def test_pending_key_tracks_separately_from_arg_when_given():
    worker = StatusWorker([_domain("audio")])
    worker.request_action("audio", "set_volume", ("sink1", 80), pending_key="sink1")
    assert worker.is_pending("audio", "sink1") is True
    # The full tuple itself is not what's tracked.
    assert worker.is_pending("audio", ("sink1", 80)) is False


def test_action_with_pending_key_receives_the_full_arg_and_clears_correctly():
    calls = []
    worker = StatusWorker(
        [_domain("audio", actions={"set_volume": lambda arg: calls.append(arg)})],
        poll_interval=999,
    )
    worker.start()
    try:
        worker.request_action("audio", "set_volume", ("sink1", 80), pending_key="sink1")
        _wait_until(lambda: calls == [("sink1", 80)])
        assert calls == [("sink1", 80)]
        assert worker.is_pending("audio", "sink1") is False
    finally:
        worker.stop()


# ---------- announced failures ----------

def _fail(arg):
    raise RuntimeError("Bluetooth is off")


def test_an_announced_action_that_fails_is_handed_over_once_with_its_name():
    worker = StatusWorker([Domain("bluetooth", poll=list, actions={"discover": _fail}, announce={"discover": "Bluetooth scan"})])
    worker.request_action("bluetooth", "discover")
    worker.start()
    _wait_until(lambda: worker.get_action_error("bluetooth"))
    worker.stop()

    assert worker.take_failures() == ["Bluetooth scan failed: Bluetooth is off"]
    assert worker.take_failures() == []


def test_an_action_that_shows_its_own_error_is_not_announced():
    worker = StatusWorker([Domain("bluetooth", poll=list, actions={"connect": _fail})])
    worker.request_action("bluetooth", "connect", "AA:BB")
    worker.start()
    _wait_until(lambda: worker.get_action_error("bluetooth"))
    worker.stop()

    assert worker.take_failures() == []


def test_announcing_an_action_that_does_not_exist_is_a_wiring_bug():
    with pytest.raises(ValueError, match="discvoer"):
        Domain("bluetooth", poll=list, actions={"discover": _fail}, announce={"discvoer": "Bluetooth scan"})
