"""Tests for the sway provider's tree parsing, using recorded fixtures."""

import json
import os
from pathlib import Path

from i3ipc import Con

from tuicc.providers.sway import parse_tree, MARK_PREFIX, _stale_self_marks, _self_focused

FIXTURES = Path(__file__).parent / "fixtures"


def load_state(name):
    with open(FIXTURES / f"{name}.json") as f:
        return parse_tree(Con(json.load(f), None, None))


def test_scratchpad_workspace_is_excluded():
    state = load_state("sway_basic")
    assert [r.id for r in state.regions] == ["2", "3"]


def test_focused_region_is_reported():
    state = load_state("sway_basic")
    assert state.focused_region_id == "2"
    assert [r.id for r in state.regions if r.focused] == ["2"]


def test_floating_window_is_flagged():
    windows = {w.title: w for r in load_state("sway_basic").regions for w in r.windows}
    assert windows["htop"].floating is True
    assert windows["htop"].app_id == "kitty"


def test_rects_are_normalised_against_workspace():
    state = load_state("sway_basic")
    region2 = next(r for r in state.regions if r.id == "2")
    left, right = region2.windows

    assert left.rect[0] == 0.0
    assert right.rect[0] > 0.5
    assert abs(left.rect[2] + right.rect[2] - 1.0) < 0.01


def _tree_with_windows(tiled=(), floating=()):
    """A minimal synthetic tree — just enough fields for parse_tree() to
    work — rather than a full recorded fixture, since these tests only
    care about the marks-based filtering, not realistic geometry.
    """
    return Con({
        "id": 1, "type": "root",
        "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
        "nodes": [{
            "id": 2, "type": "workspace", "num": 1, "name": "1",
            "rect": {"x": 0, "y": 0, "width": 1000, "height": 800},
            "floating_nodes": list(floating),
            "nodes": list(tiled),
        }],
    }, None, None)


def _leaf(id_, marks=(), floating_type=False, pid=None, focused=False):
    return {
        "id": id_, "type": "floating_con" if floating_type else "con",
        "app_id": "kitty", "name": f"window-{id_}",
        "focused": focused, "marks": list(marks), "pid": pid,
        "rect": {"x": 0, "y": 0, "width": 500, "height": 800},
    }


def test_marked_tiled_window_is_excluded_from_state():
    tree = _tree_with_windows(tiled=[_leaf(10), _leaf(11, marks=[f"{MARK_PREFIX}12345"])])
    state = parse_tree(tree)
    windows = [w for r in state.regions for w in r.windows]
    assert [w.id for w in windows] == ["10"]


def test_marked_floating_window_is_excluded_from_state():
    # floating_type=True — matches real sway data, where a floating leaf's
    # own type is "floating_con" (carries the window's properties
    # directly), not wrapped like i3's floating_con. Getting this wrong
    # makes leaves() double-count the floating leaf too (its type would
    # match "con" and get picked up a second time via workspace.leaves()'s
    # internal walk of floating_nodes) — a real trap this test guards against.
    tree = _tree_with_windows(floating=[
        _leaf(20, floating_type=True),
        _leaf(21, marks=[f"{MARK_PREFIX}12345"], floating_type=True),
    ])
    state = parse_tree(tree)
    windows = [w for r in state.regions for w in r.windows]
    assert [w.id for w in windows] == ["20"]


def test_unmarked_windows_are_unaffected():
    # An ordinary mark the user set themselves (not tuicc's) must not be
    # treated as "self" — only marks starting with MARK_PREFIX are filtered.
    tree = _tree_with_windows(tiled=[_leaf(30, marks=["some-other-mark"])])
    state = parse_tree(tree)
    windows = [w for r in state.regions for w in r.windows]
    assert [w.id for w in windows] == ["30"]


