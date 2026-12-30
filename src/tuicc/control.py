"""Runs the commands of the [[control.toggle]] entries.

Each toggle has two or more states. The next state is (index + 1) % number
of states. Thus a switch with two states needs no special code.

Errors of a poll are not caught here, the StatusWorker shows them.
"""

import shlex
import subprocess
import time

from tuicc.actions import start_and_watch

# The time to wait for a command that fails immediately, see
# actions.start_and_watch().
QUICK_FAILURE_WINDOW_SECONDS = 0.3

# The maximum time to wait until the toggle reports the new state, see
# run_state_command().
CONFIRM_TIMEOUT_SECONDS = 2.0


def probe_state(status_command: str, shell_true: bool) -> bool:
    """True if status_command ends with exit code 0, which means "this is the
    current state".
    """
    cmd = status_command if shell_true else shlex.split(status_command)
    result = subprocess.run(cmd, shell=shell_true, capture_output=True, text=True, timeout=5)
    return result.returncode == 0


def find_current_state(states: list[dict], shell_true: bool) -> str:
    """The name of the first state whose status_command reports 0.

    Only the last state can have no status_command. It is the result if no
    other state matched. If all states have one and none matched, raise a
    RuntimeError.
    """
    unprobed_name = None
    for state in states:
        if state["status_command"] is None:
            unprobed_name = state["name"]
            continue
        if probe_state(state["status_command"], shell_true):
            return state["name"]
    if unprobed_name is not None:
        return unprobed_name
    raise RuntimeError("status_command output matched none of the configured states")


def next_state_name(states: list[dict], current_name: str | None) -> str:
    """The name of the next state, or of the first one if the current state is
    not known.
    """
    names = [state["name"] for state in states]
    if current_name not in names:
        return names[0]
    index = names.index(current_name)
    return names[(index + 1) % len(names)]


def run_state_command(
    states: list[dict], target_name: str, shell_true: bool, confirm_timeout: float = CONFIRM_TIMEOUT_SECONDS
) -> None:
    """Run the command of a state and wait until the toggle reports this state.

    The row blinks until this function ends. Without the wait, it would stop
    before the change is visible. The wait has a maximum (confirm_timeout),
    because the next action must not wait forever.
    """
    for state in states:
        if state["name"] != target_name:
            continue
        start_and_watch(state["command"], shell_true, QUICK_FAILURE_WINDOW_SECONDS)
        deadline = time.monotonic() + confirm_timeout
        while time.monotonic() < deadline:
            try:
                if find_current_state(states, shell_true) == target_name:
                    return
            except RuntimeError:
                return  # status matches no configured state at all - not this function's job to keep retrying
            time.sleep(0.1)
        return  # timed out without confirmation - not necessarily a failure, just stop waiting
    raise ValueError(f"no state named {target_name!r} in {[s['name'] for s in states]}")
