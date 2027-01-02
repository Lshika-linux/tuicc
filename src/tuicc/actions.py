"""Actions that do not belong to one module: focus a workspace or a window.
Modules register their own actions, see render.ACTION_HANDLERS.

A handler is (ctx, item, cfg) -> (should_dismiss, pending). ctx is an
ActionContext. If should_dismiss is True, tuicc hides after the action, see
CLAUDE/NOTES/design-decisions.md#dismiss-vs-quit. If pending is not None, it
is a question that the user must answer first. It is a dict, because each
module puts different keys in it.
"""

import contextlib
import os
import shlex
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from tuicc.winrestore import RestoreState

# The time that tuicc waits after a menu command before it hides. A missing
# program or an incorrect option fails in some milliseconds. A command that
# still runs after this time started correctly.
MENU_COMMAND_WATCH_SECONDS = 0.2

# Variables of the current WM session. They always come from the current
# environment, never from a saved one. A saved WAYLAND_DISPLAY can point to
# a socket that no longer exists.
_ALWAYS_LIVE_ENV_KEYS = frozenset({
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "I3SOCK",
    "SWAYSOCK",
    "XAUTHORITY",
})


@dataclass
class ActionContext:
    provider: object
    # The StatusWorker for all domains, see RenderContext.status.
    status: object
    # The saved layout being loaded, if any. A handler only calls its
    # begin(), frame_update.py drives it from there.
    restore: RestoreState = field(default_factory=RestoreState)
    # A handler sets this to select a workspace in the sidebar after the
    # action. main.py reads it one time and clears it.
    reselect_region_id: str | None = None
    # A handler sets this to select the item with this id after the action.
    # main.py reads it one time and clears it. See
    # CLAUDE/NOTES/design-decisions.md#reselect-item-id-vs-region-search.
    reselect_item_id: str | None = None
    # A handler sets this to show a message after the action. main.py reads
    # it one time and clears it. If toast_urgent is True, the message is in
    # the urgent color.
    toast_message: str | None = None
    toast_urgent: bool = False


def spawn_detached(cmd, shell_true=False, log_path=None, env=None, cwd=None):
    """Start a command that continues when tuicc stops.

    Return its Popen, or None if it cannot start (no such program, no
    permission, incorrect quotes, or cwd does not exist). The pid is that of
    the command only if shell_true is False.

    The output goes to log_path, or is not kept. If the command cannot
    start, the reason is written there. env is added to the current
    environment, except _ALWAYS_LIVE_ENV_KEYS, see
    CLAUDE/NOTES/design-decisions.md#spawn-detached-env-layering.

    If you need the exit code, keep the Popen. Without a reference to it,
    Python removes the ended process and the code is lost.
    """
    popen_env = None
    if env is not None:
        popen_env = {**os.environ, **env}
        for key in _ALWAYS_LIVE_ENV_KEYS:
            if key in os.environ:
                popen_env[key] = os.environ[key]
            else:
                popen_env.pop(key, None)

    stdout = stderr = subprocess.DEVNULL
    if log_path is not None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            stdout = stderr = open(log_path, "wb")
        except OSError:
            log_path = None  # the app matters more than what it prints

    try:
        if isinstance(cmd, str) and not shell_true:
            cmd = shlex.split(cmd)
        if not cmd:
            raise ValueError("the command is empty")
        process = subprocess.Popen(
            cmd, shell=shell_true,
            stdout=stdout,
            stderr=stderr,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env=popen_env,
            cwd=cwd,
        )
    except (OSError, ValueError) as e:
        if log_path is not None:
            # "swaylock: No such file or directory", like a shell says it
            reason = f"{e.filename}: {e.strerror}" if isinstance(e, OSError) and e.filename else str(e)
            with contextlib.suppress(OSError):  # a full disk
                stdout.write(reason.encode(errors="replace"))
                stdout.close()
        return None
    if log_path is not None:
        stdout.close()
    return process


def start_and_watch(command, shell_true: bool, seconds: float) -> None:
    """Start a command and watch it for some seconds.

    If it cannot start or fails in this time, raise a RuntimeError with its
    output. If it still runs, do nothing, because some commands must
    continue. The output goes to a deleted file. A pipe would become full
    and stop the command.
    """
    with tempfile.NamedTemporaryFile(delete=False) as output_file:
        output_path = Path(output_file.name)
    try:
        process = spawn_detached(command, shell_true, log_path=output_path)
        if process is None:
            returncode = None
        else:
            try:
                returncode = process.wait(seconds)
            except subprocess.TimeoutExpired:
                return
        if returncode != 0:
            output = output_path.read_text(errors="replace").strip()
            reason = "could not be started" if returncode is None else f"exited with code {returncode}"
            raise RuntimeError(output or f"{command!r} {reason}")
    finally:
        output_path.unlink(missing_ok=True)


def run_menu_command(ctx, action) -> bool:
    """Run the command of a menu entry. If it fails, show a message and return
    False. tuicc must then stay visible, or the user thinks that the command
    worked.
    """
    try:
        start_and_watch(action["command"], action["shell_true"], MENU_COMMAND_WATCH_SECONDS)
    except RuntimeError as e:
        ctx.toast_message = f"{action['label']} failed: {str(e).splitlines()[0]}"
        ctx.toast_urgent = True
        return False
    return True


def _handle_region(ctx, item, cfg):
    # Hide tuicc before the change of workspace, see
    # CLAUDE/NOTES/wm-quirks.md#workspace-switch-fullscreen-invisible.
    # main.py calls dismiss_self() again after this, which does nothing.
    ctx.provider.dismiss_self()
    ctx.provider.focus_region(item.focus_target)
    return True, None


def _handle_window(ctx, item, cfg):
    ctx.provider.dismiss_self()
    ctx.provider.focus_window(item.focus_target)
    return True, None


BASE_HANDLERS = {
    "region": _handle_region,
    "window": _handle_window,
}


def dispatch_action(ctx, handlers, item, cfg):
    """Run the handler for the target_kind of the item. If there is none,
    return (False, None).
    """
    handler = handlers.get(item.target_kind)
    if handler is None:
        return False, None
    return handler(ctx, item, cfg)


def handle_pending_confirm(ctx, pending, key, cfg):
    """Process one key of a yes/no question.

    - confirm_yes or Enter: run the action. Return (dismiss_after_confirm,
      None), or (False, None) if the command failed.
    - confirm_no or Esc: return (False, None).
    - other keys: the question stays open.

    If `pending` has "restore_entries", the action is to load a saved
    layout. If not, it is a command.
    """
    if key == cfg.keybinds["confirm_yes"] or key == cfg.keybinds["confirm"]:
        if "restore_entries" in pending:
            closing = {}
            if "kill_regions" in pending:
                kill_regions = set(pending["kill_regions"])
                for region in ctx.provider.get_state().regions:
                    if region.id in kill_regions:
                        for window in region.windows:
                            closing[window.id] = window.pid or ctx.provider.resolve_pid(window.id)
                            ctx.provider.close_window(window.id)
            ctx.restore.begin(pending["restore_entries"], closing)
            ctx.reselect_region_id = ctx.provider.get_state().focused_region_id
        elif not run_menu_command(ctx, pending):
            return False, None
        return pending["dismiss_after_confirm"], None
    if key == cfg.keybinds["confirm_no"] or key == 27:  # Escape
        return False, None
    return False, pending
