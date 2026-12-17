"""Emoji that are wide only through a variation selector are painted
outside curses, which miscounts them — see draw_width_safe().
"""

import curses

import pytest

from tuicc import render_utils
from tuicc.render_utils import WIDE_BLANK, draw_width_safe, flush_wide_glyphs


class GridStdscr:
    """Remembers text per start position, enough to read cells back."""

    def __init__(self):
        self.cells = {}

    def addstr(self, row, col, text, attr=0):
        self.cells[(row, col)] = text

    def instr(self, row, col, n):
        return self.cells.get((row, col), " ").encode()[:n]

    def inch(self, row, col):
        return 0


@pytest.fixture(autouse=True)
def terminal(monkeypatch):
    colors = {"background": -1}
    render_utils._wide_glyphs.clear()
    monkeypatch.setattr(curses, "pair_number", lambda attr: 0)
    monkeypatch.setattr(curses, "pair_content", lambda pair: (7, colors["background"]))
    monkeypatch.setattr(curses, "tigetstr", lambda name: b"setab")
    monkeypatch.setattr(curses, "tparm", lambda cap, n: b"<bg%d>" % n)
    yield colors
    render_utils._wide_glyphs.clear()


def _flush(stdscr):
    written = []
    flush_wide_glyphs(stdscr, written.append)
    return b"".join(written).decode()


def test_curses_gets_a_wide_blank_instead_of_the_emoji():
    stdscr = GridStdscr()
    draw_width_safe(stdscr, 3, 6, "☁️8°C", 0)
    assert stdscr.cells == {(3, 6): WIDE_BLANK, (3, 8): "8°C"}


def test_flush_paints_the_emoji_at_its_own_cell_and_restores_the_cursor():
    stdscr = GridStdscr()
    draw_width_safe(stdscr, 3, 6, "☁️8°C", 0)
    out = _flush(stdscr)
    assert "\x1b[4;7H☁️" in out  # escape sequences count from 1
    assert out.startswith("\x1b7") and out.endswith("\x1b8")


def test_natively_wide_emoji_still_goes_through_curses():
    stdscr = GridStdscr()
    draw_width_safe(stdscr, 3, 6, "⛅3°C", 0)
    assert stdscr.cells[(3, 6)] == "⛅"
    assert _flush(stdscr) == ""


def test_every_emoji_on_a_line_is_painted():
    stdscr = GridStdscr()
    draw_width_safe(stdscr, 0, 0, "a ☁️ b ☀️", 0)
    out = _flush(stdscr)
    assert "\x1b[1;3H☁️" in out
    assert "\x1b[1;8H☀️" in out


def test_emoji_covered_by_later_content_is_not_painted():
    stdscr = GridStdscr()
    draw_width_safe(stdscr, 3, 6, "☁️", 0)
    stdscr.addstr(3, 6, "dialog")
    assert _flush(stdscr) == ""


def test_flush_forgets_the_frame_it_painted():
    stdscr = GridStdscr()
    draw_width_safe(stdscr, 3, 6, "☁️", 0)
    _flush(stdscr)
    assert _flush(stdscr) == ""


def test_emoji_keeps_the_theme_background(terminal):
    terminal["background"] = 236
    stdscr = GridStdscr()
    draw_width_safe(stdscr, 3, 6, "☁️", 0)
    assert "<bg236>" in _flush(stdscr)


def test_emoji_that_did_not_fit_is_not_painted():
    class FullStdscr(GridStdscr):
        def addstr(self, row, col, text, attr=0):
            raise curses.error

    stdscr = FullStdscr()
    draw_width_safe(stdscr, 3, 6, "☁️", 0)
    assert _flush(stdscr) == ""


def test_cell_gone_after_a_terminal_resize_is_skipped():
    class ShrunkStdscr(GridStdscr):
        def instr(self, row, col, n):
            raise curses.error

    stdscr = ShrunkStdscr()
    draw_width_safe(stdscr, 3, 6, "☁️", 0)
    assert _flush(stdscr) == ""
