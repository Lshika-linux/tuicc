"""Saved window layouts: which app is on which workspace, tiled how or
floating where, and bringing that back.

    WMState -> capture_session() -> save_session() -> TOML file
    TOML file -> load_session() -> RestoreState.begin() -> advance()

A restore is a number of ordinary launches: pending_moves.py starts every
app, recognizes its window and puts it on its workspace, just like for
the launcher. Once a workspace has all of its windows,
Provider.arrange_tiled() makes the saved arrangement out of them. See
CLAUDE/NOTES/design-decisions.md#session-restore-replay.

What comes back is the app, not what it had open. Two exceptions, both
in the file: the folder a terminal was in ("directory", saved by itself)
and whatever the user wrote down for a window as "open", which its app
gets like a file clicked in a file manager. tuicc doesn't record what a
process was started with, see #winrestore-app-id-capture.

Floating geometry is normalized (0..1, like Window.rect), so a layout
still makes sense on another screen.
"""

import os
import tomllib
import tomli_w
from dataclasses import dataclass, field
from pathlib import Path

from tuicc.model import WMState, Region, Window
from tuicc.terminal import shell_directory
from tuicc.wm_config_parser import bare_workspace_id, resolve_workspace_target

WINRESTORE_DIR = Path.home() / ".config" / "tuicc" / "winrestore"

LAYOUTS = ("splith", "splitv", "stacked", "tabbed")


# ---------- saving ----------

def _directories(state: WMState, provider) -> dict[str, str]:
    """{window id: folder} for the terminals among the open windows. Not
    for windows that share a process: which shell is in which one can't
    be told then."""
    pids = {}
    for region in state.regions:
        for window in region.windows:
            pid = window.pid if window.pid is not None or provider is None else provider.resolve_pid(window.id)
            if pid is not None:
                pids[window.id] = pid
    owners = list(pids.values())
    found = {window_id: shell_directory(pid) for window_id, pid in pids.items() if owners.count(pid) == 1}
    return {window_id: directory for window_id, directory in found.items() if directory is not None}


def _capture_window(window: Window, directories: dict[str, str]) -> dict:
    entry = {"app_id": window.app_id}
    if window.id in directories:
        entry["directory"] = directories[window.id]
    if window.floating:
        entry.update(zip("xywh", window.rect))
    return entry


def _capture_tree(tree: dict, windows: dict[str, Window], directories: dict[str, str]) -> dict:
    if tree["type"] == "window":
        window = windows.get(tree["window_id"])
        node = {"type": "window", **(_capture_window(window, directories) if window else {"app_id": tree["app_id"]})}
    else:
        node = {
            "type": "split", "layout": tree["layout"],
            "children": [_capture_tree(child, windows, directories) for child in tree["children"]],
        }
    return {**node, "share": tree["share"]} if "share" in tree else node


def capture_region(region: Region, provider=None, directories=None) -> dict:
    """One region's saved entry: {"target_region": ..., "tiled": <tree>?,
    "tiled_flat": [...]?, "floating": [...]?}, each only if there is
    something of that kind. tiled_flat is what a provider without
    get_tiled_tree() leaves: which windows, but not how they're arranged.
    """
    directories = directories or {}
    tiled = [w for w in region.windows if not w.floating]
    floating = [w for w in region.windows if w.floating]

    entry = {"target_region": region.id}
    tree = provider.get_tiled_tree(region.id) if provider is not None and tiled else None
    if tree is not None:
        entry["tiled"] = _capture_tree(tree, {w.id: w for w in tiled}, directories)
    elif tiled:
        entry["tiled_flat"] = [_capture_window(w, directories) for w in tiled]
    if floating:
        entry["floating"] = [_capture_window(w, directories) for w in floating]
    return entry


def capture_session(state: WMState, provider=None) -> list[dict]:
    """An entry for every region with at least one open window."""
    directories = _directories(state, provider)
    return [capture_region(region, provider, directories) for region in state.regions if region.windows]


