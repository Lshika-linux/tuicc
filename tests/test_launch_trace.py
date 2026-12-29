"""Tests for launch_trace.py, against a fake /proc tree built under
tmp_path (same approach as test_procmon.py), plus some with a real
process that does what real apps do to cover their tracks.
"""

import os
import signal
import sys
import time

import pytest

from tuicc.actions import spawn_detached
from tuicc.launch_trace import LAUNCH_ENV, comes_from_launch, launch_is_running, start_ticks


def _write_proc(tmp_path, pid, session=1, state="S", tty=0, started=0, output=None, environ=()):
    d = tmp_path / "proc" / str(pid)
    (d / "fd").mkdir(parents=True)
    # proc(5): state is field 3, session 6, tty_nr 7, starttime 22.
    fields = [state, "1", "0", str(session), str(tty)] + ["0"] * 14 + [str(started)]
    (d / "stat").write_text(f"{pid} (a (weird) name) " + " ".join(fields) + "\n")
    (d / "environ").write_text("".join(f"{variable}\0" for variable in environ))
    if output is not None:
        (d / "fd" / "1").symlink_to(output)
    return str(tmp_path / "proc")


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "launch.log"
    path.write_text("")
    return path


def test_launched_process_itself(tmp_path):
    proc_path = _write_proc(tmp_path, 100, session=100)

    assert comes_from_launch(100, 100, None, proc_path)


def test_process_in_the_launch_s_session(tmp_path):
    proc_path = _write_proc(tmp_path, 200, session=100)

    assert comes_from_launch(200, 100, None, proc_path)


def test_process_writing_into_the_launch_s_log(tmp_path, log):
    # Chromium-based apps leave the session, and overwrite their
    # environment.
    proc_path = _write_proc(tmp_path, 200, session=200, output=log)

    assert comes_from_launch(200, 100, log, proc_path)
    assert not comes_from_launch(200, 100, None, proc_path)


def test_process_with_the_launch_s_environment(tmp_path, log):
    # An updater that lets go of the app it starts altogether.
    proc_path = _write_proc(tmp_path, 200, session=200, environ=["HOME=/", f"{LAUNCH_ENV}=launch.log", "LANG=C"])

    assert comes_from_launch(200, 100, log, proc_path)


def test_process_started_by_hand_in_a_terminal_that_was_launched(tmp_path, log):
    # The shell in there has the variable, and so has all it starts.
    proc_path = _write_proc(tmp_path, 200, session=200, tty=34816, environ=[f"{LAUNCH_ENV}=launch.log"])

    assert not comes_from_launch(200, 100, log, proc_path)


def test_process_of_another_launch(tmp_path, log):
    other_log = tmp_path / "other.log"
    other_log.write_text("")
    proc_path = _write_proc(tmp_path, 200, session=101, output=other_log, environ=[f"{LAUNCH_ENV}=other.log"])

    assert not comes_from_launch(200, 100, log, proc_path)


def test_process_that_is_gone(tmp_path, log):
    proc_path = _write_proc(tmp_path, 200)

    assert not comes_from_launch(999, 100, log, proc_path)
    assert start_ticks(999, proc_path) is None


def test_process_that_keeps_its_secrets(tmp_path, log):
    # Another user's: neither fd/ nor environ can be read.
    proc_path = _write_proc(tmp_path, 200, session=200)
    os.remove(tmp_path / "proc" / "200" / "environ")

    assert not comes_from_launch(200, 100, log, proc_path)


def test_start_ticks(tmp_path):
    _write_proc(tmp_path, 100, started=5000)
    proc_path = _write_proc(tmp_path, 50, started=700)

    assert start_ticks(50, proc_path) < start_ticks(100, proc_path)


def test_launch_is_running_while_anything_of_it_is(tmp_path, log):
    _write_proc(tmp_path, 1, session=1)
    proc_path = _write_proc(tmp_path, 200, session=200, output=log)
    (tmp_path / "proc" / "meminfo").write_text("")

    assert launch_is_running(100, log, proc_path)
    assert not launch_is_running(101, None, proc_path)


def test_launch_is_not_running_when_only_a_zombie_is_left(tmp_path):
    proc_path = _write_proc(tmp_path, 100, session=100, state="Z")

    assert not launch_is_running(100, None, proc_path)


# What's left to go by once the process has a session of its own and its
# parent is gone: only its output, or only its environment.
LEAVES_THE_SESSION = "import os, time\nif os.fork(): os._exit(0)\nos.setsid()\n"
SAYS_WHO_IT_IS = "print(os.getpid(), flush=True)\n"


@pytest.mark.parametrize("env, script", [
    ({}, LEAVES_THE_SESSION + SAYS_WHO_IT_IS + "time.sleep(60)"),
    ({LAUNCH_ENV: "launch.log"},
     LEAVES_THE_SESSION + SAYS_WHO_IT_IS + "null = os.open(os.devnull, os.O_RDWR)\nfor fd in range(3): os.dup2(null, fd)\ntime.sleep(60)"),
], ids=["output", "environment"])
def test_real_process_is_traced_after_letting_go_of_its_parent(tmp_path, env, script):
    log_path = tmp_path / "launch.log"
    launched = spawn_detached([sys.executable, "-c", script], log_path=log_path, env=env)
    launch_pid = launched.pid
    deadline = time.monotonic() + 10
    while not log_path.read_text() and time.monotonic() < deadline:
        time.sleep(0.02)
    child = int(log_path.read_text())
    try:
        time.sleep(0.1)  # until it has let go of its output too
        assert child != launch_pid
        assert comes_from_launch(child, launch_pid, log_path)
        assert not comes_from_launch(child, launch_pid, None)
        assert not comes_from_launch(os.getpid(), launch_pid, log_path)
        assert launch_is_running(launch_pid, log_path)
    finally:
        os.kill(child, signal.SIGKILL)
        launched.wait()
    while launch_is_running(launch_pid, log_path) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not launch_is_running(launch_pid, log_path)
