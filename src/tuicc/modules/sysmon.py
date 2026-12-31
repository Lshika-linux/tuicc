"""System monitor module: a list of windows with their CPU and RAM, a grid of
system values, and one row for problems.

Enter on a window expands its row with CLOSE, KILL and NICE. NICE opens a
field for a number. If the problems row is selected, the preview shows the
details.

See CLAUDE/NOTES/design-decisions.md#sysmon-module-design.
"""

import curses
import os

from tuicc.keybinds import key_label
from tuicc.modules import launcher as launcher_mode
from tuicc.navigation import NavItem
from tuicc.procmon import renice
from tuicc.render_utils import action_positions, draw_box_outline, draw_centered_lines, display_width, wc_ljust, wc_truncate
from tuicc.sensors import describe_sensor
from tuicc.windowed_list import VISIBLE_SLOTS, header_with_count, section_nav_indices, section_rows, window_start

WINDOW_ACTIONS = ["close", "kill", "nice"]

_expanded_window_id = None  # str | None: the window whose actions are open
_nice_target = None  # {"window_id", "pid", "current"} | None, set while the NICE field is open
_nice_input = ""


# ---------- expand/collapse (level 1 <-> level 2) ----------

def is_expanded() -> bool:
    return _expanded_window_id is not None


def collapse() -> str | None:
    """Close the open row and return its window id, or None if no row is open.

    The caller then selects "sysmon:<window_id>:row", see collapse() in
    media.py.
    """
    global _expanded_window_id
    window_id = _expanded_window_id
    _expanded_window_id = None
    return window_id


def _reconcile_expanded_state(windows: list) -> None:
    """Close the open row if its window does not exist now."""
    global _expanded_window_id
    if _expanded_window_id is None:
        return
    if not any(w.window_id == _expanded_window_id for w in windows):
        _expanded_window_id = None


# ---------- NICE input (main.py's mode_stack "sysmon_nice" tier) ----------

def is_editing_nice() -> bool:
    return _nice_target is not None


def start_nice_edit(window_id: str, pid: int, current: int | None) -> None:
    global _nice_target, _nice_input
    _nice_target = {"window_id": window_id, "pid": pid, "current": current}
    _nice_input = ""


def handle_nice_key(key: int) -> bool:
    """Process one key of the NICE field. Return False on Esc. Only digits are
    possible, because the range is 0 to 19.
    """
    global _nice_target, _nice_input
    if key == 27:  # Escape
        _nice_target = None
        _nice_input = ""
        return False
    if key in (curses.KEY_BACKSPACE, 127, 8):
        _nice_input = _nice_input[:-1]
        return True
    if 48 <= key <= 57:  # '0'-'9'
        _nice_input += chr(key)
    return True


def apply_nice_edit() -> tuple[str, int] | None:
    """Set the new NICE value and return (window_id, value).

    If the text is not a number from 0 to 19, return None, and the field
    stays open. If the system refuses the change, close the field and raise
    an OSError, which main.py shows. A normal user can only increase the
    value.
    """
    global _nice_target, _nice_input
    if _nice_target is None:
        return None
    try:
        value = int(_nice_input)
    except ValueError:
        return None
    if not (0 <= value <= 19):
        return None
    window_id = _nice_target["window_id"]
    pid = _nice_target["pid"]
    _nice_target = None
    _nice_input = ""
    renice(pid, value)
    return window_id, value


# ---------- selection / windowing ----------

def _selected_window_index(windows: list, selected_id: str | None, expanded_window_id: str | None) -> int | None:
    """The index of the selected window, or None. An expanded window comes
    first.
    """
    target = expanded_window_id
    if target is None and selected_id and selected_id.startswith("sysmon:") and selected_id.endswith(":row"):
        target = selected_id.split(":")[1]
    if target is None:
        return None
    for i, w in enumerate(windows):
        if w.window_id == target:
            return i
    return None


def visible_window_ids(windows: list, selected_id: str | None, visible_slots: int = VISIBLE_SLOTS) -> set:
    """The ids of the windows that are visible in the list.

    main.py asks for the pid of only these windows, before the background
    thread reads their values. On i3, resolve_pid() is an X11 call and can
    be slow. See procmon.py for why it runs in the main thread.
    """
    selected_index = _selected_window_index(windows, selected_id, _expanded_window_id)
    start = window_start(len(windows), selected_index, visible_slots)
    return {w.window_id for w in windows[start:start + visible_slots]}


