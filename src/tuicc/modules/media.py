"""Media module: the players with their controls, and the audio outputs. Enter
on an output makes it the default. The volume is not here.

Enter on a player expands its row, and the controls can then be selected.
Both sections have a fixed number of rows. See
CLAUDE/NOTES/design-decisions.md#media-module-layout, and
#media-cava-and-source-label for the visualizer and the name of the source.
"""

import curses
import time
from urllib.parse import urlparse

from tuicc.media.cava import ASCII_MAX_RANGE
from tuicc.navigation import NavItem
from tuicc.render_utils import (
    draw_box_outline, eighth_block_level, display_width, wc_truncate,
    marquee_text, MARQUEE_STEP_SECONDS,
)
from tuicc.windowed_list import section_nav_indices as _section_nav_indices
from tuicc.windowed_list import section_rows as _section_rows
from tuicc.windowed_list import header_with_count as _header_with_count

# The time between frames while the visualizer runs. It is the same as
# `framerate = 30` in the config of cava. If it is slower, the bars do not
# move smoothly.
CAVA_REDRAW_SECONDS = 1 / 30

# The characters for one row of a bar, from 0 (empty) to 8 (full). Number 1
# is also the line that shows when there is no sound.
_CAVA_BLOCKS = " ▁▂▃▄▅▆▇█"

# The visualizer is at the right of the output rows, see
# CLAUDE/NOTES/design-decisions.md#media-cava-and-source-label. The width is
# the same as the number of bars in CavaReader.
CAVA_VIS_WIDTH = 24
CAVA_RIGHT_GAP = 1  # same "don't render flush against the border" margin Now Playing's controls use


def _cava_row_level(raw_height: int, row_idx: int, num_rows: int) -> int:
    """The part of a bar that one row shows, see
    render_utils.eighth_block_level().
    """
    return eighth_block_level(raw_height, ASCII_MAX_RANGE, row_idx, num_rows)

_expanded_bus_name = None  # str | None: the player whose controls are open


def _pending_blink_style(theme):
    """Blink between selected and dim. connectivity.py and control.py have the
    same function, because modules do not import each other.
    """
    blink_on = int(time.time() * 2) % 2 == 0
    if blink_on:
        return theme.get("selected", 0), curses.A_BOLD
    return theme.get("text", 0), curses.A_DIM


def _source_label(player) -> str:
    """Where the music comes from: the domain of the page, or else
    DesktopEntry, or else Identity.

    See CLAUDE/NOTES/design-decisions.md#media-cava-and-source-label, also
    for the exception for Spotify.
    """
    if player.url:
        netloc = urlparse(player.url).netloc
        if netloc:
            domain = netloc.removeprefix("www.")
            own_domain = player.desktop_entry and player.desktop_entry.lower() in domain.lower()
            if own_domain:
                return player.identity or player.desktop_entry
            return domain
    return player.desktop_entry or player.identity


def _body_label(player) -> str:
    """The artist and title without the source.

    draw() moves only this part when it is too long. The source always stays
    visible.
    """
    if player.artist and player.title:
        return f"{player.artist} - {player.title}"
    if player.title:
        return player.title
    return player.identity


def _player_label(player) -> str:
    """The source, artist and title as one text."""
    body = _body_label(player)
    if body == player.identity and not player.title:
        # There is no title. Do not show the name of the app two times.
        return body
    source = _source_label(player)
    return f"[{source}] {body}" if source else body


# marquee_text() is in render_utils.py.

# If the text is longer than this, it probably moves, and main.py must draw
# faster. The width of the box is not known at that time, so this is only an
# estimate. If it is incorrect, tuicc draws a little more than necessary.
MARQUEE_LENGTH_THRESHOLD = 18


def has_scrolling_content(players: list | None) -> bool:
    # Measure columns, not characters. A CJK title has few characters but
    # can be wide.
    return any(display_width(_body_label(p)) > MARQUEE_LENGTH_THRESHOLD for p in (players or []))


