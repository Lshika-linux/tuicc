"""The tree of tiled windows: read it, and put a window into a group. sway and
i3 both use this file, because their trees are the same.

model.py does not contain this tree, because most other WMs do not have one.
capture_tiled_tree() reads the raw tree of the WM when the user saves a
layout, and winrestore.py writes it to a file.
window_placement.arrange_tiled() makes the containers again.
"""

import os

from tuicc.tab_groups import tab_info_by_leaf_id, windows_in_order

# {"type": "window", "app_id": str, "window_id": str}: one window
# {"type": "split", "layout": "splith"|"splitv"|"stacked"|"tabbed",
#  "children": [Node, ...]}: a container with more than one child
# The children of a splith/splitv also have "share": their part of the
# container. The sum is 1.

# The tree says "stacked", but the command must be `layout stacking`. All
# other names are the same.
_LAYOUT_SET_KEYWORD = {"stacked": "stacking"}


def _layout_set_keyword(layout: str) -> str:
    return _LAYOUT_SET_KEYWORD.get(layout, layout)


def set_container_layout(conn, window_id: str, layout: str) -> str | None:
    """Put a window and all other windows of its container into a new
    container, and return the id of that container.

    `layout <type>` of the WM always changes all windows of the container,
    not only one. The reply does not contain the id, so the tree is read
    again. A window that moves to this workspace later goes into the same
    group. See
    CLAUDE/NOTES/design-decisions.md#append-layout-doesnt-exist-on-sway.

    If this fails, the result is None.
    """
    reply = conn.command(f"[con_id={window_id}] layout {_layout_set_keyword(layout)}")
    if not reply or not reply[0].success:
        return None
    con = conn.get_tree().find_by_id(int(window_id))
    if con is None or con.parent is None:
        return None
    return str(con.parent.id)


def _leaf_app_id(con) -> str:
    """The app_id of a window, or its window_class. Windows on i3 and XWayland
    windows on sway have no app_id.
    """
    return con.app_id or con.window_class or "unknown"


def capture_tiled_tree(con) -> dict | None:
    """Make a dict from the tiled windows of a container, or None if there are
    none.

    The layouts stay as they are. A split with only one child is replaced by
    the child, because it is not visible.
    """
    children = []
    for child in con.nodes:
        node = capture_tiled_tree(child)
        if node is not None:
            children.append((node, share_of(child)))
    if not con.nodes:
        app_id = _leaf_app_id(con)
        if not app_id or app_id == "unknown":
            return None
        return {"type": "window", "app_id": app_id, "window_id": str(con.id)}
    if not children:
        return None
    if len(children) == 1:
        return children[0][0]
    total = sum(share or 0 for _, share in children)
    if con.layout in ("splith", "splitv") and total and all(share for _, share in children):
        for node, share in children:
            node["share"] = round(share / total, 3)
    return {"type": "split", "layout": con.layout, "children": [node for node, _ in children]}


def share_of(con) -> float | None:
    """The part of its parent that a container uses. This comes from the raw
    reply, because con.percent of i3ipc can contain an incorrect value.
    """
    share = con.ipc_data.get("percent")
    return share if isinstance(share, (int, float)) else None


def flatten_leaves(tree: dict) -> list[str]:
    """The app_id of each window in the tree, from left to right."""
    if tree["type"] == "window":
        return [tree["app_id"]]
    leaves = []
    for child in tree["children"]:
        leaves.extend(flatten_leaves(child))
    return leaves


def list_container_groups(workspace) -> list[dict]:
    """The stacks and tab groups of a workspace: [{"label": "S1",
    "container_id": "42"}, ...].

    "S" is a stack, "T" is a tab group. The numbers are the same as in the
    sidebar, because both use tab_info_by_leaf_id() and windows_in_order().
    Groups inside splits are also in the list.
    """
    tab_info = tab_info_by_leaf_id(workspace)
    counters = {"stacked": 0, "tabbed": 0}
    prefixes = {"stacked": "S", "tabbed": "T"}
    groups = {}
    for leaf, _container in windows_in_order(workspace):
        group_id, layout, _slot_id, _active = tab_info[leaf.id]
        if group_id is None or group_id in groups:
            continue
        counters[layout] += 1
        groups[group_id] = f"{prefixes[layout]}{counters[layout]}"
    return [{"label": label, "container_id": group_id} for group_id, label in groups.items()]


_group_mark_counter = 0


def move_window_to_group(conn, window_id: str, container_id: str) -> bool:
    """Put a window into one group.

    The group gets a temporary mark, the window moves to the mark, and the
    mark is removed. The focus does not change. A mark must be unique in the
    WM, so it contains the pid and a number.

    Return False if this fails. The caller then uses "tiled".
    """
    global _group_mark_counter
    _group_mark_counter += 1
    mark = f"_tuicc_group_target_{os.getpid()}_{_group_mark_counter}"
    mark_reply = conn.command(f"[con_id={container_id}] mark --add {mark}")
    if not mark_reply or not mark_reply[0].success:
        return False
    move_reply = conn.command(f"[con_id={window_id}] floating disable, move window to mark {mark}")
    conn.command(f"[con_id={container_id}] unmark {mark}")
    return bool(move_reply) and all(r.success for r in move_reply)
