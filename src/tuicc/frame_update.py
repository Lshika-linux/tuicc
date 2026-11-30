"""update_frame() — "what does this frame's world look like": WM state,
pid resolution, focus-transition detection, pending_moves processing,
two-level auto-collapse, and the RenderContext/ordered-nav-list build
that feeds draw_all() and the key-dispatch chain that follows it, both
still in main.py. NOT the key-dispatch chain itself — this never calls
a do_*()/handle_*() function or touches MODE_HANDLERS/HANDOFF_TARGETS.

Same "construction/computation, not keypress dispatch" category as
app_setup.build_app() — not unit-tested for the same reason: live I/O
throughout (provider.get_state(), status_worker.get(...), stdscr, the
D-Bus agent mailboxes) with nothing to fake it against cheaply. Does not
import config.py (receives cfg only via app.cfg), matching
resize_mode.py's own boundary.
"""

import time
from dataclasses import dataclass

from tuicc.context import RenderContext
from tuicc.loop_state import push_mode, pop_mode
from tuicc.layout_engine import compute_boxes
from tuicc.navigation import tab_order, resolve_selection, module_of_item
from tuicc.render import collect_nav_items, PREVIEW_RENDERERS
from tuicc.wm_config_parser import resolve_workspace_target
from tuicc import procmon, pending_moves, resize_mode, winrestore
from tuicc.modules import winrestore as winrestore_mode
from tuicc.modules import media as media_mode
from tuicc.modules import sysmon as sysmon_mode
from tuicc.modules import connectivity as connectivity_mode
from tuicc.modules import launcher as launcher_mode


