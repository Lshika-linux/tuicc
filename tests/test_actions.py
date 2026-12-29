"""Tests for actions.py — BASE_HANDLERS, dispatch_action, and
handle_pending_confirm, with a mock provider so no real WM connection
is needed.
"""

import os
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import tuicc.actions as actions_module
from tuicc.actions import (
    BASE_HANDLERS,
    ActionContext,
    spawn_detached,
    start_and_watch,
    run_menu_command,
    dispatch_action,
    handle_pending_confirm,
)


class _FakeConfig:
    """Just enough of Config to exercise handle_pending_confirm's key lookups."""
    keybinds = {"confirm_yes": ord("y"), "confirm_no": ord("n"), "confirm": 10}


_cfg = _FakeConfig()


class _FakeProvider:
    def __init__(self):
        self.focused_region = None
        self.focused_window = None
        self.closed_windows = []
        self.regions = []
        self.focused_region_id = None
        self.calls = []

    def dismiss_self(self):
        self.calls.append("dismiss_self")

    def focus_region(self, region_id):
        self.calls.append("focus_region")
        self.focused_region = region_id

    def focus_window(self, window_id):
        self.calls.append("focus_window")
        self.focused_window = window_id

    def close_window(self, window_id):
        self.closed_windows.append(window_id)

    def get_state(self):
        return SimpleNamespace(regions=self.regions, focused_region_id=self.focused_region_id)


def test_region_handler_calls_focus_region():
    provider = _FakeProvider()
    ctx = ActionContext(provider=provider, status=None)
    item = SimpleNamespace(focus_target="workspace-3")

    should_exit, pending = BASE_HANDLERS["region"](ctx, item, cfg=None)

    assert provider.focused_region == "workspace-3"
    assert provider.calls == ["dismiss_self", "focus_region"]
    assert should_exit is True
    assert pending is None


def test_window_handler_calls_focus_window():
    provider = _FakeProvider()
    ctx = ActionContext(provider=provider, status=None)
    item = SimpleNamespace(focus_target="window-42")

    should_exit, pending = BASE_HANDLERS["window"](ctx, item, cfg=None)

    assert provider.focused_window == "window-42"
    assert provider.calls == ["dismiss_self", "focus_window"]
    assert should_exit is True
    assert pending is None


def test_base_handlers_has_exactly_region_and_window():
    assert set(BASE_HANDLERS.keys()) == {"region", "window"}


# ---------- spawn_detached ----------

def _fake_popen(calls, pid=4242):
    def popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(pid=pid, wait=lambda timeout: 0)
    return popen


def test_spawn_detached_shell_true_passes_raw_string(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))

    spawn_detached("echo hi && echo bye", shell_true=True)

    cmd, kwargs = calls[0]
    assert cmd == "echo hi && echo bye"
    assert kwargs["shell"] is True


def test_spawn_detached_shell_false_splits_into_argv(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))

    spawn_detached("firefox --private-window", shell_true=False)

    cmd, kwargs = calls[0]
    assert cmd == ["firefox", "--private-window"]
    assert kwargs["shell"] is False


def test_spawn_detached_defaults_to_shell_false(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))

    spawn_detached("kitty")

    cmd, kwargs = calls[0]
    assert cmd == ["kitty"]
    assert kwargs["shell"] is False


def test_spawn_detached_returns_the_process(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", _fake_popen([], pid=1234))

    assert spawn_detached("kitty").pid == 1234


def test_spawn_detached_accepts_a_presplit_list_unchanged(monkeypatch):
    # session.py's saved cmdline is already a list (from
    # /proc/<pid>/cmdline) — must pass through as-is, not get
    # joined-then-resplit, which would mangle an arg containing a space.
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))

    spawn_detached(["kitty", "--title", "has a space"], shell_true=False)

    cmd, kwargs = calls[0]
    assert cmd == ["kitty", "--title", "has a space"]
    assert kwargs["shell"] is False


def test_spawn_detached_no_log_path_uses_devnull(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))

    spawn_detached("kitty")

    _, kwargs = calls[0]
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL


def test_spawn_detached_log_path_redirects_stdout_and_stderr(monkeypatch, tmp_path):
    # See spawn_detached's docstring and
    # CLAUDE/NOTES/known-limitations.md#restore-relaunch-crash: a saved
    # session cmdline that crashes on relaunch (missing env a wrapper
    # script would normally set up) looks identical to "never started"
    # from the outside unless its output is captured instead of DEVNULL.
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))
    log_path = tmp_path / "logs" / "restore_obsidian_123.log"

    spawn_detached("kitty", log_path=log_path)

    _, kwargs = calls[0]
    assert log_path.parent.is_dir()  # created on demand, same as SESSIONS_DIR
    assert kwargs["stdout"].name == str(log_path)
    assert kwargs["stdout"] is kwargs["stderr"]  # same fd, chronological interleave


