"""The preview of the Connectivity module: the list on the left, details
on the right, the same before and after a section is entered."""

import curses

import pytest

from tuicc import render
from tuicc.connectivity.model import AdapterInfo, BluetoothAdapterInfo, BluetoothDevice, ConnectionDiagnostics, WifiNetwork
from tuicc.context import RenderContext
from tuicc.model import WMState
from tuicc.modules import connectivity, preview
from tuicc.render_utils import display_width

from _curses_stub import FakeStdscr
from _fresh_install_helpers import load_packaged_default_config

THEME = {"accent": 1 << 8, "text": 2 << 8, "urgent": 3 << 8, "selected": 4 << 8, "border": 5 << 8}
NETWORKS = [
    WifiNetwork("Home", True, 80, True, "psk", True, False, "2026-08-10T05:35:00Z"),
    WifiNetwork("Cafe", False, 7, False, "open"),
    WifiNetwork("名前", False, None, True),
]
DEVICES = [
    BluetoothDevice("AA", "Headphones", True, 80, True, True, icon="audio-headphones", address_type="public"),
    BluetoothDevice("BB", "Mouse", False),
    BluetoothDevice("CC", "TV", False, paired=False, rssi=-70),
]
ADAPTERS = {"wifi": AdapterInfo, "bluetooth": BluetoothAdapterInfo}
DOMAINS = {
    "wifi_adapter": AdapterInfo("wlan0", powered=True, state="connected"),
    "wifi_diagnostics": ConnectionDiagnostics(5200, 40, "sae", -58, "CCMP-128", 390.0, 292.6, "192.0.2.17"),
    "bluetooth_adapter": BluetoothAdapterInfo("hci0", powered=True, pairable=True),
}


class Status:
    def __init__(self, domains=None, pending=(), errors=None):
        self.domains, self.pending, self.errors = {**DOMAINS, **(domains or {})}, pending, errors or {}

    def get(self, name):
        return self.domains.get(name)

    def is_pending(self, name, key):
        return (name, key) in self.pending

    def get_action_error_for(self, name, key):
        return self.errors.get((name, key))


class Shown:
    """What the preview draws for one selected item."""

    def __init__(self, ctx, item, w, h):
        self.item, self.stdscr = item, FakeStdscr()
        ctx.selected_item = item
        preview.draw(self.stdscr, (10, 5, w, h), ctx, "preview")
        self.cells = {}
        for row, col, text, attr in self.stdscr.calls:
            for char in text:
                for i in range(display_width(char)):
                    self.cells[row - 5, col - 10 + i] = (char if i == 0 else "", attr)
                col += display_width(char)
        self.rows = ["".join(self.cells.get((row, col), " ")[0] for col in range(w)) for row in range(h)]
        # Without the frame's corner on the left.
        self.lists = [row[1:].split("│")[0].rstrip() for row in self.rows]

    def __contains__(self, text):
        return any(text in row for row in self.rows)

    def row_of(self, text):
        return next(row for row, line in enumerate(self.rows) if text in line)

    def value_of(self, label):
        line = next(line for line in self.rows if f"│  {label}  " in line)
        return line.split("│", 1)[1].split(label, 1)[1].strip()

    def bar(self):
        """The text on it."""
        return "".join(char for char, attr in self.cells.values() if attr & curses.A_REVERSE).strip()

    def color_of(self, text):
        row = self.row_of(text)
        return self.cells[row, self.rows[row].index(text)][1]


@pytest.fixture
def show(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)

    def show(section="wifi", key=None, items=None, error=None, status=None, size=(140, 35)):
        """key: of the selected item, None for the header."""
        if items is None and error is None:
            items = NETWORKS if section == "wifi" else DEVICES
        ctx = RenderContext(
            state=WMState(), selected_id=None, focus_id=None, theme=THEME, config=cfg, active_module="connectivity",
            status=status or Status(), preview_renderers=render.PREVIEW_RENDERERS,
            wifi_networks=items if section == "wifi" else [], bluetooth_devices=items if section != "wifi" else [],
            wifi_error=error if section == "wifi" else None, bluetooth_error=error if section != "wifi" else None,
        )
        item_id = f"connectivity:{'wifi' if section == 'wifi' else 'bt'}:{key or 'header'}"
        if key is not None:
            connectivity.start_browsing(section)
            ctx.selected_id = item_id
        try:
            nav_items = connectivity.nav_items((0, 0, 40, 12), ctx, "connectivity")
        finally:
            connectivity.stop_browsing()
        return Shown(ctx, next(item for item in nav_items if item.id == item_id), *size)

    return show


