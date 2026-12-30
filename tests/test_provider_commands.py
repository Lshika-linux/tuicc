"""Tests for Provider.focus_region / focus_window / move_window_to_region
across both sway and i3 — using a fake connection that just records the
command string, so no live WM is needed.

copy_to_clipboard() is different — it shells out to a real external CLI
tool (wl-copy / xclip), not conn.command() — tested by monkeypatching
subprocess.run directly, same pattern control.py's own probe_state
tests already use for the identical class of external-tool boundary.
"""

import os
import subprocess

import pytest
from i3ipc import Con

import tuicc.providers.sway as sway_module
import tuicc.providers.i3 as i3_module
from tuicc.providers.base import Provider
from tuicc.providers.sway import SwayProvider, MARK_PREFIX as SWAY_MARK_PREFIX
from tuicc.providers.i3 import I3Provider, MARK_PREFIX as I3_MARK_PREFIX


class _FakeConfigReply:
    def __init__(self, config):
        self.config = config


class _FakeCommandReply:
    def __init__(self, success):
        self.success = success


class FakeConnection:
    def __init__(self, tree=None, config_text=None, command_results=None):
        self.commands = []
        self._tree = tree
        self._config_text = config_text
        # Popped in call order, one bool (success) per .command() call —
        # only the set_container_layout-related tests care about this at
        # all (every other test here never inspects .command()'s own
        # return value). Runs out -> defaults to success=True, so the
        # overwhelming majority of tests need never pass this.
        self._command_results = list(command_results) if command_results is not None else None

    def command(self, cmd):
        self.commands.append(cmd)
        success = self._command_results.pop(0) if self._command_results else True
        return [_FakeCommandReply(success)]

    def get_tree(self):
        return self._tree

    def get_config(self):
        return _FakeConfigReply(self._config_text)


def test_sway_move_window_to_region():
    conn = FakeConnection()
    provider = SwayProvider(conn=conn)

    provider.move_window_to_region("42", "3")

    assert conn.commands == ["[con_id=42] move container to workspace number 3"]


def test_sway_focus_region():
    conn = FakeConnection()
    provider = SwayProvider(conn=conn)

    provider.focus_region("3")

    assert conn.commands == ["workspace 3"]


def test_sway_focus_window():
    conn = FakeConnection()
    provider = SwayProvider(conn=conn)

    provider.focus_window("42")

    assert conn.commands == ["[con_id=42] focus"]


def test_i3_move_window_to_region():
    conn = FakeConnection(tree=_tree_with_workspace(3, []))
    provider = I3Provider(conn=conn)

    provider.move_window_to_region("42", "3")

    assert conn.commands == ["[con_id=42] move container to workspace number 3"]


def test_i3_focus_region_uses_number_prefix():
    """i3's focus_region deliberately differs from sway's: 'workspace N'
    can create a new, separate workspace if a named workspace happens
    to share that number as a prefix (e.g. "3: web"). 'workspace number
    N' matches by numeric id regardless of any trailing name.
    """
    conn = FakeConnection()
    provider = I3Provider(conn=conn)

    provider.focus_region("3")

    assert conn.commands == ["workspace number 3"]


def test_i3_focus_window():
    conn = FakeConnection()
    provider = I3Provider(conn=conn)

    provider.focus_window("42")

    assert conn.commands == ["[con_id=42] focus"]


def test_sway_mark_self():
    import os
    conn = FakeConnection()
    provider = SwayProvider(conn=conn)

    provider.mark_self()

    assert conn.commands == [f"mark --add _tuicc_self_{os.getpid()}"]


def test_i3_mark_self():
    import os
    conn = FakeConnection()
    provider = I3Provider(conn=conn)

    provider.mark_self()

    assert conn.commands == [f"mark --add _tuicc_self_{os.getpid()}"]


# ---------- mark_self() with an app_id ----------

ANOTHER_PROCESS = 999999999
OWN_MARK = f"_tuicc_self_{os.getpid()}"


@pytest.fixture(params=["sway", "i3"])
def wm(request):
    return request.param