def test_two_different_tuicc_instances_both_get_excluded():
    # The actual scenario the PID suffix exists for: two tuicc windows,
    # each carrying its OWN process's mark (different PIDs, since marks
    # must be globally unique — see the module docstring). Every tuicc
    # instance's parse_tree() should exclude every tuicc window, not just
    # the one matching its own PID.
    tree = _tree_with_windows(tiled=[
        _leaf(40),
        _leaf(41, marks=[f"{MARK_PREFIX}111"]),
        _leaf(42, marks=[f"{MARK_PREFIX}222"]),
    ])
    state = parse_tree(tree)
    windows = [w for r in state.regions for w in r.windows]
    assert [w.id for w in windows] == ["40"]


def _add_scratchpad(tree, floating):
    tree.nodes.append(Con({
        "id": 3, "type": "workspace", "num": -1, "name": "__i3_scratch", "rect": {"x": 0, "y": 0, "width": 0, "height": 0},
        "nodes": [], "floating_nodes": floating,
    }, tree, None))


def test_windows_in_the_scratchpad_are_parked():
    # Its workspace has no size, and a window there no place.
    group = {"id": 73, "type": "floating_con", "marks": [], "rect": {"x": 0, "y": 0, "width": 500, "height": 800},
             "nodes": [_leaf(74), _leaf(75)]}
    tree = _tree_with_windows(tiled=[_leaf(70)])
    _add_scratchpad(tree, [_leaf(71, floating_type=True), _leaf(72, floating_type=True, marks=[f"{MARK_PREFIX}111"]), group])

    state = parse_tree(tree)

    assert [w.id for r in state.regions for w in r.windows] == ["70"]
    assert [w.id for w in state.parked] == ["71", "74", "75"]
    assert [w.id for w in state.all_windows()] == ["70", "71", "74", "75"]


def test_nothing_is_parked_without_a_scratchpad():
    assert parse_tree(_tree_with_windows(tiled=[_leaf(76)])).parked == []


def test_self_region_id_is_the_workspace_with_tuicc_s_own_window():
    own = f"{MARK_PREFIX}{os.getpid()}"
    for tree in (_tree_with_windows(tiled=[_leaf(80, marks=[own])]), _tree_with_windows(floating=[_leaf(80, marks=[own], floating_type=True)])):
        assert parse_tree(tree).self_region_id == "1"


def test_self_region_id_is_none_while_tuicc_is_hidden_or_unknown():
    hidden = _tree_with_windows()
    _add_scratchpad(hidden, [_leaf(80, marks=[f"{MARK_PREFIX}{os.getpid()}"], floating_type=True)])
    another_tuicc = _tree_with_windows(tiled=[_leaf(80, marks=[f"{MARK_PREFIX}999999999"])])

    assert parse_tree(hidden).self_region_id is None
    assert parse_tree(another_tuicc).self_region_id is None


# ---------- _stale_self_marks ----------

def _descends(ppid_map):
    """Fake is_descendant over a {pid: ppid} map instead of the real /proc."""
    def is_descendant(pid, ancestor):
        while pid in ppid_map or pid == ancestor:
            if pid == ancestor:
                return True
            pid = ppid_map[pid]
        return False
    return is_descendant


def test_stale_self_marks_flags_a_mark_on_the_wrong_window():
    # A mark from a long-gone tuicc process (111, no longer in the
    # process table) sitting on an unrelated app's window (9219).
    tree = _tree_with_windows(tiled=[_leaf(50, marks=[f"{MARK_PREFIX}111"], pid=9219)])
    assert _stale_self_marks(tree, _descends({9219: 1})) == [("50", f"{MARK_PREFIX}111")]


def test_stale_self_marks_keeps_a_mark_from_tuicc_running_inside_the_terminal():
    # The normal case: the window belongs to the terminal (kitty, 3305)
    # and the mark carries tuicc's own python pid (3342), a grandchild.
    # Comparing the two pids for equality wrongly flagged this as stale,
    # so a second tuicc instance's startup sweep stripped the first's mark.
    tree = _tree_with_windows(tiled=[_leaf(51, marks=[f"{MARK_PREFIX}3342"], pid=3305)])
    assert _stale_self_marks(tree, _descends({3342: 3320, 3320: 3305, 3305: 1})) == []


