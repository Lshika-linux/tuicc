"""Entry point: connects the config, the provider, the layout engine and the
drawing.

The reasons for decisions are in CLAUDE/NOTES/, mainly design-decisions.md.
"""

import contextlib
import curses
import dataclasses
import errno
import functools
import os
import shlex
import sys
import termios
import threading
import time
import traceback

import locale
from pathlib import Path

locale.setlocale(locale.LC_ALL, "")

# Relative to main.py, because a WM key starts tuicc from any directory.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from tuicc.config import (
    save_layout_to_preset,
    save_new_preset,
    available_preset_numbers,
    set_active_preset,
    set_theme_color,
    set_theme_colors,
    set_winrestore_name,
    get_raw_theme_values,
    get_raw_navigation_keys,
    get_raw_power_menu_actions,
    build_layout_from_preset,
    pick_preset_for_size,
    available_theme_preset_numbers,
    load_theme_preset,
    save_new_theme_preset,
)
from tuicc.loop_state import LoopState, push_mode, pop_mode, show_toast
from tuicc.wm_config_parser import bare_workspace_id, resolve_workspace_target
from tuicc.actions import spawn_detached, handle_pending_confirm, dispatch_action
from tuicc.launch_trace import LAUNCH_ENV
from tuicc.layout import ModuleBox
from tuicc.layout_engine import use_size_on_screen
from tuicc.navigation import (
    resolve_selection,
    global_shortcut_item,
    next_module_name,
    prev_module_name,
    first_item_in_module,
    next_item_across_modules,
    prev_item_across_modules,
    same_row_neighbor,
    module_of_item,
    LAST_ITEM_QUERY,
)
from tuicc.render import draw_all, ACTION_HANDLERS, MODULES, NAV_PROVIDERS, AUTO_FH_PROVIDERS, apply_auto_fh
from tuicc.render_utils import draw_status_line, flush_wide_glyphs
from tuicc.terminal import terminal_argv
from tuicc.theme import resolve_color
from tuicc.theme_setup import reassign_theme_pairs, apply_background, assign_control_toggle_pairs
from tuicc.theme_presets import preset_cycle_list, next_preset
from tuicc import app_setup, frame_update, resize_mode, help_mode, launch_counts, old_logs, pending_moves
from tuicc.modules import launcher as launcher_mode
from tuicc.modules import winrestore as winrestore_mode
from tuicc.modules import media as media_mode
from tuicc.modules import sysmon as sysmon_mode
from tuicc.modules import connectivity as connectivity_mode
from tuicc.modules import sidebar as sidebar_mode


def _what_is_wrong(error) -> str:
    """What to say about a settings file that can't be read or written."""
    if isinstance(error, OSError) and error.strerror:
        # It's written as <name>.tmp first, see config.write_atomically().
        name = Path(error.filename).name.removesuffix(".tmp") if error.filename else None
        return f"{name}: {error.strerror}" if name else error.strerror
    return f"{error} is missing" if isinstance(error, KeyError) else str(error)


@contextlib.contextmanager
def file_errors_shown(loop_state, failed, help_state=None):
    """Show a message if a settings file cannot be read or written. tuicc
    continues.

    The colors page has its own line for messages, so help_state is also
    necessary.
    """
    try:
        yield
    except (OSError, ValueError) as e:
        message = f"{failed}: {_what_is_wrong(e)}"
        show_toast(loop_state, message, 5.0, urgent=True)
        if help_state is not None:
            help_state.color_message = message


def write_crash_log(error: BaseException) -> Path | None:
    """What went wrong, for later: the terminal is gone or drawn over by
    then. None if the log can't be written either."""
    path = pending_moves.SPAWN_LOG_DIR / f"crash_{int(time.time())}.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(traceback.format_exception(error)), encoding="utf-8", errors="backslashreplace")
    except OSError:
        return None
    return path


def background_thread_failed(failed, loop_state):
    """Replace the default handler of Python, which writes the traceback on top
    of the screen.
    """
    crash_log = write_crash_log(failed.exc_value)
    show_toast(loop_state, f"Internal error: {crash_log or failed.exc_value}", 10.0, urgent=True)


def show_why_it_ended(error: Exception, crash_log: Path | None):
    """Started by a key of the window manager, tuicc has the terminal
    window to itself, and that closes as soon as tuicc is gone. So the
    window waits until the reason has been read."""
    if not sys.stdin.isatty():
        return
    print("tuicc stopped:\n\n" + "".join(traceback.format_exception_only(error)))
    if crash_log is not None:
        print(f"Details: {crash_log}\n")
    termios.tcflush(sys.stdin, termios.TCIFLUSH)  # a key pressed before is no answer
    with contextlib.suppress(EOFError, KeyboardInterrupt):
        input("Press Enter to close ")


# These functions are not in winrestore.py or sysmon.py, because they need
# config.py, and modules do not import it. See
# CLAUDE/NOTES/design-decisions.md#loopstate-migration.

def do_enter_resize(resize):
    resize_mode.enter_edit_mode(resize)


def handle_winrestore_naming(key, loop_state, cfg):
    if key == cfg.keybinds["confirm"]:
        result = winrestore_mode.apply_naming()
        if result is not None:
            slot, new_name = result
            cfg.winrestore_names[slot] = new_name or f"Slot {slot}"
            with file_errors_shown(loop_state, "Name not saved"):
                set_winrestore_name(slot, new_name)
            return False
        return True
    return winrestore_mode.handle_naming_key(key)


def handle_sysmon_nice(key, loop_state, cfg):
    if key == cfg.keybinds["confirm"]:
        try:
            return sysmon_mode.apply_nice_edit() is None
        except OSError as e:
            reason = {errno.EACCES: "only root can lower it", errno.ESRCH: "the process is gone"}.get(e.errno, e.strerror)
            show_toast(loop_state, f"Nice value not changed: {reason}", 3.0, urgent=True)
            return False
    return sysmon_mode.handle_nice_key(key)