def keep_open(entries: list[dict], previous: list[dict]) -> None:
    """Copies what the user wrote down as "open" in the layout saved
    before into the one about to replace it: to a window of the same app
    on the same region, or else on any."""
    noted = [(entry["target_region"], w) for entry in previous for w in saved_windows(entry) if "open" in w]
    for same_region in (True, False):
        for entry in entries:
            for window in saved_windows(entry):
                match = next((
                    n for n in noted
                    if n[1]["app_id"] == window["app_id"] and (n[0] == entry["target_region"] or not same_region)
                ), None)
                if match is not None and "open" not in window:
                    window["open"] = match[1]["open"]
                    noted.remove(match)


def save_session(entries: list[dict], path: Path) -> None:
    """Write entries as [[region]] blocks to path, atomically: a crash
    in the middle of it must not damage an existing save."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    with open(tmp_path, "wb") as f:
        tomli_w.dump({"region": entries}, f)
    tmp_path.replace(path)


# ---------- reading ----------

def _tree_windows(tree: dict) -> list[dict]:
    if tree["type"] == "window":
        return [tree]
    return [window for child in tree["children"] for window in _tree_windows(child)]


def saved_windows(entry: dict) -> list[dict]:
    """The windows in one region entry, the tiled ones first."""
    tree = entry.get("tiled")
    return [*(_tree_windows(tree) if tree is not None else []), *entry.get("tiled_flat", []), *entry.get("floating", [])]


def saved_apps(entry: dict) -> list[str]:
    return [window["app_id"] for window in saved_windows(entry)]


def as_windows(entry: dict) -> list[Window]:
    """The windows of one region entry as if they were open, for showing
    them like the ones that are: with the stack or tabs each is in."""
    windows = []

    def add(saved: dict, group=(None, None), floating=False) -> None:
        windows.append(Window(
            id=f"saved:{len(windows)}", app_id=saved["app_id"], title="", focused=False, rect=(0, 0, 0, 0),
            floating=floating, tab_group_id=group[0], tab_group_layout=group[1],
        ))

    def walk(tree: dict, path: str, group) -> None:
        if tree["type"] == "window":
            add(tree, group)
            return
        if tree["layout"] in ("stacked", "tabbed"):
            group = (path, tree["layout"])
        for index, child in enumerate(tree["children"]):
            walk(child, f"{path}.{index}", group)

    if "tiled" in entry:
        walk(entry["tiled"], "saved", (None, None))
    for saved in entry.get("tiled_flat", []):
        add(saved)
    for saved in entry.get("floating", []):
        add(saved, floating=True)
    return windows


def _check_tree(tree: dict) -> None:
    share = tree.get("share", 1)
    if isinstance(share, bool) or not isinstance(share, (int, float)) or share <= 0:
        raise ValueError("share has to be a number above 0")
    if tree["type"] == "window":
        return
    if tree["type"] != "split" or tree["layout"] not in LAYOUTS:
        raise ValueError(f"layout has to be one of {', '.join(LAYOUTS)}")
    if not tree["children"]:
        raise ValueError("a split without children")
    for child in tree["children"]:
        _check_tree(child)


def load_session(path: Path) -> list[dict]:
    """Read a previously saved layout back into the same shape
    capture_session() produces. Raises OSError, or ValueError if the
    file isn't such a layout: it is meant to be edited by hand, and
    everything that uses the entries relies on their shape."""
    with open(path, "rb") as f:
        entries = tomllib.load(f).get("region", [])
    try:
        for entry in entries:
            if "tiled" in entry:
                _check_tree(entry["tiled"])
            windows = saved_windows(entry)
            texts = [entry["target_region"], *(w["app_id"] for w in windows)]
            texts += [w[key] for w in windows for key in ("directory", "open") if key in w]
            if not all(isinstance(text, str) for text in texts):
                raise ValueError("target_region, app_id, directory and open have to be text")
            for window in entry.get("floating", []):
                if not all(isinstance(window[side], (int, float)) for side in "xywh"):
                    raise ValueError("x, y, w and h have to be numbers")
    except KeyError as e:
        raise ValueError(f"{e.args[0]} is missing") from e
    except (TypeError, AttributeError) as e:
        raise ValueError("not a saved layout") from e
    return entries


# ---------- restoring ----------

# How long the windows a restore replaces get to close, and after that
# their processes to exit: an app that is just quitting takes the
# request for a new window and never opens it.
CLOSE_TIMEOUT_SECONDS = 10.0
EXIT_TIMEOUT_SECONDS = 2.0
# Not everything at once, or a big layout brings the computer to a halt.
LAUNCH_INTERVAL_SECONDS = 0.3
# An app may open more windows than it was asked for, a browser those of
# its last session. So it gets this long after each window before it is
# launched again, and what comes by itself takes the place of a launch.
SAME_APP_PAUSE_SECONDS = 2.0
# A workspace is arranged when all of its windows are there. If one takes
# long, the others don't wait for it any longer than this.
ARRANGE_WITHOUT_SECONDS = 3.0


# Slot.window_id of a window that has closed again. i3 gives its id to
# the next one that opens, which may well be another app's.
GONE = ""


@dataclass(eq=False)
class Slot:
    """One window of a saved layout, and what has become of it."""
    app_id: str
    target_region: str
    rect: tuple[float, float, float, float] | None = None  # floating there
    directory: str | None = None
    open: str | None = None
    launched: bool = False
    window_id: str | None = None
    arrived_at: float = 0.0
    failed: bool = False
    # What its windows may be called, known once its app is looked up.
    names: set = field(default_factory=set)


@dataclass(eq=False)
class RegionPlan:
    """One workspace of a saved layout. tree is the saved one with a
    "slot" in every window, None if there is nothing to arrange.
    arranged is which windows are arranged already, unsized what still
    has to get its size, see Provider.size_tiled()."""
    target_region: str
    slots: list[Slot]
    tree: dict | None
    arranged: frozenset = frozenset()
    unsized: dict | None = None


def _plan(entry: dict) -> RegionPlan:
    target = entry["target_region"]
    slots = []

    def slot(window, rect=None):
        slots.append(Slot(target_region=target, app_id=window["app_id"], rect=rect,
                          directory=window.get("directory"), open=window.get("open")))
        return slots[-1]

    def with_slots(tree):
        if tree["type"] == "window":
            return {"type": "window", "slot": slot(tree), "share": tree.get("share")}
        return {**tree, "children": [with_slots(child) for child in tree["children"]]}

    tree = with_slots(entry["tiled"]) if "tiled" in entry else None
    for window in entry.get("tiled_flat", []):
        slot(window)
    for window in entry.get("floating", []):
        slot(window, rect=tuple(window[side] for side in "xywh"))
    return RegionPlan(target, slots, tree)


@dataclass
class RestoreState:
    """The layout being loaded, if any. closing maps the windows it
    replaces to their pids. problems are what the closing message says.
    """
    regions: list[RegionPlan] = field(default_factory=list)
    closing: dict[str, int | None] = field(default_factory=dict)
    closed_at: float | None = None
    began_at: float | None = None
    last_launch: float = 0.0
    problems: list[str] = field(default_factory=list)
    reported: bool = True
    reported_count: int = -1

    def begin(self, entries: list[dict], closing: dict[str, int | None] | None = None) -> None:
        """Only takes note of it, advance() does the rest."""
        self.regions = [_plan(entry) for entry in entries]
        self.closing = dict(closing or {})
        self.closed_at = self.began_at = None
        self.last_launch = 0.0
        self.problems = []
        self.reported = False
        self.reported_count = -1

    @property
    def slots(self) -> list[Slot]:
        return [slot for region in self.regions for slot in region.slots]

    @property
    def loading(self) -> bool:
        return not self.reported


def note_result(restore: RestoreState, result, provider, state: WMState, now: float, names=None) -> None:
    """Takes in what pending_moves.process() found out this frame about
    the windows of the layout."""
    for _slot, window_id in [*result.slot_windows, *result.slot_extras]:
        for other in restore.slots:
            if other.window_id == window_id:
                other.window_id = GONE
    for slot, window_id in result.slot_windows:
        slot.window_id, slot.arrived_at = window_id, now
    for slot, window_id in result.slot_extras:
        _use_extra(restore, slot, window_id, provider, state, now, names)
    for slot, reason in result.slot_failures:
        if slot not in restore.slots or slot.window_id is not None:
            continue
        window_id = _window_already_open(restore, slot, state) if reason is None else None
        if window_id is not None:
            _give(slot, window_id, provider, now, names)
        else:
            slot.failed = True
            restore.problems.append(reason or f"{slot.app_id} opens no further window")


def _give(slot: Slot, window_id: str, provider, now: float, names) -> None:
    slot.launched, slot.window_id, slot.arrived_at = True, window_id, now
    region = resolve_workspace_target(slot.target_region, names)
    if slot.rect is not None:
        provider.set_floating_geometry(window_id, region, slot.rect)
    else:
        provider.place_tiled(window_id, region)


def _use_extra(restore, slot, window_id, provider, state, now, names) -> None:
    """window_id is a further one from slot's launch. If the first has
    closed (an updater, a splash screen), it is the real one. Otherwise
    it saves launching the app again."""
    if slot not in restore.slots:
        return
    if slot.window_id not in {w.id for w in state.all_windows()}:
        _give(slot, window_id, provider, now, names)
        return
    # Not for one that is to open something certain.
    spare = next((s for s in restore.slots if not s.launched and s.open is None and _same_app(s, slot)), None)
    if spare is not None:
        spare.names = slot.names
        _give(spare, window_id, provider, now, names)


def _same_app(a: Slot, b: Slot) -> bool:
    return a.app_id.lower() == b.app_id.lower()


def _window_already_open(restore: RestoreState, slot: Slot, state: WMState) -> str | None:
    """A window of an app that didn't open a new one, for slot to have
    instead."""
    taken = {s.window_id for s in restore.slots}
    names = slot.names | {slot.app_id.lower()}
    return next((w.id for w in state.all_windows() if w.app_id.lower() in names and w.id not in taken), None)


def _is_closing(restore: RestoreState, state: WMState, now: float) -> bool:
    if not restore.closing:
        return False
    left = restore.closing.keys() & {w.id for w in state.all_windows()}
    if left and now - restore.began_at <= CLOSE_TIMEOUT_SECONDS:
        return True
    if left:
        restore.problems.append(f"{len(left)} of the old windows didn't close")
    elif any(pid is not None and os.path.exists(f"/proc/{pid}") for pid in restore.closing.values()):
        if restore.closed_at is None:
            restore.closed_at = now
        if now - restore.closed_at <= EXIT_TIMEOUT_SECONDS:
            return True
    restore.closing = {}
    return False


def _next_slot(restore: RestoreState, now: float) -> Slot | None:
    if now - restore.last_launch < LAUNCH_INTERVAL_SECONDS:
        return None
    return next((s for s in restore.slots if not s.launched and not _is_busy(restore, s, now)), None)


def _is_busy(restore: RestoreState, slot: Slot, now: float) -> bool:
    """Whether slot's app has to be left alone for now, see
    SAME_APP_PAUSE_SECONDS. Terminals don't open windows by themselves."""
    if slot.directory is not None:
        return False
    return any(
        other.launched and not other.failed and _same_app(other, slot)
        and (other.window_id is None or now - other.arrived_at <= SAME_APP_PAUSE_SECONDS)
        for other in restore.slots
    )


