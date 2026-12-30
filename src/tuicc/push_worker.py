"""PushWorker: reads a value when an event tells that it changed.

It has the same functions as the StatusWorker, which asks again and again.
Each domain has its own thread, because it must wait for its event. The one
thread of the StatusWorker cannot wait for a long time. combined_status.py
hides the difference from the modules.
"""

import threading
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class PushDomain:
    """One thing that the worker watches.

    - watch(stop_event) is a generator. It waits, yields for each change,
      and ends after stop_event is set.
    - refresh() has no argument and returns the current value. It runs at
      the start and after each change.

    Both run in the thread of the domain.
    """
    name: str
    watch: Callable[[threading.Event], object]
    refresh: Callable[[], object]
    actions: dict = field(default_factory=dict)


class PushWorker:
    def __init__(self, domains: list[PushDomain]):
        self._domains = {domain.name: domain for domain in domains}
        self._lock = threading.Lock()
        self._snapshots = {name: None for name in self._domains}
        self._errors = {name: None for name in self._domains}
        self._action_errors = {name: None for name in self._domains}
        self._action_error_keys = {name: None for name in self._domains}
        self._pending = set()
        self._stop = threading.Event()
        self._threads = []

    def domain_names(self) -> set:
        return set(self._domains.keys())

    def start(self):
        for domain in self._domains.values():
            thread = threading.Thread(target=self._watch_loop, args=(domain,), daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self):
        self._stop.set()

    def _refresh_once(self, domain: PushDomain):
        try:
            value = domain.refresh()
            with self._lock:
                self._snapshots[domain.name] = value
                self._errors[domain.name] = None
        except Exception as e:
            with self._lock:
                self._snapshots[domain.name] = None
                self._errors[domain.name] = str(e) or type(e).__name__

    def _watch_loop(self, domain: PushDomain):
        self._refresh_once(domain)
        try:
            for _ in domain.watch(self._stop):
                if self._stop.is_set():
                    break
                self._refresh_once(domain)
        except Exception as e:
            # watch() failed. Store the error, so that the user can see it.
            with self._lock:
                self._errors[domain.name] = str(e) or type(e).__name__

    def get(self, domain_name):
        with self._lock:
            return self._snapshots.get(domain_name)

    def get_error(self, domain_name):
        with self._lock:
            return self._errors.get(domain_name)

    def get_action_error(self, domain_name):
        with self._lock:
            return self._action_errors.get(domain_name)

    def get_action_error_for(self, domain_name, key):
        """The error of the last action, but only if it was for this key. See
        StatusWorker.get_action_error_for().
        """
        with self._lock:
            if self._action_error_keys.get(domain_name) != key:
                return None
            return self._action_errors.get(domain_name)

    def is_pending(self, domain_name, key):
        with self._lock:
            return (domain_name, key) in self._pending

    def has_pending(self):
        with self._lock:
            return len(self._pending) > 0

    def request_action(self, domain_name, action_name, arg=None, pending_key=None):
        """Run an action in its own thread, see StatusWorker.request_action().

        Two actions of one domain can run at the same time. The value is
        read again after the action, because watch() can report the change
        later.
        """
        if pending_key is None:
            pending_key = arg
        domain = self._domains.get(domain_name)
        with self._lock:
            self._action_errors[domain_name] = None
            self._action_error_keys[domain_name] = pending_key
            self._pending.add((domain_name, pending_key))

        def run():
            try:
                if domain is not None:
                    action = domain.actions.get(action_name)
                    if action is not None:
                        action(arg)
            except Exception as e:
                with self._lock:
                    self._action_errors[domain_name] = str(e) or type(e).__name__
            finally:
                with self._lock:
                    self._pending.discard((domain_name, pending_key))
                if domain is not None:
                    self._refresh_once(domain)

        threading.Thread(target=run, daemon=True).start()
