"""Sway provider — translates sway's IPC tree into tuicc's generic model."""

import os
import subprocess

from i3ipc import Connection

from tuicc.model import Window, Region, WMState
from tuicc.providers.base import Provider
from tuicc.wm_config_parser import get_wm_config, bare_workspace_id
from tuicc.tab_groups import tab_info_by_leaf_id
from tuicc import tiled_tree
from tuicc.providers import ipc_events


# The mark mark_self() applies to tuicc's own window, so parse_tree() can
# filter it back out — otherwise tuicc would list itself as a window in
# its own sidebar/preview.
#
# This is a PREFIX, not a fixed mark, because sway/i3 marks must be
# globally unique across the whole tree — "each identifier can only be
# set on a single window at a time" (sway(5)). A shared literal string
# breaks the moment a second tuicc instance runs: its mark_self() call
# would silently STEAL the mark away from the first instance (marks
# move, they don't duplicate), so the first instance would immediately
# stop filtering itself out. Suffixing with the process's own PID makes
# each instance's mark genuinely unique, so multiple tuicc windows can
# coexist without stealing each other's mark — and since filtering below
# checks the prefix, not an exact match, every tuicc instance still
# correctly excludes every OTHER tuicc window too, not just its own.
MARK_PREFIX = "_tuicc_self_"


def _leaf_to_window(leaf, ws_rect, floating, tab_info=None):
    x = (leaf.rect.x - ws_rect.x) / ws_rect.width
    y = (leaf.rect.y - ws_rect.y) / ws_rect.height
    w = leaf.rect.width / ws_rect.width
    h = leaf.rect.height / ws_rect.height

    group_id, group_layout, slot_id, active = tab_info if tab_info else (None, None, None, False)
    return Window(
        id=str(leaf.id),
        app_id=leaf.app_id or leaf.window_class or "unknown",
        title=leaf.name or "",
        focused=leaf.focused,
        rect=(x, y, w, h),
        floating=floating,
        pid=leaf.pid,
        tab_group_id=group_id,
        tab_group_layout=group_layout,
        tab_active=active,
        tab_slot_id=slot_id,
    )


def _is_tuicc_self(leaf) -> bool:
    return any(m.startswith(MARK_PREFIX) for m in leaf.marks)


def _stale_self_marks(tree) -> list:
    """(window_id, mark) pairs for every _tuicc_self_<pid> mark whose
    embedded pid does NOT match the window it's actually sitting on —
    the checkable signature of mark_self()'s own focus-race fallback
    mismarking an unrelated window (see that method's own docstring,
    and cleanup_stale_self_marks() below). The pid embedded in a
    LEGITIMATE tuicc self-mark is always that tuicc process's own pid
    — since sway reports each window's real owning pid directly
    (unlike i3, see that provider's own comment on this), a real
    mismatch here is unambiguous: no liveness probing needed, no
    guessing. Pure function (walks a tree, returns data, no IPC) so
    it's testable against a synthetic/recorded tree, same as
    parse_tree() itself — cleanup_stale_self_marks() is the thin,
    IPC-issuing wrapper around this.
    """
    stale = []

    def walk(node):
        for mark in node.marks:
            if mark.startswith(MARK_PREFIX):
                try:
                    mark_pid = int(mark[len(MARK_PREFIX):])
                except ValueError:
                    continue  # not this format at all — not ours to touch
                if node.pid != mark_pid:
                    stale.append((str(node.id), mark))
        for child in node.nodes + node.floating_nodes:
            walk(child)

    walk(tree)
    return stale


def _self_focused(tree) -> bool | None:
    """Whether THIS process's own exact mark (f"{MARK_PREFIX}{os.getpid()}")
    sits on a currently-focused window — None if that exact mark isn't
    anywhere in the tree at all (mark_self() hasn't run/found anything
    yet). Deliberately the exact mark, not _is_tuicc_self()'s broader
    prefix check — this must never match a DIFFERENT tuicc instance's
    own mark, only this process's. Same tree-walk shape as
    _stale_self_marks() above (pure function, no IPC, testable against
    a recorded/synthetic tree), Provider.self_focused() is the thin
    IPC-issuing wrapper around it.
    """
    mark = f"{MARK_PREFIX}{os.getpid()}"

    def walk(node):
        if mark in node.marks:
            return node.focused
        for child in node.nodes + node.floating_nodes:
            found = walk(child)
            if found is not None:
                return found
        return None

    return walk(tree)


def parse_tree(tree) -> WMState:
    """Convert an i3ipc tree into tuicc's generic WMState.
    
    Pure function: no IPC, no side effects. Takes an i3ipc Con node so it
    can be tested against recorded fixtures without a running compositor.
    """
    focused_leaf = tree.find_focused()
    focused_ws_num = None
    if focused_leaf:
        ws = focused_leaf.workspace()
        if ws:
            focused_ws_num = ws.num

    regions = []
    for workspace in tree.workspaces():
        windows = []
        ws_rect = workspace.rect
        tab_info = tab_info_by_leaf_id(workspace)

        for leaf in workspace.leaves():
            if _is_tuicc_self(leaf):
                continue
            windows.append(_leaf_to_window(leaf, ws_rect, floating=False, tab_info=tab_info.get(leaf.id)))

        for leaf in workspace.floating_nodes:
            if _is_tuicc_self(leaf):
                continue
            windows.append(_leaf_to_window(leaf, ws_rect, floating=True, tab_info=tab_info.get(leaf.id)))

        regions.append(Region(
            id=str(workspace.num),
            name=workspace.name,
            windows=windows,
            focused=(workspace.num == focused_ws_num),
        ))

    focused_region_id = str(focused_ws_num) if focused_ws_num is not None else None
    return WMState(regions=regions, focused_region_id=focused_region_id)


