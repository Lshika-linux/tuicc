"""Puts a window in the place that the user selected: as a tile, in a new stack
or tab group, or floating. It also arranges the windows of a saved layout.

sway.py and i3.py both use this file, because their commands and trees are
the same. To put a window into a group that exists, see
tiled_tree.move_window_to_group().
"""

from tuicc.tiled_tree import move_window_to_group, set_container_layout, share_of
from tuicc.wm_config_parser import bare_workspace_id


def place_tiled(conn, window_id: str, region_id: str, new_group: str | None = None) -> str | None:
    """Put a window on a workspace as a tile, outside all stacks and tab groups
    that are there.

    If new_group is "stacked" or "tabbed", the window becomes the only
    member of a new group, and the result is the id of that group.

    `layout stacking` changes all windows of the container, so the window
    first gets its own container (`split vertical`). This is not necessary
    for an only child, because `split` then changes its parent. See
    CLAUDE/NOTES/design-decisions.md#tile-of-its-own.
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
    """Arrange open windows on a workspace as in `tree` (see tiled_tree.py,
    each leaf has a window_id). Other windows there and the focus do not
    change. Return True if the sizes are also correct, see size_tiled().

    This works from the outer containers to the inner ones, because a
    container cannot be empty. First, one window of each branch is put in
    place. Then each of them is divided again. See
    CLAUDE/NOTES/design-decisions.md#session-restore-replay.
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
    """Set the sizes that are saved in `tree`. Call arrange_tiled() first.

    Return False if this must wait. A WM does not calculate the sizes below
    a fullscreen window, and i3 also not on a workspace that was never
    visible. sway reports success in this case.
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
    """The container that has the same children as `tree`, or None."""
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
    """Move a window out of the stacks and tab groups around it.

    `move container to workspace` puts the window next to the last focused
    window, which can be in a group. There is no command for "next to this
    group". The tree is read again after each step, because one step too
    many can move the window to a different output.

    Return False if this did not work.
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
    """The outermost group around `con` that contains other windows, or None. A
    group that contains only `con` is its own (`workspace_layout tabbed`).
    """
    found = None
    node = con.parent
    while node is not None and node.type in ("con", "workspace"):
        if node.layout in ("stacked", "tabbed") and len(node.leaves()) > 1:
            found = node
        node = node.parent
    return found


def _way_out(group) -> str:
    """The direction that moves a window out of `group` and next to it. It must
    not point to a container, because the window would then go into that
    container.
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
    """Give the focus to next_window and then to tuicc. When tuicc hides, the
    WM gives the focus to the window that had it before.

    This is one command, so the user does not see it. A window below a
    fullscreen window cannot have the focus, so tuicc is not fullscreen for
    a moment. The WM then also calculates the layout, see
    CLAUDE/NOTES/wm-quirks.md#fullscreen-suppresses-layout.

    `leaving` means that next_window moves to a different workspace after
    this. It is floating while it has the focus. If not, sway also remembers
    the containers around it, and the wrong window gets the focus here.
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
    """Make a window floating on a workspace. rect is 0..1 of that workspace.

    When a floating window gets a position, sway moves it to the visible
    workspace of its output. Thus both commands end with a move back to
    region_id. `absolute` is necessary, because `move position` starts from
    the workspace in sway but from the output in i3. See
    CLAUDE/NOTES/design-decisions.md#floating-enable-workspace-reparenting.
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
