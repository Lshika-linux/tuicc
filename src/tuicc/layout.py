"""Layout model: the position of each module, as parts (0..1) of the terminal.
layout_engine.py changes it into cells.

Each box has its own values. A change of one box does not change a different
box.

Each axis has two possible units, and a box must use one of them:
- w, h: a part of the terminal. For content that can have any size (sidebar,
  preview).
- fw, fh: a fixed number of columns or rows. For lists and tables, which
  need all of their rows (control, media), and for bars.

If the terminal is too small, layout_engine.py moves or shrinks boxes on the
screen. The values here do not change.

fh_auto: fh is calculated from the content of the module at each load, see
render.apply_auto_fh() and the required_fh() of the modules. Thus the box
also fits when the user adds a toggle. When the user changes the height in
resize mode, fh_auto becomes False and the new height stays.
"""

from dataclasses import dataclass, field


@dataclass
class ModuleBox:
    name: str
    x: float   # ratio 0..1, scales with terminal width
    y: float   # ratio 0..1, scales with terminal height
    w: float | None = None  # part of the terminal width, or use fw
    h: float | None = None  # part of the terminal height, or use fh
    fw: int | None = None  # fixed number of columns
    fh: int | None = None  # fixed number of rows
    fh_auto: bool = False  # calculate fh from the content
    clickable: bool = True


@dataclass
class Layout:
    boxes: list[ModuleBox] = field(default_factory=list)


def boxes_to_toml_data(boxes: list[ModuleBox]) -> dict:
    """Change boxes into the data of a preset file, the opposite of
    config.build_layout_from_preset().

    Each box keeps its units (w or fw, h or fh). fh_auto is written only if
    it is True.
    """
    data = []
    for box in boxes:
        entry = {"name": box.name, "x": box.x, "y": box.y}
        if box.fw is not None:
            entry["fw"] = box.fw
        else:
            entry["w"] = box.w
        if box.fh is not None:
            entry["fh"] = box.fh
            if box.fh_auto:
                entry["fh_auto"] = True
        else:
            entry["h"] = box.h
        data.append(entry)
    return {"box": data}