def is_expanded() -> bool:
    return _expanded_bus_name is not None


def collapse() -> str | None:
    """Close the open row and return its player, or None if no row is open.

    The caller then selects "media:<bus_name>:row". The controls no longer
    exist after this, and without a new selection the sidebar would be
    selected.
    """
    global _expanded_bus_name
    bus_name = _expanded_bus_name
    _expanded_bus_name = None
    return bus_name


def _reconcile_expanded_state(players: list) -> None:
    """Close the open row if its player does not exist now.

    Nothing else clears it, so is_expanded() would stay True.
    """
    global _expanded_bus_name
    if _expanded_bus_name is None:
        return
    if not any(p.bus_name == _expanded_bus_name for p in players):
        _expanded_bus_name = None


# Each section always has the same number of rows. If there are more items,
# it scrolls. If there are fewer, the other rows show "[empty]". See
# windowed_list.py.


def required_fh(cfg) -> int:
    """The number of rows that this box needs: 2 * visible_slots + 5, see
    required_fh() in connectivity.py.
    """
    return 2 * cfg.media_visible_slots + 5


def _selected_player_index(players: list, selected_id: str | None, expanded_bus_name: str | None) -> int | None:
    """The index of the selected player, or None. An expanded player comes
    first. The section scrolls to it.
    """
    target_bus_name = expanded_bus_name
    if target_bus_name is None and selected_id and selected_id.startswith("media:") \
            and not selected_id.startswith("media:output:"):
        target_bus_name = selected_id.split(":")[1]
    if target_bus_name is None:
        return None
    for i, player in enumerate(players):
        if player.bus_name == target_bus_name:
            return i
    return None


def _selected_output_index(sinks: list, selected_id: str | None) -> int | None:
    if not selected_id or not selected_id.startswith("media:output:"):
        return None
    sink_id = selected_id.split(":", 2)[2]
    for i, sink in enumerate(sinks):
        if sink.id == sink_id:
            return i
    return None


def _build_rows(ctx, box_h):
    """Return one row for each line in the box. draw() and nav_items() both use
    these rows.
    """
    players = ctx.status.get("media") if ctx.status is not None else None
    media_error = ctx.status.get_error("media") if ctx.status is not None else None
    sinks = ctx.status.get("audio") if ctx.status is not None else None
    audio_error = ctx.status.get_error("audio") if ctx.status is not None else None

    _reconcile_expanded_state(players or [])

    selected_player_index = _selected_player_index(players or [], ctx.selected_id, _expanded_bus_name)
    selected_output_index = _selected_output_index(sinks or [], ctx.selected_id)

    visible_slots = ctx.config.media_visible_slots

    rows = [("header", _header_with_count("Now Playing", players))]
    rows.extend(_section_rows(players, media_error, selected_player_index, "player", "player",
                               visible_slots=visible_slots))

    rows.append(("spacer", None))
    rows.append(("header", _header_with_count("Output", sinks)))
    rows.extend(_section_rows(sinks, audio_error, selected_output_index, "output_item", "output",
                               visible_slots=visible_slots))

    # The visualizer has no rows here, because it is in the output rows.
    # Only an error of cava has its own row. A missing cava is not an error,
    # see get_error() in cava.py.
    if ctx.cava is not None:
        cava_error = ctx.cava.get_error()
        if cava_error:
            rows.append(("error", cava_error))

    return rows