@pytest.fixture
def mark_self(wm, monkeypatch):
    """Runs mark_self("tuicc_scratch") with these windows open, a tuple
    (id, app, process, marks) each, and returns the commands."""
    provider_class, name = {"sway": (SwayProvider, "app_id"), "i3": (I3Provider, "window_class")}[wm]

    def run(*windows):
        monkeypatch.setattr(i3_module, "_x11_pid_for_window", {id_: pid for id_, _app, pid, _marks in windows}.get)
        conn = FakeConnection(tree=_tree_with_workspace(1, [
            _window_node(id_, **{name: app}) | {"pid": pid, "window": id_, "marks": marks}
            for id_, app, pid, marks in windows
        ]))
        provider_class(conn=conn).mark_self("tuicc_scratch")
        return conn.commands

    return run


def test_mark_self_picks_the_window_it_runs_in(mark_self):
    assert mark_self(
        (50, "tuicc_scratch", ANOTHER_PROCESS, []),
        (51, "kitty", os.getpid(), []),
        (52, "tuicc_scratch", os.getpid(), []),
        (53, "tuicc_scratch", ANOTHER_PROCESS, []),
    ) == [f"[con_id=52] mark --add {OWN_MARK}"]


def test_mark_self_leaves_another_tuiccs_window_alone(mark_self):
    # One process with several windows, like footclient's server.
    assert mark_self(
        (50, "tuicc_scratch", os.getpid(), [f"_tuicc_self_{ANOTHER_PROCESS}"]),
        (51, "tuicc_scratch", os.getpid(), ["m"]),
    ) == [f"[con_id=51] mark --add {OWN_MARK}"]


@pytest.mark.parametrize("pid", [ANOTHER_PROCESS, None])
def test_mark_self_goes_by_the_app_id_if_no_process_tells(wm, mark_self, pid):
    criterion = {"sway": "app_id", "i3": "class"}[wm]

    assert mark_self((50, "tuicc_scratch", pid, [])) == [f'[{criterion}="tuicc_scratch"] mark --add {OWN_MARK}']


def test_sway_mark_self_finds_an_x11_terminal():
    # Under XWayland a window has a class and no app_id.
    terminal = _window_node(50, window_class="tuicc_scratch") | {"pid": os.getpid()}
    conn = FakeConnection(tree=_tree_with_workspace(1, [terminal]))

    SwayProvider(conn=conn).mark_self("tuicc_scratch")

    assert conn.commands == [f"[con_id=50] mark --add {OWN_MARK}"]


def test_sway_dismiss_self():
    import os
    conn = FakeConnection(tree=_tree_with_workspace(1, []))
    provider = SwayProvider(conn=conn)
    provider.mark_self("tuicc_scratch")
    conn.commands.clear()

    provider.dismiss_self()

    assert conn.commands == [f"[con_mark=_tuicc_self_{os.getpid()}] move scratchpad"]


def test_sway_dismiss_self_does_nothing_after_a_focus_based_mark():
    # Without self_app_id the mark lands on whatever was focused at
    # startup, often the user's own terminal: hiding it would send that
    # window to the scratchpad, so dismiss_self() leaves it alone.
    conn = FakeConnection()
    provider = SwayProvider(conn=conn)
    provider.mark_self(None)
    conn.commands.clear()

    provider.dismiss_self()

    assert conn.commands == []
    assert provider.can_hide_self() is False


def test_i3_dismiss_self():
    import os
    conn = FakeConnection(tree=_tree_with_workspace(1, []))
    provider = I3Provider(conn=conn)
    provider.mark_self("tuicc_scratch")
    conn.commands.clear()

    provider.dismiss_self()

    assert conn.commands == [f"[con_mark=_tuicc_self_{os.getpid()}] move scratchpad"]


def test_i3_dismiss_self_does_nothing_after_a_focus_based_mark():
    # Without self_app_id the mark lands on whatever was focused at
    # startup, often the user's own terminal: hiding it would send that
    # window to the scratchpad, so dismiss_self() leaves it alone.
    conn = FakeConnection()
    provider = I3Provider(conn=conn)
    provider.mark_self(None)
    conn.commands.clear()

    provider.dismiss_self()

    assert conn.commands == []
    assert provider.can_hide_self() is False