# Browsing in the connectivity module: it gets all keys, see "level-2
# browsing" in connectivity.py. next_item_keys and prev_item_keys come from
# main(), so the vim keys also work.
def handle_connectivity_browsing(key, loop_state, cfg, status_worker, next_item_keys, prev_item_keys):
    section = connectivity_mode.browsing_section()
    if section is None:
        return False  # Not expected: frame_update.py removes this mode.

    # The forget question comes first, because it is part of browsing.
    if connectivity_mode.is_confirming_forget():
        ssid = connectivity_mode.confirming_forget_ssid()
        if key == cfg.keybinds["confirm_yes"] or key == cfg.keybinds["confirm"]:
            status_worker.request_action("wifi", "forget", ssid)
            connectivity_mode.cancel_forget()
        elif key == cfg.keybinds["confirm_no"] or key == 27:  # Escape also cancels
            connectivity_mode.cancel_forget()
        return True

    if key == 27:  # Escape
        connectivity_mode.stop_browsing()
        loop_state.selected_id = f"connectivity:{'wifi' if section == 'wifi' else 'bt'}:header"
        return False
    if key == cfg.keybinds["scan"]:
        if section == "wifi":
            status_worker.request_action("wifi", "scan", None)
        else:
            status_worker.request_action("bluetooth", "discover", None)
        connectivity_mode.flash_header_action(section, "scan")
        # A scan can be complete before it shows, see
        # guarantee_scan_blink().
        connectivity_mode.guarantee_scan_blink(section)
        return True
    items = connectivity_mode.connected_first(status_worker.get(section)) or []
    selected = connectivity_mode.selected_browsing_item(section, items, loop_state.selected_id)
    # The keys below are only for WiFi. Bluetooth has its own power key.
    if section == "wifi" and key == cfg.keybinds["wifi_forget"]:
        # The key is only offered for a known network, there is nothing
        # to forget about any other.
        if selected is not None and selected.known:
            connectivity_mode.request_forget(selected.ssid)
        return True
    if section == "wifi" and key == cfg.keybinds["wifi_connect_hidden"]:
        connectivity_mode.start_hidden_ssid_entry()
        push_mode(loop_state, "connectivity_hidden_ssid")
        return True
    # pending_key is "power" for on and off, because _power_progress_line()
    # looks for one key only. See also
    # CLAUDE/NOTES/known-limitations.md#wifi-power-toggle-disabled.
    if section == "wifi" and key == cfg.keybinds["wifi_power_toggle"]:
        adapter = status_worker.get("wifi_adapter")
        if adapter is not None and adapter.powered is not None:
            status_worker.request_action("wifi", "set_powered", not adapter.powered, pending_key="power")
            connectivity_mode.flash_header_action(section, "power")
        return True
    # The Bluetooth keys. Pairable has no equivalent in WiFi.
    if section == "bluetooth" and key == cfg.keybinds["bt_power_toggle"]:
        adapter = status_worker.get("bluetooth_adapter")
        if adapter is not None and adapter.powered is not None:
            status_worker.request_action("bluetooth", "set_powered", not adapter.powered, pending_key="power")
            connectivity_mode.flash_header_action(section, "power")
        return True
    if section == "bluetooth" and key == cfg.keybinds["bt_pairable_toggle"]:
        adapter = status_worker.get("bluetooth_adapter")
        if adapter is not None and adapter.pairable is not None:
            status_worker.request_action("bluetooth", "set_pairable", not adapter.pairable, pending_key="pairable")
            connectivity_mode.flash_header_action(section, "pairable")
        return True
    if section == "bluetooth" and key == cfg.keybinds["bt_trust_toggle"]:
        # Only for a paired device. The pending_key is not the id of the
        # device, because connect uses that.
        if selected is not None and selected.paired:
            status_worker.request_action(
                "bluetooth", "set_trusted", (selected.id, not selected.trusted), pending_key=f"trust:{selected.id}")
        return True
    if key == cfg.keybinds["confirm"]:
        if selected is not None and section == "wifi":
            connectivity_mode.toggle_wifi(status_worker, selected.ssid)
        elif selected is not None:
            connectivity_mode.toggle_bluetooth(status_worker, selected.id)
        return True
    if key in next_item_keys and items:
        loop_state.selected_id = connectivity_mode.next_browsing_selection(section, items, loop_state.selected_id, 1)
        return True
    if key in prev_item_keys and items:
        loop_state.selected_id = connectivity_mode.next_browsing_selection(section, items, loop_state.selected_id, -1)
        return True
    return True


def handle_connectivity_hidden_ssid(key, loop_state, cfg, status_worker):
    if key == cfg.keybinds["confirm"]:
        ssid = connectivity_mode.apply_hidden_ssid()
        connectivity_mode.cancel_hidden_ssid_entry()
        if ssid:  # an empty name closes the field
            status_worker.request_action("wifi", "connect_hidden", ssid)
        return False
    if not connectivity_mode.handle_hidden_ssid_key(key):
        connectivity_mode.cancel_hidden_ssid_entry()
        return False
    return True


# The two questions of the connectivity module. The mailbox of the agent
# opens and closes them (see main()), so only the keys are processed here.
def handle_connectivity_passphrase(key, cfg, wifi_agent, status_worker):
    if connectivity_mode.is_passphrase_waiting():
        # Resolved by the per-frame poll, not here. Escape only closes
        # the prompt, the network's row goes on blinking until it's done.
        if key != 27:
            return True
        connectivity_mode.cancel_passphrase_entry()
        return False
    if connectivity_mode.passphrase_error() is not None:
        if key == cfg.keybinds["confirm"]:
            # The daemon asks again, which opens the prompt again.
            status_worker.request_action("wifi", "connect", connectivity_mode.entering_passphrase_ssid())
        connectivity_mode.cancel_passphrase_entry()
        return False
    # If there is no request now, the daemon cancelled it.
    if not wifi_agent.mailbox.has_pending():
        connectivity_mode.cancel_passphrase_entry()
        return False
    elif key == cfg.keybinds["confirm"]:
        text = connectivity_mode.apply_passphrase()
        if text is not None:
            wifi_agent.reply_passphrase(text)
            connectivity_mode.mark_passphrase_submitted()
        return True
    elif key == 27:  # Escape
        connectivity_mode.cancel_passphrase_entry()
        wifi_agent.cancel_current()
        return False
    elif key == cfg.keybinds["wifi_passphrase_visibility_toggle"]:
        connectivity_mode.toggle_passphrase_visibility()
        return True
    elif not connectivity_mode.handle_passphrase_key(key):
        connectivity_mode.cancel_passphrase_entry()
        return False
    return True


