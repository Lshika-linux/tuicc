"""Tests for winrestore.py: what is saved, what a file may look like, and
how a saved layout becomes launches and then an arrangement again. No WM,
no processes: _Restore plays a provider and pending_moves.py. That the
real ones do the same is what dev-tools/launcher-live-test is for.
"""

import pytest

from tuicc import winrestore
from tuicc.model import Region, Window, WMState
from tuicc.pending_moves import PendingMovesResult
from tuicc.winrestore import (
    ARRANGE_WITHOUT_SECONDS,
    CLOSE_TIMEOUT_SECONDS,
    LAUNCH_INTERVAL_SECONDS,
    SAME_APP_PAUSE_SECONDS,
    RestoreState,
    advance,
    as_windows,
    capture_region,
    capture_session,
    keep_open,
    load_session,
    note_result,
    save_session,
)


def _window(id, app_id, floating=False, rect=(0, 0, 1, 1), pid=None):
    return Window(id=id, app_id=app_id, title="", focused=False, rect=rect, floating=floating, pid=pid)


class _FakeTreeProvider:
    def __init__(self, tiled_trees=None, pids=None):
        self.tiled_trees = tiled_trees or {}
        self.pids = pids or {}

    def get_tiled_tree(self, region_id):
        return self.tiled_trees.get(region_id)

    def resolve_pid(self, window_id):
        return self.pids.get(window_id)


# ---------- capture_region ----------

def test_capture_region_no_provider_falls_back_to_tiled_flat():
    region = Region(id="3", name="3", windows=[_window("a", "kitty")])

    entry = capture_region(region)

    assert entry == {"target_region": "3", "tiled_flat": [{"app_id": "kitty"}]}


def test_capture_region_uses_provider_tree_when_available():
    region = Region(id="3", name="3", windows=[_window("a", "kitty")])
    tree = {"type": "window", "app_id": "kitty", "window_id": "a"}
    provider = _FakeTreeProvider(tiled_trees={"3": tree})

    entry = capture_region(region, provider)

    assert entry == {"target_region": "3", "tiled": {"type": "window", "app_id": "kitty"}}
    assert "tiled_flat" not in entry


def test_capture_region_falls_back_when_provider_tree_is_none():
    region = Region(id="3", name="3", windows=[_window("a", "kitty")])
    provider = _FakeTreeProvider()  # no tree for "3"

    entry = capture_region(region, provider)

    assert entry == {"target_region": "3", "tiled_flat": [{"app_id": "kitty"}]}


def test_capture_region_floating_windows_always_flat():
    region = Region(id="3", name="3", windows=[
        _window("a", "kitty", floating=True, rect=(0.1, 0.1, 0.2, 0.2)),
    ])
    tree = {"type": "window", "app_id": "firefox"}  # irrelevant, no tiled windows here
    provider = _FakeTreeProvider(tiled_trees={"3": tree})

    entry = capture_region(region, provider)

    assert "tiled" not in entry  # get_tiled_tree() not even consulted — no tiled windows
    assert entry["floating"] == [{"app_id": "kitty", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}]


def test_capture_region_omits_empty_keys():
    # A region with ONLY tiled windows saves no "floating" key at all,
    # and vice versa — never an empty list/None placeholder.
    region = Region(id="3", name="3", windows=[_window("a", "kitty")])

    entry = capture_region(region)

    assert "floating" not in entry


# ---------- capture_session ----------

def test_capture_session_covers_every_region():
    state = WMState(regions=[
        Region(id="1", name="1", windows=[_window("a", "kitty")]),
        Region(id="2", name="2", windows=[_window("b", "kitty")]),
    ])

    entries = capture_session(state)

    assert [e["target_region"] for e in entries] == ["1", "2"]


def test_capture_session_skips_empty_regions():
    state = WMState(regions=[
        Region(id="1", name="1", windows=[_window("a", "kitty")]),
        Region(id="2", name="2", windows=[]),
    ])

    entries = capture_session(state)

    assert [e["target_region"] for e in entries] == ["1"]


def test_capture_session_empty_state_returns_empty_list():
    assert capture_session(WMState(regions=[])) == []


def test_capture_session_threads_provider_through_to_each_region():
    tree = {"type": "window", "app_id": "kitty", "window_id": "a"}
    provider = _FakeTreeProvider(tiled_trees={"1": tree})
    state = WMState(regions=[Region(id="1", name="1", windows=[_window("a", "kitty")])])

    entries = capture_session(state, provider)

    assert entries == [{"target_region": "1", "tiled": {"type": "window", "app_id": "kitty"}}]


