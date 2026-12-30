"""Provider for sway: changes the sway tree into the model of tuicc."""

import os
import subprocess

from i3ipc import Connection

from tuicc.model import Window, Region, WMState
from tuicc.providers.base import Provider
from tuicc.wm_config_parser import get_wm_config, bare_workspace_id
from tuicc.procmon import is_descendant_of
from tuicc.tab_groups import tab_info_by_leaf_id, windows_in_order
from tuicc import tiled_tree, window_placement
from tuicc.providers import ipc_events


# The start of the mark on the window of tuicc. parse_tree() leaves out
# windows with this mark.
#
# The pid comes after it, because a mark can be on only one window. If two
# instances used the same mark, the second would take it from the first. All
# instances look only for the start, so each one also leaves out the others.
MARK_PREFIX = "_tuicc_self_"

# The name of the workspace that holds what is in the scratchpad.
SCRATCHPAD = "__i3_scratch"


def _leaf_to_window(leaf, ws_rect, floating, tab_info=None):
    if ws_rect is None:  # in the scratchpad, on no workspace at all
        x = y = w = h = 0.0
    else:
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


def _stale_self_marks(tree, is_descendant=is_descendant_of) -> list:
    """(window id, mark) for the marks of tuicc on windows that are not tuicc.

    tuicc runs in a terminal, so the pid in the mark must be a descendant of
    the process of the window. If it is not, the mark is incorrect. See
    CLAUDE/NOTES/known-limitations.md#mark-self-focus-race and
    design-decisions.md#stale-self-mark-descendant-check. Tests can give a
    different is_descendant.
    """
    stale = []

    def walk(node):
        for mark in node.marks:
            if mark.startswith(MARK_PREFIX):
                try:
                    mark_pid = int(mark[len(MARK_PREFIX):])
                except ValueError:
                    continue  # a different format, so not a mark of tuicc
                if node.pid is not None and not is_descendant(mark_pid, node.pid):
                    stale.append((str(node.id), mark))
        for child in node.nodes + node.floating_nodes:
            walk(child)

    walk(tree)
    return stale


def _window_to_mark(tree, app_id: str, is_descendant=is_descendant_of):
    """The window with this app_id that contains this instance, or None.

    The app_id is not sufficient, because two instances have the same one.
    If the processes do not show it (for example in tmux), the result is
    None. A window with the mark of a different instance is never the
    result, because some terminals have one process for all windows.
    """
    return next(
        (
            node for node in tree
            if app_id in (node.app_id, node.window_class, node.window_instance) and node.pid is not None
            and not _is_tuicc_self(node) and is_descendant(os.getpid(), node.pid)
        ),
        None,
    )


def _own_window(tree):
    """The window of this instance, or None if it has no mark. This compares
    the full mark, so it does not find other instances.
    """
    mark = f"{MARK_PREFIX}{os.getpid()}"
    return next((node for node in tree if mark in node.marks), None)


def _self_focused(tree) -> bool | None:
    """True if the window of tuicc has the focus, None if it is not in the
    tree. See Provider.self_focused().
    """
    own = _own_window(tree)
    return own.focused if own is not None else None


def _self_region_id(tree) -> str | None:
    """The workspace of the window of tuicc, or None in the scratchpad."""
    own = _own_window(tree)
    workspace = own.workspace() if own is not None else None
    return str(workspace.num) if workspace is not None and workspace.name != SCRATCHPAD else None


def _parked_windows(tree) -> list[Window]:
    """What is in the scratchpad right now."""
    scratchpad = tree.scratchpad()
    if scratchpad is None:
        return []
    return [
        _leaf_to_window(leaf, ws_rect=None, floating=True)
        for leaf in scratchpad.descendants()
        if not leaf.nodes and not _is_tuicc_self(leaf)
    ]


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

        for leaf, container in windows_in_order(workspace):
            if _is_tuicc_self(leaf):
                continue
            windows.append(_leaf_to_window(leaf, ws_rect, floating=container is not None, tab_info=tab_info.get(leaf.id)))

        regions.append(Region(
            id=str(workspace.num),
            name=workspace.name,
            windows=windows,
            focused=(workspace.num == focused_ws_num),
        ))

    focused_region_id = str(focused_ws_num) if focused_ws_num is not None else None
    return WMState(
        regions=regions, focused_region_id=focused_region_id,
        self_region_id=_self_region_id(tree), parked=_parked_windows(tree),
    )