def _resource_drain_key(cpu_percent: float | None, rss_kb: int | None):
    """Sort by CPU, then by memory. Unknown values come last."""
    return (cpu_percent is None, -(cpu_percent or 0), rss_kb is None, -(rss_kb or 0))


def sort_windows_by_drain(windows: list, known_stats: list | None = None) -> list:
    """Sort the windows, with the highest CPU use first.

    Usually the windows contain their values. The list of main.py does not,
    so it gives `known_stats`, the last known values. Then
    visible_window_ids() uses the same sequence as the screen.
    """
    lookup = {s.window_id: s for s in known_stats} if known_stats is not None else None

    def key(w):
        if lookup is not None:
            stat = lookup.get(w.window_id)
            cpu, rss = (stat.cpu_percent, stat.rss_kb) if stat is not None else (None, None)
        else:
            cpu, rss = w.cpu_percent, w.rss_kb
        return _resource_drain_key(cpu, rss)

    return sorted(windows, key=key)


def _pid_for_window(ctx, window_id: str) -> int | None:
    windows = ctx.status.get("windows") if ctx.status is not None else None
    for w in (windows or []):
        if w.window_id == window_id:
            return w.pid
    return None


def _current_nice(pid: int) -> int | None:
    """The current NICE value, or None if it cannot be read. The field then
    opens without it.
    """
    try:
        return os.getpriority(os.PRIO_PROCESS, pid)
    except (ProcessLookupError, PermissionError, OSError):
        return None


def _friendly_app_name(app_id: str | None) -> str:
    """The name of the app ("Firefox") for an app_id ("firefox").

    It comes from the .desktop files. If there is none, the result is the
    app_id. See CLAUDE/NOTES/design-decisions.md#sysmon-stats-grid.
    """
    if not app_id:
        return "?"
    app_l = app_id.lower()
    for name, _exec_cmd, app_id_hint in launcher_mode.get_apps():
        if app_id_hint.lower() == app_l:
            return name
    return app_id


def _format_window_label(win_stat, available_w: int) -> str:
    """The text of a window row: "[13% 24M] Visual Studio Code…".

    The numbers are always complete. The name gets the space that remains.
    See CLAUDE/NOTES/design-decisions.md#sysmon-stats-grid.
    """
    cpu_str = f"{win_stat.cpu_percent:.0f}%" if win_stat.cpu_percent is not None else "?%"
    ram_str = f"{win_stat.rss_kb / 1024:.0f}M" if win_stat.rss_kb is not None else "?M"
    stats_str = f"[{cpu_str} {ram_str}]"
    # An app can set any app_id, so its width is measured in columns.
    name = _friendly_app_name(win_stat.app_id)

    name_w = max(available_w - len(stats_str) - 1, 0)  # -1 for the space between stats and name
    if display_width(name) > name_w:
        name = (wc_truncate(name, max(name_w - 1, 0)) + "…") if name_w > 0 else ""

    return f"{stats_str} {name}" if name else stats_str


# ---------- middle "compact stats" section ----------

# The labels that are not only the name of the metric. RAM shows used and
# available, DISK shows used and free.
DEFAULT_LABELS = {"ram": "RAM[U/A]", "disk": "DISK[U/F]"}

# The space between two columns of the grid.
GRID_GAP = 2


def _segments_len(segments: list[tuple[str, str]]) -> int:
    return sum(display_width(text) for text, _role in segments)


def _grid_column(cells: list[tuple[str, list[tuple[str, str]]]]) -> list[list[tuple[str, str]]]:
    """Make the cells of one column from (label, value_segments).

    A cell is a list of (text, role). The role is "label", "value",
    "warning" or "urgent", and draw() selects the color. The values start
    below each other.
    """
    label_w = max(display_width(label) for label, _segments in cells)
    return [[(f"{wc_ljust(label, label_w)} ", "label"), *segments] for label, segments in cells]


def _severity_role(value: float | None, warning: float, urgent: float) -> str:
    """The role for a value: "value", "warning" or "urgent".

    "urgent" is examined first. If the value is None (not known), the role
    is "value".
    """
    if value is None:
        return "value"
    if value >= urgent:
        return "urgent"
    if value >= warning:
        return "warning"
    return "value"


