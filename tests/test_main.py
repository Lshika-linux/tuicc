"""Tests for main.py's own module-level dispatch/handler functions —
the ~24 already-plain functions defined above def main(stdscr) (do_*/
handle_*/any_two_level_module_expanded/_apply_launcher_routing_
default), each taking explicit params, no closures. main.py itself
(building NORMAL_KEY_HANDLERS/HANDOFF_TARGETS/MODE_HANDLERS as
closures and the while True: dispatch loop, both inside def main())
stays untested here — a materially bigger, separate refactor to make
testable (same cost/complexity call VISION.md's own R2 section already
made deferring resize_mode's own dispatch extraction), not attempted
in this pass.

main.py is safely importable as a plain module: its only module-level
side effects are locale.setlocale(...) and sys.path.insert(...) (both
idempotent), and main(stdscr) itself never runs (guarded by
`if __name__ == "__main__":`).
"""

import curses
import errno
import os
from types import SimpleNamespace

import pytest

import main
import tuicc.config
from tuicc.navigation import NavItem
from tuicc.loop_state import LoopState
from tuicc.model import WMState, Region, Window
from tuicc.modules.launcher import LauncherState
from tuicc.resize_mode import ResizeState, SpawnPickerState
from tuicc.help_mode import HelpState
from tuicc.layout import ModuleBox
from tuicc.actions import ActionContext
from tuicc.connectivity.model import WifiNetwork, AdapterInfo, BluetoothAdapterInfo, BluetoothDevice
from tuicc.wm_config_parser import WmConfigInfo

from _fresh_install_helpers import load_packaged_default_config


class _FakeStatusWorker:
    def __init__(self, snapshots=None):
        self._snapshots = dict(snapshots or {})
        self.action_calls = []

    def set(self, name, value):
        self._snapshots[name] = value

    def get(self, name):
        return self._snapshots.get(name)

    def request_action(self, domain, action, value, pending_key=None):
        self.action_calls.append((domain, action, value, pending_key))


class _FakeMailbox:
    def __init__(self, pending=False, request=None):
        self._pending = pending
        self._request = request

    def has_pending(self):
        return self._pending


class _FakeAgent:
    def __init__(self, mailbox=None):
        self.mailbox = mailbox if mailbox is not None else _FakeMailbox()
        self.cancel_current_calls = 0
        self.reply_passphrase_calls = []
        self.reply_pairing_calls = []

    def cancel_current(self):
        self.cancel_current_calls += 1

    def reply_passphrase(self, text):
        self.reply_passphrase_calls.append(text)

    def reply_pairing(self, accept):
        self.reply_pairing_calls.append(accept)


class _FakeProvider:
    def __init__(self, groups=None):
        self.no_focus_next_window_calls = []
        self._groups = groups or {}

    def no_focus_next_window(self, pid):
        self.no_focus_next_window_calls.append(pid)

    def list_container_groups(self, region_id):
        return self._groups.get(region_id, [])


# ==================== single-purpose do_*/handle_* ====================

def test_do_enter_resize_opens_a_browsing_session():
    resize = ResizeState()
    main.do_enter_resize(resize)
    assert resize.active is True
    assert resize.editing is False


def test_do_enter_help_opens_the_panel_and_claims_the_stack():
    loop_state = LoopState()
    help_state = HelpState()
    main.do_enter_help(loop_state, help_state)
    assert help_state.active is True
    assert loop_state.mode_stack[-1] == "help"