# ---------- save_session / load_session ----------

def test_save_then_load_round_trips_entries(tmp_path):
    entries = [
        {"target_region": "5", "tiled_flat": [{"app_id": "kitty"}]},
        {"target_region": "9", "floating": [{"app_id": "kitty", "x": 0.35, "y": 0.15, "w": 0.3, "h": 0.4}]},
    ]
    path = tmp_path / "test_winrestore.toml"

    save_session(entries, path)
    loaded = load_session(path)

    assert loaded == entries


def test_save_session_creates_parent_directory(tmp_path):
    path = tmp_path / "nested" / "winrestore.toml"

    save_session([], path)

    assert path.exists()


def test_load_session_missing_region_key_returns_empty_list(tmp_path):
    path = tmp_path / "empty.toml"
    path.write_text("")

    assert load_session(path) == []


FLOATING_WITHOUT_ITS_PLACE = '[[region]]\ntarget_region = "1"\n[[region.floating]]\napp_id = "kitty"\nx = 0.1\n'


@pytest.mark.parametrize("content, reason", [
    (b'[[region]]\ntarget_region = "1', "Unterminated string"),
    (b'[[region]]\ntarget_region = "\xff"\n', "can't decode"),
    (b'[[region]]\n[[region.tiled_flat]]\napp_id = "kitty"\n', "target_region is missing"),
    (b'[[region]]\ntarget_region = "1"\n[[region.tiled_flat]]\nname = "kitty"\n', "app_id is missing"),
    (FLOATING_WITHOUT_ITS_PLACE.encode(), "y is missing"),
    (b'[[region]]\ntarget_region = "1"\n[region.tiled]\ntype = "split"\nlayout = "splith"\n', "children is missing"),
    (b"[[region]]\ntarget_region = 1\n", "have to be text"),
    (b'[[region]]\ntarget_region = "1"\n[[region.tiled_flat]]\napp_id = 5\n', "have to be text"),
    (b'[[region]]\ntarget_region = "1"\n[region.tiled]\ntype = "split"\nlayout = "spiral"\nchildren = []\n', "layout has to be one of"),
    (b'[[region]]\ntarget_region = "1"\n[region.tiled]\ntype = "split"\nlayout = "splith"\nchildren = []\n', "without children"),
    (b'[[region]]\ntarget_region = "1"\n[region.tiled]\ntype = "window"\napp_id = "kitty"\nshare = 0\n', "share has to be"),
    (b'[[region]]\ntarget_region = "1"\n[[region.tiled_flat]]\napp_id = "kitty"\nopen = 1\n', "have to be text"),
    (b'region = "1"\n', "not a saved layout"),
    (b"region = 1\n", "not a saved layout"),
])
def test_load_session_says_what_is_wrong_with_the_file(tmp_path, content, reason):
    path = tmp_path / "1.toml"
    path.write_bytes(content)

    with pytest.raises(ValueError, match=reason):
        load_session(path)


def test_saved_windows_know_the_group_nearest_to_them():
    entry = {"target_region": "1", "floating": [{"app_id": "d"}], "tiled": {"type": "split", "layout": "tabbed", "children": [
        {"type": "window", "app_id": "a"},
        {"type": "split", "layout": "splith", "children": [
            {"type": "window", "app_id": "b"},
            {"type": "split", "layout": "stacked", "children": [{"type": "window", "app_id": "c"}]},
        ]},
    ]}}

    a, b, c, d = as_windows(entry)

    assert a.tab_group_id == b.tab_group_id != c.tab_group_id
    assert [w.tab_group_layout for w in (a, b, c, d)] == ["tabbed", "tabbed", "stacked", None]
    assert d.floating


# ---------- what else is saved about a window ----------

TREE = {
    "type": "split", "layout": "splith", "children": [
        {"type": "window", "app_id": "kitty", "window_id": "a", "share": 0.3},
        {"type": "split", "layout": "tabbed", "share": 0.7, "children": [
            {"type": "window", "app_id": "kitty", "window_id": "b"},
            {"type": "window", "app_id": "code", "window_id": "c"},
        ]},
    ],
}