def _pct_text(value: float | None) -> str:
    return f"{value:.0f}%" if value is not None else "?%"


def _temp_text(value: float | None) -> str:
    return f"{value:.0f}°C" if value is not None else "?°C"


def _gib_text(value: float) -> str:
    """From 10 up there are no decimals, so that a computer with much memory
    does not need a wider column.
    """
    return f"{value:.1f}" if round(value, 1) < 10 else f"{value:.0f}"


def _compute_metric_cell(metric: str, sysinfo_data: dict | None, sensors_data: dict | None,
                          block: dict) -> tuple[str, list[tuple[str, str]]]:
    """Make (label, value_segments) for one [[sysmon.block]] entry.

    `block` contains the limits. If a limit is None, it does not apply. An
    unknown value is "?", not 0.
    """
    label = block.get("label") or DEFAULT_LABELS.get(metric, metric.upper())
    warning, urgent = block.get("warning"), block.get("urgent")
    thresholded = warning is not None and urgent is not None

    def _role(value):
        return _severity_role(value, warning, urgent) if thresholded else "value"

    if metric == "cpu":
        cpu = sysinfo_data.get("cpu_percent") if sysinfo_data else None
        return label, [(_pct_text(cpu), _role(cpu))]

    if metric == "ram":
        ram = sysinfo_data.get("ram") if sysinfo_data else None
        if not ram:
            return label, [("?/? GiB", "value")]
        gib = 1024 * 1024  # RAM is in kB
        # RAM and DISK show amounts, but the color comes from the
        # percentage. See
        # CLAUDE/NOTES/design-decisions.md#sysmon-stats-grid.
        text = f"{_gib_text(ram['used_kb'] / gib)}/{_gib_text(ram['available_kb'] / gib)} GiB"
        return label, [(text, _role(ram["percent"]))]

    if metric == "disk":
        disk = sysinfo_data.get("disk") if sysinfo_data else None
        if not disk or disk.get("used") is None or disk.get("free") is None:
            return label, [("?/? GB", "value")]
        # GB (1e9), because disk sizes usually use it. RAM uses GiB.
        text = f"{disk['used'] / 1e9:.0f}/{disk['free'] / 1e9:.0f} GB"
        return label, [(text, _role(disk.get("percent")))]

    if metric == "load":
        load = sysinfo_data.get("load_average") if sysinfo_data else None
        text = f"{load[0]:.1f}/{load[1]:.1f}/{load[2]:.1f}" if load else "?/?/?"
        return label, [(text, "value")]  # no limits, so no color

    if metric == "cputemp":
        # "CPUTEMP" and not "TEMP", because HOT also shows a temperature.
        # See CLAUDE/NOTES/design-decisions.md#sysmon-stats-grid.
        entry = sensors_data.get("cpu_temp") if sensors_data else None
        value = entry[0] if entry else None
        return label, [(_temp_text(value), _role(value))]

    if metric == "hot":
        entry = sensors_data.get("hottest") if sensors_data else None
        if entry:
            value, chip, feature = entry
            text = f"{_temp_text(value)} ({describe_sensor(chip, feature)})"
            role = _role(value)
        else:
            text, role = "?°C", "value"
        segments = [(text, role)]
        # THROTTLED is in the HOT cell, see
        # CLAUDE/NOTES/design-decisions.md#sysmon-stats-grid.
        if sysinfo_data and sysinfo_data.get("throttled_recently"):
            segments.append((" THROTTLED", "urgent"))
        return label, segments

    if metric == "swap":
        swap_in = sysinfo_data.get("swap_in_kb_s") if sysinfo_data else None
        swap_out = sysinfo_data.get("swap_out_kb_s") if sysinfo_data else None
        text = (f"{swap_in:.0f}↓/{swap_out:.0f}↑ KB/s"
                if swap_in is not None and swap_out is not None else "?/? KB/s")
        return label, [(text, "value")]  # no limits, so no color

    # config.py examines all metric names. If this line is reached,
    # SYSMON_METRICS and this function do not agree.
    raise ValueError(f"No renderer for sysmon metric {metric!r}")


