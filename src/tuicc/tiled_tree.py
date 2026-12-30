"""Tiled/stacked/tabbed layout tree — capture, shared by providers/sway.py
and providers/i3.py (same "one shared pure function both providers
import" pattern tab_groups.py already established for the same
underlying reason: sway/i3 share the exact same i3ipc wire protocol and
Con shape, so there's nothing provider-specific about the tree walk
itself, only about which IPC calls surround it).

WMState/Region/Window (model.py) can't represent this at all —
Region.windows is a flat list, deliberately generic across every WM
tuicc might ever support, most of which have no split-tree concept in
the first place. capture_tiled_tree() works with the WM's own raw
i3ipc `Con` tree instead, walked fresh at save time — never cached,
never routed through WMState — exactly the same "read the WM's own IPC
directly, outside the generic Provider contract" precedent
wm_config_parser.py already set for parsing config text.

    Con (raw IPC tree)  -> capture_tiled_tree()  -> plain nested dict
                                                     (winrestore.py saves
                                                      it, [region.tiled])

window_placement.arrange_tiled() turns such a tree back into containers.
list_container_groups()/move_window_to_group() are what the launcher's
"into S1" is made of: one SPECIFIC group among several, which `layout`
can't address but `move window to mark <mark>` can.
"""

import os

from tuicc.tab_groups import tab_info_by_leaf_id, windows_in_order

# {"type": "window", "app_id": str, "window_id": str}  -- a leaf, one real window
# {"type": "split", "layout": "splith"|"splitv"|"stacked"|"tabbed",
#  "children": [Node, ...]}          -- a container, >1 real child
# The children of a splith/splitv also have "share": how much of it is
# theirs, all together 1.

# get_tree() reports a stacked container's own layout as "stacked", but
# the SET command (`layout ...`) only accepts "stacking" for that same
# arrangement — confirmed live, not a typo: `layout stacked` is a hard
# IPC parse error ("Expected 'layout default|tabbed|stacking|splitv|
# splith'..."), `layout stacking` is the real keyword. Every other
# value is spelled identically both ways.
_LAYOUT_SET_KEYWORD = {"stacked": "stacking"}


def _layout_set_keyword(layout: str) -> str:
    return _LAYOUT_SET_KEYWORD.get(layout, layout)


def set_container_layout(conn, window_id: str, layout: str) -> str | None:
    """Groups window_id together with whatever else currently shares its
    parent container into a new (or extended) container of the given
    layout, and returns that container's OWN con id — a stable handle
    the caller can use to address the whole group from then on (move
    it as one unit, or fold a further sibling into it), not just this
    one member.

    Confirmed live (see CLAUDE/NOTES/design-decisions.md
    #append-layout-doesnt-exist-on-sway): `[con_id=X] layout <type>`
    wraps ALL of X's current siblings (not just X) into a brand new
    parent — this is real i3/sway behavior every WM tree tool relies
    on interactively (select several windows, hit the layout keybind),
    not something specific to tuicc's own usage. The command reply
    alone doesn't hand back the new container's id, so this re-queries
    get_tree() and reads window_id's own CURRENT parent id straight
    after — also confirmed live: once a group already exists, a
    window moved onto its workspace auto-joins that same group,
    adopting its established layout, WITHOUT needing this function
    called again.

    Returns None on any failure (the command itself failed, or
    window_id no longer resolves to anything in a fresh tree) — the
    caller's own abort path handles that; this function never raises.
    """
    reply = conn.command(f"[con_id={window_id}] layout {_layout_set_keyword(layout)}")
    if not reply or not reply[0].success:
        return None
    con = conn.get_tree().find_by_id(int(window_id))
    if con is None or con.parent is None:
        return None
    return str(con.parent.id)


def _leaf_app_id(con) -> str:
    """con.app_id (sway's own native Wayland identity) falling back to
    con.window_class (i3's only identity — X11 has no app_id concept
    at all, so this attribute is simply always empty there — and
    sway's own XWayland-backed windows, which also lack a real
    app_id). One shared rule, no per-provider branching needed: sway's
    own _leaf_to_window() already uses this exact same priority
    (providers/sway.py), i3's cons just never have app_id populated so
    they fall through to window_class for free.
    """
    return con.app_id or con.window_class or "unknown"


def capture_tiled_tree(con) -> dict | None:
    """con's tiled windows (con.nodes only, never con.floating_nodes) as a
    plain nested dict, or None if it has none. Layouts are kept as they
    are: a stack that came back as a plain split would be another layout.

    A split with a single child collapses to that child, it looks like
    nothing on the screen.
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
    """How much of its parent con takes up. From the raw reply, because
    i3ipc's own con.percent can hold another field's value."""
    share = con.ipc_data.get("percent")
    return share if isinstance(share, (int, float)) else None


def flatten_leaves(tree: dict) -> list[str]:
    """Every window leaf's own app_id in tree, depth-first left-to-right
    order."""
    if tree["type"] == "window":
        return [tree["app_id"]]
    leaves = []
    for child in tree["children"]:
        leaves.extend(flatten_leaves(child))
    return leaves


def list_container_groups(workspace) -> list[dict]:
    """workspace's stacked/tabbed groups as [{"label": "S1", "container_id":
    "42"}, ...]: "S" for stacked, "T" for tabbed, numbered per kind.

    Which group a window counts to and the order groups are numbered in
    both come from tab_info_by_leaf_id()/windows_in_order(), the same
    source the sidebar's own S1/T1 row labels are built from
    (Region.windows), so "into S1" always means the S1 the sidebar shows.
    That includes groups nested inside splits, the normal case with an
    autotiling daemon running.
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
    """Moves window_id to join container_id specifically — not just
    "whatever's on this workspace" the way set_container_layout()'s own
    grouping does, a real distinction once more than one group can
    exist on the same workspace (S1 vs T1). Marks container_id with a
    fresh, disposable, globally-unique temp mark (pid+counter, same
    uniqueness reasoning MARK_PREFIX gives for tuicc's own self-mark —
    marks must be unique across the whole WM, and multiple tuicc
    instances could be doing this at once), `move window to mark
    <mark>` (confirmed live: joins the marked container directly,
    adopting its layout, with zero WM focus disturbance), then removes
    the mark again — it was only ever needed for this one addressing
    step. Returns whether the actual move succeeded; a failed initial
    mark also returns False (nothing to clean up in that case — the
    mark was never applied). False across the board (mark, move, or
    unmark all no-op safe to skip on an already-gone window) is the
    caller's cue to fall back to `tiled`, not raise.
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
