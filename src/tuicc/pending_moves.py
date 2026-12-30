"""Matches launched apps to the windows they open and puts each window
where it was meant to go.

A WM never says which launch a window belongs to: a process starts, and
some time later (100 ms for a terminal, ten seconds for a heavy Electron
app) a window shows up in get_state(). So every launch becomes an entry
in PendingMovesQueue, and process() looks each frame at the windows that
weren't there when it happened, decides whose each one is (_entry_for())
and places it. See CLAUDE/NOTES/design-decisions.md
#matching-windows-to-launches for what real apps do and why the rules
are what they are.

Same "pure function over an explicit value" style as resize_mode.py/
help_mode.py/launcher.py's LauncherState: a dataclass is just the state,
every function here takes one and mutates it, main.py still owns *when*
to call them.
"""

import os
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from tuicc import launch_trace
from tuicc.actions import spawn_detached
from tuicc.model import Window, WMState
from tuicc.wm_config_parser import bare_workspace_id, resolve_workspace_target

SPAWN_LOG_DIR = Path.home() / ".config" / "tuicc" / "logs"

# How long a launch may take to open its first window. As long as
# something it started is still running, it may just be slow (a cold
# start, an updater). Once all of that has exited, only an app that was
# already running, or one started through another service, can open it.
LAUNCH_TIMEOUT_SECONDS = 60.0
AFTER_EXIT_SECONDS = 20.0
# How long after its process exited a launch counts as "that app was
# already open and has just been brought up", when a window of that name
# exists and no new one came.
ALREADY_OPEN_SECONDS = 3.0
# How long a window gets to show where it comes from before its name
# alone decides. See CLAUDE/NOTES/design-decisions.md#pid-grace-seconds.
PID_GRACE_SECONDS = 6.0
# How long to watch for one more window of the same launch after each
# one: an updater's window comes first and looks just like the real one.
SETTLE_SECONDS = 6.0
# How long after a launch or a window the main loop should poll fast.
FAST_POLL_SECONDS = 8.0

# Placement modes that start a new group, and the group's layout.
NEW_GROUP_LAYOUTS = {"stack_new": "stacked", "tab_new": "tabbed"}

# Where a floating launch goes: centered, half the workspace each way.
# Every further one shifts down-right by a step, so they don't cover each
# other; 6 * 0.04 still fits in the 0.25 left on each side.
DEFAULT_FLOATING_RECT = (0.25, 0.25, 0.5, 0.5)
FLOATING_CASCADE_STEP = 0.04
FLOATING_CASCADE_STEPS = 6

# See _keep_floating_rects().
FLOATING_WATCH_SECONDS = 3.0
FLOATING_CORRECTIONS = 3
# A little is fine: a terminal may round its size down to whole lines.
FLOATING_TOLERANCE = 0.03


@dataclass
class PendingMovesQueue:
    """entries are dicts, built by _new_entry() plus whatever
    queue_launcher_spawn() and launch_slot() add. claimed_ids are the
    windows already given to an entry, cleared once the queue is empty.

    focus_taken_by is the window that took the focus away from tuicc, as
    long as the focus stays on it, and seen_ids the windows of the last
    frame: see _note_focus_loss().
    """
    entries: list = field(default_factory=list)
    claimed_ids: set = field(default_factory=set)
    resolved_pids: dict = field(default_factory=dict)
    floating_index: int = 0
    focus_taken_by: str | None = None
    seen_ids: set = field(default_factory=set)


def _new_entry(
    target_region: str, known_ids: set, process, app_id: str, window_names, now: float, log_path: Path | None,
) -> dict:
    return {
        "target_region": target_region,
        "known_ids": known_ids,
        "process": process,  # held on to for its exit code, see spawn_detached()
        "pid": process.pid,
        "app_id": app_id,
        "window_names": {name.lower() for name in window_names},
        "started_at": now,
        # Read while the process is still our own child, so it's there
        # even if it has exited already.
        "start_ticks": launch_trace.start_ticks(process.pid),
        "log_path": log_path,
        "last_matched_at": None,   # when it was last given a window
        "windows": [],             # ids of those that are still open
        "matched_by_name": False,  # that window had no trace of this launch
    }


