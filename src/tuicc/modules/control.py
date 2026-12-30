"""Module "Control": one row for each [[control.toggle]] in the config.

There is no code for a specific toggle. Enter selects the next state. A
switch with two states and a toggle with more states work the same, see
control.py in the parent package.
"""

import curses
import time

from tuicc.navigation import NavItem
from tuicc.render_utils import draw_box_outline
from tuicc import control


def required_fh(cfg) -> int:
    """The number of rows: one for each toggle, and 2 for the border. If there
    are no toggles, one row is necessary for the message.
    """
    return max(len(cfg.control_toggles), 1) + 2


def _state_index(states: list[dict], current_name: str | None) -> int | None:
    if current_name is None:
        return None
    for i, state in enumerate(states):
        if state["name"] == current_name:
            return i
    return None


def _state_by_name(states: list[dict], name: str) -> dict:
    for state in states:
        if state["name"] == name:
            return state
    raise ValueError(f"no state named {name!r} in {[s['name'] for s in states]}")


def _toggle_dot_color(ctx, toggle_index: int, state_index: int | None, theme: dict) -> int:
    """The color of the dot. If the state has no color in the config or is not
    known, use the accent color.
    """
    if state_index is None:
        return theme.get("accent", 0)
    return ctx.control_colors.get((toggle_index, state_index), theme.get("accent", 0))


def _is_binary(states: list[dict]) -> bool:
    """True if the toggle has 2 states. The dot is then sufficient to show the
    state. For 3 or more states, the row also shows the name of the state.
    """
    return len(states) == 2


def _dot_glyph(is_binary: bool, current_name: str | None, state_index: int | None) -> str:
    """The dot: ● or ○.

    With 2 states, ● is the first state in the config ("on"). ○ is the
    second state or a state that is not known. With more states, ● means
    only that the state is known.
    """
    if is_binary:
        return "●" if state_index == 0 else "○"
    return "●" if current_name is not None else "○"


def _row_suffix(kind: str, is_binary: bool, current_name: str | None, error: str | None) -> str:
    """The text after the label: an error, or the name of the state if there
    are more than 2 states.
    """
    if kind == "action_error":
        return " [ERROR]"
    if kind == "poll_error":
        return f" ({error})"
    if is_binary:
        return ""
    if current_name is not None:
        return f" [{current_name}]"
    return ""


def _row_kind(current_name: str | None, error: str | None, action_error: str | None, pending: bool) -> str:
    """How to draw the row: "pending", "action_error", "poll_error" or
    "normal", in this priority. An error of an action comes before an error
    of a poll, because the user caused it.
    """
    if pending:
        return "pending"
    if action_error:
        return "action_error"
    if current_name is None and error:
        return "poll_error"
    return "normal"


def _pending_blink_style(theme):
    """Alternate between selected and dim two times each second."""
    blink_on = int(time.time() * 2) % 2 == 0
    if blink_on:
        return theme.get("selected", 0), curses.A_BOLD
    return theme.get("text", 0), curses.A_DIM


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme = ctx.theme or {}
    toggles = ctx.config.control_toggles

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)
    draw_box_outline(stdscr, y, x, h, w, outer_color, title="Control")

    if not toggles:
        try:
            stdscr.addstr(y + 1, x + 2, "(no toggles configured)", theme.get("text", 0) | curses.A_DIM)
        except curses.error:
            pass
        return

    inner_w = max(w - 4, 0)
    for i, toggle in enumerate(toggles):
        row = y + 1 + i
        if row >= y + h - 1:
            break

        is_selected = f"control:{i}" == ctx.selected_id
        current_name = ctx.status.get(f"toggle:{i}") if ctx.status is not None else None
        error = ctx.status.get_error(f"toggle:{i}") if ctx.status is not None else None
        action_error = ctx.status.get_action_error(f"toggle:{i}") if ctx.status is not None else None
        pending = ctx.status is not None and ctx.status.is_pending(f"toggle:{i}", i)

        kind = _row_kind(current_name, error, action_error, pending)
        binary = _is_binary(toggle["states"])

        if kind == "pending":
            text_color, attr = _pending_blink_style(theme)
            dot, dot_color = "●", (text_color | attr)
        elif kind == "action_error":
            # The command failed. The user must see this.
            dot, dot_color = "⚠", theme.get("urgent", 0)
            text_color, attr = theme.get("urgent", 0), curses.A_BOLD
        elif kind == "poll_error":
            # The last poll failed. This is not the same as "not polled
            # yet".
            dot, dot_color = "⚠", theme.get("urgent", 0)
            text_color, attr = theme.get("urgent", 0), 0
        else:
            state_index = _state_index(toggle["states"], current_name)
            dot = _dot_glyph(binary, current_name, state_index)
            dot_color = _toggle_dot_color(ctx, i, state_index, theme)
            text_color = theme.get("selected", 0) if is_selected else theme.get("text", 0)
            attr = curses.A_BOLD if is_selected else 0

        label = toggle["label"]
        suffix = _row_suffix(kind, binary, current_name, error)
        rest = f" {label}{suffix}"[:max(inner_w - 1, 0)]
        try:
            stdscr.addstr(row, x + 2, dot, dot_color)
            stdscr.addstr(row, x + 3, rest, text_color | attr)
        except curses.error:
            pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    x, y, w, h = box
    toggles = ctx.config.control_toggles
    theme = ctx.theme or {}

    items = []
    for i, toggle in enumerate(toggles):
        row = y + 1 + i
        if row >= y + h - 1:
            break

        current_name = ctx.status.get(f"toggle:{i}") if ctx.status is not None else None
        action_error = ctx.status.get_action_error(f"toggle:{i}") if ctx.status is not None else None
        next_name = control.next_state_name(toggle["states"], current_name)
        next_command = _state_by_name(toggle["states"], next_name)["command"]
        preview_text = [
            (f"> {toggle['label']}: {current_name or '?'} → {next_name} <", theme.get("accent", 0)),
            (f"$ {next_command}", theme.get("text", 0)),
        ]
        if toggle["shell_true"]:
            preview_text.append(("!! SHELL=TRUE !!", theme.get("urgent", 0)))
        if action_error:
            # The output of the command that failed. Each line is a separate
            # entry, because draw_centered_lines() puts each entry on one
            # row. A "\n" in an entry would move the text out of the box.
            for line in action_error.splitlines():
                preview_text.append((f"⚠ {line}", theme.get("urgent", 0)))

        items.append(NavItem(
            id=f"control:{i}",
            rect=(x + 1, row, w - 2, 1),
            focus_target=toggle["label"],
            target_kind="control_toggle",
            preview_text=preview_text,
        ))
    return items


TARGET_KIND = "control_toggle"


def handle(ctx, item, cfg):
    """Go to the next state. pending_key is the index of the toggle, because
    each toggle can do only one change at a time.
    """
    toggle_index = int(item.id.split(":")[1])
    toggle = cfg.control_toggles[toggle_index]
    current_name = ctx.status.get(f"toggle:{toggle_index}")
    target_name = control.next_state_name(toggle["states"], current_name)
    ctx.status.request_action(f"toggle:{toggle_index}", "advance", target_name, pending_key=toggle_index)
    return False, None
