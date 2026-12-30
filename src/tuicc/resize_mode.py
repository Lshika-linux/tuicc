"""Resize mode: changes the size or position of one box, one cell at a time.

resize_step() changes only w/h, move_step() only x/y. Other boxes do not
change, see layout.py.

ResizeState and SpawnPickerState contain the state of the mode. The
functions here change it, and main.py decides when to call them.
"""

from dataclasses import dataclass, field

from tuicc.layout import ModuleBox
from tuicc.render_utils import draw_box_outline

STEP_CELLS = 1
MIN_CELLS = 3


def enter_resize(box: ModuleBox) -> dict:
    """Store the size and position of the box, so that cancel_resize() can
    restore them.

    All values are stored, also fh_auto, because one session can change size
    and position.
    """
    return {"x": box.x, "y": box.y, "w": box.w, "h": box.h, "fw": box.fw, "fh": box.fh, "fh_auto": box.fh_auto}


def resize_step(box: ModuleBox, dimension: str, grow: bool,
                 term_width: int, term_height: int,
                 x_cells: int, y_cells: int) -> None:
    """Make the box one cell larger or smaller.

    The minimum is MIN_CELLS, the maximum is the edge of the terminal. A
    fixed box (fw/fh) stays fixed, and its number of cells changes.

    If the height changes, fh_auto becomes False, see layout.py. This is
    here and not in enter_box_editing(), because only a real change must
    turn it off.
    """
    if dimension == "w" and box.fw is not None:
        max_cells = term_width - x_cells
        box.fw = min(max(box.fw + (STEP_CELLS if grow else -STEP_CELLS), MIN_CELLS), max_cells)
        return

    if dimension == "h" and box.fh is not None:
        max_cells = term_height - y_cells
        box.fh = min(max(box.fh + (STEP_CELLS if grow else -STEP_CELLS), MIN_CELLS), max_cells)
        box.fh_auto = False
        return

    if dimension == "w":
        term_size, origin, current = term_width, x_cells, box.w
    else:
        term_size, origin, current = term_height, y_cells, box.h

    delta = (STEP_CELLS if grow else -STEP_CELLS) / term_size
    min_ratio = MIN_CELLS / term_size
    max_ratio = (term_size - origin) / term_size
    # Round the result. After many steps, a value such as 5.2e-18 remains in
    # place of 0, and tab_order() compares positions exactly. See
    # CLAUDE/NOTES/design-decisions.md#box-coordinate-float-noise.
    new_value = round(min(max(current + delta, min_ratio), max_ratio), 9)
    setattr(box, dimension, new_value)


def move_step(box: ModuleBox, dimension: str, grow: bool,
              term_width: int, term_height: int,
              w_cells: int, h_cells: int) -> None:
    """Move the box one cell. The full box stays on the screen."""
    if dimension == "x":
        term_size, own_size_cells, current = term_width, w_cells, box.x
    else:
        term_size, own_size_cells, current = term_height, h_cells, box.y

    delta = (STEP_CELLS if grow else -STEP_CELLS) / term_size
    max_ratio = (term_size - own_size_cells) / term_size
    # Round the result, see resize_step().
    new_value = round(min(max(current + delta, 0.0), max_ratio), 9)
    setattr(box, dimension, new_value)


def cancel_resize(box: ModuleBox, snapshot: dict) -> None:
    """Restore the values that enter_resize() stored."""
    box.x = snapshot["x"]
    box.y = snapshot["y"]
    box.w = snapshot["w"]
    box.h = snapshot["h"]
    box.fw = snapshot["fw"]
    box.fh = snapshot["fh"]
    box.fh_auto = snapshot["fh_auto"]


@dataclass
class ResizeState:
    """The state of resize mode. It has two levels.

    - Browsing (active, not editing): the user selects a box with Tab.
    - Editing (active and editing): the keys change one box. box, snapshot,
      dimension and is_new_box are set.
    """
    active: bool = False
    editing: bool = False
    box: ModuleBox | None = None
    snapshot: dict | None = None
    dimension: str = "size"
    is_new_box: bool = False
    confirm_delete: bool = False


