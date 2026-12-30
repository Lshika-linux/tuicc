"""The contract for all WM providers.

The core and the modules use only this interface. They never use a WM
directly.
"""

from abc import ABC, abstractmethod

from tuicc.model import WMState

class Provider(ABC):
    @abstractmethod
    def get_state(self) -> WMState:
        """Return the current window-manager state as a WMState."""
        raise NotImplementedError

    @abstractmethod
    def focus_region(self, region_id: str) -> None:
        """Switch the WM's focus to the given region (e.g. workspace)."""
        raise NotImplementedError

    @abstractmethod
    def focus_window(self, window_id: str) -> None:
        """Switch the WM's focus to the given window."""
        raise NotImplementedError

    @abstractmethod
    def move_window_to_region(self, window_id: str, region_id: str) -> None:
        """Move the given window to the given region, without changing
        which region is currently visible.
        """
        raise NotImplementedError

    @abstractmethod
    def close_window(self, window_id: str) -> None:
        """Close a window. This is necessary for all providers."""
        raise NotImplementedError

    def mark_self(self, app_id: str | None = None) -> None:
        """Mark the window of tuicc, so that get_state() leaves it out.

        If app_id is given, the window with that app_id is marked. If not,
        the focused window is marked, which can be incorrect, see
        CLAUDE/NOTES/known-limitations.md#mark-self-focus-race. Optional,
        see design-decisions.md#optional-provider-methods.
        """
        pass

    def cleanup_stale_self_marks(self) -> None:
        """Remove marks of tuicc from windows that are not tuicc.

        mark_self() can mark an incorrect window if it does not get an
        app_id. That window would then be invisible in tuicc. This runs one
        time at the start, before mark_self(). Optional, the default does
        nothing.
        """
        pass

    def self_focused(self) -> bool | None:
        """True if the window of tuicc has the focus, None if this is not
        known.

        get_state() leaves out tuicc, so it does not show when tuicc hides
        and shows again on the same workspace. frame_update.py uses this to
        find that. Optional, the default is None.
        """
        return None

    def can_hide_self(self) -> bool:
        """True if dismiss_self() can hide the window of tuicc.

        Without an app_id, the mark can be on the terminal of the user, and
        dismiss_self() would hide that. See
        CLAUDE/NOTES/known-limitations.md#first-run-dismiss-hides-terminal.
        The default is False.
        """
        return False

    def subscribe_changes(self, on_change, on_lost) -> bool:
        """Start calling on_change() (from a background thread) whenever
        the WM tree changes, and on_lost() once if that stops. Returns
        whether it started. Optional, default False: tree_refresh.py
        then re-reads the tree every frame, the original behavior.
        """
        return False

    def dismiss_self(self) -> None:
        """Hide the window of tuicc. The process continues, see
        CLAUDE/NOTES/design-decisions.md#dismiss-vs-quit. Optional, the
        default does nothing.
        """
        pass

    def focus_self(self, fullscreen: bool = False, next_window: str | None = None) -> None:
        """Give the focus back to the window of tuicc.

        pending_moves.process() calls this after a new window took the
        focus. Without it, the user types into the new window, see
        CLAUDE/NOTES/wm-quirks.md#focus-on-map-stealing. fullscreen turns
        fullscreen on again, see #fullscreen-drop-on-map.

        next_window is the window that gets the focus when tuicc hides. It
        has the focus for a moment before tuicc gets it, see
        CLAUDE/NOTES/design-decisions.md#launched-window-is-next. Optional,
        the default does nothing.
        """
        pass

    def focus_in_passing(self, window_id: str, fullscreen: bool = False) -> None:
        """Give the focus to a window and immediately back to tuicc.

        This runs before a new window moves to a different workspace. It is
        then the window that gets the focus there. The user must not see
        this, and the sequence of windows on the workspace of tuicc must not
        change. The window can be floating after this, because the placement
        comes next. Optional. The default does nothing, which is correct for
        a WM that does this itself (i3).
        """
        pass

    def no_focus_next_window(self, pid: int) -> None:
        """Tell the WM not to focus the next window of this process.

        This runs immediately after spawn_detached(). It does not work for
        all apps, so focus_self() is still necessary. See
        CLAUDE/NOTES/wm-quirks.md#no-focus-pid-criteria and
        known-limitations.md#fork-exec-pid-mismatch. Optional, the default
        does nothing.
        """
        pass

    def wm_config(self):
        """The names of the workspaces and the rules from the config of the WM,
        see wm_config_parser.py.

        This runs one time at the start. Optional. If the result is None,
        tuicc uses only the workspaces that exist.
        """
        return None

    def resolve_pid(self, window_id: str) -> int | None:
        """The process id of a window, or None.

        This is for a WM that does not give the pid in get_state(), such as
        i3. It can be slow, so do not call it for all windows in each frame.
        Optional, the default is None.
        """
        return None

    def set_floating_geometry(self, window_id: str, region_id: str, rect: tuple[float, float, float, float]) -> None:
        """Float window_id on region_id at rect (normalized 0..1 within
        that region), moving it there if it isn't there yet. Optional,
        default no-op: a WM with no floating concept leaves the window
        wherever it is.
        """
        pass

    def place_tiled(self, window_id: str, region_id: str, new_group: str | None = None) -> str | None:
        """Put a window on a workspace as a tile, outside all stacks and tabs
        that are there.

        If new_group is "stacked" or "tabbed", the window becomes the only
        member of a new group. The result is the id of that group for
        move_window_to_group(). Optional. The default moves the window and
        returns None.
        """
        self.move_window_to_region(window_id, region_id)
        return None

    def arrange_tiled(self, region_id: str, tree: dict) -> bool:
        """Put open windows on a workspace in the arrangement of `tree`.

        `tree` comes from get_tiled_tree(), with the current window ids. The
        focus does not change. If the result is False, the sizes are not set
        yet, and size_tiled() must do it when the workspace is visible.
        Optional. The default only moves the windows.
        """
        if tree["type"] == "window":
            self.move_window_to_region(tree["window_id"], region_id)
        else:
            for child in tree["children"]:
                self.arrange_tiled(region_id, child)
        return True

    def size_tiled(self, tree: dict) -> bool:
        """The sizes only, for a tree arrange_tiled() returned False for.
        Returns False if it is still too early."""
        return True

    def get_tiled_tree(self, region_id: str) -> dict | None:
        """How the tiled windows on region_id are nested, see tiled_tree.py
        for the shape. Optional, default None: a WM without such a tree,
        or nothing tiled there. winrestore.py then saves which windows
        there are, but not how they're arranged.
        """
        return None

    def list_container_groups(self, region_id: str) -> list[dict]:
        """The stacks and tab groups on a workspace, with their labels ("S1",
        "T1").

        The launcher uses them for "into S1". See
        tiled_tree.list_container_groups(). Optional, the default is an
        empty list.
        """
        return []

    def move_window_to_group(self, window_id: str, container_id: str) -> bool:
        """Put a window into this stack or tab group, see
        tiled_tree.move_window_to_group().

        Return False if this does not work. The caller then uses "tiled".
        Optional, the default is False.
        """
        return False

    def copy_to_clipboard(self, text: str) -> bool:
        """Copy text to the clipboard and return True if this worked.

        This is in the provider, because sway needs a Wayland program
        (wl-copy) and i3 an X11 program (xclip). If the program is not
        installed, the result is False. Optional, the default is False.
        """
        return False