def _tree_of_open(tree: dict, there: set[str]) -> dict | None:
    """tree with window ids in place of slots, and without the windows
    that aren't there."""
    share = {"share": tree["share"]} if tree.get("share") else {}
    if tree["type"] == "window":
        window_id = tree["slot"].window_id
        return {"type": "window", "window_id": window_id, **share} if window_id in there else None
    children = [child for child in (_tree_of_open(c, there) for c in tree["children"]) if child is not None]
    if not children:
        return None
    if len(children) == 1:
        only = {key: value for key, value in children[0].items() if key != "share"}
        return {**only, **share}
    return {"type": "split", "layout": tree["layout"], "children": children, **share}


def _advance_region(region: RegionPlan, provider, state: WMState, now: float, names) -> bool:
    """Arranges what has come so far, once it's time. Returns whether
    something still waits for that."""
    here = next((r for r in state.regions if r.id == bare_workspace_id(region.target_region)), None)
    tiled = {w.id for w in here.windows if not w.floating} if here is not None else set()
    there = frozenset(tiled & {slot.window_id for slot in region.slots})
    # i3 gives a closed window's id to the next one that opens.
    region.arranged &= there
    if region.tree is None or not there or there == region.arranged:
        return region.tree is not None and any(slot.arrived_at == now for slot in region.slots)
    coming = [s for s in region.slots if s.window_id is None and not s.failed]
    newest = max(slot.arrived_at for slot in region.slots)
    # state is from before this frame's windows were placed.
    if now == newest or (coming and now - newest <= ARRANGE_WITHOUT_SECONDS):
        return True
    tree = _tree_of_open(region.tree, there)
    if tree is not None:
        sized = provider.arrange_tiled(resolve_workspace_target(region.target_region, names), tree)
        region.unsized = None if sized else tree
    region.arranged = there
    return False


