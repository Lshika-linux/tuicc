"""The data model of tuicc. All providers change the data of their WM into
these types.

    WM -> provider -> these types -> modules

Only the providers know the WM. All other code uses only these types.
"""

from dataclasses import dataclass, field


@dataclass
class Window:
    id: str
    app_id: str
    title: str
    focused: bool
    rect: tuple[float, float, float, float]  # x, y, w, h, 0..1 of the region
    floating: bool = False
    # The process of the window. None if the WM does not give it (i3).
    pid: int | None = None
    # Stacks and tab groups. Their windows have the same position, and only
    # one is visible.
    #
    # - tab_group_id: the same for all windows of a group, None outside a
    #   group.
    # - tab_group_layout: "stacked" (one title row for each window) or
    #   "tabbed" (one row for all titles).
    # - tab_active: True if this window is visible in its group. Outside a
    #   group it is always False.
    tab_group_id: str | None = None
    tab_group_layout: str | None = None
    tab_active: bool = False
    # The slot of the group that contains this window. A slot is one title
    # of the group. It can contain more than one window if it is divided.
    # The windows of one slot are visible together. See
    # tab_groups.tab_info_by_leaf_id().
    tab_slot_id: str | None = None
    # Different for two windows that get the same id one after the other.
    # None if the WM never uses an id again (sway).
    id_owner: str | None = None

@dataclass
class Region:
    id: str
    name: str
    windows: list[Window] = field(default_factory=list)
    focused: bool = False
    active: bool = True


@dataclass
class WMState:
    regions: list[Region] = field(default_factory=list)
    focused_region_id: str | None = None
    # The workspace of tuicc, which is not in Region.windows. None if tuicc
    # is hidden or if this is not known.
    self_region_id: str | None = None
    # Windows the WM keeps out of sight without closing them: sway's and
    # i3's scratchpad. Their rect says nothing. Empty for a WM without
    # such a thing.
    parked: list[Window] = field(default_factory=list)

    def all_windows(self) -> list[Window]:
        """Every open window, the parked ones included."""
        return [w for region in self.regions for w in region.windows] + self.parked