class SwayProvider(Provider):
    def __init__(self, conn=None):
        self.conn = conn or Connection()
        # mark_self() sets this. Only a mark by app_id is always on the
        # window of tuicc, see can_hide_self().
        self._marked_by_app_id = False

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
        self._marked_by_app_id = bool(app_id)
        if app_id:
            # No focus-timing assumption at all, so this is immune to the
            # race the fallback below has.
            own = _window_to_mark(self.conn.get_tree(), app_id)
            criteria = f"con_id={own.id}" if own is not None else f'app_id="{app_id}"'
            self.conn.command(f"[{criteria}] mark --add {mark}")
            return
        # No self_app_id in the config: mark the focused window. It can be a
        # different window, see
        # CLAUDE/NOTES/known-limitations.md#mark-self-focus-race.
        self.conn.command(f"mark --add {mark}")

    def cleanup_stale_self_marks(self) -> None:
        tree = self.conn.get_tree()
        for window_id, mark in _stale_self_marks(tree):
            self.conn.command(f"[con_id={window_id}] unmark {mark}")

    def self_focused(self) -> bool | None:
        return _self_focused(self.conn.get_tree())

    def can_hide_self(self) -> bool:
        return self._marked_by_app_id

    def subscribe_changes(self, on_change, on_lost) -> bool:
        socket_path = getattr(self.conn, "socket_path", None)
        if socket_path is None:
            return False
        return ipc_events.subscribe(socket_path, on_change, on_lost)

    def dismiss_self(self) -> None:
        if not self.can_hide_self():
            return
        self.conn.command(f"[con_mark={MARK_PREFIX}{os.getpid()}] move scratchpad")

    def focus_self(self, fullscreen: bool = False, next_window: str | None = None) -> None:
        window_placement.focus_own_window(self.conn, f"{MARK_PREFIX}{os.getpid()}", fullscreen, next_window)

    def focus_in_passing(self, window_id: str, fullscreen: bool = False) -> None:
        window_placement.focus_own_window(self.conn, f"{MARK_PREFIX}{os.getpid()}", fullscreen, window_id, leaving=True)

    def no_focus_next_window(self, pid: int) -> None:
        self.conn.command(f"for_window [pid={pid}] no_focus")

    def get_state(self) -> WMState:
        return parse_tree(self.conn.get_tree())

    def set_floating_geometry(self, window_id: str, region_id: str, rect: tuple[float, float, float, float]) -> None:
        window_placement.place_floating(self.conn, window_id, region_id, rect)

    def place_tiled(self, window_id: str, region_id: str, new_group: str | None = None) -> str | None:
        return window_placement.place_tiled(self.conn, window_id, region_id, new_group)

    def wm_config(self):
        return get_wm_config(self.conn)

    def get_tiled_tree(self, region_id: str) -> dict | None:
        workspace = next((w for w in self.conn.get_tree().workspaces() if str(w.num) == bare_workspace_id(region_id)), None)
        if workspace is None:
            return None
        return tiled_tree.capture_tiled_tree(workspace)

    def arrange_tiled(self, region_id: str, tree: dict) -> bool:
        return window_placement.arrange_tiled(self.conn, region_id, tree)

    def size_tiled(self, tree: dict) -> bool:
        return window_placement.size_tiled(self.conn, tree)

    def list_container_groups(self, region_id: str) -> list[dict]:
        workspace = next((w for w in self.conn.get_tree().workspaces() if str(w.num) == bare_workspace_id(region_id)), None)
        if workspace is None:
            return []
        return tiled_tree.list_container_groups(workspace)

    def move_window_to_group(self, window_id: str, container_id: str) -> bool:
        return tiled_tree.move_window_to_group(self.conn, window_id, container_id)

    def copy_to_clipboard(self, text: str) -> bool:
        """Copy text with wl-copy and return True if this worked. If wl-copy is
        not installed or fails, the result is False.
        """
        try:
            subprocess.run(["wl-copy"], input=text.encode(), check=True)
            return True
        except (OSError, subprocess.CalledProcessError):
            return False