class SwayProvider(Provider):
    def __init__(self, conn=None):
        self.conn = conn or Connection()

    def focus_region(self, region_id: str) -> None:
        self.conn.command(f"workspace {region_id}")

    def focus_window(self, window_id: str) -> None:
        self.conn.command(f"[con_id={window_id}] focus")

    def move_window_to_region(self, window_id: str, region_id: str) -> None:
        self.conn.command(f"[con_id={window_id}] move container to workspace number {region_id}")

    def close_window(self, window_id: str) -> None:
        self.conn.command(f"[con_id={window_id}] kill")

    def mark_self(self, app_id: str | None = None) -> None:
        mark = f"{MARK_PREFIX}{os.getpid()}"
        if app_id:
            # Marks by WM criteria — no focus-timing assumption at all,
            # so this is immune to the race the fallback below has.
            self.conn.command(f'[app_id="{app_id}"] mark --add {mark}')
            return
        # KNOWN LIMITATION (fallback only, when no self_app_id is
        # configured): assumes tuicc's own window is whichever one is
        # currently focused at call time — see
        # CLAUDE/NOTES/known-limitations.md#mark-self-focus-race for the
        # concrete failure mode and why setting self_app_id sidesteps it
        # entirely (see defaults/config.toml's own comment on it).
        self.conn.command(f"mark --add {mark}")

    def cleanup_stale_self_marks(self) -> None:
        tree = self.conn.get_tree()
        for window_id, mark in _stale_self_marks(tree):
            self.conn.command(f"[con_id={window_id}] unmark {mark}")

    def self_focused(self) -> bool | None:
        return _self_focused(self.conn.get_tree())

    def subscribe_changes(self, on_change, on_lost) -> bool:
        socket_path = getattr(self.conn, "socket_path", None)
        if socket_path is None:
            return False
        return ipc_events.subscribe(socket_path, on_change, on_lost)

    def dismiss_self(self) -> None:
        self.conn.command(f"[con_mark={MARK_PREFIX}{os.getpid()}] move scratchpad")

    def focus_self(self, fullscreen: bool = False, force_relayout: bool = False) -> None:
        if fullscreen and force_relayout:
            # See Provider.focus_self()'s docstring: forces sway to run
            # a real layout pass for tuicc's own workspace, which is
            # otherwise suppressed the entire time tuicc stays
            # fullscreen — the fix for a sibling window landing there
            # and never getting a real rect computed for it.
            action = "focus, fullscreen disable, fullscreen enable"
        elif fullscreen:
            action = "focus, fullscreen enable"
        else:
            action = "focus"
        self.conn.command(f"[con_mark={MARK_PREFIX}{os.getpid()}] {action}")

    def no_focus_next_window(self, pid: int) -> None:
        self.conn.command(f"for_window [pid={pid}] no_focus")

    def get_state(self) -> WMState:
        return parse_tree(self.conn.get_tree())

    def set_floating_geometry(self, window_id: str, region_id: str, rect: tuple[float, float, float, float]) -> None:
        # bare_workspace_id(): region_id isn't always guaranteed bare —
        # see that function's own docstring for the real bug this fixes.
        workspace = next((w for w in self.conn.get_tree().workspaces() if str(w.num) == bare_workspace_id(region_id)), None)
        if workspace is None:
            return

        rx, ry, rw, rh = rect
        x = round(workspace.rect.x + rx * workspace.rect.width)
        y = round(workspace.rect.y + ry * workspace.rect.height)
        w = round(rw * workspace.rect.width)
        h = round(rh * workspace.rect.height)

        self.conn.command(
            f"[con_id={window_id}] floating enable, "
            f"resize set {w}px {h}px, move position {x}px {y}px"
        )

    def wm_config(self):
        return get_wm_config(self.conn)

    def get_tiled_tree(self, region_id: str) -> dict | None:
        workspace = next((w for w in self.conn.get_tree().workspaces() if str(w.num) == bare_workspace_id(region_id)), None)
        if workspace is None:
            return None
        return tiled_tree.capture_tiled_tree(workspace)

    def set_container_layout(self, window_id: str, layout: str) -> str | None:
        return tiled_tree.set_container_layout(self.conn, window_id, layout)

    def list_container_groups(self, region_id: str) -> list[dict]:
        workspace = next((w for w in self.conn.get_tree().workspaces() if str(w.num) == bare_workspace_id(region_id)), None)
        if workspace is None:
            return []
        return tiled_tree.list_container_groups(workspace)

    def move_window_to_group(self, window_id: str, container_id: str) -> bool:
        return tiled_tree.move_window_to_group(self.conn, window_id, container_id)

    def copy_to_clipboard(self, text: str) -> bool:
        """wl-copy — the standard Wayland clipboard CLI (wl-clipboard),
        not a sway-specific tool, but sway is always Wayland so this is
        the right choice for this provider. Missing binary/any
        subprocess failure both just return False — see Provider's own
        docstring for why this degrades rather than raising.
        """
        try:
            subprocess.run(["wl-copy"], input=text.encode(), check=True)
            return True
        except (OSError, subprocess.CalledProcessError):
            return False