def _draw_cava_row(stdscr, row, x, w, theme, output_row_index, num_output_rows, cava_frame):
    """Draw one row of the visualizer at the right edge.

    It uses all rows of the output section, also the empty ones. See
    CLAUDE/NOTES/design-decisions.md#media-cava-and-source-label.
    """
    vis_x = x + w - 1 - CAVA_RIGHT_GAP - CAVA_VIS_WIDTH
    if cava_frame is None:
        # Idle/just-started: a flat baseline only on the bottommost row
        # of the fixed VISIBLE_SLOTS window. Plain "text" color, not
        # also dimmed (see #media-cava-and-source-label).
        if output_row_index == num_output_rows - 1:
            try:
                stdscr.addstr(row, vis_x, _CAVA_BLOCKS[1] * CAVA_VIS_WIDTH, theme.get("text", 0))
            except curses.error:
                pass
    else:
        chars = [
            _CAVA_BLOCKS[_cava_row_level(raw_height, output_row_index, num_output_rows)]
            for raw_height in cava_frame[:CAVA_VIS_WIDTH]
        ]
        try:
            stdscr.addstr(row, vis_x, "".join(chars), theme.get("text", 0))
        except curses.error:
            pass


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme = ctx.theme or {}

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)
    draw_box_outline(stdscr, y, x, h, w, outer_color, title="Media")

    inner_w = max(w - 4, 0)
    now = time.time()

    # The visualizer uses all rows of the output section. The number of rows
    # must be known before the first row is drawn. If there is no output,
    # there is no visualizer.
    sinks_for_cava = ctx.status.get("audio") if ctx.status is not None else None
    has_cava = ctx.cava is not None and bool(sinks_for_cava)
    num_output_rows = ctx.config.media_visible_slots if has_cava else 0
    cava_running = ctx.cava is not None and ctx.cava.is_running()
    cava_frame = ctx.cava.get_frame() if cava_running else None
    output_row_index = 0  # the number of output rows drawn, also empty ones

    for i, (kind, payload) in enumerate(_build_rows(ctx, h)):
        row = y + 1 + i
        if row >= y + h - 1:
            break

        if kind == "header":
            try:
                stdscr.addstr(row, x + 2, wc_truncate(payload, max(inner_w, 0)), theme.get("accent", 0) | curses.A_BOLD)
            except curses.error:
                pass

        elif kind == "error":
            try:
                stdscr.addstr(row, x + 2, wc_truncate(f"⚠ {payload}", max(inner_w, 0)), theme.get("urgent", 0))
            except curses.error:
                pass

        elif kind == "empty":
            try:
                stdscr.addstr(row, x + 2, payload, theme.get("text", 0) | curses.A_DIM)
            except curses.error:
                pass

        elif kind == "empty_slot":
            # An empty slot. In the output section it also has a part of the
            # visualizer.
            is_output_slot = "output" in payload
            reserved_w = (CAVA_VIS_WIDTH + CAVA_RIGHT_GAP) if (is_output_slot and has_cava) else 0
            try:
                stdscr.addstr(row, x + 2, wc_truncate(payload, max(inner_w - reserved_w, 0)), theme.get("text", 0) | curses.A_DIM)
            except curses.error:
                pass
            if is_output_slot and has_cava:
                _draw_cava_row(stdscr, row, x, w, theme, output_row_index, num_output_rows, cava_frame)
                output_row_index += 1

        elif kind == "player":
            player = payload
            is_this_expanded = player.bus_name == _expanded_bus_name
            # If a row is expanded, the text of all rows is dim, see
            # CLAUDE/NOTES/design-decisions.md#media-module-layout.
            something_expanded = _expanded_bus_name is not None
            pending = ctx.status is not None and ctx.status.is_pending("media", player.bus_name)
            dot = "●" if player.playback_status == "Playing" else "○"
            dot_color = theme.get("accent", 0) if player.playback_status == "Playing" else theme.get("text", 0)
            if something_expanded:
                dot_color |= curses.A_DIM
            if pending:
                text_color, attr = _pending_blink_style(theme)
            elif something_expanded:
                text_color, attr = theme.get("text", 0), curses.A_DIM
            else:
                is_row_selected = f"media:{player.bus_name}:row" == ctx.selected_id
                text_color = theme.get("selected", 0) if is_row_selected else theme.get("text", 0)
                attr = curses.A_BOLD if is_row_selected else 0

            # "◀◀ ▶ ▶▶" uses 7 columns: 2 + 1 + 1 + 1 + 2. One column stays
            # free before the border.
            controls_w = 7
            right_edge_gap = 1
            glyph_x = x + w - 1 - right_edge_gap - controls_w
            # One free column between the text and the controls.
            label_gap = 1
            label_start_x = x + 4
            available_w = max(glyph_x - label_gap - label_start_x, 0)
            body = _body_label(player)
            if body == player.identity and not player.title:
                prefix = ""
            else:
                source = _source_label(player)
                prefix = f"[{source}] " if source else ""
            prefix = wc_truncate(prefix, available_w)  # degrade gracefully if even the prefix alone can't fit
            body_w = max(available_w - display_width(prefix), 0)
            label = f"{prefix}{marquee_text(body, body_w, now)}"
            try:
                stdscr.addstr(row, x + 2, dot, dot_color)
                stdscr.addstr(row, label_start_x, label, text_color | attr)
            except curses.error:
                pass

            # These characters are from the same Unicode block as the dots
            # (U+25A0-25FF), see
            # CLAUDE/NOTES/design-decisions.md#media-module-layout. Play and
            # pause are both 1 character wide, so the row does not move.
            play_glyph = "■" if player.playback_status == "Playing" else "▶"
            prev_selected = f"media:{player.bus_name}:prev" == ctx.selected_id
            play_selected = f"media:{player.bus_name}:playpause" == ctx.selected_id
            next_selected = f"media:{player.bus_name}:next" == ctx.selected_id
            for glyph, gx, is_selected, works in (
                ("◀◀", glyph_x, prev_selected, player.can_go_previous),
                (play_glyph, glyph_x + 3, play_selected, True),
                ("▶▶", glyph_x + 5, next_selected, player.can_go_next),
            ):
                if not works:
                    # The player has no such track, thus Tab skips it too.
                    color, attr = theme.get("border", 0), curses.A_DIM
                elif is_this_expanded and is_selected:
                    # The selected control. Only this one is highlighted.
                    color, attr = theme.get("selected", 0), curses.A_BOLD
                else:
                    # The other two controls of this row are not dim, so
                    # that they are easy to read.
                    color, attr = theme.get("text", 0), 0
                try:
                    stdscr.addstr(row, gx, glyph, color | attr)
                except curses.error:
                    pass

        elif kind == "output_item":
            sink = payload
            is_selected = f"media:output:{sink.id}" == ctx.selected_id
            pending = ctx.status is not None and ctx.status.is_pending("audio", sink.id)
            if pending:
                text_color, attr = _pending_blink_style(theme)
                dot, dot_color = "●", (text_color | attr)
            else:
                dot = "●" if sink.is_default else "○"
                dot_color = theme.get("accent", 0) if sink.is_default else theme.get("text", 0)
                text_color = theme.get("selected", 0) if is_selected else theme.get("text", 0)
                attr = curses.A_BOLD if is_selected else 0

            # If the visualizer is in this row, the name of the output has
            # less space.
            reserved_w = (CAVA_VIS_WIDTH + CAVA_RIGHT_GAP) if has_cava else 0
            rest = wc_truncate(f" {sink.name}", max(inner_w - 1 - reserved_w, 0))
            try:
                stdscr.addstr(row, x + 2, dot, dot_color)
                stdscr.addstr(row, x + 3, rest, text_color | attr)
            except curses.error:
                pass

            if has_cava:
                _draw_cava_row(stdscr, row, x, w, theme, output_row_index, num_output_rows, cava_frame)
                output_row_index += 1