def handle_connectivity_pairing(key, cfg, bluez_agent):
    # A yes/no answer, so no text is necessary.
    if connectivity_mode.is_pairing_waiting():
        if key != 27:
            return True
        connectivity_mode.cancel_pairing_confirm()  # as in the passphrase prompt above
        return False
    if connectivity_mode.pairing_error() is not None:
        connectivity_mode.cancel_pairing_confirm()
        return False
    if bluez_agent is None or not bluez_agent.mailbox.has_pending():
        connectivity_mode.cancel_pairing_confirm()
        return False
    # Enter also means yes, see handle_pending_confirm().
    elif key == cfg.keybinds["confirm_yes"] or key == cfg.keybinds["confirm"]:
        bluez_agent.reply_pairing(True)
        connectivity_mode.mark_pairing_submitted()
        return True
    elif key == cfg.keybinds["confirm_no"]:
        bluez_agent.reply_pairing(False)
        connectivity_mode.cancel_pairing_confirm()
        return False
    elif key == 27:  # Esc, the same as no
        bluez_agent.cancel_current()
        connectivity_mode.cancel_pairing_confirm()
        return False
    return True


def any_two_level_module_expanded():
    # Three modules have rows that expand. Tab and the arrows must know if
    # one of them is expanded.
    return winrestore_mode.is_expanded() or media_mode.is_expanded() or sysmon_mode.is_expanded()


# These change only the mode_stack, so it is a parameter.

def do_spawn_picker(loop_state, cfg, spawn_picker):
    available = set(MODULES.keys()) - {b.name for b in cfg.layout.boxes}
    resize_mode.open_picker(spawn_picker, available)
    # open_picker() does nothing if all modules are already in the layout.
    if spawn_picker.active:
        push_mode(loop_state, "spawn_picker")


def do_enter_box_editing(loop_state, resize, box, is_new=False):
    # All code that starts editing uses this function, so the mode_stack
    # changes in one place.
    resize_mode.enter_box_editing(resize, box, is_new=is_new)
    push_mode(loop_state, "resize_editing")


def do_enter_help(loop_state, help_state):
    help_mode.enter(help_state)
    push_mode(loop_state, "help")


NOT_HIDDEN_MESSAGE = "Not hidden: set [wm] self_app_id in config.toml (README: Summoning tuicc)"


def do_dismiss(loop_state, resize, spawn_picker, help_state, launcher, provider, wifi_agent, bluez_agent):
    """Hide tuicc. All code that hides it must use this function.

    frame_update.reset_ui_state() stops everything that is in progress. It
    also runs when a WM key hides or shows tuicc, which does not come
    through here.
    """
    frame_update.reset_ui_state(loop_state, resize, spawn_picker, help_state, launcher, wifi_agent, bluez_agent)
    loop_state.dismissed = True
    provider.dismiss_self()
    if not provider.can_hide_self():
        # Not a silent no-op: say why the window stayed (see
        # Provider.can_hide_self()).
        loop_state.resize_message = NOT_HIDDEN_MESSAGE
        loop_state.resize_message_until = time.monotonic() + 5.0
        loop_state.resize_message_urgent = False


# The F1 colors page and F7 both use this. The message goes to two places,
# because the colors page shows only color_message and the other screens
# show only resize_message. The current theme preset is found again from
# config.toml each time, see theme_presets.py.
def do_cycle_theme_preset(loop_state, cfg, help_state, stdscr, app):
    user_presets, skipped = {}, ""
    for number in available_theme_preset_numbers():
        try:
            values = load_theme_preset(number)
            for value in values.values():
                resolve_color(value)
            user_presets[number] = values
        except (OSError, ValueError) as e:
            skipped = f" ({number}.toml skipped: {_what_is_wrong(e)})"
    cycle_list = preset_cycle_list(user_presets)
    result = next_preset(get_raw_theme_values(), cycle_list)
    if result is None:
        return
    name, values = result
    for role, value in values.items():
        cfg.theme[role] = resolve_color(value)
    loop_state.theme_pairs = reassign_theme_pairs(cfg.theme)
    apply_background(stdscr, loop_state.theme_pairs)
    # The colors of control.toggle states are separate curses pairs. They
    # contain the background color, so they must be made again.
    # frame_update.py reads app.control_colors in each frame.
    app.control_colors = assign_control_toggle_pairs(
        cfg.control_toggles, len(loop_state.theme_pairs) + 1, cfg.theme.get("background", -1)
    )
    help_state.color_message = f"Applied {name}{skipped}"
    show_toast(loop_state, help_state.color_message, 5.0 if skipped else 3.0, urgent=bool(skipped))
    with file_errors_shown(loop_state, f"Applied {name}, but not saved", help_state):
        set_theme_colors(values)


def do_save_theme_preset(loop_state, cfg, help_state):
    with file_errors_shown(loop_state, "Preset not saved", help_state):
        new_number = save_new_theme_preset(get_raw_theme_values())
        help_state.color_message = f"Saved as new preset {new_number}"


# "help_colors" is on top of "help" in the mode_stack. When it closes, the
# help page is still open. help_state.active is True for both.
def handle_help(key, loop_state, cfg, help_state, stdscr, app):
    if help_state.page != "colors" and key in (cfg.keybinds["up"], cfg.keybinds["down"]):
        help_mode.scroll_page(help_state, -1 if key == cfg.keybinds["up"] else 1)
        return True
    if help_state.page is None:
        help_mode.select_page(help_state, key)
        if help_state.page is None and key == 27:  # Escape
            help_state.active = False
            return False
        return True
    if help_state.page == "colors":
        if key == cfg.keybinds["up"]:
            help_mode.move_color_index(help_state, -1)
        elif key == cfg.keybinds["down"]:
            help_mode.move_color_index(help_state, 1)
        elif key == cfg.keybinds["confirm"]:
            help_mode.start_color_edit(help_state, get_raw_theme_values())
            push_mode(loop_state, "help_colors")
        elif key == cfg.keybinds["cycle_preset"]:
            do_cycle_theme_preset(loop_state, cfg, help_state, stdscr, app)
        elif key == cfg.keybinds["new_preset"]:
            do_save_theme_preset(loop_state, cfg, help_state)
        elif key == 27:  # Escape
            help_mode.leave_page(help_state)
        return True
    if key == 27:  # Escape
        help_mode.leave_page(help_state)
    return True


# resize_message and resize_message_until always change together.

def do_save_layout(loop_state, cfg, resize, term_width, term_height):
    use_size_on_screen(cfg.layout, term_width, term_height)
    with file_errors_shown(loop_state, "Layout not saved"):
        save_layout_to_preset(cfg.layout, cfg.preset_number)
        show_toast(loop_state, f"Saved preset {cfg.preset_number}", 3.0)
    resize_mode.exit_edit_mode(resize)