def test_sizes_and_the_folders_of_terminals_are_saved(monkeypatch):
    monkeypatch.setattr(winrestore, "shell_directory", {10: "/one", 11: "/two"}.get)
    windows = [_window("a", "kitty", pid=10), _window("b", "kitty"), _window("c", "code", pid=12)]
    state = WMState(regions=[Region(id="1", name="1", windows=windows)])

    entries = capture_session(state, _FakeTreeProvider({"1": TREE}, pids={"b": 11}))

    assert entries == [{"target_region": "1", "tiled": {
        "type": "split", "layout": "splith", "children": [
            {"type": "window", "app_id": "kitty", "directory": "/one", "share": 0.3},
            {"type": "split", "layout": "tabbed", "share": 0.7, "children": [
                {"type": "window", "app_id": "kitty", "directory": "/two"},
                {"type": "window", "app_id": "code"},
            ]},
        ],
    }}]


def test_no_folder_for_windows_of_one_process(monkeypatch):
    # Nothing says which of its shells is in which window.
    monkeypatch.setattr(winrestore, "shell_directory", lambda pid: "/one")
    state = WMState(regions=[Region(id="1", name="1", windows=[_window("a", "kitty", pid=10), _window("b", "kitty", pid=10)])])

    assert capture_session(state) == [{"target_region": "1", "tiled_flat": [{"app_id": "kitty"}, {"app_id": "kitty"}]}]


def _flat(region, *windows):
    return {"target_region": region, "tiled_flat": [dict(zip(("app_id", "open"), w)) for w in windows]}


def test_open_stays_with_the_app_on_its_workspace_first():
    now = [_flat("1", ("code",)), _flat("2", ("code",), ("kitty",))]

    keep_open(now, [_flat("2", ("code", "~/two")), _flat("3", ("code", "~/three"), ("discord", "x"))])

    assert now == [_flat("1", ("code", "~/three")), _flat("2", ("code", "~/two"), ("kitty",))]


# ---------- loading ----------

class _Restore:
    """A restore whose apps open their window whenever a test says so."""

    def __init__(self, *entries, closing=None, names=None, cannot_start=()):
        self.state = RestoreState()
        self.state.begin(list(entries), closing)
        self.names, self.cannot_start = names, cannot_start
        self.windows = {}  # region id -> its windows
        self.now = 100.0
        self.launched, self.arranged, self.calls = [], [], []
        self.can_size = True

    # the provider
    def place_tiled(self, window_id, region_id, new_group=None):
        self.calls.append(("tile", window_id, region_id))

    def set_floating_geometry(self, window_id, region_id, rect):
        self.calls.append(("float", window_id, region_id, rect))

    def arrange_tiled(self, region_id, tree):
        self.arranged.append((region_id, _short(tree)))
        return self.can_size

    def size_tiled(self, tree):
        self.calls.append(("size", _short(tree)))
        return self.can_size

    # what happens
    def open(self, region, *windows):
        self.windows.setdefault(region, []).extend(windows)

    def wm(self, focused="1"):
        return WMState(regions=[Region(id=r, name=r, windows=w, focused=r == focused) for r, w in self.windows.items()])

    def launch(self, slot):
        self.launched.append((slot.app_id, slot.target_region))
        return f"{slot.app_id} could not be started" if slot.app_id in self.cannot_start else None

    def frame(self, seconds=LAUNCH_INTERVAL_SECONDS + 0.01, windows=(), extras=(), failures=(), focused="1", watching=True, in_front=False):
        """windows, extras and failures go by the slot's number."""
        self.now += seconds
        slots = self.state.slots
        result = PendingMovesResult(
            slot_windows=[(slots[n], i) for n, i in windows], slot_extras=[(slots[n], i) for n, i in extras],
            slot_failures=[(slots[n], reason) for n, reason in failures],
        )
        note_result(self.state, result, self, self.wm(focused), self.now, self.names)
        return advance(self.state, self, self.wm(focused), self.now, self.launch, self.names, watching, in_front)


def _short(tree):
    if tree["type"] == "window":
        return tree["window_id"]
    return tree["layout"], [_short(child) for child in tree["children"]]


def _tiled(region, layout, *app_ids, **more):
    return {"target_region": region, "tiled": {
        "type": "split", "layout": layout, "children": [{"type": "window", "app_id": app_id, **more} for app_id in app_ids]}}


def test_apps_are_started_one_after_the_other():
    restore = _Restore(_tiled("1", "splith", "code", "kitty"), _flat("2", ("discord",)))

    restore.frame()
    restore.frame(seconds=0.05)
    assert restore.launched == [("code", "1")]
    restore.frame()
    restore.frame()

    assert restore.launched == [("code", "1"), ("kitty", "1"), ("discord", "2")]