OWN_WINDOW = f"[con_mark=_tuicc_self_{os.getpid()}]"


@pytest.mark.parametrize("provider_class", [SwayProvider, I3Provider])
@pytest.mark.parametrize("fullscreen, next_window, command", [
    (False, None, f"{OWN_WINDOW} focus"),
    (True, None, f"{OWN_WINDOW} focus, fullscreen enable"),
    (False, "42", f"[con_id=42] focus; {OWN_WINDOW} focus"),
    (True, "42", f"{OWN_WINDOW} fullscreen disable; [con_id=42] focus; {OWN_WINDOW} focus, fullscreen enable"),
])
def test_focus_self(provider_class, fullscreen, next_window, command):
    # One command in any case: the WM shows and announces only what comes
    # of all of it.
    conn = FakeConnection()

    provider_class(conn=conn).focus_self(fullscreen=fullscreen, next_window=next_window)

    assert conn.commands == [command]


@pytest.mark.parametrize("fullscreen, command", [
    (False, f"[con_id=42] floating enable; [con_id=42] focus; {OWN_WINDOW} focus"),
    (True, f"[con_id=42] floating enable; {OWN_WINDOW} fullscreen disable; [con_id=42] focus; "
           f"{OWN_WINDOW} focus, fullscreen enable"),
])
def test_sway_focus_in_passing(fullscreen, command):
    # It floats first of all: the window gets no size as a tile that way,
    # which it could answer after it has been given one as a floating
    # window.
    conn = FakeConnection()

    SwayProvider(conn=conn).focus_in_passing("42", fullscreen=fullscreen)

    assert conn.commands == [command]


def test_i3_focus_in_passing_sends_nothing():
    # A window that is moved to a workspace is first in line there anyway.
    conn = FakeConnection()

    I3Provider(conn=conn).focus_in_passing("42", fullscreen=True)

    assert conn.commands == []


def test_sway_no_focus_next_window():
    conn = FakeConnection()
    provider = SwayProvider(conn=conn)

    provider.no_focus_next_window(4242)

    assert conn.commands == ["for_window [pid=4242] no_focus"]


def test_i3_no_focus_next_window_sends_nothing():
    # i3 knows no_focus only as a line of its config file and rejects it
    # as a command.
    conn = FakeConnection()
    provider = I3Provider(conn=conn)

    provider.no_focus_next_window(4242)

    assert conn.commands == []


def test_sway_close_window():
    conn = FakeConnection()
    provider = SwayProvider(conn=conn)

    provider.close_window("42")

    assert conn.commands == ["[con_id=42] kill"]


def test_i3_close_window():
    conn = FakeConnection()
    provider = I3Provider(conn=conn)

    provider.close_window("42")

    assert conn.commands == ["[con_id=42] kill"]


# ---------- copy_to_clipboard ----------

def test_sway_copy_to_clipboard_uses_wl_copy(monkeypatch):
    calls = []

    def _run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("input")))
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(sway_module.subprocess, "run", _run)
    provider = SwayProvider(conn=FakeConnection())

    result = provider.copy_to_clipboard("hello")

    assert calls == [(["wl-copy"], b"hello")]
    assert result is True


def test_sway_copy_to_clipboard_missing_binary_returns_false(monkeypatch):
    def _raise(cmd, **kwargs):
        raise FileNotFoundError("wl-copy not found")

    monkeypatch.setattr(sway_module.subprocess, "run", _raise)
    provider = SwayProvider(conn=FakeConnection())

    assert provider.copy_to_clipboard("hello") is False


def test_sway_copy_to_clipboard_nonzero_exit_returns_false(monkeypatch):
    def _run(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(sway_module.subprocess, "run", _run)
    provider = SwayProvider(conn=FakeConnection())

    assert provider.copy_to_clipboard("hello") is False


def test_i3_copy_to_clipboard_uses_xclip(monkeypatch):
    calls = []

    def _run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("input")))
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(i3_module.subprocess, "run", _run)
    provider = I3Provider(conn=FakeConnection())

    result = provider.copy_to_clipboard("hello")

    assert calls == [(["xclip", "-selection", "clipboard"], b"hello")]
    assert result is True