def handle_help_colors(key, loop_state, cfg, help_state, stdscr, app):
    # The curses pairs must also change. If only cfg.theme changes, the new
    # color shows only after a restart.
    if key == cfg.keybinds["confirm"]:
        result = help_mode.apply_color_edit(help_state)
        if result is not None:
            role, color, typed_value = result
            cfg.theme[role] = color
            loop_state.theme_pairs = reassign_theme_pairs(cfg.theme)
            # Only the "background" role changes these. They are always made
            # again, because this is simpler.
            apply_background(stdscr, loop_state.theme_pairs)
            app.control_colors = assign_control_toggle_pairs(
                cfg.control_toggles, len(loop_state.theme_pairs) + 1, cfg.theme.get("background", -1)
            )
            help_state.color_message = None
            with file_errors_shown(loop_state, "Color not saved", help_state):
                set_theme_color(role, typed_value)
            return False
        return True
    if not help_mode.type_color_key(help_state, key):
        return False
    return True


def do_new_preset(loop_state, cfg, resize, term_width, term_height):
    # Save the layout as a new preset. The layout does not change, so
    # active_module stays correct.
    use_size_on_screen(cfg.layout, term_width, term_height)
    with file_errors_shown(loop_state, "Preset not saved"):
        new_number = save_new_preset(cfg.layout)
        cfg.preset_number = new_number
        show_toast(loop_state, f"Saved as new preset {new_number}", 3.0)
        with file_errors_shown(loop_state, f"Saved as new preset {new_number}, but tuicc will start with the old one"):
            set_active_preset(new_number)
    resize_mode.exit_edit_mode(resize)


# active_module, selected_id and focus_id always change together, see
# resolve_selection().

def do_cycle_preset(loop_state, cfg, resize):
    numbers = available_preset_numbers()
    idx = numbers.index(cfg.preset_number) if cfg.preset_number in numbers else -1
    skipped = ""
    for number in numbers[idx + 1:] + numbers[:idx + 1]:
        try:
            layout = build_layout_from_preset(number)
        except (OSError, ValueError, KeyError) as e:
            skipped = f" ({number}.toml skipped: {_what_is_wrong(e)})"
            continue
        # A new preset can have fh_auto boxes, so their heights must be
        # calculated.
        apply_auto_fh(layout, cfg)
        cfg.layout = layout
        cfg.preset_number = number
        loop_state.active_module = cfg.layout.boxes[0].name if cfg.layout.boxes else None
        show_toast(loop_state, f"preset {number}{skipped}", 5.0 if skipped else 3.0, urgent=bool(skipped))
        with file_errors_shown(loop_state, f"preset {number}, but tuicc will start with the old one"):
            set_active_preset(number)
        break
    resize_mode.exit_edit_mode(resize)


def do_apply_reselect(loop_state, action_ctx, ordered):
    # A handler can ask for a new selection in ActionContext. This reads it
    # one time, immediately after the handler. `ordered` is the tab_order()
    # of this frame.
    if action_ctx.reselect_item_id is not None:
        # Do not search for the id in `ordered`: that list is from before
        # the action. The module is the part of the id before ":".
        loop_state.selected_id = action_ctx.reselect_item_id
        loop_state.active_module = loop_state.selected_id.split(":")[0]
        action_ctx.reselect_item_id = None
        return
    # Find the item by its region, because the layout decides if the sidebar
    # or sidebar_compact owns it.
    if action_ctx.reselect_region_id is None:
        return
    region_item = next(
        (it for it in ordered if it.target_kind == "region"
         and bare_workspace_id(it.focus_target) == bare_workspace_id(action_ctx.reselect_region_id)),
        None,
    )
    if region_item is not None:
        loop_state.selected_id, loop_state.active_module, loop_state.focus_id = resolve_selection(
            region_item, loop_state.focus_id
        )
    action_ctx.reselect_region_id = None


def do_apply_toast(loop_state, action_ctx):
    # A handler can set a message in ActionContext.toast_message. It shows
    # in the status line.
    if action_ctx.toast_message is None:
        return
    seconds = 5.0 if action_ctx.toast_urgent else 3.0
    show_toast(loop_state, action_ctx.toast_message, seconds, urgent=action_ctx.toast_urgent)
    action_ctx.toast_message = None
    action_ctx.toast_urgent = False


def _apply_launcher_routing_default(launcher, app):
    """Finds where a rule in the WM's config sends the app that is
    selected now. Runs after every key that may have selected another
    one."""
    launcher.rule_target = launcher_mode.routed_target(launcher, app.wm_config)


def _launch_target(loop_state, launcher, state):
    """The region the next launch goes to: the chosen one, or whichever has
    the focus when none is."""
    target = launcher_mode.chosen_target(launcher, loop_state.focus_id)
    return target if target is not None else state.focused_region_id


def _placement_groups(loop_state, launcher, state, provider):
    """The stacks/tabs on the launch target that a launch can join."""
    target = _launch_target(loop_state, launcher, state)
    return provider.list_container_groups(target) if target is not None else []


def _update_placement_mode(loop_state, launcher, state, provider):
    """Works out how a launch to the current target places the window.
    Runs when typing starts and every time the target changes, whether by
    PgUp/PgDn or by a rule for a newly selected app."""
    launcher.placement_mode = launcher_mode.chosen_mode(
        launcher, _launch_target(loop_state, launcher, state), _placement_groups(loop_state, launcher, state, provider),
    )


def _cycle_placement_mode(loop_state, launcher, state, provider, step):
    options = launcher_mode.placement_mode_options(_placement_groups(loop_state, launcher, state, provider))
    launcher.placement_mode = launcher.manual_mode = launcher_mode.cycle_placement_mode(launcher.placement_mode, options, step)
    launcher.manual_mode_target = _launch_target(loop_state, launcher, state)


def _shift_launch_target(loop_state, cfg, state, launcher, provider, app, step):
    """Moves the launch target one sidebar slot up/down without leaving
    typing mode. It is the selected workspace from then on, so the next
    launch goes there too."""
    current = launcher_mode.chosen_target(launcher, loop_state.focus_id)
    if current is None and state.focused_region_id is not None:
        # The provider gives only the number, but slot_ids() can contain
        # "N:Name". See wm_config_parser.resolve_workspace_target().
        current = resolve_workspace_target(
            state.focused_region_id, app.wm_config.workspace_names if app.wm_config is not None else None,
        )
    ids = sidebar_mode.slot_ids(
        state.regions, app.wm_config, cfg.total_workspaces,
        cfg.workspace_mode, cfg.workspace_names,
    )
    launcher.manual_target = loop_state.focus_id = sidebar_mode.shift_workspace_id(current, ids, step)
    _update_placement_mode(loop_state, launcher, state, provider)
    launcher.shows_workspace = True


