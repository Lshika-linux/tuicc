"""Layout engine: changes a Layout into boxes in terminal cells.

    Layout (ratios 0..1) + terminal size  ─>  compute_boxes()  ─>  {name: (x, y, w, h)}

Each box is calculated from its own values. There are three exceptions. They
work the same way for heights (h/fh) and widths (w/fw):

1. A fixed box (fh/fw) does not become smaller. If it would go over the
   edge of the terminal, it moves back. See _natural_rect().
2. If two fixed boxes would overlap, the one that is nearer to the start
   moves. See _chain_fixed_boxes().
3. If a flexible box (h/w) would overlap a fixed box, the flexible box
   becomes smaller, down to 0. render.py does not draw a box of size 0.
   See _squeeze_one_axis().

They run in this sequence, so that a flexible box uses the last position of
the fixed ones. Two flexible boxes do not change each other.

The functions work for both axes. pos_i/size_i are the indexes of the axis
that is calculated: 0/2 for x/w, 1/3 for y/h. cross_pos_i/cross_size_i are
the other axis. Two boxes can only overlap if they share cells on that axis.

For the reasons, see CLAUDE/NOTES/design-decisions.md#layout-engine-passes.
"""

from tuicc.layout import Layout

# An overlap of 1 cell on the other axis does not count. The edges of two
# boxes are rounded separately, so boxes that touch can overlap by 1 cell at
# some terminal sizes. If this counted, they would disappear and come back
# while the size changes.
MIN_MEANINGFUL_OVERLAP_CELLS = 1


def _natural_rect(box, term_width: int, term_height: int) -> tuple[int, int, int, int]:
    """The position of each box from its own values only. A fixed box moves
    back if it would go over the edge of the terminal.
    """
    if box.fw is not None:
        w = box.fw
        x = round(box.x * term_width)
        if x + w > term_width:
            x = max(term_width - w, 0)
    else:
        x = round(box.x * term_width)
        w = round(box.w * term_width)

    if box.fh is not None:
        h = box.fh
        y = round(box.y * term_height)
        if y + h > term_height:
            y = max(term_height - h, 0)
    else:
        y = round(box.y * term_height)
        h = round(box.h * term_height)

    return (x, y, w, h)


def _chain_fixed_boxes(layout: Layout, resolved: dict, *, fixed_attr: str,
                        pos_i: int, size_i: int, cross_pos_i: int, cross_size_i: int) -> None:
    """Move fixed boxes that would overlap. This changes `resolved`.

    It starts with the box nearest to the far edge. Each next box must end
    where the box before it starts. If the terminal is too small for all of
    them, the last ones are at 0 and can still overlap. fixed_attr is "fh"
    or "fw".
    """
    ordered = sorted(
        (b for b in layout.boxes if getattr(b, fixed_attr) is not None),
        key=lambda b: resolved[b.name][pos_i],
        reverse=True,
    )
    for box in ordered:
        rect = list(resolved[box.name])
        pos, size = rect[pos_i], rect[size_i]
        wall = None
        for other in ordered:
            if other is box:
                continue
            orect = resolved[other.name]
            opos = orect[pos_i]
            if opos < pos:
                continue  # its position is not calculated yet
            cross_overlap = (
                min(rect[cross_pos_i] + rect[cross_size_i], orect[cross_pos_i] + orect[cross_size_i])
                - max(rect[cross_pos_i], orect[cross_pos_i])
            )
            if cross_overlap <= MIN_MEANINGFUL_OVERLAP_CELLS:
                continue
            if wall is None or opos < wall:
                wall = opos
        if wall is not None and pos + size > wall:
            pos = max(wall - size, 0)
        rect[pos_i] = pos
        resolved[box.name] = tuple(rect)


def _squeeze_one_axis(rect: list, other_rects: list, *,
                       pos_i: int, size_i: int, cross_pos_i: int, cross_size_i: int) -> list:
    """Make a flexible box smaller if it would overlap a fixed box, and return
    the new rect.

    A fixed box before it moves its start. A fixed box after it, or at the
    same position, moves its end. If no space remains, the size is 0.
    other_rects contains only fixed boxes, and their positions do not change
    any more.
    """
    pos, size = rect[pos_i], rect[size_i]
    low_bound, high_bound = pos, pos + size
    for orect in other_rects:
        cross_overlap = (
            min(rect[cross_pos_i] + rect[cross_size_i], orect[cross_pos_i] + orect[cross_size_i])
            - max(rect[cross_pos_i], orect[cross_pos_i])
        )
        if cross_overlap <= MIN_MEANINGFUL_OVERLAP_CELLS:
            continue  # no shared cells on the other axis
        opos = orect[pos_i]
        if opos < pos:
            low_bound = max(low_bound, opos + orect[size_i])
        else:
            high_bound = min(high_bound, opos)
    pos = max(pos, low_bound)
    size = max(high_bound - pos, 0)
    new_rect = list(rect)
    new_rect[pos_i] = pos
    new_rect[size_i] = size
    return new_rect


def compute_boxes(layout: Layout, term_width: int, term_height: int) -> dict[str, tuple[int, int, int, int]]:
    natural = {box.name: _natural_rect(box, term_width, term_height) for box in layout.boxes}

    resolved = dict(natural)
    _chain_fixed_boxes(layout, resolved, fixed_attr="fh", pos_i=1, size_i=3, cross_pos_i=0, cross_size_i=2)
    _chain_fixed_boxes(layout, resolved, fixed_attr="fw", pos_i=0, size_i=2, cross_pos_i=1, cross_size_i=3)

    # Calculate all heights before the widths. When a box becomes lower, it
    # can stop being next to its neighbor. If the neighbor became narrower
    # before that, there would be a hole.
    squeezed = dict(resolved)
    for box in layout.boxes:
        if box.h is not None:
            fixed = [resolved[o.name] for o in layout.boxes if o is not box and o.fh is not None]
            squeezed[box.name] = tuple(_squeeze_one_axis(list(resolved[box.name]), fixed, pos_i=1, size_i=3, cross_pos_i=0, cross_size_i=2))
    result = {}
    for box in layout.boxes:
        rect = squeezed[box.name]
        if box.w is not None:
            fixed = [squeezed[o.name] for o in layout.boxes if o is not box and o.fw is not None]
            rect = tuple(_squeeze_one_axis(list(rect), fixed, pos_i=0, size_i=2, cross_pos_i=1, cross_size_i=3))
        result[box.name] = rect
    return result
