"""Smoke tests for every module's draw() — plus help_mode/resize_mode's
own directly-drawn overlays and render_utils.draw_status_line() — the
untested half this codebase has, until now, accepted as untestable.

That premise turns out to be false. Every module's draw() (confirmed
by grepping all 13 entries in render.py's MODULES) only ever calls
stdscr.addstr(y, x, text, attr) — never .erase()/.getmaxyx()/.bkgd()/
curses.color_pair()/curses.init_pair(), all of which live one layer up
(render_utils.py/theme_setup.py/main.py), never inside a module's own
draw(). A fake stdscr that accepts addstr() and does nothing is a
complete, sufficient stand-in — no real curses.initscr() needed.

This is a crash/no-op safety net, not a rendering-correctness suite:
no pixel-exact content assertions, same "did this raise" bar
test_fresh_install_smoke.py already set for collect_nav_items(), one
layer further in. Found live, the exact bug this exists to catch: a
stale variable reference in preview.py's empty-workspace label crashed
tuicc outright — draw()'s untested status let it ship.
"""

from types import SimpleNamespace

from i3ipc import Con
import curses
import json
from pathlib import Path

import pytest

from tuicc import config as config_module
from tuicc.audio.model import AudioSink
from tuicc.connectivity.model import AdapterInfo, BluetoothAdapterInfo, BluetoothDevice, WifiNetwork
from tuicc.media.model import Player
from tuicc.procmon import WindowStat
from tuicc.weather import DayForecast, WeatherNow
from tuicc import render
from tuicc import render_utils
from tuicc import resize_mode
from tuicc import help_mode
from tuicc.layout_engine import compute_boxes
from tuicc.model import WMState
from tuicc.context import RenderContext
from tuicc.providers.sway import parse_tree
from tuicc.modules import connectivity as connectivity_mode
from tuicc.modules import winrestore as winrestore_mode
from tuicc.modules import sysmon as sysmon_mode
from tuicc.modules import media as media_mode
from tuicc.modules import control as control_mode
from tuicc.modules import launcher as launcher_mode
from tuicc.wm_config_parser import WmConfigInfo

from _fresh_install_helpers import FreshInstallStatus, load_packaged_default_config
from _curses_stub import FakeStdscr as _FakeStdscr

FIXTURES = Path(__file__).parent / "fixtures"


def _sway_fixture_state():
    with open(FIXTURES / "sway_basic.json") as f:
        return parse_tree(Con(json.load(f), None, None))


def _ctx(cfg, state=None, focus_id=None, selected_id=None, active_module=None):
    return RenderContext(
        state=state if state is not None else WMState(),
        selected_id=selected_id,
        focus_id=focus_id,
        theme=cfg.theme,
        config=cfg,
        active_module=active_module,
        status=FreshInstallStatus(),
        preview_renderers=render.PREVIEW_RENDERERS,
    )


# ---------- broad pass: draw_all() across realistic states ----------

def _draw_all_does_not_crash(cfg, state, term_width, term_height, focus_id=None):
    boxes = compute_boxes(cfg.layout, term_width=term_width, term_height=term_height)
    ctx = _ctx(cfg, state=state, focus_id=focus_id, active_module="sidebar")
    stdscr = _FakeStdscr()

    render.draw_all(stdscr, cfg.layout, boxes, ctx)

    assert stdscr.calls  # drew *something* — not just a silent no-op


