"""Puts a freshly launched window where the launcher's placement picker
said: a tile of its own, a new stack/tabs of its own, or floating at a
given spot, and in line for the focus behind tuicc. And arranges the
windows of a saved layout the way they were. Shared by
providers/sway.py and providers/i3.py, which speak the same commands and
hand out the same tree. (Joining an existing group is
tiled_tree.move_window_to_group().)
"""

from tuicc.tiled_tree import move_window_to_group, set_container_layout, share_of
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


def arrange_tiled(conn, region_id: str, tree: dict) -> bool:
    """Arranges open windows on workspace region_id as in tree, a
    tiled_tree.py tree whose leaves have a window_id. Other windows there
    stay as they are, next to all of it. The focus stays where it is.
    Returns whether the sizes are right too, see size_tiled().

    From the outside in: the first window of every branch stands in for
    the whole branch, and once all of them are side by side, each one is
    split up further. A container can't be empty, so there is no other
    way to have one before its windows. See CLAUDE/NOTES/
    design-decisions.md#session-restore-replay.
    """
    first = _first_window(tree)
    if tree["type"] == "window":
        place_tiled(conn, first, region_id)
        return True
    if place_tiled(conn, first, region_id, tree["layout"]) is None:
        return False
    _fill_container(conn, tree)
    return size_tiled(conn, tree)


def _first_window(tree: dict) -> str:
    while tree["type"] == "split":
        tree = tree["children"][0]
    return tree["window_id"]


def _fill_container(conn, tree: dict) -> None:
    """tree's first window is in a container of its own already: puts the
    other branches in after it, then makes each branch its container."""
    children = tree["children"]
    for before, child in zip(children, children[1:]):
        move_window_to_group(conn, _first_window(child), _first_window(before))
    for child in children:
        if child["type"] == "split":
            window_id = _first_window(child)
            conn.command(f"[con_id={window_id}] split vertical")
            set_container_layout(conn, window_id, child["layout"])
            _fill_container(conn, child)


# What a neighbour keeps, in percent, when a window grows at its cost.
SMALLEST_SHARE = 10


def size_tiled(conn, tree: dict) -> bool:
    """Gives the windows arranged by arrange_tiled() the shares saved in
    tree. Returns False if that has to wait: neither WM measures what is
    under a fullscreen window, tuicc's own included, and sway even says
    that resizing there worked. i3 doesn't measure a workspace before it
    is shown either.
    """
    if tree["type"] == "window":
        return True
    container = _container_of(conn, tree)
    if container is None:
        return True  # its windows have gone somewhere else meanwhile
    if container.rect.width == 0 or any(con.fullscreen_mode for con in container.workspace().descendants()):
        return False
    _size_container(conn, tree)
    return all([size_tiled(conn, child) for child in tree["children"]])


def _container_of(conn, tree: dict):
    """The container that has exactly tree's children, None if there is
    no such one any more."""
    root = conn.get_tree()
    con = root.find_by_id(int(_first_window(tree)))
    last = root.find_by_id(int(_last_window(tree)))
    if con is None or last is None:
        return None
    above_last = {node.id for node in _ancestors(last)}
    con = next((node for node in _ancestors(con) if node.id in above_last), None)
    return con if con is not None and len(con.nodes) == len(tree["children"]) else None


def _last_window(tree: dict) -> str:
    while tree["type"] == "split":
        tree = tree["children"][-1]
    return tree["window_id"]


def _ancestors(con):
    while con.parent is not None:
        con = con.parent
        yield con


def _size_container(conn, tree: dict) -> None:
    """A window grows and shrinks at the cost of the next one only, and
    not beyond what that one has. So it goes along the row until nothing
    changes, at most once for every window in it."""
    wanted = [child.get("share") for child in tree["children"]]
    if tree["layout"] not in ("splith", "splitv") or not all(wanted):
        return
    side = "right" if tree["layout"] == "splith" else "down"
    for _ in wanted:
        moved = False
        for index in range(len(wanted) - 1):
            con = _container_of(conn, tree)
            if con is None:
                return
            now = [(share_of(node) or 0) * 100 for node in con.nodes]
            step = round(sum(wanted[:index + 1]) / sum(wanted) * 100 - sum(now[:index + 1]))
            step = max(min(step, round(now[index + 1]) - SMALLEST_SHARE), SMALLEST_SHARE - round(now[index]))
            if step == 0:
                continue
            way = "grow" if step > 0 else "shrink"
            reply = conn.command(f"[con_id={con.nodes[index].id}] resize {way} {side} {abs(step)} px or {abs(step)} ppt")
            moved = moved or bool(reply and reply[0].success)
        if not moved:
            return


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