def _format_stats_grid(sysinfo_data: dict | None, sensors_data: dict | None,
                        blocks: list[dict]) -> list[list[tuple[str, str]]]:
    """Make the rows of the grid from the [[sysmon.block]] entries.

    Each `column` value is one column. `row` gives the sequence in the
    column. A disabled block is left out and leaves no empty cell.
    """
    enabled_blocks = [b for b in blocks if b.get("enabled", True)]
    columns: dict[int, list[tuple[str, list[tuple[str, str]]]]] = {}
    for block in sorted(enabled_blocks, key=lambda b: (b["column"], b["row"])):
        cell = _compute_metric_cell(block["metric"], sysinfo_data, sensors_data, block)
        columns.setdefault(block["column"], []).append(cell)

    cells = [_grid_column(columns[c]) for c in sorted(columns)]
    # Each row is a list of (column index, cell). A short column has no cell
    # in the last rows.
    rows = [
        [(c, column[i]) for c, column in enumerate(cells) if i < len(column)]
        for i in range(max(map(len, cells), default=0))
    ]
    # A column is as wide as its longest cell. The last cell of a row has
    # nothing after it, so it can be longer than its column.
    widths = [0] * len(cells)
    for row in rows:
        for c, cell in row[:-1]:
            widths[c] = max(widths[c], _segments_len(cell) + GRID_GAP)

    lines = []
    for row in rows:
        line = []
        for c, cell in row[:-1]:
            line += [*cell, (" " * (widths[c] - _segments_len(cell)), "value")]
        lines.append(line + row[-1][1])
    return lines


# ---------- bottom diagnostics line ----------

def _diagnostics_has_issues(diag: dict | None) -> bool:
    """True if there is a problem. draw() and nav_items() both use this for the
    color. "Not known" is not a problem.
    """
    return diag is not None and diag["summary"] not in ("All clear", "Diagnostics unavailable")


def _diagnostics_summary_text(diag: dict | None) -> str:
    if diag is None:
        return "checking..."
    return diag["summary"]


def _diagnostics_preview_text(diag: dict | None, theme) -> list[tuple[str, int]] | None:
    """The details that the preview shows for the problems row, or None if
    there are no data yet.
    """
    if diag is None:
        return None
    lines = []
    for unit in (diag.get("failed_units") or []):
        lines.append((f"✗ {unit}", theme.get("urgent", 0)))
    for event in (diag.get("oom_events") or []):
        text = f"OOM: {event['message']}"
        if event["count"] > 1:
            text += f" (x{event['count']})"
        lines.append((text[:100], theme.get("urgent", 0)))
    for entry in (diag.get("general_errors") or []):
        text = f"{entry['identifier']}: {entry['message']}"
        if entry["count"] > 1:
            text += f" (x{entry['count']})"
        lines.append((text[:100], theme.get("text", 0)))
    if not lines:
        lines = [("No issues found", theme.get("text", 0))]
    return lines


# ---------- rows, for draw() and nav_items() ----------