def test_stale_self_marks_flags_a_live_tuicc_that_marked_an_unrelated_window():
    # mark_self()'s focus-race fallback: a live tuicc (3342, inside
    # kitty 3305) marked whatever was focused — an unrelated app (9219).
    tree = _tree_with_windows(tiled=[_leaf(52, marks=[f"{MARK_PREFIX}3342"], pid=9219)])
    ppids = {3342: 3320, 3320: 3305, 3305: 1, 9219: 1}
    assert _stale_self_marks(tree, _descends(ppids)) == [("52", f"{MARK_PREFIX}3342")]


def test_stale_self_marks_ignores_marks_that_are_not_tuiccs_own():
    tree = _tree_with_windows(tiled=[_leaf(53, marks=["some-other-mark"], pid=9219)])
    assert _stale_self_marks(tree, _descends({})) == []


def test_stale_self_marks_ignores_a_malformed_pid_suffix():
    # Shouldn't happen in practice (tuicc always suffixes with a real
    # int pid), but a non-numeric suffix must not crash this — just
    # isn't ours to touch.
    tree = _tree_with_windows(tiled=[_leaf(54, marks=[f"{MARK_PREFIX}not-a-pid"], pid=9219)])
    assert _stale_self_marks(tree, _descends({})) == []


def test_stale_self_marks_checks_floating_windows_too():
    tree = _tree_with_windows(floating=[
        _leaf(54, marks=[f"{MARK_PREFIX}111"], pid=9219, floating_type=True),
    ])
    assert _stale_self_marks(tree) == [("54", f"{MARK_PREFIX}111")]


def test_stale_self_marks_finds_multiple_across_the_tree():
    tree = _tree_with_windows(tiled=[
        _leaf(55, marks=[f"{MARK_PREFIX}111"], pid=9219),  # stale
        _leaf(56, marks=[f"{MARK_PREFIX}222"], pid=222),   # legitimate
        _leaf(57, marks=[f"{MARK_PREFIX}333"], pid=9220),  # stale
    ])
    assert _stale_self_marks(tree) == [("55", f"{MARK_PREFIX}111"), ("57", f"{MARK_PREFIX}333")]


# ---------- _self_focused ----------
# os.getpid() (the real running test process's own pid) is what
# mark_self() would actually embed in a real run — using it here,
# not an arbitrary fake pid, is what makes these tests exercise the
# exact mark _self_focused() looks for.

def test_self_focused_true_when_the_marked_window_is_focused():
    pid = os.getpid()
    tree = _tree_with_windows(tiled=[_leaf(60, marks=[f"{MARK_PREFIX}{pid}"], focused=True)])
    assert _self_focused(tree) is True


def test_self_focused_false_when_the_marked_window_is_not_focused():
    pid = os.getpid()
    tree = _tree_with_windows(tiled=[
        _leaf(61, marks=[f"{MARK_PREFIX}{pid}"], focused=False),
        _leaf(62, focused=True),
    ])
    assert _self_focused(tree) is False


def test_self_focused_checks_floating_windows_too():
    pid = os.getpid()
    tree = _tree_with_windows(floating=[_leaf(63, marks=[f"{MARK_PREFIX}{pid}"], floating_type=True, focused=True)])
    assert _self_focused(tree) is True


def test_self_focused_none_when_the_mark_is_not_in_the_tree_at_all():
    tree = _tree_with_windows(tiled=[_leaf(64)])
    assert _self_focused(tree) is None


def test_self_focused_ignores_a_different_tuicc_instances_own_mark():
    # Must match THIS process's own exact mark only — a different
    # tuicc instance's own mark (different pid suffix) must not count,
    # even if that window happens to be focused.
    tree = _tree_with_windows(tiled=[_leaf(65, marks=[f"{MARK_PREFIX}999999999"], focused=True)])
    assert _self_focused(tree) is None
