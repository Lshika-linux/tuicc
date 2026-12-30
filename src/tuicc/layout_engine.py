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

If the layout contains the terminal size it was made for, a different size
uses _keep_touching(). It finds which edges touch at the original size and
keeps them together. A space between boxes at the original size stays a
space. If this is not possible, the three rules above apply.

The functions work for both axes. pos_i/size_i are the indexes of the axis
that is calculated: 0/2 for x/w, 1/3 for y/h. cross_pos_i/cross_size_i are
the other axis. Two boxes can only overlap if they share cells on that axis.

For the reasons, see CLAUDE/NOTES/design-decisions.md#layout-engine-passes.
"""

from dataclasses import replace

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


def _scaled(coord: int, known: dict) -> int:
    """Calculate the new position of an edge from the nearest known edges
    before and after it. known is {original position: new position}.
    """
    if coord in known:
        return known[coord]
    before = max(c for c in known if c < coord)
    after = min(c for c in known if c > coord)
    part = (coord - before) / (after - before)
    return round(known[before] + part * (known[after] - known[before]))


def _keep_touching_one_axis(original: dict, lengths: dict, original_size: int, size: int, *,
                            pos_i: int, size_i: int, cross_pos_i: int, cross_size_i: int) -> dict | None:
    """Calculate {name: (start, end)} for the new terminal size.

    Edges that touch are in one group and get one position. A group at the
    edge of the terminal stays there. A fixed box then gives the position
    of its other edge. lengths contains only the fixed boxes. The other
    groups are scaled between the known ones.

    The result is None if a fixed box cannot keep its length.
    """
    starts = {name: r[pos_i] for name, r in original.items()}
    ends = {name: r[pos_i] + r[size_i] for name, r in original.items()}
    coords = {("start", n): c for n, c in starts.items()} | {("end", n): c for n, c in ends.items()}
    group = {edge: edge for edge in coords}

    def join(a, b):
        old, new = group[a], group[b]
        for edge, g in group.items():
            if g == old:
                group[edge] = new

    for a, ra in original.items():
        for b, rb in original.items():
            shared = (min(ra[cross_pos_i] + ra[cross_size_i], rb[cross_pos_i] + rb[cross_size_i])
                      - max(ra[cross_pos_i], rb[cross_pos_i]))
            if a != b and ends[a] == starts[b] and shared > MIN_MEANINGFUL_OVERLAP_CELLS:
                join(("end", a), ("start", b))

    new = {group[e]: 0 if c == 0 else size for e, c in coords.items() if c in (0, original_size)}
    known = {0: 0, original_size: size}
    waiting = sorted(coords, key=coords.get)
    while True:
        changed = True
        while changed:
            changed = False
            for name, length in lengths.items():
                start, end = group["start", name], group["end", name]
                if start in new and end not in new:
                    new[end] = new[start] + length
                    changed = True
                elif end in new and start not in new:
                    new[start] = new[end] - length
                    changed = True
        for edge, coord in coords.items():
            if group[edge] in new:
                known.setdefault(coord, new[group[edge]])
        waiting = [edge for edge in waiting if group[edge] not in new]
        if not waiting:
            break
        new[group[waiting[0]]] = _scaled(coords[waiting[0]], known)

    result = {name: (new[group["start", name]], new[group["end", name]]) for name in original}
    if any(result[name][1] - result[name][0] != length for name, length in lengths.items()):
        return None
    return result


def _overlap(a: tuple, b: tuple) -> bool:
    return (min(a[0] + a[2], b[0] + b[2]) > max(a[0], b[0])
            and min(a[1] + a[3], b[1] + b[3]) > max(a[1], b[1]))


def _keep_touching(layout: Layout, term_width: int, term_height: int) -> dict | None:
    """Calculate the boxes for a terminal that has a different size from the
    original one, see the start of this file.

    The result is None if the boxes do not fit: a box would have no size,
    go over an edge of the terminal, or overlap a box that it did not
    overlap before.
    """
    made_with = [replace(b, fh=b.made_with_fh) if b.made_with_fh is not None else b for b in layout.boxes]
    original = _boxes_by_rules(Layout(boxes=made_with), layout.cols, layout.rows)
    columns = _keep_touching_one_axis(
        original, {b.name: b.fw for b in layout.boxes if b.fw is not None}, layout.cols, term_width,
        pos_i=0, size_i=2, cross_pos_i=1, cross_size_i=3)
    rows = _keep_touching_one_axis(
        original, {b.name: b.fh for b in layout.boxes if b.fh is not None}, layout.rows, term_height,
        pos_i=1, size_i=3, cross_pos_i=0, cross_size_i=2)
    if columns is None or rows is None:
        return None

    result = {name: (columns[name][0], rows[name][0], columns[name][1] - columns[name][0], rows[name][1] - rows[name][0])
              for name in original}
    for name, (x, y, w, h) in result.items():
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > term_width or y + h > term_height:
            return None
    names = list(result)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if _overlap(result[a], result[b]) and not _overlap(original[a], original[b]):
                return None
    return result


def compute_boxes(layout: Layout, term_width: int, term_height: int) -> dict[str, tuple[int, int, int, int]]:
    if layout.cols is not None:
        same = (layout.cols, layout.rows) == (term_width, term_height)
        if not same or any(b.made_with_fh not in (None, b.fh) for b in layout.boxes):
            boxes = _keep_touching(layout, term_width, term_height)
            if boxes is not None:
                return boxes
    return _boxes_by_rules(layout, term_width, term_height)


def use_size_on_screen(layout: Layout, term_width: int, term_height: int) -> None:
    """Store the boxes as they are on the screen now.

    This runs before the user changes a box or saves the layout. The change
    then starts from what the user sees. A box without a size on the screen
    keeps its values, because they would be lost.

    A layout without a size only gets the size. Its values are already the
    ones that are used.
    """
    if layout.cols is not None:
        on_screen = compute_boxes(layout, term_width, term_height)
        for box in layout.boxes:
            x, y, w, h = on_screen[box.name]
            box.made_with_fh = None
            if w <= 0 or h <= 0:
                continue
            # Round, for the same reason as in resize_mode.resize_step().
            box.x, box.y = round(x / term_width, 9), round(y / term_height, 9)
            if box.w is not None:
                box.w = round(w / term_width, 9)
            if box.h is not None:
                box.h = round(h / term_height, 9)
    layout.cols, layout.rows = term_width, term_height


def _boxes_by_rules(layout: Layout, term_width: int, term_height: int) -> dict[str, tuple[int, int, int, int]]:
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