def queue_launcher_spawn(
    queue: PendingMovesQueue, target_region, known_ids: set, process, app_id_hint: str, now: float,
    log_path: Path | None = None, name: str | None = None, window_names=(),
    mode: str = "tiled", container_id: str | None = None,
) -> None:
    """Appends one entry for a launcher-confirmed spawn. name is what
    messages call the app, window_names what its windows may be called
    besides app_id_hint. mode is the placement picker's choice; for an
    existing group ("S1") container_id says which one.
    """
    entry = _new_entry(target_region, known_ids, process, app_id_hint, [app_id_hint, *window_names], now, log_path)
    entry["name"] = name
    entry["mode"] = mode
    entry["container_id"] = container_id
    if mode == "floating":
        entry["floating_index"] = queue.floating_index
        entry["floating_watch"] = {}
        queue.floating_index += 1
    queue.entries.append(entry)


def launch_slot(
    queue: PendingMovesQueue, provider, slot, app, window_names, directory: str | None, known_ids: set, now: float,
) -> str | None:
    """Starts app, an entry of launcher.get_apps(), for one window of a
    saved layout (winrestore.Slot) and queues that window. directory is
    where the app itself wants to be started. Returns what went wrong,
    None if nothing did.
    """
    name, command, app_id_hint = app
    argv = shlex.split(command)
    if slot.open is not None:
        argv.append(os.path.expanduser(slot.open))
    log_path = SPAWN_LOG_DIR / f"winrestore_{app_id_hint}_{time.time_ns() // 1_000_000}.log"
    process = spawn_detached(argv, log_path=log_path, env={launch_trace.LAUNCH_ENV: log_path.name}, cwd=slot.directory or directory)
    if process is None:
        return f"{name} could not be started — see {log_path.name}"
    # Before the window can map and take the focus, see its docstring.
    provider.no_focus_next_window(process.pid)
    slot.names = {n.lower() for n in (app_id_hint, slot.app_id, *window_names)}
    queue_launcher_spawn(
        queue, slot.target_region, known_ids, process, app_id_hint, now, log_path,
        name=name, window_names=slot.names, mode="tiled" if slot.rect is None else "floating",
    )
    queue.entries[-1].update(slot=slot, rect=slot.rect)
    return None


def needs_fast_polling(queue: PendingMovesQueue, now: float) -> bool:
    """Whether a window may show up, or need correcting, any moment. A
    launch that takes longer than FAST_POLL_SECONDS is noticed at the
    main loop's idle pace.
    """
    return any(now - max(e["started_at"], e["last_matched_at"] or 0.0) <= FAST_POLL_SECONDS for e in queue.entries)


def _has_had_window(entry: dict) -> bool:
    return entry["last_matched_at"] is not None


def _forget_closed(queue: PendingMovesQueue, windows: list[Window]) -> None:
    """Drops the ids of windows that are gone. i3 gives them to new
    windows again, mostly to the very next one, which would then pass for
    an old one."""
    still_open = {w.id for w in windows}
    queue.claimed_ids &= still_open
    queue.resolved_pids = {window_id: pid for window_id, pid in queue.resolved_pids.items() if window_id in still_open}
    for entry in queue.entries:
        entry["known_ids"] = entry["known_ids"] & still_open
        entry["windows"] = [window_id for window_id in entry["windows"] if window_id in still_open]
        for window_id in entry.get("floating_watch", {}).keys() - still_open:
            del entry["floating_watch"][window_id]


# ---------- whose window is it ----------

def _enrich_pids(queue: PendingMovesQueue, provider, windows: list[Window]) -> None:
    """Fills in .pid (in place) for windows get_state() left at None, via
    provider.resolve_pid(). Only for windows some entry could still get,
    and only until it succeeds once: on i3 every call is a lookup over
    X11. See CLAUDE/NOTES/known-limitations.md#pid-enrichment-scope.
    """
    for window in windows:
        if window.pid is not None or window.id in queue.claimed_ids:
            continue
        if all(window.id in entry["known_ids"] for entry in queue.entries):
            continue
        if window.id not in queue.resolved_pids:
            pid = provider.resolve_pid(window.id)
            if pid is None:
                continue
            queue.resolved_pids[window.id] = pid
        window.pid = queue.resolved_pids[window.id]


def _track_exit(entry: dict, now: float) -> None:
    """Records when entry's process has exited and nothing it started is
    left running either (over_since). The second one means walking /proc,
    so it's asked about once a second and only after the first.
    """
    if "over_since" in entry or entry["process"].poll() is None:
        return
    if now - entry.get("run_checked_at", float("-inf")) < 1.0:
        return
    entry["run_checked_at"] = now
    if not launch_trace.launch_is_running(entry["pid"], entry["log_path"]):
        entry["over_since"] = now


def _has_exited(entry: dict) -> bool:
    """Whether the launched process itself is gone."""
    return entry["process"].returncode is not None


