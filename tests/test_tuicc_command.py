"""Tests for contrib/tuicc, the command that install.sh installs.

Each test has its own HOME with a real git clone in it. Only python, pip and
pgrep are fakes. The questions of `uninstall` need a terminal, thus the tests
give the command a pty.
"""

import os
import pty
import shutil
import subprocess
from pathlib import Path

import pytest

COMMAND = Path(__file__).resolve().parent.parent / "contrib" / "tuicc"


def _script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)


class Installed:
    def __init__(self, tmp_path):
        self.home = tmp_path / "home"
        self.origin = tmp_path / "origin"
        self.folder = self.home / ".local/share/tuicc"
        self.config = self.home / ".config/tuicc"
        self.toggle = self.home / ".local/bin/tuicc_toggle.py"
        self.link = self.home / ".local/bin/tuicc"
        self.fakes = tmp_path / "fakes"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.fakes}:{os.environ['PATH']}",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            **{f"GIT_{who}_{what}": "x@example.org" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")},
        }
        self.running(False)

        (self.origin / "contrib").mkdir(parents=True)
        shutil.copy(COMMAND, self.origin / "contrib/tuicc")
        (self.origin / "main.py").write_text("")
        (self.origin / "requirements.txt").write_text("")
        (self.origin / ".gitignore").write_text(".venv/\n")
        self.git(self.origin, "init", "-q", "-b", "main")
        self.commit("first")
        self.git(tmp_path, "clone", "-q", str(self.origin), str(self.folder))

        _script(self.folder / ".venv/bin/python", f'''case "$1" in
            *toggle.py) exec sh "$@" ;;
            *main.py) echo runs "$@" ;;
            *) echo "$@" >> {tmp_path}/pip ;;
        esac''')
        self.pip = tmp_path / "pip"
        _script(self.toggle, f"touch {tmp_path}/toggled; echo success; echo problem >&2")
        self.toggled = tmp_path / "toggled"
        self.link.symlink_to(self.folder / "contrib/tuicc")
        self.config.mkdir(parents=True)
        (self.config / "config.toml").write_text("mine")

    def git(self, where, *args):
        subprocess.run(["git", "-C", str(where), *args], env=self.env, check=True, capture_output=True)

    def commit(self, message):
        self.git(self.origin, "add", "-A")
        self.git(self.origin, "commit", "-q", "--allow-empty", "-m", message)

    def running(self, yes):
        _script(self.fakes / "pgrep", f"exit {0 if yes else 1}")

    def run(self, *args, answers=None, **env):
        """Returns (exit code, all output). answers=None means no terminal."""
        master, slave = pty.openpty()
        try:
            if answers is not None:
                os.write(master, "".join(f"{a}\n" for a in answers).encode())
            done = subprocess.run(
                [str(self.link), *args], env={**self.env, **env}, text=True, timeout=30,
                stdin=subprocess.DEVNULL if answers is None else slave,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
        finally:
            os.close(master)
            os.close(slave)
        return done.returncode, done.stdout


@pytest.fixture
def tuicc(tmp_path):
    return Installed(tmp_path)


def test_without_arguments_it_runs_the_toggle_script_and_shows_only_errors(tuicc):
    assert tuicc.run(SWAYSOCK="/x") == (0, "problem\n")
    assert tuicc.toggled.exists()


def test_without_a_wm_it_says_so(tuicc):
    code, out = tuicc.run()
    assert code == 1 and "no running sway or i3" in out
    assert not tuicc.toggled.exists()


def test_a_missing_toggle_script_is_an_error_with_a_way_out(tuicc):
    tuicc.toggle.unlink()
    code, out = tuicc.run(I3SOCK="/x")
    assert code == 1 and "Run this first: tuicc setup" in out


def test_run_starts_tuicc_in_this_terminal(tuicc):
    assert tuicc.run("run") == (0, f"runs {tuicc.folder}/main.py\n")


@pytest.mark.parametrize("args", [("updat",), ("update", "now")])
def test_a_wrong_argument_shows_the_usage(tuicc, args):
    code, out = tuicc.run(*args)
    assert code == 2 and "tuicc uninstall" in out


def test_update_gets_new_commits_and_packages(tuicc):
    (tuicc.origin / "new.py").write_text("")
    tuicc.commit("A new thing")

    code, out = tuicc.run("update")

    assert code == 0 and "A new thing" in out
    assert (tuicc.folder / "new.py").exists()
    assert "requirements.txt" in tuicc.pip.read_text()
    assert "Ctrl+C" not in out


def test_update_can_replace_the_command_itself(tuicc):
    text = (tuicc.origin / "contrib/tuicc").read_text()
    (tuicc.origin / "contrib/tuicc").write_text("#!/bin/sh\necho new command\n" + "#\n" * len(text))
    tuicc.commit("Other command")

    code, out = tuicc.run("update")

    assert code == 0 and "Other command" in out and "new command" not in out
    assert tuicc.run() == (0, "new command\n")


def test_update_tells_to_restart_a_running_tuicc(tuicc):
    tuicc.commit("x")
    tuicc.running(True)
    assert "press Ctrl+C and start it again" in tuicc.run("update")[1]


def test_update_without_new_commits(tuicc):
    assert tuicc.run("update") == (0, "tuicc is up to date.\n")


def test_update_that_git_refuses_is_an_error(tuicc):
    (tuicc.origin / "main.py").write_text("theirs")
    tuicc.commit("x")
    (tuicc.folder / "main.py").write_text("mine")

    code, out = tuicc.run("update")

    assert code == 1 and "could not update" in out
    assert (tuicc.folder / "main.py").read_text() == "mine"


def test_update_with_failing_pip_is_an_error(tuicc):
    _script(tuicc.folder / ".venv/bin/python", "exit 1")
    code, out = tuicc.run("update")
    assert code == 1 and "pip could not install" in out


def test_uninstall_keeps_the_settings(tuicc):
    code, out = tuicc.run("uninstall", answers=["y", ""])

    assert code == 0 and "tuicc is removed" in out
    assert not tuicc.folder.exists() and not tuicc.toggle.exists() and not tuicc.link.is_symlink()
    assert (tuicc.config / "config.toml").read_text() == "mine"


def test_uninstall_deletes_the_settings_when_told_to(tuicc):
    tuicc.run("uninstall", answers=["y", "y"])
    assert not tuicc.config.exists() and not tuicc.folder.exists()


@pytest.mark.parametrize("answer", ["", "n", "what"])
def test_uninstall_deletes_nothing_without_a_yes(tuicc, answer):
    code, out = tuicc.run("uninstall", answers=[answer])
    assert code == 0 and "Nothing was deleted" in out
    assert tuicc.folder.exists() and tuicc.toggle.exists() and tuicc.link.is_symlink() and tuicc.config.exists()


def test_uninstall_without_a_terminal_deletes_nothing(tuicc):
    code, out = tuicc.run("uninstall")
    assert code == 1 and "needs a terminal" in out
    assert tuicc.folder.exists() and tuicc.toggle.exists()


def test_uninstall_waits_until_tuicc_is_closed(tuicc):
    tuicc.running(True)
    code, out = tuicc.run("uninstall", answers=["y", "y"])
    assert code == 1 and "tuicc is running" in out
    assert tuicc.folder.exists() and tuicc.config.exists()


@pytest.mark.parametrize("work", ["file", "commit", "stash"])
def test_uninstall_keeps_a_folder_with_own_work(tuicc, work):
    (tuicc.folder / "main.py").write_text("my change")
    if work == "commit":
        tuicc.git(tuicc.folder, "commit", "-qam", "mine")
    if work == "stash":
        tuicc.git(tuicc.folder, "stash")

    code, out = tuicc.run("uninstall", answers=["y", ""])

    assert code == 0 and "has changes of your own" in out
    assert (tuicc.folder / "main.py").exists()
    assert not tuicc.toggle.exists()


def test_uninstall_leaves_a_foreign_command_alone(tuicc):
    tuicc.link.unlink()
    _script(tuicc.link, "echo other")
    direct = subprocess.run([str(tuicc.folder / "contrib/tuicc"), "--help"], env=tuicc.env, capture_output=True)
    assert direct.returncode == 0
    master, slave = pty.openpty()
    os.write(master, b"y\n\n")
    subprocess.run([str(tuicc.folder / "contrib/tuicc"), "uninstall"], env=tuicc.env, stdin=slave,
                   capture_output=True, timeout=30, check=True)
    os.close(master)
    os.close(slave)
    assert not tuicc.folder.exists() and tuicc.link.exists()


def test_uninstall_shows_the_lines_of_the_wm_config_and_keeps_them(tuicc):
    config = tuicc.home / ".config/sway/config"
    config.parent.mkdir()
    text = 'set $mod Mod4\nfor_window [app_id="tuicc_scratch"] floating enable\nbindsym $mod+Tab exec tuicc_toggle.py\n'
    config.write_text(text)

    out = tuicc.run("uninstall", answers=["y", ""])[1]

    assert '2:for_window [app_id="tuicc_scratch"]' in out and "3:bindsym" in out and "set $mod" not in out
    assert config.read_text() == text
