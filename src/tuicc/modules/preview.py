"""Preview module: shows the windows of the selected workspace. Each window is
a box at its relative position.

The boxes can overlap, because floating windows can be above other windows.

All windows of a stack or of tabs have the same rect (Window.tab_group_id).
Thus such a group is drawn differently: a list of thin title bars for a
stack, a tab strip for tabs. The active slot of the group also gets a box
with its content. See _group_tiled_windows() and _place_tab_group().
"""

import curses

from tuicc.keybinds import key_label
from tuicc.navigation import NavItem, module_of_item
from tuicc.render_utils import draw_box_outline, draw_corner_marks, draw_filled_box, draw_centered_lines, centered_x, display_width, wc_truncate, wrap_text
from tuicc.title_condense import condense_title
from tuicc.wm_config_parser import resolve_workspace_target, workspace_display_label


def _resolved_target_id(ctx):
    """The id of the workspace that the preview shows, as its full name.

    This is ctx.focus_id, or the focused workspace if focus_id is not set.
    draw() also uses it as the label of a workspace that does not exist yet.
    """
    target_id = ctx.focus_id if ctx.focus_id is not None else ctx.state.focused_region_id
    if target_id is None:
        return None
    names = ctx.wm_config.workspace_names if ctx.wm_config is not None else None
    return resolve_workspace_target(target_id, names)


def _focused_region(ctx):
    """The region that draw() and nav_items() show, or None.

    region.id is only the number of the workspace, but the target can be a
    full "N:Name". Thus both sides are changed into the full name before the
    comparison. If they are not, a workspace with a name looks empty.
    """
    target_id = _resolved_target_id(ctx)
    if target_id is None:
        return None
    names = ctx.wm_config.workspace_names if ctx.wm_config is not None else None
    for region in ctx.state.regions:
        if resolve_workspace_target(region.id, names) == target_id:
            return region
    return None


def _broken_to_fit(footer, width):
    """The footer's lines, those too long for the box broken between two
    keys (three spaces apart)."""
    if not footer:
        return footer
    lines = []
    for text, color in footer:
        line = ""
        for key in text.split("   "):
            longer = f"{line}   {key}" if line else key
            if line and display_width(longer) > width:
                lines.append((line, color))
                longer = key
            line = longer
        lines.append((line, color))
    return lines