# ---------- spawn_detached: Popen itself failing ----------
# Found live: a session-restore entry whose saved cmdline no longer
# resolved to a real executable (Electron/NixOS rewriting its own argv
# — see pending_moves.py's own _spawn_failure_message docstring) raised
# FileNotFoundError straight out of subprocess.Popen(), uncaught,
# crashing tuicc's entire main loop rather than just that one spawn.

def _raising_popen(exc):
    def popen(cmd, **kwargs):
        raise exc
    return popen


def test_spawn_detached_returns_none_when_popen_raises_oserror(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", _raising_popen(FileNotFoundError(2, "No such file or directory")))

    assert spawn_detached("/nonexistent/path/to/nothing") is None


def test_spawn_detached_writes_the_exception_into_log_path_on_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "Popen", _raising_popen(FileNotFoundError(2, "No such file or directory")))
    log_path = tmp_path / "logs" / "restore_obsidian_123.log"

    result = spawn_detached("/nonexistent/path/to/nothing", log_path=log_path)

    assert result is None
    assert "No such file or directory" in log_path.read_text()


@pytest.mark.parametrize("command", ["notify-send 'it's done'", "", []])
def test_spawn_detached_a_command_nobody_can_run_is_a_failure_with_a_reason(command, tmp_path):
    # config.toml is written by hand.
    log_path = tmp_path / "x.log"
    assert spawn_detached(command, log_path=log_path) is None
    assert log_path.read_text()


def _nothing_can_be_written(monkeypatch):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr("builtins.open", full)


@pytest.mark.parametrize("command, starts", [("true", True), ("/nonexistent/path/to/nothing", False)])
def test_spawn_detached_starts_even_without_a_place_for_its_log(monkeypatch, tmp_path, command, starts):
    _nothing_can_be_written(monkeypatch)

    process = spawn_detached(command, log_path=tmp_path / "x.log")

    assert (process is not None) == starts
    if process is not None:
        assert process.wait() == 0


def test_spawn_detached_a_reason_that_does_not_fit_on_the_disk_is_not_fatal():
    # /dev/full can be opened, and refuses what is written into it.
    assert spawn_detached("/nonexistent/path/to/nothing", log_path=Path("/dev/full")) is None


# ---------- spawn_detached: cwd ----------

def test_spawn_detached_starts_in_the_given_directory(tmp_path):
    log_path = tmp_path / "out.log"

    spawn_detached(["pwd", "-P"], log_path=log_path, cwd=str(tmp_path)).wait()

    assert log_path.read_text().strip() == os.path.realpath(tmp_path)


def test_spawn_detached_into_a_missing_directory_fails_with_a_reason(tmp_path):
    log_path = tmp_path / "out.log"

    assert spawn_detached(["pwd"], log_path=log_path, cwd=str(tmp_path / "gone")) is None
    assert "gone" in log_path.read_text()


# ---------- spawn_detached: env ----------

def test_spawn_detached_no_env_passes_none_to_popen(monkeypatch):
    # env=None to Popen means "inherit the current process's
    # environment exactly," identical to every call site before this
    # parameter existed — confirms zero behavior change by default.
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))

    spawn_detached("kitty")

    _, kwargs = calls[0]
    assert kwargs["env"] is None


def test_spawn_detached_env_is_layered_over_current_environment(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))
    monkeypatch.setattr(actions_module.os, "environ", {"PATH": "/usr/bin", "HOME": "/home/rafi"})

    spawn_detached("obsidian", env={"NODE_PATH": "/nix/store/.../node_modules"})

    _, kwargs = calls[0]
    assert kwargs["env"] == {
        "PATH": "/usr/bin",
        "HOME": "/home/rafi",
        "NODE_PATH": "/nix/store/.../node_modules",
    }


def test_spawn_detached_captured_env_cannot_override_always_live_keys(monkeypatch):
    # A session saved today and loaded after a relogin/reboot must not
    # carry yesterday's now-nonexistent WAYLAND_DISPLAY into the
    # respawned process — the live value always wins.
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))
    monkeypatch.setattr(actions_module.os, "environ", {"WAYLAND_DISPLAY": "wayland-1"})

    spawn_detached("obsidian", env={"WAYLAND_DISPLAY": "wayland-STALE", "NODE_PATH": "/x"})

    _, kwargs = calls[0]
    assert kwargs["env"]["WAYLAND_DISPLAY"] == "wayland-1"
    assert kwargs["env"]["NODE_PATH"] == "/x"


