"""Module "Sessions": saves the window layout into a slot, and loads, renames
or deletes it.

Each slot is one row with a dot, a name and the actions LOAD/SAVE/DEL/NAME.
At level 1, Tab selects a slot. Enter expands it, and at level 2 Tab selects
an action. Esc goes back. The actions of the other slots are visible but
dim.

main.py calls collapse() on Esc and handle_naming_key() while the user types
a name. The names are in [winrestore] in config.toml.
"""

import curses
import shlex

from tuicc.navigation import NavItem
from tuicc.render_utils import action_positions, draw_box_outline, draw_centered_lines, wc_truncate
from tuicc.keybinds import key_label
from tuicc.winrestore import WINRESTORE_DIR, as_windows, capture_session, keep_open, load_session, save_session, saved_apps

SLOT_COUNT = 3
ACTIONS = ["load", "save", "del", "name"]
NAME_COL_WIDTH = 9  # fixed, so that the actions of all rows are below each other

def required_fh(cfg) -> int:
    """The number of rows that this box needs: one for each slot, and 2 for the
    border. cfg is not used, but all required_fh() functions have it.
    """
    return SLOT_COUNT + 2


_expanded_slot = None  # int | None: the slot whose actions are open
_naming_slot = None  # int | None: the slot that gets a new name
_name_input = ""


def _session_path(slot):
    return WINRESTORE_DIR / f"{slot}.toml"


def _slot_name(cfg, slot):
    return cfg.winrestore_names.get(slot, f"Slot {slot}")


def is_expanded() -> bool:
    return _expanded_slot is not None


def collapse() -> int | None:
    """Close the open slot and return its number, or None if no slot is open.

    The caller then selects "winrestore:<slot>:row". The action that was
    selected no longer exists, and without a new selection the sidebar would
    be selected.
    """
    global _expanded_slot
    slot = _expanded_slot
    _expanded_slot = None
    return slot


def expanded_preview() -> dict | None:
    """The windows of the open slot for each workspace, or None.

    main.py puts this into RenderContext.winrestore_preview for the sidebar.
    """
    if _expanded_slot is None:
        return None
    try:
        entries = load_session(_session_path(_expanded_slot))
    except (OSError, ValueError):
        return None  # nothing saved, or handle_row() has said what is wrong
    return {entry["target_region"]: windows for entry in entries if (windows := as_windows(entry))}


def is_naming() -> bool:
    return _naming_slot is not None


def start_naming(slot: int, current_name: str) -> None:
    global _naming_slot, _name_input
    _naming_slot = slot
    _name_input = current_name


def handle_naming_key(key: int) -> bool:
    """Process one key of the name field. Return False on Esc. Enter does not
    come here, because main.py saves the name.
    """
    global _naming_slot, _name_input
    if key == 27:  # Escape: cancel, discard the in-progress edit
        _naming_slot = None
        _name_input = ""
        return False
    if key in (curses.KEY_BACKSPACE, 127, 8):
        _name_input = _name_input[:-1]
        return True
    if 32 <= key <= 126:
        _name_input += chr(key)
    return True


def apply_naming() -> tuple[int, str] | None:
    """Return (slot, new_name), or None if no name is being typed. An empty
    name gives the default "Slot <N>" again.
    """
    global _naming_slot, _name_input
    if _naming_slot is None:
        return None
    slot = _naming_slot
    new_name = _name_input.strip()
    _naming_slot = None
    _name_input = ""
    return slot, new_name


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme = ctx.theme or {}

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)
    draw_box_outline(stdscr, y, x, h, w, outer_color, title="Sessions")

    if ctx.pending_confirm is not None and ctx.pending_confirm.get("module") == module_name:
        confirm_text = ctx.pending_confirm.get("confirm_text")
        hint = f"{key_label(ctx.config.keybinds['confirm_yes'])}/{key_label(ctx.config.keybinds['confirm_no'])}"
        lines = []
        if confirm_text:
            lines.append((confirm_text, theme.get("urgent", 0)))
        lines.append((hint, theme.get("text", 0)))
        draw_centered_lines(stdscr, box, lines)
        return

    inner_w = max(w - 2, 0)
    text_color = theme.get("text", 0)
    selected_color = theme.get("selected", 0)
    urgent_color = theme.get("urgent", 0)

    for i, slot in enumerate(range(1, SLOT_COUNT + 1)):
        row = y + 1 + i
        if row >= y + h - 1:
            break

        has_file = _session_path(slot).exists()
        dot = "●" if has_file else "○"
        dot_color = theme.get("accent", 0) if has_file else (text_color | curses.A_DIM)
        try:
            stdscr.addstr(row, x + 1, dot, dot_color)
        except curses.error:
            pass

        if slot == _naming_slot:
            try:
                # The user can type wide characters.
                stdscr.addstr(row, x + 3, wc_truncate(f"{_name_input}_", max(inner_w - 2, 0)), selected_color)
            except curses.error:
                pass
            continue

        is_this_expanded = slot == _expanded_slot
        is_row_selected = f"winrestore:{slot}:row" == ctx.selected_id
        name = _slot_name(ctx.config, slot)
        # While a slot is open, the selection is on an action, so the name
        # has the normal color.
        name_color = selected_color if (is_row_selected and not is_this_expanded) else text_color
        actions = action_positions(ACTIONS, x, w)
        name_w = min(NAME_COL_WIDTH, actions[0][1] - (x + 3) if actions else inner_w - 2) - 1
        try:
            stdscr.addstr(row, x + 3, wc_truncate(name, name_w), name_color)
        except curses.error:
            pass

        # All rows show their actions, dim if the slot is not open. DEL is
        # always urgent. The actions are at the right edge, see
        # action_positions().
        for action, cx in actions:
            label = action.upper()
            base_color = urgent_color if action == "del" else text_color
            if is_this_expanded:
                is_selected = f"winrestore:action:{slot}:{action}" == ctx.selected_id
                color = selected_color if is_selected else base_color
            else:
                color = base_color | curses.A_DIM
            try:
                stdscr.addstr(row, cx, label, color)
            except curses.error:
                pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    x, y, w, h = box

    if _expanded_slot is not None:
        row = y + 1 + (_expanded_slot - 1)
        items = []
        for action, cx in action_positions(ACTIONS, x, w):
            items.append(NavItem(
                id=f"winrestore:action:{_expanded_slot}:{action}",
                rect=(cx, row, len(action), 1),
                focus_target=f"{_expanded_slot}:{action}",
                target_kind="winrestore_action",
            ))
        return items

    items = []
    for i, slot in enumerate(range(1, SLOT_COUNT + 1)):
        row = y + 1 + i
        items.append(NavItem(
            id=f"winrestore:{slot}:row",
            rect=(x + 1, row, w - 2, 1),
            focus_target=str(slot),
            target_kind="winrestore_row",
        ))
    return items


