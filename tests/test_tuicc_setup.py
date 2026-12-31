"""Tests for contrib/setup.sh, that is `tuicc setup`, and for the tuicc command
in a package.

The environment variables answer the questions. There is no terminal, so a
question without such a variable gets its default answer.
"""

import ast
import os
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RULE = 'for_window [app_id="tuicc_scratch"] fullscreen enable'


class Setup:
    """`packaged` puts tuicc where a package does, with the command in `bin`.
    Otherwise it is the folder that install.sh makes."""

    def __init__(self, tmp_path, packaged):
        self.home = tmp_path / "home"
        self.bin = tmp_path / "usr/bin"
        self.folder = tmp_path / "usr/share/tuicc" if packaged else self.home / ".local/share/tuicc"
        self.toggle = self.home / ".local/bin/tuicc_toggle.py"
        self.config = self.home / ".config/tuicc/config.toml"
        self.reloads = tmp_path / "reloads"
        self.bin.mkdir(parents=True)
        self.folder.mkdir(parents=True)
        shutil.copytree(REPO / "contrib", self.folder / "contrib")
        (self.folder / "src/tuicc/defaults").mkdir(parents=True)
        shutil.copy(REPO / "src/tuicc/defaults/config.toml", self.folder / "src/tuicc/defaults")
        (self.folder / "src/tuicc/defaults/config.toml").chmod(0o444)
        self.command = self.bin / "tuicc"
        self.command.symlink_to(self.folder / "contrib/tuicc")
        if not packaged:
            self.script(self.folder / ".venv/bin/python", "exit 0")
            (self.folder / ".git").mkdir()
        self.script(self.bin / "systemctl", "exit 1")
        for name in ("swaymsg", "i3-msg"):
            self.script(self.bin / name, f'echo "{name} $@" >> {self.reloads}')

    def script(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{text}\n")
        path.chmod(0o755)

    def wm_config(self, wm="sway", text="set $mod Mod4\n"):
        path = self.home / f".config/{wm}/config"
        path.parent.mkdir(parents=True)
        path.write_text(text)
        return path

    def run(self, *args, command=None, path=None, **env):
        """Returns (exit code, all output)."""
        answers = {"TUICC_WM": "sway", "TUICC_TERMINAL": "foot", "SWAYSOCK": "/x"} if args == ("setup",) else {}
        done = subprocess.run(
            [str(command or self.command), *args], text=True, timeout=30, start_new_session=True,
            env={"HOME": str(self.home), "PATH": path or f"{self.bin}:{os.environ['PATH']}", **answers, **env},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        return done.returncode, done.stdout

    def launch_cmd(self):
        line = next(x for x in self.toggle.read_text().splitlines() if x.startswith("LAUNCH_CMD = "))
        return ast.literal_eval(line.removeprefix("LAUNCH_CMD = "))


@pytest.fixture
def package(tmp_path):
    return Setup(tmp_path, packaged=True)


@pytest.fixture
def checkout(tmp_path):
    return Setup(tmp_path, packaged=False)


def test_a_checkout_starts_the_python_of_its_venv(checkout):
    wm_config = checkout.wm_config()

    code, out = checkout.run("setup", TUICC_WRITE_CONFIG="y")

    assert code == 0, out
    main = f"{checkout.folder}/main.py"
    assert checkout.launch_cmd() == ["foot", "--app-id=tuicc_scratch", f"{checkout.folder}/.venv/bin/python", main]
    assert f'TUICC_MAIN = "{main}"' in checkout.toggle.read_text()
    assert f"bindsym $mod+Tab exec {checkout.toggle}\n" in wm_config.read_text()


def test_a_package_uses_the_command_on_path_not_the_folder(package):
    """The folder of a package can have a different path after an update."""
    wm_config = package.wm_config()

    code, out = package.run("setup", TUICC_WRITE_CONFIG="y")

    assert code == 0, out
    assert package.launch_cmd() == ["foot", "--app-id=tuicc_scratch", str(package.command), "run"]
    assert f"bindsym $mod+Tab exec {package.command}\n" in wm_config.read_text()
    assert str(package.folder) not in package.toggle.read_text() + wm_config.read_text()
    assert "swaymsg reload" in package.reloads.read_text()


def test_the_installed_toggle_script_is_correct_python(package):
    package.run("setup")
    compile(package.toggle.read_text(), "toggle", "exec")
    assert os.access(package.toggle, os.X_OK)


def test_a_package_that_is_not_on_path_is_refused_and_writes_nothing(package):
    code, out = package.run("setup", path=os.environ["PATH"])
    assert code == 1 and "only a temporary copy" in out
    assert not package.home.exists()


def test_a_checkout_without_a_venv_is_refused(checkout):
    shutil.rmtree(checkout.folder / ".venv")
    code, out = checkout.run("setup")
    assert code == 1 and "no .venv folder" in out


def test_config_toml_has_the_answers_and_can_be_written(package):
    package.run("setup", TUICC_WIFI_BACKEND="networkmanager", TUICC_FULLSCREEN="n")

    config = tomllib.loads(package.config.read_text())
    assert config["wm"]["provider"] == "sway" and config["wm"]["self_app_id"] == "tuicc_scratch"
    assert config["wm"]["fullscreen_only"] is False
    assert config["network"]["wifi_backend"] == "networkmanager"
    assert package.config.stat().st_mode & stat.S_IWUSR


def test_i3_gets_its_own_rules_and_commands(package):
    wm_config = package.wm_config("i3")

    package.run("setup", TUICC_WM="i3", I3SOCK="/x", TUICC_WRITE_CONFIG="y")

    text = package.config.read_text()
    assert 'command = "i3lock"' in text and 'command = "swaymsg exit"' not in text
    assert 'for_window [class="tuicc_scratch"] floating enable' in wm_config.read_text()
    assert "exec --no-startup-id" in wm_config.read_text() and "app_id" not in wm_config.read_text()


def test_an_existing_config_toml_stays(package):
    package.config.parent.mkdir(parents=True)
    package.config.write_text("mine")
    assert "leaving it untouched" in package.run("setup")[1]
    assert package.config.read_text() == "mine"


def test_a_config_toml_that_is_still_the_default_gets_the_answers(package):
    """`tuicc run` before `tuicc setup` makes such a file."""
    package.config.parent.mkdir(parents=True)
    shutil.copyfile(package.folder / "src/tuicc/defaults/config.toml", package.config)
    package.run("setup", TUICC_WM="i3")
    assert tomllib.loads(package.config.read_text())["wm"]["provider"] == "i3"


def test_the_wm_config_stays_without_a_yes(package):
    wm_config = package.wm_config()
    out = package.run("setup")[1]
    assert "Not written" in out and RULE in out
    assert wm_config.read_text() == "set $mod Mod4\n" and not package.reloads.exists()


def test_a_second_setup_does_not_add_the_lines_again(package):
    wm_config = package.wm_config()
    package.run("setup", TUICC_WRITE_CONFIG="y")
    before = wm_config.read_text()
    assert "not appending again" in package.run("setup", TUICC_WRITE_CONFIG="y")[1]
    assert wm_config.read_text() == before


def test_a_missing_wm_config_is_not_made(package):
    """The WM would read the new file in place of its default config, and the
    user would lose all keys."""
    code, out = package.run("setup", TUICC_WRITE_CONFIG="y")
    assert code == 0 and "doesn't exist, so nothing was written" in out and RULE in out
    assert not (package.home / ".config/sway").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write to each file")
def test_a_read_only_wm_config_only_shows_the_lines(package):
    wm_config = package.wm_config()
    wm_config.chmod(0o444)
    code, out = package.run("setup", TUICC_WRITE_CONFIG="y")
    assert code == 0 and "is read-only, so nothing was written" in out and RULE in out


def test_an_unknown_terminal_leaves_an_example_and_says_so(package):
    code, out = package.run("setup", TUICC_TERMINAL="myterm")
    assert code == 0 and "edit it by hand" in out
    assert package.launch_cmd() == ["kitty", "--app-id", "tuicc_scratch", "-e", str(package.command), "run"]


@pytest.mark.parametrize("variable", ["TUICC_WM", "TUICC_WIFI_BACKEND"])
def test_a_wrong_answer_is_an_error(package, variable):
    code, out = package.run("setup", **{variable: "x"})
    assert code == 1 and "got 'x'" in out


def test_a_package_is_not_updated_by_tuicc(package):
    code, out = package.run("update")
    assert code == 1 and "installed as a package" in out


def test_uninstall_of_a_package_deletes_nothing_and_shows_what_stays(package):
    package.wm_config()
    package.run("setup", TUICC_WRITE_CONFIG="y")

    code, out = package.run("uninstall")

    assert code == 0 and "installed as a package" in out
    assert str(package.toggle) in out and RULE in out
    assert package.toggle.exists() and package.config.exists() and package.folder.exists()
