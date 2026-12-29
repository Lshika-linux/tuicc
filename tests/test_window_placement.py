"""Tests for window_placement.py: which commands it sends for a given
tree. What a WM then makes of them can only be tried out on a real one,
see dev-tools/launcher-live-test/.
"""

import pytest
from i3ipc import Con

from tuicc import window_placement
from tuicc.window_placement import place_floating, place_tiled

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
