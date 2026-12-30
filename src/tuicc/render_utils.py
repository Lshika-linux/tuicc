"""Drawing functions that more than one module uses.

A function for only one module belongs in the file of that module.
"""

import curses
import os
import sys

from wcwidth import wcswidth

VARIATION_SELECTOR = "\ufe0f"
# IDEOGRAPHIC SPACE: an empty character that is 2 columns wide for curses
# and also for the terminal, see draw_width_safe().
WIDE_BLANK = "\u3000"

# Emoji this frame's draw_width_safe() calls reserved cells for, as
# (row, col) -> glyph. Emptied by flush_wide_glyphs() after each refresh.
_wide_glyphs: dict[tuple[int, int], str] = {}


_CONTROL_CHARACTERS = {code: " " for code in (*range(0x20), *range(0x7F, 0xA0))}


def printable(text: str) -> str:
    """Replace each control character with a space.

    Window titles, song names and network names can contain any character. A
    line break goes out of the box, an escape sequence goes to the terminal,
    and a NUL stops addstr(). All functions below use this, so other code
    does not need to.
    """
    return text.translate(_CONTROL_CHARACTERS)


def display_width(text: str) -> int:
    """The number of terminal columns that the text uses.

    len() counts characters, but an emoji or a CJK character uses 2 columns.
    If the width is incorrect, the text goes to an incorrect position and
    the error stays on the screen. See
    CLAUDE/NOTES/design-decisions.md#rwb-wide-character-corruption.

    wcswidth() must get the full text. The parts of "☀️" have widths 1 and
    0, but together they use 2 columns.
    """
    return wcswidth(printable(text))


def wc_truncate(text: str, max_width: int) -> str:
    """Cut the text to max_width columns.

    A character and its variation selector (U+FE0F) stay together. Without
    the selector, the character looks different.
    """
    if max_width <= 0:
        return ""
    text = printable(text)
    result = []
    used = 0
    i = 0
    while i < len(text):
        unit = text[i:i + 2] if i + 1 < len(text) and text[i + 1] == VARIATION_SELECTOR else text[i]
        unit_width = display_width(unit)
        if used + unit_width > max_width:
            break
        result.append(unit)
        used += unit_width
        i += len(unit)
    return "".join(result)


def wc_ljust(text: str, width: int) -> str:
    """str.ljust(), counted in the cells the text takes on the screen."""
    return text + " " * (width - display_width(text))


def draw_width_safe(stdscr, row, col, text, color):
    """Draw text that can contain wide characters.

    After a wide character, curses can think that the cursor is at a
    different column than the terminal does. Thus each wide character has
    its own addstr() call, and the column of the text after it is
    calculated.

    Some emoji are wide only because of a variation selector (☁️, ☀️).
    curses counts them as 1 column, and then all of the row after them
    moves. For these, curses gets a WIDE_BLANK, and flush_wide_glyphs()
    writes the emoji on top of it. See
    CLAUDE/NOTES/design-decisions.md#rwb-wide-character-corruption.
    """
    text = printable(text)
    x = col
    run_start = 0
    i = 0
    while i < len(text):
        unit_len = 2 if i + 1 < len(text) and text[i + 1] == "️" else 1
        unit = text[i:i + unit_len]
        if display_width(unit) > 1:
            if i > run_start:
                run = text[run_start:i]
                try:
                    stdscr.addstr(row, x, run, color)
                except curses.error:
                    pass
                x += display_width(run)
            needs_overlay = unit_len == 2 and display_width(unit[0]) == 1
            try:
                stdscr.addstr(row, x, WIDE_BLANK if needs_overlay else unit, color)
                if needs_overlay:
                    _wide_glyphs[(row, x)] = unit
            except curses.error:
                pass
            x += display_width(unit)
            run_start = i + unit_len
        i += unit_len
    if run_start < len(text):
        run = text[run_start:]
        try:
            stdscr.addstr(row, x, run, color)
        except curses.error:
            pass