def _resolve_visible_pids(windows, selected_id, resolved_pid_cache, provider, visible_slots):
    """Fills in `pid` for any procmon.WindowInfo currently missing one
    (i3 has no native pid on its IPC tree — see providers/base.py's
    resolve_pid()) via Provider.resolve_pid(), main-thread, only for
    windows within sysmon.py's currently-visible scroll window — a
    possibly-slow on-demand X11 lookup on i3, so resolving every window
    every frame would waste work on a long, scrolled-out-of-view list.
    Resolved pids are cached indefinitely in `resolved_pid_cache` (not
    on WindowInfo, rebuilt fresh every frame) — a closed window's
    orphaned entry is harmless, same accepted-growth tradeoff as
    CLAUDE/NOTES/wm-quirks.md#no-focus-pid-criteria.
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
    """What update_frame() computed this frame that the dispatch chain
    (still in main()) needs again. boxes/term_width/term_height/ordered/
    selected_item are per-frame-only, deliberately excluded from
    LoopState (same reasoning loop_state.py's own docstring gives) —
    this-frame-computed context, not cross-frame session state. state
    is NOT a separate field — ctx.state already holds it
    (ctx = RenderContext(state=state, ...)); returning it twice would
    just be a desync risk with nothing enforcing the two stay equal.
    """
    ctx: RenderContext
    boxes: dict
    term_width: int
    term_height: int
    ordered: list
    selected_item: object | None


def reset_ui_state(loop_state, resize, spawn_picker, help_state, launcher, wifi_agent, bluez_agent):
    """Cancels every kind of in-progress interaction and forces
    navigation back to clean, top-level sidebar state — shared by
    main.py's do_dismiss() (dismissing through tuicc's own action
    handlers) and update_frame()'s own self_focused()-transition
    detection below (a genuine resummon, however it happened) instead
    of each keeping its own copy. See do_dismiss()'s own docstring in
    main.py for the full "why" (mode_stack never getting reset used to
    leave a leftover menu/prompt claiming every keypress after
    resummon) — this is exactly that logic, minus the two
    dismiss-specific steps (loop_state.dismissed/provider.dismiss_self())
    that only make sense when tuicc is actually about to hide.

    active_module="sidebar", not None: the stale-selection recovery
    block below treats selected_id=None as deliberate (skips recovery)
    whenever active_module currently has zero nav items — exactly
    "launcher"'s permanent state, the most common thing to have been
    mid-interaction with. Leaving active_module untouched (or clearing
    it to None, which also never matches a real item) would silently
    suppress the very recovery this function exists to make reliable.
    """
    resize_mode.exit_edit_mode(resize)  # ends browsing AND editing, either level
    spawn_picker.active = False
    spawn_picker.choices = []
    help_state.active = False
    launcher_mode.exit_typing_mode(launcher)
    # cancel_passphrase_entry()/cancel_pairing_confirm() alone only
    # clear connectivity.py's own UI-side display state — found live,
    # this wasn't enough on its own: the underlying D-Bus agent's
    # mailbox stays pending (nobody ever actually replied to iwd/
    # bluez's own RequestPassphrase/RequestConfirmation call), so the
    # per-frame mailbox check just above this function pushes
    # connectivity_passphrase/pairing right back onto mode_stack the
    # very next frame, undoing the reset. wifi_agent.cancel_current()/
    # bluez_agent.cancel_current() are the exact same calls
    # main.py's handle_connectivity_passphrase()/handle_connectivity_
    # pairing() already make on a real Escape keypress — both are
    # already safe no-ops when nothing's actually pending.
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
    loop_state.mode_stack = ["normal"]
    loop_state.selected_id = None
    loop_state.active_module = "sidebar"


def update_frame(stdscr, app, loop_state, resize, spawn_picker, help_state, launcher, moves, tiled_restore, placements) -> FrameResult:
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

    # Drives a faster redraw cadence below — the idle 1000ms cadence
    # alone would turn the marquee's smooth 1-char slide into a visible
    # jump.
    marquee_active = media_mode.has_scrolling_content(status_worker.get("media"))

    # Lazy: only run the visualizer while something could show AND the
    # current preset even has a media box for it.
    media_module_present = any(b.name == "media" for b in cfg.layout.boxes)
    media_players = status_worker.get("media") or []
    any_playing = any(p.playback_status == "Playing" for p in media_players)
    if media_module_present and any_playing:
        cava_reader.start()
    else:
        cava_reader.stop()

    # Runs every frame, before getch() reads a key — a live iwd/bluez
    # daemon callback can cancel a passphrase/pairing prompt at any
    # moment, so this claims mode_stack ahead of any keypress-driven
    # claim, not by dispatch order (moot now — one stack, one top). See
    # CLAUDE/NOTES/design-decisions.md#mode-stack-phase-1.
    #
    # Must not close on the Enter keypress itself — iwd/bluez haven't
    # tried the passphrase/pairing yet at that point, only
    # mark_*_submitted() has run (modules/connectivity.py).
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

    connectivity_wants_input = (
        loop_state.pending_confirm is None
        and not resize.active and not spawn_picker.active and not help_state.active
        # "connectivity_browsing" too, not just "normal" — individual
        # wifi/bt rows are only ever reachable while browsing (see
        # connectivity.py's own "level-2 browsing" section), so a
        # passphrase/pairing callback triggered by pressing Enter there
        # has to be able to nest ON TOP of it (same "help_colors" nests
        # on "help" idiom) rather than never being noticed at all.
        and loop_state.mode_stack[-1] in ("normal", "connectivity_browsing")
    )
    # Also fires mid-retry (iwd re-asking RequestPassphrase after a
    # wrong password) — gated to only when actually WAITING on a
    # result, not while still typing, or has_pending() alone would
    # re-fire every frame and wipe out what's being typed.
    if wifi_agent.mailbox.has_pending() and (
        connectivity_wants_input
        or (loop_state.mode_stack[-1] == "connectivity_passphrase" and connectivity_mode.is_passphrase_waiting())
    ):
        request = wifi_agent.mailbox.get_request()
        connectivity_mode.start_passphrase_entry(request.ssid)
        # push_mode() is idempotent — the retry case above (iwd
        # re-asking after a wrong password) reaches here with the
        # frame already pushed, and needs to stay a single frame.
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
    # connectivity.py's own guaranteed scan-reassurance blink (see
    # guarantee_scan_blink()'s docstring) needs the same fast tick a
    # real pending action gets — its own window outlives
    # status_worker.has_pending() by design (a real scan completes
    # almost instantly; the reassurance blink deliberately doesn't).
    scan_blink_guaranteed = (
        connectivity_mode.is_scan_blink_guaranteed("wifi")
        or connectivity_mode.is_scan_blink_guaranteed("bluetooth")
    )
    # Animation cadences only while tuicc's own window has focus: hidden
    # in the scratchpad (or behind another window) nobody sees cava or
    # the marquee move, and redrawing 30x a second there was most of
    # tuicc's idle CPU. None (can't tell) counts as visible.
    animating = app.tree_refresh.self_focused is not False
    stdscr.timeout(
        50 if (moves.entries or action_ctx.restore_queue or status_worker.has_pending()
               or loop_state.resize_message is not None or agent_has_pending
               or scan_blink_guaranteed)
        else int(media_mode.CAVA_REDRAW_SECONDS * 1000) if animating and cava_reader.is_running()
        else int(media_mode.MARQUEE_STEP_SECONDS * 1000) if animating and marquee_active
        # 300, not 1000: draw() reruns unconditionally every frame
        # regardless of cadence, so redrawing more often while idle is
        # free — and a 1s idle cadence would stack atop Domains already
        # polling as fast as 1s.
        else 300
    )
    stdscr.erase()

    term_height, term_width = stdscr.getmaxyx()
    boxes = compute_boxes(cfg.layout, term_width, term_height)
    # Not a fresh GET_TREE every frame: app.tree_refresh re-reads the
    # tree only after the WM reported a change (see tree_refresh.py).
    now = time.monotonic()
    if app.tree_refresh.due(now):
        app.tree_refresh.refresh(provider, now)
    state = app.tree_refresh.state
    # state.focused_region_id is always the bare workspace number
    # (providers/sway.py's parse_tree() — a provider's own truthful
    # contract, unchanged) — resolved here, once, against wm_config's
    # own known full names so it's comparable to sidebar.py's NavItem.
    # focus_target, which CAN be a resolved full name now (see
    # wm_config_parser.resolve_workspace_target()'s own docstring).
    # Found live: without this, the stale-selection recovery block
    # below could never match the actually-focused workspace once it
    # had a configured "N:Name" identity, silently falling back to
    # whatever NavItem happened to sort first instead.
    resolved_focused_region_id = (
        resolve_workspace_target(state.focused_region_id, wm_config.workspace_names if wm_config is not None else None)
        if state.focused_region_id is not None else None
    )

    # Publishes this frame's window list for the background "windows"
    # Domain (procmon.py) — must run before this frame's own
    # RenderContext/nav_items below, and sorted the same way
    # sysmon.py's own display sort is, or the lazy pid-resolution below
    # picks a different "visible" set than what's about to be shown.
    windows_this_frame = sysmon_mode.sort_windows_by_drain(
        procmon.flatten_windows(state), known_stats=status_worker.get("windows") or [],
    )
    pid_feed.set(_resolve_visible_pids(
        windows_this_frame, loop_state.selected_id, loop_state.resolved_pid_cache, provider, cfg.sysmon_visible_slots,
    ))

    if resolved_focused_region_id is not None and resolved_focused_region_id != loop_state.last_focused_region_id:
        loop_state.origin_region_id = loop_state.last_focused_region_id
        loop_state.last_focused_region_id = resolved_focused_region_id
        if loop_state.expect_focus_reclaim:
            # Self-inflicted (tuicc reclaiming its own focus after a
            # spawn/restore) — skip the reset below, but still update
            # origin/last_focused_region_id above.
            loop_state.expect_focus_reclaim = False
        else:
            # A real WM-focus transition (dismissed, workspace
            # switched, resummoned elsewhere) — force a re-sync via the
            # still_valid recovery block below, or focus_id/selected_id
            # stay pinned to a stale context and every launcher spawn
            # keeps targeting it.
            loop_state.selected_id = None

    # Independent of the transition-detector above, which only fires
    # when resolved_focused_region_id actually changes — it doesn't if
    # the user dismisses and resummons without ever leaving the
    # workspace tuicc was summoned from (confirmed live: this is the
    # common case, not an edge case). provider.self_focused() catches
    # a real resummon directly instead, whether it went through
    # main.py's own do_dismiss() or (also common) an external WM
    # keybind that never touches tuicc's own code at all.
    self_focused = app.tree_refresh.self_focused
    if self_focused and not loop_state.self_was_focused:
        reset_ui_state(loop_state, resize, spawn_picker, help_state, launcher, wifi_agent, bluez_agent)
    loop_state.self_was_focused = bool(self_focused)

    if action_ctx.pending_layout_regions:
        # Real IPC side effects follow (append_layout, a real WM
        # workspace switch per region needing tree reconstruction) —
        # see ActionContext.pending_layout_regions' own docstring for
        # why this can't run any earlier than the frame right after a
        # "load" (or a load confirm's "yes") actually queued something
        # here. Absorbed into tiled_restore's own queue, not spawned
        # directly — advance_tiled_restore() below drives it one region
        # at a time, never all at once (see its own docstring —
        # CLAUDE/NOTES/design-decisions.md#append-layout-tiled-restore's
        # "Phase 3 correction" for why: a real, live-confirmed bug when
        # multiple regions' placeholders were ever open at once).
        tiled_restore.queued_regions.extend(action_ctx.pending_layout_regions)
        action_ctx.pending_layout_regions.clear()

    winrestore.advance_tiled_restore(
        tiled_restore, moves, provider, action_ctx.restore_queue, time.monotonic(),
        workspace_names=wm_config.workspace_names if wm_config is not None else None,
    )

    if action_ctx.restore_queue:
        known_ids = {w.id for r in state.regions for w in r.windows}
        spawn_failure = pending_moves.promote_restore_queue(
            moves, provider, action_ctx.restore_queue, known_ids, time.monotonic(),
            desktop_apps=launcher_mode.get_apps(),
        )
        if spawn_failure is not None:
            loop_state.resize_message = spawn_failure
            loop_state.resize_message_until = time.monotonic() + 5.0
            loop_state.resize_message_urgent = True

    if moves.entries:
        current_windows = [w for r in state.regions for w in r.windows]
        result = pending_moves.process(
            moves, provider, current_windows, loop_state.dismissed, time.monotonic(), cfg.fullscreen_only,
            own_region_id=loop_state.last_focused_region_id, wm_config=wm_config,
        )
        if result.reclaimed_focus:
            loop_state.expect_focus_reclaim = True
        if result.resolved_target_regions and (loop_state.focus_id is None or loop_state.focus_id == loop_state.last_focused_region_id):
            # expect_focus_reclaim suppresses the real-transition reset
            # while a restore/spawn is resolving, so focus_id
            # (preview.py's own target) never otherwise gets to follow
            # where it landed. Only auto-follow when nothing was
            # deliberately selected elsewhere — LOAD-BEARING: without
            # this the preview stayed permanently blank after a session
            # restore.
            loop_state.focus_id = result.resolved_target_regions[-1]
        if result.failure_messages:
            # Single-line toast, one at a time — a rare same-frame
            # multi-failure round silently keeps only the last, matching
            # this mechanism's existing one-thing-at-a-time nature (the
            # resize/spawn-picker hints already only ever show one
            # thing too). Longer than the routine 3.0s save/preset
            # toasts (loop_state.py's own doc comment) since a failure
            # is more important to actually notice.
            loop_state.resize_message = result.failure_messages[-1]
            loop_state.resize_message_until = time.monotonic() + 5.0
            loop_state.resize_message_urgent = True

    # Launcher placement-mode picker (CLAUDE/NOTES/design-decisions.md
    # #launcher-placement-mode) — cheap no-op whenever nothing's
    # pending. Runs right after process() above so a tag resolved this
    # very frame gets acted on the same frame, not one frame later —
    # unlike the tree-builder's tag consumption, there's no ordering
    # invariant here that needs the extra lag.
    pending_moves.advance_placements(placements, moves, provider)

    # A two-level module's expanded state may only be left via Escape
    # or picking an action, never silently by navigating elsewhere —
    # one check per frame catches every way active_module can change,
    # instead of patching each site.
    if loop_state.active_module != "winrestore" and winrestore_mode.is_expanded():
        winrestore_mode.collapse()
    if loop_state.active_module != "media" and media_mode.is_expanded():
        media_mode.collapse()
    if loop_state.active_module != "sysmon" and sysmon_mode.is_expanded():
        sysmon_mode.collapse()
    # Not the same trigger as the three above (those watch active_module
    # changing away — impossible here, connectivity_browsing claims
    # every key) — this one watches the browsed domain's backend dying
    # mid-browse instead, a known accepted edge case: lingering in a
    # claimed browse mode with nothing left to browse and no way out
    # but Escape would be actively unhelpful. Doesn't pop mode_stack
    # itself (only main.py owns that) — the next keypress's
    # handle_connectivity_browsing sees browsing_section() is None and
    # pops on its own, same load-bearing-else safety net resize_mode.
    # handle_editing_key's own fallback already relies on.
    if connectivity_mode.is_browsing() and status_worker.get_error(connectivity_mode.browsing_section()):
        connectivity_mode.stop_browsing()

    # Keeps loop_state.selected_id in sync with nav_items()'s own
    # empty-vs-real-items decision for the browsed section, proactively,
    # every frame — not just on entry (handle_wifi_header/
    # handle_bt_header already do that part). Found live: pressing the
    # (still being tested) wifi_power_toggle key while a REAL network
    # was selected didn't go through either header's entry path at
    # all — the list just emptied out from under an already-valid
    # selection mid-browse — so selected_id kept pointing at a ssid
    # that had just vanished from nav_items()'s own output, and the
    # generic stale-selection recovery below (unaware this module is
    # mid-claimed-browse) reassigned it to an unrelated module
    # (sidebar) while mode_stack kept every key trapped here regardless
    # — the exact same "looks frozen, never actually hung" shape
    # documented on _empty_browsing_nav_item()'s own docstring, just
    # triggered by a mid-browse transition instead of on entry. Handles
    # both directions symmetrically: items emptying (jump to the
    # placeholder) and items reappearing while still on the placeholder
    # (jump to the first real one) — without the second half, refilling
    # the list would just re-trigger the identical problem in reverse.
    if connectivity_mode.is_browsing():
        browsing_section_name = connectivity_mode.browsing_section()
        id_prefix = "wifi" if browsing_section_name == "wifi" else "bt"
        empty_id = f"connectivity:{id_prefix}:empty"
        browsing_items = status_worker.get(browsing_section_name) or []
        if not browsing_items:
            if loop_state.selected_id != empty_id:
                loop_state.selected_id = empty_id
        elif loop_state.selected_id == empty_id:
            first_key = browsing_items[0].ssid if browsing_section_name == "wifi" else browsing_items[0].id
            loop_state.selected_id = f"connectivity:{id_prefix}:{first_key}"

    # winrestore.py's own capture_session() always records a saved
    # layout's target_region as the bare workspace number (capture is
    # independent of workspace-name resolution, deliberately unchanged
    # — see pending_moves.process()'s own docstring for why that
    # resolution happens at restore/use time instead). Resolved here,
    # once, so sidebar.py's own ws_id (which CAN be a resolved
    # "N:Name" now) actually finds a match — found live, a bare-vs-
    # resolved mismatch here silently zeroed out every "what would this
    # layout restore here" preview.
    raw_winrestore_preview = winrestore_mode.expanded_preview()
    winrestore_preview = None
    if raw_winrestore_preview is not None:
        workspace_names = wm_config.workspace_names if wm_config is not None else None
        winrestore_preview = {
            resolve_workspace_target(target, workspace_names): apps
            for target, apps in raw_winrestore_preview.items()
        }

    # The launcher's own placement-mode row needs the FULL live options
    # list (including any real "S1"/"T1"/... existing groups on the
    # target region, not just the 4 fixed categories — asked for live:
    # "taky v by se v tom seznamu měl objevovat into S1, T1 cokoliv if
    # applicable"), same list main.py's own handle_launcher() already
    # builds for Tab-cycling (launcher_mode.placement_mode_options()) —
    # reused here, not re-derived, so the row always shows exactly
    # what Tab can actually reach. Only queried while typing_mode is
    # true (an IPC round trip every frame otherwise, for a row nobody's
    # looking at) — same "nothing cached, but don't do needless work
    # either" restraint status_worker-fed fields on this same
    # RenderContext already follow.
    launcher_placement_options = []
    if launcher.typing_mode:
        target_region = loop_state.focus_id if loop_state.focus_id is not None else state.focused_region_id
        groups = provider.list_container_groups(target_region) if target_region is not None else []
        launcher_placement_options = launcher_mode.placement_mode_options(groups)

    ctx = RenderContext(
        state=state,
        selected_id=loop_state.selected_id,
        focus_id=loop_state.focus_id,
        theme=loop_state.theme_pairs,
        config=cfg,
        pending_confirm=loop_state.pending_confirm,
        active_module=loop_state.active_module,
        typing_mode=launcher.typing_mode,
        search_query=launcher.search_query,
        search_selected_index=launcher.search_selected_index,
        launcher_placement_mode=launcher.placement_mode,
        launcher_placement_options=launcher_placement_options,
        wifi_networks=status_worker.get("wifi"),
        bluetooth_devices=status_worker.get("bluetooth"),
        # Poll failure (backend unreachable) takes priority over an
        # agent registration failure — the more complete outage.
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
    # LOAD-BEARING: a Left/Right jump onto an empty module sets
    # selected_id=None on purpose. Without this check, still_valid is
    # False for that same reason and the recovery below immediately
    # undoes the jump on the very same frame.
    intentionally_unselected = loop_state.selected_id is None and not any(
        module_of_item(item) == loop_state.active_module for item in ordered
    )
    if not still_valid and not intentionally_unselected:
        match = None
        for item in ordered:
            if item.target_kind == "region" and item.focus_target == resolved_focused_region_id:
                match = item
                break
        if match is None and ordered:
            match = ordered[0]
        if match is not None:
            # Through resolve_selection(), not a hand-rolled
            # selected_id-only update — otherwise focus_id/active_module
            # can drift out of sync with it (found live: preview kept
            # showing a stale workspace).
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
    ctx.selected_item = selected_item

    return FrameResult(
        ctx=ctx, boxes=boxes, term_width=term_width, term_height=term_height,
        ordered=ordered, selected_item=selected_item,
    )
