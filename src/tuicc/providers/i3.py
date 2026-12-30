"""i3 provider — translates i3's IPC tree into tuicc's generic model."""

import os
import subprocess
from contextlib import contextmanager

from i3ipc import Connection
from Xlib import display, X

from tuicc.model import Window, Region, WMState
from tuicc.providers.base import Provider
from tuicc.wm_config_parser import get_wm_config, bare_workspace_id
from tuicc.procmon import is_descendant_of
from tuicc.tab_groups import tab_info_by_leaf_id, windows_in_order
from tuicc import tiled_tree, window_placement
from tuicc.providers import ipc_events


_NET_WM_PID = "_NET_WM_PID"


def _x11_pid_for_window(xid: int) -> int | None:
    """PID via the standard _NET_WM_PID EWMH property, read directly
    from the X server. i3's own IPC tree has no pid field (see
    _leaf_to_window's comment below) — this is the fallback Provider.
    resolve_pid() uses instead, since i3 runs on X11 and well-behaved
    X11 clients set this hint themselves. Best-effort: broad exception
    handling is deliberate here, matching resolve_pid()'s contract
    (None means "couldn't find out", never an error) — X11 failure
    modes (no DISPLAY, window already closed, client didn't set the
    hint) are numerous and not this function's job to distinguish.
    """
    try:
        d = display.Display()
        try:
            atom = d.intern_atom(_NET_WM_PID)
            window = d.create_resource_object("window", xid)
            prop = window.get_full_property(atom, X.AnyPropertyType)
        finally:
            # Otherwise it stays open until the garbage collector comes
            # by, and the X server takes only so many connections.
            d.close()
    except Exception:
        return None
    if prop is None or not prop.value:
        return None
    return int(prop.value[0])


# The mark mark_self() applies to tuicc's own window, so parse_tree() can
# filter it back out — otherwise tuicc would list itself as a window in
# its own sidebar/preview.
#
# This is a PREFIX, not a fixed mark, because sway/i3 marks must be
# globally unique across the whole tree — "each identifier can only be
# set on a single window at a time" (sway(5), shared by i3's IPC).  A
# shared literal string breaks the moment a second tuicc instance runs:
# its mark_self() call would silently STEAL the mark away from the first
# instance (marks move, they don't duplicate), so the first instance
# would immediately stop filtering itself out. Suffixing with the
# process's own PID makes each instance's mark genuinely unique, so
# multiple tuicc windows can coexist without stealing each other's mark
# — and since filtering below checks the prefix, not an exact match,
# every tuicc instance still correctly excludes every OTHER tuicc window
# too, not just its own.
MARK_PREFIX = "_tuicc_self_"

# The name of the workspace that holds what is in the scratchpad.
SCRATCHPAD = "__i3_scratch"


def _leaf_to_window(leaf, rect, ws_rect, floating, tab_info=None):
    if ws_rect is None:  # in the scratchpad, on no workspace at all
        x = y = w = h = 0.0
    else:
        x = (rect.x - ws_rect.x) / ws_rect.width
        y = (rect.y - ws_rect.y) / ws_rect.height
        w = rect.width / ws_rect.width
        h = rect.height / ws_rect.height

    group_id, group_layout, slot_id, active = tab_info if tab_info else (None, None, None, False)
    return Window(
        id=str(leaf.id),
        app_id=leaf.window_class or leaf.app_id or "unknown",
        title=leaf.name or "",
        focused=leaf.focused,
        rect=(x, y, w, h),
        floating=floating,
        # i3's GET_TREE has no "pid" property (unlike sway's) — verified
        # against i3's own IPC docs. Window.pid stays at its None default;
        # code that needs a pid on i3 goes through I3Provider.resolve_pid()
        # instead (X11 lookup, on demand — not cheap enough for every
        # window on every frame, see that method's docstring).
        tab_group_id=group_id,
        tab_group_layout=group_layout,
        tab_active=active,
        tab_slot_id=slot_id,
    )


def _is_tuicc_self(leaf) -> bool:
    return any(m.startswith(MARK_PREFIX) for m in leaf.marks)