def enter_edit_mode(state: ResizeState) -> None:
    """Start resize mode at the browsing level. No box changes."""
    state.active = True
    state.editing = False
    state.box = None
    state.snapshot = None
    state.dimension = "size"
    state.is_new_box = False
    state.confirm_delete = False


def exit_edit_mode(state: ResizeState) -> None:
    """Leave resize mode. From the editing level, Esc and Enter only go back to
    browsing, see escape_box_editing() and commit_box_editing().
    """
    state.active = False
    state.editing = False
    state.box = None
    state.snapshot = None
    state.dimension = "size"
    state.is_new_box = False
    state.confirm_delete = False


def enter_box_editing(state: ResizeState, box: ModuleBox, is_new: bool = False) -> None:
    """Start editing a box.

    This also sets active=True, because spawn_box starts here directly.
    is_new is for a box that was just added: Esc removes it, and editing
    starts with its position.
    """
    state.active = True
    state.editing = True
    state.box = box
    state.snapshot = enter_resize(box)
    state.dimension = "move" if is_new else "size"
    state.is_new_box = is_new
    state.confirm_delete = False


def commit_box_editing(state: ResizeState) -> None:
    """Keep the changes of this box and go back to browsing.

    The F keys also use this, so that they work while a box is being edited.
    """
    state.editing = False
    state.box = None
    state.snapshot = None
    state.dimension = "size"
    state.is_new_box = False
    state.confirm_delete = False


def escape_box_editing(state: ResizeState, layout_boxes: list) -> None:
    """Undo the changes of this box and go back to browsing. A new box is
    removed.
    """
    if state.is_new_box:
        layout_boxes.remove(state.box)
    else:
        cancel_resize(state.box, state.snapshot)
    commit_box_editing(state)


def request_delete(state: ResizeState, box: ModuleBox) -> None:
    """Ask if the box must be deleted. This works at both levels."""
    state.box = box
    state.confirm_delete = True


def confirm_delete_yes(state: ResizeState, layout_boxes: list) -> None:
    """Delete the box and go back to browsing."""
    layout_boxes.remove(state.box)
    state.editing = False
    state.box = None
    state.snapshot = None
    state.dimension = "size"
    state.is_new_box = False
    state.confirm_delete = False


def confirm_delete_no(state: ResizeState) -> None:
    """Cancels the pending delete, resuming whichever level asked for
    it (editing's box/snapshot are untouched if that's where this
    came from).
    """
    state.confirm_delete = False


def apply_direction(state: ResizeState, direction: str,
                     term_width: int, term_height: int,
                     x_cells: int, y_cells: int, w_cells: int, h_cells: int) -> None:
    """Process a direction key: change the size or the position, see
    state.dimension.
    """
    grow = direction in ("right", "down")
    if state.dimension == "size":
        dim = "w" if direction in ("left", "right") else "h"
        resize_step(state.box, dim, grow, term_width, term_height, x_cells, y_cells)
    else:
        dim = "x" if direction in ("left", "right") else "y"
        move_step(state.box, dim, grow, term_width, term_height, w_cells, h_cells)


def toggle_dimension(state: ResizeState) -> None:
    state.dimension = "move" if state.dimension == "size" else "size"


@dataclass
class EditKeyResult:
    """What main.py must do after a key.

    still_claiming is False if editing ended. handoff is the name of an
    action that main.py must start. deleted_name is the box that was
    deleted. This module cannot do these things, because mode_stack and
    active_module are in main.py.
    """
    still_claiming: bool
    handoff: str | None = None
    deleted_name: str | None = None


def _handoff(state: ResizeState, name: str) -> EditKeyResult:
    """Keep the changes of the box and tell main.py which action to start. All
    F keys use this.
    """
    commit_box_editing(state)
    return EditKeyResult(still_claiming=True, handoff=name)


