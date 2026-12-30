"""The apps a search finds, as the preview lists them, the arrows that
move among them, and what the launcher's own box says meanwhile. Drawn on
a stand-in for the screen, in many sizes.
"""

import curses
from itertools import groupby, product

import pytest

import tuicc.modules.launcher as launcher
from tuicc import render_utils
from tuicc.modules.launcher import AppDetails, FoundApps, LauncherState
from tuicc.render_utils import display_width
from tuicc.wm_config_parser import WmConfigInfo

from _curses_stub import FakeStdscr
from _fresh_install_helpers import load_packaged_default_config
from test_draw_smoke import _ctx

TEXT, ACCENT, SELECTED = 256, 512, 1024  # curses keeps its own flags further up
THEME = {"text": TEXT, "accent": ACCENT, "selected": SELECTED}
BAR = SELECTED | curses.A_REVERSE | curses.A_BOLD
ARROWS = {"left": curses.KEY_LEFT, "right": curses.KEY_RIGHT, "up": curses.KEY_UP, "down": curses.KEY_DOWN}
NORMAL_PREVIEW = (141, 35)  # of the packaged preset on a 1920x1080 screen
SMALL_PREVIEW = (82, 17)  # and on one with a third less of everything
SIZES = [NORMAL_PREVIEW, SMALL_PREVIEW, (58, 6), (30, 10), (300, 80)]


@pytest.fixture
def installed(monkeypatch):
    """installed(34) -> that many apps, the only ones there are"""
    def install(count, name="{:03} app", description="what app{} is"):
        apps = [(name.format(i), f"app{i} --new", f"app{i}") for i in range(count)]
        only(apps, {app: description.format(i) for i, app in enumerate(apps)})
        return apps

    def only(apps, descriptions, terms={}):
        monkeypatch.setattr(launcher, "_apps_cache", apps)
        monkeypatch.setattr(launcher, "_apps_stamp", None)
        monkeypatch.setattr(launcher, "_apps_terms", terms)
        monkeypatch.setattr(launcher, "_apps_details", {app: AppDetails(app[2], description=descriptions[app]) for app in apps})

    install.only = only
    return install


def _drawn(apps, selected, size, query="", x=3, y=2):
    """[(row, column, text, color)], counted from the box's own corner."""
    screen = FakeStdscr()
    assert launcher.draw_preview(screen, (x, y, *size), FoundApps(apps, selected, query), THEME) == size[1]
    return [(row - y, col - x, text, color) for row, col, text, color in screen.calls if text]


def _rows(drawn):
    """{row: what can be read in it}, from the left edge of the box on"""
    rows = {}
    for row, col, text, _color in drawn:
        line = rows.setdefault(row, [" "] * 400)
        line[col:col + len(text)] = text
    return {row: "".join(line).rstrip() for row, line in rows.items()}


def _marked(drawn, row):
    """What can be read in row, with *asterisks* around the letters that are lit"""
    cells = {}
    for text_row, col, text, color in drawn:
        if text_row == row:
            cells |= {col + i: (char, bool(color & ACCENT)) for i, char in enumerate(text)}
    line = [cells.get(col, (" ", False)) for col in range(max(cells) + 1)]
    pieces = [("".join(char for char, _is_lit in piece), is_lit) for is_lit, piece in groupby(line, key=lambda cell: cell[1])]
    return "".join(f"*{piece}*" if is_lit else piece for piece, is_lit in pieces).strip()


def _names(drawn):
    """{the number of an app: where its name starts, as (row, column)}"""
    return {int(text[:3]): (row, col) for row, col, text, _color in drawn if text[:3].isdigit()}


# ---------- the list ----------

