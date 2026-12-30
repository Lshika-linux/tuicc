"""Module "Bars": vertical bars for volume (VOL), brightness (BRI) and battery
(BAT).

BAT is not shown if there is no battery. The bars only show values, the user
cannot change them here. See
CLAUDE/NOTES/design-decisions.md#bars-separate-from-control and
#bars-fill-quantization.
"""

import curses
from dataclasses import dataclass

from tuicc.navigation import NavItem
from tuicc.render_utils import draw_box_outline, draw_centered_lines, eighth_block_level

BAR_W = 3  # columns for each bar, the same as for its label and value
BAR_GAP = 1  # blank column between two bars

# The filled part of a bar changes in steps of 5 %, see _quantize_percent().
BAR_FILL_STEP = 5

# The index is the result of eighth_block_level(), 0..8. draw() does not
# draw level 0.
_BAR_BLOCKS = " ▁▂▃▄▅▆▇█"

# The minimum number of rows for bars: the value, one row of the bar, and
# the label. If the box is lower, draw() shows one line of text.
_MIN_CONTENT_ROWS_FOR_BARS = 3


@dataclass
class BarSpec:
    label: str  # "VOL", "BRI" or "BAT", always 3 characters
    percent: int | None  # 0-100, or None: the bar is empty
    readout: str  # the text above the bar, see _readout()
    dim: bool  # the full bar is dim, for a muted volume
    urgent: bool  # the text above the bar is urgent, after a poll error
    charging: bool = False  # BAT only: the bar has the accent color
    plugged: bool = False  # BAT only: a charger is connected but does not charge


def _readout(percent: int | None, special: str | None = None) -> str:
    """The text above the bar, always 3 characters.

    "100%" and "0%" do not fit, so they have their own names.

        special         -> the text of the caller ("MUT"/"CHG"/"---")
        percent None    -> "---"
        percent >= 100  -> "MAX"
        percent <= 0    -> "MIN"
        other values    -> "NN%"
    """
    if special is not None:
        return special
    if percent is None:
        return "---"
    percent = max(0, min(100, percent))
    if percent >= 100:
        return "MAX"
    if percent <= 0:
        return "MIN"
    return f"{percent:2d}%"


def _vol_spec(sinks: list | None, error: str | None) -> BarSpec:
    """The volume bar. `sinks` is a list of AudioSink, or None after a poll
    error. An empty list is not an error, so the text is then not urgent.
    """
    if sinks is None:
        return BarSpec("VOL", None, _readout(None), dim=False, urgent=error is not None)
    default = next((s for s in sinks if s.is_default), None)
    if default is None:
        return BarSpec("VOL", None, _readout(None), dim=False, urgent=False)
    if default.muted:
        return BarSpec("VOL", default.volume, _readout(None, special="MUT"), dim=True, urgent=False)
    return BarSpec("VOL", default.volume, _readout(default.volume), dim=False, urgent=False)


def _bri_spec(percent: int | None, error: str | None) -> BarSpec:
    if percent is None:
        return BarSpec("BRI", None, _readout(None), dim=False, urgent=error is not None)
    return BarSpec("BRI", percent, _readout(percent), dim=False, urgent=False)


def _bat_spec(data: dict | None, error: str | None) -> BarSpec | None:
    """The battery bar.

    `data` is None if there is no battery, or if the last poll failed.
    draw() leaves out the bar in the first case. For the three states, see
    CLAUDE/NOTES/design-decisions.md#bars-battery-states.
    """
    if data is None:
        if error is not None:
            return BarSpec("BAT", None, _readout(None), dim=False, urgent=True)
        return None
    if data["status"] == "Charging":
        return BarSpec("BAT", data["percent"], _readout(None, special="CHG"),
                        dim=False, urgent=False, charging=True)
    if data.get("ac_online"):
        return BarSpec("AC", data["percent"], _readout(data["percent"]),
                        dim=False, urgent=False, plugged=True)
    return BarSpec("BAT", data["percent"], _readout(data["percent"]), dim=False, urgent=False)


