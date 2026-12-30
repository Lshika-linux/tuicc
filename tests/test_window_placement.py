"""Tests for window_placement.py: which commands it sends for a given
tree. What a WM then makes of them can only be tried out on a real one,
see dev-tools/launcher-live-test/.
"""

import re

import pytest
from i3ipc import Con

from tuicc import window_placement
from tuicc.window_placement import arrange_tiled, place_floating, place_tiled, size_tiled

NEW = 99  # the window being placed


def _split(id_, layout, *children):
    rect = {"x": 0, "y": 0, "width": 0, "height": 0}  # nobody looks at it
    return {"id": id_, "type": "con", "layout": layout, "rect": rect, "nodes": list(children), "floating_nodes": []}


def _win(id_):
    return {**_split(id_, "none"), "app_id": "app", "name": "w"}


def _tree(*nodes, layout="splith", num=3, rect=(0, 0, 1000, 800)):
    """A screen with one workspace (id 3) holding these nodes."""
    area = dict(zip(("x", "y", "width", "height"), rect))
    workspace = {"id": 3, "type": "workspace", "num": num, "name": str(num), "layout": layout, "rect": area,
                 "nodes": list(nodes), "floating_nodes": []}
    output = {"id": 2, "type": "output", "name": "eDP-1", "rect": area, "nodes": [workspace], "floating_nodes": []}
    return Con({"id": 1, "type": "root", "rect": area, "nodes": [output], "floating_nodes": []}, None, None)


class _Reply:
    def __init__(self, success):
        self.success = success


class _FakeConn:
    """Shows trees[n] after n commands, the last one from then on."""

    def __init__(self, *trees, refuses=()):
        self.commands = []
        self._trees = trees
        self._refuses = refuses

    def get_tree(self):
        return self._trees[min(len(self.commands), len(self._trees) - 1)]

    def command(self, command):
        self.commands.append(command)
        return [_Reply(not any(word in command for word in self._refuses))]

    @property
    def steps(self):
        """The directions the window was moved in."""
        return [c.rsplit(" ", 1)[1] for c in self.commands if c.startswith(f"[con_id={NEW}] move ")]


TO_WORKSPACE = f"[con_id={NEW}] floating disable, move container to workspace number 3:III"


# ---------- place_tiled ----------

def test_plain_tile_needs_one_command():
    conn = _FakeConn(_tree(_win(10), _win(NEW)))

    assert place_tiled(conn, str(NEW), "3:III") is None

    assert conn.commands == [TO_WORKSPACE]


def test_new_stack_is_split_off_its_neighbours_first():
    # `layout stacking` alone would take window 10 into the stack.
    conn = _FakeConn(
        _tree(_win(10)),
        _tree(_win(10), _win(NEW)),
        _tree(_win(10), _split(20, "splitv", _win(NEW))),
        _tree(_win(10), _split(20, "stacked", _win(NEW))),
    )

    group_id = place_tiled(conn, str(NEW), "3:III", "stacked")

    assert group_id == "20"
    assert conn.commands == [TO_WORKSPACE, f"[con_id={NEW}] split vertical", f"[con_id={NEW}] layout stacking"]


def test_new_tabs_on_an_empty_workspace_need_no_split():
    conn = _FakeConn(_tree(), _tree(_win(NEW)), _tree(_split(20, "tabbed", _win(NEW))))

    group_id = place_tiled(conn, str(NEW), "3:III", "tabbed")

    assert group_id == "20"
    assert conn.commands == [TO_WORKSPACE, f"[con_id={NEW}] layout tabbed"]


def test_window_that_closes_meanwhile_is_no_error():
    conn = _FakeConn(_tree(_win(10)))

    assert place_tiled(conn, str(NEW), "3:III", "stacked") is None


# ---------- place_tiled: out of the groups that were there before ----------

def test_window_that_lands_in_a_stack_is_taken_out_of_it():
    conn = _FakeConn(
        _tree(_split(20, "stacked", _win(10), _win(11))),
        _tree(_split(20, "stacked", _win(10), _win(NEW), _win(11))),
        _tree(_split(20, "stacked", _win(10), _win(11)), _win(NEW)),
    )

    place_tiled(conn, str(NEW), "3:III")

    assert conn.steps == ["right"]


