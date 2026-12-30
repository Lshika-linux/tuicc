"""What Connectivity asks the user: the password of a network, the name
of a hidden one, whether to pair with a device or to forget a network.
In the preview if there is one, otherwise in its own box, and the rest
of the screen steps back."""

import curses
from types import SimpleNamespace

import pytest

from tuicc import render
from tuicc.connectivity.model import WifiNetwork
from tuicc.context import RenderContext
from tuicc.layout_engine import compute_boxes
from tuicc.model import WMState
from tuicc.modules import connectivity, preview, sidebar
from tuicc.render_utils import display_width

from _curses_stub import FakeStdscr
from _fresh_install_helpers import FreshInstallStatus, load_packaged_default_config

ROLES = ("text", "accent", "selected", "border", "border_selected", "urgent", "warning")
THEME = {role: 1 << (8 + bit) for bit, role in enumerate(ROLES[:-1])}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    yield load_packaged_default_config(tmp_path, monkeypatch)
    connectivity.cancel_passphrase_entry()
    connectivity.cancel_pairing_confirm()
    connectivity.cancel_forget()
    connectivity.cancel_hidden_ssid_entry()


def _ctx(cfg, **values):
    return RenderContext(**{
        "state": WMState(), "selected_id": None, "focus_id": None, "theme": THEME, "config": cfg, "active_module": "connectivity",
        "status": FreshInstallStatus(), "preview_renderers": render.PREVIEW_RENDERERS,
        "wifi_networks": [WifiNetwork("Home", True, 80, True)], "bluetooth_devices": [], **values,
    })


def _password(ssid="Cafe", typed=""):
    connectivity.start_passphrase_entry(ssid)
    for char in typed:
        connectivity.handle_passphrase_key(ord(char))


def _pairing(kind="confirm", passkey=47291):
    connectivity.start_pairing_confirm(SimpleNamespace(kind=kind, device_id="AA", device_name="TV", passkey=passkey))


def _drawn(cfg, w=100, h=30):
    """[(text, color)] from the top to the bottom"""
    stdscr = FakeStdscr()
    connectivity.draw_question(stdscr, (0, 0, w, h), connectivity.current_question(_ctx(cfg)), THEME)
    assert all(0 < row < h - 1 and col > 0 and col + display_width(text) < w for row, col, text, _color in stdscr.calls)
    return [(text, color) for _row, _col, text, color in stdscr.calls if text]


def _texts(cfg, w=100, h=30):
    return [text.strip("│ ") for text, _color in _drawn(cfg, w, h) if text[0] not in "┌└"]


# ---------- what it says ----------

def test_nothing_is_asked_most_of_the_time(cfg):
    assert connectivity.current_question(_ctx(cfg)) is None
    assert render.asked(_ctx(cfg)) is None


def test_a_password_is_only_shown_on_request(cfg):
    _password(typed="secret")
    assert _texts(cfg) == ["Cafe", "wants a password", "••••••▌", "[Enter] connect   [Tab] show   [Esc] cancel"]

    connectivity.toggle_passphrase_visibility()
    assert _texts(cfg)[2:] == ["secret▌", "[Enter] connect   [Tab] hide   [Esc] cancel"]

    connectivity.mark_passphrase_submitted()
    assert _texts(cfg) == ["Cafe", "Connecting…", "••••••", "[Esc] close"]

    connectivity.set_passphrase_error("Timed out")
    assert _texts(cfg) == ["Cafe", "⚠ Timed out", "••••••", "[Enter] try again   [Esc] cancel"]
    assert ("⚠ Timed out", THEME["urgent"]) in _drawn(cfg)


def test_it_says_that_the_password_was_wrong_when_the_daemon_asks_again(cfg):
    _password(typed="wrong")
    connectivity.mark_passphrase_submitted()
    connectivity.start_passphrase_entry("Cafe")
    assert _texts(cfg)[1:3] == ["⚠ That password didn't work", "▌"]

    connectivity.mark_passphrase_submitted()
    connectivity.start_passphrase_entry("Library")  # another network, nothing was wrong with that one
    assert _texts(cfg)[1] == "wants a password"


def test_nothing_was_wrong_yet_when_it_is_asked_after_a_cancelled_try(cfg):
    _password()
    connectivity.mark_passphrase_submitted()
    connectivity.cancel_passphrase_entry()
    _password()
    assert _texts(cfg)[1] == "wants a password"


def test_of_a_long_password_the_end_is_shown(cfg):
    _password(typed="a" * 50 + "the end")
    connectivity.toggle_passphrase_visibility()
    assert _texts(cfg)[2].endswith("aathe end▌")


