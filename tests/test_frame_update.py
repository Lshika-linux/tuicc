"""Tests for frame_update.py's reset_ui_state() and update_frame()
itself. update_frame() was assumed untestable without curses/live I/O
(see this module's own docstring) — on inspection the only real I/O
touchpoints are a handful of collaborator objects (stdscr, provider,
status_worker, the D-Bus agents, cava_reader) that are cheap to fake,
same pattern test_pending_moves.py's own _FakeProvider and
test_draw_smoke.py's FakeStdscr already established elsewhere in this
suite. Not exhaustive line coverage — one test per genuinely distinct
behavior (a focus transition, a stale-selection recovery, a pending
D-Bus request, ...), not every branch.
"""

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from i3ipc import Con

from tuicc.frame_update import reset_ui_state, update_frame
from tuicc.loop_state import LoopState
from tuicc.modules import connectivity as connectivity_mode
from tuicc.modules import winrestore as winrestore_mode
from tuicc.modules import sysmon as sysmon_mode
from tuicc.modules import launcher as launcher_mode
from tuicc.modules.launcher import LauncherState
from tuicc.resize_mode import ResizeState, SpawnPickerState, enter_edit_mode
from tuicc.help_mode import HelpState
from tuicc.model import WMState, Region, Window
from tuicc.actions import ActionContext
from tuicc.app_setup import AppContext
from tuicc.procmon import PidFeed
from tuicc.providers.sway import parse_tree
from tuicc import pending_moves, winrestore
from tuicc.pending_moves import PendingMovesQueue, queue_launcher_spawn, queue_restore_entry, FAST_POLL_SECONDS, MOVE_TIMEOUT_SECONDS
from tuicc.winrestore import TiledRestoreState
from tuicc.wm_config_parser import WmConfigInfo
from tuicc.connectivity.model import BluetoothDevice, WifiNetwork
from tuicc.media.model import Player

from _curses_stub import FakeStdscr
from _fresh_install_helpers import load_packaged_default_config, _AllDomainsExceptWeather

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeMailbox:
    """WifiAgent/BluezAgent's own .mailbox — see agent_mailbox.py's
    AgentMailbox for the real, thread-safe shape. Only the two methods
    update_frame() actually reads."""
    def __init__(self, pending=False, request=None):
        self._pending = pending
        self._request = request

    def has_pending(self):
        return self._pending

    def get_request(self):
        return self._request


class _FakeAgent:
    def __init__(self, mailbox=None, error=None):
        self.cancel_current_calls = 0
        self.mailbox = mailbox if mailbox is not None else _FakeMailbox()
        self._error = error
        self.refused = []  # what take_refused() is yet to return

    def cancel_current(self):
        self.cancel_current_calls += 1

    def take_refused(self):
        return self.refused.pop(0) if self.refused else None

    def get_error(self):
        return self._error


def _dirty_loop_state():
    return LoopState(
        mode_stack=["normal", "help", "help_colors"],
        selected_id="control:0",
        active_module="control",
    )


def _reset(loop_state, resize=None, spawn_picker=None, help_state=None, launcher=None, wifi_agent=None, bluez_agent=None):
    reset_ui_state(
        loop_state,
        resize if resize is not None else ResizeState(),
        spawn_picker if spawn_picker is not None else SpawnPickerState(),
        help_state if help_state is not None else HelpState(),
        launcher if launcher is not None else LauncherState(),
        wifi_agent if wifi_agent is not None else _FakeAgent(),
        bluez_agent,
    )


def test_reset_ui_state_clears_mode_stack():
    loop_state = _dirty_loop_state()
    _reset(loop_state)
    assert loop_state.mode_stack == ["normal"]


def test_reset_ui_state_clears_selection_and_forces_sidebar_active():
    # active_module="sidebar", not None or left as-is: frame_update.py's
    # own stale-selection recovery treats selected_id=None as deliberate
    # (skips recovery) whenever active_module has zero nav items — the
    # trap "launcher" (a permanently empty module) would fall into.
    loop_state = _dirty_loop_state()
    _reset(loop_state)
    assert loop_state.selected_id is None
    assert loop_state.active_module == "sidebar"


def test_reset_ui_state_ends_an_in_progress_resize_session():
    loop_state = _dirty_loop_state()
    resize = ResizeState()
    enter_edit_mode(resize)
    assert resize.active is True

    _reset(loop_state, resize=resize)

    assert resize.active is False


def test_reset_ui_state_closes_an_open_spawn_picker():
    loop_state = _dirty_loop_state()
    spawn_picker = SpawnPickerState(active=True, choices=["control", "media"])

    _reset(loop_state, spawn_picker=spawn_picker)

    assert spawn_picker.active is False
    assert spawn_picker.choices == []


def test_reset_ui_state_closes_the_help_panel():
    loop_state = _dirty_loop_state()
    help_state = HelpState(active=True, page="colors")

    _reset(loop_state, help_state=help_state)

    assert help_state.active is False


def test_reset_ui_state_cancels_a_connectivity_passphrase_entry():
    connectivity_mode.start_passphrase_entry("some-network")
    assert connectivity_mode.is_entering_passphrase() is True

    _reset(_dirty_loop_state())

    assert connectivity_mode.is_entering_passphrase() is False


def test_reset_ui_state_stops_connectivity_browsing():
    connectivity_mode.start_browsing("wifi")
    assert connectivity_mode.is_browsing() is True

    _reset(_dirty_loop_state())

    assert connectivity_mode.is_browsing() is False


def test_reset_ui_state_cancels_an_in_progress_session_rename():
    winrestore_mode.start_naming(1, "old name")
    assert winrestore_mode.is_naming() is True

    _reset(_dirty_loop_state())

    assert winrestore_mode.is_naming() is False


def test_reset_ui_state_cancels_an_in_progress_nice_edit():
    sysmon_mode.start_nice_edit("42", pid=1234, current=0)
    assert sysmon_mode.is_editing_nice() is True

    _reset(_dirty_loop_state())

    assert sysmon_mode.is_editing_nice() is False


# ---------- wifi_agent/bluez_agent.cancel_current() ----------
# Found live: cancel_passphrase_entry()/cancel_pairing_confirm() alone
# only clear connectivity.py's own UI-side display state. The D-Bus
# agent's mailbox stays pending (nobody ever actually replied to iwd/
# bluez's own request), so update_frame()'s own per-frame mailbox
# check pushes connectivity_passphrase/pairing right back onto
# mode_stack the very next frame, undoing the reset entirely.

