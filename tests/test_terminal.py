"""Tests for terminal.py, against a fake /proc tree built under tmp_path
(same approach as test_procmon.py).
"""

import pytest

from tuicc import terminal
from tuicc.terminal import own_terminal, shell_directory, terminal_argv


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    """What shutil.which() finds, and no terminal to be had anywhere else."""
    programs = {"kitty", "foot", "tmux"}
    monkeypatch.setattr(terminal.shutil, "which", lambda name: f"/bin/{name}" if name in programs else None)
    monkeypatch.delenv("TERMINAL", raising=False)
    monkeypatch.setattr(terminal, "own_terminal", lambda pid: None)
    return programs


def _write_proc(tmp_path, pid, ppid, tty, cmdline):
    d = tmp_path / str(pid)
    d.mkdir()
    # proc(5): state is field 3, ppid 4, tty_nr 7.
    (d / "stat").write_text(f"{pid} (app) S {ppid} 0 0 {tty} 0 0\n")
    (d / "cmdline").write_text("\0".join(cmdline) + "\0")


# ---------- terminal_argv ----------

def test_configured_terminal_comes_first(monkeypatch):
    monkeypatch.setenv("TERMINAL", "foot")

    assert terminal_argv("alacritty") == ["alacritty", "-e"]


def test_terminal_variable_comes_second(monkeypatch):
    monkeypatch.setenv("TERMINAL", "foot")
    monkeypatch.setattr(terminal, "own_terminal", lambda pid: "kitty")

    assert terminal_argv("") == ["foot", "-e"]


def test_own_terminal_comes_last(monkeypatch):
    monkeypatch.setattr(terminal, "own_terminal", lambda pid: "kitty")

    assert terminal_argv("") == ["kitty", "-e"]


def test_command_written_out_in_full_is_taken_as_it_is():
    assert terminal_argv("gnome-terminal --") == ["gnome-terminal", "--"]


def test_no_terminal_at_all():
    assert terminal_argv("") is None


# ---------- own_terminal ----------

def test_own_terminal_is_the_first_ancestor_off_the_tty(tmp_path):
    _write_proc(tmp_path, 10, 1, 0, ["/nix/store/abc-kitty/bin/kitty", "--app-id", "tuicc"])
    _write_proc(tmp_path, 20, 10, 34816, ["fish"])
    _write_proc(tmp_path, 30, 20, 34816, ["python", "main.py"])

    assert own_terminal(30, str(tmp_path)) == "kitty"


def test_own_terminal_not_in_one(tmp_path):
    _write_proc(tmp_path, 30, 1, 0, ["python", "main.py"])

    assert own_terminal(30, str(tmp_path)) is None


def test_own_terminal_does_not_take_a_multiplexer_for_one(tmp_path):
    _write_proc(tmp_path, 10, 1, 0, ["tmux"])
    _write_proc(tmp_path, 30, 10, 34816, ["python", "main.py"])

    assert own_terminal(30, str(tmp_path)) is None


def test_own_terminal_must_be_a_program_that_can_be_started(tmp_path):
    # The login shell on a plain console: its parent is "login".
    _write_proc(tmp_path, 10, 1, 0, ["login -- user"])
    _write_proc(tmp_path, 30, 10, 1025, ["python", "main.py"])

    assert own_terminal(30, str(tmp_path)) is None


def test_own_terminal_when_an_ancestor_is_gone(tmp_path):
    _write_proc(tmp_path, 30, 10, 34816, ["python", "main.py"])

    assert own_terminal(30, str(tmp_path)) is None


# ---------- shell_directory ----------

def _write_child(tmp_path, pid, ppid, session, tty, started, cwd):
    d = tmp_path / str(pid)
    d.mkdir()
    fields = ["S", ppid, pid, session, tty] + [0] * 14 + [started]  # proc(5): from field 3, starttime is 22
    (d / "stat").write_text(f"{pid} (zsh) {' '.join(map(str, fields))} 0 0\n")
    (d / "cwd").symlink_to(cwd)


def test_folder_of_the_first_shell_of_a_terminal(tmp_path):
    proc, one, two = tmp_path / "proc", tmp_path / "one", tmp_path / "two"
    for folder in (proc, one, two):
        folder.mkdir()
    _write_child(proc, 30, ppid=10, session=30, tty=5, started=900, cwd=two)  # a second tab
    _write_child(proc, 40, ppid=10, session=40, tty=6, started=500, cwd=one)
    _write_child(proc, 20, ppid=10, session=10, tty=0, started=100, cwd=two)  # a helper of the terminal's
    _write_child(proc, 21, ppid=11, session=21, tty=7, started=100, cwd=two)  # somebody else's

    assert shell_directory(10, str(proc)) == str(one)
    assert shell_directory(99, str(proc)) is None


def test_folder_that_is_gone_is_none(tmp_path):
    (tmp_path / "proc").mkdir()
    _write_child(tmp_path / "proc", 40, ppid=10, session=40, tty=6, started=500, cwd=tmp_path / "gone")

    assert shell_directory(10, str(tmp_path / "proc")) is None