def _player_row_nav_items(player, box, row) -> list[NavItem]:
    """The items of one player: its row, or its controls if it is expanded.

    nav_items() also uses this for hidden players. Their `row` is that of
    the nearest visible player.
    """
    x, y, w, h = box
    if player.bus_name == _expanded_bus_name:
        items = []
        controls_w = 7
        right_edge_gap = 1  # the same as in draw()
        glyph_x = x + w - 1 - right_edge_gap - controls_w
        if player.can_go_previous:
            items.append(NavItem(
                id=f"media:{player.bus_name}:prev", rect=(glyph_x, row, 2, 1),
                focus_target=player.bus_name, target_kind="media_transport",
            ))
        items.append(NavItem(
            id=f"media:{player.bus_name}:playpause", rect=(glyph_x + 3, row, 1, 1),
            focus_target=player.bus_name, target_kind="media_transport",
        ))
        if player.can_go_next:
            items.append(NavItem(
                id=f"media:{player.bus_name}:next", rect=(glyph_x + 5, row, 2, 1),
                focus_target=player.bus_name, target_kind="media_transport",
            ))
        return items
    return [NavItem(
        id=f"media:{player.bus_name}:row", rect=(x + 1, row, w - 2, 1),
        focus_target=player.bus_name, target_kind="media_row",
    )]


