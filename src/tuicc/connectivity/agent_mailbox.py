"""AgentMailbox: holds the question of a D-Bus agent until it is answered.

The agent (iwd, bluez or NetworkManager) receives the question in its own
thread. The main thread shows it and gets the answer from the user. Each
agent has its own mailbox with a maximum of one question.

No thread waits for the answer here. The thread of the agent must continue,
because the daemon can cancel the question at any time. The code that ends
the question calls pop_request(). This is the answer of the user, Esc, or
the daemon.
"""

import threading


class AgentMailbox:
    def __init__(self):
        self._lock = threading.Lock()
        self._request = None

    def publish(self, request) -> None:
        """Called from the agent's dispatch thread when a new callback
        (RequestPassphrase/RequestConfirmation/...) arrives."""
        with self._lock:
            self._request = request

    def get_request(self):
        """The current question, or None. This does not remove it, so the main
        thread can read it in each frame.
        """
        with self._lock:
            return self._request

    def has_pending(self) -> bool:
        with self._lock:
            return self._request is not None

    def pop_request(self):
        """Remove the current question and return it, or None. All code that
        ends a question uses this.
        """
        with self._lock:
            request, self._request = self._request, None
            return request
