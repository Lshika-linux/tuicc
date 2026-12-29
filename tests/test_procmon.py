"""Tests for procmon.py, against a fake /proc tree built under
tmp_path — same "base_path is a parameter, no monkeypatching os
internals" pattern battery.py's own tests already established (see
that file's own docstring). Real /proc/<pid>/stat's exact field
layout (comm parenthesized, ppid at field 4, utime/stime at 14/15) is
reproduced by hand in _write_proc below, not just guessed — verified
against proc(5). Only the renice() tests start real processes.
"""

import os
import signal
import subprocess
import sys

import pytest

from tuicc import procmon
from tuicc.procmon import (
    CLK_TCK, PidFeed, ProcMonSampler, WindowInfo, WindowStat,
    is_descendant_of, read_stat_fields, scan_all_processes, subtree_pids,
)


def _write_proc(tmp_path, pid, ppid, utime=0, stime=0, comm="app", rss_kb=None):
    d = tmp_path / str(pid)
    d.mkdir(exist_ok=True)
    # Fields after the space-separated "pid (comm) " prefix — state is
    # field 3 ("S"), ppid field 4, then pgrp/session/tty_nr/tpgid/flags/
    # minflt/cminflt/majflt/cmajflt (fields 5-13, 9 padding values),
    # then utime (14) stime (15).
    fields = ["S", str(ppid)] + ["0"] * 9 + [str(utime), str(stime)]
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n")
    if rss_kb is not None:
        (d / "status").write_text(f"Name:\t{comm}\nVmRSS:\t{rss_kb} kB\n")


# ---------- is_descendant_of ----------

def test_is_descendant_of_follows_the_ppid_chain(tmp_path):
    # kitty (3305) -> shell (3320) -> tuicc's python (3342): the real
    # shape a terminal-hosted tuicc process has.
    _write_proc(tmp_path, pid=3305, ppid=1)
    _write_proc(tmp_path, pid=3320, ppid=3305)
    _write_proc(tmp_path, pid=3342, ppid=3320)
    assert is_descendant_of(3342, 3305, str(tmp_path))


def test_is_descendant_of_counts_the_process_itself(tmp_path):
    _write_proc(tmp_path, pid=3305, ppid=1)
    assert is_descendant_of(3305, 3305, str(tmp_path))


def test_is_descendant_of_rejects_an_unrelated_process(tmp_path):
    _write_proc(tmp_path, pid=3305, ppid=1)
    _write_proc(tmp_path, pid=9219, ppid=1)
    assert not is_descendant_of(9219, 3305, str(tmp_path))


def test_is_descendant_of_a_dead_process_is_false(tmp_path):
    _write_proc(tmp_path, pid=3305, ppid=1)
    assert not is_descendant_of(4242, 3305, str(tmp_path))


def test_is_descendant_of_stops_on_a_ppid_cycle(tmp_path):
    # Can't happen on a real kernel, but a /proc read racing a reparent
    # must never turn into an infinite loop.
    _write_proc(tmp_path, pid=10, ppid=11)
    _write_proc(tmp_path, pid=11, ppid=10)
    assert not is_descendant_of(10, 3305, str(tmp_path))


# ---------- scan_all_processes / subtree_pids ----------

def test_scan_all_processes_reads_ppid_and_ticks(tmp_path):
    _write_proc(tmp_path, pid=100, ppid=1, utime=50, stime=10)
    samples = scan_all_processes(str(tmp_path))
    assert samples[100].ppid == 1
    assert samples[100].utime == 50
    assert samples[100].stime == 10


def test_scan_all_processes_ignores_non_pid_entries(tmp_path):
    (tmp_path / "self").mkdir()
    (tmp_path / "net").mkdir()
    _write_proc(tmp_path, pid=100, ppid=1)
    samples = scan_all_processes(str(tmp_path))
    assert list(samples.keys()) == [100]


def test_scan_all_processes_missing_proc_dir_returns_empty(tmp_path):
    missing = tmp_path / "does_not_exist"
    assert scan_all_processes(str(missing)) == {}


def test_scan_all_processes_handles_comm_with_spaces_and_parens(tmp_path):
    _write_proc(tmp_path, pid=100, ppid=1, comm="weird (name) here", utime=5, stime=1)
    samples = scan_all_processes(str(tmp_path))
    assert samples[100].utime == 5
    assert samples[100].stime == 1


