"""Names tuicc doesn't choose (window titles, songs, the SSIDs of
strangers) can hold control characters. Here every such name has some,
and every module gets drawn with each of its items selected. addstr()
must see none of them: a line break goes on outside its box and erases
the rest of the row, an escape sequence reaches the terminal, and a NUL
raises.
"""

import dataclasses
import unicodedata
from types import SimpleNamespace

import pytest

from tuicc import render
from tuicc.audio.model import AudioSink
from tuicc.connectivity.model import (
    AdapterInfo, BluetoothAdapterInfo, BluetoothDevice, ConnectionDiagnostics, WifiNetwork,
)
from tuicc.context import RenderContext
from tuicc.media.model import Player
from tuicc.modules import connectivity, launcher
from tuicc.procmon import WindowStat
from tuicc.render_utils import (
    display_width, draw_width_safe, marquee_text, printable, wc_truncate, wrap_text,
)
from tuicc.weather import DayForecast, WeatherNow

from _curses_stub import FakeStdscr
from _fresh_install_helpers import FreshInstallStatus, load_packaged_default_config
from test_draw_smoke import _sway_fixture_state

NASTY = "a\nb\rc\0d\x1b[31me\x9bf\tg"


def _controls(text):
    return [char for char in text if unicodedata.category(char) == "Cc"]


class NastyStatus(FreshInstallStatus):
    def __init__(self, data, error=None):
        self.data = data
        self.error = error

    def domain_names(self):
        return set(self.data)

    def get(self, name):
        return None if self.error else self.data.get(name)

    def get_error(self, name):
        return self.error

    def get_action_error(self, name):
        return self.error

    def get_action_error_for(self, name, key):
        return self.error


def _data(state):
    entry = {"identifier": NASTY, "message": NASTY, "count": 2, "first_seen": None, "last_seen": None}
    return {
        "wifi": [WifiNetwork(NASTY, connected=i == 0, signal=70, known=i < 2, security="psk") for i in range(3)],
        "wifi_adapter": AdapterInfo(name=NASTY, address=NASTY, model=NASTY, vendor=NASTY, supported_modes=[NASTY],
                                    mode=NASTY, powered=True, state=NASTY),
        "wifi_diagnostics": ConnectionDiagnostics(frequency=5180, channel=36, security=NASTY, cipher=NASTY,
                                                  ip_address=NASTY),
        "bluetooth": [BluetoothDevice(f"dev{i}", NASTY, connected=i == 0, paired=i < 2, icon=NASTY) for i in range(3)],
        "bluetooth_adapter": BluetoothAdapterInfo(name=NASTY, address=NASTY, powered=True, pairable=True),
        "audio": [AudioSink("1", NASTY, 40, muted=False, is_default=True)],
        "media": [Player("bus", NASTY, NASTY, "Playing", NASTY, NASTY, NASTY, NASTY, True, True, True, True)],
        "windows": [WindowStat(window.id, NASTY, NASTY, None, 5.0, 1000) for window in state.all_windows()],
        "diagnostics": {"failed_units": [NASTY], "oom_events": [entry], "general_errors": [entry],
                        "summary": "3 issues"},
        "weather": WeatherNow(NASTY, 1.0, 1.0, 50, 3.0, "☀️", NASTY, days=[DayForecast("01.01", "☀️", 3.0, 1.0)]),
    }


@pytest.fixture
def drawn(tmp_path, monkeypatch):
    """draw(module, **context) -> (what reached addstr(), the module's nav items)"""
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    state = _sway_fixture_state()
    for region in state.regions:
        region.windows = [dataclasses.replace(window, app_id=NASTY, title=NASTY) for window in region.windows]
    status_data = _data(state)

    def draw(module, error=None, **context):
        ctx = RenderContext(**{
            "state": state, "selected_id": None, "focus_id": state.focused_region_id, "theme": cfg.theme,
            "config": cfg, "active_module": module, "status": NastyStatus(status_data, error),
            "wifi_networks": None if error else status_data["wifi"], "wifi_error": error,
            "bluetooth_devices": None if error else status_data["bluetooth"], "bluetooth_error": error,
            "preview_renderers": render.PREVIEW_RENDERERS, **context,
        })
        stdscr = FakeStdscr()
        render.MODULES[module](stdscr, (0, 0, 100, 40), ctx, module)
        nav_items = render.NAV_PROVIDERS.get(module, lambda *args: [])((0, 0, 100, 40), ctx, module)
        return [text for _, _, text, _ in stdscr.calls], nav_items

    return draw