def _has_name(entry: dict, window: Window) -> bool:
    """Whether window carries a name entry's app is expected under.
    Case-insensitive: a .desktop file's StartupWMClass= and the window's
    app_id often differ just in that (VS Code: "Code" and "code").
    """
    return window.app_id.lower() in entry["window_names"]


def _comes_from(entry: dict, window: Window) -> bool:
    if window.pid is None:
        return False
    return launch_trace.comes_from_launch(window.pid, entry["pid"], entry["log_path"])


def _was_running_before(entry: dict, window: Window) -> bool:
    """Whether window belongs to a process older than entry's launch:
    a copy of the app that was already running."""
    if window.pid is None or entry["start_ticks"] is None:
        return False
    started = launch_trace.start_ticks(window.pid)
    return started is not None and started < entry["start_ticks"]


def _name_is_enough(entry: dict, window: Window, now: float) -> bool:
    """Whether a window with the right name but no trace of entry's launch
    can be its window. Not while the launched process is still running
    and may yet open its own, unless the window comes from a copy that
    was there before. After PID_GRACE_SECONDS it is enough either way:
    some apps cut every trace, and i3 may not know the window's pid.
    """
    return (
        _has_exited(entry)
        or _was_running_before(entry, window)
        or now - entry["started_at"] > PID_GRACE_SECONDS
    )


def _entry_for(entries: list[dict], window: Window, all_windows: list[Window], now: float) -> dict | None:
    """The entry a not yet claimed window belongs to, None if there is
    none or it can't be told yet (asked again next frame).
    """
    candidates = [e for e in entries if window.id not in e["known_ids"]]
    waiting = [e for e in candidates if not _has_had_window(e)]

    # 1. The window's process says which launch it comes from.
    owner = next((e for e in candidates if _comes_from(e, window)), None)
    if owner is not None:
        if not _has_had_window(owner) or window.floating:
            return owner
        # Its second window. Either it simply has two, or the app was
        # launched again and passed that on to the first copy.
        again = next((e for e in waiting if _has_name(e, window) or e["app_id"] == owner["app_id"]), None)
        if again is None:
            return owner
        if _has_exited(again):
            return again
        owner["last_matched_at"] = now  # undecided, so don't let the owner go
        return None

    # 2. Its name does.
    for entry in waiting:
        if _has_name(entry, window) and _name_is_enough(entry, window, now):
            return entry
    # An app without traces that opens several windows at once (VS Code
    # bringing back the last session).
    for entry in candidates:
        if entry["matched_by_name"] and _has_name(entry, window) and not _was_running_before(entry, window):
            return entry

    # 3. Neither. A copy that was already running opened it, and its
    # windows are called something the .desktop file doesn't say. Only
    # right after the launch ended, and only if no open window has the
    # expected name, or any other new window could end up here.
    for entry in waiting:
        if (entry["process"].returncode == 0
                and now - entry.get("over_since", now) <= SETTLE_SECONDS
                and not any(_has_name(entry, w) for w in all_windows)
                and _was_running_before(entry, window)):
            return entry
    return None


# ---------- putting it there ----------

def cascade_floating_rect(index: int) -> tuple[float, float, float, float]:
    """DEFAULT_FLOATING_RECT moved down-right by index steps, starting
    over after FLOATING_CASCADE_STEPS."""
    x, y, w, h = DEFAULT_FLOATING_RECT
    offset = (index % FLOATING_CASCADE_STEPS) * FLOATING_CASCADE_STEP
    return (x + offset, y + offset, w, h)


def _place(entry: dict, window: Window, provider, region: str, now: float) -> None:
    """Puts one matched window where entry wants it."""
    mode = entry["mode"]
    saved_rect = entry.get("rect") if not entry["windows"] else None
    if window.floating and saved_rect is None and (_has_had_window(entry) or mode in ("tiled", "floating")):
        # A dialog, or an app the WM's own rules float: keeps its size.
        provider.move_window_to_region(window.id, region)
    elif mode == "floating":
        rect = saved_rect or cascade_floating_rect(entry["floating_index"] + len(entry["windows"]))
        provider.set_floating_geometry(window.id, region, rect)
        entry["floating_watch"][window.id] = {"region": region, "rect": rect, "until": now + FLOATING_WATCH_SECONDS, "corrections": 0}
    elif entry["container_id"] is None or not provider.move_window_to_group(window.id, entry["container_id"]):
        # A new group is where the launch's next windows go too. A group
        # that has closed meanwhile leaves the window a tile of its own.
        entry["container_id"] = provider.place_tiled(window.id, region, NEW_GROUP_LAYOUTS.get(mode))