def has_room_for_question(box) -> bool:
    """box: None if the preview isn't in the layout."""
    return box is not None and box[2] >= 30 and box[3] >= 8


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme = ctx.theme or {}

    is_active = module_name == ctx.active_module
    showing_preview = ctx.selected_item is not None and (
        ctx.selected_item.preview_text is not None
        or ctx.selected_item.preview_data is not None
    )

    # Write spaces on the full inner area in each frame. stdscr.erase() does
    # not always remove the second half of a wide character, and a part of
    # an emoji can stay on the screen. See
    # CLAUDE/NOTES/design-decisions.md#rwb-wide-character-corruption.
    draw_filled_box(stdscr, y + 1, x + 1, h - 2, w - 2, 0)

    # An urgent preview (NavItem.preview_urgent) has an urgent border. This
    # is more important than the color of the selection.
    if showing_preview and ctx.selected_item.preview_urgent:
        outer_color = theme.get("urgent", 0)
    elif is_active or ctx.question_box == module_name:
        outer_color = theme.get("border_selected", 0)
    else:
        outer_color = theme.get("border", 0)

    # Only the corners of the box are drawn, because no other line is near
    # it. The arms are longer than on a window, because the box is large.
    draw_corner_marks(stdscr, y, x, h, w, outer_color, arm=2)

    if showing_preview:
        footer = _broken_to_fit(ctx.selected_item.preview_footer, w - 4)

        # There can be three areas, from top to bottom:
        # - preview_data: the module that owns the item draws it, see
        #   render.PREVIEW_RENDERERS. This file does not know what it
        #   contains.
        # - preview_text: centered text.
        # - preview_footer: a box with the keys that the user can press. An
        #   area that is not there takes no space.
        content_y = y
        content_h = h
        # At most half of a small box, the keys are not all there is to say.
        footer_h = min(len(footer) + 2, max(h // 2, 3), h) if footer else 0
        if ctx.selected_item.preview_data is not None:
            owner = module_of_item(ctx.selected_item)
            renderer = ctx.preview_renderers.get(owner)
            if renderer is not None:
                used_h = renderer(stdscr, (x, content_y, w, content_h - footer_h), ctx.selected_item.preview_data, theme)
                content_y += used_h
                content_h -= used_h

        if footer:
            # The footer has its own box, so that the user does not read the
            # keys as part of the text above. It is always in the urgent
            # color.
            text_h = content_h - footer_h
            if text_h > 0:
                draw_centered_lines(stdscr, (x, content_y, w, text_h), ctx.selected_item.preview_text)
            footer_y = content_y + text_h
            draw_box_outline(stdscr, footer_y, x, footer_h, w, theme.get("urgent", 0))
            draw_centered_lines(stdscr, (x, footer_y, w, footer_h), footer)
        else:
            draw_centered_lines(stdscr, (x, content_y, w, content_h), ctx.selected_item.preview_text)
        return

    _draw_workspace(stdscr, box, ctx)

    if ctx.launcher_target_name is not None:
        # A search shows the workspace while the user picks it. The keys
        # for that are on the border, next to its name.
        keys = ctx.config.keybinds
        previous, following = key_label(keys["launcher_previous_workspace"]), key_label(keys["launcher_next_workspace"])
        heading = wc_truncate(f" {previous} {ctx.launcher_target_name} {following} ", w - 2)
        try:
            stdscr.addstr(y, centered_x(x, w, heading), heading, theme.get("accent", 0) | curses.A_BOLD)
        except curses.error:
            pass


def _draw_workspace(stdscr, box, ctx):
    x, y, w, h = box
    theme = ctx.theme or {}

    focused_region = _focused_region(ctx)

    # focused_region is None if the workspace does not exist yet. For the
    # user this is the same as an empty workspace.
    tiled = [win for win in focused_region.windows if not win.floating] if focused_region else []
    floating = [win for win in focused_region.windows if win.floating] if focused_region else []

    if not tiled and not floating:
        # An empty workspace: a dim dashed box and a short text. The line is
        # dashed because a solid box would look like a window.
        dim = theme.get("text", 0) | curses.A_DIM
        # Draw the text first. draw_centered_lines() writes spaces on the
        # full area and would delete the outline. The workspace id can be
        # None here, and then there is no label.
        target_id = _resolved_target_id(ctx)
        if target_id is not None and not ctx.config.show_workspace_number:
            target_id = workspace_display_label(target_id)
        draw_centered_lines(stdscr, (x, y, w, h), [(f"WS {target_id}", dim), ("empty *crickets*", dim)])
        _draw_dashed_outline(stdscr, y + 1, x + 1, h - 2, w - 2, dim)
        return

    # All tiled windows are placed together, because only then is the space
    # between them always the same, see _layout_tiled_windows(). A floating
    # window is placed alone and can overlap the others.
    tiled_rects, too_small_groups, tab_group_bars, group_frames, group_active_ids = _layout_tiled_windows(tiled, x, y, w, h, ctx.config)

    # One outline for each stack or tab group, around its bars and its
    # content. It has the normal border color. Accent is only for floating
    # windows, and white is for the active window of the group.
    for gx, gy, gw, gh in group_frames:
        draw_box_outline(stdscr, gy, gx, gh, gw, theme.get("border", 0))

    tiled_by_id = {window.id: window for window in tiled}
    for window_id, (win_x, win_y, win_w, win_h) in tiled_rects.items():
        window = tiled_by_id[window_id]
        is_selected = f"preview:{window.id}" == ctx.selected_id
        if is_selected:
            border_color = theme.get("selected", 0)
        elif window_id in group_active_ids:
            border_color = theme.get("border_selected", 0)
        else:
            border_color = theme.get("border", 0)
        _draw_window(stdscr, window, win_x, win_y, win_w, win_h, border_color, theme.get("text", 0), ctx.config)

    # The title bars or tabs of a group, see _place_tab_group().
    for member, (bar_x, bar_y, bar_w, bar_h), is_active, corner_label in _bars_to_draw(tab_group_bars, ctx.selected_id):
        is_selected = f"preview:{member.id}" == ctx.selected_id
        _draw_tab_bar(stdscr, member, bar_x, bar_y, bar_w, bar_h, is_active, is_selected, corner_label, theme, ctx.config)

    for window in floating:
        is_selected = f"preview:{window.id}" == ctx.selected_id
        color = theme.get("selected", 0) if is_selected else theme.get("accent", 0)
        win_x, win_y, win_w, win_h = _window_screen_rect(window, x, y, w, h)
        if _detail_tier(win_w, win_h) == "none":
            # A floating window has no group, so its own rect is the group.
            too_small_groups.append((win_x, win_y, win_w, win_h, [window]))
        else:
            clamp = _clamped_edges(window, x, y, w, h)
            _draw_window(stdscr, window, win_x, win_y, win_w, win_h, color, color, ctx.config, filled=True, clamp=clamp)

    # Windows that are too small to draw are shown as one dashed box for
    # each group. The box has the size of the full area of these windows,
    # see _layout_tiled_windows(). An empty area would look like an error.
    # The windows can still be selected.
    if too_small_groups:
        urgent_color = theme.get("urgent", 0)
        for gx, gy, gw, gh, _members in too_small_groups:
            _draw_dashed_outline(stdscr, gy, gx, gh, gw, urgent_color)

        # One number for the full preview, at the bottom right.
        total_count = sum(len(members) for _gx, _gy, _gw, _gh, members in too_small_groups)
        message = wc_truncate(f"+{total_count} window{'s' if total_count != 1 else ''}, too small", w - 4)
        try:
            stdscr.addstr(y + h - 1, x + w - display_width(message) - 2, message, urgent_color)
        except curses.error:
            pass


def _window_label(window, cfg):
    """The label of a window: "[app_id] detail", for example "[kitty] htop". If
    the title adds nothing to the name of the app, it is only the app_id.
    The caller cuts it to the width of the box. See title_condense.py.
    """
    detail = condense_title(window.app_id, window.title, cfg)
    if detail and detail.lower() != window.app_id.lower():
        return f"[{window.app_id}] {detail}"
    return window.app_id


def _corner_label(window, cfg=None):
    """The short label for a corner: "[K]" for kitty. If the app_id is empty,
    it is "[?]".

    If `cfg` is given and the title has a detail, the label also has the
    first letter of the detail: "[K-h]" for kitty with htop. This helps when
    a tab strip has more than one kitty. _group_corner_labels() makes labels
    different if they are still the same.
    """
    app_id = window.app_id or ""
    letter = app_id[0].upper() if app_id else "?"
    if cfg is not None:
        detail = condense_title(window.app_id, window.title, cfg)
        if detail and detail.lower() != window.app_id.lower():
            return f"[{letter}-{detail[0].lower()}]"
    return f"[{letter}]"


def _group_corner_labels(members, cfg):
    """One short label for each member of a group.

    If two members have the same label, they get numbers: "[K-1]", "[K-2]".
    Labels that are already different do not change. Only the members of
    this group are compared, because a number that depends on a different
    part of the screen would tell the user nothing.
    """
    preferred = {m.id: _corner_label(m, cfg) for m in members}
    counts = {}
    for label in preferred.values():
        counts[label] = counts.get(label, 0) + 1

    labels = {}
    seen_per_letter = {}
    for m in members:
        label = preferred[m.id]
        if counts[label] > 1:
            app_id = m.app_id or ""
            letter = app_id[0].upper() if app_id else "?"
            seen_per_letter[letter] = seen_per_letter.get(letter, 0) + 1
            label = f"[{letter}-{seen_per_letter[letter]}]"
        labels[m.id] = label
    return labels


class _TabGroupUnit:
    """One leaf of the partition tree that represents a full stack or tab
    group.

    All members of a group have the same rect, so _partition_windows() needs
    one unit in place of them. It uses only `.rect`.

    `slots` is a list of lists of windows. Each slot is one direct child of
    the container and has one title bar or tab. A slot usually has one
    window. It has more if the user splits a window inside the stack, see
    tab_groups.tab_info_by_leaf_id().
    """

    def __init__(self, group_id, layout):
        self.group_id = group_id
        self.layout = layout
        self.slots = []
        self.rect = None


def _bounding_rect(windows):
    """The smallest rect around all of these windows."""
    left = min(w.rect[0] for w in windows)
    top = min(w.rect[1] for w in windows)
    right = max(w.rect[0] + w.rect[2] for w in windows)
    bottom = max(w.rect[1] + w.rect[3] for w in windows)
    return (left, top, right - left, bottom - top)


def _group_tiled_windows(windows):
    """Replace the windows of each stack or tab group with one _TabGroupUnit.

    All members have the same rect, so _partition_windows() cannot find a
    line between them. Without this function, their boxes are all drawn at
    the same position.

    A group with only one slot is not replaced. Its windows, if there is
    more than one, have different rects and are a normal split.
    """
    # The tests use simple objects that have no tab_group_id. A window
    # without it is in no group.
    slot_windows = {}
    slot_order = {}
    for window in windows:
        gid = getattr(window, "tab_group_id", None)
        if gid is None:
            continue
        sid = getattr(window, "tab_slot_id", None)
        key = (gid, sid)
        if key not in slot_windows:
            slot_windows[key] = []
            slot_order.setdefault(gid, []).append(sid)
        slot_windows[key].append(window)

    real_groups = {gid for gid, sids in slot_order.items() if len(sids) >= 2}

    units = []
    group_units = {}
    for window in windows:
        gid = getattr(window, "tab_group_id", None)
        if gid not in real_groups:
            units.append(window)
            continue
        if gid in group_units:
            continue  # the unit below already contains this slot
        unit = _TabGroupUnit(gid, window.tab_group_layout)
        unit.slots = [slot_windows[(gid, sid)] for sid in slot_order[gid]]
        unit.rect = _bounding_rect(unit.slots[0])  # every slot fills the whole group
        group_units[gid] = unit
        units.append(unit)

    return units


def _place_slot_content(slot, cx, cy, cw, ch, result, tab_group_bars, cfg, too_small_groups, group_frames, group_active_ids):
    """Place the content of the active slot of a group.

    If the slot has one window, it gets the full area. If the slot has more
    windows, they are a normal split, so _layout_tiled_windows() places them
    in this area. Its results are added to the results of the caller.

    _layout_tiled_windows() keeps a margin of 1 cell for a border. This area
    has no border, so the call uses a box that is 1 cell larger on each
    side.

    If the area has no space, this function places nothing.
    _layout_tiled_windows() places the remaining windows at its end.
    """
    if ch <= 0 or cw <= 0:
        return
    if len(slot) == 1:
        result[slot[0].id] = (cx, cy, cw, ch)
        return
    nested = _layout_tiled_windows(slot, cx - 1, cy - 1, cw + 2, ch + 2, cfg)
    nested_result, nested_too_small, nested_bars, nested_frames, nested_active = nested
    result.update(nested_result)
    too_small_groups.extend(nested_too_small)
    tab_group_bars.extend(nested_bars)
    group_frames.extend(nested_frames)
    group_active_ids.update(nested_active)


def _place_tab_group(unit, win_x, win_y, win_w, win_h, result, tab_group_bars, cfg, too_small_groups, group_frames, group_active_ids):
    """Place the title bars and the content of one stack or tab group.

    - "stacked": one row for each slot, from top to bottom.
    - "tabbed": one strip, divided into one part for each slot.

    The bars are thin, as in the WM. If they filled the area, the group
    would look like a normal split.

    Each slot has a bar, also the active one. A hidden slot can have more
    than one window. All of them get a bar entry at the same position, and
    _bars_to_draw() selects the one to show. For the active slot, the bar
    shows its first window, and the content goes into `result`.

    If the area is too small for all bars, some bars share a row or column.
    Each slot must have a position, because the user must be able to select
    it.

    Return the id of the window in the active slot if there is only one.
    draw() then shows that window in white. If the slot has more windows,
    return None, because no one of them is "the" active window.
    """
    active_slot = next((slot for slot in unit.slots if slot[0].tab_active), unit.slots[0])
    has_content = win_h > (1 if unit.layout == "tabbed" else len(unit.slots))
    on_bar = [slot[:1] if slot is active_slot and has_content else slot for slot in unit.slots]
    labels = _group_corner_labels([window for windows in on_bar for window in windows], cfg)
    active_id = active_slot[0].id if len(active_slot) == 1 else None

    if unit.layout == "tabbed":
        n = len(unit.slots)
        strip_h = 1 if n > 0 and win_h >= 1 else 0
        content_h = max(win_h - strip_h, 0)
        if strip_h:
            widths = _allocate_axis([1.0] * n, win_w, gap=1)
            offset = 0
            for slot, windows, width in zip(unit.slots, on_bar, widths):
                for window in windows:
                    tab_group_bars.append((window, (win_x + offset, win_y, width, 1), slot is active_slot, labels[window.id]))
                offset += width + 1
        _place_slot_content(
            active_slot, win_x, win_y + strip_h, win_w, content_h,
            result, tab_group_bars, cfg, too_small_groups, group_frames, group_active_ids,
        )
        return active_id

    # Stacked: one row for each slot, with no space between them, as in the
    # WM.
    n = len(unit.slots)
    bars_h = min(n, win_h) if win_h > 0 else 0
    content_h = max(win_h - bars_h, 0)
    for i, (slot, windows) in enumerate(zip(unit.slots, on_bar)):
        row = min(i, bars_h - 1) if bars_h > 0 else 0
        for window in windows:
            tab_group_bars.append((window, (win_x, win_y + row, win_w, 1), slot is active_slot, labels[window.id]))
    _place_slot_content(
        active_slot, win_x, win_y + bars_h, win_w, content_h,
        result, tab_group_bars, cfg, too_small_groups, group_frames, group_active_ids,
    )
    return active_id


def _bars_to_draw(tab_group_bars, selected_id):
    """Select one bar for each position on the screen.

    If more than one window shares a bar, show the selected one, so that the
    user sees each step of Tab. If none is selected, show the active one, or
    else the first.
    """
    def rank(bar):
        window, _rect, is_active, _label = bar
        return (f"preview:{window.id}" == selected_id, is_active)

    shown = {}
    for bar in tab_group_bars:
        rect = bar[1]
        if rect not in shown or rank(bar) > rank(shown[rect]):
            shown[rect] = bar
    return list(shown.values())


def _partition_windows(windows, x0, x1, y0, y1):
    """Find the splits that the tiled windows came from.

    A Window has only a rect, no parent. But sway and i3 always divide an
    area with one straight line. Thus there is always a line that divides
    the windows into two groups, and the function does the same again on
    each side.

    `windows` can contain Window and _TabGroupUnit objects. Only `.rect` is
    used.

    Return a tree of tuples:
      ("leaf", window)
      ("split", "x"|"y", [child, child, ...])
      ("unsplit", windows, x0, x1, y0, y1)
    "unsplit" means that no line was found. This does not occur with correct
    data. The windows are then placed one by one.

    x0/x1/y0/y1 are the limits of the search, as parts (0..1) of the full
    region.
    """
    if len(windows) == 1:
        return ("leaf", windows[0])

    eps = 1e-4
    xs = sorted({w.rect[0] for w in windows} | {w.rect[0] + w.rect[2] for w in windows})
    for xc in xs:
        if xc <= x0 + eps or xc >= x1 - eps:
            continue
        left = [w for w in windows if w.rect[0] + w.rect[2] <= xc + eps]
        right = [w for w in windows if w.rect[0] >= xc - eps]
        if left and right and len(left) + len(right) == len(windows):
            return ("split", "x", [
                _partition_windows(left, x0, xc, y0, y1),
                _partition_windows(right, xc, x1, y0, y1),
            ])

    ys = sorted({w.rect[1] for w in windows} | {w.rect[1] + w.rect[3] for w in windows})
    for yc in ys:
        if yc <= y0 + eps or yc >= y1 - eps:
            continue
        top = [w for w in windows if w.rect[1] + w.rect[3] <= yc + eps]
        bottom = [w for w in windows if w.rect[1] >= yc - eps]
        if top and bottom and len(top) + len(bottom) == len(windows):
            return ("split", "y", [
                _partition_windows(top, x0, x1, y0, yc),
                _partition_windows(bottom, x0, x1, yc, y1),
            ])

    return ("unsplit", windows, x0, x1, y0, y1)


def _node_extent(node, axis):
    """The part (0..1) of the axis that a node uses.

    For a split along this axis, it is the sum of the children. For a split
    along the other axis, all children have the same size, so it is the size
    of the first child.
    """
    idx = 2 if axis == "x" else 3
    kind = node[0]
    if kind == "leaf":
        return node[1].rect[idx]
    if kind == "unsplit":
        x0, x1, y0, y1 = node[2], node[3], node[4], node[5]
        return (x1 - x0) if axis == "x" else (y1 - y0)
    _, split_axis, children = node
    if split_axis == axis:
        return sum(_node_extent(c, axis) for c in children)
    return _node_extent(children[0], axis)


def _allocate_axis(sizes, total_cells, gap=1):
    """Divide total_cells between neighbors in proportion to `sizes`, with
    `gap` cells between them.

    Each size is rounded down first. The cells that remain go to the items
    that lost the most. Thus the sum is always correct and all gaps are the
    same.

    The gap is 1 between columns and 0 between rows. A character is about
    two times as high as it is wide, so an empty row looks much thicker than
    an empty column. Two horizontal borders are clear without it.

    If there is not sufficient space, each item gets 1 cell.
    """
    n = len(sizes)
    if n == 1:
        return [max(total_cells, 1)]
    available = total_cells - (n - 1) * gap
    if available < n:
        return [1] * n
    total = sum(sizes) or 1.0
    raw = [s / total * available for s in sizes]
    floors = [int(r) for r in raw]
    remainder = available - sum(floors)
    order = sorted(range(n), key=lambda i: raw[i] - floors[i], reverse=True)
    for i in order[:remainder]:
        floors[i] += 1
    return floors


def _tab_group_unit_windows(unit):
    """All windows of all slots in one list."""
    return [w for slot in unit.slots for w in slot]


def _subtree_windows(node):
    """All windows below a node, in sequence. A _TabGroupUnit gives its
    windows, so that the number of hidden windows is correct.
    """
    kind = node[0]
    if kind == "leaf":
        payload = node[1]
        return _tab_group_unit_windows(payload) if isinstance(payload, _TabGroupUnit) else [payload]
    if kind == "unsplit":
        flat = []
        for item in node[1]:
            flat.extend(_tab_group_unit_windows(item) if isinstance(item, _TabGroupUnit) else [item])
        return flat
    return [w for child in node[2] for w in _subtree_windows(child)]


def _layout_tiled_windows(windows, x, y, w, h, cfg=None):
    """Place all tiled windows of a region in one operation.

    If each window was rounded alone, the gaps between them would be
    different, see _allocate_axis(). Floating windows do not come here, see
    _window_screen_rect().

    Return five values:
    - {window.id: (x, y, w, h)}
    - areas that are too small to draw: [(x, y, w, h, [window, ...])]. These
      windows are not in the first value.
    - bars of stacks and tabs: [(window, (x, y, w, h), is_active,
      corner_label)]. The active window is also in the first value.
    - outlines of stacks and tab groups: [(x, y, w, h)]
    - ids of the active windows of these groups

    The size of a node is examined before its children are placed. If the
    area of the node is too small for a label, the full node becomes one
    "too small" area. Thus that box has the same scale as the windows next
    to it.
    """
    if not windows:
        return {}, [], [], [], set()

    units = _group_tiled_windows(windows)
    tree = _partition_windows(units, 0.0, 1.0, 0.0, 1.0)
    inner_w, inner_h = max(w - 2, 0), max(h - 2, 0)
    result = {}
    too_small_groups = []
    tab_group_bars = []
    group_frames = []
    group_active_ids = set()

    def walk(node, cell_x, cell_y, cell_w, cell_h):
        kind = node[0]
        win_x, win_y = x + 1 + cell_x, y + 1 + cell_y
        win_w, win_h = max(cell_w, 1), max(cell_h, 1)

        if kind != "leaf" and _detail_tier(win_w, win_h) == "none":
            too_small_groups.append((win_x, win_y, win_w, win_h, _subtree_windows(node)))
            return
        if kind == "leaf":
            payload = node[1]
            if _detail_tier(win_w, win_h) == "none":
                too_small_groups.append((win_x, win_y, win_w, win_h, _subtree_windows(node)))
                return
            if isinstance(payload, _TabGroupUnit):
                # The outline of the group uses the border cells of this
                # area. The bars and the content start 1 cell inside, so
                # that they do not overwrite it.
                inset_w, inset_h = max(win_w - 2, 1), max(win_h - 2, 1)
                active_id = _place_tab_group(
                    payload, win_x + 1, win_y + 1, inset_w, inset_h, result, tab_group_bars, cfg,
                    too_small_groups, group_frames, group_active_ids,
                )
                if active_id is not None:
                    group_active_ids.add(active_id)
                group_frames.append((win_x, win_y, win_w, win_h))
                return
            result[payload.id] = (win_x, win_y, win_w, win_h)
            return
        if kind == "unsplit":
            group, gx0, gx1, gy0, gy1 = node[1], node[2], node[3], node[4], node[5]
            span_x, span_y = (gx1 - gx0) or 1.0, (gy1 - gy0) or 1.0
            for item in group:
                rx, ry, rw, rh = item.rect
                leaf_x = x + 1 + cell_x + round((rx - gx0) / span_x * cell_w)
                leaf_y = y + 1 + cell_y + round((ry - gy0) / span_y * cell_h)
                # A gap of 1 cell on x and none on y, see _allocate_axis().
                leaf_w = max(round(rw / span_x * cell_w) - 1, 1)
                leaf_h = max(round(rh / span_y * cell_h), 1)
                if isinstance(item, _TabGroupUnit):
                    inset_w, inset_h = max(leaf_w - 2, 1), max(leaf_h - 2, 1)
                    active_id = _place_tab_group(
                        item, leaf_x + 1, leaf_y + 1, inset_w, inset_h, result, tab_group_bars, cfg,
                        too_small_groups, group_frames, group_active_ids,
                    )
                    if active_id is not None:
                        group_active_ids.add(active_id)
                    group_frames.append((leaf_x, leaf_y, leaf_w, leaf_h))
                else:
                    result[item.id] = (leaf_x, leaf_y, leaf_w, leaf_h)
            return
        _, axis, children = node
        gap = 1 if axis == "x" else 0  # see _allocate_axis()
        sizes = [_node_extent(c, axis) for c in children]
        allocs = _allocate_axis(sizes, cell_w if axis == "x" else cell_h, gap=gap)
        offset = 0
        for child, alloc in zip(children, allocs):
            if axis == "x":
                walk(child, cell_x + offset, cell_y, alloc, cell_h)
            else:
                walk(child, cell_x, cell_y + offset, cell_w, alloc)
            offset += alloc + gap

    walk(tree, 0, 0, inner_w, inner_h)

    # With very deep splits (more than 28 windows), _partition_windows() can
    # lose a window, because its tolerance is a constant. nav_items() then
    # stopped tuicc with a KeyError. Thus each window that has no position
    # gets one here from _window_screen_rect().
    grouped_ids = {w.id for _x, _y, _w, _h, group in too_small_groups for w in group}
    bar_ids = {member.id for member, _rect, _is_active, _label in tab_group_bars}
    for window in windows:
        if window.id not in result and window.id not in grouped_ids and window.id not in bar_ids:
            result[window.id] = _window_screen_rect(window, x, y, w, h)

    return result, too_small_groups, tab_group_bars, group_frames, group_active_ids


def _window_screen_rect(window, x, y, w, h):
    """Change the relative rect (0..1) of a floating window into cells of this
    box.

    draw() and nav_items() both use it, so the selected box is always the
    box on the screen.

    The width comes from the rounded right edge, not from the rounded width.
    Then two floating windows that touch in the WM also have a gap here.
    """
    rx, ry, rw, rh = window.rect
    win_x = x + 1 + round(rx * (w - 2))
    win_y = y + 1 + round(ry * (h - 2))
    right = x + 1 + round((rx + rw) * (w - 2))
    bottom = y + 1 + round((ry + rh) * (h - 2))
    win_w = max(right - win_x - 1, 1)
    win_h = max(bottom - win_y - 1, 1)

    # Keep the box inside the preview. A floating window can be larger than
    # its workspace or partly outside it. The WM then reports a rect outside
    # 0..1, and without this limit the box is drawn on top of other modules.
    inner_x0, inner_x1 = x + 1, x + w - 1
    inner_y0, inner_y1 = y + 1, y + h - 1
    win_x = min(max(win_x, inner_x0), max(inner_x1 - 1, inner_x0))
    win_y = min(max(win_y, inner_y0), max(inner_y1 - 1, inner_y0))
    win_w = max(min(win_x + win_w, inner_x1) - win_x, 1)
    win_h = max(min(win_y + win_h, inner_y1) - win_y, 1)
    return win_x, win_y, win_w, win_h


def _clamped_edges(window, x, y, w, h) -> tuple[bool, bool, bool, bool]:
    """The edges that _window_screen_rect() had to move: (top, bottom, left,
    right).

    They are drawn with a hatch, so that the user sees that the window
    continues outside the screen.
    """
    rx, ry, rw, rh = window.rect
    win_x = x + 1 + round(rx * (w - 2))
    win_y = y + 1 + round(ry * (h - 2))
    right = x + 1 + round((rx + rw) * (w - 2))
    bottom = y + 1 + round((ry + rh) * (h - 2))
    inner_x0, inner_x1 = x + 1, x + w - 1
    inner_y0, inner_y1 = y + 1, y + h - 1
    return (win_y < inner_y0, bottom > inner_y1, win_x < inner_x0, right > inner_x1)


def _corner_positions(win_y, win_x, win_h, win_w, label_len):
    """The four positions for the corner label of a box, 1 cell inside the
    border.

    The label is in all corners, because a window above can hide some of
    them. In a very small box the positions can be the same or outside. The
    caller catches curses.error.
    """
    top = win_y + 1
    bottom = win_y + win_h - 2
    left = win_x + 1
    right = win_x + win_w - 1 - label_len
    return [(top, left), (top, right), (bottom, left), (bottom, right)]


def _draw_dashed_outline(stdscr, y, x, h, w, color):
    """An outline with full corners and one line cell in every 3.

    With one in every 2, it looked almost the same as a solid line. The
    cells between are not changed, so the caller must clear the area first.
    """
    if h < 2 or w < 2:
        return
    try:
        stdscr.addstr(y, x, "┌", color)
        stdscr.addstr(y, x + w - 1, "┐", color)
        stdscr.addstr(y + h - 1, x, "└", color)
        stdscr.addstr(y + h - 1, x + w - 1, "┘", color)
        for i in range(1, w - 1):
            if i % 3 == 0:
                stdscr.addstr(y, x + i, "─", color)
                stdscr.addstr(y + h - 1, x + i, "─", color)
        for i in range(1, h - 1):
            if i % 3 == 0:
                stdscr.addstr(y + i, x, "│", color)
                stdscr.addstr(y + i, x + w - 1, "│", color)
    except curses.error:
        pass


_HATCH = "╱"


def _draw_clamped_outline(stdscr, y, x, h, w, color, clamp_top, clamp_bottom, clamp_left, clamp_right):
    """An outline where the clamp_* edges have a hatch, see _clamped_edges().

    A corner has a hatch if one of its two edges has one.
    """
    if h < 1 or w < 1:
        return
    try:
        stdscr.addstr(y, x, _HATCH if (clamp_top or clamp_left) else "┌", color)
        stdscr.addstr(y, x + w - 1, _HATCH if (clamp_top or clamp_right) else "┐", color)
        stdscr.addstr(y + h - 1, x, _HATCH if (clamp_bottom or clamp_left) else "└", color)
        stdscr.addstr(y + h - 1, x + w - 1, _HATCH if (clamp_bottom or clamp_right) else "┘", color)
        top_char = _HATCH if clamp_top else "─"
        bottom_char = _HATCH if clamp_bottom else "─"
        for i in range(1, w - 1):
            stdscr.addstr(y, x + i, top_char, color)
            stdscr.addstr(y + h - 1, x + i, bottom_char, color)
        left_char = _HATCH if clamp_left else "│"
        right_char = _HATCH if clamp_right else "│"
        for i in range(1, h - 1):
            stdscr.addstr(y + i, x, left_char, color)
            stdscr.addstr(y + i, x + w - 1, right_char, color)
    except curses.error:
        pass


_MIN_FULL_DETAIL_W = 10
_MIN_FULL_DETAIL_H = 4
_MIN_LETTER_DETAIL_W = 5
_MIN_LETTER_DETAIL_H = 3


def _detail_tier(win_w, win_h):
    """How much text a window box of this size can show.

    - "full": the label in the center and a short label in each corner.
    - "letter": only one short label in the center.
    - "none": nothing. draw() shows such windows as one dashed box and adds
      the text "+N windows, too small".
    """
    if win_w >= _MIN_FULL_DETAIL_W and win_h >= _MIN_FULL_DETAIL_H:
        return "full"
    if win_w >= _MIN_LETTER_DETAIL_W and win_h >= _MIN_LETTER_DETAIL_H:
        return "letter"
    return "none"


def _draw_window(stdscr, window, win_x, win_y, win_w, win_h, border_color, text_color, cfg, filled=False, clamp=(False, False, False, False)):
    detail = _detail_tier(win_w, win_h)
    if detail == "none":
        # Nothing is drawn here. draw() shows all windows that are too small
        # as one dashed box.
        return

    if filled:
        draw_filled_box(stdscr, win_y, win_x, win_h, win_w, border_color)

    # `clamp` is set only for a floating window that continues outside the
    # box, see _clamped_edges().
    if any(clamp):
        _draw_clamped_outline(stdscr, win_y, win_x, win_h, win_w, border_color, *clamp)
    else:
        draw_box_outline(stdscr, win_y, win_x, win_h, win_w, border_color)

    if detail == "letter":
        # Only one label in the center, see _detail_tier().
        label = wc_truncate(_corner_label(window, cfg), max(win_w - 2, 0))
        try:
            stdscr.addstr(win_y + win_h // 2, centered_x(win_x + 1, max(win_w - 2, 0), label), label, text_color)
        except curses.error:
            pass
        return

    # The corner labels stay visible when windows overlap. They are dim,
    # because the label in the center has the important text.
    corner_label = wc_truncate(_corner_label(window, cfg), max(win_w - 2, 0))
    for row, col in _corner_positions(win_y, win_x, win_h, win_w, display_width(corner_label)):
        try:
            stdscr.addstr(row, col, corner_label, text_color | curses.A_DIM)
        except curses.error:
            pass

    # A window title can contain emoji and wide characters, so its width is
    # measured in columns. The text continues on more lines if the box has
    # space. Lines that do not fit are not drawn.
    inner_w = max(win_w - 2, 0)
    label_lines = wrap_text(_window_label(window, cfg), inner_w)[:max(win_h - 2, 0)]
    start_row = win_y + max((win_h - len(label_lines)) // 2, 0)
    for i, line in enumerate(label_lines):
        try:
            stdscr.addstr(start_row + i, centered_x(win_x + 1, inner_w, line), line, text_color)
        except curses.error:
            pass


def _draw_tab_bar(stdscr, member, win_x, win_y, win_w, win_h, is_active, is_selected, corner_label, theme, cfg):
    """Draw the title bar or tab of one group member: one line of text with no
    border.

    If the bar has fewer than 12 cells, it shows corner_label in place of
    the full title. The caller makes that label, because this function does
    not know the other members.

    The active member is white, the same as its content box. The others have
    the normal border color. Accent is only for floating windows.
    """
    if win_h < 1 or win_w < 1:
        return
    if is_selected:
        color = theme.get("selected", 0)
    elif is_active:
        color = theme.get("border_selected", 0)
    else:
        color = theme.get("border", 0)
    label_source = _window_label(member, cfg) if win_w >= 12 else corner_label
    label = wc_truncate(label_source, win_w)
    try:
        stdscr.addstr(win_y, centered_x(win_x, win_w, label), label, color)
    except curses.error:
        pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    x, y, w, h = box

    focused_region = _focused_region(ctx)

    if focused_region is None:
        return []

    # The same positions as in draw(), so that Tab always highlights a box
    # that is on the screen.
    tiled = [win for win in focused_region.windows if not win.floating]
    tiled_rects, too_small_groups, tab_group_bars, _frames, _active_ids = _layout_tiled_windows(tiled, x, y, w, h)
    # All windows of an area that is too small share one box, so they also
    # share its position.
    grouped_rects = {w.id: (gx, gy, gw, gh) for gx, gy, gw, gh, members in too_small_groups for w in members}
    # A member of a stack or tab group has the position of its bar. The
    # active member is also in tiled_rects, and that position comes first.
    bar_rects = {member.id: rect for member, rect, _is_active, _label in tab_group_bars}

    items = []
    for window in focused_region.windows:
        if window.floating:
            win_x, win_y, win_w, win_h = _window_screen_rect(window, x, y, w, h)
            if window.id in grouped_rects:
                win_x, win_y, win_w, win_h = grouped_rects[window.id]
        elif window.id in tiled_rects:
            win_x, win_y, win_w, win_h = tiled_rects[window.id]
        elif window.id in bar_rects:
            win_x, win_y, win_w, win_h = bar_rects[window.id]
        else:
            win_x, win_y, win_w, win_h = grouped_rects[window.id]

        items.append(NavItem(
            id=f"preview:{window.id}",
            rect=(win_x, win_y, win_w, win_h),
            focus_target=window.id,
            target_kind="window",
        ))

    items.sort(key=lambda item: item.rect[0])

    return items
