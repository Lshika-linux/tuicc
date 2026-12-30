"""One-time curses color pair setup, run once at startup.

Kept separate from theme.py (which stays pure and curses-free, testable
without a running screen) and render_utils.py (drawing helpers called
every frame, not once at startup).
"""

import curses

from tuicc.theme import BASIC_THEME


def _has_color(color: int) -> bool:
    """Whether the terminal has this color. init_pair() raises for one it
    doesn't have."""
    return color < getattr(curses, "COLORS", 256)  # only there once start_color() ran


def setup_theme(theme_config: dict) -> dict:
    curses.start_color()
    curses.use_default_colors()
    return reassign_theme_pairs(theme_config)


def reassign_theme_pairs(theme_config: dict) -> dict:
    """Make one curses pair for each role of the theme.

    This can run again while tuicc runs, and the new colors then show
    immediately. The number of each pair stays the same if the sequence of
    the roles does.

    All pairs have the background color of the theme, not -1. The value -1
    is the background of the terminal and not that of the theme. Text would
    then have a box of a different color around it.
    """
    pairs = {}
    pair_number = 1
    theme_config = {
        role: color if _has_color(color) else BASIC_THEME.get(role, -1) for role, color in theme_config.items()
    }
    bg_color = theme_config.get("background", -1)

    for role, color_value in theme_config.items():
        if role == "background":
            curses.init_pair(pair_number, -1, color_value)
        else:
            curses.init_pair(pair_number, color_value, bg_color)
        pairs[role] = curses.color_pair(pair_number)
        pair_number += 1

    return pairs


def apply_background(stdscr, theme_pairs: dict) -> None:
    """Set the background of all cells that have no color pair.

    The pairs of the theme already contain the background color, see
    reassign_theme_pairs(). Cells with pair 0 do not, and curses cannot
    change pair 0. If the theme has no "background", use the color of the
    terminal.
    """
    stdscr.bkgd(" ", theme_pairs.get("background", curses.color_pair(0)))


def assign_control_toggle_pairs(control_toggles: list, start_pair_number: int, bg_color: int = -1) -> dict:
    """Make the curses pairs for the colors of [[control.toggle.state]]:
    {(toggle index, state index): pair}.

    start_pair_number must be the first number after the pairs of the theme.
    A state without a color, or with a color that the terminal does not
    have, is not in the result. bg_color is the background of the theme, see
    reassign_theme_pairs().
    """
    pairs = {}
    pair_number = start_pair_number
    bg_color = bg_color if _has_color(bg_color) else BASIC_THEME["background"]
    for i, toggle in enumerate(control_toggles):
        for j, state in enumerate(toggle["states"]):
            if state["color"] is None or not _has_color(state["color"]):
                continue
            curses.init_pair(pair_number, state["color"], bg_color)
            pairs[(i, j)] = curses.color_pair(pair_number)
            pair_number += 1
    return pairs
