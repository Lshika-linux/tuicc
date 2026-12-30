"""Sidebar module: a list of workspaces with their windows. An empty workspace
is one row.

The list scrolls with the selection, see _visible_slot_range(). The slots
have different heights, so windowed_list.py cannot be used here. The scroll
position is not stored: each frame calculates it from the selection. There
is an item for the first hidden slot on each side, so that Tab can move to
it.
"""

import curses
import time

from tuicc.navigation import NavItem, LAST_ITEM_QUERY
from tuicc.render_utils import draw_box_outline, display_width, wc_truncate, marquee_text, turned_down
from tuicc.title_condense import condense_title
from tuicc.wm_config_parser import resolve_workspace_target, workspace_display_label
from tuicc.modules.launcher import placement_mode_display


def _grouped_window_rows(windows, cfg):
    """Make one row from windows that would look the same, with a count.

    With many equal windows ("kitty ~"), the list would otherwise use the
    full height. Windows with a different detail keep their own row.

    Windows are only counted together if they are in the same stack or tab
    group. The rows of a group are next to each other, and groups come
    before the other windows. Each group has a label: "S1", "S2" for stacks,
    "T1", "T2" for tabs.

    Return [(app_id, detail, count, group_label), ...]. group_label is None
    if the window is in no group.
    """
    groups = {}
    order = []
    for window in windows:
        key = (window.app_id, condense_title(window.app_id, window.title, cfg), window.tab_group_id)
        if key not in groups:
            groups[key] = {"count": 0, "layout": window.tab_group_layout, "group_id": window.tab_group_id}
            order.append(key)
        groups[key]["count"] += 1

    group_labels = {}
    group_seen_order = []
    counters = {"stacked": 0, "tabbed": 0}
    for key in order:
        gid = groups[key]["group_id"]
        if gid is not None and gid not in group_labels:
            layout = groups[key]["layout"]
            counters[layout] += 1
            letter = "S" if layout == "stacked" else "T"
            # No brackets here, because the preview uses "[K-1]" for
            # windows.
            group_labels[gid] = f"{letter}{counters[layout]}"
            group_seen_order.append(gid)

    group_rank = {gid: i for i, gid in enumerate(group_seen_order)}

    def sort_key(key):
        gid = groups[key]["group_id"]
        # (0, rank) sorts every grouped row before any ungrouped row
        # (1, 0); sorted() is stable, so rows sharing a rank (same
        # group, or all the ungrouped ones together) keep their
        # original first-seen relative order.
        return (0, group_rank[gid]) if gid is not None else (1, 0)

    rows = []
    for key in sorted(order, key=sort_key):
        app_id, detail, _group_id = key
        info = groups[key]
        rows.append((app_id, detail, info["count"], group_labels.get(info["group_id"])))
    return rows


def _slot_height(region, cfg, preview_count=0):
    base = 2 if region is None else 2 + len(_grouped_window_rows(region.windows, cfg))
    return base + preview_count


def _preview_apps_for(ctx, ws_id) -> list[str]:
    """A row for each window that the slot expanded in the Sessions box
    would open on this workspace, [] if none would. Like the rows of the
    windows that are there: "T1 kitty ×2"."""
    windows = (ctx.winrestore_preview or {}).get(ws_id, [])
    return [
        (f"{group_label} " if group_label else "") + app + (f" ×{count}" if count > 1 else "")
        for app, _detail, count, group_label in _grouped_window_rows(windows, ctx.config)
    ]


def slot_ids(regions, wm_config, total_workspaces, workspace_mode="autodetect", manual_workspace_names=None) -> list[str]:
    """The ids of all workspaces to show, in sequence, with no duplicates.

    The list comes from the first source that applies:
    - workspace_mode="manual": manual_workspace_names from the config.
    - The names in the config of the WM, see wm_config_parser.py.
    - The numbers "1" to total_workspaces.

    A workspace that exists but is not in the list is added at the end, so
    no workspace is hidden. See
    CLAUDE/NOTES/design-decisions.md#workspace-config-parsing.
    """
    if workspace_mode == "manual" and manual_workspace_names:
        ids = list(manual_workspace_names)
    elif wm_config is not None and wm_config.workspace_names:
        ids = list(wm_config.workspace_names)
    else:
        ids = [str(n) for n in range(1, total_workspaces + 1)]
    seen = set(ids)
    for region in regions:
        # A region.id is only the number. Find its full name ("8" ->
        # "8:VIII"), or the workspace is shown two times. See
        # wm_config_parser.resolve_workspace_target().
        resolved = resolve_workspace_target(region.id, ids)
        if resolved not in seen:
            seen.add(resolved)
            ids.append(resolved)
    return ids