def test_i3_copy_to_clipboard_missing_binary_returns_false(monkeypatch):
    def _raise(cmd, **kwargs):
        raise FileNotFoundError("xclip not found")

    monkeypatch.setattr(i3_module.subprocess, "run", _raise)
    provider = I3Provider(conn=FakeConnection())

    assert provider.copy_to_clipboard("hello") is False


# ---------- cleanup_stale_self_marks ----------

def _sway_tree_with_leaf(marks=(), pid=None, id_=99):
    return Con({
        "id": 1, "type": "root",
        "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
        "nodes": [{
            "id": 2, "type": "workspace", "num": 1, "name": "1",
            "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
            "floating_nodes": [],
            "nodes": [{
                "id": id_, "type": "con", "app_id": "kitty", "name": "w",
                "focused": False, "marks": list(marks), "pid": pid,
                "rect": {"x": 0, "y": 0, "width": 500, "height": 800},
            }],
        }],
    }, None, None)


def test_sway_cleanup_stale_self_marks_unmarks_the_wrong_window():
    # The actual live bug: mark_self()'s focus-race fallback left a
    # stale mark (embedded pid 111, some earlier/dead tuicc process) on
    # an unrelated window (real pid 9219) — cleanup_stale_self_marks()
    # is what's supposed to strip exactly this.
    tree = _sway_tree_with_leaf(marks=[f"{SWAY_MARK_PREFIX}111"], pid=9219, id_=50)
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    provider.cleanup_stale_self_marks()

    assert conn.commands == [f"[con_id=50] unmark {SWAY_MARK_PREFIX}111"]


def test_sway_cleanup_stale_self_marks_leaves_a_legitimate_mark_alone():
    tree = _sway_tree_with_leaf(marks=[f"{SWAY_MARK_PREFIX}111"], pid=111, id_=51)
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    provider.cleanup_stale_self_marks()

    assert conn.commands == []


def _i3_tree_with_leaf(marks=(), window=None, id_=99):
    return Con({
        "id": 1, "type": "root",
        "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
        "nodes": [{
            "id": 2, "type": "workspace", "num": 1, "name": "1",
            "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
            "floating_nodes": [],
            "nodes": [{
                "id": id_, "type": "con", "app_id": None, "window_class": "XTerm",
                "name": "w", "focused": False, "marks": list(marks), "window": window,
                "rect": {"x": 0, "y": 0, "width": 500, "height": 800},
            }],
        }],
    }, None, None)


def test_i3_cleanup_stale_self_marks_unmarks_the_wrong_window(monkeypatch):
    monkeypatch.setattr(i3_module, "_x11_pid_for_window", lambda xid: 9219)
    tree = _i3_tree_with_leaf(marks=[f"{I3_MARK_PREFIX}111"], window=555, id_=50)
    conn = FakeConnection(tree=tree)
    provider = I3Provider(conn=conn)

    provider.cleanup_stale_self_marks()

    assert conn.commands == [f"[con_id=50] unmark {I3_MARK_PREFIX}111"]


def test_i3_cleanup_stale_self_marks_leaves_a_legitimate_mark_alone(monkeypatch):
    monkeypatch.setattr(i3_module, "_x11_pid_for_window", lambda xid: 111)
    tree = _i3_tree_with_leaf(marks=[f"{I3_MARK_PREFIX}111"], window=555, id_=51)
    conn = FakeConnection(tree=tree)
    provider = I3Provider(conn=conn)

    provider.cleanup_stale_self_marks()

    assert conn.commands == []


# ---------- wm_config() ----------
# wm_config_parser.py's own test file covers the parsing logic
# thoroughly — these two just confirm each provider's wm_config()
# actually delegates to get_wm_config(self.conn), same "thin
# IPC-issuing wrapper around a pure/shared function" shape as
# cleanup_stale_self_marks()/_stale_self_marks() above.

def test_sway_wm_config_delegates_to_get_config():
    conn = FakeConnection(config_text="bindsym Mod4+1 workspace number 1")
    provider = SwayProvider(conn=conn)

    result = provider.wm_config()

    assert result.workspace_names == ["1"]