def _launch(selected, loop_state, cfg, state, launcher, provider, moves):
    """Starts the selected app and queues its window for the chosen
    target and placement (pending_moves.py does the rest)."""
    name, cmd, app_id_hint = selected
    details = launcher_mode.app_details(selected)
    if details.in_terminal:
        terminal = terminal_argv(cfg.launcher_terminal_command)
        if terminal is None:
            show_toast(loop_state, f"{name} needs a terminal: set terminal_command under [launcher] in config.toml", 5.0, urgent=True)
            return
        cmd = [*terminal, *shlex.split(cmd)]
    known_ids = {w.id for w in state.all_windows()}
    # A log file for every launch, hence milliseconds. It takes what the
    # app prints, and launch_trace.py tells this launch's processes by it.
    log_path = pending_moves.SPAWN_LOG_DIR / f"launcher_{app_id_hint}_{time.time_ns() // 1_000_000}.log"
    # .desktop Exec= is never shell-interpreted
    process = spawn_detached(cmd, shell_true=False, log_path=log_path, env={LAUNCH_ENV: log_path.name}, cwd=details.directory)
    if process is None:
        # Couldn't even be started: nothing to wait for, so say it now.
        show_toast(loop_state, f"{name} could not be started — see {log_path.name}", 5.0, urgent=True)
        return
    # This must run before the window opens and takes the focus.
    provider.no_focus_next_window(process.pid)
    mode, container_id = launcher.placement_mode, None
    if mode not in launcher_mode.FIXED_PLACEMENT_MODES:
        # An existing group, looked up again rather than trusted from
        # when it was picked. If it has closed since, a plain tile it is.
        groups = _placement_groups(loop_state, launcher, state, provider)
        container_id = next((g["container_id"] for g in groups if g["label"] == mode), None)
        if container_id is None:
            mode = "tiled"
    pending_moves.queue_launcher_spawn(
        moves, _launch_target(loop_state, launcher, state), known_ids, process, app_id_hint, time.monotonic(), log_path,
        name=name, window_names=launcher_mode.window_names(selected), mode=mode, container_id=container_id,
    )
    if cfg.launcher_most_used_first:
        with file_errors_shown(loop_state, "Launch not counted"):
            launcher.launches = launch_counts.add(details.desktop_id)


def handle_launcher(key, loop_state, cfg, state, launcher, provider, moves, app):
    # Tab/Shift+Tab and PgUp/PgDn steer the launch: how the window is
    # placed, and where. The arrows stay with handle_typing_key, they move
    # among the apps found.
    if key == cfg.keybinds["tab"]:
        _cycle_placement_mode(loop_state, launcher, state, provider, 1)
        return True
    if key == cfg.keybinds["previous"]:
        _cycle_placement_mode(loop_state, launcher, state, provider, -1)
        return True
    if key == cfg.keybinds["launcher_previous_workspace"]:
        _shift_launch_target(loop_state, cfg, state, launcher, provider, app, -1)
        return True
    if key == cfg.keybinds["launcher_next_workspace"]:
        _shift_launch_target(loop_state, cfg, state, launcher, provider, app, 1)
        return True
    if key == cfg.keybinds["confirm"]:
        selected = launcher_mode.selected_app(launcher)
        if selected is None:
            # No app found: do nothing and let the user continue to type.
            return True
        _launch(selected, loop_state, cfg, state, launcher, provider, moves)
        launcher_mode.exit_typing_mode(launcher)
        loop_state.selected_id = launcher.saved_selected_id
        loop_state.active_module = launcher.saved_active_module
        return False
    if not launcher_mode.handle_typing_key(launcher, key, cfg):
        # Esc, or Backspace in an empty field. The selection goes back, the
        # same as after Enter.
        loop_state.selected_id = launcher.saved_selected_id
        loop_state.active_module = launcher.saved_active_module
        return False
    target_before = _launch_target(loop_state, launcher, state)
    _apply_launcher_routing_default(launcher, app)
    if _launch_target(loop_state, launcher, state) != target_before:
        _update_placement_mode(loop_state, launcher, state, provider)
    return True


def handle_spawn_picker(key, loop_state, cfg, spawn_picker, resize, term_width, term_height):
    choice = resize_mode.choose(spawn_picker, key)
    if choice is not None:
        # If the module can calculate its height, use that in place of the
        # general h=0.2, see fh_auto in layout.py.
        if choice in AUTO_FH_PROVIDERS:
            new_box = ModuleBox(name=choice, x=0.4, y=0.4, w=0.2, h=None,
                                 fh=AUTO_FH_PROVIDERS[choice](cfg), fh_auto=True)
        else:
            new_box = ModuleBox(name=choice, x=0.4, y=0.4, w=0.2, h=0.2)
        if cfg.layout.cols is not None:
            use_size_on_screen(cfg.layout, term_width, term_height)
        cfg.layout.boxes.append(new_box)
        loop_state.active_module = choice
        # Remove "spawn_picker" before "resize_editing" is added. The code
        # that called this removes the top of the stack, and that would be
        # the new mode.
        pop_mode(loop_state)
        do_enter_box_editing(loop_state, resize, new_box, is_new=True)
        return True  # stack already correctly arranged
    return False


def handle_resize_editing(key, loop_state, resize, cfg, direction_keys, boxes, term_width, term_height, handoff_targets):
    result = resize_mode.handle_editing_key(
        resize, key, cfg, loop_state.active_module, direction_keys, boxes, term_width, term_height
    )
    if result.deleted_name is not None and loop_state.active_module == result.deleted_name:
        loop_state.active_module = cfg.layout.boxes[0].name if cfg.layout.boxes else None
    if result.handoff is not None:
        pop_mode(loop_state)
        handoff_targets[result.handoff]()
        return True  # stack already correctly arranged, don't pop again
    return result.still_claiming


def shorten_escape_wait():
    """Make the wait after Esc short.

    curses waits one second for the rest of a function key, but a terminal
    sends all of it at once. If the user set ESCDELAY, that value applies.
    """
    if "ESCDELAY" not in os.environ:
        curses.set_escdelay(25)


