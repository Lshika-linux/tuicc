"""Tests for pending_moves.py: which launch a new window belongs to,
where it gets put, who has the focus afterwards, and when a launch is
given up on. No WM connection and no curses: _FakeProvider records what
it's asked to do, _Processes stands in for /proc and the processes that
were launched (launch_trace.py has tests of its own). Only the exit-code
tests start real, short-lived ones.
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

import tuicc.pending_moves as pending_moves
from tuicc.actions import spawn_detached
from tuicc.model import Region, Window, WMState
from tuicc.winrestore import Slot
from tuicc.wm_config_parser import WmConfigInfo
from tuicc.pending_moves import (
    PendingMovesQueue,
    queue_launcher_spawn,
    launch_slot,
    needs_fast_polling,
    process,
    cascade_floating_rect,
    AFTER_EXIT_SECONDS,
    ALREADY_OPEN_SECONDS,
    DEFAULT_FLOATING_RECT,
    FAST_POLL_SECONDS,
    FLOATING_CASCADE_STEP,
    FLOATING_CASCADE_STEPS,
    FLOATING_CORRECTIONS,
    FLOATING_WATCH_SECONDS,
    LAUNCH_TIMEOUT_SECONDS,
    PID_GRACE_SECONDS,
    SETTLE_SECONDS,
)


def _window(id, app_id="kitty", pid=None, floating=False, focused=False, rect=(0, 0, 1, 1)):
    return Window(id=id, app_id=app_id, title="", focused=focused, rect=rect, floating=floating, pid=pid)


class _FakeProvider:
    def __init__(self, resolved_pids=None, groups=("20",)):
        self.calls = []  # everything it was asked to do, in order
        # window_id -> pid, what resolve_pid() "discovers" for it —
        # mirrors a real provider's X11 lookup without touching X11.
        self.resolved_pids = resolved_pids or {}
        self.groups = set(groups)  # the stacks/tabs that still exist

    def asked(self, what):
        return [call[1:] for call in self.calls if call[0] == what]

    def move_window_to_region(self, window_id, region_id):
        self.calls.append(("move", window_id, region_id))

    def set_floating_geometry(self, window_id, region_id, rect):
        self.calls.append(("float", window_id, region_id, rect))

    def place_tiled(self, window_id, region_id, new_group=None):
        self.calls.append(("tile", window_id, region_id, new_group))
        if new_group is None:
            return None
        group_id = f"group-of-{window_id}"
        self.groups.add(group_id)
        return group_id

    def move_window_to_group(self, window_id, container_id):
        self.calls.append(("join", window_id, container_id))
        return container_id in self.groups

    def focus_self(self, fullscreen=False, next_window=None):
        self.calls.append(("focus_self", fullscreen, next_window))

    def focus_in_passing(self, window_id, fullscreen=False):
        self.calls.append(("focus_in_passing", window_id, fullscreen))

    def focus_window(self, window_id):
        self.calls.append(("focus_window", window_id))

    def resolve_pid(self, window_id):
        self.calls.append(("resolve_pid", window_id))
        return self.resolved_pids.get(window_id)

    def no_focus_next_window(self, pid):
        self.calls.append(("no_focus", pid))


class _Processes:
    """Stands in for launch_trace. A process started before another one
    if its pid is lower, and runs until it gets an exit code.
    """

    def __init__(self):
        self.launch_of = {}      # pid -> pid of the launch it comes from
        self.exit_codes = {}     # launch pid -> its exit code
        self.left_behind = set() # launches that have exited but started something that hasn't

    def comes_from_launch(self, pid, launch_pid, log_path):
        return pid == launch_pid or self.launch_of.get(pid) == launch_pid

    def launch_is_running(self, launch_pid, log_path):
        return launch_pid not in self.exit_codes or launch_pid in self.left_behind

    def start_ticks(self, pid):
        return pid


class _Launched:
    """A process of _Processes, as spawn_detached() returns it."""

    def __init__(self, pid):
        self.pid = pid
        self.returncode = None

    def poll(self):
        self.returncode = pending_moves.launch_trace.exit_codes.get(self.pid)
        return self.returncode


@pytest.fixture
def procs(monkeypatch):
    table = _Processes()
    monkeypatch.setattr(pending_moves, "launch_trace", table)
    return table


def _launch(pid=100, app_id="kitty", target="3", known=(), queue=None, now=0.0, process=None, **kwargs):
    """A queue with one more launch in it, made at `now`: that of a real
    process if there is one, otherwise of pid."""
    queue = queue if queue is not None else PendingMovesQueue()
    queue_launcher_spawn(queue, target, set(known), process or _Launched(pid), app_id, now, **kwargs)
    return queue


def _restore(slot, provider=None, known=(), queue=None, now=0.0, pid=100, name="kitty"):
    """The same for a window of a saved layout."""
    queue = queue if queue is not None else PendingMovesQueue()
    _launch(pid=pid, app_id=name, target=slot.target_region, known=known, queue=queue, now=now,
            mode="tiled" if slot.rect is None else "floating")
    queue.entries[-1].update(slot=slot, rect=slot.rect)
    return queue


def _state(*windows, focused="1", parked=(), tuicc_on="1"):
    """Every window on workspace 1, which is where tuicc is and so where
    new windows open."""
    regions = [Region(id="1", name="1:I", windows=list(windows))]
    return WMState(regions=regions, focused_region_id=focused, self_region_id=tuicc_on, parked=list(parked))


def _frame(
    queue, provider, *windows, now=1.0, focused="1", parked=(), tuicc_on="1", has_focus=True, had_focus=True, **kwargs,
):
    """process() for one frame in which exactly these windows are open."""
    state = _state(*windows, focused=focused, parked=parked, tuicc_on=tuicc_on)
    return process(queue, provider, state, now, has_focus, had_focus, **kwargs)


# ---------- whose window is it: by its process ----------

def test_window_of_the_launched_process_is_placed(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)

    _frame(queue, provider, _window("1", pid=100))

    assert provider.asked("tile") == [("1", "3", None)]


def test_window_that_was_already_open_is_left_alone(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, known={"1"})

    _frame(queue, provider, _window("1", pid=100))

    assert provider.asked("tile") == []


def test_window_of_a_process_the_launch_started_is_placed_whatever_its_name(procs):
    # CLAUDE/NOTES/known-limitations.md#fork-exec-pid-mismatch, seen with
    # Discord: its updater starts the real app and exits, and the app's
    # window has neither that pid nor the .desktop file's name.
    procs.launch_of[200] = 100
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="discord-updater")

    _frame(queue, provider, _window("1", "discord", pid=200))

    assert provider.asked("tile") == [("1", "3", None)]


def test_window_without_trace_or_name_is_left_alone(procs):
    # However long it takes: somebody else opened it.
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="firefox")

    for now in (1.0, PID_GRACE_SECONDS + 1, LAUNCH_TIMEOUT_SECONDS - 1):
        _frame(queue, provider, _window("1", "kitty", pid=500), now=now)

    assert provider.asked("tile") == []


def test_simultaneous_launches_of_one_app_each_get_their_own_window(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, target="3")
    _launch(pid=101, target="4", queue=queue)

    # The second one is faster, and both have the same name.
    _frame(queue, provider, _window("1", pid=101))
    _frame(queue, provider, _window("1", pid=101), _window("2", pid=100), now=1.5)

    assert provider.asked("tile") == [("1", "4", None), ("2", "3", None)]


def test_every_window_of_a_launch_is_placed(procs):
    # An updater's window first, the real app's a few seconds later.
    procs.launch_of[200] = 100
    provider, queue = _FakeProvider(), _launch(pid=100)
    updater = _window("1", "discord-updater", pid=100)

    _frame(queue, provider, updater, now=1.0)
    _frame(queue, provider, updater, _window("2", "discord", pid=200), now=3.0)

    assert provider.asked("tile") == [("1", "3", None), ("2", "3", None)]


# ---------- whose window is it: by its name ----------

def test_name_alone_does_not_count_while_the_launched_process_is_running(procs):
    # Somebody opened a kitty by hand in the meantime. The launch's own
    # window is yet to come.
    provider, queue = _FakeProvider(), _launch(pid=100)
    by_hand = _window("1", pid=500)

    _frame(queue, provider, by_hand)
    assert provider.asked("tile") == []

    _frame(queue, provider, by_hand, _window("2", pid=100), now=1.5)
    assert provider.asked("tile") == [("2", "3", None)]


def test_name_counts_once_the_launched_process_has_exited(procs):
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _launch(pid=100)

    _frame(queue, provider, _window("1", pid=500))

    assert provider.asked("tile") == [("1", "3", None)]


def test_name_counts_when_an_already_running_copy_opened_the_window(procs):
    # Firefox: the launched process may go on running for a while after
    # it has passed the request on.
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="firefox")

    _frame(queue, provider, _window("1", "firefox", pid=50))

    assert provider.asked("tile") == [("1", "3", None)]


def test_name_counts_after_the_grace_period(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)
    window = _window("1", pid=None)  # i3 may not know it

    _frame(queue, provider, window, now=PID_GRACE_SECONDS - 0.1)
    assert provider.asked("tile") == []

    _frame(queue, provider, window, now=PID_GRACE_SECONDS + 0.1)
    assert provider.asked("tile") == [("1", "3", None)]


@pytest.mark.parametrize("hint, actual", [("Code", "code"), ("firefox", "Firefox")])
def test_name_is_compared_case_insensitively(procs, hint, actual):
    # VS Code's .desktop file says StartupWMClass=Code, its window says
    # "code".
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _launch(pid=100, app_id=hint)

    _frame(queue, provider, _window("1", actual, pid=500))

    assert provider.asked("tile") == [("1", "3", None)]


def test_window_may_go_by_the_desktop_file_s_own_name(procs):
    # VSCodium: StartupWMClass=VSCodium in codium.desktop, and the window
    # says "codium".
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="VSCodium", window_names={"VSCodium", "codium"})

    _frame(queue, provider, _window("1", "codium", pid=500))

    assert provider.asked("tile") == [("1", "3", None)]


def test_window_is_never_given_out_twice(procs):
    procs.exit_codes.update({100: 0, 101: 0})
    provider, queue = _FakeProvider(), _launch(pid=100, target="3")
    _launch(pid=101, target="4", queue=queue)

    _frame(queue, provider, _window("1", pid=500))
    _frame(queue, provider, _window("1", pid=500), now=1.1)
    _frame(queue, provider, _window("1", pid=500), _window("2", pid=501), now=1.2)

    assert provider.asked("tile") == [("1", "3", None), ("2", "4", None)]


def _owned(window, owner):
    window.id_owner = owner
    return window


def test_new_window_with_the_id_of_one_that_has_just_closed_is_placed(procs):
    """i3 does this. No frame falls between the close and the open."""
    provider, queue = _FakeProvider(), _launch(pid=100, target="3")
    _launch(pid=101, target="4", queue=queue)

    _frame(queue, provider, _owned(_window("1", pid=100), "7 splash"))
    _frame(queue, provider, _owned(_window("1", pid=101), "7 editor"), now=1.1)

    assert provider.asked("tile") == [("1", "3", None), ("1", "4", None)]


def test_id_of_a_window_open_before_the_launch_can_come_back_too(procs):
    provider, queue = _FakeProvider(), PendingMovesQueue()
    _frame(queue, provider, _owned(_window("1", pid=50), "7 old"))
    _launch(pid=100, known={"1"}, queue=queue)

    _frame(queue, provider, _owned(_window("1", pid=100), "8 new"), now=1.1)

    assert provider.asked("tile") == [("1", "3", None)]


def test_a_launch_that_got_its_window_leaves_others_of_that_name_alone(procs):
    # It's still in the queue (SETTLE_SECONDS), but a kitty opened by
    # hand right after isn't its second window.
    provider, queue = _FakeProvider(), _launch(pid=100)

    _frame(queue, provider, _window("1", pid=100))
    _frame(queue, provider, _window("1", pid=100), _window("2", pid=500), now=2.0)

    assert provider.asked("tile") == [("1", "3", None)]


def test_app_without_traces_gets_all_the_windows_it_opens(procs):
    # VS Code cuts both traces, and brings back several windows at once.
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="Code")

    _frame(queue, provider, _window("1", "code", pid=300), _window("2", "code", pid=300))

    assert provider.asked("tile") == [("1", "3", None), ("2", "3", None)]


def test_running_app_opening_one_more_window_later_is_not_the_launch_s_doing(procs):
    # The launch got its window from the copy that was already running.
    # The next one of that copy is the user's Ctrl+N.
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="firefox")

    _frame(queue, provider, _window("1", "firefox", pid=50), now=1.0)
    _frame(queue, provider, _window("1", "firefox", pid=50), _window("2", "firefox", pid=50), now=3.0)

    assert provider.asked("tile") == [("1", "3", None)]


# ---------- whose window is it: apps that run only once ----------

def test_second_launch_of_a_running_app_gets_the_window_the_first_copy_opens(procs):
    # Both windows belong to the first launch's process. The second
    # launch's own process does nothing but pass the request on and exit.
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="obsidian", target="3")
    first = _window("1", "obsidian", pid=100)
    _frame(queue, provider, first, now=1.0)
    _launch(pid=101, app_id="obsidian", target="4", known={"1"}, queue=queue, now=2.0)

    procs.exit_codes[101] = 0
    _frame(queue, provider, first, _window("2", "obsidian", pid=100), now=3.0)

    assert provider.asked("tile") == [("1", "3", None), ("2", "4", None)]


def test_second_window_stays_undecided_until_the_second_launch_has_exited(procs):
    # Until then the second launch may still open a window of its own.
    provider, queue = _FakeProvider(), _launch(pid=100, target="3")
    first, second = _window("1", pid=100), _window("2", pid=100)
    _frame(queue, provider, first, now=1.0)
    _launch(pid=101, target="4", known={"1"}, queue=queue, now=2.0)

    _frame(queue, provider, first, second, now=3.0)
    _frame(queue, provider, first, second, now=1.0 + SETTLE_SECONDS + 1)
    assert provider.asked("tile") == [("1", "3", None)]

    # It did: so the window in question is the first one's after all.
    own = _window("3", pid=101)
    _frame(queue, provider, first, second, own, now=8.5)
    _frame(queue, provider, first, second, own, now=8.6)
    assert provider.asked("tile") == [("1", "3", None), ("3", "4", None), ("2", "3", None)]


def test_dialog_stays_with_the_window_it_belongs_to(procs):
    # Even with another launch of the same app waiting for a window.
    procs.exit_codes[101] = 0
    provider, queue = _FakeProvider(), _launch(pid=100, target="3")
    first = _window("1", pid=100)
    _frame(queue, provider, first, now=1.0)
    _launch(pid=101, target="4", known={"1"}, queue=queue, now=2.0)

    _frame(queue, provider, first, _window("2", pid=100, floating=True), now=2.5)

    assert provider.asked("move") == [("2", "3")]


def test_window_with_an_unknown_name_from_a_running_copy(procs):
    # The .desktop file doesn't say what the window is called, and the
    # launch only passed the request on.
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="org.gnome.Nautilus")

    _frame(queue, provider, _window("1", "nautilus-window", pid=50))

    assert provider.asked("tile") == [("1", "3", None)]


@pytest.mark.parametrize("why_not", ["still running", "failed", "too late", "started later", "the name is known"])
def test_window_with_an_unknown_name_is_not_taken_on_a_guess(procs, why_not):
    if why_not != "still running":
        procs.exit_codes[100] = 1 if why_not == "failed" else 0
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="org.gnome.Nautilus", known={"old"})
    already_open = [_window("old", "org.gnome.Nautilus", pid=50)] if why_not == "the name is known" else []
    window = _window("1", "nautilus-window", pid=500 if why_not == "started later" else 50)

    if why_not == "too late":
        _frame(queue, provider, now=1.0)
    _frame(queue, provider, *already_open, window, now=1.0 + SETTLE_SECONDS + 1 if why_not == "too late" else 1.0)

    assert provider.asked("tile") == []


# ---------- whose window is it: ids used again ----------
# i3 gives the id of a closed window to a new one, mostly the very next.

def test_new_window_with_the_id_of_the_launch_s_closed_one_is_placed_too(procs):
    # A splash screen closes, the app's own window follows.
    procs.launch_of[200] = 100
    provider, queue = _FakeProvider(), _launch(pid=100)

    _frame(queue, provider, _window("1", pid=100), now=1.0)
    _frame(queue, provider, now=2.0)
    _frame(queue, provider, _window("1", "the-app", pid=200), now=3.0)

    assert provider.asked("tile") == [("1", "3", None), ("1", "3", None)]


def test_new_window_with_the_id_of_one_that_was_already_open_is_placed(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, known={"1"})

    _frame(queue, provider, _window("1", "firefox", pid=50), now=1.0)
    _frame(queue, provider, now=2.0)
    _frame(queue, provider, _window("1", pid=100), now=3.0)

    assert provider.asked("tile") == [("1", "3", None)]


def test_somebody_else_s_window_with_the_id_of_the_launch_s_closed_one_is_left_alone(procs):
    # Neither the pid nor the floating spot belonging to that id counts
    # any more.
    provider, queue = _FakeProvider(resolved_pids={"1": 100}), _launch(pid=100, mode="floating")

    _frame(queue, provider, _window("1", rect=DEFAULT_FLOATING_RECT), now=1.0)
    _frame(queue, provider, now=1.5)
    provider.resolved_pids["1"] = 500
    _frame(queue, provider, _window("1", "firefox"), now=2.0)

    assert len(provider.asked("float")) == 1


# ---------- whose window is it: the scratchpad ----------

def test_window_brought_up_from_the_scratchpad_is_not_taken_for_the_launched_one(procs):
    # A terminal kept there, and another one just launched.
    provider, queue = _FakeProvider(), _launch(pid=100, known={"1"})
    dropdown = _window("1", pid=50, floating=True)

    _frame(queue, provider, parked=[dropdown], now=1.0)
    _frame(queue, provider, dropdown, now=1.5)

    assert provider.asked("move") == []


def test_window_the_wm_sends_to_the_scratchpad_stays_there(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)
    window = _window("1", pid=100, floating=True)

    _frame(queue, provider, parked=[window], now=1.0)
    _frame(queue, provider, window, now=2.0, focused="3")  # the user has a look at it
    result = _frame(queue, provider, parked=[window], now=2.0 + SETTLE_SECONDS)

    assert provider.calls == []
    assert queue.entries == []
    assert result.failure_messages == []


def test_floating_window_the_user_puts_into_the_scratchpad_stays_there(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, mode="floating")

    _frame(queue, provider, _window("1", pid=100, rect=DEFAULT_FLOATING_RECT), now=1.0)
    _frame(queue, provider, parked=[_window("1", pid=100, floating=True, rect=(0, 0, 0, 0))], now=1.5)

    assert len(provider.asked("float")) == 1


# ---------- where it goes ----------

def test_new_stack_takes_in_every_window_of_the_launch(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, mode="stack_new")

    _frame(queue, provider, _window("1", pid=100), _window("2", pid=100))

    assert provider.asked("tile") == [("1", "3", "stacked")]
    assert provider.asked("join") == [("2", "group-of-1")]


def test_new_tabs(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, mode="tab_new")

    _frame(queue, provider, _window("1", pid=100))

    assert provider.asked("tile") == [("1", "3", "tabbed")]


def test_existing_group_is_joined(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, mode="S1", container_id="20")

    _frame(queue, provider, _window("1", pid=100))

    assert provider.asked("join") == [("1", "20")]
    assert provider.asked("tile") == []


def test_group_that_closed_before_the_window_came_leaves_a_plain_tile(procs):
    provider, queue = _FakeProvider(groups=()), _launch(pid=100, mode="S1", container_id="20")

    _frame(queue, provider, _window("1", pid=100))

    assert provider.asked("tile") == [("1", "3", None)]


def test_floating_launches_are_spread_out(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, mode="floating")
    _launch(pid=101, mode="floating", queue=queue)

    # In the order they were launched, however the windows arrive.
    _frame(queue, provider, _window("2", pid=101), _window("1", pid=100))

    assert provider.asked("float") == [
        ("2", "3", cascade_floating_rect(1)), ("1", "3", cascade_floating_rect(0)),
    ]


def test_second_window_of_a_floating_launch_does_not_cover_the_first(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, mode="floating")

    _frame(queue, provider, _window("1", pid=100), _window("2", pid=100))

    assert provider.asked("float") == [
        ("1", "3", cascade_floating_rect(0)), ("2", "3", cascade_floating_rect(1)),
    ]


def test_app_window_takes_over_the_spot_of_a_closed_splash(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, mode="floating")

    _frame(queue, provider, _window("1", pid=100))
    _frame(queue, provider, _window("2", pid=100), now=2.0)

    assert provider.asked("float") == [
        ("1", "3", cascade_floating_rect(0)), ("2", "3", cascade_floating_rect(0)),
    ]


@pytest.mark.parametrize("mode", ["tiled", "floating"])
def test_window_the_wm_floats_by_its_own_rules_keeps_its_size(procs, mode):
    provider, queue = _FakeProvider(), _launch(pid=100, mode=mode)

    _frame(queue, provider, _window("1", pid=100, floating=True))

    assert provider.asked("move") == [("1", "3")]
    assert provider.asked("tile") == provider.asked("float") == []


def test_asking_for_a_stack_wins_over_the_wm_floating_the_window(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, mode="stack_new")

    _frame(queue, provider, _window("1", pid=100, floating=True))

    assert provider.asked("tile") == [("1", "3", "stacked")]


def test_dialog_of_a_stacked_app_stays_floating(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, mode="stack_new")

    _frame(queue, provider, _window("1", pid=100), _window("2", pid=100, floating=True))

    assert provider.asked("move") == [("2", "3")]
    assert provider.asked("join") == []


def test_target_is_the_workspace_s_configured_name(procs):
    # `move container to workspace number 8` would create it as "8" when
    # nobody is on it yet, and the user's own $mod+8 then opens another.
    provider, queue = _FakeProvider(), _launch(pid=100, target="8")

    result = _frame(queue, provider, _window("1", pid=100), wm_config=WmConfigInfo(workspace_names=["1:I", "8:VIII"]))

    assert provider.asked("tile") == [("1", "8:VIII", None)]


def test_only_restored_windows_are_reported(procs):
    # The preview goes where a restore did. A launch says nothing, or the
    # next one would follow it there.
    provider, queue = _FakeProvider(), _launch(pid=100, target="3")
    _restore(Slot("firefox", "4"), queue=queue, pid=500, name="firefox")

    result = _frame(queue, provider, _window("1", pid=100), _window("2", app_id="firefox", pid=500))

    assert provider.asked("tile") == [("1", "3", None), ("2", "4", None)]
    assert result.restored_regions == ["4"]


def test_cascade_floating_rect_shifts_down_and_right_and_starts_over():
    x, y, w, h = DEFAULT_FLOATING_RECT
    assert cascade_floating_rect(0) == (x, y, w, h)
    assert cascade_floating_rect(2) == (x + 2 * FLOATING_CASCADE_STEP, y + 2 * FLOATING_CASCADE_STEP, w, h)
    # Or a long run of launches would walk off the screen.
    assert cascade_floating_rect(FLOATING_CASCADE_STEPS + 3) == cascade_floating_rect(3)


# ---------- keeping a floating window where it was put ----------

def _floated(procs, rect=DEFAULT_FLOATING_RECT):
    """A floating launch whose window was placed at now=1.0."""
    provider, queue = _FakeProvider(), _launch(pid=100, mode="floating")
    _frame(queue, provider, _window("1", pid=100), now=1.0)
    provider.calls.clear()
    return provider, queue


def test_floating_window_that_comes_back_with_another_size_is_corrected(procs):
    # Its answer to the size it had as a tile, sent before it heard of
    # the new one.
    provider, queue = _floated(procs)

    _frame(queue, provider, _window("1", pid=100, floating=True, rect=(0.25, 0.25, 1, 1)), now=1.1)
    assert provider.asked("float") == [("1", "3", DEFAULT_FLOATING_RECT)]

    _frame(queue, provider, _window("1", pid=100, floating=True, rect=DEFAULT_FLOATING_RECT), now=1.2)
    assert len(provider.asked("float")) == 1


@pytest.mark.parametrize("width, corrected", [(0.547, True), (0.48, False)], ids=[
    "foot's own 700 px on a screen 1280 px wide", "a terminal that rounds down to whole columns"])
def test_floating_window_is_only_corrected_if_it_is_visibly_off(procs, width, corrected):
    provider, queue = _floated(procs)

    _frame(queue, provider, _window("1", pid=100, floating=True, rect=(0.25, 0.25, width, 0.49)), now=1.1)

    assert len(provider.asked("float")) == corrected


def test_floating_window_that_insists_on_its_size_gets_it_centered(procs):
    provider, queue = _floated(procs)
    stubborn = _window("1", pid=100, floating=True, rect=(0.25, 0.25, 0.1, 0.2))

    for frame in range(FLOATING_CORRECTIONS + 5):
        _frame(queue, provider, stubborn, now=1.1 + frame / 20)

    rects = [rect for _, _, rect in provider.asked("float")]
    assert rects[:-1] == [DEFAULT_FLOATING_RECT] * FLOATING_CORRECTIONS
    assert rects[-1] == pytest.approx((0.45, 0.4, 0.1, 0.2))


def test_floating_window_the_user_moves_later_stays_there(procs):
    provider, queue = _floated(procs)

    _frame(queue, provider, _window("1", pid=100, floating=True, rect=(0, 0, 0.5, 0.5)), now=1.0 + FLOATING_WATCH_SECONDS + 0.1)

    assert provider.asked("float") == []


# ---------- who has the focus afterwards ----------

def test_tuicc_keeps_the_focus(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)

    result = _frame(queue, provider, _window("1", pid=100))

    assert provider.calls[-1] == ("focus_self", False, None)
    assert result.reclaimed_focus is False


def test_tuicc_takes_the_focus_back_from_a_new_window(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)

    result = _frame(queue, provider, _window("1", pid=100, focused=True), has_focus=False, had_focus=True)

    assert len(provider.asked("focus_self")) == 1
    assert result.reclaimed_focus is True


def test_tuicc_does_not_wait_with_that_until_the_window_is_recognized(procs):
    # Whatever is typed in the meantime would go to that window.
    provider, queue = _FakeProvider(), _launch(pid=100)

    result = _frame(queue, provider, _window("1", pid=None, focused=True), has_focus=False, had_focus=True)

    assert provider.asked("tile") == []
    assert len(provider.asked("focus_self")) == 1
    assert result.reclaimed_focus is True


def test_window_opening_while_tuicc_asks_the_wm_does_not_keep_the_focus(procs):
    # tuicc asks who has the focus first and for the windows second: it
    # still had it then, and this window has it already.
    provider, queue = _FakeProvider(), _launch(pid=100)
    window = _window("1", pid=None, focused=True)

    _frame(queue, provider, window, has_focus=True, had_focus=True)

    assert len(provider.asked("focus_self")) == 1


def _launch_with_a_window(procs, provider, known=()):
    """A launch that has its first window, so nothing is being waited for."""
    queue = _launch(pid=100, known=known)
    procs.launch_of[200] = 100
    _frame(queue, provider, _window("1", pid=100), now=0.5)
    provider.calls.clear()
    return queue


def test_tuicc_takes_the_focus_back_even_if_a_second_window_is_recognized_later(procs):
    provider = _FakeProvider()
    queue, first, second = _launch_with_a_window(procs, provider), _window("1", pid=100), _window("2", focused=True)

    _frame(queue, provider, first, second, now=1.0, has_focus=False, had_focus=True)
    assert provider.asked("focus_self") == []

    second.pid = 200
    result = _frame(queue, provider, first, second, now=1.1, has_focus=False, had_focus=False)
    assert len(provider.asked("focus_self")) == 1
    assert result.reclaimed_focus is True


def test_tuicc_stays_hidden_if_a_window_opens_as_the_user_hides_it(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)
    _frame(queue, provider)

    _frame(queue, provider, _window("1", pid=100, focused=True), now=1.1, tuicc_on=None, has_focus=False, had_focus=True)

    assert not provider.asked("focus_self")
    assert provider.asked("tile") == [("1", "3", None)]


def test_window_the_user_opened_keeps_the_focus_when_nothing_is_waited_for(procs):
    provider = _FakeProvider()
    queue, first, own = _launch_with_a_window(procs, provider), _window("1", pid=100), _window("2", "foot", pid=500, focused=True)

    _frame(queue, provider, first, own, now=1.0, has_focus=False, had_focus=True)
    _frame(queue, provider, first, own, now=1.1, has_focus=False, had_focus=False)

    assert provider.asked("focus_self") == []


def test_tuicc_does_not_pull_the_user_back_from_somewhere_else(procs):
    # tuicc hidden, or the user on another workspace: focusing tuicc
    # would bring it up again in front of whatever they are doing.
    provider, queue = _FakeProvider(), _launch(pid=100, target="3", known={"old"})
    old = _window("old", "firefox", pid=50, focused=True)

    _frame(queue, provider, old, now=0.5, focused="2", has_focus=False, had_focus=True)
    result = _frame(queue, provider, old, _window("1", pid=100), now=1.0, focused="2", has_focus=False, had_focus=False)

    assert provider.asked("tile") == [("1", "3", None)]
    assert provider.asked("focus_self") == provider.asked("focus_window") == []
    assert result.reclaimed_focus is False


def test_window_that_opens_in_front_of_the_user_gets_the_focus(procs):
    # They hid tuicc and went to the target workspace to wait for it.
    provider, queue = _FakeProvider(), _launch(pid=100, target="3:III")

    _frame(queue, provider, _window("1", pid=100), focused="3", has_focus=False, had_focus=False)

    assert provider.asked("focus_window") == [("1",)]
    assert provider.asked("focus_self") == []


def test_tuicc_does_not_take_the_focus_the_wm_gave_a_window_in_front_of_the_user(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)

    result = _frame(queue, provider, _window("1", pid=100, focused=True), has_focus=False, had_focus=False)

    assert provider.asked("tile") == [("1", "3", None)]
    assert provider.asked("focus_self") == []
    assert result.reclaimed_focus is False


def test_going_to_a_new_window_oneself_counts_as_leaving_tuicc(procs):
    # The window opened under tuicc without taking the focus and hasn't
    # been recognized yet. Then the user hides tuicc, which gives the
    # focus to that window.
    provider, queue = _FakeProvider(), _launch(pid=100)
    window = _window("1", pid=None)

    _frame(queue, provider, window, now=5.0)
    window.focused = True
    _frame(queue, provider, window, now=5.5, has_focus=False, had_focus=True)
    _frame(queue, provider, window, now=PID_GRACE_SECONDS + 0.5, has_focus=False, had_focus=False)

    assert provider.asked("tile") == [("1", "3", None)]
    assert provider.asked("focus_self") == []


def test_going_to_an_older_window_in_the_first_frame_counts_too(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, known={"old"})

    _frame(queue, provider, _window("old", "firefox", pid=50, focused=True), _window("1", pid=100), has_focus=False, had_focus=True)

    assert provider.asked("tile") == [("1", "3", None)]
    assert provider.asked("focus_self") == []


def test_leaving_the_window_that_took_the_focus_counts_as_leaving_tuicc(procs):
    provider = _FakeProvider()
    queue = _launch_with_a_window(procs, provider, known={"old"})
    first, second, old = _window("1", pid=100), _window("2", focused=True), _window("old", "firefox", pid=50)

    _frame(queue, provider, old, first, second, now=1.0, has_focus=False, had_focus=True)
    second.focused, old.focused = False, True
    _frame(queue, provider, old, first, second, now=1.1, has_focus=False, had_focus=False)
    second.pid = 200
    _frame(queue, provider, old, first, second, now=1.2, has_focus=False, had_focus=False)

    assert provider.asked("tile") == [("2", "3", None)]
    assert provider.asked("focus_self") == []


@pytest.mark.parametrize("fullscreen_only, tuicc_on, taken_back", [
    (True, "1", True),
    (False, "1", False),
    (True, None, False),
    (True, "2", False),
], ids=["under a fullscreen tuicc", "next to tuicc, so the user may have clicked it", "tuicc hidden", "tuicc on another workspace"])
def test_launched_window_that_gets_the_focus_later(procs, fullscreen_only, tuicc_on, taken_back):
    # i3 gives an app the focus when it asks for it, fullscreen or not.
    provider = _FakeProvider()
    queue, window = _launch_with_a_window(procs, provider), _window("1", pid=100, focused=True)

    result = _frame(queue, provider, window, has_focus=False, had_focus=True, fullscreen_only=fullscreen_only, tuicc_on=tuicc_on)

    assert provider.asked("focus_self") == ([(True, None)] if taken_back else [])
    assert result.reclaimed_focus is taken_back


def test_other_window_that_gets_the_focus_under_a_fullscreen_tuicc_keeps_it(procs):
    provider = _FakeProvider()
    queue = _launch_with_a_window(procs, provider, known={"old"})
    old = _window("old", "firefox", pid=50)
    _frame(queue, provider, old, _window("1", pid=100), now=1.0, fullscreen_only=True)

    old.focused = True
    _frame(queue, provider, old, _window("1", pid=100), now=1.1, has_focus=False, had_focus=True, fullscreen_only=True)

    assert provider.asked("focus_self") == []


def test_focus_is_taken_back_once_per_loss(procs):
    # The next frame may still show the window with the focus.
    provider, queue = _FakeProvider(), _launch(pid=100)
    window = _window("1", pid=100, focused=True)

    _frame(queue, provider, window, has_focus=False, had_focus=True)
    _frame(queue, provider, window, now=1.1, has_focus=False, had_focus=False)

    assert len(provider.asked("focus_self")) == 1


def test_fullscreen_is_restored_along_with_the_focus(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)

    _frame(queue, provider, _window("1", pid=100), fullscreen_only=True)

    assert provider.calls[-1] == ("focus_self", True, None)


def test_window_that_lands_under_tuicc_is_next_to_get_the_focus(procs):
    # The target carries the workspace's full name, the regions only its
    # number.
    provider, queue = _FakeProvider(), _launch(pid=100, target="8")

    _frame(queue, provider, _window("1", pid=100), focused="8", tuicc_on="8", fullscreen_only=True,
           wm_config=WmConfigInfo(workspace_names=["1:I", "8:VIII"]))

    assert provider.calls == [("tile", "1", "8:VIII", None), ("focus_self", True, "1")]


def test_the_last_of_several_windows_is_next(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, target="1")
    _launch(pid=200, target="1", queue=queue)

    _frame(queue, provider, _window("1", pid=100), _window("2", pid=200))

    assert provider.calls == [("tile", "1", "1", None), ("tile", "2", "1", None), ("focus_self", False, "2")]


def test_window_that_goes_elsewhere_gets_its_turn_before_it_is_moved(procs):
    # Afterwards it would take switching workspaces.
    provider, queue = _FakeProvider(), _launch(pid=100, target="3")

    _frame(queue, provider, _window("1", pid=100), fullscreen_only=True)

    assert provider.calls == [("focus_in_passing", "1", True), ("tile", "1", "3", None), ("focus_self", True, None)]


def test_window_that_is_somewhere_else_already_is_not_given_a_turn(procs):
    # A rule of the WM's put it there.
    provider, queue = _FakeProvider(), _launch(pid=100, target="3")
    state = WMState(regions=[Region(id="1", name="1"), Region(id="3", name="3", windows=[_window("1", pid=100)])],
                    focused_region_id="1", self_region_id="1")

    process(queue, provider, state, 1.0, True, True)

    assert provider.calls == [("tile", "1", "3", None), ("focus_self", False, None)]


@pytest.mark.parametrize("target", ["1", "3"])
def test_nobody_is_next_while_the_user_is_somewhere_else(procs, target):
    # The turn would be taken from the window they are working in.
    provider, queue = _FakeProvider(), _launch(pid=100, target=target, known={"old"})
    old = _window("old", "firefox", pid=50, focused=True)

    _frame(queue, provider, old, _window("1", pid=100), focused="2", has_focus=False, had_focus=False)

    assert provider.calls == [("tile", "1", target, None)]


def test_nothing_happens_to_the_focus_while_no_window_comes(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, known={"old"})
    old = _window("old", "firefox", pid=50)

    kept = _frame(queue, provider, old, now=0.5)
    old.focused = True
    left = _frame(queue, provider, old, now=1.0, has_focus=False, had_focus=True)

    assert provider.calls == []
    assert kept.reclaimed_focus is left.reclaimed_focus is False
    assert kept.restored_regions == left.restored_regions == []


# ---------- how long to wait ----------

def test_slow_launch_is_waited_for(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, name="OnlyOffice")

    result = _frame(queue, provider, now=LAUNCH_TIMEOUT_SECONDS - 1)
    assert len(queue.entries) == 1
    assert result.failure_messages == []

    result = _frame(queue, provider, now=LAUNCH_TIMEOUT_SECONDS + 1)
    assert queue.entries == []
    assert result.failure_messages == ["OnlyOffice never opened a window (timed out)"]


def test_launch_that_has_exited_is_waited_for_a_little_longer(procs):
    # Something else may still open it: an app started over D-Bus.
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="papers")

    _frame(queue, provider, now=1.0)
    _frame(queue, provider, now=AFTER_EXIT_SECONDS)
    assert len(queue.entries) == 1

    result = _frame(queue, provider, now=1.0 + AFTER_EXIT_SECONDS + 1)
    assert queue.entries == []
    assert result.failure_messages == ["papers never opened a window (timed out)"]


def test_launch_whose_first_process_failed_goes_on_while_something_it_started_runs(procs):
    # A launcher script may exit with an error of its own after starting
    # the app.
    procs.exit_codes[100] = 1
    procs.left_behind.add(100)
    procs.launch_of[200] = 100
    provider, queue = _FakeProvider(), _launch(pid=100)

    result = _frame(queue, provider, now=30.0)
    assert result.failure_messages == []

    _frame(queue, provider, _window("1", pid=200), now=31.5)
    assert provider.asked("tile") == [("1", "3", None)]


def test_app_that_only_brought_up_its_open_window(procs):
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="spotify", name="Spotify", known={"old"})
    old = _window("old", "Spotify", pid=50)

    result = _frame(queue, provider, old, now=1.0)
    assert result.already_open == []  # it may yet open another one

    result = _frame(queue, provider, old, now=1.0 + ALREADY_OPEN_SECONDS + 0.1)
    assert result.already_open == [("Spotify", "1:I")]
    assert result.failure_messages == []
    assert queue.entries == []


def test_app_whose_open_window_is_in_the_scratchpad(procs):
    procs.exit_codes[100] = 0
    spotify = _window("1", "spotify", pid=50)
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="spotify", known={"1"}, name="Spotify")

    _frame(queue, provider, parked=[spotify], now=1.0)
    result = _frame(queue, provider, parked=[spotify], now=1.0 + ALREADY_OPEN_SECONDS + 0.1)

    assert result.already_open == [("Spotify", None)]


def test_app_that_reports_its_open_window_as_an_error(procs):
    procs.exit_codes[100] = 1
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="spotify", name="Spotify", known={"old"})

    result = _frame(queue, provider, _window("old", "Spotify", pid=50))

    assert result.already_open == [("Spotify", "1:I")]
    assert result.failure_messages == []


def test_entry_is_done_a_while_after_its_last_window(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)
    first, second = _window("1", pid=100), _window("2", pid=100)

    _frame(queue, provider, first, now=1.0)
    _frame(queue, provider, first, second, now=5.0)
    _frame(queue, provider, first, second, now=5.0 + SETTLE_SECONDS - 0.1)
    assert len(queue.entries) == 1

    result = _frame(queue, provider, first, second, now=5.0 + SETTLE_SECONDS + 0.1)
    assert queue.entries == []
    assert result.failure_messages == []


def test_slow_updater_that_has_closed_its_window_is_waited_for(procs):
    procs.launch_of[200] = 100
    provider, queue = _FakeProvider(), _launch(pid=100)

    _frame(queue, provider, _window("1", "updater", pid=100), now=1.0)
    _frame(queue, provider, now=20.0)
    _frame(queue, provider, _window("2", "discord", pid=200), now=30.0)

    assert provider.asked("tile") == [("1", "3", None), ("2", "3", None)]


def test_updater_that_never_starts_the_app_is_given_up_on(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)

    _frame(queue, provider, _window("1", "updater", pid=100), now=1.0)
    _frame(queue, provider, now=LAUNCH_TIMEOUT_SECONDS - 1)
    assert len(queue.entries) == 1

    _frame(queue, provider, now=LAUNCH_TIMEOUT_SECONDS + 1)
    assert queue.entries == []


def test_app_the_user_closed_right_away_is_not_waited_for(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)

    _frame(queue, provider, _window("1", pid=100), now=1.0)
    procs.exit_codes[100] = 0
    _frame(queue, provider, now=1.0 + SETTLE_SECONDS + 1)

    assert queue.entries == []


def test_claimed_windows_are_forgotten_only_once_the_queue_is_empty(procs):
    provider, queue = _FakeProvider(), _launch(pid=100)
    _launch(pid=101, queue=queue)

    _frame(queue, provider, _window("1", pid=100), now=1.0)
    _frame(queue, provider, _window("1", pid=100), now=10.0)
    assert [e["pid"] for e in queue.entries] == [101]
    assert queue.claimed_ids == {"1"}

    _frame(queue, provider, _window("1", pid=100), now=LAUNCH_TIMEOUT_SECONDS + 1)
    assert queue.entries == []
    assert queue.claimed_ids == set()


def test_what_is_still_running_is_checked_once_a_second(procs, monkeypatch):
    # It means going through every process there is.
    procs.exit_codes[100] = 0
    procs.left_behind.add(100)
    checked_at = []
    monkeypatch.setattr(procs, "launch_is_running", lambda *a: checked_at.append(now) or True)
    provider, queue = _FakeProvider(), _launch(pid=100)

    for now in (1.0, 1.05, 1.5, 1.95, 2.05, 2.5, 3.1):
        _frame(queue, provider, now=now)

    assert checked_at == [1.0, 2.05, 3.1]


# ---------- needs_fast_polling ----------

def test_needs_fast_polling_right_after_a_launch_and_after_each_window(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, now=0.0)
    assert needs_fast_polling(queue, now=FAST_POLL_SECONDS - 0.1)
    assert not needs_fast_polling(queue, now=FAST_POLL_SECONDS + 0.1)

    _frame(queue, provider, _window("1", pid=100), now=20.0)
    assert needs_fast_polling(queue, now=20.0 + FAST_POLL_SECONDS - 0.1)


def test_needs_fast_polling_not_with_an_empty_queue():
    assert not needs_fast_polling(PendingMovesQueue(), now=0.0)


# ---------- pids the WM doesn't report ----------

def test_missing_pid_is_looked_up_for_a_new_window(procs):
    # i3's tree has no pid. Without one there's no telling where a window
    # comes from, and the name here is no help either.
    provider, queue = _FakeProvider(resolved_pids={"2": 100}), _launch(pid=100, app_id="blanket", known={"1"})

    _frame(queue, provider, _window("1"), _window("2", "python3"))

    assert provider.asked("tile") == [("2", "3", None)]


def test_missing_pid_is_looked_up_once_and_only_where_it_matters(procs):
    # Every lookup is a round trip to the X server.
    provider = _FakeProvider(resolved_pids={"new": 500, "old": 50})
    queue = _launch(pid=100, app_id="firefox", known={"old"})

    for now in (1.0, 1.1, 1.2):
        _frame(queue, provider, _window("old"), _window("new"), _window("native", pid=501), now=now)

    assert provider.asked("resolve_pid") == [("new",)]


def test_missing_pid_of_a_window_already_given_out_is_of_no_interest(procs):
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _launch(pid=100)

    for now in (1.0, 1.1, 1.2):
        _frame(queue, provider, _window("1"), now=now)

    assert provider.asked("resolve_pid") == [("1",)]


def test_missing_pid_is_asked_for_again_until_it_is_known(procs):
    provider, queue = _FakeProvider(), _launch(pid=100, app_id="blanket")

    _frame(queue, provider, _window("1", "python3"), now=1.0)
    provider.resolved_pids["1"] = 100
    _frame(queue, provider, _window("1", "python3"), now=1.1)

    assert provider.asked("tile") == [("1", "3", None)]


# ---------- exit codes, with real processes ----------

def _let_subprocess_exit(seconds=0.3):
    """A fixed wait for a trivial `sh -c 'exit N'` to have exited.
    Deliberately never proc.poll()/proc.wait(): either would collect the
    exit code _track_exit() is meant to, and there's only one to have.
    """
    time.sleep(seconds)


def test_failed_launch_is_reported_at_once():
    proc = subprocess.Popen(["sh", "-c", "exit 7"], start_new_session=True)
    _let_subprocess_exit()
    provider, queue = _FakeProvider(), _launch(process=proc, app_id="firefox", name="Firefox")

    result = _frame(queue, provider, now=0.5)

    assert result.failure_messages == ["Firefox exited (code 7)"]
    assert queue.entries == []


def test_failure_message_points_at_the_log(tmp_path):
    proc = subprocess.Popen(["sh", "-c", "exit 1"], start_new_session=True)
    _let_subprocess_exit()
    queue = _launch(process=proc, app_id="obsidian", log_path=tmp_path / "launcher_obsidian_123.log")

    result = _frame(queue, _FakeProvider(), now=0.5)

    assert result.failure_messages == ["obsidian exited (code 1) — see launcher_obsidian_123.log"]


def test_running_launch_is_left_alone():
    proc = subprocess.Popen(["sleep", "5"], start_new_session=True)
    try:
        queue = _launch(process=proc)

        result = _frame(queue, _FakeProvider(), now=0.5)

        assert len(queue.entries) == 1
        assert queue.entries[0]["process"].returncode is None
        assert result.failure_messages == []
    finally:
        proc.kill()
        proc.wait()


def test_launch_is_not_over_while_a_child_it_left_behind_is_running():
    # The child tells its pid through the pipe, so the shell has
    # certainly started it by the time we look.
    proc = subprocess.Popen(["sh", "-c", "sleep 5 >/dev/null & echo $!; exit 3"], stdout=subprocess.PIPE, start_new_session=True)
    child = int(proc.stdout.readline())
    _let_subprocess_exit()
    try:
        queue = _launch(process=proc)

        result = _frame(queue, _FakeProvider(), now=0.5)
        assert queue.entries[0]["process"].returncode == 3
        assert result.failure_messages == []
    finally:
        os.kill(child, 9)
        proc.stdout.close()
    _let_subprocess_exit()

    result = _frame(queue, _FakeProvider(), now=2.0)
    assert result.failure_messages == ["kitty exited (code 3)"]


def test_exit_code_is_not_lost_when_another_command_runs_meanwhile():
    # tuicc's workers start one several times a second, and with each
    # Python collects the exit codes of all children nobody holds on to.
    queue = _launch(process=spawn_detached(["sh", "-c", "exit 3"]))
    os.waitid(os.P_PID, queue.entries[0]["pid"], os.WEXITED | os.WNOWAIT)  # only waits, collects nothing
    subprocess.run(["true"])

    result = _frame(queue, _FakeProvider(), now=0.5)

    assert result.failure_messages == ["kitty exited (code 3)"]


# ---------- windows of a saved layout ----------

def test_window_of_a_saved_layout_is_reported_with_its_slot(procs):
    slot = Slot("kitty", "3")
    provider, queue = _FakeProvider(), _restore(slot)

    result = _frame(queue, provider, _window("1", pid=100))

    assert provider.asked("tile") == [("1", "3", None)]
    assert (result.slot_windows, result.slot_extras) == ([(slot, "1")], [])


@pytest.mark.parametrize("floats_already", [False, True])
def test_floating_window_of_a_saved_layout_goes_back_to_its_place(procs, floats_already):
    provider, queue = _FakeProvider(), _restore(Slot("kitty", "3", rect=(0.1, 0.2, 0.3, 0.4)))

    _frame(queue, provider, _window("1", pid=100, floating=floats_already))

    assert provider.asked("float") == [("1", "3", (0.1, 0.2, 0.3, 0.4))]


def test_further_windows_of_a_saved_layout_are_reported_but_not_dialogs(procs):
    slot = Slot("kitty", "3")
    provider, queue = _FakeProvider(), _restore(slot)
    first = _window("1", pid=100)
    _frame(queue, provider, first)

    result = _frame(queue, provider, first, _window("2", pid=100), _window("3", pid=100, floating=True), now=2.0)

    assert (result.slot_windows, result.slot_extras) == ([], [(slot, "2")])


def test_window_of_a_saved_layout_that_never_comes_is_no_toast_of_its_own(procs):
    # The layout has one closing message for all of them.
    slot = Slot("kitty", "3")
    procs.exit_codes[100] = 3
    provider, queue = _FakeProvider(), _restore(slot)

    result = _frame(queue, provider)

    assert result.failure_messages == []
    assert result.slot_failures == [(slot, "kitty exited (code 3)")]


def test_app_of_a_saved_layout_that_was_open_already(procs):
    slot = Slot("kitty", "3")
    procs.exit_codes[100] = 0
    provider, queue = _FakeProvider(), _restore(slot, known={"old"})

    _frame(queue, provider, _window("old", pid=50), now=1.0)
    result = _frame(queue, provider, _window("old", pid=50), now=1.0 + ALREADY_OPEN_SECONDS + 1)

    assert result.already_open == []
    assert result.slot_failures == [(slot, None)]


# ---------- launch_slot ----------

def _launch_slot(slot, provider=None, app=("Kitty", "kitty --single", "kitty"), directory=None, queue=None):
    return launch_slot(queue or PendingMovesQueue(), provider or _FakeProvider(), slot, app, {"kitty", "Kitty-ID"}, directory, {"old"}, 10.0)


@pytest.fixture
def spawned(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(pending_moves, "SPAWN_LOG_DIR", tmp_path)
    monkeypatch.setattr(pending_moves, "spawn_detached", lambda argv, **kwargs: calls.append((argv, kwargs)) or _Launched(os.getpid()))
    return calls


def test_launch_slot_starts_the_app_and_waits_for_its_window(spawned):
    provider, queue, slot = _FakeProvider(), PendingMovesQueue(), Slot("kitty", "3")

    assert _launch_slot(slot, provider, queue=queue) is None

    argv, options = spawned[0]
    assert argv == ["kitty", "--single"]
    assert options["log_path"].name.startswith("winrestore_kitty_")
    assert options["env"] == {"TUICC_LAUNCH": options["log_path"].name}
    entry = queue.entries[0]
    assert (entry["slot"], entry["target_region"], entry["mode"], entry["known_ids"]) == (slot, "3", "tiled", {"old"})
    assert entry["window_names"] == slot.names == {"kitty", "kitty-id"}
    assert provider.asked("no_focus") == [(os.getpid(),)]


def test_launch_slot_passes_what_to_open_like_a_file_manager(spawned):
    _launch_slot(Slot("kitty", "3", open="~/my notes"))

    assert spawned[0][0] == ["kitty", "--single", os.path.expanduser("~/my notes")]


@pytest.mark.parametrize("saved, wanted_by_app, used", [("/saved", "/app", "/saved"), (None, "/app", "/app"), (None, None, None)])
def test_launch_slot_starts_in_the_saved_folder(spawned, saved, wanted_by_app, used):
    _launch_slot(Slot("kitty", "3", directory=saved), directory=wanted_by_app)

    assert spawned[0][1]["cwd"] == used


def test_launch_slot_says_when_the_app_cannot_be_started(monkeypatch):
    monkeypatch.setattr(pending_moves, "spawn_detached", lambda *a, **k: None)
    provider, queue = _FakeProvider(), PendingMovesQueue()

    assert _launch_slot(Slot("kitty", "3"), provider, queue=queue).startswith("Kitty could not be started — see winrestore_kitty_")
    assert queue.entries == [] and provider.calls == []
