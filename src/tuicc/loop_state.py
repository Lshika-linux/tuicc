"""LoopState: the values of the main loop that must stay from one frame to the
next.

Values that are calculated again in each frame (boxes, size of the terminal,
WM state, nav items) are not here. main.py and frame_update.py decide when
to change a field. See CLAUDE/NOTES/design-decisions.md#loopstate-migration.
"""

import time
from dataclasses import dataclass, field


@dataclass
class LoopState:
    # The last item gets the keys. "normal" is always the first item:
    # letters then go to the launcher. The browsing level of resize mode is
    # not in this list, see
    # CLAUDE/NOTES/design-decisions.md#mode-stack-phase-1.
    mode_stack: list[str] = field(default_factory=lambda: ["normal"])

    # The message at the top of the screen. All parts of tuicc use it, not
    # only resize mode.
    resize_message: str | None = None
    resize_message_until: float = 0.0
    # True if the message is about a problem. It is then in the urgent
    # color.
    resize_message_urgent: bool = False

    # The curses color pairs of the theme. A change of the theme replaces
    # them. The first value comes from app_setup.build_app().
    theme_pairs: dict = field(default_factory=dict)

    # A question that the user must answer, see
    # actions.handle_pending_confirm().
    pending_confirm: dict | None = None
    # True from dismiss_self() until the next key, see
    # CLAUDE/NOTES/known-limitations.md#dismissed-reset-timing.
    dismissed: bool = False
    # The workspace that had the focus before tuicc. Esc goes back to it if
    # return_to_origin is on. frame_update.py sets it.
    last_focused_region_id: str | None = None
    origin_region_id: str | None = None
    # True for the one frame after tuicc has taken the focus back from a
    # window it launched: neither the user going elsewhere nor being
    # summoned again, so whatever is selected or being typed stays.
    expect_focus_reclaim: bool = False
    # Until when frames follow each other quickly, because tuicc has just
    # been summoned and everything is being polled anew.
    catching_up_until: float = 0.0
    # window id -> pid, only for i3. sway gives the pid in Window.pid.
    resolved_pid_cache: dict = field(default_factory=dict)

    # The selected item, the workspace for the preview and the launcher, and
    # the active module.
    #
    # navigation.resolve_selection() keeps these three correct. Do not set
    # only one of them. There is one exception: when an empty module becomes
    # active, selected_id is None.
    active_module: str | None = None
    selected_id: str | None = None
    focus_id: str | None = None

    # The number of lines in the preview in the last frame. When it changes,
    # main.py draws the full screen again, because of wide characters. To do
    # this in each frame would make the screen flicker. See
    # CLAUDE/NOTES/design-decisions.md#rwb-wide-character-corruption.
    last_preview_line_count: int = 0
    # The result of provider.self_focused() in the last frame.
    # frame_update.py uses it to find that tuicc was shown again, see
    # Provider.self_focused().
    self_was_focused: bool = False


def push_mode(loop_state: LoopState, name: str) -> None:
    """Add a mode, but only if it is not already the last one.

    Some conditions are true in many frames, for example while iwd asks for
    a password. The mode must be in the list only one time. If not, one Esc
    is not sufficient to close it.
    """
    if loop_state.mode_stack[-1] != name:
        loop_state.mode_stack.append(name)


def pop_mode(loop_state: LoopState) -> None:
    """Remove the last mode. "normal" always stays, because mode_stack must not
    be empty.
    """
    if loop_state.mode_stack[-1] != "normal":
        loop_state.mode_stack.pop()


def show_toast(loop_state: LoopState, message: str, seconds: float, urgent: bool = False) -> None:
    """Show a message at the top of the screen for some time. It replaces the
    message before it.
    """
    loop_state.resize_message = message
    loop_state.resize_message_until = time.monotonic() + seconds
    loop_state.resize_message_urgent = urgent