def _stale_self_marks(tree, is_descendant=is_descendant_of) -> list:
    """Same check as sway.py's version (see its docstring), but i3's
    GET_TREE has no pid field, so the window's owning pid comes from
    _x11_pid_for_window(). A failed lookup (no DISPLAY, window gone, no
    EWMH hint) is inconclusive, not stale: wrongly stripping a legit
    mark is worse than keeping a stale one a while longer.
    """
    stale = []

    def walk(node):
        for mark in node.marks:
            if mark.startswith(MARK_PREFIX):
                try:
                    mark_pid = int(mark[len(MARK_PREFIX):])
                except ValueError:
                    continue  # not this format at all — not ours to touch
                real_pid = _x11_pid_for_window(node.window) if node.window else None
                if real_pid is not None and not is_descendant(mark_pid, real_pid):
                    stale.append((str(node.id), mark))
        for child in node.nodes + node.floating_nodes:
            walk(child)

    walk(tree)
    return stale


def _window_to_mark(tree, app_id: str, is_descendant=is_descendant_of):
    """Same as sway.py's version (see its docstring), with the window's
    process looked up like in _stale_self_marks() above."""
    for node in tree:
        if node.window_class != app_id or not node.window or _is_tuicc_self(node):
            continue
        pid = _x11_pid_for_window(node.window)
        if pid is not None and is_descendant(os.getpid(), pid):
            return node
    return None


def _own_window(tree):
    """The window with THIS process's own exact mark, None if there is
    none (mark_self() hasn't run or found anything yet). Not
    _is_tuicc_self()'s broader prefix check: this must never find
    another tuicc's window."""
    mark = f"{MARK_PREFIX}{os.getpid()}"
    return next((node for node in tree if mark in node.marks), None)


def _self_focused(tree) -> bool | None:
    """Whether tuicc's own window has the focus, None if it isn't in the
    tree. Provider.self_focused() is the thin IPC-issuing wrapper around
    it, same shape as sway.py's own."""
    own = _own_window(tree)
    return own.focused if own is not None else None


def _self_region_id(tree) -> str | None:
    """The workspace tuicc's own window is on, None while it's in the
    scratchpad."""
    own = _own_window(tree)
    workspace = own.workspace() if own is not None else None
    return str(workspace.num) if workspace is not None and workspace.name != SCRATCHPAD else None


def _parked_windows(tree) -> list[Window]:
    """What is in the scratchpad right now."""
    scratchpad = tree.scratchpad()
    if scratchpad is None:
        return []
    return [
        _leaf_to_window(leaf, leaf.rect, ws_rect=None, floating=True)
        for leaf in scratchpad.descendants()
        if not leaf.nodes and not _is_tuicc_self(leaf)
    ]


