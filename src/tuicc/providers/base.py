"""
The contract every WM provider must fulfil.

Core code and modules only ever talk to this interface
 — never to any WM-specific tool directly.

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
        """Close the given window. Required, not optional like
        mark_self/resolve_pid/set_floating_geometry below — every WM
        worth supporting can close a window; there's no meaningful
        degraded case to fall back to the way there is for marks or
        floating-window geometry.
        """
        raise NotImplementedError

    def mark_self(self, app_id: str | None = None) -> None:
        """Mark tuicc's own window (called once at startup) so get_state()
        excludes it from the Windows it reports. app_id, if given, tells
        what to look for instead of "whatever's focused at call time" — see
        CLAUDE/NOTES/known-limitations.md#mark-self-focus-race for the
        race that fallback has, and design-decisions.md
        #optional-provider-methods for why this defaults to a no-op.
        """
        pass

    def cleanup_stale_self_marks(self) -> None:
        """Strips a _tuicc_self_<pid> mark sitting on the WRONG window —
        the concrete, checkable damage mark_self()'s known focus-race
        fallback can leave behind (see that method's own docstring): an
        earlier tuicc launch raced against whatever was focused at that
        moment and marked an unrelated window instead of its own,
        leaving that window silently excluded from get_state() forever
        after (found live, confirmed: a stray mark from an earlier test
        launch hid a real, unrelated app from tuicc's own sidebar/
        preview with no error anywhere). Called once at startup, BEFORE
        mark_self() marks the current instance's own window, so a
        leftover bad mark from a previous run never gets the chance to
        keep hiding an unrelated window this session. Optional, default
        no-op: sway/i3 both implement it via the same mark mechanism
        mark_self()/dismiss_self() already use.
        """
        pass

    def self_focused(self) -> bool | None:
        """Whether tuicc's own marked window is currently the WM-focused
        window. None if indeterminate — mark_self() hasn't run/found
        anything yet, or this provider has no marks concept at all — same
        "can't tell" convention every other optional method here uses,
        never a guess. Used to detect a genuine resummon (dismissed then
        shown again) even when the underlying workspace never changes —
        get_state()/WMState.focused_region_id alone can't see this,
        since tuicc filters its own window out of everything it reports
        (see mark_self()'s own docstring for why). Found live: dismissing
        and resummoning via the user's own WM keybind — the common case,
        talking to sway/i3 directly, never going through tuicc's own
        code at all — left stale menu/prompt state and a stale sidebar
        selection in place, since neither of tuicc's other two signals
        (a dismiss going through its own action handlers, or the
        focused workspace actually changing) fired for that scenario.
        Optional, default no-op returning None: a WM with no marks
        concept just can't support this signal.
        """
        return None

    def can_hide_self(self) -> bool:
        """Whether dismiss_self() will actually hide tuicc's window. A
        mark placed by the focus-based fallback (no self_app_id) may sit
        on the user's own terminal or another app, so hiding it would
        send that window to the scratchpad instead — see
        CLAUDE/NOTES/known-limitations.md#first-run-dismiss-hides-terminal.
        Default False: a provider without dismiss_self() can't hide.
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
        """Hide tuicc's own window without ending the process — see
        CLAUDE/NOTES/design-decisions.md#dismiss-vs-quit. Optional,
        default no-op: sway/i3 implement it via the same mark
        mark_self() applies, immune to that method's fallback race.
        """
        pass

    def focus_self(self, fullscreen: bool = False, next_window: str | None = None) -> None:
        """Reclaim keyboard focus for tuicc's own window — called by
        pending_moves.process() after it has placed a launched window.
        Severe if unimplemented: see CLAUDE/NOTES/wm-quirks.md
        #focus-on-map-stealing. fullscreen re-asserts that state, see
        #fullscreen-drop-on-map. next_window is who the WM should give
        the focus to once tuicc is out of the way: it gets the focus
        first, for an instant nobody sees, see
        CLAUDE/NOTES/design-decisions.md#launched-window-is-next.
        Optional, default no-op.
        """
        pass

    def focus_in_passing(self, window_id: str, fullscreen: bool = False) -> None:
        """Gives window_id the focus and takes it straight back for
        tuicc's own window. Called for a launched window just before it's
        placed on another workspace, so that it's the one the WM gives
        the focus to over there. Nobody may see it, and whose turn it is
        on tuicc's own workspace has to stay as it was. May leave the
        window floating: place_tiled() and the like come next. Optional,
        default no-op, which is right for a WM that puts a window that
        was moved to a workspace first in line there by itself (i3).
        """
        pass

    def no_focus_next_window(self, pid: int) -> None:
        """Ask the WM not to auto-focus the next window from pid, called
        right after spawn_detached() returns. A root-cause complement to
        focus_self(), not a replacement — see CLAUDE/NOTES/wm-quirks.md
        #no-focus-pid-criteria for why pid (not class/app_id) and why i3
        can't do it, and CLAUDE/NOTES/known-limitations.md
        #fork-exec-pid-mismatch for when it silently no-ops. Optional,
        default no-op.
        """
        pass

    def wm_config(self):
        """Best-effort WmConfigInfo (wm_config_parser.py) parsed from the
        WM's own config text — see that module's docstring for the full
        reasoning (GitHub issue #9) and its real, documented limits.
        Called once at startup (app_setup.py), not per-frame — this
        doesn't change except on a WM config reload, unlike get_state();
        see RenderContext.wm_config's own docstring. Optional, default
        None: a WM whose IPC protocol has no config-introspection
        message at all just gets no extra defaults — modules already
        union this against whatever regions genuinely exist, so None
        degrades to exactly today's behavior, not a crash.
        """
        return None

    def resolve_pid(self, window_id: str) -> int | None:
        """Best-effort process id for the window's owning process — used
        by pending_moves.py's own pid-tier launcher-spawn matching and
        by sysmon.py's per-window CPU/RAM aggregation. Not part of the
        per-frame get_state() path. Optional, default no-op returning
        None: only needed for a WM whose get_state() doesn't already put
        pid on Window (sway does; i3.py resolves via X11 _NET_WM_PID).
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
        """Tile window_id on region_id without joining a stack/tabs that
        are already there. new_group ("stacked"/"tabbed") makes it the
        only member of a new group and returns that group's id for
        move_window_to_group(). Optional, the default is a plain
        move_window_to_region() and None: on a WM without groups there
        is nothing to stay out of.
        """
        self.move_window_to_region(window_id, region_id)
        return None

    def get_tiled_tree(self, region_id: str) -> dict | None:
        """Best-effort tiled/stacked/tabbed layout tree for region_id's
        own workspace, walked straight off the WM's raw IPC tree (never
        WMState — Region.windows is a flat list, see model.py's own
        docstring, so there's no split/stacked/tabbed structure to read
        off it) — see tiled_tree.py's capture_tiled_tree() for the
        actual walk. winrestore.py's own "save" branch calls this per
        region; a None here (or an empty tiled area) falls back to its
        existing flat per-window capture for that one region, same
        graceful per-region degradation as every other optional method
        here degrades per-provider. Optional, default None: a WM whose
        IPC has no tree/split concept at all (or one not yet wired up)
        just never gets a tree captured for any region.
        """
        return None

    def set_container_layout(self, window_id: str, layout: str) -> str | None:
        """Groups window_id together with its current container siblings
        under a new (or already-existing, extended) parent container of
        the given layout ("splith"/"splitv"/"stacked"/"tabbed" — the one
        "stacked"->"stacking" set-vs-read spelling asymmetry is handled
        inside tiled_tree.set_container_layout(), not by callers), and
        returns that container's own con id — a stable handle for
        moving the whole group as one unit or folding a further sibling
        into it later. Replaces the retired append_layout mechanism
        (see CLAUDE/NOTES/design-decisions.md
        #append-layout-doesnt-exist-on-sway for why, and
        winrestore.py's TreeBuildState/advance_tree_build() for how
        this is actually driven, one grouping call at a time, as real
        windows finish spawning). Returns None on any failure — the
        caller's own abort path (advance_tree_build()'s docstring)
        handles that by falling back to flat placement for whatever
        didn't make it. Optional, default None: a WM without a `layout`
        concept (Hyprland/niri/scroll, or just not implemented yet)
        always degrades to flat target_region placement, unchanged.
        """
        return None

    def list_container_groups(self, region_id: str) -> list[dict]:
        """Every top-level stacked/tabbed group already sitting on
        region_id's own workspace, labeled S1/S2/T1/... in on-screen
        order — see tiled_tree.list_container_groups()'s own docstring
        for the exact shape and the "top-level only" scoping. Used by
        the launcher's placement-mode picker (modules/launcher.py's
        LauncherState.placement_mode) to offer "launch into S1" etc.
        as real, named choices, not just a generic "stacked"/"tabbed".
        Optional, default `[]`: a WM without a tree/group concept just
        never offers an existing-group target, same graceful
        degradation as get_tiled_tree()'s own None default.
        """
        return []

    def move_window_to_group(self, window_id: str, container_id: str) -> bool:
        """Moves window_id to join container_id SPECIFICALLY — see
        tiled_tree.move_window_to_group()'s own docstring for the
        mark-based mechanism and why set_container_layout() alone can't
        do this (it only ever groups with whatever's already on a
        workspace, no way to pick between two coexisting groups).
        Returns whether it actually worked; the caller (main.py's
        launcher confirm handling) falls back to plain `tiled`
        placement when this isn't supported or fails, same as every
        other optional-degrades-to-simpler-behavior method here.
        Optional, default False.
        """
        return False

    def copy_to_clipboard(self, text: str) -> bool:
        """Copy text to the system clipboard — sysmon.py's diagnostics
        row uses this so a real journal/kernel error dump can be
        pasted elsewhere (a search engine, a bug report, a support
        forum) instead of only ever being readable inside tuicc's own
        narrow preview box. Genuinely tied to the DISPLAY SERVER
        (Wayland vs X11), not the WM itself, but that maps 1:1 onto
        this codebase's own sway/i3 provider split (sway = Wayland,
        i3 = X11), so it lives here rather than as a separate
        registry the way audio/connectivity's real multi-backend
        cases need. Optional, default no-op returning False: sway/i3
        both implement it via an external CLI tool (wl-copy / xclip)
        that might not be installed — same missing-binary-is-not-an-
        error tolerance as brightness.py/cava's own external tools.
        Returns whether it actually worked, so a caller can choose to
        surface a failure rather than silently claim success.
        """
        return False