def handle_editing_key(
    state: ResizeState, key: int, cfg,
    active_module: str, direction_keys: dict,
    boxes: dict, term_width: int, term_height: int,
) -> EditKeyResult:
    """Process one key while a box is being edited.

    active_module is never None here, because all code that starts editing
    sets it first.
    """
    if state.confirm_delete:
        if key == cfg.keybinds["confirm_yes"] or key == cfg.keybinds["confirm"]:
            deleted_name = state.box.name
            confirm_delete_yes(state, cfg.layout.boxes)
            return EditKeyResult(still_claiming=False, deleted_name=deleted_name)
        if key == cfg.keybinds["confirm_no"]:
            confirm_delete_no(state)
        return EditKeyResult(still_claiming=True)  # all other keys do nothing
    if key in direction_keys:
        x_cells, y_cells, w_cells, h_cells = boxes[active_module]
        apply_direction(state, direction_keys[key], term_width, term_height, x_cells, y_cells, w_cells, h_cells)
    elif key == cfg.keybinds["move_toggle"]:
        toggle_dimension(state)
    elif key == cfg.keybinds["delete_box"]:
        request_delete(state, state.box)
    elif key == cfg.keybinds["confirm"]:
        commit_box_editing(state)
        return EditKeyResult(still_claiming=False)
    elif key == 27:  # Escape
        escape_box_editing(state, cfg.layout.boxes)
        return EditKeyResult(still_claiming=False)
    elif key == cfg.keybinds["spawn_box"]:
        return _handoff(state, "spawn_box")
    elif key == cfg.keybinds["resize"]:
        return _handoff(state, "resize")
    elif key == cfg.keybinds["save_layout"]:
        return _handoff(state, "save_layout")
    elif key == cfg.keybinds["cycle_preset"]:
        return _handoff(state, "cycle_preset")
    elif key == cfg.keybinds["new_preset"]:
        return _handoff(state, "new_preset")
    elif key == cfg.keybinds["help"]:
        return _handoff(state, "help")
    # Do not remove this line. Direction keys and unknown keys come here.
    # Without it, they would stop editing.
    return EditKeyResult(still_claiming=True)


def hint_text(state: ResizeState, active_module: str) -> str:
    if state.confirm_delete:
        return f"Delete {active_module}? y/n"
    if not state.editing:
        return (
            f"EDIT MODE — {active_module}  Enter edit this module  Del delete it  |  "
            f"Tab/Shift+Tab/arrows pick another  |  F1 help  F3 save+exit  "
            f"F4 cycle preset  F5 new preset  F6 spawn  F7 cycle theme  Esc exit"
        )
    action = "resize" if state.dimension == "size" else "move"
    # F7 is not here, because it does nothing while a box is being edited.
    return (
        f"[{state.dimension.upper()}] {active_module} — ←→↑↓ {action}  "
        f"M switch  Del delete  Enter done (back to browsing)  Esc cancel  |  "
        f"F1 help  F3 save+exit  F4 cycle preset  F5 new preset  F6 spawn"
    )


def draw_editing_highlight(stdscr, box, theme_pairs) -> None:
    """Draw an urgent outline around the box that is being edited. This runs
    after all modules are drawn.
    """
    x, y, w, h = box
    draw_box_outline(stdscr, y, x, h, w, theme_pairs.get("urgent", 0))


@dataclass
class SpawnPickerState:
    active: bool = False
    choices: list = field(default_factory=list)


def open_picker(state: SpawnPickerState, available_names) -> None:
    """Open the list of modules. If there are none, do nothing. The caller
    finds the names, so this module does not import render.py.
    """
    available = sorted(available_names)
    if available:
        state.choices = available[:9]
        state.active = True


def choose(state: SpawnPickerState, key: int) -> str | None:
    """The module for a digit key, or None. All keys close the list."""
    choice = None
    if ord("1") <= key < ord("1") + len(state.choices):
        choice = state.choices[key - ord("1")]
    state.active = False
    state.choices = []
    return choice


def spawn_hint_text(state: SpawnPickerState) -> str:
    choices = "  ".join(f"{i+1} {name}" for i, name in enumerate(state.choices))
    return f"SPAWN — {choices}  Esc cancel"