def test_i3_wm_config_delegates_to_get_config():
    conn = FakeConnection(config_text='for_window [class="Discord"] move container to workspace chat')
    provider = I3Provider(conn=conn)

    result = provider.wm_config()

    assert result.routing_rules == {"Discord": "chat"}


# ---------- get_tiled_tree / set_container_layout ----------
# See CLAUDE/NOTES/design-decisions.md#append-layout-doesnt-exist-on-sway.

def _tree_with_workspace(num, nodes, floating_nodes=()):
    return Con({
        "id": 1, "type": "root",
        "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
        "nodes": [{
            "id": 2, "type": "workspace", "num": num, "name": str(num),
            "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
            "floating_nodes": list(floating_nodes),
            "nodes": list(nodes),
        }],
    }, None, None)


def _window_node(id_, app_id=None, window_class=None):
    # window_class must be nested under window_properties.class — i3ipc's
    # own Con parser only ever reads it from there (confirmed against
    # its real source), never from a flat top-level "window_class" key.
    node = {
        "id": id_, "type": "con", "app_id": app_id,
        "name": "w", "focused": False, "marks": [], "pid": None,
        "rect": {"x": 0, "y": 0, "width": 500, "height": 800}, "nodes": [], "floating_nodes": [],
    }
    if window_class is not None:
        node["window_properties"] = {"class": window_class}
    return node


def test_sway_get_tiled_tree_walks_the_real_workspace():
    tree = _tree_with_workspace(3, [_window_node(50, app_id="firefox")])
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    assert provider.get_tiled_tree("3") == {"type": "window", "app_id": "firefox"}


def test_sway_get_tiled_tree_accepts_an_already_resolved_region_id():
    # Regression: loop_state.focus_id (main.py) isn't always guaranteed
    # bare — see bare_workspace_id()'s own docstring for the real bug
    # this covers. workspace.num stays the bare "3" regardless of the
    # workspace's own real "3:III" name (independent fields on the wire).
    tree = Con({
        "id": 1, "type": "root",
        "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
        "nodes": [{
            "id": 2, "type": "workspace", "num": 3, "name": "3:III",
            "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
            "floating_nodes": [], "nodes": [_window_node(50, app_id="firefox")],
        }],
    }, None, None)
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    assert provider.get_tiled_tree("3:III") == {"type": "window", "app_id": "firefox"}


def test_sway_get_tiled_tree_none_for_unknown_region():
    tree = _tree_with_workspace(3, [_window_node(50, app_id="firefox")])
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    assert provider.get_tiled_tree("9") is None


def test_i3_get_tiled_tree_walks_the_real_workspace():
    tree = _tree_with_workspace(3, [_window_node(50, window_class="Firefox")])
    conn = FakeConnection(tree=tree)
    provider = I3Provider(conn=conn)

    assert provider.get_tiled_tree("3") == {"type": "window", "app_id": "Firefox"}


def _tree_with_group(member_id, wrapper_id, layout):
    # Simulates the tree AFTER "[con_id=<member_id>] layout <layout>"
    # already ran — set_container_layout()'s own job is just reading
    # this back, not building it (see tiled_tree.py's dedicated tests
    # for the pure read-back logic itself). Providers only need to
    # confirm they delegate to it correctly with the right conn.
    return Con({
        "id": 1, "type": "root",
        "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
        "nodes": [{
            "id": wrapper_id, "type": "con", "layout": layout,
            "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
            "floating_nodes": [],
            "nodes": [_window_node(member_id, app_id="firefox")],
        }],
    }, None, None)


def test_sway_set_container_layout_delegates_to_tiled_tree():
    tree = _tree_with_group(member_id=3, wrapper_id=2, layout="tabbed")
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    result = provider.set_container_layout("3", "tabbed")

    assert result == "2"
    assert conn.commands == ["[con_id=3] layout tabbed"]


def test_sway_set_container_layout_translates_stacked_keyword():
    tree = _tree_with_group(member_id=3, wrapper_id=2, layout="stacked")
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    provider.set_container_layout("3", "stacked")

    assert conn.commands == ["[con_id=3] layout stacking"]


