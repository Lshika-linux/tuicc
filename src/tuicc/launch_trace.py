"""Finds which app start a process comes from. pending_moves.py uses this for
each new window.

The pid from spawn_detached() is often not the pid of the window. Scripts
start other processes, an updater starts the real app and ends, and some
apps give the request to a process that already runs.

A process keeps three signs of its start:
- the session id, because each start has its own session
- the log file as its output
- the environment variable LAUNCH_ENV

Most apps keep two of them. See
CLAUDE/NOTES/design-decisions.md#launch-traces.
"""

import os

from tuicc.procmon import PROC_PATH, read_stat_fields

# Set to the name of the launch's log file, which no other launch has.
LAUNCH_ENV = "TUICC_LAUNCH"


def comes_from_launch(pid: int, launch_pid: int, log_path, proc_path: str = PROC_PATH) -> bool:
    """Whether pid is the launched process itself or anything it started,
    going by the traces in this module's docstring. log_path is None for
    a launch without one, which leaves only its session to go by.
    """
    if pid == launch_pid:
        return True
    fields = read_stat_fields(pid, proc_path)
    if fields is None:
        return False
    if int(fields[3]) == launch_pid:  # session id
        return True
    if log_path is None:
        return False
    if _writes_into(pid, log_path, proc_path):
        return True
    # Started from a shell in a terminal that was launched here, a
    # process has the variable too, but also that terminal's tty: it was
    # the user who started it.
    return fields[4] == "0" and _has_mark(pid, log_path.name, proc_path)


def _writes_into(pid: int, log_path, proc_path: str) -> bool:
    """Compares the files, not their names: those can differ for an app
    in a mount namespace of its own (bubblewrap)."""
    for fd in (1, 2):
        try:
            if os.path.samefile(f"{proc_path}/{pid}/fd/{fd}", log_path):
                return True
        except OSError:
            continue
    return False


def _has_mark(pid: int, mark: str, proc_path: str) -> bool:
    try:
        with open(f"{proc_path}/{pid}/environ", "rb") as f:
            return f"{LAUNCH_ENV}={mark}".encode() in f.read().split(b"\0")
    except OSError:
        return False


def launch_is_running(launch_pid: int, log_path, proc_path: str = PROC_PATH) -> bool:
    """True if a process of this app start still runs. A process that ended but
    still has an entry (state Z) does not count. This reads all processes,
    so do not call it more than one time each second.
    """
    for name in os.listdir(proc_path):
        if not name.isdigit():
            continue
        fields = read_stat_fields(int(name), proc_path)
        if fields and fields[0] != "Z" and comes_from_launch(int(name), launch_pid, log_path, proc_path):
            return True
    return False


def start_ticks(pid: int, proc_path: str = PROC_PATH) -> int | None:
    """When pid started, in clock ticks since boot: only good for
    comparing two processes. None if it's gone."""
    fields = read_stat_fields(pid, proc_path)
    return int(fields[19]) if fields is not None else None