def test_window_leaves_every_group_around_it():
    # Tabs inside a stack.
    conn = _FakeConn(
        _tree(),
        _tree(_split(20, "stacked", _split(21, "tabbed", _win(10), _win(NEW)), _win(11))),
        _tree(_split(20, "stacked", _split(21, "tabbed", _win(10)), _win(11), _win(NEW))),
        _tree(_split(20, "stacked", _split(21, "tabbed", _win(10)), _win(11)), _win(NEW)),
    )

    place_tiled(conn, str(NEW), "3:III")

    assert conn.steps == ["right", "right"]


def test_group_with_nobody_else_in_it_is_the_window_s_own():
    # `workspace_layout tabbed` puts every new window into one.
    conn = _FakeConn(_tree(), _tree(_win(10), _split(20, "tabbed", _win(NEW))))

    place_tiled(conn, str(NEW), "3:III")

    assert conn.steps == []


STACK = _split(20, "stacked", _win(10), _win(NEW))
OTHER_GROUP = _split(30, "tabbed", _win(11), _win(12))


@pytest.mark.parametrize("nodes, layout, direction", [
    ([STACK, _win(13)], "splith", "right"),
    ([_win(13), STACK], "splith", "right"),
    ([_split(40, "splitv", STACK, _win(13)), _win(14)], "splith", "down"),
    # Towards a container means into it, so away from it.
    ([STACK, OTHER_GROUP], "splith", "left"),
    ([OTHER_GROUP, STACK], "splith", "right"),
    ([_split(40, "splitv", STACK, OTHER_GROUP), _win(14)], "splith", "up"),
    # Between two of them there's no good way out, only a longer one.
    ([OTHER_GROUP, STACK, _split(31, "stacked", _win(14), _win(15))], "splith", "right"),
    # The workspace is the group: across its axis, or it's off to the
    # next output.
    ([_win(10), _win(NEW)], "stacked", "right"),
    ([_win(10), _win(NEW)], "tabbed", "down"),
])
def test_way_out_of_a_group(nodes, layout, direction):
    conn = _FakeConn(_tree(), _tree(*nodes, layout=layout), _tree(_win(NEW)))

    place_tiled(conn, str(NEW), "3:III")

    assert conn.steps == [direction]


def test_window_goes_on_through_the_group_next_door():
    # Out of the left stack is into the right one. Seen from there the
    # way out would be back, and so on for ever.
    left, right = [_win(10), _win(11)], [_win(12), _win(13)]
    more = _split(40, "splitv", _win(14), _win(15))
    conn = _FakeConn(
        _tree(),
        _tree(more, _split(20, "stacked", *left, _win(NEW)), _split(30, "stacked", *right)),
        _tree(more, _split(20, "stacked", *left), _split(30, "stacked", _win(NEW), *right)),
        _tree(more, _split(20, "stacked", *left), _split(30, "stacked", *right), _win(NEW)),
    )

    place_tiled(conn, str(NEW), "3:III")

    assert conn.steps == ["right", "right"]


def test_refused_step_ends_it():
    conn = _FakeConn(_tree(STACK, _win(13)), refuses=["move right"])

    place_tiled(conn, str(NEW), "3:III")

    assert conn.steps == ["right"]


def test_window_that_never_gets_out_is_not_moved_for_ever():
    conn = _FakeConn(_tree(STACK, _win(13)))

    place_tiled(conn, str(NEW), "3:III")

    assert len(conn.steps) == window_placement.LEAVE_GROUPS_MAX_STEPS


# ---------- arrange_tiled / size_tiled ----------

def _leaf(id_, share=None):
    return {"type": "window", "window_id": str(id_), **({"share": share} if share else {})}


def _branch(layout, *children, share=None):
    return {"type": "split", "layout": layout, "children": list(children), **({"share": share} if share else {})}


def _shared(node, percent, width=100):
    return {**node, "percent": percent, "rect": {"x": 0, "y": 0, "width": width, "height": 100}}


def test_arranging_goes_from_the_outside_in():
    tree = _branch("splith", _leaf(11), _branch("tabbed", _leaf(12), _leaf(13)))
    conn = _FakeConn(_tree(_split(9, "splith", _win(11), _win(12), _win(13)), _win(14)))

    arrange_tiled(conn, "3", tree)

    commands = [c for c in conn.commands if "mark --add" not in c and "unmark" not in c]
    assert [re.sub(r"_tuicc\S+", "MARK", c) for c in commands] == [
        "[con_id=11] floating disable, move container to workspace number 3",
        "[con_id=11] split vertical",
        "[con_id=11] layout splith",
        "[con_id=12] floating disable, move window to mark MARK",  # stands in for both tabs
        "[con_id=12] split vertical",
        "[con_id=12] layout tabbed",
        "[con_id=13] floating disable, move window to mark MARK",
    ]
    assert not any("focus" in c for c in conn.commands)