def test_spawn_detached_always_live_key_absent_from_current_env_is_dropped(monkeypatch):
    # Captured env has SWAYSOCK (saved on sway); this session is i3, no
    # SWAYSOCK in the current environment at all — must not leak the
    # stale sway value through, since there's no live one to prefer.
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))
    monkeypatch.setattr(actions_module.os, "environ", {"PATH": "/usr/bin"})

    spawn_detached("obsidian", env={"SWAYSOCK": "/run/sway-STALE.sock"})

    _, kwargs = calls[0]
    assert "SWAYSOCK" not in kwargs["env"]


# ---------- dispatch_action ----------

def test_dispatch_action_runs_the_matching_handler():
    provider = _FakeProvider()
    ctx = ActionContext(provider=provider, status=None)
    item = SimpleNamespace(target_kind="region", focus_target="workspace-3")

    should_dismiss, pending = dispatch_action(ctx, BASE_HANDLERS, item, cfg=None)

    assert provider.focused_region == "workspace-3"
    assert should_dismiss is True
    assert pending is None


def test_dispatch_action_unknown_target_kind_returns_false_none():
    ctx = ActionContext(provider=_FakeProvider(), status=None)
    item = SimpleNamespace(target_kind="nonexistent_kind")

    should_dismiss, pending = dispatch_action(ctx, BASE_HANDLERS, item, cfg=None)

    assert (should_dismiss, pending) == (False, None)


def test_dispatch_action_propagates_pending_from_handler():
    ctx = ActionContext(provider=_FakeProvider(), status=None)
    item = SimpleNamespace(target_kind="confirm_kind")
    handlers = {"confirm_kind": lambda ctx, item, cfg: (False, {"command": "rm -rf /", "shell_true": False})}

    should_dismiss, pending = dispatch_action(ctx, handlers, item, cfg=None)

    assert pending == {"command": "rm -rf /", "shell_true": False}
    assert should_dismiss is False


# ---------- start_and_watch ----------
# Real processes: when and how they end is what this is about.

def test_a_failure_raises_with_what_the_command_printed():
    with pytest.raises(RuntimeError, match="boom"):
        start_and_watch("echo boom 1>&2; exit 3", True, 5)


def test_a_failure_without_output_gives_the_exit_code():
    with pytest.raises(RuntimeError, match="code 1"):
        start_and_watch("exit 1", True, 5)


def test_a_success_neither_raises_nor_waits_any_longer():
    start = time.monotonic()
    start_and_watch("true", True, 30)
    assert time.monotonic() - start < 15


def test_a_command_that_is_still_running_is_left_alone():
    # Idle Inhibit's own "on" command is exactly this shape (sleep
    # infinity).
    start_and_watch("sleep 2", True, 0.1)


def test_the_file_for_the_output_is_not_left_behind(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    start_and_watch("true", True, 5)
    with pytest.raises(RuntimeError):
        start_and_watch("false", True, 5)
    assert list(tmp_path.iterdir()) == []


def test_a_child_somebody_else_has_reaped_is_no_failure(monkeypatch):
    # A container's own init, a subreaper misconfiguration: there's no
    # telling how it ended.
    process = subprocess.Popen(["false"])
    os.waitpid(process.pid, 0)
    monkeypatch.setattr(actions_module, "spawn_detached", lambda *a, **k: process)
    start_and_watch("false", True, 5)


def test_a_command_that_could_not_be_started_raises_with_the_reason():
    with pytest.raises(RuntimeError, match="no-such-program: No such file or directory"):
        start_and_watch("no-such-program", False, 5)


# ---------- run_menu_command ----------

def _menu_action(command, shell_true=False):
    return {"label": "Lock", "command": command, "shell_true": shell_true}


def test_a_menu_command_that_works_says_nothing():
    ctx = ActionContext(provider=None, status=None)
    assert run_menu_command(ctx, _menu_action("true")) is True
    assert ctx.toast_message is None


@pytest.mark.parametrize("command, shell_true, reason", [
    ("no-such-locker", False, "Lock failed: no-such-locker: No such file or directory"),
    ("echo 'no display' >&2; echo more >&2; exit 1", True, "Lock failed: no display"),
])
def test_a_menu_command_that_fails_says_why_in_one_line(command, shell_true, reason):
    ctx = ActionContext(provider=None, status=None)
    assert run_menu_command(ctx, _menu_action(command, shell_true)) is False
    assert (ctx.toast_message, ctx.toast_urgent) == (reason, True)


# ---------- handle_pending_confirm ----------

def test_handle_pending_confirm_yes_command_shaped_spawns_it(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))
    ctx = ActionContext(provider=_FakeProvider(), status=None)
    pending = {"command": "swaylock", "shell_true": False, "dismiss_after_confirm": True}

    should_dismiss, new_pending = handle_pending_confirm(ctx, pending, ord("y"), _cfg)

    assert calls[0][0] == ["swaylock"]
    assert (should_dismiss, new_pending) == (True, None)


