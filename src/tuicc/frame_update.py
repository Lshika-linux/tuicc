"""update_frame(): collects the state for one frame.

It reads the WM, finds the pids, sees changes of the focus, places new
windows and makes the RenderContext and the list of items. main.py then
draws and processes the key. This file does not process keys and does not
import config.py.
"""

import time
from dataclasses import dataclass

from tuicc.context import RenderContext
from tuicc.loop_state import push_mode, pop_mode, show_toast
from tuicc.layout_engine import compute_boxes
from tuicc.navigation import tab_order, resolve_selection, module_of_item
from tuicc.render import asked, collect_nav_items, PREVIEW_RENDERERS
from tuicc.wm_config_parser import resolve_workspace_target, workspace_display_label
from tuicc import procmon, pending_moves, resize_mode, winrestore
from tuicc.modules import winrestore as winrestore_mode
from tuicc.modules import media as media_mode
from tuicc.modules import sysmon as sysmon_mode
from tuicc.modules import connectivity as connectivity_mode
from tuicc.modules import launcher as launcher_mode
from tuicc.modules.preview import has_room_for_question


# How long frames follow each other quickly after a summon: each value
# polled anew then shows as soon as it is there.
CATCH_UP_SECONDS = 1.0


def _resolve_visible_pids(windows, selected_id, resolved_pid_cache, provider, visible_slots):
    """Find the pid of the visible windows that have none.

    i3 does not give the pid, and resolve_pid() can be slow there. Thus only
    the visible rows of sysmon.py get one, and the result is stored in
    resolved_pid_cache. This must run in the main thread. Entries of closed
    windows stay in the cache, because they do no damage.
    """
    visible_ids = sysmon_mode.visible_window_ids(windows, selected_id, visible_slots)
    resolved = []
    for w in windows:
        pid = w.pid
        if pid is None:
            pid = resolved_pid_cache.get(w.window_id)
        if pid is None and w.window_id in visible_ids:
            pid = provider.resolve_pid(w.window_id)
            if pid is not None:
                resolved_pid_cache[w.window_id] = pid
        resolved.append(procmon.WindowInfo(window_id=w.window_id, app_id=w.app_id, title=w.title, pid=pid))
    return resolved


@dataclass
class FrameResult:
    """The results of update_frame() that main() needs in this frame.

    They are not in LoopState, because they are calculated again in each
    frame. The WM state is in ctx.state.
    """
    ctx: RenderContext
    boxes: dict
    term_width: int
    term_height: int
    ordered: list
    selected_item: object | None


def reset_ui_state(loop_state, resize, spawn_picker, help_state, launcher, wifi_agent, bluez_agent):
    """Stop everything that is in progress and select the sidebar.

    This runs when tuicc hides and when it shows again. Without it, an old
    question or menu would still get all keys.

    active_module must be "sidebar", not None. If it stays "launcher", which
    has no items, the code below does not select a new item.
    """
    resize_mode.exit_edit_mode(resize)  # ends browsing AND editing, either level
    spawn_picker.active = False
    spawn_picker.choices = []
    help_state.active = False
    launcher_mode.exit_typing_mode(launcher)
    # The agent must also cancel its request. If only the UI state is
    # cleared, the request is still in the mailbox, and the next frame opens
    # the question again. These calls do nothing if there is no request.
    wifi_agent.cancel_current()
    if bluez_agent is not None:
        bluez_agent.cancel_current()
    connectivity_mode.cancel_passphrase_entry()
    connectivity_mode.cancel_pairing_confirm()
    connectivity_mode.stop_browsing()
    connectivity_mode.cancel_hidden_ssid_entry()
    connectivity_mode.cancel_forget()
    winrestore_mode.handle_naming_key(27)  # same Escape-cancels-naming path handle_winrestore_naming falls through to
    sysmon_mode.handle_nice_key(27)      # same Escape-cancels-nice-edit path handle_sysmon_nice falls through to
    winrestore_mode.collapse()
    media_mode.collapse()
    sysmon_mode.collapse()
    # Enter means yes. If the question stayed, the first Enter after tuicc
    # shows again could shut the computer down.
    loop_state.pending_confirm = None
    loop_state.mode_stack = ["normal"]
    loop_state.selected_id = None
    loop_state.active_module = "sidebar"


