"""Tests for the cava visualizer reader's pure logic (parse_cava_line)
plus CavaReader's start()/stop(), the latter with small shell scripts in
cava's place where a process is needed.
"""

import errno
import os
import subprocess
import time

import pytest

import tuicc.media.cava as cava_module
from tuicc.media.cava import CavaReader, parse_cava_line, ASCII_MAX_RANGE


# ---------- parse_cava_line ----------

def test_parse_cava_line_real_fixture():
    # Real shape confirmed against an actual cava run: semicolon-
    # delimited integers, one per bar.
    assert parse_cava_line("3;7;12;0;16;4") == [3, 7, 12, 0, 16, 4]


def test_parse_cava_line_strips_trailing_newline():
    assert parse_cava_line("1;2;3\n") == [1, 2, 3]


def test_parse_cava_line_empty_line_returns_empty():
    assert parse_cava_line("") == []


def test_parse_cava_line_ignores_trailing_delimiter():
    # cava's bar_delimiter follows every bar including the last one.
    assert parse_cava_line("1;2;3;") == [1, 2, 3]


# ---------- CavaReader.start() — missing binary ----------

def test_start_missing_binary_does_not_raise(monkeypatch, tmp_path):
    monkeypatch.setattr(cava_module, "CONFIG_PATH", tmp_path / "cava.conf")

    def _raise(*args, **kwargs):
        raise FileNotFoundError("no such file")

    monkeypatch.setattr(cava_module.subprocess, "Popen", _raise)

    reader = CavaReader(bars=10)
    reader.start()  # must not raise — cava missing is a real, expected condition

    assert reader.is_running() is False
    assert reader.get_frame() is None


def test_start_missing_binary_does_not_set_get_error(monkeypatch, tmp_path):
    # Deliberate, explicit product decision: a missing OPTIONAL
    # cosmetic extra has zero functional impact and shouldn't surface
    # as a warning the way a real backend outage does — see
    # get_error()'s own docstring.
    monkeypatch.setattr(cava_module, "CONFIG_PATH", tmp_path / "cava.conf")
    monkeypatch.setattr(cava_module.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))

    reader = CavaReader()
    reader.start()

    assert reader.get_error() is None


def test_start_missing_binary_does_not_spawn_thread(monkeypatch, tmp_path):
    monkeypatch.setattr(cava_module, "CONFIG_PATH", tmp_path / "cava.conf")
    monkeypatch.setattr(cava_module.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))

    reader = CavaReader()
    reader.start()

    assert reader._thread is None


def test_start_missing_binary_does_not_retry_on_next_call(monkeypatch, tmp_path):
    monkeypatch.setattr(cava_module, "CONFIG_PATH", tmp_path / "cava.conf")
    calls = []

    def _raise(*args, **kwargs):
        calls.append(1)
        raise FileNotFoundError()

    monkeypatch.setattr(cava_module.subprocess, "Popen", _raise)

    reader = CavaReader()
    reader.start()  # main.py calls start() every frame something's playing —
    reader.start()  # a 2nd call must not re-attempt the doomed Popen.

    assert calls == [1]


# ---------- CavaReader.stop() — no-op when never started ----------

def test_stop_without_start_does_not_raise():
    reader = CavaReader()
    reader.stop()  # must not raise
    assert reader.is_running() is False


# ---------- CavaReader.start() — no-op if already running ----------

def test_start_is_a_noop_if_already_running(monkeypatch, tmp_path):
    monkeypatch.setattr(cava_module, "CONFIG_PATH", tmp_path / "cava.conf")
    calls = []

    class _FakeProcess:
        def poll(self):
            return None  # still running

    fake = _FakeProcess()

    def _popen(*args, **kwargs):
        calls.append(1)
        return fake

    monkeypatch.setattr(cava_module.subprocess, "Popen", _popen)

    reader = CavaReader()
    reader._process = fake  # pretend it's already running, skip the real thread spin-up
    reader.start()

    assert calls == []  # Popen never called again


# ---------- a cava that doesn't work ----------

@pytest.fixture
def cava_script(monkeypatch, tmp_path):
    """cava_script(body) puts a cava with that body on the PATH, and
    counts how many times it ran in the file it returns."""
    monkeypatch.setattr(cava_module, "CONFIG_PATH", tmp_path / "cava.conf")
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    runs = tmp_path / "runs"
    runs.touch()

    def write(body):
        script = tmp_path / "cava"
        script.write_text(f"#!/bin/sh\necho >> {runs}\n{body}\n")
        script.chmod(0o755)
        return runs

    return write


def _until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def _runs(runs):
    return len(runs.read_text())


def test_a_cava_that_ends_at_once_is_not_started_on_every_frame(cava_script):
    runs = cava_script("echo 'no audio device' >&2; exit 1")
    reader = CavaReader()

    reader.start()
    _until(lambda: reader.get_error() is not None)
    for _frame in range(5):
        reader.start()

    assert reader.get_error() == "no audio device"
    assert _runs(runs) == 1


def test_it_gets_another_try_later_and_its_error_goes_when_it_works(cava_script, monkeypatch):
    runs = cava_script("exit 1")
    reader = CavaReader()
    reader.start()
    _until(lambda: reader.get_error() is not None)

    cava_script("echo '1;2;3'; exec sleep 30")
    now = time.monotonic()
    monkeypatch.setattr(cava_module.time, "monotonic", lambda: now + cava_module.RETRY_SECONDS + 1)
    reader.start()
    monkeypatch.undo()
    _until(lambda: reader.get_frame() == [1, 2, 3])

    assert _runs(runs) == 2
    assert reader.get_error() is None
    reader.stop()


def test_music_that_is_paused_and_goes_on_starts_it_right_away(cava_script):
    runs = cava_script("echo '1;2;3'; exec sleep 30")
    reader = CavaReader()

    for _song in range(2):
        reader.start()
        _until(lambda: reader.get_frame() == [1, 2, 3])
        reader.stop()

    assert _runs(runs) == 2


def test_stopping_it_is_not_an_error(cava_script):
    # Its output ends while stop() still waits for it.
    cava_script("trap 'exec 1>&-; sleep 0.2; exit' TERM; echo '1;2;3'; while :; do sleep 0.02; done")
    reader = CavaReader()
    reader.start()
    _until(lambda: reader.get_frame() is not None)
    thread = reader._thread
    reader.stop()
    thread.join(timeout=5)

    assert reader.get_error() is None


def test_a_config_that_cant_be_written_is_an_error(cava_script, monkeypatch):
    runs = cava_script("exec sleep 30")

    def refuse(self):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(CavaReader, "_write_config", refuse)
    reader = CavaReader()

    reader.start()

    assert reader.get_error() == "cava: No space left on device"
    assert _runs(runs) == 0


# ---------- config file generation ----------

def test_write_config_includes_bars_and_levels(monkeypatch, tmp_path):
    config_path = tmp_path / "cava.conf"
    monkeypatch.setattr(cava_module, "CONFIG_PATH", config_path)

    reader = CavaReader(bars=24)
    reader._write_config()

    content = config_path.read_text()
    assert "bars = 24" in content
    assert f"ascii_max_range = {ASCII_MAX_RANGE}" in content
    assert "method = raw" in content
    assert "data_format = ascii" in content
    assert "channels = mono" in content
