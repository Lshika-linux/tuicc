"""RenderContext: all the data that a module can use to draw itself and to give
its nav items.

A module takes only what it needs. Thus a new module does not change the
arguments of draw() and nav_items() in the other modules.
"""

from dataclasses import dataclass, field


@dataclass
class RenderContext:
    state: object
    selected_id: str | None
    focus_id: str | None
    theme: dict
    config: object
    pending_confirm: object = None
    active_module: str | None = None
    typing_mode: bool = False
    search_query: str = ""
    search_selected_index: int = 0
    launches: dict = field(default_factory=dict)  # launcher.LauncherState.launches
    # LauncherState.placement_mode: "tiled", "stack_new", "tab_new",
    # "floating", or the label of a group ("S1"). placement_mode_display()
    # changes it into text for the user. See
    # CLAUDE/NOTES/design-decisions.md#launcher-placement-mode.
    launcher_placement_mode: str = "tiled"
    # All modes that are possible on the selected workspace, in the sequence
    # of Tab. The groups that exist there are included. It is empty if the
    # user does not type.
    launcher_placement_options: list = field(default_factory=list)
    # The workspace the launch goes to, as the sidebar calls it. None
    # while not typing.
    launcher_target_name: str | None = None
    # LauncherState.list_rows. If it is 0, the preview does not show apps,
    # and only the box of the launcher does.
    launcher_list_rows: int = 0
    # None means that the last poll failed or is not complete. An empty list
    # means that there are no networks or devices. The two are not the same
    # for the user.
    wifi_networks: list | None = field(default_factory=list)
    bluetooth_devices: list | None = field(default_factory=list)
    wifi_error: str | None = None
    bluetooth_error: str | None = None
    # The StatusWorker for all domains. ActionContext.status is the same
    # object.
    status: object = None
    selected_item: object = None
    # render.PREVIEW_RENDERERS: module name -> function that draws in the
    # preview.
    #
    # preview.py cannot import it, because render.py imports preview.py. For
    # the data, see NavItem.preview_data.
    preview_renderers: dict = field(default_factory=dict)
    # The windows of the saved layout that is open in the Sessions module:
    # {workspace: [Window, ...]}, or None. The sidebar shows where LOAD
    # would put them.
    winrestore_preview: dict | None = None
    # {(toggle index, state index): curses color pair} for the
    # [[control.toggle.state]] entries with a color. It is made one time at
    # the start. For all others, modules/control.py uses a color of the
    # theme.
    control_colors: dict = field(default_factory=dict)
    # The CavaReader, or None if the layout has no media module.
    cava: object = None
    # A WmConfigInfo from the config of the WM, or None. It is read one time
    # at the start, because this is slow and the config rarely changes. The
    # sidebar uses it for workspaces that do not exist yet.
    wm_config: object = None
    # The module whose box shows a question that has all the keys (the
    # password of a network), None without one. See render.asked().
    question_box: str | None = None

    @property
    def question_has_keys(self) -> bool:
        """Not while a shortcut asks something on top of it."""
        return self.question_box is not None and self.pending_confirm is None

    @property
    def search_has_keys(self) -> bool:
        """A launcher search is what the user is busy with. Not while a
        question came up meanwhile (Ctrl+P, and it asks before it shuts
        down): that one has to stand out, see render.draw_all()."""
        return self.typing_mode and self.pending_confirm is None