def _build_slots(ctx):
    """A list of (workspace_id, region_or_None) for all slots, see slot_ids().
    """
    ids = slot_ids(
        ctx.state.regions, ctx.wm_config, ctx.config.total_workspaces,
        ctx.config.workspace_mode, ctx.config.workspace_names,
    )
    # The key is the full name, the same as in slot_ids().
    by_id = {resolve_workspace_target(region.id, ids): region for region in ctx.state.regions}
    return [(ws_id, by_id.get(ws_id)) for ws_id in ids]


def shown_as_selected(ctx, module_name) -> str | None:
    """The item to mark as the selected one. During a search that is the
    workspace the launch goes to, not what was selected before."""
    if ctx.typing_mode and ctx.focus_id is not None:
        return f"{module_name}:{ctx.focus_id}"
    return ctx.selected_id


def _selected_slot_index(slots, selected_id) -> int | None:
    """The index of the selected slot, or None if the selection is in a
    different module.

    LAST_ITEM_QUERY gives the last slot: main.py uses it when Shift+Tab
    enters the sidebar from below, see navigation.py.
    """
    if selected_id == LAST_ITEM_QUERY:
        return len(slots) - 1 if slots else None
    for i, (ws_id, _region) in enumerate(slots):
        if f"sidebar:{ws_id}" == selected_id:
            return i
    return None


def _visible_slot_range(heights: list[int], selected_index: int | None, available_rows: int) -> tuple[int, int]:
    """The slots to draw: (start, end), where end is not included.

    The range must contain selected_index and must fit in available_rows.
    The heights of the slots are different, see _slot_height().

    First the range grows up from the selected slot, then down if there is
    space. Thus a slot that comes into view is at the bottom, the same as in
    windowed_list.window_start().

    If one slot is higher than the box, the result is only that slot, and
    its end is cut.
    """
    n = len(heights)
    if n == 0:
        return 0, 0
    if selected_index is None:
        selected_index = 0
    selected_index = max(0, min(selected_index, n - 1))

    start = selected_index
    end = selected_index + 1
    total = heights[selected_index]
    while start > 0 and total + heights[start - 1] <= available_rows:
        start -= 1
        total += heights[start]
    while end < n and total + heights[end] <= available_rows:
        total += heights[end]
        end += 1
    return start, end


def shift_workspace_id(current_id, ids: list[str], delta: int):
    """The workspace that is `delta` steps from current_id. After the last
    comes the first.

    PgUp/PgDn use this to move the target of the launcher. If current_id is
    None or not in the list, the result is the first workspace (delta=+1) or
    the last (delta=-1).
    """
    if not ids:
        return current_id
    try:
        index = ids.index(current_id)
    except ValueError:
        index = -1 if delta >= 0 else 0
    new_index = (index + delta) % len(ids)
    return ids[new_index]


def _slot_data(ctx):
    """(ws_id, region, preview_apps, height) for all slots.

    draw() and nav_items() both use this, so that their positions agree.
    """
    data = []
    for ws_id, region in _build_slots(ctx):
        preview_apps = _preview_apps_for(ctx, ws_id)
        data.append((ws_id, region, preview_apps, _slot_height(region, ctx.config, len(preview_apps))))
    return data


def _hidden_summary(slots, indices) -> str:
    """The text "+N ws, +M win" for hidden slots, or "" if there are none.

    It also counts the windows, because one hidden workspace can have many.
    """
    indices = list(indices)
    if not indices:
        return ""
    ws_count = len(indices)
    win_count = sum(len(slots[i][1].windows) for i in indices if slots[i][1] is not None)
    return f"+{ws_count} ws, +{win_count} win" if win_count else f"+{ws_count} ws"


