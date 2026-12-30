"""Lists that show a fixed number of rows and scroll. The media module and the
system monitor use them.

The height of a box is fixed, but the number of players or windows is not.
Thus a list always has the same number of rows. If there are fewer items,
the other rows show "[empty - ...]".

These functions do not use curses and do not store anything.
"""

VISIBLE_SLOTS = 3


def window_start(count: int, selected_index: int | None, visible_slots: int = VISIBLE_SLOTS) -> int:
    """The index of the first visible item.

    The selected item must be visible. If it is after the first rows, it
    becomes the last visible one.
    """
    if count <= visible_slots:
        return 0
    if selected_index is None or selected_index < visible_slots:
        return 0
    return min(selected_index - visible_slots + 1, count - visible_slots)


def section_nav_indices(count: int, selected_index: int | None,
                         visible_slots: int = VISIBLE_SLOTS) -> tuple[int | None, int | None]:
    """(index before, index after) the visible items, or None if there is none.

    These two items need a NavItem, so that Tab and Shift+Tab can go to
    them. In the next frame, the list scrolls to the selected item.
    """
    if count <= visible_slots:
        return None, None
    start = window_start(count, selected_index, visible_slots)
    end = start + visible_slots
    before = start - 1 if start > 0 else None
    after = end if end < count else None
    return before, after


def section_rows(items: list | None, error: str | None, selected_index: int | None,
                  kind: str, label: str, visible_slots: int = VISIBLE_SLOTS) -> list[tuple]:
    """The rows of a list, always `visible_slots` of them.

    They are the visible items, then "[empty - <label> N]", where N is the
    number of the row. If the poll failed, the first row shows the error.
    """
    if items is None and error:
        rows = [("error", error)]
        rows += [("empty_slot", f"[empty - {label} {slot + 1}]") for slot in range(1, visible_slots)]
        return rows

    items = items or []
    count = len(items)
    start = window_start(count, selected_index, visible_slots)
    rows = []
    for slot in range(visible_slots):
        idx = start + slot
        if idx < count:
            rows.append((kind, items[idx]))
        else:
            rows.append(("empty_slot", f"[empty - {label} {slot + 1}]"))
    return rows


def header_with_count(title: str, items: list | None) -> str:
    """The header with the number of items: "Now Playing [6]". If the number is
    not known, only the title.
    """
    if items is None:
        return title
    return f"{title} [{len(items)}]"