def test_a_workspace_is_arranged_once_all_of_it_is_there():
    restore = _Restore(_tiled("2", "tabbed", "code", "kitty"), names=["2:II"])
    restore.frame()
    restore.frame()

    restore.frame(windows=[(1, "k")])
    restore.open("2", _window("k", "kitty"))
    restore.frame()
    assert restore.arranged == []
    assert restore.frame(windows=[(0, "c")]) == ("Loading the layout: 2 of 2 windows", False)
    restore.open("2", _window("c", "code"))

    assert restore.frame() == ("Layout loaded", False)
    assert restore.arranged == [("2:II", ("tabbed", ["c", "k"]))]


def test_one_that_takes_long_is_added_later():
    restore = _Restore(_tiled("2", "tabbed", "code", "kitty"))
    restore.frame()
    restore.frame()
    restore.frame(windows=[(1, "k")])
    restore.open("2", _window("k", "kitty"))

    restore.frame(seconds=ARRANGE_WITHOUT_SECONDS + 0.1)
    assert restore.arranged == [("2", "k")]
    restore.frame(windows=[(0, "c")])
    restore.open("2", _window("c", "code"))
    restore.frame()

    assert restore.arranged[1:] == [("2", ("tabbed", ["c", "k"]))]


def test_what_does_not_come_is_left_out_and_said():
    restore = _Restore(_tiled("2", "tabbed", "gone", "kitty", "code"), cannot_start=("gone",))
    for _ in range(3):
        restore.frame()
    restore.open("2", _window("k", "kitty"))
    restore.frame(windows=[(1, "k")], failures=[(2, "Code exited (code 1)")])

    assert restore.frame() == ("Layout loaded, but gone could not be started (and 1 more)", True)
    assert restore.arranged == [("2", "k")]


def test_windows_the_user_moved_away_or_the_wm_floats_are_left_alone():
    restore = _Restore(_tiled("2", "splith", "code", "kitty", "gimp", "krita"))
    for _ in range(4):
        restore.frame()
    restore.frame(windows=[(0, "c"), (1, "k"), (2, "g"), (3, "r")])
    restore.open("2", _window("c", "code"), _window("g", "gimp", floating=True), _window("r", "krita"))
    restore.open("5", _window("k", "kitty"))
    restore.frame()

    assert restore.arranged == [("2", ("splith", ["c", "r"]))]


def test_same_app_is_started_again_only_when_it_had_time_to_open_more():
    restore = _Restore(_flat("1", ("firefox",)), _flat("2", ("Firefox",)))
    restore.frame()
    restore.frame(seconds=5)
    restore.open("1", _window("a", "firefox"))
    restore.frame(windows=[(0, "a")])
    assert len(restore.launched) == 1

    restore.frame(seconds=SAME_APP_PAUSE_SECONDS + 0.1)

    assert restore.launched == [("firefox", "1"), ("Firefox", "2")]


def test_terminals_do_not_wait_for_each_other():
    restore = _Restore(_tiled("1", "splith", "kitty", "kitty", directory="/"))

    restore.frame()
    restore.frame()

    assert len(restore.launched) == 2


def test_window_an_app_brings_back_by_itself_saves_a_launch():
    restore = _Restore(_flat("1", ("firefox",)), _flat("2", ("firefox",)))
    restore.frame()
    restore.open("1", _window("a", "firefox"), _window("b", "firefox"))
    restore.frame(windows=[(0, "a")])

    message = restore.frame(extras=[(0, "b")])
    restore.frame(seconds=5)

    assert restore.calls == [("tile", "b", "2")]
    assert restore.launched == [("firefox", "1")]
    assert message == ("Layout loaded", False)


def test_window_that_is_to_open_something_is_always_launched():
    restore = _Restore(_flat("1", ("code",)), _flat("2", ("code", "~/project")))
    restore.frame()
    restore.open("1", _window("a", "code"), _window("b", "code"))
    restore.frame(windows=[(0, "a")])

    restore.frame(extras=[(0, "b")])

    assert restore.calls == []
    assert not restore.state.slots[1].launched


@pytest.mark.parametrize("new_id", ["real", "splash"])  # i3 gives the same one again
def test_real_window_takes_the_place_of_a_splash_screen(new_id):
    restore = _Restore(_tiled("2", "splith", "kitty", "discord"))
    restore.frame()
    restore.frame()
    restore.frame(windows=[(0, "k"), (1, "splash")])
    restore.open("2", _window("k", "kitty"), _window("splash", "discord"))
    restore.frame()
    restore.windows["2"].pop()
    restore.frame()

    restore.open("2", _window(new_id, "discord"))
    restore.frame(extras=[(1, new_id)])
    restore.frame()

    assert restore.arranged[-1] == ("2", ("splith", ["k", new_id]))
    assert len(restore.arranged) == 2