def test_sway_set_container_layout_returns_none_on_failure():
    conn = FakeConnection(command_results=[False], tree=_tree_with_group(3, 2, "tabbed"))
    provider = SwayProvider(conn=conn)

    assert provider.set_container_layout("3", "tabbed") is None


def test_i3_set_container_layout_delegates_to_tiled_tree():
    tree = _tree_with_group(member_id=3, wrapper_id=2, layout="tabbed")
    conn = FakeConnection(tree=tree)
    provider = I3Provider(conn=conn)

    result = provider.set_container_layout("3", "tabbed")

    assert result == "2"
    assert conn.commands == ["[con_id=3] layout tabbed"]


def _group_node(id_, layout, member_ids):
    return {
        "id": id_, "type": "con", "layout": layout,
        "rect": {"x": 0, "y": 0, "width": 500, "height": 800},
        "floating_nodes": [],
        "nodes": [_window_node(m, app_id="firefox") for m in member_ids],
    }


def test_sway_list_container_groups_walks_the_real_workspace():
    tree = _tree_with_workspace(3, [_group_node(10, "stacked", [11, 12])])
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    assert provider.list_container_groups("3") == [{"label": "S1", "container_id": "10"}]


def test_sway_list_container_groups_accepts_an_already_resolved_region_id():
    tree = _tree_with_workspace(3, [_group_node(10, "stacked", [11, 12])])
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    assert provider.list_container_groups("3:III") == [{"label": "S1", "container_id": "10"}]


def test_sway_list_container_groups_empty_for_unknown_region():
    tree = _tree_with_workspace(3, [_group_node(10, "stacked", [11, 12])])
    conn = FakeConnection(tree=tree)
    provider = SwayProvider(conn=conn)

    assert provider.list_container_groups("9") == []


def test_i3_list_container_groups_walks_the_real_workspace():
    tree = _tree_with_workspace(3, [_group_node(10, "tabbed", [11, 12])])
    conn = FakeConnection(tree=tree)
    provider = I3Provider(conn=conn)

    assert provider.list_container_groups("3") == [{"label": "T1", "container_id": "10"}]


def test_sway_move_window_to_group_delegates_to_tiled_tree():
    conn = FakeConnection()
    provider = SwayProvider(conn=conn)

    result = provider.move_window_to_group("10", "20")

    assert result is True
    assert len(conn.commands) == 3
    assert conn.commands[0].startswith("[con_id=20] mark --add ")
    assert conn.commands[1].startswith("[con_id=10] floating disable, move window to mark ")


def test_i3_move_window_to_group_delegates_to_tiled_tree():
    conn = FakeConnection(tree=_tree_with_workspace(3, []))
    provider = I3Provider(conn=conn)

    result = provider.move_window_to_group("10", "20")

    assert result is True
    assert len(conn.commands) == 3


# ---------- set_floating_geometry / place_tiled ----------
# What they send in detail is window_placement.py's business and tested
# there.

@pytest.mark.parametrize("provider_class", [SwayProvider, I3Provider])
def test_set_floating_geometry_delegates_to_window_placement(provider_class):
    conn = FakeConnection(tree=_tree_with_workspace(3, [_window_node(50, app_id="firefox")]))

    provider_class(conn=conn).set_floating_geometry("50", "3:III", (0.25, 0.25, 0.5, 0.5))

    assert conn.commands[0].startswith("[con_id=50] floating enable")
    assert conn.commands[1].startswith("[con_id=50] resize set 500px 400px, move absolute position 250px 200px")


@pytest.mark.parametrize("provider_class", [SwayProvider, I3Provider])
def test_place_tiled_delegates_to_window_placement(provider_class):
    conn = FakeConnection(tree=_tree_with_group(50, 7, "stacked"))

    assert provider_class(conn=conn).place_tiled("50", "3:III", "stacked") == "7"
    assert conn.commands[0] == "[con_id=50] floating disable, move container to workspace number 3:III"


def test_place_tiled_defaults_to_a_plain_move():
    class _PlainProvider(SwayProvider):
        place_tiled = Provider.place_tiled

    conn = FakeConnection()

    assert _PlainProvider(conn=conn).place_tiled("50", "3", "stacked") is None
    assert conn.commands == ["[con_id=50] move container to workspace number 3"]


