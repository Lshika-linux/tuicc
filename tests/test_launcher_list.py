"""The apps a search finds, as the preview lists them, the arrows that
move among them, and what the launcher's own box says meanwhile. Drawn on
a stand-in for the screen, in many sizes.
"""

import curses
from itertools import product

import pytest

import tuicc.modules.launcher as launcher
from tuicc import render_utils
from tuicc.modules.launcher import AppDetails, FoundApps, LauncherState
from tuicc.render_utils import display_width
from tuicc.wm_config_parser import WmConfigInfo

from _curses_stub import FakeStdscr
from _fresh_install_helpers import load_packaged_default_config
from test_draw_smoke import _ctx

THEME = {"text": 1, "accent": 2, "selected": 4}
ARROWS = {"left": curses.KEY_LEFT, "right": curses.KEY_RIGHT, "up": curses.KEY_UP, "down": curses.KEY_DOWN}
NORMAL_PREVIEW = (141, 35)  # of the packaged preset on a 1920x1080 screen
SIZES = [NORMAL_PREVIEW, (82, 17), (58, 6), (30, 10), (300, 80)]


@pytest.fixture
def installed(monkeypatch):
    """installed(34) -> that many apps, the only ones there are"""
    def install(count):
        apps = [(f"{i:03} app", f"app{i} --new", f"app{i}") for i in range(count)]
        monkeypatch.setattr(launcher, "_apps_cache", apps)
        monkeypatch.setattr(launcher, "_apps_stamp", None)
        monkeypatch.setattr(launcher, "_apps_terms", {})
        monkeypatch.setattr(launcher, "_apps_details", {app: AppDetails(app[2], description=f"what {app[2]} is") for app in apps})
        return apps
    return install


def _drawn(apps, selected, size, x=3, y=2):
    """[(row, column, text, color)], counted from the box's own corner."""
    screen = FakeStdscr()
    assert launcher.draw_preview(screen, (x, y, *size), FoundApps(apps, selected), THEME) == size[1]
    return [(row - y, col - x, text, color) for row, col, text, color in screen.calls if text]


def _position(apps, selected, size):
    """Where the one selected app is, as (row, column)."""
    (row, col, *_), = [call for call in _drawn(apps, selected, size) if call[3] == THEME["selected"] | curses.A_BOLD and call[2].startswith("[")]
    return row, col


# ---------- the list ----------

