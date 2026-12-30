"""Navigation: the items that can be selected, and how to move between them.

Each module gives a list of NavItem. This file does not know which module an
item belongs to or what it does.

There are two ways to select an item:
- Tab and Shift+Tab (also arrows, and hjkl in vim mode): the next or
  previous item of the module. After the last item comes the next module.
- A global shortcut (Ctrl+key).

The functions for one module return None at its end. The caller then goes to
the next module.
"""

from dataclasses import dataclass


@dataclass
class NavItem:
    id: str
    rect: tuple[float, float, float, float]  # x, y, w, h (0..1), the same units as ModuleBox
    hotkey: str | None = None
    focus_target: str | None = None
    target_kind: str = "region"
    # (text, color_pair) lines that the preview shows while this item is
    # selected, or None.
    preview_text: list[tuple[str, int]] | None = None
    # True if preview_text is about a problem. The border of the preview is
    # then urgent.
    preview_urgent: bool = False
    # (text, color_pair) lines for a separate box at the bottom of the
    # preview, or None. It tells the user which keys work now.
    preview_footer: list[tuple[str, int]] | None = None
    # Data that the module draws in the preview itself, or None. The preview
    # gives it to the function in render.PREVIEW_RENDERERS and does not know
    # what it contains. See
    # CLAUDE/NOTES/design-decisions.md#module-self-sufficiency-vs-preview.
    preview_data: object | None = None


def tab_order(items: list[NavItem], mode: str = "columns_first") -> list[NavItem]:
    if mode == "columns_first":
        key = lambda item: (item.rect[0], item.rect[1])
    elif mode == "rows_first":
        key = lambda item: (item.rect[1], item.rect[0])
    else:
        raise ValueError(f"Unknown tab_order mode: {mode!r}. Expected 'columns_first' or 'rows_first'.")

    return sorted(items, key=key)


def hotkey_map(items: list[NavItem]) -> dict[str, NavItem]:
    result = {}
    for item in items:
        if item.hotkey is not None:
            if item.hotkey in result:
                raise ValueError(f"Duplicate hotkey {item.hotkey!r}: used by both {result[item.hotkey].id!r} and {item.id!r}")
            result[item.hotkey] = item

    return result


def module_of_item(item: NavItem) -> str:
    """The module name an item belongs to, derived from its id's
    "modulename:id" convention.
    """
    return item.id.split(":")[0]


def same_row_neighbor(
    items: list[NavItem], selected_id: str | None, direction: int, wrap: bool = False,
) -> NavItem | None:
    """The next item to the left (-1) or right (+1) in the same module and the
    same row, or None.

    This is for rows with more than one item, such as LOAD/SAVE/DEL/NAME. If
    wrap is True, the first item comes after the last one.
    """
    if selected_id is None:
        return None
    current = next((item for item in items if item.id == selected_id), None)
    if current is None:
        return None
    module = module_of_item(current)
    row_items = sorted(
        (item for item in items if module_of_item(item) == module and item.rect[1] == current.rect[1]),
        key=lambda item: item.rect[0],
    )
    index = row_items.index(current) + direction
    if wrap:
        return row_items[index % len(row_items)]
    if 0 <= index < len(row_items):
        return row_items[index]
    return None


def first_item_in_module(items: list[NavItem], module_name: str) -> NavItem | None:
    for item in items:
        if module_of_item(item) == module_name:
            return item
    return None


# A value for ctx.selected_id that means "the last item of the module". No
# item has this id. A module that scrolls gives only the items near the
# selection, so its last item is often not in the list. main.py calls
# nav_items() again with this value when Shift+Tab enters such a module.
LAST_ITEM_QUERY = "__navigation_query_last_item__"


def last_item_in_module(items: list[NavItem], module_name: str) -> NavItem | None:
    """The last item of a module. Shift+Tab selects it when it enters the
    module from below.
    """
    result = None
    for item in items:
        if module_of_item(item) == module_name:
            result = item
    return result