def test_handle_help_the_arrows_scroll_a_page_or_pick_a_color(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    up, down = cfg.keybinds["up"], cfg.keybinds["down"]
    help_state = HelpState(active=True, page="resize")

    def press(*keys):
        for key in keys:
            assert main.handle_help(key, LoopState(), cfg, help_state, None, None) is True
        return help_state.page, help_state.scroll, help_state.color_index

    assert press(down, down, down, up) == ("resize", 2, 0)
    assert press(27) == (None, 0, 0)
    assert press(ord("3"), down) == ("colors", 0, 1)
    assert press(27) == (None, 0, 1)


def test_do_enter_box_editing_claims_the_stack(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    loop_state = LoopState()
    resize = ResizeState()
    box = cfg.layout.boxes[0]

    main.do_enter_box_editing(loop_state, resize, box)

    assert resize.editing is True
    assert loop_state.mode_stack[-1] == "resize_editing"


def test_do_spawn_picker_opens_when_a_module_is_still_available(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    cfg.layout.boxes = [b for b in cfg.layout.boxes if b.name != "bars"]  # leave "bars" spawnable
    loop_state = LoopState()
    spawn_picker = SpawnPickerState()

    main.do_spawn_picker(loop_state, cfg, spawn_picker)

    assert spawn_picker.active is True
    assert loop_state.mode_stack[-1] == "spawn_picker"


def test_do_spawn_picker_does_not_claim_the_stack_when_nothing_is_spawnable(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    cfg.layout.boxes = [ModuleBox(name=n, x=0, y=0, w=0.1, h=0.1) for n in main.MODULES.keys()]
    loop_state = LoopState()
    spawn_picker = SpawnPickerState()

    main.do_spawn_picker(loop_state, cfg, spawn_picker)

    assert spawn_picker.active is False
    assert loop_state.mode_stack == ["normal"]


class _DismissProvider:
    def __init__(self, can_hide):
        self.dismiss_calls = 0
        self._can_hide = can_hide

    def can_hide_self(self):
        return self._can_hide

    def dismiss_self(self):
        self.dismiss_calls += 1


def test_do_dismiss_hides_and_resets(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)

    provider = _DismissProvider(can_hide=True)
    loop_state = LoopState(mode_stack=["normal", "help"], selected_id="control:0")
    wifi_agent = _FakeAgent()

    main.do_dismiss(loop_state, ResizeState(), SpawnPickerState(), HelpState(), LauncherState(), provider, wifi_agent, None)

    assert loop_state.dismissed is True
    assert provider.dismiss_calls == 1
    assert loop_state.mode_stack == ["normal"]
    assert wifi_agent.cancel_current_calls == 1
    assert loop_state.resize_message is None


def test_do_dismiss_explains_why_the_window_stayed_when_it_cannot_hide(tmp_path, monkeypatch):
    # No self_app_id: the self-mark may sit on the user's own terminal,
    # so the provider refuses to hide it, and the user is told why.
    load_packaged_default_config(tmp_path, monkeypatch)
    provider = _DismissProvider(can_hide=False)
    loop_state = LoopState(mode_stack=["normal"], selected_id="control:0")

    main.do_dismiss(loop_state, ResizeState(), SpawnPickerState(), HelpState(), LauncherState(), provider, _FakeAgent(), None)

    assert loop_state.resize_message == main.NOT_HIDDEN_MESSAGE
    assert loop_state.resize_message_until > 0


def test_any_two_level_module_expanded_reports_winrestore(tmp_path, monkeypatch):
    main.winrestore_mode.start_naming(1, "x")  # not "expanded", just proving nothing here false-positives
    main.winrestore_mode.handle_naming_key(27)
    assert main.any_two_level_module_expanded() is False


def test_do_save_layout_writes_and_shows_a_toast(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    loop_state = LoopState()
    resize = ResizeState()
    main.do_enter_resize(resize)

    main.do_save_layout(loop_state, cfg, resize, 192, 51)

    assert loop_state.resize_message == f"Saved preset {cfg.preset_number}"
    assert resize.active is False  # exit_edit_mode() ends the whole session


def test_do_new_preset_forks_a_new_preset_number(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    original_number = cfg.preset_number
    loop_state = LoopState()
    resize = ResizeState()

    main.do_new_preset(loop_state, cfg, resize, 192, 51)

    assert cfg.preset_number != original_number
    assert loop_state.resize_message == f"Saved as new preset {cfg.preset_number}"


def test_do_cycle_preset_switches_to_the_next_available_preset(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    loop_state = LoopState()
    resize = ResizeState()
    main.do_new_preset(loop_state, cfg, resize, 192, 51)  # now there are 2 presets to cycle between
    first_after_fork = cfg.preset_number

    main.do_cycle_preset(loop_state, cfg, resize)

    assert cfg.preset_number != first_after_fork
    assert loop_state.active_module == (cfg.layout.boxes[0].name if cfg.layout.boxes else None)


def _no_colors_needed(monkeypatch):
    """reassign_theme_pairs() and friends need a real screen."""
    monkeypatch.setattr(main, "reassign_theme_pairs", lambda theme: {"background": 1})
    monkeypatch.setattr(main, "apply_background", lambda stdscr, pairs: None)
    monkeypatch.setattr(main, "assign_control_toggle_pairs", lambda *args: {})


def _config_dir_is_read_only(monkeypatch, only=None):
    """only: the name of the one file that can't be written."""
    write = tuicc.config.write_atomically

    def refuse(path, text):
        if only is not None and path.name != only:
            return write(path, text)
        raise OSError(errno.EROFS, os.strerror(errno.EROFS), str(path))

    monkeypatch.setattr(tuicc.config, "write_atomically", refuse)


def _cycle_theme(loop_state, cfg, resize, help_state):
    main.do_cycle_theme_preset(loop_state, cfg, help_state, None, SimpleNamespace())


def _edit_color(loop_state, cfg, resize, help_state):
    main.help_mode.start_color_edit(help_state, {})
    help_state.color_input = "red"
    main.handle_help_colors(cfg.keybinds["confirm"], loop_state, cfg, help_state, None, SimpleNamespace())


def _rename_slot(loop_state, cfg, resize, help_state):
    main.winrestore_mode.start_naming(1, "work")
    main.handle_winrestore_naming(cfg.keybinds["confirm"], loop_state, cfg)


@pytest.mark.parametrize("do, message", [
    (lambda state, cfg, resize, help_state: main.do_save_layout(state, cfg, resize, 192, 51), "Layout not saved: 1.toml"),
    (lambda state, cfg, resize, help_state: main.do_new_preset(state, cfg, resize, 192, 51), "Preset not saved: 3.toml"),
    (lambda state, cfg, resize, help_state: main.do_cycle_preset(state, cfg, resize), "preset 2, but tuicc will start with the old one: config.toml"),
    (_cycle_theme, "Applied Dracula, but not saved: config.toml"),
    (_edit_color, "Color not saved: config.toml"),
    (_rename_slot, "Name not saved: config.toml"),
])
def test_a_settings_file_that_cant_be_written_is_a_message(tmp_path, monkeypatch, do, message):
    # A config.toml managed by something else is read-only, for example.
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    _no_colors_needed(monkeypatch)
    _config_dir_is_read_only(monkeypatch)
    loop_state = LoopState()

    do(loop_state, cfg, ResizeState(), HelpState())

    assert loop_state.resize_message == f"{message}: Read-only file system"
    assert loop_state.resize_message_urgent is True


def test_new_preset_is_there_even_if_config_toml_cant_be_changed(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    _config_dir_is_read_only(monkeypatch, only="config.toml")
    loop_state = LoopState()

    main.do_new_preset(loop_state, cfg, ResizeState(), 192, 51)

    assert cfg.preset_number == 3
    assert (tmp_path / "presets" / "3.toml").exists()
    assert loop_state.resize_message == (
        "Saved as new preset 3, but tuicc will start with the old one: config.toml: Read-only file system")
    assert loop_state.resize_message_urgent is True


@pytest.mark.parametrize("broken, reason", [
    ('[[box]]\nname = "sidebar"\nx = 0.0,5\n', "Expected newline or end of document after a statement (at line 3, column 8)"),
    ('[[box]]\nname = "sidebar"\nx = 0.0\ny = 0.0\nw = 1.0\n',
     "box 'sidebar' in preset 2 needs exactly one of h (ratio) or fh (fixed rows), not neither"),
    ('[[box]]\nx = 0.0\ny = 0.0\nw = 1.0\nh = 1.0\n', "'name' is missing"),
    ("", "'box' is missing"),
])
def test_cycling_presets_gets_past_a_broken_one(tmp_path, monkeypatch, broken, reason):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    main.do_new_preset(LoopState(), cfg, ResizeState(), 192, 51)
    assert cfg.preset_number == 3
    main.do_cycle_preset(LoopState(), cfg, ResizeState())
    assert cfg.preset_number == 1
    (tmp_path / "presets" / "2.toml").write_text(broken)
    loop_state = LoopState()

    main.do_cycle_preset(loop_state, cfg, ResizeState())

    assert cfg.preset_number == 3
    assert loop_state.resize_message == f"preset 3 (2.toml skipped: {reason})"


@pytest.mark.parametrize("broken, reason", [
    ('[theme]\naccent = "cy', "Unterminated string (at end of document)"),
    ('[theme]\naccent = "blu"\n', "Invalid color value: 'blu'."),
])
def test_cycling_colors_gets_past_a_broken_preset(tmp_path, monkeypatch, broken, reason):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    _no_colors_needed(monkeypatch)
    (tmp_path / "theme_presets").mkdir()
    (tmp_path / "theme_presets" / "1.toml").write_text(broken)
    help_state = HelpState()

    main.do_cycle_theme_preset(LoopState(), cfg, help_state, None, SimpleNamespace())

    assert help_state.color_message.startswith(f"Applied Dracula (1.toml skipped: {reason}")


def test_do_apply_reselect_uses_reselect_item_id_when_set():
    loop_state = LoopState()
    action_ctx = ActionContext(provider=None, status=None, reselect_item_id="control:2")

    main.do_apply_reselect(loop_state, action_ctx, ordered=[])

    assert loop_state.selected_id == "control:2"
    assert loop_state.active_module == "control"
    assert action_ctx.reselect_item_id is None


def test_do_apply_reselect_finds_a_named_workspace():
    # The WM's config calls it "3:web", its id is "3".
    items = [NavItem(id="sidebar:3:web", rect=(0, 0, 1, 1), focus_target="3:web")]
    loop_state = LoopState(selected_id="winrestore:action:1:load", active_module="winrestore")
    action_ctx = ActionContext(provider=None, status=None, reselect_region_id="3")

    main.do_apply_reselect(loop_state, action_ctx, ordered=items)

    assert (loop_state.selected_id, loop_state.active_module) == ("sidebar:3:web", "sidebar")


def test_do_apply_toast_drains_the_toast_message():
    loop_state = LoopState()
    action_ctx = ActionContext(provider=None, status=None, toast_message="Copied", toast_urgent=True)

    main.do_apply_toast(loop_state, action_ctx)

    assert loop_state.resize_message == "Copied"
    assert loop_state.resize_message_urgent is True
    assert action_ctx.toast_message is None
    assert action_ctx.toast_urgent is False


def test_do_apply_toast_is_a_no_op_when_nothing_was_set():
    loop_state = LoopState(resize_message="unrelated")
    action_ctx = ActionContext(provider=None, status=None)

    main.do_apply_toast(loop_state, action_ctx)

    assert loop_state.resize_message == "unrelated"


# ==================== startup ====================

@pytest.mark.parametrize("escdelay, expected", [(None, [25]), ("200", [])], ids=["ours", "the user's own"])
def test_escape_is_not_held_back_for_a_second(monkeypatch, escdelay, expected):
    calls = []
    monkeypatch.setattr(main.curses, "set_escdelay", calls.append)
    if escdelay is None:
        monkeypatch.delenv("ESCDELAY", raising=False)
    else:
        monkeypatch.setenv("ESCDELAY", escdelay)

    main.shorten_escape_wait()

    assert calls == expected


# ==================== winrestore/sysmon naming/nice-edit ====================

def test_handle_winrestore_naming_confirm_applies_and_releases_the_claim(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "set_winrestore_name", lambda slot, name: calls.append((slot, name)))
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n")}, winrestore_names={1: "Slot 1"})
    main.winrestore_mode.start_naming(1, "")
    try:
        for ch in "New":
            main.handle_winrestore_naming(ord(ch), LoopState(), cfg)
        still_claiming = main.handle_winrestore_naming(cfg.keybinds["confirm"], LoopState(), cfg)

        assert still_claiming is False
        assert cfg.winrestore_names[1] == "New"
        assert calls == [(1, "New")]
    finally:
        main.winrestore_mode.handle_naming_key(27)


def test_handle_winrestore_naming_escape_cancels_without_writing(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "set_winrestore_name", lambda slot, name: calls.append((slot, name)))
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n")}, winrestore_names={1: "Slot 1"})
    main.winrestore_mode.start_naming(1, "old")

    still_claiming = main.handle_winrestore_naming(27, LoopState(), cfg)

    assert still_claiming is False
    assert calls == []
    assert cfg.winrestore_names[1] == "Slot 1"


def _edit_nice(typed, monkeypatch, renice):
    """Types a nice value for pid 1234 and presses Enter."""
    monkeypatch.setattr(main.sysmon_mode, "renice", renice)
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n")})
    loop_state = LoopState()
    main.sysmon_mode.start_nice_edit("w1", pid=1234, current=0)
    for char in typed:
        main.handle_sysmon_nice(ord(char), loop_state, cfg)
    return main.handle_sysmon_nice(cfg.keybinds["confirm"], loop_state, cfg), loop_state


def test_handle_sysmon_nice_confirm_applies(monkeypatch):
    calls = []

    still_claiming, loop_state = _edit_nice("5", monkeypatch, lambda *args: calls.append(args))

    assert calls == [(1234, 5)]
    assert still_claiming is False
    assert main.sysmon_mode.is_editing_nice() is False
    assert loop_state.resize_message is None


@pytest.mark.parametrize("error, reason", [
    (errno.EACCES, "only root can lower it"),
    (errno.ESRCH, "the process is gone"),
    (errno.EPERM, "Operation not permitted"),
])
def test_handle_sysmon_nice_says_why_it_did_not_work(monkeypatch, error, reason):
    def fail(pid, value):
        raise OSError(error, os.strerror(error))

    still_claiming, loop_state = _edit_nice("5", monkeypatch, fail)

    assert still_claiming is False
    assert main.sysmon_mode.is_editing_nice() is False
    assert loop_state.resize_message == f"Nice value not changed: {reason}"
    assert loop_state.resize_message_urgent is True


def test_handle_sysmon_nice_escape_cancels():
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n")})
    main.sysmon_mode.start_nice_edit("w1", pid=1234, current=0)

    still_claiming = main.handle_sysmon_nice(27, LoopState(), cfg)

    assert still_claiming is False
    assert main.sysmon_mode.is_editing_nice() is False


# ==================== connectivity: browsing / hidden-ssid / passphrase / pairing ====================

def _browsing_cfg():
    return SimpleNamespace(keybinds={
        "confirm": ord("\n"), "scan": ord("s"), "wifi_forget": ord("f"),
        "wifi_connect_hidden": ord("h"), "wifi_power_toggle": ord("p"),
        "bt_power_toggle": ord("p"), "bt_pairable_toggle": ord("a"), "bt_trust_toggle": ord("t"),
        "confirm_yes": ord("y"), "confirm_no": ord("n"),
        "wifi_passphrase_visibility_toggle": ord("v"),
    })


def test_handle_connectivity_browsing_scan_requests_a_wifi_scan():
    cfg = _browsing_cfg()
    status = _FakeStatusWorker()
    loop_state = LoopState()
    main.connectivity_mode.start_browsing("wifi")
    try:
        still_claiming = main.handle_connectivity_browsing(cfg.keybinds["scan"], loop_state, cfg, status, set(), set())
        assert still_claiming is True
        assert status.action_calls == [("wifi", "scan", None, None)]
    finally:
        main.connectivity_mode.stop_browsing()
        main.connectivity_mode._scan_guarantee_until.clear()


def test_handle_connectivity_browsing_forget_request_then_confirm_yes():
    cfg = _browsing_cfg()
    network = WifiNetwork(ssid="MyWifi", connected=False)
    status = _FakeStatusWorker({"wifi": [network]})
    loop_state = LoopState(selected_id="connectivity:wifi:MyWifi")
    main.connectivity_mode.start_browsing("wifi")
    try:
        main.handle_connectivity_browsing(cfg.keybinds["wifi_forget"], loop_state, cfg, status, set(), set())
        assert main.connectivity_mode.is_confirming_forget() is True

        main.handle_connectivity_browsing(cfg.keybinds["confirm_yes"], loop_state, cfg, status, set(), set())

        assert main.connectivity_mode.is_confirming_forget() is False
        assert ("wifi", "forget", "MyWifi", None) in status.action_calls
    finally:
        main.connectivity_mode.stop_browsing()
        main.connectivity_mode.cancel_forget()


def test_handle_connectivity_browsing_an_unknown_network_has_nothing_to_forget():
    cfg = _browsing_cfg()
    status = _FakeStatusWorker({"wifi": [WifiNetwork(ssid="Cafe", connected=False, known=False)]})
    main.connectivity_mode.start_browsing("wifi")
    try:
        main.handle_connectivity_browsing(
            cfg.keybinds["wifi_forget"], LoopState(selected_id="connectivity:wifi:Cafe"), cfg, status, set(), set())
        assert main.connectivity_mode.is_confirming_forget() is False
    finally:
        main.connectivity_mode.stop_browsing()


def test_handle_connectivity_browsing_goes_through_the_devices_in_the_order_they_are_drawn():
    cfg = _browsing_cfg()
    devices = [BluetoothDevice(id=name, name=name, connected=name == "headphones")
               for name in ("keyboard", "mouse", "headphones", "speaker")]
    status = _FakeStatusWorker({"bluetooth": devices})
    loop_state = LoopState(selected_id="connectivity:bt:headphones")
    down, up = ord("j"), ord("k")
    main.connectivity_mode.start_browsing("bluetooth")
    try:
        walked = []
        for key in (down, down, down, down, up):
            main.handle_connectivity_browsing(key, loop_state, cfg, status, {down}, {up})
            walked.append(loop_state.selected_id.removeprefix("connectivity:bt:"))
        assert walked == ["keyboard", "mouse", "speaker", "headphones", "speaker"]
    finally:
        main.connectivity_mode.stop_browsing()


@pytest.mark.parametrize("selected_id", ["sidebar:3", "connectivity:wifi:header", "connectivity:wifi:Gone", None])
@pytest.mark.parametrize("key", ["confirm", "wifi_forget"])
def test_handle_connectivity_browsing_nothing_happens_to_a_network_that_is_not_selected(selected_id, key):
    cfg = _browsing_cfg()
    status = _FakeStatusWorker({"wifi": [WifiNetwork(ssid="Home", connected=False)]})
    main.connectivity_mode.start_browsing("wifi")
    try:
        main.handle_connectivity_browsing(cfg.keybinds[key], LoopState(selected_id=selected_id), cfg, status, set(), set())
        assert status.action_calls == []
        assert main.connectivity_mode.is_confirming_forget() is False
    finally:
        main.connectivity_mode.stop_browsing()


def test_handle_connectivity_browsing_hidden_ssid_key_claims_the_stack():
    cfg = _browsing_cfg()
    status = _FakeStatusWorker()
    loop_state = LoopState()
    main.connectivity_mode.start_browsing("wifi")
    try:
        still_claiming = main.handle_connectivity_browsing(cfg.keybinds["wifi_connect_hidden"], loop_state, cfg, status, set(), set())
        assert still_claiming is True
        assert loop_state.mode_stack[-1] == "connectivity_hidden_ssid"
        assert main.connectivity_mode.is_entering_hidden_ssid() is True
    finally:
        main.connectivity_mode.stop_browsing()
        main.connectivity_mode.cancel_hidden_ssid_entry()


def test_handle_connectivity_browsing_wifi_power_toggle_requests_the_opposite_state():
    cfg = _browsing_cfg()
    status = _FakeStatusWorker({"wifi_adapter": AdapterInfo(powered=True)})
    loop_state = LoopState()
    main.connectivity_mode.start_browsing("wifi")
    try:
        main.handle_connectivity_browsing(cfg.keybinds["wifi_power_toggle"], loop_state, cfg, status, set(), set())
        assert status.action_calls == [("wifi", "set_powered", False, "power")]
    finally:
        main.connectivity_mode.stop_browsing()


def test_handle_connectivity_browsing_bt_pairable_toggle():
    cfg = _browsing_cfg()
    status = _FakeStatusWorker({"bluetooth_adapter": BluetoothAdapterInfo(powered=True, pairable=False)})
    loop_state = LoopState()
    main.connectivity_mode.start_browsing("bluetooth")
    try:
        main.handle_connectivity_browsing(cfg.keybinds["bt_pairable_toggle"], loop_state, cfg, status, set(), set())
        assert status.action_calls == [("bluetooth", "set_pairable", True, "pairable")]
    finally:
        main.connectivity_mode.stop_browsing()


@pytest.mark.parametrize("device, requested", [
    (BluetoothDevice(id="AA", name="Headphones", connected=False), [("AA", True)]),
    (BluetoothDevice(id="AA", name="Headphones", connected=True, trusted=True), [("AA", False)]),
    (BluetoothDevice(id="AA", name="Stranger", connected=False, paired=False), []),
    (None, []),
])
def test_handle_connectivity_browsing_trust_goes_to_the_selected_paired_device(device, requested):
    cfg = _browsing_cfg()
    other = BluetoothDevice(id="BB", name="Speaker", connected=False)
    status = _FakeStatusWorker({"bluetooth": [other, *([device] if device else [])]})
    loop_state = LoopState(selected_id="connectivity:bt:AA")
    main.connectivity_mode.start_browsing("bluetooth")
    try:
        assert main.handle_connectivity_browsing(cfg.keybinds["bt_trust_toggle"], loop_state, cfg, status, set(), set()) is True
        # Under a key of its own: the device's would blink as if it were connecting.
        assert status.action_calls == [("bluetooth", "set_trusted", arg, "trust:AA") for arg in requested]
    finally:
        main.connectivity_mode.stop_browsing()


def test_handle_connectivity_browsing_trust_means_nothing_to_a_network():
    cfg = _browsing_cfg()
    status = _FakeStatusWorker({"wifi": [WifiNetwork(ssid="Home", connected=True)]})
    main.connectivity_mode.start_browsing("wifi")
    try:
        main.handle_connectivity_browsing(
            cfg.keybinds["bt_trust_toggle"], LoopState(selected_id="connectivity:wifi:Home"), cfg, status, set(), set())
        assert status.action_calls == []
    finally:
        main.connectivity_mode.stop_browsing()


def test_handle_connectivity_browsing_confirm_on_a_valid_selection_toggles_it():
    cfg = _browsing_cfg()
    network = WifiNetwork(ssid="MyWifi", connected=False)
    status = _FakeStatusWorker({"wifi": [network]})
    loop_state = LoopState(selected_id="connectivity:wifi:MyWifi")
    main.connectivity_mode.start_browsing("wifi")
    try:
        main.handle_connectivity_browsing(cfg.keybinds["confirm"], loop_state, cfg, status, set(), set())
        assert ("wifi", "connect", "MyWifi", None) in status.action_calls
    finally:
        main.connectivity_mode.stop_browsing()


def test_handle_connectivity_browsing_escape_exits_to_the_header():
    cfg = _browsing_cfg()
    status = _FakeStatusWorker()
    loop_state = LoopState()
    main.connectivity_mode.start_browsing("wifi")
    try:
        still_claiming = main.handle_connectivity_browsing(27, loop_state, cfg, status, set(), set())
        assert still_claiming is False
        assert main.connectivity_mode.is_browsing() is False
        assert loop_state.selected_id == "connectivity:wifi:header"
    finally:
        main.connectivity_mode.stop_browsing()  # safety net if the assertion above ever regresses


def test_handle_connectivity_hidden_ssid_confirm_requests_a_connect():
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n")})
    status = _FakeStatusWorker()
    loop_state = LoopState()
    main.connectivity_mode.start_hidden_ssid_entry()
    try:
        for ch in "MyHiddenNet":
            main.handle_connectivity_hidden_ssid(ord(ch), loop_state, cfg, status)
        still_claiming = main.handle_connectivity_hidden_ssid(cfg.keybinds["confirm"], loop_state, cfg, status)

        assert still_claiming is False
        assert status.action_calls == [("wifi", "connect_hidden", "MyHiddenNet", None)]
    finally:
        main.connectivity_mode.cancel_hidden_ssid_entry()


def test_handle_connectivity_passphrase_confirm_replies_and_marks_submitted():
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n"), "wifi_passphrase_visibility_toggle": ord("v")})
    wifi_agent = _FakeAgent(mailbox=_FakeMailbox(pending=True))
    main.connectivity_mode.start_passphrase_entry("MyWifi")
    try:
        for ch in "secret123":
            main.handle_connectivity_passphrase(ord(ch), cfg, wifi_agent, None)
        still_claiming = main.handle_connectivity_passphrase(cfg.keybinds["confirm"], cfg, wifi_agent, None)

        assert still_claiming is True  # waits for the daemon's own answer, doesn't release the claim yet
        assert wifi_agent.reply_passphrase_calls == ["secret123"]
        assert main.connectivity_mode.is_passphrase_waiting() is True
    finally:
        main.connectivity_mode.cancel_passphrase_entry()


def test_handle_connectivity_passphrase_mailbox_gone_cancels():
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n")})
    wifi_agent = _FakeAgent(mailbox=_FakeMailbox(pending=False))  # daemon cancelled on its own
    main.connectivity_mode.start_passphrase_entry("MyWifi")

    still_claiming = main.handle_connectivity_passphrase(ord("x"), cfg, wifi_agent, None)

    assert still_claiming is False
    assert main.connectivity_mode.is_entering_passphrase() is False


@pytest.mark.parametrize("key, requested", [
    (ord("\n"), [("wifi", "connect", "MyWifi", None)]),
    (27, []),
])
def test_handle_connectivity_passphrase_enter_after_an_error_tries_again(key, requested):
    # What the prompt offers: "Enter to retry, Esc to cancel".
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n")})
    status = _FakeStatusWorker()
    main.connectivity_mode.start_passphrase_entry("MyWifi")
    main.connectivity_mode.set_passphrase_error("Operation failed")

    still_claiming = main.handle_connectivity_passphrase(key, cfg, _FakeAgent(mailbox=_FakeMailbox()), status)

    assert still_claiming is False
    assert main.connectivity_mode.is_entering_passphrase() is False
    assert status.action_calls == requested


@pytest.mark.parametrize("key, still_open", [(ord("x"), True), (ord("\n"), True), (27, False)])
def test_only_escape_leaves_a_prompt_that_waits_for_the_daemon(key, still_open):
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n"), "confirm_yes": ord("y"), "confirm_no": ord("n")})
    agent = _FakeAgent(mailbox=_FakeMailbox())
    try:
        main.connectivity_mode.start_passphrase_entry("MyWifi")
        main.connectivity_mode.mark_passphrase_submitted()
        assert main.handle_connectivity_passphrase(key, cfg, agent, None) is still_open
        assert main.connectivity_mode.is_entering_passphrase() is still_open

        main.connectivity_mode.start_pairing_confirm(SimpleNamespace(device_id="AA", device_name="Headphones"))
        main.connectivity_mode.mark_pairing_submitted()
        assert main.handle_connectivity_pairing(key, cfg, agent) is still_open
        assert main.connectivity_mode.is_confirming_pairing() is still_open
    finally:
        main.connectivity_mode.cancel_passphrase_entry()
        main.connectivity_mode.cancel_pairing_confirm()


def test_handle_connectivity_pairing_confirm_yes_replies_true():
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n"), "confirm_yes": ord("y"), "confirm_no": ord("n")})
    bluez_agent = _FakeAgent(mailbox=_FakeMailbox(pending=True))
    request = SimpleNamespace(kind="confirm", device_id="AA:BB", device_name="Headphones", passkey=123456)
    main.connectivity_mode.start_pairing_confirm(request)
    try:
        still_claiming = main.handle_connectivity_pairing(cfg.keybinds["confirm_yes"], cfg, bluez_agent)
        assert still_claiming is True
        assert bluez_agent.reply_pairing_calls == [True]
    finally:
        main.connectivity_mode.cancel_pairing_confirm()


def test_handle_connectivity_pairing_escape_rejects():
    cfg = SimpleNamespace(keybinds={"confirm": ord("\n"), "confirm_yes": ord("y"), "confirm_no": ord("n")})
    bluez_agent = _FakeAgent(mailbox=_FakeMailbox(pending=True))
    request = SimpleNamespace(kind="confirm", device_id="AA:BB", device_name="Headphones", passkey=123456)
    main.connectivity_mode.start_pairing_confirm(request)

    still_claiming = main.handle_connectivity_pairing(27, cfg, bluez_agent)

    assert still_claiming is False
    assert bluez_agent.cancel_current_calls == 1
    assert main.connectivity_mode.is_confirming_pairing() is False


# ==================== launcher ====================

def _launched(pid):
    """What spawn_detached() returns for an app that is still running."""
    return SimpleNamespace(pid=pid, poll=lambda: None, returncode=None)


def test_handle_launcher_confirm_spawns_and_queues_a_move(tmp_path, monkeypatch):
    monkeypatch.setattr(main.launcher_mode, "_apps_cache", [("kitty", "kitty", "kitty")])
    monkeypatch.setattr(main, "spawn_detached", lambda *a, **k: _launched(4242))
    cfg = _launcher_cfg()
    provider = _FakeProvider()
    moves = main.pending_moves.PendingMovesQueue()
    app = SimpleNamespace(wm_config=None)
    launcher = LauncherState(typing_mode=True, search_query="kitty", search_selected_index=0,
                              saved_selected_id="sidebar:1", saved_active_module="sidebar")
    loop_state = LoopState(focus_id="2")
    state = WMState(regions=[Region(id="2", name="2", windows=[])], focused_region_id="2")

    still_claiming = main.handle_launcher(cfg.keybinds["confirm"], loop_state, cfg, state, launcher, provider, moves, app)

    assert still_claiming is False
    assert len(moves.entries) == 1
    assert moves.entries[0]["target_region"] == "2"
    assert provider.no_focus_next_window_calls == [4242]
    assert loop_state.selected_id == "sidebar:1"


def test_handle_launcher_confirm_when_spawn_fails_shows_a_toast(tmp_path, monkeypatch):
    monkeypatch.setattr(main.launcher_mode, "_apps_cache", [("kitty", "kitty", "kitty")])
    monkeypatch.setattr(main, "spawn_detached", lambda *a, **k: None)
    cfg = _launcher_cfg()
    provider = _FakeProvider()
    moves = main.pending_moves.PendingMovesQueue()
    app = SimpleNamespace(wm_config=None)
    launcher = LauncherState(typing_mode=True, search_query="kitty", search_selected_index=0)
    loop_state = LoopState()
    state = WMState()

    main.handle_launcher(cfg.keybinds["confirm"], loop_state, cfg, state, launcher, provider, moves, app)

    assert moves.entries == []
    assert loop_state.resize_message_urgent is True


def _launcher_cfg(launcher_terminal_command="", most_used_first=False):
    return SimpleNamespace(launcher_terminal_command=launcher_terminal_command, launcher_most_used_first=most_used_first, keybinds={
        "confirm": ord("\n"), "up": curses.KEY_UP, "down": curses.KEY_DOWN, "left": curses.KEY_LEFT, "right": curses.KEY_RIGHT,
        "tab": 9, "previous": 353, "launcher_previous_workspace": curses.KEY_PPAGE, "launcher_next_workspace": curses.KEY_NPAGE,
    })


def test_handle_launcher_tab_cycles_placement_mode(tmp_path, monkeypatch):
    cfg = _launcher_cfg()
    provider = _FakeProvider()
    launcher = LauncherState(typing_mode=True, placement_mode="tiled")
    loop_state = LoopState(focus_id="2")

    still_claiming = main.handle_launcher(
        cfg.keybinds["tab"], loop_state, cfg, WMState(), launcher, provider, main.pending_moves.PendingMovesQueue(), SimpleNamespace(wm_config=None),
    )

    assert still_claiming is True
    assert launcher.placement_mode == "stack_new"


def test_handle_launcher_shift_tab_cycles_placement_mode_backward(tmp_path, monkeypatch):
    cfg = _launcher_cfg()
    provider = _FakeProvider()
    launcher = LauncherState(typing_mode=True, placement_mode="tiled")
    loop_state = LoopState(focus_id="2")

    main.handle_launcher(
        cfg.keybinds["previous"], loop_state, cfg, WMState(), launcher, provider, main.pending_moves.PendingMovesQueue(), SimpleNamespace(wm_config=None),
    )

    assert launcher.placement_mode == "floating"  # wraps backward past "tiled"


def test_handle_launcher_tab_offers_existing_groups(tmp_path, monkeypatch):
    cfg = _launcher_cfg()
    provider = _FakeProvider(groups={"2": [{"label": "S1", "container_id": "10"}]})
    launcher = LauncherState(typing_mode=True, placement_mode="tab_new")
    loop_state = LoopState(focus_id="2")

    main.handle_launcher(
        cfg.keybinds["tab"], loop_state, cfg, WMState(), launcher, provider, main.pending_moves.PendingMovesQueue(), SimpleNamespace(wm_config=None),
    )

    assert launcher.placement_mode == "S1"


def _open_window(window_id):
    return Window(id=window_id, app_id="kitty", title="", focused=False, rect=(0, 0, 1, 1))


def _confirm_launch(
    monkeypatch, provider=None, moves=None, app=("kitty", "kitty", "kitty"), pid=4242, placement_mode="tiled", focus_id="2", cfg=None,
    state=None,
):
    """Enter on the only search result. Returns what spawn_detached() was
    given, the queue and the loop state."""
    commands = []
    monkeypatch.setattr(main.launcher_mode, "_apps_cache", [app])
    monkeypatch.setattr(main, "spawn_detached", lambda cmd, **k: commands.append(cmd) or _launched(pid))
    cfg = cfg if cfg is not None else _launcher_cfg()
    moves = moves if moves is not None else main.pending_moves.PendingMovesQueue()
    launcher = LauncherState(typing_mode=True, search_query=app[0], search_selected_index=0, placement_mode=placement_mode)
    loop_state = LoopState(focus_id=focus_id)
    state = state if state is not None else WMState(regions=[Region(id="2", name="2", windows=[])], focused_region_id="2")
    main.handle_launcher(
        cfg.keybinds["confirm"], loop_state, cfg, state, launcher, provider if provider is not None else _FakeProvider(), moves,
        SimpleNamespace(wm_config=None),
    )
    return commands, moves, loop_state


@pytest.mark.parametrize("mode", ["tiled", "stack_new", "tab_new", "floating"])
def test_handle_launcher_confirm_queues_the_picked_placement(monkeypatch, mode):
    _, moves, _ = _confirm_launch(monkeypatch, placement_mode=mode)

    assert moves.entries[0]["mode"] == mode
    assert moves.entries[0]["container_id"] is None


def test_handle_launcher_confirm_queues_the_picked_group(monkeypatch):
    provider = _FakeProvider(groups={"2": [{"label": "S1", "container_id": "10"}, {"label": "T1", "container_id": "11"}]})

    # Also with nothing picked in the sidebar: the focused workspace's.
    for focus_id in ("2", None):
        _, moves, _ = _confirm_launch(monkeypatch, provider, placement_mode="T1", focus_id=focus_id)
        assert moves.entries[0]["container_id"] == "11"


def test_handle_launcher_confirm_with_stale_group_label_falls_back_to_tiled(monkeypatch):
    # The picked group ("S1") no longer exists by confirm time — must
    # quietly degrade to plain tiled placement, not error.
    _, moves, _ = _confirm_launch(monkeypatch, _FakeProvider(groups={}), placement_mode="S1")

    assert moves.entries[0]["mode"] == "tiled"
    assert moves.entries[0]["container_id"] is None


def test_handle_launcher_confirm_queues_every_name_the_window_may_have(monkeypatch):
    codium = ("VSCodium", "codium", "VSCodium")
    monkeypatch.setattr(main.launcher_mode, "_apps_details", {codium: main.launcher_mode.AppDetails("codium")})

    _, moves, _ = _confirm_launch(monkeypatch, app=codium)

    assert moves.entries[0]["window_names"] == {"vscodium", "codium"}


def test_handle_launcher_confirm_marks_the_launch_and_starts_it_where_it_wants(monkeypatch):
    # What launch_trace.py finds the launch's processes by.
    given = {}
    kitty = ("kitty", "kitty", "kitty")
    monkeypatch.setattr(main.launcher_mode, "_apps_cache", [kitty])
    monkeypatch.setattr(main.launcher_mode, "_apps_details", {kitty: main.launcher_mode.AppDetails("kitty", directory="/srv")})
    monkeypatch.setattr(main, "spawn_detached", lambda cmd, **k: given.update(k) or _launched(4242))
    launcher = LauncherState(typing_mode=True, search_query="kitty")
    moves = main.pending_moves.PendingMovesQueue()

    main.handle_launcher(ord("\n"), LoopState(focus_id="2"), _launcher_cfg(), WMState(), launcher, _FakeProvider(), moves, SimpleNamespace(wm_config=None))

    assert given["env"] == {"TUICC_LAUNCH": given["log_path"].name}
    assert moves.entries[0]["log_path"] == given["log_path"]
    assert given["cwd"] == "/srv"


def test_handle_launcher_confirm_notes_which_windows_were_open(monkeypatch):
    # The hidden one too, or it would pass for the launched app's window
    # when it's brought up.
    state = WMState(
        regions=[Region(id="2", name="2", windows=[_open_window("1")]), Region(id="3", name="3", windows=[_open_window("2")])],
        parked=[_open_window("9")],
    )

    _, moves, _ = _confirm_launch(monkeypatch, state=state)

    assert moves.entries[0]["known_ids"] == {"1", "2", "9"}


def test_handle_launcher_confirm_runs_a_terminal_app_in_a_terminal(monkeypatch):
    htop = ("htop", "htop --tree", "htop")
    monkeypatch.setattr(main.launcher_mode, "_apps_details", {htop: main.launcher_mode.AppDetails("htop", in_terminal=True)})
    cfg = _launcher_cfg(launcher_terminal_command="gnome-terminal --")

    commands, moves, _ = _confirm_launch(monkeypatch, app=htop, cfg=cfg)

    assert commands == [["gnome-terminal", "--", "htop", "--tree"]]
    assert moves.entries[0]["name"] == "htop"


def test_handle_launcher_confirm_without_any_terminal_says_what_to_do(monkeypatch):
    htop = ("htop", "htop", "htop")
    monkeypatch.setattr(main.launcher_mode, "_apps_details", {htop: main.launcher_mode.AppDetails("htop", in_terminal=True)})
    monkeypatch.setattr(main, "terminal_argv", lambda configured: None)

    commands, moves, loop_state = _confirm_launch(monkeypatch, app=htop)

    assert commands == []
    assert moves.entries == []
    assert "terminal_command" in loop_state.resize_message
    assert loop_state.resize_message_urgent is True


# ---------- counting launches ----------

@pytest.fixture
def launches_path(tmp_path, monkeypatch):
    path = tmp_path / "launches.toml"
    monkeypatch.setattr(main.launch_counts, "LAUNCHES_PATH", path)
    return path


def test_a_launch_is_counted_and_moves_the_app_up_right_away(monkeypatch, launches_path):
    files, firefox = ("Files", "files", "files"), ("Firefox", "firefox", "firefox-default")
    monkeypatch.setattr(main.launcher_mode, "_apps_cache", [files, firefox])
    monkeypatch.setattr(main.launcher_mode, "_apps_details", {firefox: main.launcher_mode.AppDetails("firefox")})
    monkeypatch.setattr(main, "spawn_detached", lambda cmd, **k: _launched(4242))
    cfg, loop_state, launcher = _launcher_cfg(most_used_first=True), LoopState(focus_id="2"), LauncherState(typing_mode=True, search_query="firefox")

    main.handle_launcher(ord("\n"), loop_state, cfg, WMState(), launcher, _FakeProvider(), main.pending_moves.PendingMovesQueue(), SimpleNamespace(wm_config=None))

    assert main.launch_counts.load() == {"firefox": 1}
    launcher.search_query = "fi"
    assert main.launcher_mode.selected_app(launcher) == firefox


@pytest.mark.parametrize("started, most_used_first", [(False, True), (True, False)], ids=["it didn't start", "it's turned off"])
def test_a_launch_is_not_counted_if(monkeypatch, launches_path, started, most_used_first):
    monkeypatch.setattr(main.launcher_mode, "_apps_cache", [("kitty", "kitty", "kitty")])
    monkeypatch.setattr(main, "spawn_detached", lambda cmd, **k: _launched(4242) if started else None)

    main.handle_launcher(ord("\n"), LoopState(focus_id="2"), _launcher_cfg(most_used_first=most_used_first), WMState(), LauncherState(typing_mode=True, search_query="kitty"),
                         _FakeProvider(), main.pending_moves.PendingMovesQueue(), SimpleNamespace(wm_config=None))

    assert not launches_path.exists()


def test_a_launch_that_cannot_be_counted_is_one_all_the_same(monkeypatch, launches_path):
    launches_path.write_text("kitty = \n")

    commands, moves, loop_state = _confirm_launch(monkeypatch, cfg=_launcher_cfg(most_used_first=True))

    assert commands == ["kitty"]
    assert len(moves.entries) == 1
    assert loop_state.resize_message.startswith("Launch not counted: launches.toml: ")
    assert launches_path.read_text() == "kitty = \n"


@pytest.mark.parametrize("focus_id", ["2", None])
def test_placement_mode_is_the_first_existing_group(focus_id):
    provider = _FakeProvider(groups={"2": [{"label": "S1", "container_id": "10"}]})
    launcher = LauncherState()

    main._update_placement_mode(LoopState(focus_id=focus_id), launcher, WMState(focused_region_id="2"), provider)

    assert launcher.placement_mode == "S1"


def test_placement_mode_is_tiled_without_groups():
    provider = _FakeProvider()
    launcher = LauncherState(placement_mode="S1")

    main._update_placement_mode(LoopState(focus_id="2"), launcher, WMState(), provider)

    assert launcher.placement_mode == "tiled"


def test_handle_launcher_offers_the_new_target_s_own_groups(tmp_path, monkeypatch):
    monkeypatch.setattr(main.launcher_mode, "_apps_cache", [("kitty", "kitty", "kitty")])
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    provider = _FakeProvider(groups={"2": [{"label": "S1", "container_id": "10"}]})
    launcher = LauncherState(typing_mode=True, search_query="kitty")
    loop_state = LoopState(focus_id="1")

    main.handle_launcher(
        cfg.keybinds["launcher_next_workspace"], loop_state, cfg, WMState(), launcher, provider, main.pending_moves.PendingMovesQueue(), SimpleNamespace(wm_config=None),
    )

    assert loop_state.focus_id == "2"
    assert launcher.placement_mode == "S1"


def test_handle_launcher_routing_rule_brings_its_target_s_own_groups(tmp_path, monkeypatch):
    # Typing on makes firefox the selected result, and a rule in the WM's
    # config sends firefox to workspace 2.
    monkeypatch.setattr(main.launcher_mode, "_apps_cache", [("kitty", "kitty", "kitty"), ("firefox", "firefox", "firefox")])
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    provider = _FakeProvider(groups={"2": [{"label": "T1", "container_id": "11"}]})
    launcher = LauncherState(typing_mode=True, search_query="")
    loop_state = LoopState(focus_id="1")
    app = SimpleNamespace(wm_config=WmConfigInfo(routing_rules={"firefox": "2"}))

    main.handle_launcher(ord("f"), loop_state, cfg, WMState(), launcher, provider, main.pending_moves.PendingMovesQueue(), app)

    assert launcher.rule_target == "2"
    assert launcher.placement_mode == "T1"


class _Searches:
    """One search after another, typed with real keys. Workspace 1 is
    selected at first. A rule in the WM's config sends discord to 7, kitty
    and thunar have none."""

    KEYS = {"escape": 27, "backspace": 127, "pgup": curses.KEY_PPAGE, "pgdn": curses.KEY_NPAGE}

    def __init__(self, cfg):
        self.cfg, self.moves, self.provider = cfg, main.pending_moves.PendingMovesQueue(), _FakeProvider()
        self.loop_state, self.launcher = LoopState(focus_id="1"), LauncherState()
        self.app = SimpleNamespace(wm_config=WmConfigInfo(
            workspace_names=[str(n) for n in range(1, 10)], routing_rules={"discord": "7"},
        ))

    def press(self, *keys):
        for key in keys:
            self.key(self.KEYS[key] if key in self.KEYS else self.cfg.keybinds[key])

    def key(self, code):
        main.handle_launcher(code, self.loop_state, self.cfg, WMState(), self.launcher, self.provider, self.moves, self.app)

    def type(self, name):
        """Instead of what has been typed, or as a new search. Returns
        where name would be launched."""
        if not self.launcher.typing_mode:
            main.launcher_mode.enter_typing_mode(self.launcher, "sidebar:1", "sidebar")
            main._apply_launcher_routing_default(self.launcher, self.app)
            main._update_placement_mode(self.loop_state, self.launcher, WMState(), self.provider)
        self.press(*["backspace"] * len(self.launcher.search_query))
        for char in name:
            self.key(ord(char))
        return main._launch_target(self.loop_state, self.launcher, WMState())

    def end(self, how):
        if how == "summoned again":
            main.frame_update.reset_ui_state(
                self.loop_state, ResizeState(), SpawnPickerState(), HelpState(), self.launcher, _FakeAgent(), None)
        else:
            self.press(*["backspace"] * len(self.launcher.search_query) if how == "backspace" else [], how)
        assert not self.launcher.typing_mode


@pytest.fixture
def searches(tmp_path, monkeypatch):
    monkeypatch.setattr(main.launcher_mode, "_apps_cache", [(name, name, name) for name in ("discord", "kitty", "thunar")])
    monkeypatch.setattr(main, "spawn_detached", lambda *a, **k: _launched(4242))
    return _Searches(load_packaged_default_config(tmp_path, monkeypatch))


@pytest.mark.parametrize("how", ["confirm", "escape", "backspace", "summoned again"])
def test_rule_s_target_is_only_for_the_app_it_is_about(searches, how):
    assert searches.type("discord") == "7"
    searches.end(how)

    assert [entry["target_region"] for entry in searches.moves.entries] == (["7"] if how == "confirm" else [])
    assert main._launch_target(searches.loop_state, searches.launcher, WMState()) == "1"  # what the preview shows
    assert searches.type("kitty") == "1"


def test_target_from_before_the_search_is_back_as_soon_as_another_app_is_selected(searches):
    searches.type("discord")

    assert searches.type("kitty") == "1"


@pytest.mark.parametrize("name, picked", [("kitty", "2"), ("discord", "8")])  # one further than without the pick
@pytest.mark.parametrize("how", ["confirm", "escape"])
def test_picked_target_stays_for_the_next_launch(searches, name, picked, how):
    searches.type(name)
    searches.press("pgdn")
    searches.end(how)

    assert [entry["target_region"] for entry in searches.moves.entries] == ([picked] if how == "confirm" else [])
    assert searches.type("thunar") == picked


@pytest.mark.parametrize("typed_before, picked", [("kitty", "2"), ("no such app", "2"), ("", "8")])  # nothing typed: discord is the first
@pytest.mark.parametrize("name", ["kitty", "thunar", "discord"])
def test_picked_target_and_mode_hold_for_whatever_is_typed_after_them(searches, typed_before, picked, name):
    searches.type(typed_before)
    searches.press("pgdn", "tab")

    assert searches.type(name) == picked
    searches.press("confirm")

    assert [(entry["target_region"], entry["mode"]) for entry in searches.moves.entries] == [(picked, "stack_new")]


def test_picked_target_holds_while_moving_through_the_results(searches):
    searches.type("")
    searches.press("pgup", "right")

    assert main.launcher_mode.selected_app(searches.launcher)[0] == "kitty"
    assert main._launch_target(searches.loop_state, searches.launcher, WMState()) == "6"


def test_no_arrow_changes_where_the_launch_goes(searches):
    searches.type("")
    before = searches.type("kitty")
    for arrow in ("up", "down", "left", "right"):
        searches.press(arrow)
        assert main._launch_target(searches.loop_state, searches.launcher, WMState()) == before


@pytest.mark.parametrize("keys, shows_workspace", [
    ([], False),
    (["pgup"], True), (["pgdn"], True), (["tab"], False), (["previous"], False),
    (["pgdn", "up"], False), (["pgdn", "down"], False), (["pgdn", "left"], False), (["pgdn", "right"], False),
    (["pgdn", "tab"], True), (["pgdn", "previous"], True), (["pgdn", "up", "tab"], False),
    (["pgdn", "backspace"], False), (["pgdn", "k"], False),
    (["pgdn", "no such key"], True), (["no such key"], False),
])
def test_preview_shows_the_workspace_while_it_is_picked_and_else_the_apps(searches, keys, shows_workspace):
    searches.type("kitt")
    for key in keys:
        searches.key({"k": ord("k"), "no such key": 99999}[key]) if key in ("k", "no such key") else searches.press(key)
    assert searches.launcher.shows_workspace is shows_workspace

    searches.end("escape")
    searches.type("")
    assert searches.launcher.shows_workspace is False


def test_rule_counts_again_in_the_next_search(searches):
    searches.type("kitty")
    searches.press("pgdn", "confirm")

    assert searches.type("discord") == "7"


def _groups(labels):
    """What a provider says about {"1": "S1 T1"}, a stack and tabs on
    workspace 1."""
    return {region: [{"label": label, "container_id": label} for label in there.split()] for region, there in labels.items()}


@pytest.mark.parametrize("tabs, mode", [(1, "stack_new"), (2, "tab_new"), (3, "floating"), (4, "tiled")])
@pytest.mark.parametrize("moved_by, target", [("pgdn", "2"), ("a rule", "7")])
def test_picked_mode_holds_when_the_target_changes(searches, tabs, mode, moved_by, target):
    # Both have a stack, the default would be to join it.
    searches.provider = _FakeProvider(_groups({"2": "S1", "7": "S1"}))
    searches.type("kitty")
    searches.press(*["tab"] * tabs)

    if moved_by == "pgdn":
        searches.press("pgdn")
    else:
        searches.type("discord")
    searches.press("confirm")

    assert [(entry["target_region"], entry["mode"]) for entry in searches.moves.entries] == [(target, mode)]


def test_picked_group_is_only_for_its_own_workspace(searches):
    searches.provider = _FakeProvider(_groups({"1": "S1 T1", "3": "S1 T1"}))
    searches.type("kitty")
    searches.press("tab")
    assert searches.launcher.placement_mode == "T1"

    searches.press("pgdn")
    assert searches.launcher.placement_mode == "tiled"
    searches.press("pgdn")
    assert searches.launcher.placement_mode == "S1"  # the default there, not the T1 of workspace 1

    searches.press("pgup", "pgup")
    assert searches.launcher.placement_mode == "T1"


def test_picked_group_outlives_a_rule_that_was_only_passed_by(searches):
    # discord was only the first result for a moment.
    searches.provider = _FakeProvider(_groups({"1": "S1 T1", "7": "S1 T1"}))
    searches.type("kitty")
    searches.press("tab")

    searches.type("discord")
    assert searches.launcher.placement_mode == "S1"

    searches.type("kitty")
    assert searches.launcher.placement_mode == "T1"


def test_mode_doesn_t_change_by_itself_while_typing(searches):
    # The stack of the launch before appears once that window is there.
    searches.type("kitt")
    searches.provider = _FakeProvider(_groups({"1": "S1"}))

    searches.key(ord("y"))

    assert searches.launcher.placement_mode == "tiled"


def test_the_last_picked_mode_counts(searches):
    searches.provider = _FakeProvider(_groups({"1": "S1 T1", "2": "S1 T1"}))
    searches.type("kitty")
    searches.press("tab", "pgdn", "tab")  # T1 on workspace 1, then T1 on workspace 2
    assert searches.launcher.placement_mode == "T1"

    searches.press("pgup")
    assert searches.launcher.placement_mode == "S1"

    searches.press("previous", "pgdn")  # tabbed
    assert searches.launcher.placement_mode == "tab_new"


@pytest.mark.parametrize("how", ["confirm", "escape", "backspace", "summoned again"])
def test_picked_mode_is_only_for_this_search(searches, how):
    searches.provider = _FakeProvider(_groups({"1": "S1"}))
    searches.type("kitty")
    searches.press("previous")
    assert searches.launcher.placement_mode == "tab_new"
    searches.end(how)

    searches.type("kitty")

    assert searches.launcher.placement_mode == "S1"


# ==================== spawn picker / resize editing handoff ====================

def test_handle_spawn_picker_choosing_a_module_hands_off_to_box_editing(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    cfg.layout.boxes = [b for b in cfg.layout.boxes if b.name != "bars"]
    loop_state = LoopState()
    spawn_picker = SpawnPickerState()
    resize = ResizeState()
    main.do_spawn_picker(loop_state, cfg, spawn_picker)
    assert spawn_picker.choices[0] == "bars"  # the module this test removed above, offered back first

    # resize_mode.choose() picks by digit position ("1" == choices[0]),
    # not Enter — see its own docstring.
    still_claiming = main.handle_spawn_picker(ord("1"), loop_state, cfg, spawn_picker, resize, 192, 51)

    assert still_claiming is True
    assert loop_state.mode_stack[-1] == "resize_editing"
    assert any(b.name == "bars" for b in cfg.layout.boxes)


def test_handle_resize_editing_handoff_pops_and_calls_the_target(tmp_path, monkeypatch):
    import curses
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    loop_state = LoopState(active_module=cfg.layout.boxes[0].name)
    resize = ResizeState()
    box = cfg.layout.boxes[0]
    main.do_enter_box_editing(loop_state, resize, box)
    calls = []
    handoff_targets = {"save_layout": lambda: calls.append("save_layout")}

    # cfg.keybinds["save_layout"] (F3, packaged default) — a real
    # handoff, not just any unrecognized key — see resize_mode.py's own
    # _handoff() for what commits/triggers this.
    still_claiming = main.handle_resize_editing(
        cfg.keybinds["save_layout"], loop_state, resize, cfg, {}, {}, 200, 55, handoff_targets,
    )

    assert still_claiming is True  # "stack already correctly arranged, don't pop again"
    assert calls == ["save_layout"]
    assert loop_state.mode_stack == ["normal"]  # "resize_editing" popped before the handoff ran


def test_handle_resize_editing_ordinary_key_falls_through_to_the_editor(tmp_path, monkeypatch):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    loop_state = LoopState(active_module=cfg.layout.boxes[0].name, mode_stack=["normal", "resize_editing"])
    resize = ResizeState()
    box = cfg.layout.boxes[0]
    main.do_enter_box_editing(loop_state, resize, box)
    handoff_targets = {}

    # Escape at the editing level returns to browsing (per resize_mode's
    # own two-level session model) — still_claiming False here, so
    # main()'s own dispatch pops "resize_editing" off mode_stack right
    # after this call (browsing itself is never a mode_stack entry —
    # see CLAUDE/GUIDE.md's own ResizeState section).
    still_claiming = main.handle_resize_editing(
        27, loop_state, resize, cfg, {}, {}, 200, 55, handoff_targets,
    )

    assert still_claiming is False
    assert resize.editing is False
    assert resize.active is True


# ---------- errors nothing else catches ----------

def _an_error():
    try:
        raise RuntimeError("the bus is gone \udcff")
    except RuntimeError as e:
        return e


def test_the_crash_log_has_the_whole_traceback(tmp_path, monkeypatch):
    monkeypatch.setattr(main.pending_moves, "SPAWN_LOG_DIR", tmp_path / "logs")

    text = main.write_crash_log(_an_error()).read_text()

    assert "_an_error" in text
    assert "RuntimeError: the bus is gone" in text


def test_a_crash_log_that_cant_be_written_is_no_second_error(tmp_path, monkeypatch):
    (tmp_path / "logs").write_text("a file, not a folder")
    monkeypatch.setattr(main.pending_moves, "SPAWN_LOG_DIR", tmp_path / "logs")

    assert main.write_crash_log(_an_error()) is None


def test_a_background_thread_that_fails_is_a_message_not_a_traceback_on_the_screen(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main.pending_moves, "SPAWN_LOG_DIR", tmp_path)
    loop_state = LoopState(theme_pairs={})
    monkeypatch.setattr(
        main.threading, "excepthook", main.functools.partial(main.background_thread_failed, loop_state=loop_state)
    )

    def _fail():
        raise RuntimeError("the bus is gone")

    thread = main.threading.Thread(target=_fail)
    thread.start()
    thread.join()

    (log,) = tmp_path.glob("crash_*.log")
    assert loop_state.resize_message == f"Internal error: {log}"
    assert "the bus is gone" in log.read_text()
    assert capsys.readouterr() == ("", "")


def test_nobody_is_asked_to_press_a_key_without_a_terminal(monkeypatch, capsys):
    monkeypatch.setattr(main.sys, "stdin", SimpleNamespace(isatty=lambda: False))

    main.show_why_it_ended(_an_error(), None)

    assert capsys.readouterr().out == ""
