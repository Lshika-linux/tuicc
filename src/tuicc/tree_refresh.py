"""Decides when update_frame() re-reads the WM tree, instead of reading
it on every frame.

Every frame used to call provider.get_state() and provider.self_focused(),
two full GET_TREE requests each, 30-50 times a second at cava's redraw
cadence, and just as often while tuicc sat hidden in the scratchpad.
That is wasted CPU on both sides of the socket, and with json-c 0.19
(which leaked every IPC reply sway built) it grew sway by several GB an
hour. See CLAUDE/NOTES/design-decisions.md#event-driven-tree-refresh.

Now the provider pushes "something changed" from its own event
subscription (Provider.subscribe_changes()), and the tree is re-read
only then, at most every MIN_INTERVAL_SECONDS, plus a slow safety
refresh every FALLBACK_INTERVAL_SECONDS in case an event type that
matters was never subscribed to. A provider without a subscription, or
one whose subscription died, falls back to the old read-every-frame
behavior, so tuicc never silently stops updating.
"""

import threading
from dataclasses import dataclass, field

from tuicc.model import WMState

# Coalesces bursts (a terminal animating its title fires a window event
# many times a second) while still feeling instant after a real change.
MIN_INTERVAL_SECONDS = 0.15
# Safety net only: every relevant change should already arrive as an
# event, so this bounds staleness if one ever doesn't.
FALLBACK_INTERVAL_SECONDS = 2.0


@dataclass
class TreeRefresh:
    min_interval: float = MIN_INTERVAL_SECONDS
    fallback_interval: float = FALLBACK_INTERVAL_SECONDS
    # True once the provider's subscription is running. False means
    # read the tree every frame, the old behavior.
    watching: bool = False
    state: WMState | None = None
    self_focused: bool | None = None
    last_refresh: float | None = None
    _dirty: threading.Event = field(default_factory=threading.Event)
    _lost: threading.Event = field(default_factory=threading.Event)

    def mark_dirty(self) -> None:
        """Subscription callback: the tree changed. Thread-safe."""
        self._dirty.set()

    def mark_lost(self) -> None:
        """Subscription callback: it stopped (WM restart, socket error)."""
        self._lost.set()

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    def due(self, now: float) -> bool:
        if self.state is None or self.last_refresh is None:
            return True
        if not self.watching or self._lost.is_set():
            return True
        since = now - self.last_refresh
        if since >= self.fallback_interval:
            return True
        return self._dirty.is_set() and since >= self.min_interval

    def refresh(self, provider, now: float) -> None:
        # Clear BEFORE reading: an event that lands while the tree is
        # being read marks it dirty again instead of being lost.
        self._dirty.clear()
        # Before the state: a window that opens and takes the focus
        # between the two then at least shows up in the state. The other
        # way round tuicc would have lost the focus to nobody
        # (pending_moves.py).
        self.self_focused = provider.self_focused()
        self.state = provider.get_state()
        self.last_refresh = now


def start(provider) -> TreeRefresh:
    """A TreeRefresh wired to provider's change subscription, if it has
    one. Never raises: a provider that can't subscribe just gets the
    read-every-frame fallback."""
    refresh = TreeRefresh()
    refresh.watching = provider.subscribe_changes(refresh.mark_dirty, refresh.mark_lost)
    return refresh