def _background_sequence(stdscr, row, col) -> bytes:
    """Escape sequence selecting the background curses gave this cell,
    so an emoji painted outside curses doesn't punch a hole in a themed
    background. Terminal default when the cell has none.
    """
    _, background = curses.pair_content(curses.pair_number(stdscr.inch(row, col)))
    set_background = curses.tigetstr("setab")
    if background < 0 or not set_background:
        return b""
    return curses.tparm(set_background, background)


def flush_wide_glyphs(stdscr, write=None) -> None:
    """Write the emoji for which draw_width_safe() kept space.

    This must run immediately after stdscr.refresh(), in each frame, because
    curses can write the empty cells again. The cursor and colors are stored
    and restored. If a different text is now in the cell, the emoji is not
    written.
    """
    if not _wide_glyphs:
        return
    out = b""
    blank = WIDE_BLANK.encode()
    for (row, col), glyph in _wide_glyphs.items():
        try:
            if not stdscr.instr(row, col, len(blank)).startswith(blank):
                continue
            background = _background_sequence(stdscr, row, col)
        except curses.error:
            continue  # the terminal is smaller now
        out += b"\x1b7\x1b[0m" + background + f"\x1b[{row + 1};{col + 1}H{glyph}".encode() + b"\x1b8"
    _wide_glyphs.clear()
    if out:
        (write or _write_to_terminal)(out)


def _write_to_terminal(data: bytes) -> None:
    # The raw descriptor curses itself writes to, not sys.stdout: its
    # separate buffer could hold the bytes back past the next refresh.
    os.write(sys.__stdout__.fileno(), data)


def turned_down(theme: dict) -> dict:
    """theme for what the user isn't busy with right now: it can still be
    read, but nothing in it stands out."""
    text, border = theme.get("text", 0) | curses.A_DIM, theme.get("border", 0) | curses.A_DIM
    return {
        role: color if role == "background" else border if role.startswith("border") else text
        for role, color in theme.items()
    }


def draw_box_outline(stdscr, y, x, h, w, color_pair=0, title=None):
    if h < 1 or w < 2:
        return

    try:
        if title:
            label = f" {printable(title)} "
            available = max(w - 2, 0)
            if display_width(label) >= available:
                top = "┌" + "─" * (w - 2) + "┐"
            else:
                left_dashes = 1
                right_dashes = available - display_width(label) - left_dashes
                top = "┌" + "─" * left_dashes + label + "─" * right_dashes + "┐"
            stdscr.addstr(y, x, top, color_pair)
        else:
            stdscr.addstr(y, x, "┌" + "─" * (w - 2) + "┐", color_pair)

        for i in range(1, h - 1):
            stdscr.addstr(y + i, x, "│", color_pair)
            stdscr.addstr(y + i, x + w - 1, "│", color_pair)
        stdscr.addstr(y + h - 1, x, "└" + "─" * (w - 2) + "┘", color_pair)
    except curses.error:
        pass