def test_name_cut_in_the_middle_of_a_letter(tmp_path):
    # What the kernel leaves of "příliš-žluťoučký" after 15 bytes.
    _write_proc(tmp_path, pid=100, ppid=1, utime=5, rss_kb=700)
    for name in ("stat", "status"):
        path = tmp_path / "100" / name
        path.write_bytes(path.read_bytes().replace(b"app", "příliš-žluťoučký".encode()[:15]))
    windows = [WindowInfo(window_id="w1", app_id="app", title="App", pid=100)]

    assert scan_all_processes(str(tmp_path))[100].utime == 5
    assert ProcMonSampler().poll(windows, str(tmp_path))[0].rss_kb == 700


def test_process_that_may_not_be_read_is_left_out(tmp_path):
    # Any OSError will do, and a directory raises one for root too.
    for name in ("stat", "status"):
        (tmp_path / "1" / name).mkdir(parents=True)
    windows = [WindowInfo(window_id="w1", app_id="app", title="App", pid=1)]

    assert read_stat_fields(1, str(tmp_path)) is None
    assert scan_all_processes(str(tmp_path)) == {}
    assert ProcMonSampler().poll(windows, str(tmp_path))[0].rss_kb is None


def test_subtree_pids_includes_root_and_all_descendants():
    children_map = {1: [2, 3], 2: [4], 3: [], 4: []}
    assert set(subtree_pids(1, children_map)) == {1, 2, 3, 4}


def test_subtree_pids_leaf_process_is_just_itself():
    assert subtree_pids(5, children_map={}) == [5]


# ---------- ProcMonSampler ----------

def test_first_poll_has_no_cpu_percent_yet(tmp_path):
    _write_proc(tmp_path, pid=100, ppid=1, utime=100, stime=0, rss_kb=1000)
    sampler = ProcMonSampler()
    windows = [WindowInfo(window_id="w1", app_id="app", title="App", pid=100)]

    results = sampler.poll(windows, str(tmp_path))

    assert results == [WindowStat(
        window_id="w1", app_id="app", title="App", pid=100,
        cpu_percent=None, rss_kb=1000,
    )]


def test_pid_none_window_has_no_cpu_or_rss(tmp_path):
    sampler = ProcMonSampler()
    windows = [WindowInfo(window_id="w1", app_id="app", title="App", pid=None)]

    results = sampler.poll(windows, str(tmp_path))

    assert results == [WindowStat(
        window_id="w1", app_id="app", title="App", pid=None,
        cpu_percent=None, rss_kb=None,
    )]


def test_second_poll_computes_cpu_percent_from_tick_delta(tmp_path, monkeypatch):
    sampler = ProcMonSampler()
    windows = [WindowInfo(window_id="w1", app_id="app", title="App", pid=100)]

    now = [1000.0]
    monkeypatch.setattr(procmon.time, "monotonic", lambda: now[0])

    _write_proc(tmp_path, pid=100, ppid=1, utime=0, stime=0, rss_kb=500)
    sampler.poll(windows, str(tmp_path))

    # One second later, this process burned exactly CLK_TCK ticks total
    # (utime+stime) -> 100% of one core for that whole second.
    now[0] = 1001.0
    _write_proc(tmp_path, pid=100, ppid=1, utime=CLK_TCK, stime=0, rss_kb=500)
    results = sampler.poll(windows, str(tmp_path))

    assert results[0].cpu_percent == 100.0