def _collect_bars(ctx) -> list[BarSpec]:
    if ctx.status is None:
        return []
    sinks = ctx.status.get("audio")
    audio_error = ctx.status.get_error("audio")
    brightness_pct = ctx.status.get("brightness")
    brightness_error = ctx.status.get_error("brightness")
    battery_data = ctx.status.get("battery")
    battery_error = ctx.status.get_error("battery")

    specs = [
        _vol_spec(sinks, audio_error),
        _bri_spec(brightness_pct, brightness_error),
        _bat_spec(battery_data, battery_error),
    ]
    return [s for s in specs if s is not None]


def _quantize_percent(percent: int, step: int = BAR_FILL_STEP) -> int:
    """Round to the nearest multiple of `step`, 0-100. This is only for the
    filled part of the bar. The text shows the exact value.
    """
    percent = max(0, min(100, percent))
    if step <= 0:
        return percent
    return max(0, min(100, round(percent / step) * step))


def _compact_fallback_line(specs: list[BarSpec]) -> str:
    return "   ".join(f"{s.label} {s.readout}" for s in specs)


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme = ctx.theme or {}

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)
    draw_box_outline(stdscr, y, x, h, w, outer_color, title="Bars")

    specs = _collect_bars(ctx)
    if not specs:
        try:
            stdscr.addstr(y + 1, x + 2, "(no bars available)", theme.get("text", 0) | curses.A_DIM)
        except curses.error:
            pass
        return

    content_rows = h - 2
    if content_rows < 1:
        return

    if content_rows < _MIN_CONTENT_ROWS_FOR_BARS:
        draw_centered_lines(stdscr, box, [(_compact_fallback_line(specs), theme.get("text", 0))])
        return

    inner_w = max(w - 2, 0)
    specs = specs[:(inner_w + BAR_GAP) // (BAR_W + BAR_GAP)]  # as many as fit
    total_w = len(specs) * BAR_W + (len(specs) - 1) * BAR_GAP
    start_x = x + 1 + max((inner_w - total_w) // 2, 0)

    label_row = y + h - 2
    bar_bottom = label_row - 1
    bar_rows = content_rows - 2
    readout_row = bar_bottom - bar_rows

    label_color = theme.get("text", 0) | curses.A_DIM

    for i, spec in enumerate(specs):
        bx = start_x + i * (BAR_W + BAR_GAP)

        if spec.urgent:
            readout_color = theme.get("urgent", 0) | curses.A_BOLD
            fill_color = theme.get("text", 0)
        elif spec.dim:
            readout_color = theme.get("text", 0) | curses.A_DIM
            fill_color = theme.get("text", 0) | curses.A_DIM
        elif spec.charging:
            readout_color = theme.get("accent", 0) | curses.A_BOLD
            fill_color = theme.get("accent", 0) | curses.A_BOLD
        else:
            # This includes "plugged". Only its label is different.
            readout_color = theme.get("accent", 0) | curses.A_BOLD
            fill_color = theme.get("text", 0) | curses.A_BOLD

        try:
            stdscr.addstr(readout_row, bx, spec.readout.rjust(BAR_W), readout_color)
        except curses.error:
            pass

        raw_value = spec.percent if spec.percent is not None else 0
        value = _quantize_percent(raw_value)  # only for the bar, the text is exact
        for row_offset in range(bar_rows):
            row = bar_bottom - row_offset  # row_offset=0 is the BOTTOMMOST row (0% start)
            row_idx = bar_rows - 1 - row_offset  # 0 is the top row

            level = eighth_block_level(value, 100, row_idx, bar_rows)
            if level == 0:
                continue  # draw nothing, so that the background of the terminal shows
            glyph = _BAR_BLOCKS[level]

            try:
                stdscr.addstr(row, bx, glyph * BAR_W, fill_color)
            except curses.error:
                pass

        try:
            stdscr.addstr(label_row, bx, spec.label.ljust(BAR_W), label_color)
        except curses.error:
            pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    """Empty, because the user cannot change the bars yet."""
    return []