def draw_corner_marks(stdscr, y, x, h, w, color_pair=0, arm=1):
    """Draw only the corners of a box.

    This is clearer than a full outline where boxes overlap. In a small box
    the arms are shorter, so that they do not touch.
    """
    if h < 1 or w < 1:
        return

    arm = max(0, min(arm, (w - 1) // 2, (h - 1) // 2))

    try:
        stdscr.addstr(y, x, "┌" + "─" * arm, color_pair)
        stdscr.addstr(y, x + w - 1 - arm, "─" * arm + "┐", color_pair)
        stdscr.addstr(y + h - 1, x, "└" + "─" * arm, color_pair)
        stdscr.addstr(y + h - 1, x + w - 1 - arm, "─" * arm + "┘", color_pair)
        for i in range(1, arm + 1):
            stdscr.addstr(y + i, x, "│", color_pair)
            stdscr.addstr(y + i, x + w - 1, "│", color_pair)
            stdscr.addstr(y + h - 1 - i, x, "│", color_pair)
            stdscr.addstr(y + h - 1 - i, x + w - 1, "│", color_pair)
    except curses.error:
        pass


def draw_filled_box(stdscr, y, x, h, w, color_pair=0):
    if h < 1 or w < 1:
        return

    try:
        for i in range(h):
            stdscr.addstr(y + i, x, " " * w, color_pair)
    except curses.error:
        pass

def centered_x(box_x, box_w, text):
    padding = max(box_w - display_width(text), 0)
    return box_x + padding // 2


def action_positions(actions: list[str], x: int, w: int) -> list[tuple[str, int]]:
    """The positions of the actions at the end of a row: [(action, column),
    ...].

    They are in capitals, with one space between them, at the right edge.
    draw() and nav_items() both use this. If the box is too narrow, the last
    actions are left out.
    """
    col = max(x + w - sum(len(action) + 1 for action in actions), x + 1)
    positions = []
    for action in actions:
        if col + len(action) > x + w - 1:
            break
        positions.append((action, col))
        col += len(action) + 1
    return positions


def draw_centered_lines(stdscr, box, lines):
    """Draw (text, color_pair) lines in the center of the box.

    If the lines do not fit in one column, there are two. The first line is
    then the title, in the center above both columns. If two columns are not
    sufficient, the last line is "+N more".
    """
    x, y, w, h = box
    inner_w = max(w - 2, 0)
    max_rows = max(h - 2, 0)  # the rows inside the border
    if max_rows <= 0 or not lines:
        return

    # Write spaces on the full inner area first. stdscr.erase() does not
    # always remove a wide character from the frame before. See
    # CLAUDE/NOTES/design-decisions.md#rwb-wide-character-corruption.
    draw_filled_box(stdscr, y + 1, x + 1, max_rows, inner_w, 0)

    if len(lines) <= max_rows:
        _draw_centered_column(stdscr, x + 1, y + 1, inner_w, max_rows, lines, center_each_line=True)
        return

    header, *rest = lines
    header_text, header_color = header
    header_clipped = wc_truncate(header_text, inner_w)
    try:
        stdscr.addstr(y + 1, centered_x(x + 1, inner_w, header_clipped), header_clipped, header_color)
    except curses.error:
        pass

    # Two columns. All lines of a column start at the same position, because
    # separate centering looks irregular. The two columns are centered
    # together as one block. If each was centered in its own half, there
    # would be a large space between them.
    body_top = y + 2
    body_rows = max(max_rows - 1, 0)
    col_w = max((inner_w - 2) // 2, 1)
    left_lines, right_lines = split_lines_into_columns(rest, body_rows)
    col_gap = 4
    left_w = display_width(_widest_line(left_lines, col_w))
    right_w = display_width(_widest_line(right_lines, col_w))
    combined_w = left_w + (col_gap + right_w if right_lines else 0)
    left_x = x + 1 + max((inner_w - combined_w) // 2, 0)
    right_x = left_x + left_w + col_gap
    _draw_centered_column(stdscr, left_x, body_top, col_w, body_rows, left_lines, center_each_line=False)
    _draw_centered_column(stdscr, right_x, body_top, col_w, body_rows, right_lines, center_each_line=False)


def _widest_line(lines, max_w):
    """The widest line after it is cut to max_w, or "" if there are no lines."""
    if not lines:
        return ""
    return max((wc_truncate(text, max_w) for text, _color in lines), key=display_width)


def split_lines_into_columns(lines: list, max_rows: int) -> tuple[list, list]:
    """Divide the lines into two columns: (left, right).

    Both columns have the same number of lines, or the left one has one
    more. If the left one was filled first, the right one would often be
    much shorter.
    """
    if max_rows <= 0:
        return [], []
    capacity = max_rows * 2
    if len(lines) > capacity:
        shown = lines[:max(capacity - 1, 0)]
        fallback_color = shown[-1][1] if shown else 0
        shown = shown + [(f"+{len(lines) - len(shown)} more", fallback_color)]
    else:
        shown = lines
    half = (len(shown) + 1) // 2
    return shown[:half], shown[half:]


def _draw_centered_column(stdscr, col_x, top_row, col_w, max_rows, lines, center_each_line):
    """Draw one column of lines, centered vertically in max_rows."""
    start_row = top_row + max((max_rows - len(lines)) // 2, 0)
    for i, (text, color) in enumerate(lines):
        row = start_row + i
        if row < top_row or row >= top_row + max_rows:
            continue
        clipped = wc_truncate(text, col_w)
        col = centered_x(col_x, col_w, clipped) if center_each_line else col_x
        draw_width_safe(stdscr, row, col, clipped, color)


def draw_text_panel(stdscr, box, lines, border_color, title=None):
    """Draw a box with lines of text that start at the left edge.

    This is for longer texts. For a short question, see
    draw_centered_lines(). lines contains (text, color_pair).
    """
    x, y, w, h = box

    draw_box_outline(stdscr, y, x, h, w, border_color, title=title)

    inner_w = max(w - 4, 0)
    try:
        for i, (text, color) in enumerate(lines):
            row = y + 1 + i
            if row >= y + h - 1:
                break
            stdscr.addstr(row, x + 2, wc_truncate(text, inner_w), color)
    except curses.error:
        pass


def draw_status_line(stdscr, term_width, text, color_pair):
    """Draw one line at the top left of the screen: a hint or a message.

    It covers the titles of the top boxes. The space at its end separates it
    from the title below.
    """
    try:
        stdscr.addstr(0, 0, wc_truncate(text + " ", term_width), color_pair)
    except curses.error:
        pass


def eighth_block_level(value: int, max_value: int, row_idx: int, num_rows: int) -> int:
    """The part of a bar that one row shows, from 0 (empty) to 8 (full).

    A bar uses num_rows rows. Each row has 8 steps (" ▁▂▃▄▅▆▇█"), so the bar
    moves in small steps. Row 0 is the top. media.py and bars.py use this.
    """
    if num_rows <= 0 or max_value <= 0:
        return 0
    total_levels = num_rows * 8
    scaled = value * total_levels // max_value
    scaled = max(0, min(scaled, total_levels))
    row_base = (num_rows - 1 - row_idx) * 8
    return max(0, min(scaled - row_base, 8))


MARQUEE_STEP_SECONDS = 0.3


def marquee_text(text: str, width: int, now: float) -> str:
    """Return the text, or a part of it that moves if it is wider than `width`.

    The text moves one character each MARQUEE_STEP_SECONDS. The position
    comes only from `now`, so no state is stored. The caller gives
    time.time().
    """
    if width <= 0:
        return ""
    text = printable(text)
    if display_width(text) <= width:
        return text
    gap = "   "
    looped = text + gap
    offset = int(now / MARQUEE_STEP_SECONDS) % len(looped)
    doubled = looped + looped  # a character-index slice never runs off the end
    return wc_truncate(doubled[offset:], width)


def wrap_text(text: str, width: int) -> list[str]:
    """Divide text into lines of a maximum of `width` columns, between words.

    A word that is wider than `width` is cut. The result always has a
    minimum of one line, which can be empty.
    """
    if width <= 0:
        return [""]
    words = printable(text).split(" ")
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}" if current else word
        if display_width(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
            current = ""
        while display_width(word) > width:
            chunk = wc_truncate(word, width)
            if not chunk:
                # Not even one character fits. Stop, or this loop never
                # ends.
                break
            lines.append(chunk)
            word = word[len(chunk):]
        current = word
    if current or not lines:
        lines.append(current)
    return lines


def format_shortcut(key_name: str) -> str:
    """Change a key into text for the screen: "Ctrl+L" -> "[^L]"."""
    if key_name.startswith("Ctrl+"):
        return f"[^{key_name[len('Ctrl+'):].upper()}]"
    return f"[{key_name}]"