def main(stdscr):
    curses.curs_set(0)
    shorten_escape_wait()
    stdscr.nodelay(False)
    stdscr.timeout(1000)
    stdscr.keypad(True)

    # A preset can be selected by the size of the terminal, for this run
    # only. See CLAUDE/NOTES/design-decisions.md#preset-auto-select-by-size.
    startup_term_height, startup_term_width = stdscr.getmaxyx()
    preset_override = pick_preset_for_size(startup_term_width, startup_term_height)

    # Backends, agents and the StatusWorker, see app_setup.py.
    app = app_setup.build_app(preset_override=preset_override)
    cfg = app.cfg
    # Do not keep app.control_colors in a local variable: a theme change
    # replaces it.
    provider = app.provider
    wifi_agent = app.wifi_agent
    bluez_agent = app.bluez_agent
    pid_feed = app.pid_feed
    status_worker = app.status_worker
    cava_reader = app.cava_reader
    action_ctx = app.action_ctx

    # Only for box editing in resize mode.
    direction_keys = {
        cfg.keybinds["left"]: "left",
        cfg.keybinds["right"]: "right",
        cfg.keybinds["up"]: "up",
        cfg.keybinds["down"]: "down",
    }
    if cfg.vim_mode:
        direction_keys[cfg.keybinds["vim_left"]] = "left"
        direction_keys[cfg.keybinds["vim_right"]] = "right"
        direction_keys[cfg.keybinds["vim_up"]] = "up"
        direction_keys[cfg.keybinds["vim_down"]] = "down"

    # Tab/Shift+Tab (+Down/Up) roll into the next/previous module; Left/
    # Right jump straight to it. vim hjkl duplicate all four, only under vim_mode.
    next_item_keys = {cfg.keybinds["tab"], cfg.keybinds["down"]}
    prev_item_keys = {cfg.keybinds["previous"], cfg.keybinds["up"]}
    module_next_keys = {cfg.keybinds["right"]}
    module_prev_keys = {cfg.keybinds["left"]}
    if cfg.vim_mode:
        next_item_keys.add(cfg.keybinds["vim_down"])
        prev_item_keys.add(cfg.keybinds["vim_up"])
        module_next_keys.add(cfg.keybinds["vim_right"])
        module_prev_keys.add(cfg.keybinds["vim_left"])

    # All state that changes between frames, see loop_state.py.
    # origin_region_id must be stored at each change of focus. When tuicc
    # has the focus, state.focused_region_id is already the region of tuicc.
    loop_state = LoopState(
        theme_pairs=app.theme_pairs,
        active_module=cfg.layout.boxes[0].name if cfg.layout.boxes else None,
    )
    threading.excepthook = functools.partial(background_thread_failed, loop_state=loop_state)
    # build_app() has no stdscr, so the background color is applied here.
    apply_background(stdscr, loop_state.theme_pairs)

    with file_errors_shown(loop_state, "Old logs not deleted"):
        old_logs.delete(pending_moves.SPAWN_LOG_DIR, cfg.delete_logs_after_days, time.time())

    resize = resize_mode.ResizeState()
    spawn_picker = resize_mode.SpawnPickerState()
    help_state = help_mode.HelpState()
    launcher = launcher_mode.LauncherState()
    if cfg.launcher_most_used_first:
        with file_errors_shown(loop_state, "Launches not read"):
            launcher.launches = launch_counts.load()
    moves = pending_moves.PendingMovesQueue()

    # The names are the same as in cfg.keybinds and in
    # resize_mode._handoff(). If one changes, all must change.
    HANDOFF_TARGETS = {
        "spawn_box": lambda: do_spawn_picker(loop_state, cfg, spawn_picker),
        "resize": lambda: do_enter_resize(resize),
        "save_layout": lambda: do_save_layout(loop_state, cfg, resize, term_width, term_height),
        "cycle_preset": lambda: do_cycle_preset(loop_state, cfg, resize),
        "new_preset": lambda: do_new_preset(loop_state, cfg, resize, term_width, term_height),
        "help": lambda: do_enter_help(loop_state, help_state),
    }

    # The keys that always do the same thing in normal mode: key code ->
    # function. config.py makes sure that no two actions have the same key.
    NORMAL_KEY_HANDLERS = {
        cfg.keybinds["spawn_box"]: HANDOFF_TARGETS["spawn_box"],
        # HANDOFF_TARGETS["resize"] does not examine active_module, because
        # a module is always active there. Here it can be None.
        cfg.keybinds["resize"]: lambda: do_enter_resize(resize) if loop_state.active_module is not None else None,
        cfg.keybinds["save_layout"]: HANDOFF_TARGETS["save_layout"],
        cfg.keybinds["cycle_preset"]: HANDOFF_TARGETS["cycle_preset"],
        cfg.keybinds["new_preset"]: HANDOFF_TARGETS["new_preset"],
        # Not in HANDOFF_TARGETS, because box editing does not use it.
        cfg.keybinds["cycle_theme_preset"]: lambda: do_cycle_theme_preset(loop_state, cfg, help_state, stdscr, app),
        cfg.keybinds["help"]: HANDOFF_TARGETS["help"],
    }

    MODE_HANDLERS = {
        "winrestore_naming": lambda key: handle_winrestore_naming(key, loop_state, cfg),
        "sysmon_nice": lambda key: handle_sysmon_nice(key, loop_state, cfg),
        "connectivity_passphrase": lambda key: handle_connectivity_passphrase(key, cfg, wifi_agent, status_worker),
        "connectivity_pairing": lambda key: handle_connectivity_pairing(key, cfg, bluez_agent),
        "connectivity_browsing": lambda key: handle_connectivity_browsing(
            key, loop_state, cfg, status_worker, next_item_keys, prev_item_keys
        ),
        "connectivity_hidden_ssid": lambda key: handle_connectivity_hidden_ssid(key, loop_state, cfg, status_worker),
        "help": lambda key: handle_help(key, loop_state, cfg, help_state, stdscr, app),
        "help_colors": lambda key: handle_help_colors(key, loop_state, cfg, help_state, stdscr, app),
        "launcher": lambda key: handle_launcher(key, loop_state, cfg, state, launcher, provider, moves, app),
        "spawn_picker": lambda key: handle_spawn_picker(key, loop_state, cfg, spawn_picker, resize, term_width, term_height),
        "resize_editing": lambda key: handle_resize_editing(
            key, loop_state, resize, cfg, direction_keys, boxes, term_width, term_height, HANDOFF_TARGETS
        ),
    }

    # This loop has no `break`. The WM hides and shows tuicc, and only
    # Ctrl+C stops it.
    try:
        while True:
            frame = frame_update.update_frame(stdscr, app, loop_state, resize, spawn_picker, help_state, launcher, moves)
            ctx = frame.ctx
            boxes = frame.boxes
            term_width = frame.term_width
            term_height = frame.term_height
            ordered = frame.ordered
            selected_item = frame.selected_item
            state = ctx.state

            if help_state.active:
                help_mode.draw(
                    stdscr, term_width, term_height, loop_state.theme_pairs, help_state,
                    get_raw_navigation_keys(), get_raw_power_menu_actions(), get_raw_theme_values(),
                )
            else:
                draw_all(stdscr, cfg.layout, boxes, ctx)

                # This must be drawn after all modules, see
                # draw_hidden_indicators().
                if "sidebar" in boxes and boxes["sidebar"][2] > 0 and boxes["sidebar"][3] > 0:
                    sidebar_mode.draw_hidden_indicators(stdscr, boxes["sidebar"], ctx, "sidebar")

                if resize.editing and loop_state.active_module in boxes:
                    resize_mode.draw_editing_highlight(stdscr, boxes[loop_state.active_module], loop_state.theme_pairs)

                if spawn_picker.active:
                    draw_status_line(stdscr, term_width, resize_mode.spawn_hint_text(spawn_picker), loop_state.theme_pairs.get("urgent", 0))
                elif resize.active:
                    draw_status_line(stdscr, term_width, resize_mode.hint_text(resize, loop_state.active_module), loop_state.theme_pairs.get("urgent", 0))
                elif loop_state.resize_message is not None:
                    if time.monotonic() < loop_state.resize_message_until:
                        color_role = "urgent" if loop_state.resize_message_urgent else "accent"
                        draw_status_line(stdscr, term_width, loop_state.resize_message, loop_state.theme_pairs.get(color_role, 0))
                    else:
                        loop_state.resize_message = None
                        loop_state.resize_message_urgent = False

                # Send the lines of the preview to the terminal again when
                # the number of text lines changes. After a wide character,
                # a part of it can stay on the screen, because curses thinks
                # that the cell is already correct. clearok() also repairs
                # this, but the screen flashes. touchline() does not repair
                # it. See
                # CLAUDE/NOTES/design-decisions.md#rwb-wide-character-corruption.
                shown_item = ctx.selected_item
                current_preview_line_count = (
                    len(shown_item.preview_text)
                    if shown_item is not None and shown_item.preview_text is not None
                    else 0
                )
                if current_preview_line_count != loop_state.last_preview_line_count:
                    preview_box = boxes.get("preview")
                    if preview_box is not None:
                        _, preview_y, _, preview_h = preview_box
                        inner_top, inner_rows = preview_y + 1, preview_h - 2
                        if inner_rows > 0:
                            stdscr.redrawln(inner_top, inner_rows)
                loop_state.last_preview_line_count = current_preview_line_count

            stdscr.refresh()
            flush_wide_glyphs(stdscr)

            key = stdscr.getch()

            if key == -1:
                continue
            loop_state.dismissed = False

            if loop_state.pending_confirm is not None:
                should_dismiss, loop_state.pending_confirm = handle_pending_confirm(action_ctx, loop_state.pending_confirm, key, cfg)
                do_apply_reselect(loop_state, action_ctx, ordered)
                do_apply_toast(loop_state, action_ctx)
                if should_dismiss:
                    do_dismiss(loop_state, resize, spawn_picker, help_state, launcher, provider, wifi_agent, bluez_agent)
                continue

            global_item = global_shortcut_item(cfg.global_shortcuts, key)
            if global_item is not None:
                should_dismiss, loop_state.pending_confirm = dispatch_action(action_ctx, ACTION_HANDLERS, global_item, cfg)
                do_apply_reselect(loop_state, action_ctx, ordered)
                do_apply_toast(loop_state, action_ctx)
                if should_dismiss:
                    do_dismiss(loop_state, resize, spawn_picker, help_state, launcher, provider, wifi_agent, bluez_agent)
                continue

            if loop_state.mode_stack[-1] != "normal":
                still_claiming = MODE_HANDLERS[loop_state.mode_stack[-1]](key)
                if not still_claiming:
                    pop_mode(loop_state)
                continue

            # Resize mode is on, but no box is being edited. Only confirm,
            # delete_box and Esc are processed here. All other keys work as
            # usual.
            if resize.active and not resize.editing:
                if resize.confirm_delete:
                    # Enter also means yes, see handle_pending_confirm().
                    if key == cfg.keybinds["confirm_yes"] or key == cfg.keybinds["confirm"]:
                        deleted_name = resize.box.name
                        resize_mode.confirm_delete_yes(resize, cfg.layout.boxes)
                        if loop_state.active_module == deleted_name:
                            loop_state.active_module = cfg.layout.boxes[0].name if cfg.layout.boxes else None
                    elif key == cfg.keybinds["confirm_no"]:
                        resize_mode.confirm_delete_no(resize)
                    continue
                if key == cfg.keybinds["confirm"] and loop_state.active_module is not None:
                    box = next((b for b in cfg.layout.boxes if b.name == loop_state.active_module), None)
                    if box is not None:
                        # A layout without a size stays so until it is saved.
                        if cfg.layout.cols is not None:
                            use_size_on_screen(cfg.layout, term_width, term_height)
                        do_enter_box_editing(loop_state, resize, box)
                    continue
                elif key == cfg.keybinds["delete_box"] and loop_state.active_module is not None:
                    box = next((b for b in cfg.layout.boxes if b.name == loop_state.active_module), None)
                    if box is not None:
                        resize_mode.request_delete(resize, box)
                    continue
                elif key == 27:  # Escape
                    resize_mode.exit_edit_mode(resize)
                    continue
                # else: fall through to the bottom dispatch chain.

            # Sort by position, the same as tab_order().
            module_position_key = (
                (lambda box: (box.y, box.x)) if cfg.tab_order == "rows_first"
                else (lambda box: (box.x, box.y))
            )
            module_names = [box.name for box in sorted(cfg.layout.boxes, key=module_position_key)]

            if key == cfg.keybinds["confirm"] and selected_item is not None:
                should_dismiss, loop_state.pending_confirm = dispatch_action(action_ctx, ACTION_HANDLERS, selected_item, cfg)
                do_apply_reselect(loop_state, action_ctx, ordered)
                do_apply_toast(loop_state, action_ctx)
                # winrestore.py and sysmon.py open their text field. The
                # mode for it is added here.
                if winrestore_mode.is_naming():
                    push_mode(loop_state, "winrestore_naming")
                if sysmon_mode.is_editing_nice():
                    push_mode(loop_state, "sysmon_nice")
                if connectivity_mode.is_browsing():
                    push_mode(loop_state, "connectivity_browsing")
                if should_dismiss:
                    do_dismiss(loop_state, resize, spawn_picker, help_state, launcher, provider, wifi_agent, bluez_agent)

            elif key in next_item_keys and ordered:
                if any_two_level_module_expanded():
                    # In an expanded row, Tab stays in the row. Only Esc or
                    # an action closes it, see same_row_neighbor().
                    next_item = same_row_neighbor(ordered, loop_state.selected_id, direction=1, wrap=True)
                else:
                    # Go to the next module that has an item. Some modules
                    # have none (launcher, preview, clock).
                    next_item = next_item_across_modules(ordered, module_names, loop_state.active_module, loop_state.selected_id)
                if next_item is not None:
                    loop_state.selected_id, loop_state.active_module, loop_state.focus_id = resolve_selection(next_item, loop_state.focus_id)
            elif key in prev_item_keys and ordered:
                if any_two_level_module_expanded():
                    prev_item = same_row_neighbor(ordered, loop_state.selected_id, direction=-1, wrap=True)
                else:
                    prev_item = prev_item_across_modules(ordered, module_names, loop_state.active_module, loop_state.selected_id)
                    if (
                        prev_item is not None
                        and loop_state.active_module != "winrestore"
                        and module_of_item(prev_item) == "winrestore"
                    ):
                        # In the saved layouts, Shift+Tab selects the first
                        # slot. If it selected the last one, the next Tab
                        # would leave the module.
                        prev_item = first_item_in_module(ordered, "winrestore")
                    elif (
                        prev_item is not None
                        and loop_state.active_module != "sidebar"
                        and module_of_item(prev_item) == "sidebar"
                        and "sidebar" in boxes
                    ):
                        # The last workspace is often not in `ordered`,
                        # because the sidebar gives only the slots near the
                        # selection. Thus ask the sidebar again with
                        # LAST_ITEM_QUERY, see navigation.py and
                        # CLAUDE/NOTES/design-decisions.md#sidebar-variable-height-windowing.
                        query_ctx = dataclasses.replace(ctx, selected_id=LAST_ITEM_QUERY)
                        sidebar_items = NAV_PROVIDERS["sidebar"](boxes["sidebar"], query_ctx, "sidebar")
                        if sidebar_items:
                            prev_item = sidebar_items[-1]
                if prev_item is not None:
                    loop_state.selected_id, loop_state.active_module, loop_state.focus_id = resolve_selection(prev_item, loop_state.focus_id)
            elif key in module_next_keys:
                # If the row has more items (LOAD/SAVE/DEL/NAME), Right goes
                # to the next one first.
                neighbor = same_row_neighbor(ordered, loop_state.selected_id, direction=1, wrap=any_two_level_module_expanded())
                if neighbor is not None:
                    loop_state.selected_id, loop_state.active_module, loop_state.focus_id = resolve_selection(neighbor, loop_state.focus_id)
                else:
                    next_name = next_module_name(module_names, loop_state.active_module)
                    if next_name is not None:
                        loop_state.active_module = next_name
                        first_item = first_item_in_module(ordered, loop_state.active_module)
                        if first_item is not None:
                            loop_state.selected_id, loop_state.active_module, loop_state.focus_id = resolve_selection(first_item, loop_state.focus_id)
                        else:
                            # This module has no items. Clear selected_id,
                            # or an item in the previous module still looks
                            # selected.
                            loop_state.selected_id = None
            elif key in module_prev_keys:
                neighbor = same_row_neighbor(ordered, loop_state.selected_id, direction=-1, wrap=any_two_level_module_expanded())
                if neighbor is not None:
                    loop_state.selected_id, loop_state.active_module, loop_state.focus_id = resolve_selection(neighbor, loop_state.focus_id)
                else:
                    prev_name = prev_module_name(module_names, loop_state.active_module)
                    if prev_name is not None:
                        loop_state.active_module = prev_name
                        first_item = first_item_in_module(ordered, loop_state.active_module)
                        if first_item is not None:
                            loop_state.selected_id, loop_state.active_module, loop_state.focus_id = resolve_selection(first_item, loop_state.focus_id)
                        else:
                            # See module_next_keys' matching branch above.
                            loop_state.selected_id = None
            elif key in NORMAL_KEY_HANDLERS:
                NORMAL_KEY_HANDLERS[key]()
            elif cfg.vim_mode and not resize.active and key == cfg.keybinds["insert"]:
                launcher_mode.enter_typing_mode(launcher, loop_state.selected_id, loop_state.active_module)
                _apply_launcher_routing_default(launcher, app)
                _update_placement_mode(loop_state, launcher, state, provider)
                push_mode(loop_state, "launcher")
                loop_state.active_module = "launcher"
            elif not cfg.vim_mode and not resize.active and 32 <= key <= 126:
                launcher_mode.enter_typing_mode(launcher, loop_state.selected_id, loop_state.active_module, chr(key))
                _apply_launcher_routing_default(launcher, app)
                _update_placement_mode(loop_state, launcher, state, provider)
                push_mode(loop_state, "launcher")
                loop_state.active_module = "launcher"
            elif key == 27:
                # Esc closes an expanded row. collapse() returns None if
                # nothing is expanded, so all three can be called.
                for mod_name, collapse_fn in (
                    ("winrestore", winrestore_mode.collapse),
                    ("media", media_mode.collapse),
                    ("sysmon", sysmon_mode.collapse),
                ):
                    collapsed = collapse_fn()
                    if collapsed is not None:
                        loop_state.selected_id = f"{mod_name}:{collapsed}:row"
                        loop_state.active_module = mod_name
                        break
                else:
                    # Nothing to close, so hide tuicc.
                    if cfg.return_to_origin and loop_state.origin_region_id is not None:
                        provider.focus_region(loop_state.origin_region_id)
                    do_dismiss(loop_state, resize, spawn_picker, help_state, launcher, provider, wifi_agent, bluez_agent)
    finally:
        status_worker.stop()
        cava_reader.stop()
        wifi_agent.stop()
        if bluez_agent is not None:
            bluez_agent.stop()


if __name__ == "__main__":
    try:
        curses.wrapper(main)
    except KeyboardInterrupt:
        pass
    except Exception as e:
        # curses.wrapper() already restored the terminal. Raise the error
        # again, so that the user sees it in the shell.
        show_why_it_ended(e, write_crash_log(e))
        raise