@pytest.mark.parametrize("section, connected", [("wifi", "Home"), ("bluetooth", "AA")])
@pytest.mark.parametrize("size", [(140, 35), (90, 16)])
def test_entering_a_section_moves_nothing(show, section, connected, size):
    before, after = show(section, size=size), show(section, connected, size=size)

    footer = after.row_of("[Enter]") - 1
    assert after.rows[:footer] == before.rows[:footer]
    assert size[0] < 100 or before.row_of("[Enter]") - 1 == footer
    assert not before.bar() and after.bar()


def test_every_network_is_in_the_list_with_its_signal(show):
    shown = show(key="Cafe")

    assert "Available networks [3]" in shown
    assert "● Home" in shown and "○ [new] Cafe" in shown and "○ 名前" in shown
    home, cafe = (next(row for row in shown.lists if name in row) for name in ("Home", "Cafe"))
    assert home.endswith(" 80%") and cafe.endswith("  7%") and len(home) == len(cafe)
    assert shown.bar().split() == ["○", "[new]", "Cafe", "7%"]


def test_more_networks_than_visible_slots_are_all_listed(show):
    networks = [WifiNetwork(f"net{i:02}", False, 50) for i in range(20)]

    shown = show(items=networks)

    assert all(network.ssid in shown for network in networks)


def test_long_list_scrolls_with_the_selection(show):
    networks = [WifiNetwork(f"net{i:02}", False, 50) for i in range(60)]
    top, middle, end = (show(items=networks, key=f"net{i:02}") for i in (0, 30, 59))

    assert any("↓" in row for row in top.lists) and not any("↑" in row for row in top.rows)
    assert "↑" in middle and "↓" in middle
    assert "↑" in end and not any("↓" in row for row in end.lists)
    for shown, name in ((top, "net00"), (middle, "net30"), (end, "net59")):
        assert name in shown.bar()
        listed = sum("○ net" in row for row in shown.rows)
        hidden = [int(row.split()[1]) for row in shown.lists if " more" in row]
        assert listed + sum(hidden) == 60


def test_details_follow_the_selection(show):
    assert show(key="Home").value_of("Security") == "WPA/WPA2-Personal"
    assert show(key="Cafe").value_of("Security") == "Open (no security)"
    assert show(key="名前").value_of("Signal") == "unknown"


def test_known_network_details(show):
    home, cafe = show(key="Home"), show(key="Cafe")

    assert (home.value_of("Known"), home.value_of("Auto-connect"), home.value_of("Hidden")) == ("yes", "yes", "no")
    assert home.value_of("Last connected").startswith("2026-08-10")
    assert cafe.value_of("Known") == "no"
    assert not any(label in cafe for label in ("Auto-connect", "│  Hidden", "Last connected"))


def test_values_stay_in_their_column_from_one_network_to_the_next(show):
    home, cafe = show(key="Home"), show(key="Cafe")

    assert home.rows[home.row_of("Signal  ")].index("80%", 60) == cafe.rows[cafe.row_of("Signal  ")].index("7%", 60)


def test_connection_is_shown_for_the_connected_network_only(show):
    header, home, cafe = show(), show(key="Home"), show(key="Cafe")

    for shown in (header, home):
        assert shown.value_of("Frequency") == "5.20 GHz, channel 40"
        assert shown.value_of("RSSI") == "-58 dBm"
        assert shown.value_of("Live security") == "WPA3-Personal (SAE)"
        assert shown.value_of("Cipher") == "CCMP-128"
        assert shown.value_of("Rate") == "↑ 390.0  ↓ 292.6 Mb/s"
        assert shown.value_of("IP address") == "192.0.2.17"
    assert "Frequency" not in cafe and "Connection" not in cafe
    assert "Device wlan0" in cafe


