"""CPU and memory of each window, for the system monitor.

A window often has only a small main process, and its children do the work.
Thus the values of all descendants are added. One pass through /proc is
sufficient for all windows.

This file runs in the background thread and must not use the provider. The
main thread gives the list of windows with PidFeed.set(), and the background
thread reads it with PidFeed.get().
"""

import os
import threading
import time
from dataclasses import dataclass, field

CLK_TCK = os.sysconf("SC_CLK_TCK")  # ticks per second for utime/stime, almost always 100
PROC_PATH = "/proc"


@dataclass
class WindowInfo:
    """One window, for the PidFeed. window_id is Window.id. pid is None if the
    WM does not give it. The window then has no CPU and memory values.
    """
    window_id: str
    app_id: str
    title: str
    pid: int | None


class PidFeed:
    """The list of windows of the current frame, safe for two threads. main.py
    writes it in each frame, see the module docstring.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._windows: list[WindowInfo] = []

    def set(self, windows: list[WindowInfo]) -> None:
        with self._lock:
            self._windows = windows

    def get(self) -> list[WindowInfo]:
        with self._lock:
            return list(self._windows)


def flatten_windows(state) -> list[WindowInfo]:
    """Make one WindowInfo for each window on all workspaces. The state does
    not contain the window of tuicc.
    """
    windows = []
    for region in state.regions:
        for window in region.windows:
            windows.append(WindowInfo(
                window_id=window.id, app_id=window.app_id,
                title=window.title, pid=window.pid,
            ))
    return windows


@dataclass
class _ProcSample:
    pid: int
    ppid: int
    utime: int  # ticks in user mode, without children
    stime: int  # ticks in the kernel, without children


def read_stat_fields(pid: int, proc_path: str = PROC_PATH) -> list[str] | None:
    """The fields of /proc/<pid>/stat from field 3. Field N of proc(5) is at
    index N - 3.

    The result is None if the process ended or is not visible to this user
    (hidepid).

    The name (field 2) can contain spaces and parentheses, so the text is
    divided after the last ")". The kernel cuts the name to 15 bytes, which
    can divide a character. Thus errors="replace" is necessary.
    """
    try:
        with open(f"{proc_path}/{pid}/stat", errors="replace") as f:
            line = f.read()
    except OSError:
        return None
    rparen = line.rfind(")")
    if rparen == -1:
        return None
    return line[rparen + 2:].split()


def _read_stat_line(pid: int, proc_path: str = PROC_PATH) -> _ProcSample | None:
    """The stat fields of one process, or None if it ended."""
    fields = read_stat_fields(pid, proc_path)
    if fields is None:
        return None
    # field 4 (ppid), 14/15 (utime/stime)
    try:
        ppid = int(fields[1])
        utime = int(fields[11])
        stime = int(fields[12])
    except (IndexError, ValueError):
        return None
    return _ProcSample(pid=pid, ppid=ppid, utime=utime, stime=stime)


def is_descendant_of(pid: int, ancestor: int, proc_path: str = PROC_PATH) -> bool:
    """True if pid is `ancestor` or one of its descendants.

    A process that does not exist gives False. The number of steps has a
    limit, because the tree can change while it is read.
    """
    current = pid
    for _ in range(128):
        if current == ancestor:
            return True
        sample = _read_stat_line(current, proc_path)
        if sample is None or sample.ppid <= 0:
            return False
        current = sample.ppid
    return False


def scan_all_processes(proc_path: str = PROC_PATH) -> dict[int, _ProcSample]:
    """Read the stat fields of all processes in one pass.

    A process that ends at this time is left out. Tests can give a different
    proc_path.
    """
    samples = {}
    try:
        entries = os.listdir(proc_path)
    except OSError:
        return {}
    for entry in entries:
        if not entry.isdigit():
            continue
        sample = _read_stat_line(int(entry), proc_path)
        if sample is not None:
            samples[sample.pid] = sample
    return samples


def build_children_map(samples: dict[int, _ProcSample]) -> dict[int, list[int]]:
    """Make ppid -> [child pids]. pending_moves.py also uses this."""
    children: dict[int, list[int]] = {}
    for pid, sample in samples.items():
        children.setdefault(sample.ppid, []).append(pid)
    return children


def subtree_pids(root_pid: int, children_map: dict[int, list[int]]) -> list[int]:
    """root_pid and all its descendants."""
    result = []
    seen = set()
    stack = [root_pid]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        result.append(pid)
        stack.extend(children_map.get(pid, []))
    return result


def renice(root_pid: int, value: int, proc_path: str = PROC_PATH) -> None:
    """Set the nice value for a process and its descendants.

    In Linux, each thread has its own nice value, so it is set for each
    thread. If it cannot be set for root_pid, raise an OSError. If it cannot
    be set for a descendant, continue.
    """
    os.setpriority(os.PRIO_PROCESS, root_pid, value)
    for pid in subtree_pids(root_pid, build_children_map(scan_all_processes(proc_path))):
        try:
            threads = os.listdir(f"{proc_path}/{pid}/task")
        except OSError:
            continue
        for thread in threads:
            try:
                os.setpriority(os.PRIO_PROCESS, int(thread), value)
            except (ProcessLookupError, PermissionError):
                pass


def _read_rss_kb(pid: int, proc_path: str = PROC_PATH) -> int | None:
    """The memory of one process in kB, or None if it cannot be read. None is
    not the same as 0.
    """
    try:
        with open(f"{proc_path}/{pid}/status", errors="replace") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        return None
    return None  # no VmRSS line, so not known


@dataclass
class WindowStat:
    """The CPU and memory of one window."""
    window_id: str
    app_id: str
    title: str
    pid: int | None
    # None until the second poll, because the CPU value is the difference
    # between two polls.
    cpu_percent: float | None
    rss_kb: int | None


@dataclass
class ProcMonSampler:
    """Calculate the CPU percentage from two polls.

    The kernel gives only the total time since the start of a process. Thus
    one instance must be used for all polls.
    """
    _prev_samples: dict[int, _ProcSample] = field(default_factory=dict)
    _prev_time: float | None = None

    def poll(self, windows: list[WindowInfo], proc_path: str = PROC_PATH) -> list[WindowStat]:
        samples = scan_all_processes(proc_path)
        children_map = build_children_map(samples)
        now = time.monotonic()
        elapsed = (now - self._prev_time) if self._prev_time is not None else None

        results = []
        for w in windows:
            if w.pid is None:
                results.append(WindowStat(w.window_id, w.app_id, w.title, None, None, None))
                continue

            pids = subtree_pids(w.pid, children_map)
            total_ticks = sum(
                samples[p].utime + samples[p].stime for p in pids if p in samples
            )

            cpu_percent = None
            if elapsed and elapsed > 0:
                prev_ticks = sum(
                    self._prev_samples[p].utime + self._prev_samples[p].stime
                    for p in pids if p in self._prev_samples
                )
                delta_ticks = total_ticks - prev_ticks
                cpu_percent = max(0.0, (delta_ticks / CLK_TCK) / elapsed * 100)

            rss_values = [_read_rss_kb(p, proc_path) for p in pids]
            rss_values = [v for v in rss_values if v is not None]
            rss_kb = sum(rss_values) if rss_values else None

            results.append(WindowStat(w.window_id, w.app_id, w.title, w.pid, cpu_percent, rss_kb))

        self._prev_samples = samples
        self._prev_time = now
        return results