def _build_rows(ctx, box_h):
    windows = ctx.status.get("windows") if ctx.status is not None else None
    windows_error = ctx.status.get_error("windows") if ctx.status is not None else None
    sysinfo_data = ctx.status.get("sysinfo") if ctx.status is not None else None
    sensors_data = ctx.status.get("sensors") if ctx.status is not None else None
    diagnostics_data = ctx.status.get("diagnostics") if ctx.status is not None else None

    if windows is not None:
        windows = sort_windows_by_drain(windows)

    _reconcile_expanded_state(windows or [])

    selected_index = _selected_window_index(windows or [], ctx.selected_id, _expanded_window_id)

    rows = [("header", header_with_count("Windows", windows))]
    rows.extend(section_rows(windows, windows_error, selected_index, "window", "window",
                              visible_slots=ctx.config.sysmon_visible_slots))
    rows.append(("spacer", None))
    for line in _format_stats_grid(sysinfo_data, sensors_data, ctx.config.sysmon_blocks):
        rows.append(("stats_line", line))
    rows.append(("diagnostics", diagnostics_data))
    return rows


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme = ctx.theme or {}

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)
    draw_box_outline(stdscr, y, x, h, w, outer_color, title="System")

    if ctx.pending_confirm is not None and ctx.pending_confirm.get("module") == module_name:
        confirm_text = ctx.pending_confirm.get("confirm_text")
        hint = f"{key_label(ctx.config.keybinds['confirm_yes'])}/{key_label(ctx.config.keybinds['confirm_no'])}"
        lines = []
        if confirm_text:
            lines.append((confirm_text, theme.get("urgent", 0)))
        lines.append((hint, theme.get("text", 0)))
        draw_centered_lines(stdscr, box, lines)
        return

    inner_w = max(w - 4, 0)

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

        elif kind == "empty_slot":
            try:
                stdscr.addstr(row, x + 2, wc_truncate(payload, max(inner_w, 0)), theme.get("text", 0) | curses.A_DIM)
            except curses.error:
                pass

        elif kind == "spacer":
            pass

        elif kind == "stats_line":
            # A grid row is a list of (text, role). Each segment has its own
            # color. The row is cut at the end of the box.
            col_x = x + 2
            remaining = max(inner_w, 0)
            role_colors = {
                "label": theme.get("accent", 0),
                "value": theme.get("text", 0),
                "warning": theme.get("warning", 0),
                "urgent": theme.get("urgent", 0),
            }
            try:
                for text, role in payload:
                    if remaining <= 0:
                        break
                    # The name of a sensor comes from the hardware, so it
                    # can contain any character.
                    clipped = wc_truncate(text, remaining)
                    stdscr.addstr(row, col_x, clipped, role_colors.get(role, theme.get("text", 0)))
                    clipped_w = display_width(clipped)
                    col_x += clipped_w
                    remaining -= clipped_w
            except curses.error:
                pass

        elif kind == "diagnostics":
            # The dot shows the state, the color of the text shows the
            # selection.
            diag = payload
            has_issues = _diagnostics_has_issues(diag)
            is_row_selected = "sysmon:diagnostics" == ctx.selected_id

            if diag is None or diag["summary"] == "Diagnostics unavailable":
                dot, dot_color = "○", theme.get("text", 0) | curses.A_DIM
            elif has_issues:
                dot, dot_color = "●", theme.get("urgent", 0)
            else:
                dot, dot_color = "●", theme.get("accent", 0)

            text_color = theme.get("selected", 0) if is_row_selected else theme.get("text", 0)
            attr = curses.A_BOLD if is_row_selected else 0
            summary = _diagnostics_summary_text(diag)
            # The key for "copy" is in the preview_footer, see nav_items().
            rest = wc_truncate(f" {summary}", max(inner_w - 1, 0))
            try:
                stdscr.addstr(row, x + 2, dot, dot_color)
                stdscr.addstr(row, x + 3, rest, text_color | attr)
            except curses.error:
                pass

        elif kind == "window":
            win_stat = payload
            is_this_expanded = win_stat.window_id == _expanded_window_id
            something_expanded = _expanded_window_id is not None

            is_row_selected = f"sysmon:{win_stat.window_id}:row" == ctx.selected_id
            if something_expanded:
                text_color, attr = theme.get("text", 0), curses.A_DIM
            elif is_row_selected:
                text_color, attr = theme.get("selected", 0), curses.A_BOLD
            else:
                text_color, attr = theme.get("text", 0), 0

            positions = action_positions(WINDOW_ACTIONS, x, w)
            actions_start_x = positions[0][1] if positions else (x + w - 1)
            available_w = max(actions_start_x - 1 - (x + 2), 0)
            label = _format_window_label(win_stat, available_w)

            try:
                stdscr.addstr(row, x + 2, wc_truncate(label, available_w), text_color | attr)
            except curses.error:
                pass

            for action, cx in positions:
                base_color = theme.get("urgent", 0) if action in ("close", "kill") else theme.get("text", 0)
                if is_this_expanded:
                    if action == "nice" and is_editing_nice() and _nice_target["window_id"] == win_stat.window_id:
                        text = f"{_nice_input}_"
                    else:
                        text = action.upper()
                    is_selected = f"sysmon:{win_stat.window_id}:{action}" == ctx.selected_id
                    color = theme.get("selected", 0) if is_selected else base_color
                else:
                    text = action.upper()
                    color = base_color | curses.A_DIM
                try:
                    stdscr.addstr(row, cx, text, color)
                except curses.error:
                    pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    x, y, w, h = box
    windows = (ctx.status.get("windows") if ctx.status is not None else None) or []
    windows = sort_windows_by_drain(windows)
    theme = ctx.theme or {}

    items: list[NavItem] = []
    window_rows: list[int] = []

    for i, (kind, payload) in enumerate(_build_rows(ctx, h)):
        row = y + 1 + i
        if row >= y + h - 1:
            break

        if kind == "window":
            win_stat = payload
            if win_stat.window_id == _expanded_window_id:
                for action, cx in action_positions(WINDOW_ACTIONS, x, w):
                    items.append(NavItem(
                        id=f"sysmon:{win_stat.window_id}:{action}",
                        rect=(cx, row, len(action), 1),
                        focus_target=f"{win_stat.window_id}:{action}",
                        target_kind="sysmon_action",
                    ))
            else:
                items.append(NavItem(
                    id=f"sysmon:{win_stat.window_id}:row",
                    rect=(x + 1, row, w - 2, 1),
                    focus_target=win_stat.window_id,
                    target_kind="sysmon_row",
                ))
            window_rows.append(row)

        elif kind == "diagnostics":
            diag = payload
            has_issues = _diagnostics_has_issues(diag)
            items.append(NavItem(
                id="sysmon:diagnostics",
                rect=(x + 1, row, w - 2, 1),
                focus_target=None,
                target_kind="sysmon_diagnostics",
                preview_text=_diagnostics_preview_text(diag, theme),
                preview_urgent=has_issues,
                # The hint for "copy" is in the footer, not in preview_text,
                # because handle_diagnostics() copies the full preview_text.
                # It shows only if there is a problem.
                preview_footer=(
                    [(f"[{key_label(ctx.config.keybinds['confirm'])}] Copy to clipboard", theme.get("urgent", 0))]
                    if has_issues else None
                ),
            ))

    # The hidden items before and after the visible rows, see nav_items() in
    # media.py.
    selected_index = _selected_window_index(windows, ctx.selected_id, _expanded_window_id)
    before_i, after_i = section_nav_indices(len(windows), selected_index,
                                             visible_slots=ctx.config.sysmon_visible_slots)
    window_items = [it for it in items if it.target_kind in ("sysmon_row", "sysmon_action")]
    other_items = [it for it in items if it.target_kind not in ("sysmon_row", "sysmon_action")]
    if before_i is not None and window_rows:
        window_items = [NavItem(
            id=f"sysmon:{windows[before_i].window_id}:row",
            rect=(x + 1, window_rows[0], w - 2, 1),
            focus_target=windows[before_i].window_id, target_kind="sysmon_row",
        )] + window_items
    if after_i is not None and window_rows:
        window_items = window_items + [NavItem(
            id=f"sysmon:{windows[after_i].window_id}:row",
            rect=(x + 1, window_rows[-1], w - 2, 1),
            focus_target=windows[after_i].window_id, target_kind="sysmon_row",
        )]

    return window_items + other_items