def test_handle_pending_confirm_confirm_key_also_answers_yes(monkeypatch):
    # Enter (cfg.keybinds["confirm"]) is accepted as an alternate to the
    # dedicated confirm_yes key — "yes" is itself a kind of confirm, and
    # Enter already means confirm everywhere else in tuicc. confirm_no
    # gets no such alternate (see the docstring).
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))
    ctx = ActionContext(provider=_FakeProvider(), status=None)
    pending = {"command": "swaylock", "shell_true": False, "dismiss_after_confirm": True}

    should_dismiss, new_pending = handle_pending_confirm(ctx, pending, _cfg.keybinds["confirm"], _cfg)

    assert calls[0][0] == ["swaylock"]
    assert (should_dismiss, new_pending) == (True, None)


def test_handle_pending_confirm_a_command_that_fails_keeps_tuicc_open():
    ctx = ActionContext(provider=_FakeProvider(), status=None)
    pending = {**_menu_action("no-such-locker"), "dismiss_after_confirm": True}

    assert handle_pending_confirm(ctx, pending, ord("y"), _cfg) == (False, None)
    assert ctx.toast_message.startswith("Lock failed")


def test_handle_pending_confirm_yes_restore_shaped_extends_pending_layout_regions():
    # Region-shaped entries land in pending_layout_regions, NOT
    # restore_queue directly — see that field's own docstring:
    # frame_update.py is the one place that's allowed to run the real
    # append_layout IPC side effects, always the frame AFTER this exact
    # confirm_yes, never before it.
    ctx = ActionContext(provider=_FakeProvider(), status=None)
    pending = {
        "restore_entries": [{"target_region": "1", "tiled_flat": [{"app_id": "kitty"}]}],
        "dismiss_after_confirm": False,
    }

    should_dismiss, new_pending = handle_pending_confirm(ctx, pending, ord("y"), _cfg)

    assert ctx.pending_layout_regions == [{"target_region": "1", "tiled_flat": [{"app_id": "kitty"}]}]
    assert ctx.restore_queue == []
    assert (should_dismiss, new_pending) == (False, None)


def test_handle_pending_confirm_yes_restore_shaped_sets_reselect_region_id():
    # See ActionContext.reselect_region_id's docstring — the confirm-
    # needed load path (kill_regions overlap) sets it here, once the
    # restore is actually committed, mirroring the direct no-confirm
    # path in winrestore.py's handle_action.
    provider = _FakeProvider()
    provider.focused_region_id = "1"
    ctx = ActionContext(provider=provider, status=None)
    pending = {
        "restore_entries": [{"cmdline": ["kitty"]}],
        "dismiss_after_confirm": False,
    }

    handle_pending_confirm(ctx, pending, ord("y"), _cfg)

    assert ctx.reselect_region_id == "1"


def test_handle_pending_confirm_yes_restore_shaped_with_kill_regions_closes_matched_windows():
    provider = _FakeProvider()
    provider.regions = [
        SimpleNamespace(id="1", windows=[SimpleNamespace(id="w1"), SimpleNamespace(id="w2")]),
        SimpleNamespace(id="2", windows=[SimpleNamespace(id="w3")]),
    ]
    ctx = ActionContext(provider=provider, status=None)
    pending = {
        "restore_entries": [{"cmdline": ["kitty"]}],
        "kill_regions": ["1"],
        "dismiss_after_confirm": False,
    }

    handle_pending_confirm(ctx, pending, ord("y"), _cfg)

    assert provider.closed_windows == ["w1", "w2"]


def test_handle_pending_confirm_no_discards_without_running_anything(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _fake_popen(calls))
    ctx = ActionContext(provider=_FakeProvider(), status=None)
    pending = {"command": "swaylock", "shell_true": False, "dismiss_after_confirm": True}

    should_dismiss, new_pending = handle_pending_confirm(ctx, pending, ord("n"), _cfg)

    assert calls == []
    assert (should_dismiss, new_pending) == (False, None)


def test_handle_pending_confirm_other_key_leaves_dialog_open_unchanged():
    ctx = ActionContext(provider=_FakeProvider(), status=None)
    pending = {"command": "swaylock", "shell_true": False, "dismiss_after_confirm": True}

    should_dismiss, new_pending = handle_pending_confirm(ctx, pending, ord("x"), _cfg)

    assert new_pending is pending
    assert should_dismiss is False