def test_the_code_of_a_device_is_large(cfg):
    _pairing()
    assert _texts(cfg) == [
        "Pair with TV?", "It has to show the same code",
        "█▀█  █ █  ▀▀█  ▀▀█  █▀█  ▀█",
        "█ █  ▀▀█    █  █▀▀  ▀▀█   █",
        "▀▀▀    ▀    ▀  ▀▀▀  ▀▀▀  ▀▀▀",
        "[Y] pair   [N] cancel",
    ]
    assert "0 4 7 2 9 1" in _texts(cfg, h=7)

    connectivity.mark_pairing_submitted()
    assert _texts(cfg)[1] == "Pairing…"
    connectivity.set_pairing_error("Authentication Failed")
    assert (_texts(cfg)[1], _texts(cfg)[-1]) == ("⚠ Authentication Failed", "Press any key to dismiss")


def test_a_device_without_a_code(cfg):
    _pairing("authorize", None)
    assert _texts(cfg) == ["Pair with TV?", "[Y] pair   [N] cancel"]


def test_forgetting_and_a_hidden_network(cfg):
    connectivity.request_forget("Cafe")
    assert _texts(cfg) == ["Forget Cafe?", "[Y] forget   [N] cancel"]
    connectivity.cancel_forget()

    connectivity.start_hidden_ssid_entry()
    connectivity.handle_hidden_ssid_key(ord("x"))
    assert _texts(cfg) == ["Hidden network", "Type its name", "x▌", "[Enter] connect   [Esc] cancel"]


def test_the_keys_are_those_from_the_config(cfg):
    cfg.keybinds.update(confirm_yes=ord("a"), confirm_no=ord("b"))
    _pairing()
    assert _texts(cfg)[-1] == "[A] pair   [B] cancel"


@pytest.mark.parametrize("ask", [_password, _pairing])
def test_it_fits_into_any_box(cfg, ask):
    ask()
    for w in range(3, 60):
        for h in range(3, 14):
            _drawn(cfg, w, h)
    # The Connectivity box of the packaged layout is about this large.
    assert len(_texts(cfg, 38, 11)) >= 4
    assert any("cancel" in text for text in _texts(cfg, 24, 11))


def test_a_name_in_wide_letters_stays_in_the_box(cfg):
    _password("名前" * 16)
    _drawn(cfg, 40, 12)


# ---------- where it is, and what steps back ----------

def _screen(cfg, question_box, size=(200, 55), **values):
    """{module: [(text, color)]}"""
    ctx = _ctx(cfg, question_box=question_box, **values)
    if question_box == "preview":
        ctx.selected_item = render.asked(ctx)
    boxes = compute_boxes(cfg.layout, *size)
    seen = {}
    for module_box in cfg.layout.boxes:
        stdscr = FakeStdscr()
        render.draw_all(stdscr, SimpleNamespace(boxes=[module_box]), boxes, ctx)
        if module_box.name == "sidebar":
            sidebar.draw_hidden_indicators(stdscr, boxes["sidebar"], ctx, "sidebar")
        seen[module_box.name] = [(text, color) for _row, _col, text, color in stdscr.calls if text.strip()]
    return seen


@pytest.mark.parametrize("question_box", ["preview", "connectivity"])
def test_only_the_question_stands_out(cfg, question_box):
    _password()
    screen = _screen(cfg, question_box)

    assert {name for name, drawn in screen.items() if any(not color & curses.A_DIM for _text, color in drawn)} == {question_box}
    asked_in = {name for name, drawn in screen.items() if ("wants a password", THEME["text"]) in drawn}
    assert asked_in == {question_box}
    # The box it isn't in goes on showing the networks.
    assert any("Home" in text for text, _color in screen["connectivity"]) == (question_box == "preview")


def test_neither_does_the_number_of_hidden_workspaces(cfg):
    _password()
    drawn = _screen(cfg, "preview", size=(200, 30))["sidebar"]
    assert any("ws" in text and "+" in text for text, _color in drawn)
    assert all(color & curses.A_DIM for _text, color in drawn)


def test_a_shortcut_that_asks_on_top_of_it_has_its_colors(cfg):
    _password()
    screen = _screen(cfg, "preview", pending_confirm={"action": cfg.power_menu_actions[-1], "source": "power_menu"})
    assert any(not color & curses.A_DIM for _text, color in screen["power_menu"])


def test_the_preview_takes_it_unless_it_is_missing_or_tiny():
    assert preview.has_room_for_question((0, 0, 30, 8))
    assert not any(map(preview.has_room_for_question, [None, (0, 0, 29, 8), (0, 0, 30, 7), (0, 0, 0, 0)]))
