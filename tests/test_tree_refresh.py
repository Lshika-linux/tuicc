"""Tests for tree_refresh.py: when update_frame() re-reads the WM tree."""

from tuicc.tree_refresh import TreeRefresh, start


class _FakeProvider:
    def __init__(self, subscribes=True):
        self.get_state_calls = 0
        self._subscribes = subscribes
        self.on_change = None
        self.on_lost = None

    def get_state(self):
        self.get_state_calls += 1
        return f"state-{self.get_state_calls}"

    def self_focused(self):
        return True

    def subscribe_changes(self, on_change, on_lost):
        self.on_change, self.on_lost = on_change, on_lost
        return self._subscribes


def _watching(provider, now=0.0):
    refresh = start(provider)
    refresh.refresh(provider, now)
    return refresh


def test_first_frame_always_reads_the_tree():
    assert TreeRefresh().due(0.0)


def test_without_a_subscription_every_frame_reads_the_tree():
    provider = _FakeProvider(subscribes=False)
    refresh = _watching(provider)

    assert refresh.due(0.01)


def test_quiet_wm_means_no_reread_until_the_fallback_interval():
    provider = _FakeProvider()
    refresh = _watching(provider)

    assert not refresh.due(1.0)
    assert refresh.due(2.0)


def test_a_change_event_triggers_a_reread():
    provider = _FakeProvider()
    refresh = _watching(provider)

    provider.on_change()

    assert refresh.due(0.2)


def test_rereads_are_spaced_by_the_min_interval_even_under_event_spam():
    provider = _FakeProvider()
    refresh = _watching(provider)

    provider.on_change()

    assert not refresh.due(0.05)
    assert refresh.due(0.15)


def test_refresh_consumes_the_change_and_caches_state_and_self_focus():
    provider = _FakeProvider()
    refresh = _watching(provider)
    provider.on_change()

    refresh.refresh(provider, 0.2)

    assert refresh.state == "state-2"
    assert refresh.self_focused is True
    assert not refresh.due(0.5)


def test_the_focus_is_read_before_the_windows():
    # A window that opens in between then shows up as new. The other way
    # round tuicc would have lost the focus to a window nobody knows.
    order = []
    provider = _FakeProvider()
    provider.get_state = lambda: order.append("windows")
    provider.self_focused = lambda: order.append("focus")

    TreeRefresh().refresh(provider, 0.0)

    assert order == ["focus", "windows"]


def test_an_event_during_the_read_is_not_lost():
    # The dirty flag is cleared before reading, so a change that lands
    # mid-read still triggers the next refresh.
    provider = _FakeProvider()
    refresh = _watching(provider)
    original = provider.get_state

    def get_state_with_event():
        provider.on_change()
        return original()

    provider.get_state = get_state_with_event
    refresh.refresh(provider, 0.2)

    assert refresh.due(0.4)


def test_a_lost_subscription_falls_back_to_reading_every_frame():
    provider = _FakeProvider()
    refresh = _watching(provider)

    provider.on_lost()

    assert refresh.lost
    assert refresh.due(0.01)