@pytest.mark.parametrize("diagnostics, rows", [
    (ConnectionDiagnostics(), []),
    (ConnectionDiagnostics(channel=4), [("Channel", "4")]),
    (ConnectionDiagnostics(frequency=2427), [("Frequency", "2.43 GHz")]),
    (ConnectionDiagnostics(tx_bitrate=144.4), [("Rate", "↑ 144.4 Mb/s")]),
    (ConnectionDiagnostics(rx_bitrate=130.0), [("Rate", "↓ 130.0 Mb/s")]),
    (ConnectionDiagnostics(security="WPA3-Personal"), [("Live security", "WPA3-Personal")]),
])
def test_only_what_is_known_about_the_connection(show, diagnostics, rows):
    assert connectivity._connection_rows(diagnostics) == rows
    if not rows:
        assert "Connection" not in show(status=Status({"wifi_diagnostics": diagnostics}))


def test_not_connected(show):
    shown = show(items=NETWORKS[1:])

    assert "Not connected" in shown and "Device wlan0" in shown
    assert "Connection" not in shown


@pytest.mark.parametrize("section, key, domain", [("wifi", "Cafe", "wifi"), ("bluetooth", "BB", "bluetooth")])
def test_progress_and_failure_are_below_the_name_and_move_nothing(show, section, key, domain):
    calm = show(section, key)
    connecting = show(section, key, status=Status(pending={(domain, key)}))
    failed = show(section, key, status=Status(errors={(domain, key): "it broke"}))
    other = show(section, key, status=Status(pending={(domain, "Home")}, errors={(domain, "AA"): "it broke"}))

    assert "Connecting…" in connecting and connecting.row_of("Connecting…") == 2
    assert failed.row_of("⚠ it broke") == 2 and failed.color_of("⚠ it broke") == THEME["urgent"]
    assert calm.rows[3:] == connecting.rows[3:] == failed.rows[3:]
    assert other.rows == calm.rows


def test_disconnecting(show):
    assert "Disconnecting…" in show(key="Home", status=Status(pending={("wifi", "Home")}))


def test_a_long_failure_is_shown_whole(show):
    message = "a rather long explanation of what went wrong with the connection, which has to go on in the next row and the one after"

    shown = show(key="Cafe", status=Status(errors={("wifi", "Cafe"): message}))

    details = " ".join(row[3:].split("│")[1].strip() for row in shown.rows[1:10])
    assert message in details


@pytest.mark.parametrize("section, domain, noun", [("wifi", "wifi", "networks"), ("bluetooth", "bluetooth", "devices")])
@pytest.mark.parametrize("key", [None, "empty"])
def test_nothing_in_range(show, section, domain, noun, key):
    shown = show(section, key, items=[])
    powering = show(section, key, items=[], status=Status({f"{domain}_adapter": ADAPTERS[section]("x0", powered=False)}, {(domain, "power")}))
    other = show(section, key, items=[], status=Status(pending={("bluetooth" if domain == "wifi" else "wifi", "power")}))

    assert f"No {noun} in range" in shown and "[0]" in shown and "Device" in shown
    assert "Powering on…" in powering and powering.value_of("Powered") == "no"
    assert other.rows == shown.rows


@pytest.mark.parametrize("section, noun", [("wifi", "networks"), ("bluetooth", "devices")])
def test_an_error_is_not_an_empty_list(show, section, noun):
    shown = show(section, error="D-Bus unreachable")

    assert shown.color_of("⚠ D-Bus unreachable") == THEME["urgent"]
    assert f"No {noun}" not in shown and "[0]" not in shown


@pytest.mark.parametrize("section, prefix", [("wifi", "wifi"), ("bluetooth", "bt")])
def test_empty_section_can_be_selected(show, section, prefix):
    on, off = (
        show(section, "empty", items=[], status=Status({f"{section}_adapter": ADAPTERS[section]("x0", powered=powered)}))
        for powered in (True, False)
    )

    assert on.item.target_kind == f"{prefix}_empty"
    [(keys, _color)] = on.item.preview_footer
    assert "Scan" in keys and "Power" in keys and "Connect" not in keys and "Forget" not in keys
    assert off.item.preview_footer == [("[P] Power   [Esc] Back", THEME["urgent"])]