def _themes(ctx):
    """(theme, lit_theme). During a search the second one is only for the
    workspace the launch goes to, the rest steps back like the modules
    around it, see render.draw_all()."""
    lit_theme = ctx.theme or {}
    if ctx.question_has_keys:
        return turned_down(lit_theme), turned_down(lit_theme)
    return turned_down(lit_theme) if ctx.search_has_keys else lit_theme, lit_theme


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme, lit_theme = _themes(ctx)
    now = time.time()  # the clock for marquee_text()

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)

    slots = _slot_data(ctx)
    heights = [s[3] for s in slots]
    selected_id = shown_as_selected(ctx, module_name)
    selected_index = _selected_slot_index([(s[0], s[1]) for s in slots], selected_id)
    start, end = _visible_slot_range(heights, selected_index, max(h - 2, 0))

    # Only the title. draw_hidden_indicators() adds the count of hidden
    # slots later in this frame.
    draw_box_outline(stdscr, y, x, h, w, outer_color, title="Workspaces")

    item_y = y + 1
    for ws_id, region, preview_apps, item_h in slots[start:end]:
        is_selected = f"sidebar:{ws_id}" == selected_id
        border_color = lit_theme.get("selected", 0) if is_selected else theme.get("border", 0)
        text_color = theme.get("text", 0)
        urgent_color = theme.get("urgent", 0)

        draw_box_outline(stdscr, item_y, x + 1, item_h, w - 2, border_color)

        # While the user types in the launcher, this shows the workspace
        # where the app will open.
        is_launch_target = ctx.typing_mode and ctx.focus_id == ws_id
        display_id = ws_id if ctx.config.show_workspace_number else workspace_display_label(ws_id)
        if is_launch_target:
            # The placement mode of the launcher, see
            # CLAUDE/NOTES/design-decisions.md#launcher-placement-mode. The
            # launcher box shows the keys that move the target.
            mode_text = placement_mode_display(ctx.launcher_placement_mode)
            label = f" {display_id} - launching here [{mode_text}] "
            label_color = lit_theme.get("accent", 0) | curses.A_BOLD
        else:
            label = f" {display_id} "
            label_color = text_color
        try:
            stdscr.addstr(item_y, x + 2, wc_truncate(label, max(w - 4, 0)), label_color)
        except curses.error:
            pass

        existing_count = 0
        if region is not None:
            # Windows that look the same share one row, see
            # _grouped_window_rows().
            grouped = _grouped_window_rows(region.windows, ctx.config)
            for i, (app, detail, count, group_label) in enumerate(grouped):
                app_label = f"{app} ×{count}" if count > 1 else app
                available = max(w - 4, 0)

                try:
                    cx = x + 2
                    if group_label:
                        # The label of the stack or tab group ("S1", "T2").
                        # It is dim and before the name of the app, so it
                        # needs its own addstr().
                        prefix_chunk = wc_truncate(f"{group_label} ", available)
                        stdscr.addstr(item_y + 1 + i, cx, prefix_chunk, text_color | curses.A_DIM)
                        cx += display_width(prefix_chunk)

                    chunk = wc_truncate(app_label, max(available - (cx - (x + 2)), 0))
                    stdscr.addstr(item_y + 1 + i, cx, chunk, text_color | curses.A_BOLD)
                    cx += display_width(chunk)
                    # `end` is already the end of the slot range.
                    row_end = x + 2 + available
                    if detail and cx + 1 < row_end:
                        # Only the detail scrolls, the name of the app
                        # stays. The -1 is the space before the detail.
                        detail_w = max(row_end - cx - 1, 0)
                        scrolled = marquee_text(detail, detail_w, now)
                        stdscr.addstr(item_y + 1 + i, cx, f" {scrolled}", text_color | curses.A_DIM)
                except curses.error:
                    pass
            existing_count = len(grouped)

        # The apps that a saved layout would open on this workspace. They do
        # not exist yet, so they are urgent and come after the windows.
        for i, app in enumerate(preview_apps):
            try:
                stdscr.addstr(item_y + 1 + existing_count + i, x + 2, wc_truncate(app, max(w - 4, 0)), urgent_color)
            except curses.error:
                pass

        item_y += item_h