def _output_row_nav_item(sink, box, row) -> NavItem:
    x, y, w, h = box
    return NavItem(
        id=f"media:output:{sink.id}", rect=(x + 1, row, w - 2, 1),
        focus_target=sink.id, target_kind="media_output",
    )


def nav_items(box, ctx, module_name) -> list[NavItem]:
    """The visible rows, and one hidden item before and after them if the
    section scrolls.

    When Tab selects a hidden item, the section scrolls to it, see
    _section_nav_indices().
    """
    x, y, w, h = box
    players = (ctx.status.get("media") if ctx.status is not None else None) or []
    sinks = (ctx.status.get("audio") if ctx.status is not None else None) or []

    player_items: list[NavItem] = []
    player_rows: list[int] = []  # one entry for each player row, in sequence
    output_items: list[NavItem] = []
    output_rows: list[int] = []

    for i, (kind, payload) in enumerate(_build_rows(ctx, h)):
        row = y + 1 + i
        if row >= y + h - 1:
            break

        if kind == "player":
            player_items.extend(_player_row_nav_items(payload, box, row))
            player_rows.append(row)
        elif kind == "output_item":
            output_items.append(_output_row_nav_item(payload, box, row))
            output_rows.append(row)

    visible_slots = ctx.config.media_visible_slots

    selected_player_index = _selected_player_index(players, ctx.selected_id, _expanded_bus_name)
    before_i, after_i = _section_nav_indices(len(players), selected_player_index, visible_slots=visible_slots)
    if before_i is not None and player_rows:
        player_items = _player_row_nav_items(players[before_i], box, player_rows[0]) + player_items
    if after_i is not None and player_rows:
        player_items = player_items + _player_row_nav_items(players[after_i], box, player_rows[-1])

    selected_output_index = _selected_output_index(sinks, ctx.selected_id)
    before_i, after_i = _section_nav_indices(len(sinks), selected_output_index, visible_slots=visible_slots)
    if before_i is not None and output_rows:
        output_items = [_output_row_nav_item(sinks[before_i], box, output_rows[0])] + output_items
    if after_i is not None and output_rows:
        output_items = output_items + [_output_row_nav_item(sinks[after_i], box, output_rows[-1])]

    return player_items + output_items


def handle_row(ctx, item, cfg):
    """Enter on a player expands its row and selects the first control.

    reselect_item_id is necessary, because the item of the row no longer
    exists. See ActionContext.
    """
    global _expanded_bus_name
    _expanded_bus_name = item.focus_target  # bus_name
    ctx.reselect_item_id = f"media:{item.focus_target}:playpause"
    return False, None


def handle_transport(ctx, item, cfg):
    action = item.id.rsplit(":", 1)[-1]  # "prev" | "playpause" | "next"
    action_name = {"prev": "previous", "playpause": "play_pause", "next": "next"}[action]
    ctx.status.request_action("media", action_name, item.focus_target)
    return False, None


def handle_output(ctx, item, cfg):
    ctx.status.request_action("audio", "set_default_sink", item.focus_target)
    return False, None


HANDLERS = {
    "media_row": handle_row,
    "media_transport": handle_transport,
    "media_output": handle_output,
}