def _assert_clean(texts):
    assert texts
    assert [text for text in texts if _controls(text)] == []


@pytest.mark.parametrize("module", sorted(render.MODULES))
def test_a_module_with_nothing_selected(drawn, module):
    texts, _ = drawn(module)
    _assert_clean(texts)


@pytest.mark.parametrize("module", sorted(render.MODULES))
def test_each_item_of_a_module_selected_and_previewed(drawn, module):
    _, nav_items = drawn(module)
    for item in nav_items:
        texts, _ = drawn(module, selected_id=item.id, selected_item=item)
        _assert_clean(texts)
        texts, _ = drawn("preview", selected_id=item.id, selected_item=item, active_module=module)
        _assert_clean(texts)


@pytest.mark.parametrize("module", sorted(render.MODULES))
def test_an_error_message(drawn, module):
    texts, _ = drawn(module, error=NASTY)
    _assert_clean(texts)


def test_the_apps_a_launcher_search_finds(drawn, monkeypatch):
    monkeypatch.setattr(launcher, "_get_apps", lambda: [(f"\0{NASTY}", "true", "app")])
    texts, _ = drawn("launcher", typing_mode=True, search_query="a")
    assert "[A]" in texts
    _assert_clean(texts)


def test_the_apps_a_launcher_search_finds_in_the_preview(drawn, monkeypatch):
    app = (f"\0{NASTY}", NASTY, NASTY)
    monkeypatch.setattr(launcher, "_get_apps", lambda: [app])
    monkeypatch.setattr(launcher, "_apps_details", {app: launcher.AppDetails(NASTY, description=NASTY)})
    item = launcher.preview_item(launcher.LauncherState(typing_mode=True))
    texts, _ = drawn("preview", typing_mode=True, selected_item=item)
    assert len([text for text in texts if text.strip()]) > 2
    _assert_clean(texts)
    _assert_clean(drawn("launcher", typing_mode=True, launcher_list_rows=1, launcher_target_name=NASTY)[0])
    _assert_clean(drawn("preview", typing_mode=True, launcher_target_name=NASTY)[0])


@pytest.mark.parametrize("section", ["wifi", "bluetooth"])
def test_browsing_networks_and_devices(drawn, section):
    connectivity.start_browsing(section)
    try:
        for item in drawn("connectivity")[1]:
            _assert_clean(drawn("connectivity", selected_id=item.id, selected_item=item)[0])
            _assert_clean(drawn("preview", selected_id=item.id, selected_item=item, active_module="connectivity")[0])
    finally:
        connectivity.stop_browsing()


@pytest.mark.parametrize("start, stop", [
    (lambda: connectivity.start_passphrase_entry(NASTY), connectivity.cancel_passphrase_entry),
    (lambda: connectivity.request_forget(NASTY), connectivity.cancel_forget),
    (lambda: connectivity.start_pairing_confirm(
        SimpleNamespace(kind="confirm", device_id="id", device_name=NASTY, passkey=1)),
     connectivity.cancel_pairing_confirm),
])
def test_prompts_that_name_a_network_or_a_device(drawn, start, stop):
    start()
    try:
        _assert_clean(drawn("connectivity")[0])
    finally:
        stop()


# ---------- the helpers all of this goes through ----------

def test_printable_keeps_a_space_for_each_control_character():
    assert printable(NASTY) == "a b c d [31me f g"


def test_printable_leaves_other_text_alone():
    text = "Kde domov můj ☀️ 日本 e\u0301 \u00a0"
    assert printable(text) == text


def test_width_is_that_of_the_text_as_it_gets_drawn():
    assert display_width("a\nb") == 3
    assert display_width("\x1b日本") == 5


def test_cut_and_scrolled_and_wrapped_texts_are_clean():
    assert wc_truncate("ab\ncd", 4) == "ab c"
    assert wc_truncate("ab\ncd", 10) == "ab cd"
    assert marquee_text("a\nb", 10, 0.0) == "a b"
    assert not _controls(marquee_text("a\nb" * 10, 5, 3.0))
    assert wrap_text("one\ntwo", 4) == ["one", "two"]


def test_a_text_drawn_as_it_is():
    stdscr = FakeStdscr()
    draw_width_safe(stdscr, 1, 2, "a\nb☀️\0c", 0)
    _assert_clean([text for _, _, text, _ in stdscr.calls])