def test_bluetooth_details(show):
    headphones, tv = show("bluetooth", "AA"), show("bluetooth", "CC")

    assert [headphones.value_of(label) for label in ("Connected", "Battery", "Paired", "Trusted", "Blocked", "Type", "Address")] \
        == ["yes", "80%", "yes", "yes", "no", "audio-headphones", "AA (public)"]
    assert tv.value_of("RSSI") == "-70 dBm"
    assert "Battery" not in tv and "Type  " not in tv
    assert "Device hci0" in tv and tv.value_of("Pairable") == "yes"


def test_blocked_device_stands_out(show):
    shown = show("bluetooth", "AA", items=[BluetoothDevice("AA", "Phone", False, blocked=True)])

    row = shown.row_of("Blocked")
    assert shown.cells[row, shown.rows[row].index("yes")][1] == THEME["urgent"]


@pytest.mark.parametrize("device, discovering, word", [
    ({"paired": False}, False, "[new]"),
    ({"paired": False, "rssi": -60}, True, "[new]"),
    ({"connected": True}, False, "[known; connected]"),
    ({"connected": True}, True, "[known; connected]"),
    ({}, False, ""),  # in range or not, nobody can say
    ({"rssi": -60}, True, "[known; detected]"),
    ({}, True, "[known; undetected]"),
])
def test_status_of_a_device(show, device, discovering, word):
    device = BluetoothDevice(**{"id": "AA", "name": "Thing", "connected": False, **device})

    shown = show("bluetooth", items=[device], status=Status({"bluetooth_discovering": discovering}))

    assert next(row for row in shown.lists if "Thing" in row).split("Thing")[1].strip() == word


def test_too_narrow_for_both_the_list_comes_first(show):
    shown = show(key="Cafe", size=(50, 22))

    assert shown.row_of("Available networks") < shown.row_of("○ [new] Cafe") < shown.row_of("Security")
    assert all(network.ssid in shown for network in NETWORKS[:2])


@pytest.mark.parametrize("size", [(34, 9), (50, 12), (70, 9)])
def test_failure_is_shown_in_a_small_box_too(show, size):
    assert "⚠ broke" in show(key="Cafe", size=size, status=Status(errors={("wifi", "Cafe"): "broke"}))


@pytest.mark.parametrize("notes", [[], [("⚠ failed because of something long", 0)]])
@pytest.mark.parametrize("count", [0, 1, 3, 19, 40])
def test_stays_in_its_box_with_the_selection_in_sight(count, notes):
    items = [(f"● [new] {'咖啡' if i % 4 == 0 else 'Network'} {i:02}", f"{i}%", 0) for i in range(count)]
    groups = [("名前 of it", [(f"Label {i}", "value 値 " * 9, 0) for i in range(7)]), ("Device", [("A", "b", 0)] * 9)]
    for w in range(1, 150, 14):
        for h in range(1, 40, 3):
            for selected in {0, count // 2, count - 1} if count else {None}:
                stdscr = FakeStdscr()
                section = connectivity.SectionPreview("Title", items, selected, None if items else ("⚠ long message " * 5, 0), notes, groups)

                assert connectivity.draw_preview(stdscr, (10, 5, w, h), section, THEME) == h

                for row, col, text, _attr in stdscr.calls:
                    assert not text or (5 <= row < 5 + h and 10 <= col and col + display_width(text) <= 10 + w), (w, h, text)
                if selected is not None and w >= 24 and h >= 5:
                    assert any(f"{selected:02}" in text for _row, _col, text, attr in stdscr.calls if attr & curses.A_REVERSE), (w, h)


@pytest.mark.parametrize("width, lines", [
    (60, ["[Enter] Connect   [S] Scan   [Esc] Back"]),
    (39, ["[Enter] Connect   [S] Scan   [Esc] Back"]),
    (38, ["[Enter] Connect   [S] Scan", "[Esc] Back"]),
    (12, ["[Enter] Connect", "[S] Scan", "[Esc] Back"]),
])
def test_footer_is_broken_between_two_keys(width, lines):
    assert preview._broken_to_fit([("[Enter] Connect   [S] Scan   [Esc] Back", 3)], width) == [(line, 3) for line in lines]
    assert preview._broken_to_fit(None, width) is None