def _launch_slot(slot, moves, provider, known_ids, now) -> str | None:
    app = launcher_mode.app_of_window(slot.app_id)
    if app is None:
        return f"{slot.app_id} could not be started: no launcher entry found"
    return pending_moves.launch_slot(
        moves, provider, slot, app, launcher_mode.window_names(app), launcher_mode.app_details(app).directory, known_ids, now,
    )


def update_frame(stdscr, app, loop_state, resize, spawn_picker, help_state, launcher, moves) -> FrameResult:
    cfg = app.cfg
    control_colors = app.control_colors
    provider = app.provider
    wifi_agent = app.wifi_agent
    bluez_agent = app.bluez_agent
    pid_feed = app.pid_feed
    status_worker = app.status_worker
    cava_reader = app.cava_reader
    action_ctx = app.action_ctx
    wm_config = app.wm_config

    # The tree is read only after the WM reports a change, see
    # tree_refresh.py. During a launch or a restore, each frame reads it,
    # because pending_moves.py compares the frames.
    now = time.monotonic()
    if moves.entries or action_ctx.restore.loading or loop_state.expect_focus_reclaim or app.tree_refresh.due(now):
        app.tree_refresh.refresh(provider, now)
    state, self_focused = app.tree_refresh.state, app.tree_refresh.self_focused

    # In the scratchpad nobody sees anything, and that is where tuicc
    # spends most of the day: everything is polled rarely then, and what
    # is out of date is caught up on when it is shown again.
    hidden = self_focused is False and state.self_region_id is None
    if hidden:
        status_worker.pause()
    elif status_worker.resume():
        loop_state.catching_up_until = now + CATCH_UP_SECONDS

    # A text that moves needs more frames.
    marquee_active = media_mode.has_scrolling_content(status_worker.get("media"))

    # Lazy: only run the visualizer while something could show AND the
    # current preset even has a media box for it.
    media_module_present = any(b.name == "media" for b in cfg.layout.boxes)
    media_players = status_worker.get("media") or []
    any_playing = any(p.playback_status == "Playing" for p in media_players)
    if media_module_present and any_playing and not hidden:
        cava_reader.start()
    else:
        cava_reader.stop()

    # A question can open or close at any time, because the daemon decides
    # that. Thus this runs before the key is read. The question must not
    # close when the user presses Enter, because the result is not known
    # yet. See CLAUDE/NOTES/design-decisions.md#mode-stack-phase-1.
    if connectivity_mode.is_entering_passphrase() and connectivity_mode.is_passphrase_waiting():
        ssid = connectivity_mode.entering_passphrase_ssid()
        if not status_worker.is_pending("wifi", ssid):
            error = status_worker.get_action_error_for("wifi", ssid)
            if error:
                connectivity_mode.set_passphrase_error(error)
            else:
                connectivity_mode.cancel_passphrase_entry()
                pop_mode(loop_state)
    if connectivity_mode.is_confirming_pairing() and connectivity_mode.is_pairing_waiting():
        pairing_request = connectivity_mode.current_pairing_request()
        if not status_worker.is_pending("bluetooth", pairing_request.device_id):
            error = status_worker.get_action_error_for("bluetooth", pairing_request.device_id)
            if error:
                connectivity_mode.set_pairing_error(error)
            else:
                connectivity_mode.cancel_pairing_confirm()
                pop_mode(loop_state)

    for failure in status_worker.take_failures():
        show_toast(loop_state, failure, 5.0, urgent=True)

    connectivity_wants_input = (
        loop_state.pending_confirm is None
        and not resize.active and not spawn_picker.active and not help_state.active
        # Also during browsing: the user connects from there, and the
        # question then opens on top of it.
        and loop_state.mode_stack[-1] in ("normal", "connectivity_browsing")
    )
    # iwd asks again after an incorrect password. Look for this only while
    # tuicc waits for the result. If not, each frame would clear the text
    # that the user types.
    if wifi_agent.mailbox.has_pending() and (
        connectivity_wants_input
        or (loop_state.mode_stack[-1] == "connectivity_passphrase" and connectivity_mode.is_passphrase_waiting())
    ):
        request = wifi_agent.mailbox.get_request()
        connectivity_mode.start_passphrase_entry(request.ssid)
        # If the mode is already there (iwd asked again), push_mode() does
        # nothing.
        push_mode(loop_state, "connectivity_passphrase")
    elif bluez_agent is not None and bluez_agent.mailbox.has_pending() and (
        connectivity_wants_input
        or (loop_state.mode_stack[-1] == "connectivity_pairing" and connectivity_mode.is_pairing_waiting())
    ):
        request = bluez_agent.mailbox.get_request()
        connectivity_mode.start_pairing_confirm(request)
        push_mode(loop_state, "connectivity_pairing")  # see passphrase branch above

    agent_has_pending = (
        wifi_agent.mailbox.has_pending()
        or (bluez_agent is not None and bluez_agent.mailbox.has_pending())
    )
    # The minimum of 3 blinks also needs fast frames, see
    # guarantee_scan_blink(). It is longer than the scan action.
    scan_blink_guaranteed = (
        connectivity_mode.is_scan_blink_guaranteed("wifi")
        or connectivity_mode.is_scan_blink_guaranteed("bluetooth")
    )
    # Animations run only while tuicc has the focus. If it is hidden, nobody
    # sees them, and they use much CPU. None (not known) counts as visible.
    animating = self_focused is not False
    stdscr.timeout(
        50 if (pending_moves.needs_fast_polling(moves, time.monotonic())
               or action_ctx.restore.loading or status_worker.has_pending()
               or loop_state.resize_message is not None or agent_has_pending
               or scan_blink_guaranteed or now < loop_state.catching_up_until)
        else int(media_mode.CAVA_REDRAW_SECONDS * 1000) if animating and cava_reader.is_running()
        else int(media_mode.MARQUEE_STEP_SECONDS * 1000) if animating and marquee_active
        # 300 ms, because some values change each second. With 1000 ms, they
        # would show too late.
        else 300
    )
    stdscr.erase()

    term_height, term_width = stdscr.getmaxyx()
    boxes = compute_boxes(cfg.layout, term_width, term_height)
    # state.focused_region_id is only the number. Change it into the full
    # name, because the items of the sidebar use that. If not, the focused
    # workspace is not found below. See
    # wm_config_parser.resolve_workspace_target().
    resolved_focused_region_id = (
        resolve_workspace_target(state.focused_region_id, wm_config.workspace_names if wm_config is not None else None)
        if state.focused_region_id is not None else None
    )

    # Give the list of windows to the background thread (procmon.py). It
    # must have the same sequence as on the screen, or the pids of incorrect
    # windows are read.
    windows_this_frame = sysmon_mode.sort_windows_by_drain(
        procmon.flatten_windows(state), known_stats=status_worker.get("windows") or [],
    )
    pid_feed.set(_resolve_visible_pids(
        windows_this_frame, loop_state.selected_id, loop_state.resolved_pid_cache, provider, cfg.sysmon_visible_slots,
    ))

    # None: this provider can't tell, so go by what tuicc did itself.
    has_focus = self_focused if self_focused is not None else not loop_state.dismissed
    # Good for this one frame only: whatever focus change shows up now is
    # tuicc taking back what a new window took a frame ago.
    reclaimed_focus = loop_state.expect_focus_reclaim
    loop_state.expect_focus_reclaim = False

    if resolved_focused_region_id is not None and resolved_focused_region_id != loop_state.last_focused_region_id:
        loop_state.origin_region_id = loop_state.last_focused_region_id
        loop_state.last_focused_region_id = resolved_focused_region_id
        if has_focus and not reclaimed_focus:
            # The focus moved to a different workspace. Clear the selection,
            # so that the code below selects the new workspace. If not, apps
            # would open on the old one. While a different window has the
            # focus, do nothing. This runs again when tuicc gets the focus
            # back.
            loop_state.selected_id = None

    # tuicc shows again. The code above does not see this if the user stayed
    # on the same workspace. self_focused() also sees it when a WM key hides
    # or shows tuicc. This does not run when tuicc only takes the focus back
    # from a window that it opened, because the user can still type.
    had_focus = loop_state.self_was_focused if self_focused is not None else has_focus
    if self_focused and not loop_state.self_was_focused and not reclaimed_focus:
        reset_ui_state(loop_state, resize, spawn_picker, help_state, launcher, wifi_agent, bluez_agent)
    loop_state.self_was_focused = bool(self_focused)

    restore = action_ctx.restore
    names = wm_config.workspace_names if wm_config is not None else None
    if moves.entries:
        result = pending_moves.process(
            moves, provider, state, now, has_focus, had_focus,
            fullscreen_only=cfg.fullscreen_only, wm_config=wm_config,
        )
        loop_state.expect_focus_reclaim = result.reclaimed_focus
        winrestore.note_result(restore, result, provider, state, now, names)
        if result.restored_regions and (loop_state.focus_id is None or loop_state.focus_id == loop_state.last_focused_region_id):
            # Show the workspace of the restored windows, but only if the
            # user did not select a different one. Without this, the preview
            # is empty after a restore. This does not run after a launch,
            # because focus_id is also the target of the next app.
            loop_state.focus_id = result.restored_regions[-1]
        if result.already_open:
            app_name, region_name = result.already_open[-1]
            if region_name is None:
                where = "but hidden"
            else:
                where = f"on {region_name if cfg.show_workspace_number else workspace_display_label(region_name)}"
            show_toast(loop_state, f"{app_name} is already open {where}", 3.0)
        if result.failure_messages:
            # Only the last message shows. It stays longer than 3 s, because
            # an error is important.
            show_toast(loop_state, result.failure_messages[-1], 5.0, urgent=True)

    if restore.regions:
        known_ids = {w.id for w in state.all_windows()}
        said = winrestore.advance(
            restore, provider, state, now, lambda slot: _launch_slot(slot, moves, provider, known_ids, now), names,
            watching=any("slot" in entry for entry in moves.entries), in_front=bool(self_focused),
        )
        if said is not None:
            message, problem = said
            show_toast(loop_state, message, 5.0, urgent=problem)

    # If the user goes to a different module, close the expanded row. One
    # check in each frame is sufficient for all ways to leave.
    if loop_state.active_module != "winrestore" and winrestore_mode.is_expanded():
        winrestore_mode.collapse()
    if loop_state.active_module != "media" and media_mode.is_expanded():
        media_mode.collapse()
    if loop_state.active_module != "sysmon" and sysmon_mode.is_expanded():
        sysmon_mode.collapse()
    # The backend failed while the user browses. Stop browsing, because
    # there is nothing to select. handle_connectivity_browsing removes the
    # mode at the next key.
    if connectivity_mode.is_browsing() and status_worker.get_error(connectivity_mode.browsing_section()):
        # Its header, which says what is wrong. The item is gone, and
        # the recovery below would select a workspace.
        loop_state.selected_id = connectivity_mode.header_id(connectivity_mode.browsing_section())
        connectivity_mode.stop_browsing()

    # Read once for the whole frame: another thread replaces these lists,
    # and the selection has to be in the very list that gets drawn.
    networks, devices = status_worker.get("wifi"), status_worker.get("bluetooth")

    # Waits until it can be seen: tuicc has the focus and nothing else
    # is on the top line.
    if (bluez_agent is not None and has_focus and loop_state.resize_message is None
            and not (resize.active or spawn_picker.active or help_state.active)):
        refused = connectivity_mode.refused_message(bluez_agent.take_refused(), devices, cfg)
        if refused is not None:
            show_toast(loop_state, refused, 8.0, urgent=True)

    if connectivity_mode.is_browsing():
        section = connectivity_mode.browsing_section()
        shown = connectivity_mode.connected_first(networks if section == "wifi" else devices) or []
        loop_state.selected_id = connectivity_mode.browsing_selection(section, shown, loop_state.selected_id)

    # A saved layout contains only the number of the workspace. Change it
    # into the full name, so that the sidebar finds it.
    raw_winrestore_preview = winrestore_mode.expanded_preview()
    winrestore_preview = None
    if raw_winrestore_preview is not None:
        workspace_names = wm_config.workspace_names if wm_config is not None else None
        winrestore_preview = {
            resolve_workspace_target(target, workspace_names): windows
            for target, windows in raw_winrestore_preview.items()
        }

    # All placement modes, with the groups on the target workspace. Tab uses
    # the same list. This asks the WM, so it runs only while the user types.
    launcher_placement_options = []
    launcher_target_name = None
    if launcher.typing_mode:
        launcher.list_rows = launcher_mode.list_rows(launcher, boxes.get("preview"))
        target_region = launcher_mode.chosen_target(launcher, loop_state.focus_id)
        if target_region is None:
            target_region = state.focused_region_id
        groups = provider.list_container_groups(target_region) if target_region is not None else []
        launcher_placement_options = launcher_mode.placement_mode_options(groups)
        if target_region is not None:
            launcher_target_name = resolve_workspace_target(target_region, wm_config.workspace_names if wm_config is not None else None)
            if not cfg.show_workspace_number:
                launcher_target_name = workspace_display_label(launcher_target_name)

    ctx = RenderContext(
        state=state,
        selected_id=loop_state.selected_id,
        focus_id=launcher_mode.chosen_target(launcher, loop_state.focus_id),
        theme=loop_state.theme_pairs,
        config=cfg,
        pending_confirm=loop_state.pending_confirm,
        active_module=loop_state.active_module,
        typing_mode=launcher.typing_mode,
        search_query=launcher.search_query,
        search_selected_index=launcher.search_selected_index,
        launches=launcher.launches,
        launcher_placement_mode=launcher.placement_mode,
        launcher_placement_options=launcher_placement_options,
        launcher_target_name=launcher_target_name,
        launcher_list_rows=launcher.list_rows,
        wifi_networks=networks,
        bluetooth_devices=devices,
        # An error of the backend is more important than an error of the
        # agent.
        wifi_error=status_worker.get_error("wifi") or wifi_agent.get_error(),
        bluetooth_error=status_worker.get_error("bluetooth") or (bluez_agent.get_error() if bluez_agent else None),
        status=status_worker,
        winrestore_preview=winrestore_preview,
        control_colors=control_colors,
        cava=cava_reader,
        preview_renderers=PREVIEW_RENDERERS,
        wm_config=wm_config,
    )

    items = collect_nav_items(cfg.layout, boxes, ctx)
    ordered = tab_order(items, mode=cfg.tab_order)

    still_valid = any(item.id == loop_state.selected_id for item in ordered)
    # Right or Left can go to a module without items, and selected_id is
    # then None. This is correct, so do not select a different item.
    intentionally_unselected = loop_state.selected_id is None and not any(
        module_of_item(item) == loop_state.active_module for item in ordered
    )
    # While typing it can wait: the launch target would move with it.
    if not still_valid and not intentionally_unselected and not launcher.typing_mode:
        match = None
        for item in ordered:
            if item.target_kind == "region" and item.focus_target == resolved_focused_region_id:
                match = item
                break
        if match is None and ordered:
            match = ordered[0]
        if match is not None:
            # Use resolve_selection(), so that focus_id and active_module
            # also change.
            loop_state.selected_id, loop_state.active_module, loop_state.focus_id = resolve_selection(match, loop_state.focus_id)
        else:
            loop_state.selected_id = None
        ctx.selected_id = loop_state.selected_id
        ctx.focus_id = loop_state.focus_id
        ctx.active_module = loop_state.active_module

    selected_item = None
    for item in ordered:
        if item.id == loop_state.selected_id:
            selected_item = item
            break
    # What the preview is about. During a search that is the launch, not
    # whatever was selected before it.
    ctx.selected_item = launcher_mode.preview_item(launcher) if launcher.typing_mode else selected_item
    question = asked(ctx)
    if question is not None:
        if has_room_for_question(boxes.get("preview")):
            ctx.question_box, ctx.selected_item = "preview", question
        else:
            ctx.question_box = module_of_item(question)

    return FrameResult(
        ctx=ctx, boxes=boxes, term_width=term_width, term_height=term_height,
        ordered=ordered, selected_item=selected_item,
    )
