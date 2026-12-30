"""CombinedStatus: the object ctx.status that all modules use.

Some domains are in the StatusWorker (polls) and some in the PushWorker
(events), see push_worker.py. This class finds the worker for a domain and
calls it. Thus a module does not need to know which worker a domain uses.
The class has no state of its own.
"""


class CombinedStatus:
    def __init__(self, pull_worker, push_worker):
        pull_names = pull_worker.domain_names()
        push_names = push_worker.domain_names()
        overlap = pull_names & push_names
        if overlap:
            # A domain in both workers is a mistake in app_setup.py. Raise
            # an error, or only one of them would be used without a message.
            raise ValueError(f"domain(s) registered with both pull and push workers: {sorted(overlap)}")

        self._pull = pull_worker
        self._push = push_worker
        self._owner = {name: pull_worker for name in pull_names}
        self._owner.update({name: push_worker for name in push_names})

    def _worker_for(self, domain_name):
        # An unknown domain is a mistake of the caller. The StatusWorker
        # raises a KeyError for it.
        return self._owner.get(domain_name, self._pull)

    def domain_names(self) -> set:
        """The names of all domains in both workers.

        Some domains are optional, such as "weather". Use this before get(),
        because get() raises a KeyError for a domain that does not exist.
        """
        return set(self._owner.keys())

    def start(self):
        self._pull.start()
        self._push.start()

    def stop(self):
        self._pull.stop()
        self._push.stop()

    # A domain that waits for events costs nothing while tuicc is hidden,
    # and would miss the ones it isn't told about: only polling pauses.
    def pause(self):
        self._pull.pause()

    def resume(self) -> bool:
        return self._pull.resume()

    def get(self, domain_name):
        return self._worker_for(domain_name).get(domain_name)

    def get_error(self, domain_name):
        return self._worker_for(domain_name).get_error(domain_name)

    def get_action_error(self, domain_name):
        return self._worker_for(domain_name).get_action_error(domain_name)

    def get_action_error_for(self, domain_name, key):
        return self._worker_for(domain_name).get_action_error_for(domain_name, key)

    def take_failures(self) -> list[str]:
        return self._pull.take_failures()  # no push domain has actions to announce

    def is_pending(self, domain_name, key):
        return self._worker_for(domain_name).is_pending(domain_name, key)

    def has_pending(self) -> bool:
        return self._pull.has_pending() or self._push.has_pending()

    def request_action(self, domain_name, action_name, arg=None, pending_key=None):
        self._worker_for(domain_name).request_action(domain_name, action_name, arg, pending_key)
