"""Finds stacks and tab groups in the tree of the WM. sway and i3 both use this
file, because the fields of their trees are the same.
"""


def _leaves_in_order(con) -> list:
    found = []
    for child in con.nodes:
        found += _leaves_in_order(child) if child.nodes else [child]
    return found


def windows_in_order(workspace) -> list[tuple]:
    """(window, its floating container or None) for all windows of a workspace:
    first the tiled ones as on the screen, then the floating ones.

    workspace.leaves() is not used, because it has a different sequence if a
    window of a stack is divided. A floating container can contain more than
    one window.
    """
    windows = [(leaf, None) for leaf in _leaves_in_order(workspace)]
    for container in workspace.floating_nodes:
        windows += [(leaf, container) for leaf in _leaves_in_order(container) or [container]]
    return windows


def tab_info_by_leaf_id(node, group_id=None, group_layout=None, slot_id=None, active=True, out=None) -> dict:
    """{window id: (tab_group_id, tab_group_layout, tab_slot_id, tab_active)}
    for all windows below `node`. For the fields, see model.Window.

    - group: the nearest stack or tab group around the window. If there are
      groups in groups, the outer ones are not reported.
    - slot: the direct child of the group that contains the window. If a
      slot is divided, all its windows have the same slot id.
    - active: node.focus lists the children by their last focus. The first
      one is visible.

    i3 puts each floating window in a container. This is not a group, so no
    special code is necessary.
    """
    if out is None:
        out = {}
    if not node.nodes and not node.floating_nodes:
        # Outside a group, active is False and slot_id is None.
        out[node.id] = (
            group_id, group_layout, slot_id if group_id is not None else None,
            active if group_id is not None else False,
        )
        return out

    if node.layout in ("stacked", "tabbed"):
        active_child_id = node.focus[0] if node.focus else None
        for child in node.nodes:
            tab_info_by_leaf_id(
                child, str(node.id), node.layout, str(child.id), child.id == active_child_id, out
            )
    else:
        for child in node.nodes:
            tab_info_by_leaf_id(child, group_id, group_layout, slot_id, active, out)

    # A floating window is never in a group.
    for child in node.floating_nodes:
        tab_info_by_leaf_id(child, None, None, None, True, out)

    return out