def handle_row(ctx, item, cfg):
    """Enter on a window expands its row and selects the first action, see
    handle_row() in media.py.
    """
    global _expanded_window_id
    _expanded_window_id = item.focus_target  # window_id
    ctx.reselect_item_id = f"sysmon:{item.focus_target}:close"
    return False, None


def handle_action(ctx, item, cfg):
    global _expanded_window_id
    window_id, action = item.focus_target.split(":", 1)

    if action == "close":
        ctx.provider.close_window(window_id)
        _expanded_window_id = None
        ctx.reselect_item_id = None
        return False, None

    if action == "kill":
        pid = _pid_for_window(ctx, window_id)
        if pid is None:
            return False, None
        return False, {
            "command": f"kill -9 {pid}",
            "shell_true": False,
            "confirm_text": f"Kill pid {pid}?",
            "dismiss_after_confirm": False,
            "module": "sysmon",
        }

    if action == "nice":
        pid = _pid_for_window(ctx, window_id)
        if pid is None:
            return False, None
        start_nice_edit(window_id, pid, _current_nice(pid))
        return False, None

    return False, None


def handle_diagnostics(ctx, item, cfg):
    """Copy the text of the preview to the clipboard.

    The user can then paste the error into a search or a bug report. A
    message shows if this worked. If there is no text, do nothing.
    """
    if item.preview_text is None:
        return False, None
    text = "\n".join(line for line, _color in item.preview_text)
    if ctx.provider.copy_to_clipboard(text):
        ctx.toast_message = "Copied to clipboard"
    else:
        ctx.toast_message = "⚠ Copy failed — clipboard tool unavailable?"
        ctx.toast_urgent = True
    return False, None


HANDLERS = {
    "sysmon_row": handle_row,
    "sysmon_action": handle_action,
    "sysmon_diagnostics": handle_diagnostics,
}