def _fitting_title(base: str, indicator: str, w: int) -> str:
    """The best title that fits in w columns.

    This is "base indicator", or only the indicator, or only the base. The
    indicator is more important, because the user knows what the box is.
    """
    available = max(w - 2, 0)
    for candidate in (f"{base} {indicator}".strip(), indicator, base):
        if candidate and display_width(f" {candidate} ") < available:
            return candidate
    return base


def _right_aligned_overlay_col(x: int, w: int, text: str, min_left_col: int) -> int | None:
    """The column where text at the right end of the border starts.

    One dash stays before the corner. If the text would start before
    min_left_col, the result is None.
    """
    col = x + w - 1 - display_width(text) - 1
    return col if col > min_left_col else None


def draw_hidden_indicators(stdscr, box, ctx, module_name):
    """Write "+N ws, +M win" on the border where slots are hidden.

    main.py calls this after draw_all(). A box can share its top or bottom
    row with the box next to it, and the module that draws last overwrites
    that row. See
    CLAUDE/NOTES/design-decisions.md#sidebar-hidden-content-indicator.

    The top row is drawn again as a full title, see _fitting_title(). The
    bottom row can contain the title of the box below, so only the text is
    written there, at the right end.
    """
    x, y, w, h = box
    theme, _lit_theme = _themes(ctx)

    slots = _slot_data(ctx)
    heights = [s[3] for s in slots]
    selected_index = _selected_slot_index([(s[0], s[1]) for s in slots], shown_as_selected(ctx, module_name))
    start, end = _visible_slot_range(heights, selected_index, max(h - 2, 0))

    above_summary = _hidden_summary(slots, range(0, start))
    below_summary = _hidden_summary(slots, range(end, len(slots)))
    if not above_summary and not below_summary:
        return

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)

    if above_summary:
        title = _fitting_title("Workspaces", above_summary, w)
        draw_box_outline(stdscr, y, x, h, w, outer_color, title=title)

    if below_summary:
        text = f" {below_summary} "
        # Keep the left half of the row (a minimum of 12 columns) free for
        # the title of the box below. The length of that title is not known
        # here, so a very long one can still be overwritten.
        min_left_col = x + max(w // 2, 12)
        col = _right_aligned_overlay_col(x, w, text, min_left_col)
        if col is not None:
            try:
                stdscr.addstr(y + h - 1, col, text, outer_color)
            except curses.error:
                pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    x, y, w, h = box

    slots = _slot_data(ctx)
    heights = [s[3] for s in slots]
    selected_index = _selected_slot_index([(s[0], s[1]) for s in slots], shown_as_selected(ctx, module_name))
    start, end = _visible_slot_range(heights, selected_index, max(h - 2, 0))

    items = []
    item_y = y + 1
    rects = {}  # ws_id -> rect, so the peek items below can reuse the boundary slots' own
    for ws_id, _region, _preview_apps, item_h in slots[start:end]:
        # This must be the same height as in draw(). If not, all items below
        # have an incorrect position.
        rect = (x + 1, item_y, w - 2, item_h)
        rects[ws_id] = rect
        items.append(NavItem(id=f"sidebar:{ws_id}", rect=rect, focus_target=ws_id))
        item_y += item_h

    # One item for the first hidden slot on each side. It has the position
    # of the visible slot next to it. When Tab selects it, the next frame
    # scrolls to it.
    if start > 0:
        before_ws_id = slots[start - 1][0]
        items.insert(0, NavItem(id=f"sidebar:{before_ws_id}", rect=rects[slots[start][0]], focus_target=before_ws_id))
    if end < len(slots):
        after_ws_id = slots[end][0]
        items.append(NavItem(id=f"sidebar:{after_ws_id}", rect=rects[slots[end - 1][0]], focus_target=after_ws_id))

    return items