def parse_tree(tree) -> WMState:
    """Convert an i3ipc tree into tuicc's generic WMState.

    Pure function: no IPC, no side effects. Takes an i3ipc Con node so it
    can be tested against recorded fixtures without a running window manager.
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
            # i3 puts every floating window into a container of its own,
            # and brings the window's own rect up to date only once its
            # workspace is on a screen. The container's is always right.
            alone = container is not None and container.nodes[:1] == [leaf]
            windows.append(_leaf_to_window(
                leaf, container.rect if alone else leaf.rect, ws_rect,
                floating=container is not None, tab_info=tab_info.get(leaf.id),
            ))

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

class I3Provider(Provider):
    def __init__(self, conn=None):
        self.conn = conn or Connection()
        # Set by mark_self(): only a criteria-based mark is known to sit
        # on tuicc's own window, see can_hide_self().
        self._marked_by_app_id = False

    def focus_region(self, region_id: str) -> None:
        self.conn.command(f"workspace number {region_id}")

    def focus_window(self, window_id: str) -> None:
        self.conn.command(f"[con_id={window_id}] focus")

    @contextmanager
    def _fullscreen_lifted(self, region_id: str | None):
        """Takes tuicc's window out of fullscreen while windows are being
        moved on its own workspace. As long as a fullscreen window there
        has the focus, i3 moves nothing onto that workspace and no tiled
        window out of its container, and still reports success. See
        CLAUDE/NOTES/wm-quirks.md#i3-no-moves-under-fullscreen.
        """
        own = _own_window(self.conn.get_tree())
        lift = (
            own is not None and own.focused and own.fullscreen_mode
            and region_id is not None and str(own.workspace().num) == bare_workspace_id(region_id)
        )
        if not lift:
            yield
            return
        this_window = f"[con_mark={MARK_PREFIX}{os.getpid()}]"
        self.conn.command(f"{this_window} fullscreen disable")
        try:
            yield
        finally:
            self.conn.command(f"{this_window} fullscreen enable")

    def move_window_to_region(self, window_id: str, region_id: str) -> None:
        with self._fullscreen_lifted(region_id):
            self.conn.command(f"[con_id={window_id}] move container to workspace number {region_id}")

    def close_window(self, window_id: str) -> None:
        self.conn.command(f"[con_id={window_id}] kill")

    def mark_self(self, app_id: str | None = None) -> None:
        mark = f"{MARK_PREFIX}{os.getpid()}"
        self._marked_by_app_id = bool(app_id)
        if app_id:
            # No focus-timing assumption at all, so this is immune to the
            # race the fallback below has. i3 is X11-only, no "app_id"
            # concept — its criteria keyword is "class" (see
            # _leaf_to_window mapping window_class into the generic
            # model's app_id field for the same reason).
            own = _window_to_mark(self.conn.get_tree(), app_id)
            criteria = f"con_id={own.id}" if own is not None else f'class="{app_id}"'
            self.conn.command(f"[{criteria}] mark --add {mark}")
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

    def get_state(self) -> WMState:
        return parse_tree(self.conn.get_tree())

    def resolve_pid(self, window_id: str) -> int | None:
        leaf = self.conn.get_tree().find_by_id(int(window_id))
        if leaf is None or leaf.window is None:
            return None
        return _x11_pid_for_window(leaf.window)

    def set_floating_geometry(self, window_id: str, region_id: str, rect: tuple[float, float, float, float]) -> None:
        with self._fullscreen_lifted(region_id):
            window_placement.place_floating(self.conn, window_id, region_id, rect)

    def place_tiled(self, window_id: str, region_id: str, new_group: str | None = None) -> str | None:
        with self._fullscreen_lifted(region_id):
            return window_placement.place_tiled(self.conn, window_id, region_id, new_group)

    def wm_config(self):
        return get_wm_config(self.conn)

    def get_tiled_tree(self, region_id: str) -> dict | None:
        # workspace.nodes structurally excludes floating windows already
        # (they live in .floating_nodes, a separate array, same wire
        # format sway shares), and tiled_tree.capture_tiled_tree() never
        # touches those.
        workspace = next((w for w in self.conn.get_tree().workspaces() if str(w.num) == bare_workspace_id(region_id)), None)
        if workspace is None:
            return None
        return tiled_tree.capture_tiled_tree(workspace)

    def set_container_layout(self, window_id: str, layout: str) -> str | None:
        # Same i3ipc con_id/layout vocabulary as sway — no class-vs-
        # app_id translation needed here (unlike mark_self()), see
        # tiled_tree.set_container_layout()'s own docstring for why.
        return tiled_tree.set_container_layout(self.conn, window_id, layout)

    def list_container_groups(self, region_id: str) -> list[dict]:
        workspace = next((w for w in self.conn.get_tree().workspaces() if str(w.num) == bare_workspace_id(region_id)), None)
        if workspace is None:
            return []
        return tiled_tree.list_container_groups(workspace)

    def move_window_to_group(self, window_id: str, container_id: str) -> bool:
        group = self.conn.get_tree().find_by_id(int(container_id))
        workspace = group.workspace() if group is not None else None
        with self._fullscreen_lifted(str(workspace.num) if workspace is not None else None):
            return tiled_tree.move_window_to_group(self.conn, window_id, container_id)

    def copy_to_clipboard(self, text: str) -> bool:
        """xclip — the standard X11 clipboard CLI, matching this
        provider's own X11-ness the way sway.py's wl-copy matches
        Wayland. xclip daemonizes itself on a successful set (X11's own
        clipboard semantics require the owning process to stay alive
        to keep serving the selection, unlike Wayland's compositor-
        mediated wl-copy) — subprocess.run() returning just means the
        SET succeeded, not that the daemonized child has exited too.
        Missing binary/any subprocess failure both just return False —
        see Provider's own docstring for why this degrades rather than
        raising.
        """
        try:
            subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), check=True)
            return True
        except (OSError, subprocess.CalledProcessError):
            return False