def test_reset_ui_state_cancels_the_pending_wifi_agent_request():
    wifi_agent = _FakeAgent()
    _reset(_dirty_loop_state(), wifi_agent=wifi_agent)
    assert wifi_agent.cancel_current_calls == 1


def test_reset_ui_state_cancels_the_pending_bluez_agent_request():
    bluez_agent = _FakeAgent()
    _reset(_dirty_loop_state(), bluez_agent=bluez_agent)
    assert bluez_agent.cancel_current_calls == 1


def test_reset_ui_state_tolerates_no_bluez_agent():
    # bluez_agent is None on a setup with no bluetooth adapter at all
    # (see app_setup.py) — must not crash.
    _reset(_dirty_loop_state(), bluez_agent=None)


def test_reset_ui_state_is_a_safe_no_op_when_nothing_was_in_progress():
    # Every function reset_ui_state() calls is safe to call
    # unconditionally — this just confirms the whole thing doesn't
    # raise when there's genuinely nothing to cancel.
    loop_state = LoopState()
    _reset(loop_state)
    assert loop_state.mode_stack == ["normal"]


# ==================== update_frame() ====================
# Real function, fake collaborators — see this file's own docstring.

class _FakeProvider:
    def __init__(self, state=None, self_focused_value=False):
        self.state = state if state is not None else WMState()
        self.self_focused_value = self_focused_value
        self.moved = []
        self.floated = []
        self.focus_self_calls = 0
        self.no_focus_next_window_calls = []
        self.resolved_pids = {}
        self.layout_calls = []
        self.layout_results = {}
        self.groups_by_region = {}
        self.list_container_groups_calls = []

    def get_state(self):
        return self.state

    def list_container_groups(self, region_id):
        self.list_container_groups_calls.append(region_id)
        return self.groups_by_region.get(region_id, [])

    def self_focused(self):
        return self.self_focused_value

    def resolve_pid(self, window_id):
        return self.resolved_pids.get(window_id)

    # ---- pending_moves.process()/promote_restore_queue()'s own needs ----
    def move_window_to_region(self, window_id, region_id):
        self.moved.append((window_id, region_id))

    def place_tiled(self, window_id, region_id, new_group=None):
        self.moved.append((window_id, region_id))
        return None

    def set_floating_geometry(self, window_id, region_id, rect):
        self.floated.append((window_id, region_id, rect))

    def focus_self(self, fullscreen=False, next_window=None):
        self.focus_self_calls += 1

    def focus_in_passing(self, window_id, fullscreen=False):
        pass

    def no_focus_next_window(self, pid):
        self.no_focus_next_window_calls.append(pid)

    # ---- winrestore.advance_tree_build()'s own needs ----
    def set_container_layout(self, window_id, layout):
        self.layout_calls.append((window_id, layout))
        key = (window_id, layout)
        if key in self.layout_results:
            return self.layout_results[key]
        return f"wrapper_of_{window_id}"


class _FakeStatusWorker:
    """A mutable sibling of _fresh_install_helpers.FreshInstallStatus —
    that one is a fixed "fresh install" shape; update_frame()'s own
    tests need per-scenario control over what's pending/erroring."""
    def __init__(self, snapshots=None, errors=None, pending=None, action_errors=None):
        self._snapshots = dict(snapshots or {})
        self._errors = errors or {}
        self._pending = pending or set()  # {(domain, key), ...}
        self._action_errors = action_errors or {}
        self.failures = []
        self.paused = False

    def set(self, name, value):
        self._snapshots[name] = value

    def get(self, name):
        return self._snapshots.get(name)

    def get_error(self, name):
        return self._errors.get(name)

    def is_pending(self, name, key):
        return (name, key) in self._pending

    def get_action_error(self, name):
        return self._action_errors.get(name)

    def get_action_error_for(self, name, key):
        return self._action_errors.get((name, key))

    def has_pending(self):
        return bool(self._pending)

    def pause(self):
        self.paused = True

    def resume(self):
        was_paused, self.paused = self.paused, False
        return was_paused

    def take_failures(self):
        failures, self.failures = self.failures, []
        return failures

    def domain_names(self):
        # Everything except "weather" — same "registered by default,
        # opt-in only" shape _fresh_install_helpers.FreshInstallStatus
        # already uses; the packaged default config ships weather
        # commented out, so rwb.py's own domain_names() check must see
        # it as genuinely absent, not just unpolled.
        return _AllDomainsExceptWeather()


class _FakeCavaReader:
    def __init__(self):
        self.running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def is_running(self):
        return self.running

    def get_error(self):
        return None

    def get_frame(self):
        return None


def _app(tmp_path, monkeypatch, provider=None, status=None, wifi_agent=None, bluez_agent=None, action_ctx=None, wm_config=None):
    cfg = load_packaged_default_config(tmp_path, monkeypatch)
    theme_pairs = {
        "accent": 1, "text": 2, "urgent": 3, "border": 4,
        "border_selected": 5, "selected": 6, "warning": 7, "background": 0,
    }
    provider = provider if provider is not None else _FakeProvider()
    status = status if status is not None else _FakeStatusWorker()
    wifi_agent = wifi_agent if wifi_agent is not None else _FakeAgent()
    action_ctx = action_ctx if action_ctx is not None else ActionContext(provider=provider, status=status)
    return AppContext(
        cfg=cfg,
        theme_pairs=theme_pairs,
        control_colors={},
        provider=provider,
        wifi_agent=wifi_agent,
        bluez_agent=bluez_agent,
        pid_feed=PidFeed(),
        status_worker=status,
        cava_reader=_FakeCavaReader(),
        action_ctx=action_ctx,
        wm_config=wm_config,
    )


def _frame(app, loop_state, moves=None, resize=None, spawn_picker=None, help_state=None, launcher=None, tiled_restore=None, stdscr=None):
    return update_frame(
        stdscr if stdscr is not None else FakeStdscr(), app, loop_state,
        resize if resize is not None else ResizeState(),
        spawn_picker if spawn_picker is not None else SpawnPickerState(),
        help_state if help_state is not None else HelpState(),
        launcher if launcher is not None else LauncherState(),
        moves if moves is not None else PendingMovesQueue(),
        tiled_restore if tiled_restore is not None else TiledRestoreState(),
    )