def test_window_grows_at_the_cost_of_the_next_one():
    before = _tree(_shared(_split(9, "splith", _shared(_win(11), 0.5), _shared(_win(12), 0.5)), 1.0))
    after = _tree(_shared(_split(9, "splith", _shared(_win(11), 0.7), _shared(_win(12), 0.3)), 1.0))
    conn = _FakeConn(before, after)

    assert size_tiled(conn, _branch("splith", _leaf(11, 0.7), _leaf(12, 0.3))) is True
    assert conn.commands == ["[con_id=11] resize grow right 20 px or 20 ppt"]


def test_a_neighbour_is_not_squeezed_to_nothing():
    row = _split(9, "splitv", _shared(_win(11), 0.25), _shared(_win(12), 0.25), _shared(_win(13), 0.5))
    conn = _FakeConn(_tree(_shared(row, 1.0)), refuses=("resize",))

    size_tiled(conn, _branch("splitv", _leaf(11, 0.6), _leaf(12, 0.2), _leaf(13, 0.2)))

    assert conn.commands == ["[con_id=11] resize grow down 15 px or 15 ppt", "[con_id=12] resize grow down 30 px or 30 ppt"]


def test_sizes_wait_for_a_workspace_the_wm_has_not_measured():
    row = _shared(_split(9, "splith", _win(11), _win(12)), 1.0, width=0)
    conn = _FakeConn(_tree(row))

    assert size_tiled(conn, _branch("splith", _leaf(11, 0.7), _leaf(12, 0.3))) is False
    assert conn.commands == []


def test_sizes_wait_for_a_fullscreen_window_to_go():
    row = _shared(_split(9, "splith", _shared(_win(11), 0.5), _shared(_win(12), 0.5)), 1.0)
    conn = _FakeConn(_tree(row, {**_win(13), "fullscreen_mode": 1}))

    assert size_tiled(conn, _branch("splith", _leaf(11, 0.7), _leaf(12, 0.3))) is False
    assert conn.commands == []


@pytest.mark.parametrize("tree", [
    _branch("splith", _leaf(11), _leaf(12)),  # saved without sizes
    _branch("tabbed", _leaf(11, 0.7), _leaf(12, 0.3)),
    _branch("splith", _leaf(11, 0.7), _leaf(77, 0.3)),  # closed meanwhile
    _branch("splith", _leaf(11, 0.2), _leaf(12, 0.4), _leaf(13, 0.4)),  # one has gone elsewhere
])
def test_nothing_to_size(tree):
    row = _shared(_split(9, tree["layout"], _shared(_win(11), 0.5), _shared(_win(12), 0.5)), 1.0)
    conn = _FakeConn(_tree(row, _win(13)))

    assert size_tiled(conn, tree) is True
    assert conn.commands == []


# ---------- place_floating ----------

def test_floating_window_ends_up_on_its_workspace_after_every_command():
    # sway hands it to the visible one each time it gets a position.
    conn = _FakeConn(_tree(_win(NEW), rect=(100, 50, 1000, 800)))

    place_floating(conn, str(NEW), "3:III", (0.25, 0.25, 0.5, 0.5))

    back = "move container to workspace number 3:III"
    assert conn.commands == [
        f"[con_id={NEW}] floating enable, {back}",
        f"[con_id={NEW}] resize set 500px 400px, move absolute position 350px 250px, {back}",
    ]


def test_floating_window_on_a_workspace_that_only_now_comes_into_being():
    conn = _FakeConn(_tree(num=1), _tree(_win(NEW), rect=(0, 0, 1920, 1080)))

    place_floating(conn, str(NEW), "3", (0, 0, 1, 1))

    assert "resize set 1920px 1080px" in conn.commands[-1]


def test_floating_window_that_closes_meanwhile_is_no_error():
    conn = _FakeConn(_tree(num=1))

    place_floating(conn, str(NEW), "3", (0, 0, 1, 1))

    assert len(conn.commands) == 1
