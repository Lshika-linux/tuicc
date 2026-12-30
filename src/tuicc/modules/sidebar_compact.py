"""Module "Sidebar (compact)": one row for each workspace, with its number and
a dot. It does not show windows.

It is for layouts with a large preview and no space for the full sidebar. It
is a separate module, so that sidebar.py does not need two ways to draw.

Its items are workspaces, the same as in sidebar.py. Thus the selection
works without more code.
"""

import curses

from tuicc.navigation import NavItem
from tuicc.render_utils import draw_box_outline, centered_x, turned_down, wc_truncate
from tuicc.modules.sidebar import shown_as_selected, slot_ids
from tuicc.wm_config_parser import resolve_workspace_target, workspace_display_label

ROW_STEP = 2  # 1 content row + 1 blank spacer row


def _build_slots(ctx):
    """The workspaces to show, see sidebar.slot_ids()."""
    ids = slot_ids(
        ctx.state.regions, ctx.wm_config, ctx.config.total_workspaces,
        ctx.config.workspace_mode, ctx.config.workspace_names,
    )
    # The keys are the names from slot_ids(). An id such as "8" can be the
    # workspace "8:VIII" there, so region.id is not sufficient.
    by_id = {resolve_workspace_target(region.id, ids): region for region in ctx.state.regions}
    return [(ws_id, by_id.get(ws_id)) for ws_id in ids]


def _slot_positions(box, ctx):
    """(workspace id, region, row) for each workspace that fits in the box.
    draw() and nav_items() both use this, so that they always agree.
    """
    x, y, w, h = box
    positions = []
    row = y + 1
    for ws_id, region in _build_slots(ctx):
        if row >= y + h - 1:
            break
        positions.append((ws_id, region, row))
        row += ROW_STEP
    return positions


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    lit_theme = ctx.theme or {}
    # During a search only the workspace the launch goes to stands out,
    # see render.draw_all().
    theme = turned_down(lit_theme) if ctx.search_has_keys else lit_theme

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)
    draw_box_outline(stdscr, y, x, h, w, outer_color, title="WS")

    inner_w = max(w - 2, 0)
    for ws_id, region, row in _slot_positions(box, ctx):
        is_selected = f"sidebar_compact:{ws_id}" == shown_as_selected(ctx, module_name)
        occupied = region is not None and len(region.windows) > 0
        dot = "●" if occupied else "○"
        dot_color = theme.get("accent", 0) if occupied else (theme.get("text", 0) | curses.A_DIM)
        num_color = lit_theme.get("selected", 0) if is_selected else theme.get("text", 0)
        display_id = ws_id if ctx.config.show_workspace_number else workspace_display_label(ws_id)

        content = f"{dot} {display_id}"
        cx = centered_x(x + 1, inner_w, content)

        try:
            stdscr.addstr(row, cx, dot[:inner_w], dot_color)
            stdscr.addstr(row, cx + 2, wc_truncate(display_id, max(inner_w - 2, 0)), num_color | curses.A_BOLD)
        except curses.error:
            pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    x, y, w, h = box
    return [
        NavItem(
            id=f"sidebar_compact:{ws_id}",
            rect=(x + 1, row, max(w - 2, 0), 1),
            focus_target=ws_id,
        )
        for ws_id, region, row in _slot_positions(box, ctx)
    ]