def handle_row(ctx, item, cfg):
    global _expanded_slot
    _expanded_slot = int(item.focus_target)
    # Select the first action, because the item of the row no longer exists.
    # See ActionContext.reselect_item_id.
    ctx.reselect_item_id = f"winrestore:action:{_expanded_slot}:{ACTIONS[0]}"
    _load_or_say_why_not(ctx, _session_path(_expanded_slot))
    return False, None


def _load_or_say_why_not(ctx, path):
    """load_session(), None with a toast if the file can't be used."""
    try:
        return load_session(path)
    except FileNotFoundError:
        return None  # an empty slot, its dot says so
    except (OSError, ValueError) as e:
        ctx.toast_message = f"Can't read {path.name}: {e}"
        ctx.toast_urgent = True
        return None


def handle_action(ctx, item, cfg):
    global _expanded_slot
    slot_str, action = item.focus_target.split(":", 1)
    slot = int(slot_str)
    path = _session_path(slot)

    if action == "save":
        state = ctx.provider.get_state()
        entries = capture_session(state, ctx.provider)
        try:
            keep_open(entries, load_session(path))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            # There may be something of the user's in it.
            ctx.toast_message = f"Layout not saved, can't read {path.name}: {getattr(e, 'strerror', None) or e}"
            ctx.toast_urgent = True
            return False, None
        try:
            save_session(entries, path)
            count = sum(len(saved_apps(entry)) for entry in entries)
            ctx.toast_message = f"Saved {count} window{'s' if count != 1 else ''}"
        except OSError as e:
            ctx.toast_message = f"Layout not saved: {e.strerror}"
            ctx.toast_urgent = True
        _expanded_slot = None
        # Go back to the row of the slot, because the item of the action no
        # longer exists.
        ctx.reselect_item_id = f"winrestore:{slot}:row"
        return False, None

    if action == "load":
        if ctx.restore.loading:
            ctx.toast_message = "Another layout is still loading"
            return False, None
        entries = _load_or_say_why_not(ctx, path)
        if not entries:
            if ctx.toast_message is None:
                ctx.toast_message = "Nothing is saved here"
            return False, None

        # Ask first if there are open windows on these workspaces.
        occupied = {r.id: len(r.windows) for r in ctx.provider.get_state().regions if r.windows}
        targets = {e["target_region"] for e in entries}
        overlap = targets & occupied.keys()
        if overlap:
            count = sum(occupied[region] for region in overlap)
            return False, {
                "restore_entries": entries,
                # The windows on these workspaces are closed before the
                # layout is loaded.
                "kill_regions": list(overlap),
                "confirm_text": f"Load? Closes {count} window{'s' if count > 1 else ''}",
                "dismiss_after_confirm": False,
                "module": "winrestore",
            }

        ctx.restore.begin(entries)
        # Select the current workspace in the sidebar, see
        # ActionContext.reselect_region_id.
        ctx.reselect_region_id = ctx.provider.get_state().focused_region_id
        _expanded_slot = None
        return False, None

    if action == "del":
        if not path.exists():
            ctx.toast_message = "Nothing is saved here"
            return False, None
        return False, {
            "command": f"rm {shlex.quote(str(path))}",
            "shell_true": False,
            "confirm_text": f"Delete layout {slot}?",
            "dismiss_after_confirm": False,
            "module": "winrestore",
        }

    if action == "name":
        start_naming(slot, _slot_name(cfg, slot))
        return False, None

    return False, None


HANDLERS = {
    "winrestore_row": handle_row,
    "winrestore_action": handle_action,
}