def test_window_of_another_app_may_get_the_id_of_the_splash_screen():
    restore = _Restore(_tiled("2", "splith", "discord", "kitty"))
    restore.frame()
    restore.open("2", _window("1", "discord"))
    restore.frame(windows=[(0, "1")])
    restore.windows["2"] = [_window("1", "kitty")]
    restore.frame(windows=[(1, "1")])

    restore.open("2", _window("2", "discord"))
    restore.frame(extras=[(0, "2")])
    restore.frame()

    assert restore.arranged[-1] == ("2", ("splith", ["2", "1"]))


def test_app_with_a_single_window_gives_the_one_it_has():
    restore = _Restore({"target_region": "2", "floating": [{"app_id": "discord", "x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4}]})
    restore.open("5", _window("other", "kitty"), _window("d", "Discord"))
    restore.frame()

    restore.frame(failures=[(0, None)])

    assert restore.calls == [("float", "d", "2", (0.1, 0.2, 0.3, 0.4))]
    assert restore.state.problems == []


def test_a_window_is_not_given_twice():
    restore = _Restore(_flat("2", ("discord",)), _flat("3", ("discord",)))
    restore.open("2", _window("d", "discord"))
    restore.frame()
    restore.frame(windows=[(0, "d")])
    restore.frame(seconds=5)

    message = restore.frame(failures=[(1, None)])

    assert message == ("Layout loaded, but discord opens no further window", True)


def test_nothing_starts_before_the_old_windows_have_closed():
    restore = _Restore(_flat("1", ("kitty",)), closing={"old": None})
    restore.open("1", _window("old", "code"))

    restore.frame()
    restore.frame()
    assert restore.launched == []
    restore.windows["1"].clear()
    restore.frame()

    assert restore.launched == [("kitty", "1")]


def test_old_window_that_does_not_close_holds_nothing_up_for_ever():
    restore = _Restore(_flat("2", ("kitty",)), closing={"old": None})
    restore.open("1", _window("old", "code"))
    restore.frame()

    restore.frame(seconds=CLOSE_TIMEOUT_SECONDS + 1)

    assert restore.launched == [("kitty", "2")]
    assert restore.state.problems == ["1 of the old windows didn't close"]


def test_old_processes_get_a_moment_to_exit(monkeypatch):
    # One that is just quitting swallows the next launch.
    running = {"/proc/5"}
    monkeypatch.setattr(winrestore.os.path, "exists", running.__contains__)
    restore = _Restore(_flat("2", ("firefox",)), closing={"old": 5})

    restore.frame()
    assert restore.launched == []
    running.clear()
    restore.frame()

    assert restore.launched == [("firefox", "2")]


def test_paths_that_are_gone_are_said_and_left_out(tmp_path):
    restore = _Restore(_tiled("1", "splith", "kitty", directory="/no/where"), _flat("2", ("code", "/not/there"), ("web", "https://x")))
    for _ in range(3):
        restore.frame()

    kitty, code, web = restore.state.slots
    assert (kitty.directory, code.open, web.open) == (None, None, "https://x")
    assert restore.state.problems == ["/no/where is gone", "/not/there is gone"]


def test_sizes_that_had_to_wait_are_set_when_the_workspace_is_shown():
    restore = _Restore(_tiled("2", "splith", "code", "kitty"))
    restore.can_size = False
    restore.frame()
    restore.frame()
    restore.frame(windows=[(0, "c"), (1, "k")])
    restore.open("2", _window("c", "code"), _window("k", "kitty"))
    restore.open("1")
    restore.frame()
    restore.frame(watching=False)
    assert restore.calls == []

    restore.can_size = True
    restore.frame(focused="2", watching=False, in_front=True)
    assert restore.calls == []
    restore.frame(focused="2", watching=False)
    restore.frame(focused="2", watching=False)

    assert restore.calls == [("size", ("splith", ["c", "k"]))]
    assert restore.state.regions == []


def test_afterwards_the_windows_are_the_user_s_again():
    restore = _Restore(_tiled("2", "splith", "code", "kitty"))
    restore.frame()
    restore.frame()
    restore.frame(windows=[(0, "c"), (1, "k")])
    restore.open("2", _window("c", "code"), _window("k", "kitty"))
    restore.frame()
    restore.frame(watching=False)
    moved = restore.windows["2"].pop()
    restore.frame(watching=False)
    restore.open("2", moved)
    restore.frame(watching=False)

    assert len(restore.arranged) == 1