def _sway_fixture_state():
    with open(FIXTURES / "sway_basic.json") as f:
        return parse_tree(Con(json.load(f), None, None))


def test_update_frame_baseline_builds_a_frame_result(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    loop_state = LoopState()

    frame = _frame(app, loop_state)

    assert isinstance(frame.ordered, list)
    assert frame.ctx.state is app.provider.state
    assert frame.term_width > 0 and frame.term_height > 0


def test_focused_region_transition_resets_and_updates_tracking(tmp_path, monkeypatch):
    state = WMState(regions=[Region(id="2", name="2", windows=[], focused=True)], focused_region_id="2")
    provider = _FakeProvider(state=state)
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(selected_id="control:0", last_focused_region_id="1")

    _frame(app, loop_state)

    assert loop_state.origin_region_id == "1"
    assert loop_state.last_focused_region_id == "2"


def test_tuicc_coming_to_another_workspace_selects_that_workspace(tmp_path, monkeypatch):
    state = WMState(regions=[Region(id="2", name="2", windows=[], focused=True)], focused_region_id="2")
    app = _app(tmp_path, monkeypatch, provider=_FakeProvider(state=state, self_focused_value=True))
    loop_state = LoopState(selected_id="sidebar:1", active_module="sidebar", focus_id="1", last_focused_region_id="1", self_was_focused=True)

    _frame(app, loop_state)

    assert loop_state.focus_id == "2"


def test_taking_the_focus_back_does_not_touch_the_selection(tmp_path, monkeypatch):
    # A launched window took the focus and with it the focused workspace.
    # tuicc has just taken both back.
    state = WMState(regions=[Region(id="2", name="2", windows=[], focused=True)], focused_region_id="2")
    app = _app(tmp_path, monkeypatch, provider=_FakeProvider(state=state, self_focused_value=True))
    loop_state = LoopState(selected_id="sidebar:5", active_module="sidebar", focus_id="5", last_focused_region_id="1", expect_focus_reclaim=True)

    _frame(app, loop_state)

    assert loop_state.focus_id == "5"
    assert loop_state.last_focused_region_id == "2"  # still tracked


def test_focus_moving_on_elsewhere_does_not_touch_the_selection(tmp_path, monkeypatch):
    # Nothing to sync with yet: when tuicc gets the focus back, it does.
    state = WMState(regions=[Region(id="2", name="2", windows=[], focused=True)], focused_region_id="2")
    app = _app(tmp_path, monkeypatch, provider=_FakeProvider(state=state, self_focused_value=False))
    loop_state = LoopState(selected_id="sidebar:5", active_module="sidebar", focus_id="5", last_focused_region_id="1")

    _frame(app, loop_state)

    assert loop_state.focus_id == "5"


def test_expected_focus_change_that_never_shows_up_is_forgotten(tmp_path, monkeypatch):
    # It would otherwise swallow the next real one: tuicc summoned on
    # another workspace much later, with the old one still selected.
    state = WMState(regions=[Region(id="1", name="1", windows=[], focused=True)], focused_region_id="1")
    provider = _FakeProvider(state=state, self_focused_value=True)
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(selected_id="sidebar:1", active_module="sidebar", focus_id="1", last_focused_region_id="1", self_was_focused=True,
                           expect_focus_reclaim=True)
    _frame(app, loop_state)

    provider.state = WMState(regions=[Region(id="2", name="2", windows=[], focused=True)], focused_region_id="2")
    _frame(app, loop_state)

    assert loop_state.focus_id == "2"


def test_self_focused_transition_triggers_reset_ui_state(tmp_path, monkeypatch):
    provider = _FakeProvider(self_focused_value=True)
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(mode_stack=["normal", "help"], self_was_focused=False)

    _frame(app, loop_state)

    assert loop_state.mode_stack == ["normal"]
    assert loop_state.self_was_focused is True


def test_self_focused_staying_true_does_not_retrigger_reset(tmp_path, monkeypatch):
    provider = _FakeProvider(self_focused_value=True)
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(mode_stack=["normal", "help"], self_was_focused=True)

    _frame(app, loop_state)

    assert loop_state.mode_stack == ["normal", "help"]  # untouched — reset_ui_state was not called


def _running(pid):
    """What spawn_detached() returns for a process that doesn't exit."""
    return SimpleNamespace(pid=pid, poll=lambda: None, returncode=None)


def _launched(target="2", app_id="kitty", name=None, seconds_ago=0.0):
    """One launch in the queue, "started" as this very test process: a
    pid that is sure to exist and to keep running."""
    moves = PendingMovesQueue()
    queue_launcher_spawn(moves, target, set(), _running(os.getpid()), app_id, time.monotonic() - seconds_ago, name=name)
    return moves


def _launched_window(focused=False):
    return Window(id="7", app_id="kitty", title="", focused=focused, rect=(0, 0, 1, 1), pid=os.getpid())


def test_typing_goes_on_when_a_launched_window_steals_the_focus(tmp_path, monkeypatch):
    # The next app is being typed while the first one's window opens.
    # Frame 1: it has the focus, tuicc takes it back. Frame 2: tuicc has
    # it again, which must not count as being summoned.
    region = Region(id="1", name="1", windows=[_launched_window(focused=True)], focused=True)
    provider = _FakeProvider(state=WMState(regions=[region], focused_region_id="1"), self_focused_value=False)
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(mode_stack=["normal", "launcher"], active_module="launcher", focus_id="3",
                           last_focused_region_id="1", self_was_focused=True)
    launcher = LauncherState(typing_mode=True, search_query="fire")
    moves = _launched()

    _frame(app, loop_state, moves=moves, launcher=launcher)
    assert provider.focus_self_calls == 1
    region.windows[0].focused = False
    provider.self_focused_value = True
    _frame(app, loop_state, moves=moves, launcher=launcher)

    assert loop_state.mode_stack == ["normal", "launcher"]
    assert launcher.search_query == "fire"
    assert loop_state.focus_id == "3"


def _two_workspaces(*windows):
    """The windows and the focus on 1."""
    return WMState(
        regions=[Region(id="1", name="1", windows=list(windows), focused=True), Region(id="2", name="2", windows=[])],
        focused_region_id="1",
    )


def test_launched_window_does_not_take_the_next_launch_along(tmp_path, monkeypatch):
    # Where it went can be the choice of a rule in the WM's config.
    provider = _FakeProvider(state=_two_workspaces(_launched_window()), self_focused_value=True)
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(selected_id="sidebar:1", active_module="sidebar", focus_id="1", last_focused_region_id="1", self_was_focused=True)

    _frame(app, loop_state, moves=_launched(target="2"))

    assert provider.moved == [("7", "2")]
    assert loop_state.focus_id == "1"


@pytest.mark.parametrize("selected, followed_to", [("1", "2"), ("3", "3")])
def test_preview_follows_a_restored_window_unless_something_else_is_selected(tmp_path, monkeypatch, selected, followed_to):
    provider = _FakeProvider(state=_two_workspaces(_launched_window()), self_focused_value=True)
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(selected_id=f"sidebar:{selected}", active_module="sidebar", focus_id=selected, last_focused_region_id="1",
                           self_was_focused=True)
    moves = PendingMovesQueue()
    queue_restore_entry(moves, {"target_region": "2", "app_id": "kitty"}, set(), None, time.monotonic())

    _frame(app, loop_state, moves=moves)

    assert provider.moved == [("7", "2")]
    assert loop_state.focus_id == followed_to


@pytest.mark.parametrize("selected_id", ["sidebar:1", "window:closed"])
def test_target_of_a_rule_is_shown_while_typing_and_not_selected(tmp_path, monkeypatch, selected_id):
    provider = _FakeProvider(state=_two_workspaces(), self_focused_value=True)
    provider.groups_by_region = {"2": [{"label": "S1", "container_id": "10"}]}
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(mode_stack=["normal", "launcher"], active_module="launcher", selected_id=selected_id, focus_id="1",
                           last_focused_region_id="1", self_was_focused=True)

    frame = _frame(app, loop_state, launcher=LauncherState(typing_mode=True, search_query="discord", rule_target="2"))

    assert frame.ctx.focus_id == "2"
    assert "S1" in frame.ctx.launcher_placement_options
    assert loop_state.focus_id == "1"


def test_the_workspace_with_the_focus_is_selected_when_what_was_selected_goes_away(tmp_path, monkeypatch):
    # A window that has been closed, for example.
    app = _app(tmp_path, monkeypatch, provider=_FakeProvider(state=_two_workspaces(), self_focused_value=True))
    loop_state = LoopState(active_module="preview", selected_id="window:closed", focus_id="2", last_focused_region_id="1", self_was_focused=True)

    ctx = _frame(app, loop_state).ctx

    assert (loop_state.selected_id, loop_state.active_module, loop_state.focus_id) == ("sidebar:1", "sidebar", "1")
    assert (ctx.selected_id, ctx.active_module, ctx.focus_id) == ("sidebar:1", "sidebar", "1")


def test_target_stays_when_what_was_selected_before_typing_goes_away(tmp_path, monkeypatch):
    # The row of a WiFi network that is out of range now, for example.
    provider = _FakeProvider(state=_two_workspaces(), self_focused_value=True)
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(mode_stack=["normal", "launcher"], active_module="launcher", selected_id="connectivity:gone", focus_id="2",
                           last_focused_region_id="1", self_was_focused=True)

    frame = _frame(app, loop_state, launcher=LauncherState(typing_mode=True, search_query="kitty"))

    assert frame.ctx.focus_id == loop_state.focus_id == "2"
    assert frame.ctx.active_module == loop_state.active_module == "launcher"


def test_window_that_opens_in_the_middle_of_a_frame_does_not_keep_the_focus(tmp_path, monkeypatch):
    # A frame asks the WM twice, for its windows and for who has the
    # focus. This one opens and takes it right after the first question.
    windows = []

    class Provider(_FakeProvider):
        def _and_then_it_opens(self, answer):
            if not windows:
                windows.append(_launched_window(focused=True))
                self.self_focused_value = False
            return answer

        def self_focused(self):
            return self._and_then_it_opens(self.self_focused_value)

        def get_state(self):
            region = Region(id="1", name="1", windows=list(windows), focused=True)
            return self._and_then_it_opens(WMState(regions=[region], focused_region_id="1"))

    provider = Provider(self_focused_value=True)
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state, moves = LoopState(last_focused_region_id="1", self_was_focused=True), _launched()

    _frame(app, loop_state, moves=moves)
    _frame(app, loop_state, moves=moves)

    assert provider.moved == [("7", "2")]
    assert provider.focus_self_calls == 1


def test_hidden_tuicc_stays_hidden_when_a_launched_window_opens(tmp_path, monkeypatch):
    # Focusing a window in the scratchpad brings it back.
    region = Region(id="1", name="1", windows=[_launched_window()], focused=True)
    provider = _FakeProvider(state=WMState(regions=[region], focused_region_id="1"), self_focused_value=False)
    app = _app(tmp_path, monkeypatch, provider=provider)

    _frame(app, LoopState(self_was_focused=False, last_focused_region_id="1"), moves=_launched())

    assert provider.moved == [("7", "2")]
    assert provider.focus_self_calls == 0


def test_provider_that_cannot_tell_who_has_the_focus_goes_by_dismissed(tmp_path, monkeypatch):
    for dismissed, expected in ((False, 1), (True, 0)):
        region = Region(id="1", name="1", windows=[_launched_window()], focused=True)
        provider = _FakeProvider(state=WMState(regions=[region], focused_region_id="1"), self_focused_value=None)
        app = _app(tmp_path, monkeypatch, provider=provider)

        _frame(app, LoopState(dismissed=dismissed, last_focused_region_id="1"), moves=_launched())

        assert provider.focus_self_calls == expected


def test_only_a_recent_launch_makes_the_loop_poll_fast(tmp_path, monkeypatch):
    # A scan started by some other test makes it poll fast for a while too.
    monkeypatch.setattr(connectivity_mode, "is_scan_blink_guaranteed", lambda section: False)
    app = _app(tmp_path, monkeypatch)
    recent, slow = FakeStdscr(), FakeStdscr()

    _frame(app, LoopState(), moves=_launched(), stdscr=recent)
    _frame(app, LoopState(), moves=_launched(seconds_ago=FAST_POLL_SECONDS + 1), stdscr=slow)

    assert recent.timeout_calls == [50]
    assert slow.timeout_calls[0] > 50


def test_an_action_that_failed_in_the_background_is_said_out_loud(tmp_path, monkeypatch):
    status = _FakeStatusWorker()
    app = _app(tmp_path, monkeypatch, status=status)
    loop_state = LoopState()

    _frame(app, loop_state)
    assert loop_state.resize_message is None

    status.failures = ["Bluetooth scan failed: Bluetooth is off"]
    _frame(app, loop_state)

    assert loop_state.resize_message == "Bluetooth scan failed: Bluetooth is off"
    assert loop_state.resize_message_urgent is True


HEADPHONES_REFUSED = "Headphones can't connect by itself, it isn't trusted: [T] in the Bluetooth list"


def _app_that_refused(tmp_path, monkeypatch, *names, trusted=False):
    agent = _FakeAgent()
    agent.refused = [(name, name) for name in names]
    devices = [BluetoothDevice(id=name, name=name, connected=False, trusted=trusted) for name in names]
    app = _app(tmp_path, monkeypatch, provider=_FakeProvider(self_focused_value=True),
               status=_FakeStatusWorker({"bluetooth": devices}), bluez_agent=agent)
    return app, agent


def test_a_refused_bluetooth_device_is_reported(tmp_path, monkeypatch):
    app, _agent = _app_that_refused(tmp_path, monkeypatch, "Headphones", "Speaker")
    loop_state = LoopState(self_was_focused=True)

    _frame(app, loop_state)
    assert loop_state.resize_message == HEADPHONES_REFUSED
    assert loop_state.resize_message_urgent is True

    _frame(app, loop_state)
    assert loop_state.resize_message == HEADPHONES_REFUSED  # the other one waits for its turn

    loop_state.resize_message = None
    _frame(app, loop_state)
    assert loop_state.resize_message.startswith("Speaker can't connect by itself")


@pytest.mark.parametrize("nobody_would_see_it", [
    lambda app, loop_state, modes: setattr(app.provider, "self_focused_value", False),
    lambda app, loop_state, modes: setattr(loop_state, "resize_message", "Saved preset 1"),
    lambda app, loop_state, modes: setattr(modes["resize"], "active", True),
    lambda app, loop_state, modes: setattr(modes["spawn_picker"], "active", True),
    lambda app, loop_state, modes: setattr(modes["help_state"], "active", True),
], ids=["hidden", "another message", "resizing", "spawn picker", "help"])
def test_a_refused_bluetooth_device_is_reported_only_when_it_can_be_seen(tmp_path, monkeypatch, nobody_would_see_it):
    app, agent = _app_that_refused(tmp_path, monkeypatch, "Headphones")
    loop_state = LoopState(self_was_focused=True)
    modes = {"resize": ResizeState(), "spawn_picker": SpawnPickerState(), "help_state": HelpState()}
    nobody_would_see_it(app, loop_state, modes)

    _frame(app, loop_state, **modes)

    assert loop_state.resize_message != HEADPHONES_REFUSED
    assert agent.refused == [("Headphones", "Headphones")]  # still to be told


def test_a_device_trusted_since_it_was_refused_is_not_reported(tmp_path, monkeypatch):
    app, agent = _app_that_refused(tmp_path, monkeypatch, "Headphones", trusted=True)
    loop_state = LoopState(self_was_focused=True)

    _frame(app, loop_state)

    assert loop_state.resize_message is None
    assert agent.refused == []


def test_timed_out_pending_move_sets_a_failure_toast(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    loop_state = LoopState()
    moves = PendingMovesQueue()
    queue_restore_entry(moves, {"target_region": "2", "app_id": "obsidian"}, set(), None, time.monotonic() - MOVE_TIMEOUT_SECONDS - 1)

    _frame(app, loop_state, moves=moves)

    assert loop_state.resize_message == "obsidian never opened a window (timed out)"
    assert loop_state.resize_message_urgent is True
    assert moves.entries == []


@pytest.mark.parametrize("region, show_number, shown", [
    ("3:III", True, "on 3:III"),
    ("3:III", False, "on III"),  # the way the sidebar names it
    (None, True, "but hidden"),
])
def test_app_that_was_open_already_is_pointed_to(tmp_path, monkeypatch, region, show_number, shown):
    monkeypatch.setattr(pending_moves, "process", lambda *a, **k: pending_moves.PendingMovesResult(already_open=[("Spotify", region)]))
    app = _app(tmp_path, monkeypatch)
    app.cfg.show_workspace_number = show_number
    loop_state = LoopState()

    _frame(app, loop_state, moves=_launched())

    assert loop_state.resize_message == f"Spotify is already open {shown}"
    assert loop_state.resize_message_urgent is False


def test_restore_queue_spawn_failure_sets_a_failure_toast(tmp_path, monkeypatch):
    # resolve_launch_argv() mocked directly (not via a real desktop_apps
    # match) — isolates this test to the "spawn_detached() itself
    # failed" path, independent of whatever .desktop files happen to
    # exist on the machine running the suite.
    monkeypatch.setattr(pending_moves, "resolve_launch_argv", lambda app_id, desktop_apps: ["obsidian"])
    monkeypatch.setattr(pending_moves, "spawn_detached", lambda *a, **k: None)
    provider = _FakeProvider()
    action_ctx = ActionContext(
        provider=provider, status=_FakeStatusWorker(),
        restore_queue=[{"target_region": "2", "app_id": "obsidian", "floating": False}],
    )
    app = _app(tmp_path, monkeypatch, provider=provider, action_ctx=action_ctx)
    loop_state = LoopState()

    _frame(app, loop_state)

    assert loop_state.resize_message is not None
    assert action_ctx.restore_queue == []


def test_pending_layout_regions_drains_into_restore_queue_and_spawns(tmp_path, monkeypatch):
    # See ActionContext.pending_layout_regions' own docstring — one
    # frame after a "load" queues region-shaped entries there,
    # update_frame() absorbs them into tiled_restore's own queue and
    # runs one step of winrestore.advance_tiled_restore() — a
    # tree-less region (only tiled_flat here) skips straight to its
    # "flat" phase in that one step, so the flattened entry reaches
    # restore_queue and (same frame — pending_moves.promote_restore_queue()
    # runs unconditionally right after) gets spawned too. No "tiled"
    # tree here — no TreeBuildState/set_container_layout() calls
    # needed, see test_pending_layout_regions_tiled_region_waits_before_
    # advancing below for the sequential-with-a-tree case.
    monkeypatch.setattr(pending_moves, "resolve_launch_argv", lambda app_id, desktop_apps: ["kitty"])
    monkeypatch.setattr(pending_moves, "spawn_detached", lambda *a, **k: _running(4242))
    provider = _FakeProvider()
    action_ctx = ActionContext(
        provider=provider, status=_FakeStatusWorker(),
        pending_layout_regions=[{"target_region": "2", "tiled_flat": [{"app_id": "kitty"}]}],
    )
    app = _app(tmp_path, monkeypatch, provider=provider, action_ctx=action_ctx)
    loop_state = LoopState()
    moves = PendingMovesQueue()

    _frame(app, loop_state, moves=moves)

    assert action_ctx.pending_layout_regions == []
    assert action_ctx.restore_queue == []  # already popped and spawned this same frame
    assert len(moves.entries) == 1
    assert moves.entries[0]["target_region"] == "2"
    assert moves.entries[0]["placed_by_wm"] is False


def test_pending_layout_regions_tiled_region_waits_before_advancing(tmp_path, monkeypatch):
    # See CLAUDE/NOTES/design-decisions.md#append-layout-doesnt-exist-on-sway
    # — two regions must never both be "in flight" at once, so a second
    # queued region must not start on the same frame the first region's
    # tiled leaf is still unmatched. resolve_launch_argv/spawn_detached
    # mocked so the tiled leaf actually spawns (a real pid, kept
    # unmatched by not advancing current_windows past known_ids — see
    # WMState() below).
    monkeypatch.setattr(pending_moves, "resolve_launch_argv", lambda app_id, desktop_apps: ["kitty"])
    monkeypatch.setattr(pending_moves, "spawn_detached", lambda *a, **k: _running(4242))
    provider = _FakeProvider()
    tree = {"type": "window", "app_id": "kitty"}  # trivial (single-window) — flat "tiled" phase, no TreeBuildState
    action_ctx = ActionContext(
        provider=provider, status=_FakeStatusWorker(),
        pending_layout_regions=[
            {"target_region": "1", "tiled": tree},
            {"target_region": "2", "tiled_flat": [{"app_id": "firefox"}]},
        ],
    )
    app = _app(tmp_path, monkeypatch, provider=provider, action_ctx=action_ctx)
    loop_state = LoopState()
    moves = PendingMovesQueue()
    tiled_restore = TiledRestoreState()

    _frame(app, loop_state, moves=moves, tiled_restore=tiled_restore)

    # Region "1"'s own tiled leaf spawned and is still unmatched (no
    # real window for it in app.provider.state) — region "2" must not
    # have started yet, still sitting in tiled_restore's own queue.
    assert tiled_restore.active_region_id == "1"
    assert tiled_restore.active_phase == "tiled"
    assert len(tiled_restore.queued_regions) == 1
    assert tiled_restore.queued_regions[0]["target_region"] == "2"
    assert moves.entries[0]["pid"] is None  # app_id-tier matching, not pid-tier — see queue_restore_entry()


def test_pending_layout_regions_tree_build_resolves_against_wm_config(tmp_path, monkeypatch):
    # Found live: a custom-named workspace ("2:II") that doesn't
    # live-exist yet got created bare as literally "2" instead —
    # app.wm_config's own workspace_names must reach the TreeBuildState
    # a real split tree gets, the same way it already reaches
    # pending_moves.process()'s own move_window_to_region() calls. See
    # CLAUDE/NOTES/design-decisions.md#append-layout-doesnt-exist-on-sway.
    provider = _FakeProvider()
    tree = {
        "type": "split", "layout": "tabbed",
        "children": [{"type": "window", "app_id": "firefox"}, {"type": "window", "app_id": "kitty"}],
    }
    action_ctx = ActionContext(
        provider=provider, status=_FakeStatusWorker(),
        pending_layout_regions=[{"target_region": "2", "tiled": tree}],
    )
    wm_config = WmConfigInfo(workspace_names=["1:I", "2:II"])
    app = _app(tmp_path, monkeypatch, provider=provider, action_ctx=action_ctx, wm_config=wm_config)
    loop_state = LoopState()
    tiled_restore = TiledRestoreState()

    _frame(app, loop_state, tiled_restore=tiled_restore)

    assert tiled_restore.active_phase == "tree"
    assert tiled_restore.tree_build.target_region == "2:II"


def test_stale_selection_recovers_to_the_focused_region(tmp_path, monkeypatch):
    state = _sway_fixture_state()
    provider = _FakeProvider(state=state)
    app = _app(tmp_path, monkeypatch, provider=provider)
    # active_module="sidebar" (a module with real items this frame) —
    # not None/empty, or the intentionally_unselected guard would treat
    # this exactly like a deliberate Left/Right jump onto an empty
    # module and skip recovery entirely (see that guard's own comment).
    loop_state = LoopState(selected_id="sidebar:99", active_module="sidebar")  # not a real item this frame

    _frame(app, loop_state)

    assert loop_state.selected_id == f"sidebar:{state.focused_region_id}"


def test_intentionally_unselected_stays_unselected(tmp_path, monkeypatch):
    # "launcher" permanently has zero nav_items — selected_id=None here
    # is deliberate (a Left/Right jump onto an empty module), not stale.
    app = _app(tmp_path, monkeypatch)
    loop_state = LoopState(selected_id=None, active_module="launcher")

    _frame(app, loop_state)

    assert loop_state.selected_id is None


def test_wifi_mailbox_pending_pushes_the_passphrase_claim(tmp_path, monkeypatch):
    mailbox = _FakeMailbox(pending=True, request=SimpleNamespace(ssid="MyWifi"))
    wifi_agent = _FakeAgent(mailbox=mailbox)
    app = _app(tmp_path, monkeypatch, wifi_agent=wifi_agent)
    loop_state = LoopState()

    try:
        _frame(app, loop_state)

        assert loop_state.mode_stack[-1] == "connectivity_passphrase"
        assert connectivity_mode.is_entering_passphrase() is True
    finally:
        connectivity_mode.cancel_passphrase_entry()


@pytest.mark.parametrize("without_preview, question_box", [(False, "preview"), (True, "connectivity")])
def test_a_question_is_shown_in_the_preview_if_there_is_one(tmp_path, monkeypatch, without_preview, question_box):
    mailbox = _FakeMailbox(pending=True, request=SimpleNamespace(ssid="MyWifi"))
    app = _app(tmp_path, monkeypatch, wifi_agent=_FakeAgent(mailbox=mailbox))
    if without_preview:
        app.cfg.layout.boxes = [box for box in app.cfg.layout.boxes if box.name != "preview"]
    loop_state = LoopState()

    try:
        ctx = _frame(app, loop_state).ctx
        assert ctx.question_box == question_box
        assert (getattr(ctx.selected_item, "id", None) == "connectivity:question") == (question_box == "preview")
    finally:
        connectivity_mode.cancel_passphrase_entry()
    mailbox._pending = False
    loop_state.mode_stack = ["normal"]
    assert _frame(app, loop_state).ctx.question_box is None


def test_connectivity_browsing_selection_follows_the_list_emptying_and_refilling(tmp_path, monkeypatch):
    status = _FakeStatusWorker(snapshots={"wifi": []})
    app = _app(tmp_path, monkeypatch, status=status)
    connectivity_mode.start_browsing("wifi")
    try:
        loop_state = LoopState(mode_stack=["normal", "connectivity_browsing"], selected_id="connectivity:wifi:somenet")

        _frame(app, loop_state)
        assert loop_state.selected_id == "connectivity:wifi:empty"

        status.set("wifi", [WifiNetwork(ssid="MyWifi", connected=False)])
        _frame(app, loop_state)
        assert loop_state.selected_id == "connectivity:wifi:MyWifi"
    finally:
        connectivity_mode.stop_browsing()


def test_connectivity_browsing_stays_in_the_list_when_the_selected_network_goes_out_of_range(tmp_path, monkeypatch):
    # The generic recovery would select a workspace, with every key still
    # going to this list: Enter then ended tuicc.
    status = _FakeStatusWorker(snapshots={"wifi": [
        WifiNetwork(ssid="Neighbor", connected=False), WifiNetwork(ssid="Home", connected=True)]})
    app = _app(tmp_path, monkeypatch, status=status)
    connectivity_mode.start_browsing("wifi")
    try:
        loop_state = LoopState(mode_stack=["normal", "connectivity_browsing"], active_module="connectivity",
                               selected_id="connectivity:wifi:Gone")
        frame = _frame(app, loop_state)
        assert (loop_state.selected_id, loop_state.active_module) == ("connectivity:wifi:Home", "connectivity")
        assert frame.selected_item.id == "connectivity:wifi:Home"
    finally:
        connectivity_mode.stop_browsing()


@pytest.mark.parametrize("section, header", [("wifi", "connectivity:wifi:header"), ("bluetooth", "connectivity:bt:header")])
def test_connectivity_shows_why_it_stopped_browsing(tmp_path, monkeypatch, section, header):
    # The generic recovery would select a workspace, and the error be gone.
    app = _app(tmp_path, monkeypatch, status=_FakeStatusWorker(errors={section: "iwd is gone"}))
    connectivity_mode.start_browsing(section)
    try:
        loop_state = LoopState(mode_stack=["normal", "connectivity_browsing"], active_module="connectivity",
                               selected_id=header.replace("header", "empty"))
        frame = _frame(app, loop_state)
        assert not connectivity_mode.is_browsing()
        assert (loop_state.active_module, frame.selected_item.id) == ("connectivity", header)
    finally:
        connectivity_mode.stop_browsing()


@pytest.mark.parametrize("focus_id", ["2", None])  # None: whichever has the focus
def test_launcher_placement_options_reflect_live_existing_groups(tmp_path, monkeypatch, focus_id):
    provider = _FakeProvider(state=WMState(focused_region_id="2"))
    provider.groups_by_region = {"2": [{"label": "S1", "container_id": "10"}]}
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(focus_id=focus_id)
    launcher = LauncherState(typing_mode=True, placement_mode="tiled")

    frame = _frame(app, loop_state, launcher=launcher)

    assert frame.ctx.launcher_placement_options == ["tiled", "stack_new", "tab_new", "S1", "floating"]


def test_preview_is_about_the_launch_while_typing_and_about_the_selection_otherwise(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher_mode, "_apps_cache", [("kitty", "kitty", "kitty")])
    monkeypatch.setattr(launcher_mode, "_apps_stamp", None)
    status = _FakeStatusWorker(snapshots={"wifi": [WifiNetwork(ssid="Home", connected=True)]})
    app = _app(tmp_path, monkeypatch, status=status)
    loop_state = LoopState(active_module="connectivity", selected_id="connectivity:wifi:header")
    launcher = LauncherState()
    selected = _frame(app, loop_state, launcher=launcher)
    assert selected.ctx.selected_item is selected.selected_item is not None

    launcher.typing_mode = True
    frame = _frame(app, loop_state, launcher=launcher)
    assert frame.ctx.selected_item.preview_data.apps == [("kitty", "kitty", "kitty")]
    assert frame.selected_item.id == "connectivity:wifi:header"  # Enter goes by this one

    launcher.shows_workspace = True
    assert _frame(app, loop_state, launcher=launcher).ctx.selected_item is None

    launcher.typing_mode = False
    assert _frame(app, loop_state, launcher=launcher).ctx.selected_item.id == "connectivity:wifi:header"


@pytest.mark.parametrize("with_preview", [True, False])
def test_the_arrows_know_the_list_as_it_is_on_the_screen(tmp_path, monkeypatch, with_preview):
    monkeypatch.setattr(launcher_mode, "_apps_cache", [(f"{i}", "app", "app") for i in range(100)])
    monkeypatch.setattr(launcher_mode, "_apps_stamp", None)
    app = _app(tmp_path, monkeypatch)
    if not with_preview:
        app.cfg.layout.boxes = [box for box in app.cfg.layout.boxes if box.name != "preview"]
    launcher = LauncherState(typing_mode=True)

    frame = _frame(app, LoopState(focus_id="2"), launcher=launcher)

    assert launcher.list_rows == frame.ctx.launcher_list_rows == (launcher_mode.list_rows(launcher, frame.boxes["preview"]) if with_preview else 0)


@pytest.mark.parametrize("focus_id, with_number, name", [("2", False, "II"), ("2:II", False, "II"), (None, False, "III"), ("2", True, "2:II")])
def test_the_launch_target_is_called_what_the_sidebar_calls_it(tmp_path, monkeypatch, focus_id, with_number, name):
    app = _app(tmp_path, monkeypatch, provider=_FakeProvider(state=WMState(focused_region_id="3")))
    app.wm_config = WmConfigInfo(workspace_names=["1:I", "2:II", "3:III"])
    app.cfg.show_workspace_number = with_number

    assert _frame(app, LoopState(focus_id=focus_id), launcher=LauncherState(typing_mode=True)).ctx.launcher_target_name == name
    assert _frame(app, LoopState(focus_id=focus_id)).ctx.launcher_target_name is None


def test_launcher_placement_options_empty_and_no_ipc_call_when_not_typing(tmp_path, monkeypatch):
    provider = _FakeProvider()
    app = _app(tmp_path, monkeypatch, provider=provider)
    loop_state = LoopState(focus_id="2")
    launcher = LauncherState(typing_mode=False)

    frame = _frame(app, loop_state, launcher=launcher)

    assert frame.ctx.launcher_placement_options == []
    assert provider.list_container_groups_calls == []


def test_the_launcher_draws_with_the_same_launch_counts_enter_goes_by(tmp_path, monkeypatch):
    launcher = LauncherState(typing_mode=True, launches={"firefox": 3})

    frame = _frame(_app(tmp_path, monkeypatch), LoopState(focus_id="2"), launcher=launcher)

    assert frame.ctx.launches == {"firefox": 3}


# ---------- tree_refresh + idle cadence ----------

def _watching_refresh(state, self_focused):
    from tuicc.tree_refresh import TreeRefresh
    return TreeRefresh(watching=True, state=state, self_focused=self_focused, last_refresh=time.monotonic())


def test_update_frame_reuses_the_cached_tree_when_nothing_changed(tmp_path, monkeypatch):
    provider = _FakeProvider()
    calls = []
    provider.get_state = lambda: calls.append(1) or WMState()
    app = _app(tmp_path, monkeypatch, provider=provider)
    cached = WMState()
    app.tree_refresh = _watching_refresh(cached, self_focused=True)

    frame = _frame(app, LoopState(self_was_focused=True))

    assert calls == []
    assert frame.ctx.state is cached


@pytest.mark.parametrize("under_way", ["a launch", "a focus to take back"])
def test_every_frame_reads_the_tree_while_a_launch_is_under_way(tmp_path, monkeypatch, under_way):
    # pending_moves.py compares one frame with the next: a window seen
    # 150 ms late would have kept the focus for that long.
    provider = _FakeProvider()
    app = _app(tmp_path, monkeypatch, provider=provider)
    app.tree_refresh = _watching_refresh(WMState(), self_focused=True)
    fresh = WMState()
    provider.get_state = lambda: fresh
    loop_state = LoopState(self_was_focused=True, expect_focus_reclaim=under_way == "a focus to take back")
    moves = _launched() if under_way == "a launch" else PendingMovesQueue()

    assert _frame(app, loop_state, moves=moves).ctx.state is fresh


def test_cava_cadence_only_while_tuicc_has_focus(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    # Pretend something is playing: update_frame() stops cava otherwise.
    app.cava_reader.running = True
    app.cava_reader.stop = lambda: None

    app.tree_refresh = _watching_refresh(WMState(), self_focused=True)
    focused = FakeStdscr()
    _frame(app, LoopState(self_was_focused=True), stdscr=focused)

    app.tree_refresh = _watching_refresh(WMState(), self_focused=False)
    hidden = FakeStdscr()
    _frame(app, LoopState(self_was_focused=False), stdscr=hidden)

    assert focused.timeout_calls[-1] == 33
    assert hidden.timeout_calls[-1] == 300


# ---------- hidden in the scratchpad ----------

def _playing_app(tmp_path, monkeypatch):
    playing = Player(
        bus_name="org.mpris.MediaPlayer2.mpv", identity="mpv", desktop_entry="mpv", playback_status="Playing",
        title="Title", artist="Artist", album="", url="",
        can_go_next=True, can_go_previous=True, can_pause=True, can_play=True,
    )
    status = _FakeStatusWorker(snapshots={"media": [playing]})
    return _app(tmp_path, monkeypatch, status=status), status


def test_hidden_tuicc_polls_rarely_and_stops_the_visualizer(tmp_path, monkeypatch):
    app, status = _playing_app(tmp_path, monkeypatch)
    app.tree_refresh = _watching_refresh(WMState(self_region_id="1"), self_focused=True)
    _frame(app, LoopState(self_was_focused=True))
    assert status.paused is False
    assert app.cava_reader.running is True

    app.tree_refresh = _watching_refresh(WMState(self_region_id=None), self_focused=False)
    _frame(app, LoopState())
    assert status.paused is True
    assert app.cava_reader.running is False


@pytest.mark.parametrize("self_region_id, self_focused", [
    ("1", False),   # on a workspace, something else has the focus
    (None, None),   # can't tell where it is
])
def test_tuicc_that_may_be_seen_keeps_polling(tmp_path, monkeypatch, self_region_id, self_focused):
    app, status = _playing_app(tmp_path, monkeypatch)
    app.tree_refresh = _watching_refresh(WMState(self_region_id=self_region_id), self_focused=self_focused)
    _frame(app, LoopState())
    assert status.paused is False
    assert app.cava_reader.running is True


def test_a_summoned_tuicc_shows_each_new_value_as_it_comes(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    app.status_worker.pause()
    app.tree_refresh = _watching_refresh(WMState(self_region_id="1"), self_focused=True)
    loop_state = LoopState(self_was_focused=True)
    stdscr = FakeStdscr()

    _frame(app, loop_state, stdscr=stdscr)
    assert app.status_worker.paused is False
    assert stdscr.timeout_calls[-1] == 50

    loop_state.catching_up_until = time.monotonic() - 0.01
    _frame(app, loop_state, stdscr=stdscr)
    assert stdscr.timeout_calls[-1] == 300