def next_module_name(module_names: list[str], active_module: str | None) -> str | None:
    """The name of the next module. After the last comes the first.

    If active_module is not in the list, the result is the first module. If
    the list is empty, it is None.
    """
    if not module_names:
        return None

    current_index = 0
    if active_module in module_names:
        current_index = module_names.index(active_module)
    next_index = (current_index + 1) % len(module_names)
    return module_names[next_index]


def prev_module_name(module_names: list[str], active_module: str | None) -> str | None:
    """Mirror of next_module_name, cycling backward."""
    if not module_names:
        return None

    current_index = 0
    if active_module in module_names:
        current_index = module_names.index(active_module)
    prev_index = (current_index - 1) % len(module_names)
    return module_names[prev_index]


def next_item_across_modules(
    items: list[NavItem], module_names: list[str], active_module: str | None, selected_id: str | None
) -> NavItem | None:
    """The next item, also in a different module.

    Some modules have no items (launcher, preview, clock), so this continues
    until it finds one. If there are no items at all, the result is None.
    """
    next_item = next_item_in_module(items, active_module, selected_id)
    if next_item is not None:
        return next_item

    name = active_module
    for _ in range(len(module_names)):
        name = next_module_name(module_names, name)
        if name is None:
            return None
        candidate = first_item_in_module(items, name)
        if candidate is not None:
            return candidate
    return None


def prev_item_across_modules(
    items: list[NavItem], module_names: list[str], active_module: str | None, selected_id: str | None
) -> NavItem | None:
    """The previous item, also in a different module, see
    next_item_across_modules().
    """
    prev_item = prev_item_in_module(items, active_module, selected_id)
    if prev_item is not None:
        return prev_item

    name = active_module
    for _ in range(len(module_names)):
        name = prev_module_name(module_names, name)
        if name is None:
            return None
        candidate = last_item_in_module(items, name)
        if candidate is not None:
            return candidate
    return None


def next_item_in_module(items: list[NavItem], module_name: str, selected_id: str | None) -> NavItem | None:
    """The next item in the module, or None after the last one.

    If selected_id is not in the module, the result is its first item.
    """
    module_items = [item for item in items if module_of_item(item) == module_name]
    if not module_items:
        return None

    current_index = 0
    for i, item in enumerate(module_items):
        if item.id == selected_id:
            current_index = i
            break
    next_index = current_index + 1
    if next_index >= len(module_items):
        return None
    return module_items[next_index]


def prev_item_in_module(items: list[NavItem], module_name: str, selected_id: str | None) -> NavItem | None:
    """The previous item in the module, or None before the first one."""
    module_items = [item for item in items if module_of_item(item) == module_name]
    if not module_items:
        return None

    current_index = 0
    for i, item in enumerate(module_items):
        if item.id == selected_id:
            current_index = i
            break
    prev_index = current_index - 1
    if prev_index < 0:
        return None
    return module_items[prev_index]


def resolve_selection(item: NavItem, focus_id: str | None) -> tuple[str, str, str | None]:
    """The new (selected_id, active_module, focus_id) after an item is
    selected.

    focus_id changes only for an item that is a workspace. For all others,
    the preview continues to show the same workspace.
    """
    new_focus_id = item.focus_target if item.target_kind == "region" else focus_id
    return item.id, module_of_item(item), new_focus_id


def global_shortcut_item(global_shortcuts: dict, key: int) -> NavItem | None:
    """A NavItem for a global shortcut, or None if the key has none.

    It has no position. It only carries the target_kind, so that the action
    can run in the usual way.
    """
    shortcut = global_shortcuts.get(key)
    if shortcut is None:
        return None

    return NavItem(
        id=shortcut["item_id"],
        rect=(0, 0, 0, 0),
        focus_target=None,
        target_kind=shortcut["target_kind"],
    )