@pytest.mark.parametrize("count", [0, 1, 7, 34, 500])
def test_no_size_makes_it_draw_over_itself_or_out_of_the_box(installed, count):
    apps = installed(count)
    for w, h in [*SIZES, *product((0, 1, 2, 3, 5, 8, 13, 21, 34, 55, 69), range(0, 9))]:
        for selected in {0, count // 2, max(count - 1, 0)}:
            taken = set()
            for row, col, text, color in _drawn(apps, selected, (w, h), query="0"):
                cells = {(row, col + i) for i in range(display_width(text))}
                assert 0 < col and col + display_width(text) <= w - 1, (w, h, selected, text)
                assert row in (0, h - 1) if text[0] in "↑↓" else 0 < row < h - 1, (w, h, selected, text)
                if not text.isspace():  # the bar, there's a name on it
                    assert not cells & taken, (w, h, selected, text)
                    taken |= cells


@pytest.mark.parametrize("size", SIZES)
def test_every_app_can_be_seen_once_it_is_selected(installed, size):
    apps = installed(500)
    for i in [*range(0, 500, 23), 499]:
        assert (apps[i][0], BAR) in [call[2:] for call in _drawn(apps, i, size)]


@pytest.mark.parametrize("size, count, shape", [
    (NORMAL_PREVIEW, 1, (1, 1)), (NORMAL_PREVIEW, 16, (1, 16)), (NORMAL_PREVIEW, 17, (2, 9)), (NORMAL_PREVIEW, 34, (3, 12)),
    (NORMAL_PREVIEW, 96, (6, 16)), (NORMAL_PREVIEW, 97, (4, 25)),
    (SMALL_PREVIEW, 12, (1, 12)), (SMALL_PREVIEW, 13, (2, 7)), (SMALL_PREVIEW, 34, (3, 12)), (SMALL_PREVIEW, 39, (3, 13)),
])
def test_there_are_as_many_columns_as_it_takes_to_leave_space_between_the_apps(installed, size, count, shape):
    apps = installed(count, name="{:03} the name of app")
    names = _names(_drawn(apps, 0, size))

    assert sorted(names) == list(range(count))
    assert (len({col for _row, col in names.values()}), len({row for row, _col in names.values()})) == shape


@pytest.mark.parametrize("size, count, rows", [
    (NORMAL_PREVIEW, 1, [2]), (NORMAL_PREVIEW, 11, range(2, 33, 3)), (NORMAL_PREVIEW, 12, range(2, 25, 2)),
    (NORMAL_PREVIEW, 16, range(2, 33, 2)), (NORMAL_PREVIEW, 34, range(2, 25, 2)), (NORMAL_PREVIEW, 186, range(2, 33)),
    (SMALL_PREVIEW, 7, range(2, 15, 2)), (SMALL_PREVIEW, 8, range(2, 10)), (SMALL_PREVIEW, 13, range(2, 15, 2)), (SMALL_PREVIEW, 39, range(2, 15)),
])
def test_the_fewer_apps_the_more_space_between_them(installed, size, count, rows):
    # Always with an empty row above and below, the borders are in row 0 and the last one.
    drawn = _drawn(installed(count, name="{:03} the name of app"), 0, size)

    assert sorted({row for row, _col in _names(drawn).values()}) == list(rows)


def test_there_are_margins_at_the_sides(installed):
    drawn = _drawn(installed(9, description="long" * 40), 0, NORMAL_PREVIEW)

    w = NORMAL_PREVIEW[0]
    assert min(col for _row, col, *_ in drawn) == 3  # of the bar: the border, two empty columns
    assert {col for _row, col in _names(drawn).values()} == {4}
    assert max(col + display_width(text) for _row, col, text, _color in drawn) == w - 4


@pytest.mark.parametrize("count", [1, 9, 34, 45, 66, 200])
def test_no_app_is_left_out_or_cut_to_make_room_for_the_margins(installed, monkeypatch, count):
    apps = installed(count, name="{:03} the name of app")

    def names(margin, size):
        monkeypatch.setattr(launcher, "SIDE_MARGIN", margin)
        return sorted(text for *_, text, _color in _drawn(apps, 0, size) if text[:3].isdigit())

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


@pytest.mark.parametrize("size, most", [(NORMAL_PREVIEW, 16), (SMALL_PREVIEW, 12)])
def test_it_says_what_each_app_is_if_they_fit_into_one_column(installed, size, most):
    apps = installed(most + 1)

    rows = _rows(_drawn(apps[:most], 0, size))
    assert [row.split() for row in rows.values()] == [[*app[0].split(), "what", app[2], "is"] for app in apps[:most]]
    assert not any("what" in row for row in _rows(_drawn(apps, 0, size)).values())


def test_what_is_beside_the_names_stays_where_it_is_during_a_search(installed):
    apps = [("Files", "a", "a"), ("Firefox", "b", "b"), ("A name longer than that", "c", "c")]
    installed.only(apps, dict.fromkeys(apps, "what it is"))

    for found in (apps, apps[:2], apps[:1]):
        assert {row.index("what it is") for row in _rows(_drawn(found, 0, NORMAL_PREVIEW)).values()} == {4 + len(apps[2][0]) + 3}


@pytest.mark.parametrize("w, name_w, description_w", [
    (141, 45, 85),  # a third of the room for the name, there's enough
    (82, 25, 46),
    (45, 24, 10),
    (44, 24, 0),  # no scraps of descriptions
    (20, 15, 0),
])
def test_a_long_name_or_description_is_cut(installed, w, name_w, description_w):
    app = ("An-app-with-a-name-that-goes-on-and-on-with-no-end-in-sight", "long", "long")
    installed.only([app], {app: "and-with-a-description-" * 9})

    row, = _rows(_drawn([app], 0, (w, 17))).values()

    assert row.split() == [app[0][:name_w - 1] + "…"] + ([("and-with-a-description-" * 9)[:description_w - 1] + "…"] if description_w else [])


def test_in_several_columns_a_name_is_cut_where_the_next_column_starts(installed):
    apps = installed(34, name="{:03}-an-app-with-a-name-that-goes-on-and-on-with-no-end-in-sight")
    drawn = _drawn(apps, 0, NORMAL_PREVIEW)

    assert [(col, len(text)) for row, col, text, _color in drawn if row == 2 and not text.isspace()] == [(4, 42), (49, 42), (94, 42)]


# ---------- what the search is ----------

@pytest.mark.parametrize("query, app, description, terms, shown", [
    ("", "Files", "File Manager", [], "Files   File Manager"),
    ("fi", "Files", "File Manager", [], "*Fi*les   File Manager"),  # once is enough
    ("vi", "Document Viewer", "PDF", [], "Document *Vi*ewer   PDF"),
    ("ox", "Firefox", "", [], "Firef*ox*"),
    ("vsc", "Visual Studio Code", "Text Editor", [], "*V*i*s*ual Studio *C*ode   Text Editor"),
    ("te", "kitty", "Terminal emulator", ["TerminalEmulator"], "kitty   *Te*rminal emulator"),
    ("te", "Gammastep", "Color temperature", ["temperature"], "Gammastep   Color *te*mperature"),  # its name isn't why it's here
    ("wri", "Office", "Documents", ["office", "Writer"], "Office   Documents   *Wri*ter"),
    ("wri", "Office", "", ["Writer"], "Office   *Wri*ter"),
    ("dme", "Office", "A few loose words, documents", ["roadmender"], "Office   A few loose words, documents   roa*dme*nder"),
])
def test_the_letters_are_lit_that_an_app_is_found_by(installed, query, app, description, terms, shown):
    app = (app, "app", "app")
    installed.only([app], {app: description}, {app: terms})
    assert launcher.filter_apps(query, [app], {app: terms}) == [app]

    assert _marked(_drawn([app, app], 1, NORMAL_PREVIEW, query), 2) == shown


@pytest.mark.parametrize("w, shown", [
    (41, "App   Documents and more   *Wri*ter"), (40, "App   Documents and mo…   *Wri*ter"), (33, "App   Documents…   *Wri*ter"), (32, "App   Documents and more"),
])
def test_the_term_is_only_there_if_it_leaves_room_for_the_description(installed, w, shown):
    app = ("App", "app", "app")
    installed.only([app], {app: "Documents and more"}, {app: ["Writer"]})

    assert _marked(_drawn([app], 0, (w, 17), "wri"), 2) == shown


def test_nothing_is_brighter_than_the_names_and_the_letters_found(installed):
    apps = [("Files", "a", "a"), ("Manager", "b", "b")]
    installed.only(apps, {apps[0]: "File Manager", apps[1]: "what it is"}, {apps[0]: ["File Manager"]})

    drawn = _drawn(apps * 2, 3, NORMAL_PREVIEW, "man")

    assert [(text, color) for row, _col, text, color in drawn if row == 2] == [
        ("Files", TEXT), ("File ", TEXT | curses.A_DIM), ("Man", ACCENT), ("ager", TEXT | curses.A_DIM),
    ]
    assert [(text, color) for row, _col, text, color in drawn if row == 5] == [
        ("Man", ACCENT | curses.A_BOLD), ("ager", TEXT), ("what it is", TEXT | curses.A_DIM),
    ]
    selected = _drawn(apps, 0, NORMAL_PREVIEW, "man")
    assert [(text, color) for row, _col, text, color in selected if row == 2 and not text.isspace()] == [
        ("Files", BAR), ("File ", TEXT), ("Man", ACCENT), ("ager", TEXT),
    ]


def test_the_selected_app_has_a_bar_as_wide_as_the_names(installed):
    apps = [("Files", "a", "a"), ("Fire", "b", "b"), ("A name longer than that", "c", "c")]
    installed.only(apps, dict.fromkeys(apps, "what it is"))

    drawn = [call for call in _drawn(apps[:2], 1, NORMAL_PREVIEW, "fi") if call[0] == 5]

    width = len(apps[2][0])
    assert drawn == [
        (5, 3, " " * (width + 2), BAR), (5, 4, "Fi", BAR | curses.A_UNDERLINE), (5, 6, "re", BAR),
        (5, 4 + width + 3, "what it is", TEXT),
    ]


def test_an_app_uninstalled_a_moment_ago_is_no_reason_to_crash(installed):
    app = ("Files", "files", "files")
    installed.only([], {})

    assert _rows(_drawn([app], 0, NORMAL_PREVIEW, "manager"))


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
    rows = launcher.list_rows(LauncherState(), (0, 0, *size))
    first_column = _names(_drawn(apps, 0, size))[0][1]
    for index in [*range(0, 100, 3), 98]:
        here = _names(_drawn(apps, index, size))[index]
        state = LauncherState(typing_mode=True, search_selected_index=index, list_rows=rows)
        _press(state, "right")
        there = _names(_drawn(apps, state.search_selected_index, size))[state.search_selected_index]
        assert there[0] == here[0]
        assert there[1] > here[1] or there[1] == first_column  # in the first column again, further on or from the start
        _press(state, "left")
        assert state.search_selected_index == index


@pytest.mark.parametrize("key, name", [("right", "001 app"), ("down", "001 app"), ("left", "003 app"), ("up", "003 app")])
def test_without_a_preview_every_arrow_goes_along_the_one_row_there_is(installed, key, name):
    installed(4)
    state = LauncherState(typing_mode=True, list_rows=launcher.list_rows(LauncherState(), None))

    _press(state, key)

    assert launcher.selected_app(state)[0] == name


@pytest.mark.parametrize("box, rows", [
    (None, 0), ((0, 0, 0, 20), 0), ((0, 0, 80, 0), 0), ((0, 0, 80, 2), 0), ((0, 0, 141, 35), 12), ((0, 0, 10, 3), 1),
])
def test_list_rows_is_none_at_all_when_the_preview_can_t_be_seen(installed, box, rows):
    installed(34)

    assert launcher.list_rows(LauncherState(), box) == rows


def test_list_rows_goes_by_what_the_search_finds(installed):
    installed(34)

    assert launcher.list_rows(LauncherState(search_query="00"), (0, 0, *NORMAL_PREVIEW)) == 10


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
    assert launcher.preview_item(state).preview_data == FoundApps(apps, 2, "")

    for char in "033":
        _press(state, ord(char))
    assert launcher.preview_item(state).preview_data == FoundApps([apps[33]], 0, "033")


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
        for name, value in {"typing_mode": True, "launcher_target_name": "III", "launcher_list_rows": 34, **context}.items():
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


def test_the_box_says_what_the_app_is_if_the_list_has_no_room_for_that(box):
    *_, app = box(search_query="app", search_selected_index=33, launcher_list_rows=12)

    assert app == "[←↑↓→] 033 app   what app33 is   $ app33 --new"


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