# ---------- i3: tuicc's fullscreen is lifted while windows move ----------
# See CLAUDE/NOTES/wm-quirks.md#i3-no-moves-under-fullscreen.

OWN_MARK = f"{I3_MARK_PREFIX}{os.getpid()}"
LIFT, RESTORE = f"[con_mark={OWN_MARK}] fullscreen disable", f"[con_mark={OWN_MARK}] fullscreen enable"

MOVES = {
    "move_window_to_region": lambda provider: provider.move_window_to_region("50", "3:III"),
    "set_floating_geometry": lambda provider: provider.set_floating_geometry("50", "3:III", (0.25, 0.25, 0.5, 0.5)),
    "place_tiled": lambda provider: provider.place_tiled("50", "3:III", "stacked"),
    "move_window_to_group": lambda provider: provider.move_window_to_group("50", "20"),
}


def _tree_with_tuicc(workspace=3, fullscreen=1, focused=True, mark=OWN_MARK):
    """Workspace 3 with a stack (id 20) and the new window 50; tuicc
    floats above the given workspace."""
    tuicc = {
        "id": 40, "type": "floating_con", "rect": {"x": 0, "y": 0, "width": 1000, "height": 800}, "marks": [],
        "nodes": [_window_node(41, window_class="tuicc") | {
            "marks": [mark], "focused": focused, "fullscreen_mode": fullscreen,
        }],
        "floating_nodes": [],
    }
    workspaces = [
        {
            "id": 10 + num, "type": "workspace", "num": num, "name": str(num), "layout": "splith",
            "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
            "nodes": [_group_node(20, "stacked", [21, 22]), _window_node(50)] if num == 3 else [],
            "floating_nodes": [tuicc] if num == workspace else [],
        }
        for num in (1, 3)
    ]
    return Con({
        "id": 1, "type": "root", "rect": {"x": 0, "y": 0, "width": 1000, "height": 800}, "nodes": workspaces,
    }, None, None)


@pytest.mark.parametrize("move", MOVES)
def test_i3_lifts_tuiccs_fullscreen_around_moves_on_its_workspace(move):
    conn = FakeConnection(tree=_tree_with_tuicc())

    MOVES[move](I3Provider(conn=conn))

    assert conn.commands[0] == LIFT
    assert conn.commands[-1] == RESTORE
    assert len(conn.commands) > 2
    assert conn.commands[1].startswith(("[con_id=50] ", "[con_id=20] mark "))


@pytest.mark.parametrize("move", MOVES)
@pytest.mark.parametrize("tuicc", [
    {"workspace": 1},
    {"focused": False},
    {"fullscreen": 0},
    {"mark": f"{I3_MARK_PREFIX}999999999"},  # another tuicc's window
], ids=["elsewhere", "not focused", "not fullscreen", "not ours"])
def test_i3_leaves_fullscreen_alone_where_it_blocks_nothing(tuicc, move):
    conn = FakeConnection(tree=_tree_with_tuicc(**tuicc))

    MOVES[move](I3Provider(conn=conn))

    assert conn.commands
    assert not [command for command in conn.commands if "fullscreen" in command]


def test_i3_puts_fullscreen_back_even_if_the_move_fails(monkeypatch):
    def fail(*args):
        raise ConnectionError

    monkeypatch.setattr(i3_module.window_placement, "place_tiled", fail)
    conn = FakeConnection(tree=_tree_with_tuicc())

    with pytest.raises(ConnectionError):
        I3Provider(conn=conn).place_tiled("50", "3")

    assert conn.commands == [LIFT, RESTORE]


def test_subscribe_changes_without_a_real_socket_reports_false():
    # FakeConnection has no socket_path, so no event thread is started
    # and tree_refresh falls back to re-reading every frame.
    assert SwayProvider(conn=FakeConnection()).subscribe_changes(lambda: None, lambda: None) is False
    assert I3Provider(conn=FakeConnection()).subscribe_changes(lambda: None, lambda: None) is False
