"""i3 provider — translates i3's IPC tree into tuicc's generic model."""

import os
import subprocess

from i3ipc import Connection
from Xlib import display, X

from tuicc.model import Window, Region, WMState
from tuicc.providers.base import Provider
from tuicc.wm_config_parser import get_wm_config, bare_workspace_id
from tuicc.tab_groups import tab_info_by_leaf_id
from tuicc import tiled_tree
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
        atom = d.intern_atom(_NET_WM_PID)
        window = d.create_resource_object("window", xid)
        prop = window.get_full_property(atom, X.AnyPropertyType)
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


def _unwrap_floating(node):
    """i3 wraps every floating window in a floating_con container that
    carries no window properties of its own — the real window is its
    single child. Sway flattens this away; i3 does not, so we undo it
    here to keep the rest of the parsing code identical to sway's.
    """
    if node.type == "floating_con" and node.nodes:
        return node.nodes[0]
    return node


def _leaf_to_window(leaf, ws_rect, floating, tab_info=None):
    x = (leaf.rect.x - ws_rect.x) / ws_rect.width
    y = (leaf.rect.y - ws_rect.y) / ws_rect.height
    w = leaf.rect.width / ws_rect.width
    h = leaf.rect.height / ws_rect.height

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


def _stale_self_marks(tree) -> list:
    """(window_id, mark) pairs for every _tuicc_self_<pid> mark whose
    embedded pid does NOT match the window it's actually sitting on —
    same concept as sway.py's own version of this function (see its
    docstring for the full "why" — the checkable signature of
    mark_self()'s focus-race fallback mismarking an unrelated window),
    but i3's own GET_TREE has no pid field to cross-check against (see
    _leaf_to_window's own comment on this), so this one falls back to
    _x11_pid_for_window()'s on-demand X11 lookup per marked window
    found — the same source Provider.resolve_pid() already uses for
    this WM, not a second, separate mechanism. A lookup failure (no
    DISPLAY, window already gone, client never set the EWMH hint) is
    treated as INCONCLUSIVE, not "stale" — a mark is only ever removed
    here on a real, positive pid mismatch, never on "couldn't tell",
    since wrongly stripping a legitimate mark is worse than leaving a
    genuinely stale one in place one cycle longer.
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
                if real_pid is not None and real_pid != mark_pid:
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
    a recorded/synthetic tree) — no pid cross-check needed here unlike
    that function, since matching by the mark string alone is already
    exact. Provider.self_focused() is the thin IPC-issuing wrapper
    around it, same shape as sway.py's own.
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

        # i3's workspace.leaves() includes floating windows as well as
        # tiled ones, unlike sway's. Resolve floating windows first so we
        # can skip them when walking leaves(), avoiding double-counting.
        floating_leaves = [_unwrap_floating(n) for n in workspace.floating_nodes]
        floating_ids = {leaf.id for leaf in floating_leaves}

        for leaf in workspace.leaves():
            if leaf.id in floating_ids:
                continue
            if _is_tuicc_self(leaf):
                continue
            windows.append(_leaf_to_window(leaf, ws_rect, floating=False, tab_info=tab_info.get(leaf.id)))

        for leaf in floating_leaves:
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

class I3Provider(Provider):
    def __init__(self, conn=None):
        self.conn = conn or Connection()

    def focus_region(self, region_id: str) -> None:
        self.conn.command(f"workspace number {region_id}")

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
            # so this is immune to the race the fallback below has. i3
            # is X11-only, no "app_id" concept — its criteria keyword is
            # "class" (see _leaf_to_window mapping window_class into the
            # generic model's app_id field for the same reason).
            self.conn.command(f'[class="{app_id}"] mark --add {mark}')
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
            # See Provider.focus_self()'s docstring: forces i3 to run a
            # real layout pass for tuicc's own workspace, which is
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

    def resolve_pid(self, window_id: str) -> int | None:
        leaf = self.conn.get_tree().find_by_id(int(window_id))
        if leaf is None or leaf.window is None:
            return None
        return _x11_pid_for_window(leaf.window)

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
        # workspace.nodes structurally excludes floating windows already
        # (they live in .floating_nodes, a separate array, same wire
        # format sway shares) — no _unwrap_floating() needed here, that
        # only matters for iterating .floating_nodes itself, which
        # tiled_tree.capture_tiled_tree() never touches.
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