def test_subtree_cpu_and_rss_are_summed_across_children(tmp_path, monkeypatch):
    sampler = ProcMonSampler()
    windows = [WindowInfo(window_id="w1", app_id="app", title="App", pid=100)]

    now = [2000.0]
    monkeypatch.setattr(procmon.time, "monotonic", lambda: now[0])

    _write_proc(tmp_path, pid=100, ppid=1, utime=0, stime=0, rss_kb=100)
    _write_proc(tmp_path, pid=101, ppid=100, utime=0, stime=0, rss_kb=200)
    sampler.poll(windows, str(tmp_path))

    now[0] = 2001.0
    _write_proc(tmp_path, pid=100, ppid=1, utime=CLK_TCK // 2, stime=0, rss_kb=100)
    _write_proc(tmp_path, pid=101, ppid=100, utime=CLK_TCK // 2, stime=0, rss_kb=200)
    results = sampler.poll(windows, str(tmp_path))

    assert results[0].rss_kb == 300  # 100 (parent) + 200 (child)
    assert results[0].cpu_percent == 100.0  # half a core each, summed to one full core


def test_window_pid_that_has_since_exited_is_just_zero_ticks(tmp_path):
    sampler = ProcMonSampler()
    windows = [WindowInfo(window_id="w1", app_id="gone", title="Gone", pid=999)]

    results = sampler.poll(windows, str(tmp_path))

    assert results[0].pid == 999
    assert results[0].cpu_percent is None  # no prior sample yet regardless
    assert results[0].rss_kb is None  # no matching /proc entry at all


# ---------- PidFeed ----------

def test_pid_feed_starts_empty():
    feed = PidFeed()
    assert feed.get() == []


def test_pid_feed_set_then_get_round_trips():
    feed = PidFeed()
    windows = [WindowInfo(window_id="w1", app_id="app", title="App", pid=100)]
    feed.set(windows)
    assert feed.get() == windows


def test_pid_feed_get_returns_a_copy_not_the_live_list():
    feed = PidFeed()
    windows = [WindowInfo(window_id="w1", app_id="app", title="App", pid=100)]
    feed.set(windows)
    got = feed.get()
    got.append(WindowInfo(window_id="w2", app_id="x", title="X", pid=None))
    assert len(feed.get()) == 1  # mutation of the returned list didn't leak back in


# ---------- renice ----------

APP_WITH_THREADS_AND_A_CHILD = """
import subprocess, threading, time
for _ in range(2):
    threading.Thread(target=time.sleep, args=(20,), daemon=True).start()
child = subprocess.Popen(["sleep", "20"])
print(child.pid, flush=True)
child.wait()
"""


def _nice_values(pid):
    return {os.getpriority(os.PRIO_PROCESS, int(thread)) for thread in os.listdir(f"/proc/{pid}/task")}


def test_renice_reaches_every_thread_and_child():
    # os.setpriority() with the app's pid alone leaves the others at 0.
    app = subprocess.Popen([sys.executable, "-c", APP_WITH_THREADS_AND_A_CHILD], stdout=subprocess.PIPE, text=True)
    child = int(app.stdout.readline())
    try:
        assert len(os.listdir(f"/proc/{app.pid}/task")) == 3

        procmon.renice(app.pid, 19)

        assert _nice_values(app.pid) == {19}
        assert _nice_values(child) == {19}
    finally:
        os.kill(child, signal.SIGKILL)
        app.wait()


def test_renice_of_a_process_that_is_gone_raises():
    gone = subprocess.Popen(["true"])
    gone.wait()

    with pytest.raises(ProcessLookupError):
        procmon.renice(gone.pid, 5)


@pytest.mark.parametrize("error", [ProcessLookupError, PermissionError])
def test_renice_goes_on_after_a_thread_it_cannot_change(tmp_path, monkeypatch, error):
    _write_proc(tmp_path, pid=100, ppid=1)
    _write_proc(tmp_path, pid=200, ppid=100)
    for pid, threads in ((100, (100, 101)), (200, (200,))):
        for thread in threads:
            (tmp_path / str(pid) / "task" / str(thread)).mkdir(parents=True)
    changed = []

    def setpriority(which, thread, value):
        if thread == 101:
            raise error
        changed.append((thread, value))

    monkeypatch.setattr(procmon.os, "setpriority", setpriority)

    procmon.renice(100, 7, str(tmp_path))

    assert set(changed) == {(100, 7), (200, 7)}


# ---------- flatten_windows ----------

def test_flatten_windows_collects_across_all_regions():
    from types import SimpleNamespace
    win1 = SimpleNamespace(id="c1", app_id="firefox", title="Firefox", pid=100)
    win2 = SimpleNamespace(id="c2", app_id="kitty", title="kitty", pid=200)
    state = SimpleNamespace(regions=[
        SimpleNamespace(windows=[win1]),
        SimpleNamespace(windows=[win2]),
    ])

    result = procmon.flatten_windows(state)

    assert result == [
        WindowInfo(window_id="c1", app_id="firefox", title="Firefox", pid=100),
        WindowInfo(window_id="c2", app_id="kitty", title="kitty", pid=200),
    ]


def test_flatten_windows_empty_state_is_empty_list():
    from types import SimpleNamespace
    state = SimpleNamespace(regions=[])
    assert procmon.flatten_windows(state) == []