def _keep_floating_rects(entry: dict, windows: list[Window], provider, now: float) -> None:
    """Corrects a just-floated window that isn't where it was put. An app
    may still answer with the size it had as a tile, and the WM then goes
    by that. One that keeps coming back with a size of its own (a dialog
    that can't be resized) gets to keep it, centered on the same spot.
    """
    watch = entry.get("floating_watch")
    if not watch:
        return
    for window in windows:
        wanted = watch.get(window.id)
        if wanted is None:
            continue
        if now > wanted["until"]:
            del watch[window.id]
        elif any(abs(a - b) > FLOATING_TOLERANCE for a, b in zip(window.rect, wanted["rect"])):
            rect = wanted["rect"]
            if wanted["corrections"] == FLOATING_CORRECTIONS:
                x, y, w, h = rect
                own_w, own_h = window.rect[2:]
                rect = (x + (w - own_w) / 2, y + (h - own_h) / 2, own_w, own_h)
                del watch[window.id]
            wanted["corrections"] += 1
            provider.set_floating_geometry(window.id, wanted["region"], rect)


def _note_focus_loss(queue: PendingMovesQueue, windows: list[Window], had_focus: bool, covers_all: bool) -> None:
    """Remembers which window took the focus from tuicc: that shows only
    now, but the window may be matched frames later. It has to be one
    that wasn't there a frame ago. The focus going to any other window
    means the user went there, or hid tuicc and the WM gave the focus to
    what was underneath.

    covers_all: tuicc is fullscreen and still on the focused workspace.
    Nobody can have picked a window underneath it, so one that has the
    focus now has asked for it. i3 lets it have that.
    """
    focused = next((w.id for w in windows if w.focused), None)
    if had_focus and (covers_all or focused not in queue.seen_ids):
        queue.focus_taken_by = focused
    elif focused != queue.focus_taken_by:
        queue.focus_taken_by = None
    queue.seen_ids = {w.id for w in windows}


def _settle_focus(
    queue: PendingMovesQueue, provider, placed: list[tuple[str, str]], unclear: list[str], focused_region_id: str | None,
    has_focus: bool, fullscreen_only: bool,
) -> bool:
    """Leaves the focus where it belongs and returns whether tuicc had to
    take it back. placed are the windows placed this frame, unclear the
    ones that may turn out to be what some launch is waiting for.

    tuicc keeps the focus, or takes it back from a window that has just
    taken it. What was placed right under it is what the user goes on
    with once tuicc is hidden. If the user is somewhere else (tuicc
    hidden, another workspace), the focus isn't tuicc's to take. A window
    that opens right in front of them gets it then, which is what the WM
    would have done without no_focus_next_window().
    """
    landed_here = [window_id for window_id, region in placed if bare_workspace_id(region) == focused_region_id]
    taken = queue.focus_taken_by in [*queue.claimed_ids, *unclear]
    if taken:
        queue.focus_taken_by = None
    if taken or (placed and has_focus):
        provider.focus_self(fullscreen=fullscreen_only, next_window=landed_here[-1] if landed_here else None)
        return taken
    if landed_here:
        provider.focus_window(landed_here[-1])
    return False


# ---------- giving up ----------

def _label(entry: dict) -> str:
    return entry.get("name") or entry["app_id"]


def _exit_message(entry: dict) -> str:
    """One line, safe for draw_status_line's single-line/term_width-
    clipped toast — full captured output (if any) stays in the on-disk
    log file, referenced by name only, never embedded here.
    """
    message = f"{_label(entry)} exited (code {entry['process'].returncode})"
    if entry["log_path"] is not None:
        message += f" — see {entry['log_path'].name}"
    return message


def _still_pending(entry: dict, state: WMState, now: float, result: "PendingMovesResult") -> bool:
    """Whether to go on waiting for entry's window, or for one more. Adds
    the reason to result when it gives up on one that never came."""
    slot = entry.get("slot")

    def give_up(message: str) -> None:
        if slot is not None:
            result.slot_failures.append((slot, message))
        else:
            result.failure_messages.append(message)

    over_since = entry.get("over_since")

    if _has_had_window(entry):
        if now - entry["last_matched_at"] <= SETTLE_SECONDS:
            return True
        # Everything it opened has closed again but it's still running:
        # an updater or a splash screen, the real window is yet to come.
        return (
            over_since is None and not entry["windows"]
            and now - entry["started_at"] <= LAUNCH_TIMEOUT_SECONDS
        )

    if over_since is None:
        waited_enough = now - entry["started_at"] > LAUNCH_TIMEOUT_SECONDS
    else:
        failed = entry["process"].returncode != 0
        # Some apps exit with an error when all they did was point to
        # the copy that is already running (Spotify).
        if (failed or now - over_since > ALREADY_OPEN_SECONDS) and any(_has_name(entry, w) for w in state.all_windows()):
            if slot is not None:
                result.slot_failures.append((slot, None))
                return False
            region = next((r.name for r in state.regions if any(_has_name(entry, w) for w in r.windows)), None)
            result.already_open.append((_label(entry), region))
            return False
        if failed:
            give_up(_exit_message(entry))
            return False
        waited_enough = now - over_since > AFTER_EXIT_SECONDS

    if waited_enough:
        give_up(f"{_label(entry)} never opened a window (timed out)")
    return not waited_enough


