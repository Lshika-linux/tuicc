"""Puts a freshly launched window where the launcher's placement picker
said: a tile of its own, a new stack/tabs of its own, or floating at a
given spot, and in line for the focus behind tuicc. Shared by
providers/sway.py and providers/i3.py, which speak the same commands and
hand out the same tree. (Joining an existing group is
tiled_tree.move_window_to_group().)
"""

from tuicc.tiled_tree import set_container_layout
from tuicc.wm_config_parser import bare_workspace_id


def place_tiled(conn, window_id: str, region_id: str, new_group: str | None = None) -> str | None:
    """Tiles window_id on workspace region_id, next to that workspace's
    last-focused window like any ordinary new window, but never inside a
    stack or tabs that were already there. With new_group ("stacked"/
    "tabbed") the window becomes the only member of a new group; returns
    that group's con id, None otherwise.

    `layout stacking` regroups every sibling, so the window is wrapped in
    a container of its own first (`split vertical`). Not for an only
    child: there `split` turns its parent instead of wrapping it, and
    there is nobody to pull in anyway. See CLAUDE/NOTES/design-decisions.md
    #tile-of-its-own.
    """
    conn.command(f"[con_id={window_id}] floating disable, move container to workspace number {region_id}")
    _leave_groups(conn, window_id)
    if new_group is None:
        return None
    con = conn.get_tree().find_by_id(int(window_id))
    if con is None or con.parent is None:
        return None
    if len(con.parent.nodes) > 1:
        conn.command(f"[con_id={window_id}] split vertical")
    return set_container_layout(conn, window_id, new_group)


# Upper bound on _leave_groups()'s steps: a window crosses at most every
# member of the groups it has to pass on its way out.
LEAVE_GROUPS_MAX_STEPS = 32


def _leave_groups(conn, window_id: str) -> bool:
    """Steps a just-moved window out of the stacked/tabbed groups it
    landed in. `move container to workspace` drops it next to the
    last-focused window, which may be a member of one, and the WM has no
    command for "next to this group". Re-reads the tree after every step
    and stops as soon as no group is left around the window: one step
    too many at the edge would push it onto another output. Returns
    False if it couldn't get out.
    """
    previous = None
    direction = None
    for _ in range(LEAVE_GROUPS_MAX_STEPS):
        con = conn.get_tree().find_by_id(int(window_id))
        if con is None:
            return False
        group = _outermost_shared_group(con)
        if group is None:
            return True
        # A step may lead straight into the neighbouring group. Same
        # row, same direction then, or it would bounce between the two.
        if previous is None or (group.id != previous.id and group.parent.id != previous.parent.id):
            direction = _way_out(group)
        previous = group
        reply = conn.command(f"[con_id={window_id}] move {direction}")
        if not reply or not reply[0].success:
            return False
    return False


def _outermost_shared_group(con):
    """The outermost stacked/tabbed container around con that holds any
    other window too, None if there is none. One holding only con itself
    is con's own (`workspace_layout tabbed` wraps every new window)."""
    found = None
    node = con.parent
    while node is not None and node.type in ("con", "workspace"):
        if node.layout in ("stacked", "tabbed") and len(node.leaves()) > 1:
            found = node
        node = node.parent
    return found


def _way_out(group) -> str:
    """The direction that takes a window out of group and leaves it right
    next to it: along the parent's own axis, away from a neighbour that
    is a container, because a window moved towards one ends up inside.
    """
    if group.type == "workspace":
        # The whole workspace is the group. Across its axis makes the WM
        # wrap the old members; along it leads to the next output.
        return "right" if group.layout == "stacked" else "down"
    back, forward = ("up", "down") if group.parent.layout == "splitv" else ("left", "right")
    siblings = group.parent.nodes
    index = next(i for i, node in enumerate(siblings) if node.id == group.id)
    before = siblings[index - 1] if index > 0 else None
    after = siblings[index + 1] if index + 1 < len(siblings) else None
    if after is not None and after.nodes and (before is None or not before.nodes):
        return back
    return forward


def focus_own_window(conn, own_mark: str, fullscreen: bool, next_window: str | None = None, leaving: bool = False) -> None:
    """Gives the focus to tuicc's window, and before that to next_window:
    the WM hands the focus on to whoever had it last. All in a single
    command, so nothing of it is ever seen. No window under a fullscreen
    one can have the focus, so tuicc isn't for that long. That also makes
    the WM work out the layout under tuicc, see CLAUDE/NOTES/wm-quirks.md
    #fullscreen-suppresses-layout.

    leaving: next_window is about to be moved to another workspace. It
    floats while it has the focus: sway puts the containers around a
    focused window in line together with it, and one of those would then
    be next here, not the window the user came from.
    """
    own_window = f"[con_mark={own_mark}]"
    steps = [f"{own_window} focus" + (", fullscreen enable" if fullscreen else "")]
    if next_window is not None:
        steps.insert(0, f"[con_id={next_window}] focus")
        if fullscreen:
            steps.insert(0, f"{own_window} fullscreen disable")
        if leaving:
            steps.insert(0, f"[con_id={next_window}] floating enable")
    conn.command("; ".join(steps))


def place_floating(conn, window_id: str, region_id: str, rect: tuple[float, float, float, float]) -> None:
    """Floats window_id on workspace region_id at rect (normalized 0..1
    within that workspace).

    sway hands a floating window to whichever workspace is visible on its
    output every time it gets a position, `floating enable` included, so
    both commands end by moving it back to region_id. Within one output
    that keeps the coordinates. `absolute`, because plain `move position`
    counts from the workspace's corner on sway but from the output's on
    i3. See CLAUDE/NOTES/design-decisions.md
    #floating-enable-workspace-reparenting.
    """
    back = f"move container to workspace number {region_id}"
    conn.command(f"[con_id={window_id}] floating enable, {back}")
    # Only now: an empty workspace doesn't exist until the window is on it.
    bare_id = bare_workspace_id(region_id)
    workspace = next((w for w in conn.get_tree().workspaces() if str(w.num) == bare_id), None)
    if workspace is None:
        return
    area = workspace.rect
    x, y, w, h = rect
    conn.command(
        f"[con_id={window_id}] resize set {round(w * area.width)}px {round(h * area.height)}px, "
        f"move absolute position {round(area.x + x * area.width)}px {round(area.y + y * area.height)}px, {back}"
    )
