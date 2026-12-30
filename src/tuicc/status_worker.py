"""StatusWorker: reads values in the background and runs actions.

Each domain ("wifi", "audio") has a poll function and actions. One thread
polls all domains. The actions of a domain run in their own thread.

If a poll fails, the error is stored and the value is None. Thus a module
can show the difference between "nothing there" ([]) and "not known" (None).

Errors of actions are stored separately. After an action, the domain is
always polled, and a successful poll would delete the error. An action error
is cleared when the next action starts.
"""

import threading
import time
from dataclasses import dataclass, field
from typing import Callable


# How old what is shown first after a summon can be: a hidden tuicc
# polls everything this rarely (pause()).
PAUSED_POLL_SECONDS = 30


@dataclass
class Domain:
    """One thing that the worker reads or changes.

    `poll` has no argument and returns the current value. `actions` maps a
    name ("connect") to a function with one argument. It can be empty. An
    unknown action does nothing.
    """
    name: str
    poll: Callable[[], list]
    actions: dict = field(default_factory=dict)
    # None: use the interval of the worker. A shorter interval is for values
    # that other programs change, such as the default audio output.
    poll_interval: float | None = None
    # {action name: what to call it when it fails}, for actions that
    # have no row of their own to show an error on: take_failures()
    # hands "WiFi scan failed: <reason>" to whoever shows messages.
    announce: dict = field(default_factory=dict)

    def __post_init__(self):
        unknown = self.announce.keys() - self.actions.keys()
        if unknown:
            raise ValueError(f"{self.name}: no such action to announce: {sorted(unknown)}")


class StatusWorker:
    def __init__(self, domains: list[Domain], poll_interval=5):
        self._domains = {domain.name: domain for domain in domains}
        self._poll_interval = poll_interval  # the default, see Domain.poll_interval
        # The time of the last poll for each domain. The start value is
        # -inf, not 0, because time.monotonic() can start near 0, and the
        # first poll must run immediately.
        self._last_poll = {name: float("-inf") for name in self._domains}

        self._lock = threading.Lock()
        # None until the first poll is complete, because the value is not
        # known yet.
        self._snapshots = {name: None for name in self._domains}
        self._errors = {name: None for name in self._domains}
        # Errors of actions, separate from errors of polls.
        self._action_errors = {name: None for name in self._domains}
        # The pending_key of the action that failed, see
        # get_action_error_for().
        self._action_error_keys = {name: None for name in self._domains}

        self._failures = []  # announced failures nobody has taken yet
        self._action_queue = []
        self._acting = set()  # domains whose actions a thread is working through
        self._acted = set()  # domains to poll again because an action is through
        self._wake = threading.Event()  # something to do before the next tick
        self._pending = set()  # {(domain_name, key)}
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    def pause(self):
        """Nobody is looking (VISION.md's R3 hibernation hook): poll each
        domain only every PAUSED_POLL_SECONDS. Not never, or the first
        thing seen on the next summon would be hours old. Actions run as
        always. Called every frame, like resume().
        """
        self._paused.set()

    def resume(self) -> bool:
        """Somebody is looking (again): everything is due right away.
        Returns whether it was paused."""
        if not self._paused.is_set():
            return False
        self._paused.clear()
        self._last_poll = {name: float("-inf") for name in self._domains}
        self._wake.set()
        return True

    def domain_names(self) -> set:
        """The domains of this worker. CombinedStatus uses this to find the
        worker for a domain.
        """
        return set(self._domains.keys())

    def get(self, domain_name):
        """The last value of a domain, or None if it is not known (no poll yet,
        or an error). This does not wait for a poll.
        """
        with self._lock:
            return self._snapshots[domain_name]

    def get_error(self, domain_name):
        """The error of the last poll, or None."""
        with self._lock:
            return self._errors[domain_name]

    def get_action_error(self, domain_name):
        """The error of the last action, or None. The next action clears it, a
        poll does not.
        """
        with self._lock:
            return self._action_errors[domain_name]

    def get_action_error_for(self, domain_name, key):
        """The error of the last action, but only if it was for this key.

        All networks share the domain "wifi". Without this, the error of one
        network would show for a different one. `key` is the pending_key of
        request_action().
        """
        with self._lock:
            if self._action_error_keys[domain_name] != key:
                return None
            return self._action_errors[domain_name]

    def take_failures(self) -> list[str]:
        """What went wrong since the last call, ready to be shown, for
        the actions a domain lists in Domain.announce."""
        with self._lock:
            failures, self._failures = self._failures, []
            return failures

    def is_pending(self, domain_name, key):
        with self._lock:
            return (domain_name, key) in self._pending

    def has_pending(self):
        with self._lock:
            return len(self._pending) > 0

    def request_action(self, domain_name, action_name, arg=None, pending_key=None):
        """Ask the worker to run an action.

        `arg` is the argument for the action. pending_key is the name for
        is_pending(). If it is not given, it is `arg`.
        """
        if pending_key is None:
            pending_key = arg
        with self._lock:
            self._action_queue.append((domain_name, action_name, arg, pending_key))
            self._pending.add((domain_name, pending_key))
        self._wake.set()

    def _start_actions(self):
        """Run the actions in separate threads.

        A connection can take half a minute or wait for the user, and the
        polls must continue. The actions of one domain run one after the
        other.
        """
        with self._lock:
            idle = {domain_name for domain_name, *_ in self._action_queue} - self._acting
            self._acting |= idle
        for domain_name in idle:
            threading.Thread(target=self._run_actions, args=(domain_name,), daemon=True).start()

    def _run_actions(self, domain_name):
        while True:
            with self._lock:
                action = next((queued for queued in self._action_queue if queued[0] == domain_name), None)
                if action is None:
                    self._acting.discard(domain_name)
                    return
                self._action_queue.remove(action)
            self._perform(*action)
            with self._lock:
                self._acted.add(domain_name)
            self._wake.set()

    def _perform(self, domain_name, action_name, arg, pending_key):
        domain = self._domains.get(domain_name)
        with self._lock:
            self._action_errors[domain_name] = None
            self._action_error_keys[domain_name] = pending_key
        try:
            if domain is not None:
                action = domain.actions.get(action_name)
                if action is not None:
                    action(arg)
        except Exception as e:
            error = str(e) or type(e).__name__
            with self._lock:
                self._action_errors[domain_name] = error
                if action_name in domain.announce:
                    self._failures.append(f"{domain.announce[action_name]} failed: {error}")
        finally:
            with self._lock:
                self._pending.discard((domain_name, pending_key))

    def _run(self):
        while not self._stop.is_set():
            self._start_actions()
            with self._lock:
                acted_domain_names, self._acted = self._acted, set()

            # A domain is polled when its interval ends, and also
            # immediately after an action, so that the result shows.
            now = time.monotonic()
            paused = self._paused.is_set()
            due = {
                name: domain for name, domain in self._domains.items()
                if name in acted_domain_names or now - self._last_poll[name] > self._interval(domain, paused)
            }
            for name, domain in due.items():
                try:
                    result, error = domain.poll(), None
                except Exception as e:
                    result, error = None, str(e) or type(e).__name__
                self._last_poll[name] = now
                # Right away, not after the round: one slow domain
                # shouldn't hide what the others already found.
                with self._lock:
                    self._snapshots[name] = result
                    self._errors[name] = error

            self._wake.wait(1 if paused else 0.2)
            self._wake.clear()

    def _interval(self, domain, paused):
        interval = domain.poll_interval if domain.poll_interval is not None else self._poll_interval
        return max(interval, PAUSED_POLL_SECONDS) if paused else interval