@dataclass
class PendingMovesResult:
    """What process() did this frame — see CLAUDE/NOTES/design-decisions.md
    #pending-moves-process-contract. restored_regions has one item per
    window of a restored layout. failure_messages are ready-made one-line
    toasts.
    already_open has (app, workspace name) for a launch that only brought
    up a window the app already had, so no new one is coming; None for a
    name if that window is parked.

    What concerns a saved layout goes to winrestore.note_result() instead:
    slot_windows and slot_extras have (slot, window id) for the first and
    any further window of its launch, slot_failures (slot, message), None
    for a message meaning already_open.
    """
    reclaimed_focus: bool = False
    restored_regions: list = field(default_factory=list)
    failure_messages: list = field(default_factory=list)
    already_open: list = field(default_factory=list)
    slot_windows: list = field(default_factory=list)
    slot_extras: list = field(default_factory=list)
    slot_failures: list = field(default_factory=list)


def process(
    queue: PendingMovesQueue, provider, state: WMState, now: float, has_focus: bool, had_focus: bool,
    fullscreen_only: bool = False, wm_config=None,
) -> PendingMovesResult:
    """One frame's worth of work on the queue: gives every new window to
    the launch it belongs to, places it, settles the focus and drops the
    entries that are done. An entry isn't done with its first window, see
    SETTLE_SECONDS.

    has_focus/had_focus: whether tuicc's own window has the focus now and
    had it a frame ago. wm_config turns the bare workspace number an
    entry carries into the workspace's configured name, so that a
    workspace nobody is on yet gets created under it ("8:VIII", not "8").
    """
    result = PendingMovesResult()
    names = wm_config.workspace_names if wm_config is not None else None
    windows = state.all_windows()
    parked = {w.id for w in state.parked}
    _forget_closed(queue, windows)
    _enrich_pids(queue, provider, windows)
    under_tuicc = {w.id for region in state.regions if region.id == state.self_region_id for w in region.windows}
    covers_all = fullscreen_only and state.self_region_id == state.focused_region_id
    _note_focus_loss(queue, windows, had_focus, covers_all)
    for entry in queue.entries:
        _track_exit(entry, now)
        _keep_floating_rects(entry, [w for w in windows if w.id not in parked], provider, now)

    placed, unclear = [], []
    for window in windows:
        if window.id in queue.claimed_ids:
            continue
        entry = _entry_for(queue.entries, window, windows, now)
        if entry is None:
            if any(not _has_had_window(e) and window.id not in e["known_ids"] for e in queue.entries):
                unclear.append(window.id)
            continue
        if window.id not in parked:  # that's a rule of the WM's, it stays there
            region = resolve_workspace_target(entry["target_region"], names)
            if has_focus and window.id in under_tuicc and bare_workspace_id(region) != state.self_region_id:
                # What the user goes on with over there. Once it's there,
                # this would take switching to that workspace and back.
                provider.focus_in_passing(window.id, fullscreen=fullscreen_only)
            _place(entry, window, provider, region, now)
            placed.append((window.id, region))
            if "slot" in entry:
                result.restored_regions.append(region)
        if "slot" in entry and not (window.floating and _has_had_window(entry)):
            (result.slot_extras if _has_had_window(entry) else result.slot_windows).append((entry["slot"], window.id))
        entry["matched_by_name"] = not _comes_from(entry, window)
        queue.claimed_ids.add(window.id)
        entry["windows"].append(window.id)
        entry["last_matched_at"] = now

    result.reclaimed_focus = _settle_focus(queue, provider, placed, unclear, state.focused_region_id, has_focus, fullscreen_only)

    queue.entries = [e for e in queue.entries if _still_pending(e, state, now, result)]
    if not queue.entries:
        queue.claimed_ids.clear()
        queue.resolved_pids.clear()
    return result