@pytest.mark.parametrize("count", [0, 1, 7, 34, 500])
def test_no_size_makes_it_draw_over_itself_or_out_of_the_box(installed, count):
    apps = installed(count)
    for w, h in [*SIZES, *product((0, 1, 2, 3, 5, 8, 13, 21, 34, 55, 69), range(0, 9))]:
        for selected in {0, count // 2, max(count - 1, 0)}:
            taken = set()
            for row, col, text, _color in _drawn(apps, selected, (w, h)):
                cells = {(row, col + i) for i in range(display_width(text))}
                assert not cells & taken, (w, h, selected, text)
                taken |= cells
                assert 0 < col and col + display_width(text) <= w - 1, (w, h, selected, text)
                assert row in (0, h - 1) if text[0] in "↑↓" else 0 < row < h - 1, (w, h, selected, text)


@pytest.mark.parametrize("size", SIZES)
def test_every_app_can_be_seen_once_it_is_selected(installed, size):
    apps = installed(500)
    for i in [*range(0, 500, 23), 499]:
        assert (apps[i][0], THEME["selected"] | curses.A_BOLD) in [call[2:] for call in _drawn(apps, i, size)]


@pytest.mark.parametrize("count", [33, 34, 35, 66])
def test_all_apps_are_there_at_once_if_they_fit(installed, count):
    apps = installed(count)
    texts = [text for _row, _col, text, _color in _drawn(apps, 0, NORMAL_PREVIEW)]

    assert [text for text in texts if text.endswith(" app")] == [app[0] for app in apps]
    assert f"what app{count - 1} is" in texts
    assert not [text for text in texts if text.endswith("more")]


def test_a_wide_preview_gets_columns_before_it_is_full(installed):
    drawn = _drawn(installed(12), 0, NORMAL_PREVIEW)

    assert [row for row, _col, text, _color in drawn if text.endswith(" app")] == [2, 5, 8, 11, 14, 17] * 2


@pytest.mark.parametrize("found, first, last", [(64, 1, 32), (62, 2, 32), (34, 1, 33), (17, 1, 33), (16, 2, 32), (12, 2, 24), (11, 2, 32), (2, 2, 5)])
def test_there_is_an_empty_row_above_and_below_the_list_if_it_fits(installed, found, first, last):
    rows = [row for row, *_ in _drawn(installed(max(found, 34))[:found], 0, NORMAL_PREVIEW)]

    assert (min(rows), max(rows)) == (first, last)  # of the 33 there are inside


def test_there_are_margins_at_the_sides(installed, monkeypatch):
    apps = installed(34)
    monkeypatch.setattr(launcher, "_apps_details", {app: AppDetails(app[2], description="long" * 30) for app in apps})
    drawn = _drawn(apps, 0, NORMAL_PREVIEW)

    w = NORMAL_PREVIEW[0]
    assert min(col for _row, col, *_ in drawn) == 4  # the border, three empty columns
    assert w - 6 <= max(col + display_width(text) for _row, col, text, _color in drawn) <= w - 4


@pytest.mark.parametrize("count", [1, 9, 34, 45, 66, 200])
def test_no_app_is_left_out_or_cut_to_make_room_for_the_margins(installed, monkeypatch, count):
    apps = installed(count)

    def names(margin, size):
        monkeypatch.setattr(launcher, "SIDE_MARGIN", margin)
        return [text for *_, text, _color in _drawn(apps, 0, size) if text[0] in "0123456789"]

    normal = launcher.SIDE_MARGIN
    for size in product(range(3, 160, 5), (3, 4, 9, 17, 35)):
        assert names(normal, size) == names(0, size), size


@pytest.mark.parametrize("selected, before, after", [
    (0, None, "↓ 18 more"), (15, None, "↓ 18 more"), (16, "↑ 16 more", "↓ 2 more"), (33, "↑ 32 more", None),
])
def test_it_says_how_many_are_on_the_other_pages(installed, selected, before, after):
    drawn = _drawn(installed(34), selected, (30, 10))

    assert [text for row, _col, text, _color in drawn if row == 0] == ([before] if before else [])
    assert [text for row, _col, text, _color in drawn if row == 9] == ([after] if after else [])


@pytest.mark.parametrize("found, step", [(34, 2), (17, 2), (12, 2), (11, 3), (2, 3)])
def test_the_fewer_apps_the_more_space_between_them(installed, found, step):
    rows = sorted({row for row, *_ in _drawn(installed(34)[:found], 0, NORMAL_PREVIEW)})

    assert rows[1] - rows[0] == step
    assert rows[-1] <= NORMAL_PREVIEW[1] - 2


@pytest.mark.parametrize("count, columns, step", [(34, 2, 2), (35, 3, 2), (51, 3, 2), (52, 2, 1), (66, 2, 1), (67, 3, 1)])
def test_a_column_more_comes_before_no_space_between_the_apps(installed, monkeypatch, count, columns, step):
    apps = [(f"{i:03} app with the longest name"[:launcher.MAX_NAME_WIDTH], "app", f"app{i}") for i in range(count)]
    installed(0)
    monkeypatch.setattr(launcher, "_apps_cache", apps)
    monkeypatch.setattr(launcher, "_apps_details", {app: AppDetails("app", description="what it is") for app in apps})
    drawn = _drawn(apps, 0, NORMAL_PREVIEW)

    tags = [(row, col) for row, col, text, _color in drawn if text == "[0]"]
    assert len(tags) == count
    assert len({col for _row, col in tags}) == columns
    assert tags[1][0] - tags[0][0] == step
    assert len([text for *_, text, _color in drawn if text == "what it is"]) == count


def test_the_columns_stay_where_they_are_during_a_search(installed):
    apps = installed(34)
    columns = {col for _row, col, *_ in _drawn(apps, 0, NORMAL_PREVIEW)}

    for found in (30, 18, 3):
        there = {col for _row, col, *_ in _drawn(apps[:found], 0, NORMAL_PREVIEW)}
        assert there == (columns if found > 17 else {col for col in columns if col < 70})


def test_a_long_name_or_description_is_cut_where_the_next_column_starts(installed, monkeypatch):
    app = ("A name that goes on in length", "long", "long")
    apps = [app] * 34
    installed(0)
    monkeypatch.setattr(launcher, "_apps_cache", apps)
    monkeypatch.setattr(launcher, "_apps_details", {app: AppDetails("long", description="word " * 30)})

    first_row = [text for row, _col, text, _color in _drawn(apps, 0, NORMAL_PREVIEW) if row == 1]

    assert first_row == ["[A]", "A name that goes on in…", "word word word word word word wor…"] * 2


@pytest.mark.parametrize("w, described", [(83, False), (84, True)])
def test_there_are_no_scraps_of_descriptions(installed, w, described):
    texts = [text for *_, text, _color in _drawn(installed(34), 0, (w, 17))]

    assert any(text.startswith("what") or text == "…" for text in texts) is described


# ---------- the arrows ----------

# 0 3 6
# 1 4
# 2 5
@pytest.mark.parametrize("key, leads_to", [
    ("down", [1, 2, 3, 4, 5, 6, 0]),
    ("up", [6, 0, 1, 2, 3, 4, 5]),
    ("right", [3, 4, 5, 6, 1, 2, 0]),
    ("left", [6, 4, 5, 0, 1, 2, 3]),
])
def test_arrows_in_a_list_of_seven_in_columns_of_three(installed, key, leads_to):
    apps = installed(7)
    for index, target in enumerate(leads_to):
        state = LauncherState(typing_mode=True, search_selected_index=index, list_rows=3)
        assert _press(state, key) is True
        assert launcher.selected_app(state) == apps[target]


def _press(state, key):
    class Config:
        keybinds = ARROWS
    return launcher.handle_typing_key(state, ARROWS.get(key, key), Config)


@pytest.mark.parametrize("size", SIZES)
def test_left_and_right_lead_to_what_is_beside_it_on_the_screen(installed, size):
    apps = installed(100)
    rows = launcher.list_rows((0, 0, *size))
    first_column = _position(apps, 0, size)[1]
    for index in [*range(0, 100, 3), 98]:
        here = _position(apps, index, size)
        state = LauncherState(typing_mode=True, search_selected_index=index, list_rows=rows)
        _press(state, "right")
        there = _position(apps, state.search_selected_index, size)
        assert there[0] == here[0]
        assert there[1] > here[1] or there[1] == first_column  # in the first column again, further on or from the start
        _press(state, "left")
        assert state.search_selected_index == index


@pytest.mark.parametrize("key, name", [("right", "001 app"), ("down", "001 app"), ("left", "003 app"), ("up", "003 app")])
def test_without_a_preview_every_arrow_goes_along_the_one_row_there_is(installed, key, name):
    installed(4)
    state = LauncherState(typing_mode=True, list_rows=launcher.list_rows(None))

    _press(state, key)

    assert launcher.selected_app(state)[0] == name


@pytest.mark.parametrize("box, rows", [
    (None, 0), ((0, 0, 0, 20), 0), ((0, 0, 80, 0), 0), ((0, 0, 80, 2), 0), ((0, 0, 141, 35), 17), ((0, 0, 10, 3), 1),
])
def test_list_rows_is_none_at_all_when_the_preview_can_t_be_seen(installed, box, rows):
    installed(34)

    assert launcher.list_rows(box) == rows


@pytest.mark.parametrize("key", ARROWS)
def test_an_arrow_with_nothing_found_does_nothing(installed, key):
    installed(4)
    state = LauncherState(typing_mode=True, search_query="zzz", list_rows=2)

    assert _press(state, key) is True

    assert state.search_selected_index == 0


# ---------- what the preview gets ----------

def test_preview_item_holds_the_apps_found_and_which_one_is_selected(installed):
    apps = installed(34)
    state = LauncherState(typing_mode=True, search_selected_index=2)
    assert launcher.preview_item(state).preview_data == FoundApps(apps, 2)

    for char in "033":
        _press(state, ord(char))
    assert launcher.preview_item(state).preview_data == FoundApps([apps[33]], 0)


def test_when_the_selected_app_is_gone_it_goes_on_from_the_last_one(installed):
    # Uninstalled while the list was open.
    installed(3)
    state = LauncherState(typing_mode=True, search_selected_index=9, list_rows=3)
    assert launcher.preview_item(state).preview_data.selected == 2

    _press(state, "up")

    assert state.search_selected_index == 1


def test_there_is_no_preview_item_while_a_workspace_is_picked(installed):
    installed(3)

    assert launcher.preview_item(LauncherState(typing_mode=True, shows_workspace=True)) is None


# ---------- the launcher's own box ----------

@pytest.fixture
def box(installed, tmp_path, monkeypatch):
    """box(...) -> the rows in the launcher's box, as text"""
    installed(34)
    cfg = load_packaged_default_config(tmp_path, monkeypatch)

    def draw(w=100, h=5, keybinds=None, vim_mode=False, **context):
        ctx = _ctx(cfg, focus_id="3:III", active_module="launcher")
        cfg.vim_mode = vim_mode
        cfg.keybinds.update(keybinds or {})
        for name, value in {"typing_mode": True, "launcher_target_name": "III", "launcher_list_rows": 17, **context}.items():
            setattr(ctx, name, value)
        screen = FakeStdscr()
        launcher.draw(screen, (0, 0, w, h), ctx, "launcher")
        rows = [[" "] * w for _ in range(h)]
        for row, col, text, _color in screen.calls:
            for i, char in enumerate(text):
                rows[row][col + i] = char
        return ["".join(row).strip("│ ") for row in rows[1:-1]]

    return draw


def test_the_box_says_what_enter_starts_and_where(box):
    search, modes, app = box(search_query="app", search_selected_index=33)

    assert search.startswith("> app ") and search.endswith(" [PgUp/PgDn] III")
    assert modes.startswith("[Tab] [● Tiled]")
    assert app == "[←↑↓→] 033 app   $ app33 --new"


def test_the_box_lists_the_apps_itself_without_a_preview(box):
    *_, apps = box(launcher_list_rows=0, search_selected_index=1)

    assert apps.startswith("[0] 000 app  [0] 001 app  [0] 002 app")


@pytest.mark.parametrize("where", ["preview", "box", "box without a preview"])
def test_an_emoji_in_a_name_doesn_t_shift_what_comes_after_it(box, monkeypatch, where):
    # curses takes this one for one column, the terminal for two.
    app = ("⚙️ Tune", "tune", "tune")
    monkeypatch.setattr(launcher, "_apps_cache", [app])
    monkeypatch.setattr(launcher, "_apps_details", {app: AppDetails("tune", description="⚙️ too")})
    painted = {}
    monkeypatch.setattr(render_utils, "_wide_glyphs", painted)

    if where == "preview":
        texts = [text for *_, text, _color in _drawn([app], 0, NORMAL_PREVIEW)]
    else:
        texts = box(launcher_list_rows=1 if where == "box" else 0)

    assert not any("⚙️" in text for text in texts)
    assert list(painted.values()) == ["⚙️"] * (2 if where == "preview" else 1)


def test_the_box_goes_by_the_keys_in_the_config(box):
    search, _modes, app = box(keybinds={"launcher_previous_workspace": curses.KEY_F0 + 8, "launcher_next_workspace": curses.KEY_F0 + 9, "left": ord("<")})

    assert search.endswith("[F8/F9] III")
    assert app.startswith("[<↑↓→] ")


@pytest.mark.parametrize("w, end", [(44, " [PgUp/PgDn] III"), (34, "    III"), (26, "opqrst")])
def test_a_long_search_has_the_room_first(box, w, end):
    search, *_ = box(w=w, search_query="abcdefghijklmnopqrst")

    assert search.startswith("> abcdefghijklmnopqrst") and search.endswith(end)


def test_a_low_box_says_the_mode_next_to_the_workspace(box):
    search, app = box(h=4)

    assert search.endswith(" [tiled] [PgUp/PgDn] III")
    assert app.startswith("[←↑↓→] 000 app")


def test_a_low_box_keeps_the_mode_longer_than_the_keys(box):
    search, _app = box(w=34, h=4, search_query="abcdefghijkl")

    assert search == "> abcdefghijkl     [tiled] III"


def test_a_low_box_names_the_rule_too(box):
    search, _app = box(h=4, wm_config=WmConfigInfo(routing_rules={"app0": "3:III"}))

    assert search.endswith(' Routing rule — ws "3:III" [tiled] [PgUp/PgDn] III')


def test_a_box_with_one_row_keeps_it_for_the_search(box):
    assert box(h=3, search_query="00")[0].startswith("> 00 ")


@pytest.mark.parametrize("options, hint", [
    ({}, "start typing to launch apps, Space shows them all"),
    ({"w": 40}, "start typing to launch apps…"),
    ({"keybinds": {"confirm": ord(" ")}}, "start typing to launch apps…"),
    ({"vim_mode": True}, "press I to launch apps…"),
])
def test_the_closed_box_says_how_to_open_it(box, options, hint):
    assert hint in box(typing_mode=False, **options)