def test_draw_all_empty_state_large_terminal(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    _draw_all_does_not_crash(cfg, WMState(), term_width=200, term_height=55)


def test_draw_all_empty_state_small_terminal(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    _draw_all_does_not_crash(cfg, WMState(), term_width=80, term_height=24)


def test_draw_all_populated_state_large_terminal(tmp_path, monkeypatch):
    # Real regions/windows, including a floating one — this is what
    # actually reaches preview.py's tiled/floating branches, sidebar's
    # multi-window rows, sysmon's per-window list. WMState() alone
    # (the two tests above) never exercises any of that.
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    state = _sway_fixture_state()
    _draw_all_does_not_crash(cfg, state, term_width=200, term_height=55, focus_id=state.focused_region_id)


def test_draw_all_populated_state_small_terminal(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    state = _sway_fixture_state()
    _draw_all_does_not_crash(cfg, state, term_width=80, term_height=24, focus_id=state.focused_region_id)


@pytest.mark.parametrize("module", [*render.MODULES, "no_such_module"])
def test_a_module_stays_inside_even_a_tiny_box(tmp_path, monkeypatch, module):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    state = _sway_fixture_state()
    layout, outside = SimpleNamespace(boxes=[SimpleNamespace(name=module)]), set()
    for w in range(1, 45):
        for h in range(1, 13):
            ctx = _ctx(cfg, state=state, focus_id=state.focused_region_id)
            ctx.wifi_networks = [WifiNetwork("Home", True, 80, True), WifiNetwork("Cafe", False, 30, False)]
            ctx.bluetooth_devices = [BluetoothDevice("AA", "Headphones", True, 80, True, True)]
            stdscr = _FakeStdscr()
            render.draw_all(stdscr, layout, {module: (50, 50, w, h)}, ctx)
            outside |= {
                (w, text) for row, col, text, _color in stdscr.calls
                if text and not (50 <= row < 50 + h and 50 <= col and col + render_utils.display_width(text) <= 50 + w)
            }
    assert outside == set()


@pytest.mark.parametrize("size, expected", [
    ((40, 5), ["⚠ unknown module: medai"]),
    ((20, 5), ["⚠ unknown module:", "medai"]),
])
def test_an_unknown_module_says_so_and_the_other_boxes_are_drawn(size, expected):
    layout = SimpleNamespace(boxes=[SimpleNamespace(name="medai"), SimpleNamespace(name="rwb")])
    ctx = RenderContext(
        state=WMState(), selected_id=None, focus_id=None, status=FreshInstallStatus(), theme={"urgent": 7},
        config=SimpleNamespace(rwb_time_format="TIME", rwb_date_format="DATE", weather_geoclue=False,
                               weather_ip_approx=False, weather_lat=None),
    )
    boxes = {"medai": (0, 0, *size), "rwb": (50, 0, 20, 5)}
    stdscr = _FakeStdscr()
    render.draw_all(stdscr, layout, boxes, ctx)
    shown = [(text, color) for _y, _x, text, color in stdscr.calls]
    assert [text for text, color in shown if color == 7 and text[0] not in "┌│└"] == expected
    assert any("TIME" in text for text, _color in shown)
    assert render.collect_nav_items(SimpleNamespace(boxes=layout.boxes[:1]), boxes, ctx) == []


# ---------- targeted pass: one test per non-default UI state ----------
# draw_all() above only ever reaches each module's default/browsing-
# level render. These hit the mode_stack tiers and two-level
# expansions that only show up mid-interaction — exactly the kind of
# state a generic sweep wouldn't reach on its own.

def test_connectivity_draw_while_browsing(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    connectivity_mode.start_browsing("wifi")
    try:
        ctx = _ctx(cfg, active_module="connectivity")
        stdscr = _FakeStdscr()
        connectivity_mode.draw(stdscr, (0, 0, 60, 20), ctx, "connectivity")
        assert stdscr.calls
    finally:
        connectivity_mode.stop_browsing()


def test_connectivity_draw_during_passphrase_entry(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    connectivity_mode.start_passphrase_entry("some-network")
    try:
        ctx = _ctx(cfg, active_module="connectivity")
        stdscr = _FakeStdscr()
        connectivity_mode.draw(stdscr, (0, 0, 60, 20), ctx, "connectivity")
        assert stdscr.calls
    finally:
        connectivity_mode.cancel_passphrase_entry()


def test_connectivity_draw_during_pairing_confirm(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    request = SimpleNamespace(kind="confirm", device_id="AA:BB:CC:DD:EE:FF", device_name="Some Headphones", passkey=847291)
    connectivity_mode.start_pairing_confirm(request)
    try:
        ctx = _ctx(cfg, active_module="connectivity")
        stdscr = _FakeStdscr()
        connectivity_mode.draw(stdscr, (0, 0, 60, 20), ctx, "connectivity")
        assert stdscr.calls
    finally:
        connectivity_mode.cancel_pairing_confirm()


def test_connectivity_says_why_pairing_failed(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    request = SimpleNamespace(kind="confirm", device_id="id", device_name="Some Headphones", passkey=847291)
    connectivity_mode.start_pairing_confirm(request)
    connectivity_mode.set_pairing_error("Authentication Failed")
    try:
        stdscr = _FakeStdscr()
        connectivity_mode.draw(stdscr, (0, 0, 60, 20), _ctx(cfg, active_module="connectivity"), "connectivity")
        drawn = [text for _, _, text, _ in stdscr.calls]
        assert "⚠ Authentication Failed" in drawn
        assert "Press any key to dismiss" in drawn
    finally:
        connectivity_mode.cancel_pairing_confirm()


def test_connectivity_draw_during_hidden_ssid_entry(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    connectivity_mode.start_hidden_ssid_entry()
    try:
        ctx = _ctx(cfg, active_module="connectivity")
        stdscr = _FakeStdscr()
        connectivity_mode.draw(stdscr, (0, 0, 60, 20), ctx, "connectivity")
        assert stdscr.calls
    finally:
        connectivity_mode.cancel_hidden_ssid_entry()


def test_connectivity_draw_during_forget_confirm(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    connectivity_mode.start_browsing("wifi")
    connectivity_mode.request_forget("some-network")
    try:
        ctx = _ctx(cfg, active_module="connectivity")
        stdscr = _FakeStdscr()
        connectivity_mode.draw(stdscr, (0, 0, 60, 20), ctx, "connectivity")
        assert stdscr.calls
    finally:
        connectivity_mode.cancel_forget()
        connectivity_mode.stop_browsing()


def test_winrestore_draw_during_rename(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    winrestore_mode.start_naming(1, "old name")
    try:
        ctx = _ctx(cfg, active_module="winrestore")
        stdscr = _FakeStdscr()
        winrestore_mode.draw(stdscr, (0, 0, 40, 10), ctx, "winrestore")
        assert stdscr.calls
    finally:
        winrestore_mode.handle_naming_key(27)  # Escape — the real cancel path


def test_sysmon_draw_during_nice_edit(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    sysmon_mode.start_nice_edit("some-window-id", pid=1234, current=0)
    try:
        ctx = _ctx(cfg, active_module="sysmon")
        stdscr = _FakeStdscr()
        sysmon_mode.draw(stdscr, (0, 0, 60, 20), ctx, "sysmon")
        assert stdscr.calls
    finally:
        sysmon_mode.handle_nice_key(27)  # Escape — the real cancel path


def test_media_draw_with_a_player_expanded(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    # No public setter for the expanded bus name (only collapse()) —
    # same module-global pattern connectivity.py/winrestore.py/sysmon.py
    # expose through start_*()/is_*() pairs, just without one here
    # since nothing outside media.py itself ever needed to set it
    # directly until now.
    media_mode._expanded_bus_name = "org.mpris.MediaPlayer2.some_player"
    try:
        ctx = _ctx(cfg, active_module="media")
        stdscr = _FakeStdscr()
        media_mode.draw(stdscr, (0, 0, 60, 20), ctx, "media")
        assert stdscr.calls
    finally:
        media_mode.collapse()


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("previous, following", [(False, False), (True, False), (False, True), (True, True)])
def test_media_buttons_that_a_player_does_not_support_are_faded(tmp_path, monkeypatch, expanded, previous, following):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    cfg.theme = {"text": 1 << 8, "border": 2 << 8}
    player = Player("org.mpris.MediaPlayer2.x", "x", "", "Playing", "t", "a", "", "", following, previous, True, True)
    ctx = _ctx(cfg, active_module="media")
    monkeypatch.setattr(ctx.status, "get", lambda name: [player] if name == "media" else None)
    monkeypatch.setattr(media_mode, "_expanded_bus_name", player.bus_name if expanded else None)
    stdscr = _FakeStdscr()

    media_mode.draw(stdscr, (0, 0, 60, 20), ctx, "media")

    colors = {text: attr for _, _, text, attr in stdscr.calls}
    faded, normal = cfg.theme["border"] | curses.A_DIM, cfg.theme["text"]
    assert colors["◀◀"] == (normal if previous else faded)
    assert colors["▶▶"] == (normal if following else faded)
    assert colors["■"] == normal


def test_control_draw_with_an_action_error(tmp_path, monkeypatch):
    # Packaged default ships every [[control.toggle]] commented out —
    # a minimal hand-built ctx (same idiom test_control_module.py's
    # own _fake_ctx already uses) is the only way to reach this row
    # kind at all.
    toggles = [{"label": "Night Light", "shell_true": False,
                "states": [{"name": "on", "command": "gammastep"},
                           {"name": "off", "command": "pkill -x gammastep"}]}]

    class _StatusWithActionError:
        def get(self, name):
            return None

        def get_error(self, name):
            return None

        def get_action_error(self, name):
            return "GeoClue2 provider is not installed!" if name == "toggle:0" else None

        def is_pending(self, name, key):
            return False

    ctx = SimpleNamespace(
        config=SimpleNamespace(control_toggles=toggles),
        status=_StatusWithActionError(),
        theme={"text": 0, "urgent": 0, "border": 0, "border_selected": 0, "selected": 0, "accent": 0},
        control_colors={},
        selected_id=None,
        active_module="control",
    )
    stdscr = _FakeStdscr()

    control_mode.draw(stdscr, (0, 0, 30, 10), ctx, "control")

    assert stdscr.calls


def test_resize_mode_editing_highlight(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    resize = resize_mode.ResizeState()
    resize_mode.enter_edit_mode(resize)
    box = cfg.layout.boxes[0]
    resize_mode.enter_box_editing(resize, box)

    stdscr = _FakeStdscr()
    resize_mode.draw_editing_highlight(stdscr, (0, 0, 30, 10), cfg.theme)

    assert stdscr.calls


def test_help_mode_draw_every_page(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    raw_keys = config_module.get_raw_navigation_keys()
    raw_power_menu_actions = config_module.get_raw_power_menu_actions()
    raw_theme_values = config_module.get_raw_theme_values()

    for page in ("help", "resize", "colors"):
        state = help_mode.HelpState(active=True, page=page)
        stdscr = _FakeStdscr()

        help_mode.draw(stdscr, 200, 55, cfg.theme, state, raw_keys, raw_power_menu_actions, raw_theme_values)

        assert stdscr.calls


def test_draw_status_line(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    stdscr = _FakeStdscr()

    render_utils.draw_status_line(stdscr, 200, "Saved preset 1", cfg.theme.get("accent", 0))

    assert stdscr.calls


@pytest.mark.parametrize("term_width, drawn", [(200, "Saved preset 1 "), (14, "Saved preset 1"), (5, "Saved")])
def test_status_line_ends_with_a_space_where_there_is_room(term_width, drawn):
    # "Saved preset 1her" otherwise, over the title of the Launcher box.
    stdscr = _FakeStdscr()

    render_utils.draw_status_line(stdscr, term_width, "Saved preset 1", 0)

    assert [text for _row, _col, text, _attr in stdscr.calls] == [drawn]


# ---------- containment: no module draws outside its own box ----------

def _stray_writes(cfg, state, term_width, term_height, **context):
    """Every addstr() a module's draw() makes outside its own box. A
    text run past a box's right border lands in the neighbor box, and
    at the terminal's right edge curses wraps it onto the next row at
    column 0."""
    boxes = compute_boxes(cfg.layout, term_width=term_width, term_height=term_height)
    ctx = _ctx(cfg, state=state, focus_id=state.focused_region_id, active_module="sidebar")
    for name, value in context.items():
        setattr(ctx, name, value)
    stray = []
    for module_box in cfg.layout.boxes:
        draw_fn = render.MODULES.get(module_box.name)
        x, y, w, h = boxes[module_box.name]
        if draw_fn is None or w <= 0 or h <= 0:
            continue
        stdscr = _FakeStdscr(term_height=term_height, term_width=term_width)
        draw_fn(stdscr, (x, y, w, h), ctx, module_box.name)
        for row, col, text, _attr in stdscr.calls:
            if not text:
                continue
            right = col + render_utils.display_width(text)
            if col < x or right > x + w or row < y or row >= y + h:
                stray.append((module_box.name, row, col, text))
    return stray


def test_no_module_draws_outside_its_box_at_common_terminal_sizes(tmp_path, monkeypatch):
    # 160x45 / 120x40 / 80x24 each caught a different module drawing
    # into its neighbor (rwb's date/hint, connectivity's BT header,
    # winrestore's action block) before they were clamped.
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    state = _sway_fixture_state()
    for size in [(200, 55), (160, 45), (120, 40), (100, 30), (80, 24)]:
        assert _stray_writes(cfg, state, *size) == [], size


class _EverythingFails(FreshInstallStatus):
    def domain_names(self):
        return ["weather"]

    def get(self, name):
        return None

    def get_error(self, name):
        return "a long message about what went wrong " * 5

    get_action_error = get_error


LONG = "a name 名前 that is much longer than the box " * 4
LONG_DATA = {
    "wifi": [WifiNetwork(LONG, i == 0, 42, known=i < 2) for i in range(8)],
    "wifi_adapter": AdapterInfo("wlan0", powered=True, state="connected"),
    "wifi_scanning": True,
    "bluetooth": [BluetoothDevice(str(i), LONG, i == 0, 100) for i in range(8)],
    "bluetooth_adapter": BluetoothAdapterInfo(address="00:00", powered=True, pairable=True),
    "bluetooth_discovering": True,
    "audio": [AudioSink(str(i), LONG, 150, False, i == 0) for i in range(5)],
    "media": [Player("org.mpris.MediaPlayer2.x", LONG, "", "Playing", LONG, LONG, LONG, "", True, True, True, True)] * 5,
    "windows": [WindowStat(str(i), LONG, LONG, 10, 1234.5, 123456789) for i in range(6)],
    "weather": WeatherNow(LONG, -26.0, -30.0, 100, 112.0, "☁️", LONG, [DayForecast("30.12", "☁️", -7, -20)] * 3),
    "brightness": 100,
}


class _EveryNameIsLong(FreshInstallStatus):
    def domain_names(self):
        return list(LONG_DATA)

    def get(self, name):
        return LONG_DATA.get(name)

    def get_error(self, name):
        return None

    get_action_error = get_error


@pytest.mark.parametrize("status", [_EverythingFails(), _EveryNameIsLong()], ids=["errors", "long names"])
def test_no_module_draws_outside_its_box_whatever_the_services_say(tmp_path, monkeypatch, status):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    cfg.weather_city_code, cfg.winrestore_names = "PRAGUE", {1: "a name longer than its column"}
    for size in [(200, 55), (160, 45), (120, 40), (100, 30), (80, 24)]:
        assert _stray_writes(cfg, _sway_fixture_state(), *size, status=status) == [], size


@pytest.mark.parametrize("w, row", [
    (40, "│○ Slot 1            LOAD SAVE DEL NAME│"),
    (26, "│○ Slo LOAD SAVE DEL NAME│"),
    (21, "│○LOAD SAVE DEL NAME│"),
])
def test_name_of_a_session_ends_before_its_actions(tmp_path, monkeypatch, w, row):
    monkeypatch.setattr(winrestore_mode, "WINRESTORE_DIR", tmp_path / "none")
    stdscr = _FakeStdscr()

    winrestore_mode.draw(stdscr, (0, 0, w, 5), _ctx(load_packaged_default_config(tmp_path, monkeypatch)), "winrestore")

    line = [" "] * w
    for y, x, text, _attr in stdscr.calls:
        if y == 1:
            line[x:x + len(text)] = text
    assert "".join(line) == row


@pytest.mark.parametrize("shows_workspace, list_rows", [(False, 9), (True, 9), (False, 0)])
def test_no_module_draws_outside_its_box_during_a_search(tmp_path, monkeypatch, shows_workspace, list_rows):
    apps = [(f"{i} an app with a long name " * 3, "run-it --with=many --arguments " * 20, "app") for i in range(60)]
    monkeypatch.setattr(launcher_mode, "_get_apps", lambda: apps)
    monkeypatch.setattr(launcher_mode, "_apps_details", {app: launcher_mode.AppDetails("app", description="What it is good for " * 20) for app in apps})
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    item = launcher_mode.preview_item(launcher_mode.LauncherState(typing_mode=True, shows_workspace=shows_workspace))
    for size in [(200, 55), (160, 45), (120, 40), (100, 30), (80, 24)]:
        assert _stray_writes(
            cfg, _sway_fixture_state(), *size, typing_mode=True, selected_item=item,
            launcher_target_name="a workspace with a long name", launcher_list_rows=list_rows,
        ) == [], size


# ---------- during a search ----------

TEXT, ACCENT, SELECTED, BORDER, URGENT = (1 << bit for bit in range(8, 13))
THEME = {"text": TEXT, "accent": ACCENT, "selected": SELECTED, "border": BORDER, "border_selected": BORDER, "urgent": URGENT, "warning": URGENT}


def _seen_during_a_search(cfg, state, size=(200, 55), **context):
    """[(module, text, color)] for all that's on the screen"""
    boxes = compute_boxes(cfg.layout, *size)
    seen = []
    for module_box in cfg.layout.boxes:
        ctx = _ctx(cfg, state=state, active_module="launcher")
        ctx.theme, ctx.typing_mode, ctx.focus_id = THEME, True, "3"
        for name, value in context.items():
            setattr(ctx, name, value)
        stdscr = _FakeStdscr()
        render.draw_all(stdscr, SimpleNamespace(boxes=[module_box]), boxes, ctx)
        seen += [(module_box.name, text, color) for _row, _col, text, color in stdscr.calls if text.strip()]
    return seen


def test_during_a_search_nothing_else_stands_out(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    seen = _seen_during_a_search(cfg, _sway_fixture_state(), selected_id="sidebar:1")

    others = {module: color for module, _text, color in seen if module not in render.SEARCH_MODULES and not color & curses.A_DIM}
    assert others == {}
    assert len({module for module, *_ in seen} - render.SEARCH_MODULES) >= 7
    # In the sidebar that's the workspace the app opens on, whatever was selected before.
    lit = [(text, color) for module, text, color in seen if module == "sidebar" and not color & curses.A_DIM]
    assert {color for _text, color in lit} == {ACCENT | curses.A_BOLD, SELECTED}
    assert [text for text, color in lit if color & ACCENT] == [" 3 - launching here [tiled] "]
    assert len([text for text, _color in lit if text.startswith("┌")]) == 1


def test_a_question_that_comes_up_during_a_search_stands_out(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    pending = {"action": cfg.power_menu_actions[-1], "source": "power_menu"}

    seen = _seen_during_a_search(cfg, _sway_fixture_state(), pending_confirm=pending)

    assert [text for module, text, color in seen if module == "power_menu" and color & URGENT and not color & curses.A_DIM]


@pytest.mark.parametrize("module, box, label", [("sidebar", (0, 0, 36, 7), " 10 - launching here [tiled] "), ("sidebar_compact", (0, 0, 8, 30), "10")])
def test_the_workspace_the_app_opens_on_can_be_seen(tmp_path, monkeypatch, module, box, label):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    ctx = _ctx(cfg, focus_id="10", selected_id=f"{module}:1", active_module="launcher")
    ctx.theme, ctx.typing_mode = THEME, True
    stdscr = _FakeStdscr()

    render.draw_all(stdscr, SimpleNamespace(boxes=[SimpleNamespace(name=module)]), {module: box}, ctx)

    assert [text for *_, text, color in stdscr.calls if not color & curses.A_DIM and not text.startswith(("┌", "│", "└"))] == [label]
    assert any(item.focus_target == "10" and item.rect[1] < box[3] for item in render.NAV_PROVIDERS[module](box, ctx, module))
    if module == "sidebar":  # it goes over the box once more
        stdscr = _FakeStdscr()
        render.sidebar.draw_hidden_indicators(stdscr, box, ctx, module)
        assert "ws" in "".join(text for *_, text, _color in stdscr.calls)
        assert all(color == BORDER | curses.A_DIM for *_, color in stdscr.calls)


@pytest.mark.parametrize("module", ["preview", "launcher"])
def test_the_app_enter_launches_can_be_seen(tmp_path, monkeypatch, module):
    apps = [("Ankama", "ankama", "ankama"), ("Anki", "anki", "anki")]
    monkeypatch.setattr(launcher_mode, "_get_apps", lambda: apps)
    monkeypatch.setattr(launcher_mode, "_apps_details", {})
    state = launcher_mode.LauncherState(typing_mode=True, search_query="ank", search_selected_index=1)
    ctx = _ctx(load_packaged_default_config(tmp_path, monkeypatch), active_module="launcher")
    ctx.theme, ctx.typing_mode, ctx.search_query, ctx.search_selected_index = THEME, True, "ank", 1
    ctx.selected_item, ctx.launcher_list_rows = launcher_mode.preview_item(state), 5
    stdscr = _FakeStdscr()

    render.draw_all(stdscr, SimpleNamespace(boxes=[SimpleNamespace(name=module)]), {module: (0, 0, 60, 7)}, ctx)

    assert "Anki" in "".join(text for *_, text, color in stdscr.calls if color & SELECTED and not color & curses.A_DIM)


@pytest.mark.parametrize("mode, name", [
    ("tiled", "tiled"), ("stack_new", "stacked"), ("tab_new", "tabbed"), ("floating", "floating"), ("S1", "into S1"),
])
def test_sidebar_says_where_the_app_opens_and_how(tmp_path, monkeypatch, mode, name):
    state = _sway_fixture_state()
    ctx = _ctx(load_packaged_default_config(tmp_path, monkeypatch), state=state, focus_id=state.focused_region_id, active_module="launcher")
    ctx.typing_mode, ctx.launcher_placement_mode = True, mode
    stdscr = _FakeStdscr()

    # As wide as the packaged preset has it on a 1920x1080 screen.
    render.MODULES["sidebar"](stdscr, (0, 0, 36, 40), ctx, "sidebar")

    label, = [text for _row, _col, text, _attr in stdscr.calls if "launching" in text]
    assert label.endswith(f" - launching here [{name}] ")


# ---------- launcher: which app comes first ----------

def test_launcher_shows_the_most_used_app_first(tmp_path, monkeypatch):
    # The one Enter starts, see launcher.selected_app().
    monkeypatch.setattr(launcher_mode, "_get_apps", lambda: [("Files", "files", "files"), ("Firefox", "firefox", "firefox")])
    monkeypatch.setattr(launcher_mode, "_get_terms", lambda: {})
    ctx = _ctx(load_packaged_default_config(tmp_path, monkeypatch), focus_id=None, active_module="launcher")
    ctx.typing_mode, ctx.search_query, ctx.launches = True, "f", {"firefox": 1}
    stdscr = _FakeStdscr()

    launcher_mode.draw(stdscr, (0, 0, 100, 8), ctx, "launcher")

    names = sorted((col, text) for _row, col, text, *_ in stdscr.calls if text in ("Files", "Firefox"))
    assert [text for _col, text in names] == ["Firefox", "Files"]


# ---------- preview: during a search ----------

def _preview_lines(ctx, w=80, h=20):
    stdscr = _FakeStdscr()
    render.MODULES["preview"](stdscr, (0, 0, w, h), ctx, "preview")
    return {row: [text for r, _col, text, _attr in stdscr.calls if r == row and text.strip(" │")] for row in range(h)}


def test_preview_lists_the_apps_instead_of_the_workspace(tmp_path, monkeypatch):
    apps = [("Files", "files", "files"), ("Firefox", "firefox", "firefox")]
    monkeypatch.setattr(launcher_mode, "_get_apps", lambda: apps)
    state = _sway_fixture_state()
    ctx = _ctx(load_packaged_default_config(tmp_path, monkeypatch), state=state, focus_id=state.focused_region_id, active_module="launcher")
    without = _preview_lines(ctx)
    ctx.typing_mode, ctx.launcher_target_name = True, "II"
    ctx.selected_item = launcher_mode.preview_item(launcher_mode.LauncherState(typing_mode=True))

    lines = _preview_lines(ctx)

    assert [texts for texts in lines.values() if "Files" in texts or "Firefox" in texts] == [["Files"], ["Firefox"]]
    assert not any("PgUp" in text for texts in lines.values() for text in texts)
    assert len(sum(lines.values(), [])) < len(sum(without.values(), []))  # no window is left


@pytest.mark.parametrize("focus_id", ["the focused one", "9"])  # with windows, and without any
def test_preview_names_the_workspace_and_its_keys_while_it_is_picked(tmp_path, monkeypatch, focus_id):
    state = _sway_fixture_state()
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    ctx = _ctx(cfg, state=state, focus_id=focus_id if focus_id == "9" else state.focused_region_id, active_module="launcher")
    without = _preview_lines(ctx)
    ctx.typing_mode, ctx.launcher_target_name = True, "III"
    cfg.keybinds["launcher_next_workspace"] = curses.KEY_F0 + 9

    lines = _preview_lines(ctx)

    assert lines.pop(0) == [*without.pop(0), " PgUp III F9 "]
    assert lines == without
    assert _preview_lines(ctx, w=9)[0][-1] == " PgUp I"  # as much as fits between the corners


# ---------- launcher: the routing hint ----------

@pytest.mark.parametrize("focus_id, hint", [
    ("3:mail", 'Routing rule — ws "3:mail"'),
    ("3", 'Routing rule — ws "3"'),
    ("5", None),  # picked with PgUp/PgDn, so not the rule's doing
])
def test_launcher_names_the_rule_only_while_it_decides(tmp_path, monkeypatch, focus_id, hint):
    monkeypatch.setattr(launcher_mode, "_get_apps", lambda: [("Thunderbird", "thunderbird", "thunderbird")])
    monkeypatch.setattr(launcher_mode, "_get_terms", lambda: {})
    ctx = _ctx(load_packaged_default_config(tmp_path, monkeypatch), focus_id=focus_id, active_module="launcher")
    ctx.typing_mode, ctx.search_query = True, "thun"
    ctx.wm_config = WmConfigInfo(routing_rules={"thunderbird": "3:mail"})
    stdscr = _FakeStdscr()

    launcher_mode.draw(stdscr, (0, 0, 100, 8), ctx, "launcher")

    drawn = " ".join(text for _row, _col, text, *_ in stdscr.calls)
    assert "Thunderbird" in drawn
    assert (hint in drawn) if hint else ("Routing rule" not in drawn)