def _size_where_shown(regions: list[RegionPlan], provider, state: WMState) -> None:
    focused = next((r.id for r in state.regions if r.focused), None)
    for region in regions:
        if region.unsized is not None and bare_workspace_id(region.target_region) == focused and provider.size_tiled(region.unsized):
            region.unsized = None


def advance(
    restore: RestoreState, provider, state: WMState, now: float, launch, names=None, watching: bool = True, in_front: bool = False,
) -> tuple[str, bool] | None:
    """One frame's worth of loading a layout. launch(slot) starts one
    app and returns what went wrong, None if nothing did. names are the
    WM's configured workspace names. watching: pending_moves.py still
    looks out for windows of the layout, which may be more than there
    are slots (an updater's comes first). Once it doesn't, the windows
    are the user's again and nothing is arranged any more. in_front:
    tuicc has the focus, and may cover what still needs its size.

    Returns a message to show and whether it is about a problem, None
    for nothing to say.
    """
    if not in_front:
        _size_where_shown(restore.regions, provider, state)
    if not restore.loading and not watching:
        restore.regions = [region for region in restore.regions if region.unsized is not None]
        return None
    if restore.began_at is None:
        restore.began_at = now
    if restore.loading and _is_closing(restore, state, now):
        return None
    slot = _next_slot(restore, now) if restore.loading else None
    if slot is not None:
        slot.launched, restore.last_launch = True, now
        _drop_missing_paths(restore, slot)
        problem = launch(slot)
        if problem is not None:
            slot.failed = True
            restore.problems.append(problem)
    waiting = [_advance_region(region, provider, state, now, names) for region in restore.regions]
    return _report(restore, any(waiting)) if restore.loading else None


def _drop_missing_paths(restore: RestoreState, slot: Slot) -> None:
    """The app still opens without them."""
    if slot.directory is not None and not os.path.isdir(slot.directory):
        restore.problems.append(f"{slot.directory} is gone")
        slot.directory = None
    if slot.open is not None and slot.open.startswith(("/", "~")) and not os.path.exists(os.path.expanduser(slot.open)):
        restore.problems.append(f"{slot.open} is gone")
        slot.open = None


def _report(restore: RestoreState, arranging: bool) -> tuple[str, bool] | None:
    slots = restore.slots
    count = sum(slot.window_id is not None for slot in slots)
    waiting = any(slot.window_id is None and not slot.failed for slot in slots)
    if waiting or arranging:
        if count == restore.reported_count:
            return None
        restore.reported_count = count
        return f"Loading the layout: {count} of {len(slots)} window{'s' if len(slots) != 1 else ''}", False
    restore.reported = True
    if not restore.problems:
        return "Layout loaded", False
    more = f" (and {len(restore.problems) - 1} more)" if len(restore.problems) > 1 else ""
    return f"Layout loaded, but {restore.problems[0]}{more}", True

