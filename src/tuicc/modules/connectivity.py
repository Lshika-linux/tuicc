"""Connectivity module: wifi networks and bluetooth devices, in two
sections of one box. WiFi/Bluetooth headers are the only level-1
(cross-module Tab-reachable) items — Enter on one claims mode_stack
("connectivity_browsing") and browses that section's own networks/
devices exclusively; see this module's own "level-2 browsing" section
docstring for the full design (a genuine input claim, not the
orthogonal two-level-expand mechanism winrestore.py/media.py/sysmon.py
use). Within browsing, Enter connects/disconnects the selected item —
actual connect/disconnect happens on the StatusWorker's background
thread (ctx.status), never blocking the render loop.

CLAUDE/VISION.md's R4 added two more input claims this module owns the
display state for, same "module-level state, main.py notices and pushes
onto mode_stack on its behalf" idiom winrestore.py's naming field
established: a wifi passphrase prompt (is_entering_passphrase()'s own
quartet, driven by iwd_agent.py's IwdAgent registering a D-Bus agent
with iwd) and a bluetooth pairing confirm (is_confirming_pairing(),
driven by bluez_agent.py's BluezAgent). Both are triggered from
outside normal navigation entirely — an iwd/bluez daemon callback can
arrive at any time, not just right after a keypress — so main.py
notices them via IwdAgent.mailbox.has_pending()/BluezAgent.mailbox.
has_pending() each frame, not via dispatch_action() the way every
other mode_stack tier in this codebase is entered. See
agent_mailbox.py's own module docstring for the cross-thread handoff
this all rests on.

---
IMPORTANT: draw() and nav_items() must agree on exactly which row
each item lands on. Rather than computing row positions twice (and
risking the two computations drifting apart), _build_rows() is the
single source of truth both functions iterate over.
"""

import curses
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from tuicc.navigation import NavItem
from tuicc.render_utils import (
    centered_x, draw_box_outline, draw_width_safe, display_width, wc_ljust, wc_truncate,
    wrap_text,
)
from tuicc.keybinds import key_label
from tuicc.windowed_list import section_nav_indices as _section_nav_indices
from tuicc.windowed_list import section_rows as _section_rows
from tuicc.windowed_list import header_with_count as _header_with_count


SIGNAL_SEGMENTS = 5


def _signal_bars(signal):
    """5 discrete filled/empty segments, always all 5 shown, plain
    Unicode Geometric Shapes (▮/▯). See
    CLAUDE/NOTES/design-decisions.md#connectivity-module-design for why.
    None (backend can't report a signal) renders as all-empty, keeping
    the "always 5 segments" visual consistency intact.
    """
    if signal is None:
        return "▯" * SIGNAL_SEGMENTS
    # Integer ceiling division into 5 equal 20%-wide buckets — any
    # nonzero signal shows at least 1 filled segment (never looks like
    # "no signal" when there IS one, however weak), 100% shows all 5.
    level = min(SIGNAL_SEGMENTS, max(0, (signal + 19) // 20))
    return "▮" * level + "▯" * (SIGNAL_SEGMENTS - level)


def _selected_wifi_index(networks, selected_id):
    """Which index into `networks` the current selection corresponds
    to, if any — used to anchor the scroll window (windowed_list.
    window_start) so navigating onto a network keeps its row in view.
    Same pattern media.py's own _selected_output_index uses.
    """
    if not selected_id or not selected_id.startswith("connectivity:wifi:") \
            or selected_id == "connectivity:wifi:header":
        return None
    ssid = selected_id.split(":", 2)[2]
    for i, network in enumerate(networks):
        if network.ssid == ssid:
            return i
    return None


def _selected_bt_index(devices, selected_id):
    if not selected_id or not selected_id.startswith("connectivity:bt:") \
            or selected_id == "connectivity:bt:header":
        return None
    device_id = selected_id.split(":", 2)[2]
    for i, device in enumerate(devices):
        if device.id == device_id:
            return i
    return None


def required_fh(cfg) -> int:
    """How many rows this box needs: WiFi header + visible_slots WiFi
    rows + a spacer + Bluetooth header + visible_slots Bluetooth rows,
    plus 2 for the top/bottom border — 2*visible_slots + 5. Constant
    regardless of how many real networks/devices actually exist (the
    windowed-list section always renders exactly visible_slots rows,
    real or "[empty]" placeholder), so this only depends on the
    CONFIG value, never runtime state. Used by render.py's
    apply_auto_fh() for boxes with fh_auto set.
    """
    return 2 * cfg.connectivity_visible_slots + 5


def connected_first(devices):
    """Neither WiFi nor Bluetooth has an inherent relevance ordering
    guaranteed across every backend — this client-side sort is what
    actually provides it, applied uniformly to both rather than relied
    on being "free" from any one daemon. Originally written Bluetooth-
    only: bluez's GetManagedObjects() walk (get_devices()) returns
    devices in whatever order the D-Bus object tree happens to
    iterate, arbitrary from tuicc's own point of view, while iwd's
    Station.GetOrderedNetworks() (IwdBackend.get_networks()'s own
    D-Bus call) DOES hand back the connected network sorted first on
    its own — confirmed live, no client-side sort needed there, which
    is why this used to be called only for ctx.bluetooth_devices.
    Found live testing the NetworkManager backend for real: its own
    get_networks() (a manual per-BSSID walk + merge, no equivalent
    "ordered" D-Bus call to lean on — see networkmanager.py's own
    module docstring for why its whole approach differs from iwd's)
    carries no such guarantee either, so a connected network could
    just as easily land third in a 3-slot view as bluez's own devices
    once did (found live, Rafi's own report, the original reason this
    function exists at all) — now applied to WiFi too, harmless on iwd
    since sorting an already-sorted list changes nothing. `None` stays
    `None` (a poll error, nothing to sort); Python's own sorted() is
    stable, so items tied on `connected` keep their original relative
    order rather than being shuffled for no reason.

    Whatever walks the list instead of drawing it (Enter on a header,
    Up/Down in main.py, the selection's upkeep in frame_update.py) has
    to go by this order too, or the selection jumps around on screen.
    """
    if devices is None:
        return None
    return sorted(devices, key=lambda d: not d.connected)


def _build_rows(ctx, box_h):
    """One row per line the box will render, in order — the single
    source of truth draw() and nav_items() both walk, so their row
    indices can never drift apart. WiFi/Bluetooth each get a
    fixed-slot-plus-scroll window (windowed_list.py, shared with
    media.py/sysmon.py) — see CLAUDE/NOTES/design-decisions.md
    #connectivity-module-design. box_h is accepted for signature
    symmetry with media.py's _build_rows but unused here.
    """
    wifi_networks = connected_first(ctx.wifi_networks)
    bluetooth_devices = connected_first(ctx.bluetooth_devices)
    visible_slots = ctx.config.connectivity_visible_slots

    selected_wifi_index = _selected_wifi_index(wifi_networks or [], ctx.selected_id)
    selected_bt_index = _selected_bt_index(bluetooth_devices or [], ctx.selected_id)

    rows = [("wifi_header", _header_with_count("WiFi", wifi_networks))]
    rows.extend(_section_rows(wifi_networks, ctx.wifi_error, selected_wifi_index, "wifi_item", "network",
                               visible_slots=visible_slots))

    rows.append(("spacer", None))
    rows.append(("bt_header", _header_with_count("Bluetooth", bluetooth_devices)))
    rows.extend(_section_rows(bluetooth_devices, ctx.bluetooth_error, selected_bt_index, "bt_item", "device",
                               visible_slots=visible_slots))

    return rows


# ---------- R4: wifi passphrase entry (iwd_agent.py's RequestPassphrase) ----------
# Same "module-level state, quartet of functions" shape as winrestore.py's
# naming field — see this module's own docstring for why main.py
# notices and drives this differently (IwdAgent.mailbox.has_pending(),
# not a dispatch_action() call).

_entering_passphrase_ssid = None  # str | None — set for the whole flow: typing, waiting, AND showing an error
_passphrase_input = ""
# True from the moment the typed passphrase is actually sent to iwd
# until the real connect result (success/failure) is known — see
# CLAUDE/NOTES/design-decisions.md#connectivity-module-design for why
# this must stay open rather than close the instant Enter is pressed.
# StatusWorker.is_pending("wifi", ssid) stays True for the whole
# duration, from the first Enter on the network row through the agent
# round-trip to the final success/error.
_passphrase_waiting = False
_passphrase_error = None  # str | None — the most recent failed attempt's real error message
_passphrase_visible = False  # show-hide toggle (Tab, see toggle_passphrase_visibility())
_passphrase_asked_again = False  # the daemon wasn't content with the last answer


def is_entering_passphrase() -> bool:
    return _entering_passphrase_ssid is not None


def entering_passphrase_ssid() -> str | None:
    """The ssid this flow is currently for, or None if nothing's in
    progress — main.py's own top-of-loop resolution check (is the real
    connect attempt still running, has it failed) needs this to know
    WHICH network's StatusWorker state to look at."""
    return _entering_passphrase_ssid


def start_passphrase_entry(ssid: str) -> None:
    """Called for the FIRST prompt (a brand new RequestPassphrase) AND
    for a RETRY — iwd asking again after a wrong passphrase calls
    RequestPassphrase a second time, which main.py notices the exact
    same way as the first (see its own "connectivity_passphrase" tier)
    — always resets back to a fresh typing state, discarding whatever
    was typed/shown before.
    """
    global _entering_passphrase_ssid, _passphrase_input, _passphrase_waiting, _passphrase_error, _passphrase_visible
    global _passphrase_asked_again
    _passphrase_asked_again = _passphrase_waiting and ssid == _entering_passphrase_ssid
    _entering_passphrase_ssid = ssid
    _passphrase_input = ""
    _passphrase_waiting = False
    _passphrase_error = None
    _passphrase_visible = False


def cancel_passphrase_entry() -> None:
    """Discards the whole flow without producing a further answer —
    called on the user pressing Escape (only reachable while typing or
    looking at an error, never while _passphrase_waiting — see
    main.py's own tier) and on main.py noticing the daemon itself
    already cancelled the request (IwdAgent.mailbox.has_pending() went
    False on its own — see agent_mailbox.py's module docstring)."""
    global _entering_passphrase_ssid, _passphrase_input, _passphrase_waiting, _passphrase_error, _passphrase_visible
    _entering_passphrase_ssid = None
    _passphrase_input = ""
    _passphrase_waiting = False
    _passphrase_error = None
    _passphrase_visible = False


def handle_passphrase_key(key: int) -> bool:
    """Same shape as winrestore.py's handle_naming_key — Enter isn't
    handled here (submitting needs the live IwdAgent this function
    doesn't have), so the caller checks for confirm before falling
    back to this for everything else. Returns still_claiming (False
    only on Escape, though main.py's own Escape branch already
    short-circuits before reaching this — kept for the same shape/
    safety-net reasoning handle_naming_key's own comment gives).
    """
    global _passphrase_input
    if key == 27:  # Escape
        return False
    if key in (curses.KEY_BACKSPACE, 127, 8):
        _passphrase_input = _passphrase_input[:-1]
        return True
    if 32 <= key <= 126:
        _passphrase_input += chr(key)
    return True


def toggle_passphrase_visibility() -> None:
    """Bound to wifi_passphrase_visibility_toggle (default Tab — see
    that keybind's own comment in defaults/config.toml for why Tab and
    not, say, a Ctrl+ combo: this overlay is a full mode_stack tier
    that swallows every key, and any printable character typed here
    becomes part of the passphrase itself via handle_passphrase_key
    above, so the toggle can't be a plain letter without also typing
    itself into the field. Global_shortcuts fire before module-local
    keys ever see them (main.py's loop order — see GUIDE.md), so a
    Ctrl+<letter> pick would risk silently triggering an unrelated
    power_menu action (e.g. Ctrl+R already means Reboot) instead of
    ever reaching here — Tab carries no such risk and, being a fully
    modal overlay, doesn't compete with Tab's usual next-item meaning
    either."""
    global _passphrase_visible
    _passphrase_visible = not _passphrase_visible


def is_passphrase_visible() -> bool:
    return _passphrase_visible


def apply_passphrase() -> str | None:
    """The typed passphrase (may be empty — an empty submit is still a
    real answer main.py hands to IwdAgent.reply_passphrase(), not
    treated as a cancel; iwd itself will simply reject an empty
    passphrase and the connect fails the normal way), or None if
    nothing's in progress. Does NOT clear the flow — main.py still
    needs is_entering_passphrase()/the ssid while it waits for the
    real connect result; call mark_passphrase_submitted() right after
    actually handing this to IwdAgent.reply_passphrase(). Unlike
    winrestore.py's apply_naming(), also never writes anything to cfg —
    the caller is the one that knows how to deliver this answer.
    """
    if _entering_passphrase_ssid is None:
        return None
    return _passphrase_input


def mark_passphrase_submitted() -> None:
    """Called right after main.py hands the typed text to
    IwdAgent.reply_passphrase() — switches the overlay from "typing"
    to "waiting for the real result", see is_passphrase_waiting()."""
    global _passphrase_waiting
    _passphrase_waiting = True


def is_passphrase_waiting() -> bool:
    return _passphrase_waiting


def set_passphrase_error(message: str) -> None:
    """Called once main.py sees the connect attempt actually failed
    (StatusWorker.get_action_error_for("wifi", ssid)) — moves back out
    of "waiting" so the overlay shows the real error instead of
    silently sitting there or vanishing."""
    global _passphrase_waiting, _passphrase_error
    _passphrase_waiting = False
    _passphrase_error = message


def passphrase_error() -> str | None:
    return _passphrase_error


# ---------- R4: bluetooth pairing confirm (bluez_agent.py's RequestConfirmation/RequestAuthorization) ----------
# Same "typing/confirm -> waiting -> error-or-close" shape as the wifi
# passphrase flow above, minus the typing step (plain yes/no) — see
# that flow's own comments for the "why wait at all" reasoning
# (StatusWorker.is_pending("bluetooth", device_id) stays True for the
# WHOLE Pair()+Connect() round-trip, not just the instant confirm_yes/
# confirm_no is pressed).

_pairing_request = None  # bluez_agent.PairingRequest | None — set for the whole flow, waiting AND error included
_pairing_waiting = False
_pairing_error = None  # str | None


def is_confirming_pairing() -> bool:
    return _pairing_request is not None


def current_pairing_request():
    """The request this flow is currently for, or None — same role
    entering_passphrase_ssid() plays for the wifi side; main.py's own
    resolution check needs .device_id to know which device's
    StatusWorker state to look at."""
    return _pairing_request


def start_pairing_confirm(request) -> None:
    global _pairing_request, _pairing_waiting, _pairing_error
    _pairing_request = request
    _pairing_waiting = False
    _pairing_error = None


def cancel_pairing_confirm() -> None:
    """Clears the whole flow — called after main.py has already told
    BluezAgent the answer (or the daemon cancelled on its own), same
    role cancel_passphrase_entry() plays for the wifi side."""
    global _pairing_request, _pairing_waiting, _pairing_error
    _pairing_request = None
    _pairing_waiting = False
    _pairing_error = None


def mark_pairing_submitted() -> None:
    global _pairing_waiting
    _pairing_waiting = True


def is_pairing_waiting() -> bool:
    return _pairing_waiting


def set_pairing_error(message: str) -> None:
    global _pairing_waiting, _pairing_error
    _pairing_waiting = False
    _pairing_error = message


def pairing_error() -> str | None:
    return _pairing_error


# ---------- level-2 browsing: a real input claim over one section ----------
# WiFi/Bluetooth headers are the only level-1 (cross-module Tab-
# reachable) items — Enter on one claims mode_stack ("connectivity_
# browsing", pushed by main.py right after dispatch_action(), same
# "module sets its own state, main.py notices and pushes" idiom as
# winrestore.py's is_naming()) and browses that section's own items
# exclusively, via main.py's handle_connectivity_browsing hand-rolling
# every key itself — NOT the same mechanism as winrestore.py/media.py/
# sysmon.py's own two-level expand (that one stays orthogonal to
# mode_stack; this one is a genuine modal claim, same shape as
# resize_mode.py's editing level, chosen specifically so a dedicated
# "scan" key becomes safe to bind without colliding with ambient
# typing or global shortcuts). Grew three more wifi-only dedicated keys
# after "scan" — forget a known network (request_forget()/
# is_confirming_forget() below, a Y/N sub-state of browsing itself, not
# its own tier), connect to a hidden network by typed SSID
# (is_entering_hidden_ssid()'s own quartet below, a genuine second
# tier, "connectivity_hidden_ssid" — typed text is a different KIND of
# interaction than a plain y/n), and toggle the radio's power (handled
# entirely in main.py's handle_connectivity_browsing, no module state
# of its own needed beyond reading the "wifi_adapter" domain).
_browsing_section = None  # "wifi" | "bluetooth" | None


def is_browsing() -> bool:
    return _browsing_section is not None


def browsing_section() -> str | None:
    return _browsing_section


def start_browsing(section: str) -> None:
    global _browsing_section
    _browsing_section = section


def stop_browsing() -> None:
    global _browsing_section
    _browsing_section = None


# ---------- header action flash: instant feedback for P/S/A ----------
# A brief accent flash on just the ONE bracket group ([PWR ...]/
# [SCAN ...]/[PAIRABLE ...]) whose key was actually just pressed —
# Rafi's own ask, found live: the header's own status legend (see
# _wifi_header_status_segments/_bt_header_status_segments) shows real
# state, but nothing confirmed a keypress itself LANDED the instant you
# pressed it — StatusWorker.is_pending() alone isn't a fit here (its
# own window is a single D-Bus round trip, often too brief to actually
# see even at the app's own idle 300ms redraw cadence — see scan's own
# similar timing story, this same session). A dedicated, real minimum-
# duration flash instead: main.py calls flash_header_action() directly
# at each request_action() call site (scan/power/pairable), draw()
# checks it via _is_header_action_flashing() when building that one
# group's own segments.
_flash_until = {}  # {(section, action): monotonic deadline}
_FLASH_DURATION_SECONDS = 0.4  # long enough to survive the idle 300ms redraw cadence with room to spare


def flash_header_action(section: str, action: str) -> None:
    """action is "power"/"scan"/"pairable" — matches the StatusWorker
    pending_key each request_action() call already uses for that same
    action, kept as the same vocabulary rather than inventing a second
    one.
    """
    _flash_until[(section, action)] = time.monotonic() + _FLASH_DURATION_SECONDS


def _is_header_action_flashing(section: str, action: str) -> bool:
    deadline = _flash_until.get((section, action))
    return deadline is not None and time.monotonic() < deadline


# ---------- scan: a guaranteed reassurance blink, not a real-state readout ----------
# _scanning_dot's own blink is driven by real is_scanning() — honest,
# but found live to be functionally invisible on real hardware: NM/iwd
# both complete a rescan fast enough that is_scanning() reads False
# again before this app's own next poll ever catches a True, so
# mashing the scan key looked like it was doing nothing even though
# every press genuinely fired a RequestScan()/Scan(). Rafi's own
# explicit call, after trying a keypress-confirmation redesign
# (reverse-video "punch" flash) that read as a visual glitch instead of
# a fix: a fixed-count reassurance blink instead — guaranteed to blink
# 3 times after every scan/discover press, deliberately NOT tied to
# whether a real scan is still running. is_scan_blink_guaranteed()
# feeds into the exact same "scanning" bool _scanning_dot/the header
# segments already render off of, so it's visually indistinguishable
# from a real long-running scan — reassurance, not a lie about a
# specific technical state the user would ever act on differently.
_scan_guarantee_until = {}  # {section: monotonic deadline}
# 3 blinks at _pending_blink_style's own 2Hz rate (0.5s per on+off
# cycle) = 1.5s — also folded into frame_update.py's fast-tick
# condition (see its own comment) so this actually renders smoothly
# instead of relying on the idle 300ms cadence to happen to catch it.
SCAN_GUARANTEE_SECONDS = 1.5


def guarantee_scan_blink(section: str) -> None:
    _scan_guarantee_until[section] = time.monotonic() + SCAN_GUARANTEE_SECONDS


def is_scan_blink_guaranteed(section: str) -> bool:
    deadline = _scan_guarantee_until.get(section)
    return deadline is not None and time.monotonic() < deadline


def _item_id(section: str, item) -> str:
    # "bt", not the section's own name "bluetooth": the convention of
    # _bt_row_nav_item().
    return f"connectivity:wifi:{item.ssid}" if section == "wifi" else f"connectivity:bt:{item.id}"


def selected_browsing_item(section: str, items: list, selected_id: str | None):
    """The network or device that is selected, None for anything that
    isn't one of items: an empty section's placeholder, a network that
    has just gone out of range."""
    return next((item for item in items if _item_id(section, item) == selected_id), None)


def header_id(section: str) -> str:
    return f"connectivity:{'wifi' if section == 'wifi' else 'bt'}:header"


def browsing_selection(section: str, items: list, selected_id: str | None) -> str:
    """What is selected while browsing: selected_id for as long as it is
    in the list, then the first one there is, or the placeholder of an
    empty section. Without it the generic recovery would select something
    in another module, while this one still gets every key."""
    if selected_browsing_item(section, items, selected_id) is not None:
        return selected_id
    if items:
        return _item_id(section, items[0])
    return f"connectivity:{'wifi' if section == 'wifi' else 'bt'}:empty"


def next_browsing_selection(section: str, items: list, current_selected_id: str | None, direction: int) -> str:
    """The next/previous item's own "connectivity:<section>:<key>" id,
    wrapping at both ends (same convention same_row_neighbor(wrap=True)
    already uses for the OTHER two-level modules — a claimed list with
    nowhere else to Tab into shouldn't have a dead end at either edge).
    current_selected_id not matching anything in `items` (nothing
    selected yet, or the previously-selected item just disappeared)
    defaults to the first item, not a crash or a no-op.
    """
    current = selected_browsing_item(section, items, current_selected_id)
    if current is None:
        return _item_id(section, items[0])
    return _item_id(section, items[(items.index(current) + direction) % len(items)])


def toggle_wifi(status, ssid: str) -> None:
    """Enter toggles: connect if not connected, disconnect if it is.
    Extracted from what used to be handle_wifi's own body — individual
    wifi rows are only ever reachable while browsing (see this
    section's own docstring), so this is called directly from main.py's
    handle_connectivity_browsing rather than through dispatch_action.
    """
    networks = status.get("wifi") or []
    network = next((n for n in networks if n.ssid == ssid), None)
    if network is not None and network.connected:
        status.request_action("wifi", "disconnect", ssid)
    else:
        status.request_action("wifi", "connect", ssid)


def toggle_bluetooth(status, device_id: str) -> None:
    """Same reasoning as toggle_wifi above, for bluetooth devices."""
    devices = status.get("bluetooth") or []
    device = next((d for d in devices if d.id == device_id), None)
    if device is not None and device.connected:
        status.request_action("bluetooth", "disconnect", device_id)
    else:
        status.request_action("bluetooth", "connect", device_id)


def refused_message(refused, devices, cfg) -> str | None:
    """What to say about a device BluezAgent.take_refused() returned,
    None when it has been trusted since."""
    if refused is None:
        return None
    device_id, name = refused
    if any(device.id == device_id and device.trusted for device in devices or []):
        return None
    key = key_label(cfg.keybinds["bt_trust_toggle"])
    return f"{name} can't connect by itself, it isn't trusted: [{key}] in the Bluetooth list"


def _trust_hint(cfg, trusted: bool) -> str:
    return f"[{key_label(cfg.keybinds['bt_trust_toggle'])}] {'Untrust' if trusted else 'Trust'}"


# ---------- forget confirm: a Y/N sub-state of browsing, not its own mode_stack tier ----------
# Same shape resize_mode.py's own confirm_delete flag uses (and
# bluetooth pairing's inline y/n, above) rather than the shared
# pending_confirm dict — both existing "confirm while already inside a
# claimed mode" precedents in this codebase use a small inline flag
# checked FIRST by that mode's own key handler, not a second claim.
# main.py's handle_connectivity_browsing checks is_confirming_forget()
# before its normal key branches.

_confirming_forget_ssid = None  # str | None


def is_confirming_forget() -> bool:
    return _confirming_forget_ssid is not None


def confirming_forget_ssid() -> str | None:
    return _confirming_forget_ssid


def request_forget(ssid: str) -> None:
    global _confirming_forget_ssid
    _confirming_forget_ssid = ssid


def cancel_forget() -> None:
    global _confirming_forget_ssid
    _confirming_forget_ssid = None


# ---------- hidden network entry: a real mode_stack tier ("connectivity_hidden_ssid") ----------
# Genuinely a different KIND of interaction than forget's plain y/n —
# typed text — so unlike forget above, this DOES need its own claim,
# same shape as the R4 wifi-passphrase-entry quartet above (typing/
# apply/cancel), just user-initiated (the "n" key while browsing)
# rather than daemon-initiated.

_hidden_ssid_input = ""
_entering_hidden_ssid = False


def is_entering_hidden_ssid() -> bool:
    return _entering_hidden_ssid


def start_hidden_ssid_entry() -> None:
    global _hidden_ssid_input, _entering_hidden_ssid
    _hidden_ssid_input = ""
    _entering_hidden_ssid = True


def cancel_hidden_ssid_entry() -> None:
    global _hidden_ssid_input, _entering_hidden_ssid
    _hidden_ssid_input = ""
    _entering_hidden_ssid = False


def handle_hidden_ssid_key(key: int) -> bool:
    """Same shape as handle_passphrase_key above — Enter isn't handled
    here (the caller checks for confirm before falling back to this for
    everything else)."""
    global _hidden_ssid_input
    if key == 27:  # Escape
        return False
    if key in (curses.KEY_BACKSPACE, 127, 8):
        _hidden_ssid_input = _hidden_ssid_input[:-1]
        return True
    if 32 <= key <= 126:
        _hidden_ssid_input += chr(key)
    return True


def apply_hidden_ssid() -> str | None:
    """The typed SSID (may be empty), or None if nothing's in progress
    — same "hand the raw answer to the caller, don't decide here
    whether it's usable" shape apply_passphrase() already has. Unlike
    apply_passphrase(), the caller (main.py) treats an empty submit as
    a silent cancel rather than a real answer — there's no legitimate
    reason to fire connect_hidden("") at a backend."""
    if not _entering_hidden_ssid:
        return None
    return _hidden_ssid_input


def _pending_blink_style(theme):
    """Blinks between selected and dim twice a second — no per-frame
    state needed, since time.time() is already a shared clock every
    frame reads the same way. Only reached while the main loop is
    running its fast (50ms) tick, via StatusWorker.has_pending().
    """
    blink_on = int(time.time() * 2) % 2 == 0
    if blink_on:
        return theme.get("selected", 0), curses.A_BOLD
    return theme.get("text", 0), curses.A_DIM


@dataclass
class Question:
    """Something only the user can answer, and all the keys go to it."""
    title: str
    message: tuple  # (text, color): what is wanted, or what became of the answer
    keys: list  # of texts, "[Enter] connect"
    typed: str | None = None  # None: nothing is to be typed
    typing: bool = False  # False: it was sent off already
    code: str | None = None  # to compare with the one on the other device


def _key_hint(ctx, keybind, does) -> str:
    return f"[{key_label(ctx.config.keybinds[keybind])}] {does}"


def current_question(ctx) -> Question | None:
    theme = ctx.theme or {}
    text, urgent = theme.get("text", 0), theme.get("urgent", 0)

    def under_way(what):
        color, attr = _pending_blink_style(theme)
        return what, color | attr

    if is_entering_passphrase():
        question = Question(_entering_passphrase_ssid, ("wants a password", text), [], typed="•" * len(_passphrase_input))
        if _passphrase_waiting:
            question.message = under_way("Connecting…")
            question.keys = ["[Esc] close"]
        elif _passphrase_error:
            question.message = (f"⚠ {_passphrase_error}", urgent)
            question.keys = [_key_hint(ctx, "confirm", "try again"), "[Esc] cancel"]
        else:
            if _passphrase_asked_again:
                question.message = ("⚠ That password didn't work", urgent)
            if _passphrase_visible:
                question.typed = _passphrase_input
            question.typing = True
            question.keys = [
                _key_hint(ctx, "confirm", "connect"),
                _key_hint(ctx, "wifi_passphrase_visibility_toggle", "hide" if _passphrase_visible else "show"),
                "[Esc] cancel",
            ]
        return question

    if is_confirming_pairing():
        request = _pairing_request
        code = f"{request.passkey:06d}" if request.kind == "confirm" else None
        question = Question(f"Pair with {request.device_name}?", ("", text), [], code=code)
        if _pairing_waiting:
            question.message = under_way("Pairing…")
            question.keys = ["[Esc] close"]
        elif _pairing_error:
            # No retry: this request is over for bluez. Enter on the
            # device makes a new one.
            question.message = (f"⚠ {_pairing_error}", urgent)
            question.keys = ["Press any key to dismiss"]
        else:
            if code is not None:
                question.message = ("It has to show the same code", text)
            question.keys = [_key_hint(ctx, "confirm_yes", "pair"), _key_hint(ctx, "confirm_no", "cancel")]
        return question

    if is_confirming_forget():
        return Question(
            f"Forget {_confirming_forget_ssid}?", ("", text),
            [_key_hint(ctx, "confirm_yes", "forget"), _key_hint(ctx, "confirm_no", "cancel")],
        )

    if is_entering_hidden_ssid():
        return Question(
            "Hidden network", ("Type its name", text),
            [_key_hint(ctx, "confirm", "connect"), "[Esc] cancel"], typed=_hidden_ssid_input, typing=True,
        )
    return None


def question_item(ctx) -> NavItem | None:
    """The question as something the preview can show, None without one."""
    question = current_question(ctx)
    return NavItem(id="connectivity:question", rect=(0, 0, 0, 0), preview_data=question) if question is not None else None


MAX_QUESTION_WIDTH = 60
MAX_FIELD_WIDTH = 44
# Three rows high, so that a code can be compared at a glance.
_BIG_DIGITS = {
    "0": ("█▀█", "█ █", "▀▀▀"), "1": ("▀█ ", " █ ", "▀▀▀"), "2": ("▀▀█", "█▀▀", "▀▀▀"), "3": ("▀▀█", " ▀█", "▀▀▀"),
    "4": ("█ █", "▀▀█", "  ▀"), "5": ("█▀▀", "▀▀█", "▀▀▀"), "6": ("█▀▀", "█▀█", "▀▀▀"), "7": ("▀▀█", "  █", "  ▀"),
    "8": ("█▀█", "█▀█", "▀▀▀"), "9": ("█▀█", "▀▀█", "▀▀▀"),
}


def _side_by_side(texts, width) -> list:
    """texts in as few rows as they fit into."""
    rows = []
    for text in texts:
        if rows and display_width(rows[-1]) + 3 + display_width(text) <= width:
            rows[-1] += "   " + text
        else:
            rows.append(text)
    return rows


def _question_rows(question, width, theme, roomy) -> list:
    """[(text, color)], each of them to be centered."""
    text, accent = theme.get("text", 0), theme.get("accent", 0) | curses.A_BOLD
    gap = [("", text)] if roomy else []
    rows = [(question.title, accent)]
    message, color = question.message
    rows += [(line, color) for line in wrap_text(message, width)] if message else []
    if question.code is not None:
        spaced = " ".join(question.code)
        if roomy and len(spaced) * 3 <= width:
            rows += gap + [("  ".join(_BIG_DIGITS[digit][row] for digit in question.code), accent) for row in range(3)]
        else:
            rows.append((spaced, accent))
    if question.typed is not None:
        field_w = max(min(width, MAX_FIELD_WIDTH) - 4, 1)
        typed = question.typed + ("▌" if question.typing else "")
        shown = typed[-field_w:].ljust(field_w)  # the end of it, that's where the next letter goes
        color = text if question.typing else text | curses.A_DIM
        if roomy:
            rows += gap + [("┌" + "─" * (field_w + 2) + "┐", color), (f"│ {shown} │", color), ("└" + "─" * (field_w + 2) + "┘", color)]
        else:
            rows.append((shown.strip(), color))
    return rows + gap + [(line, text) for line in _side_by_side(question.keys, width)]


def draw_question(stdscr, box, question, theme) -> None:
    x, y, w, h = box
    width, height = min(w - 4, MAX_QUESTION_WIDTH), h - 2
    if width < 1 or height < 1:
        return
    rows = _question_rows(question, width, theme, roomy=True)
    if len(rows) > height:
        rows = _question_rows(question, width, theme, roomy=False)
    top = y + 1 + max((height - len(rows)) // 2, 0)
    for i, (text, color) in enumerate(rows[:height]):
        shown = _shorten(text, w - 4)
        draw_width_safe(stdscr, top + i, centered_x(x, w, shown), shown, color)


def _connection_dot(theme, connected):
    """A dedicated connected/disconnected indicator, separate from
    selection highlighting — '>' was overloaded (also used to mean
    "selected" elsewhere, e.g. the launcher's chip strip), so
    connection state gets its own glyph and color instead of sharing
    the row's selection color.
    """
    if connected:
        return "\u25cf", theme.get("accent", 0)  # ●, filled
    return "\u25cb", theme.get("text", 0) | curses.A_DIM  # ○, dim outline


def _status_dot(theme, value):
    """Same shape as _connection_dot above, generalized to any boolean
    adapter-level state (Powered/Scanning/Pairable) rather than just
    connected/disconnected. `None` (adapter not polled yet) renders as
    the same dim outline dot a real `False` would — same "unknown reads
    as off, never wrongly claimed on" tolerance _yes_no() already uses
    for exactly this reason elsewhere in this module.
    """
    if value:
        return "\u25cf", theme.get("accent", 0) | curses.A_BOLD  # ●, filled
    return "\u25cb", theme.get("text", 0) | curses.A_DIM  # ○, dim outline


def _scanning_dot(theme, scanning):
    """Same shape as _status_dot above, but the filled state BLINKS
    while a scan/discovery is actually in progress this exact frame,
    via the same _pending_blink_style() every other live-action
    indicator in this module already uses — replaces the old separate
    right-aligned "Scanning…"/"Discovering…" text entirely
    (found live this same session: keeping both was redundant, and the
    two segments now sit right next to the label with no spare room
    for a second, separately-positioned indicator anyway).
    """
    if not scanning:
        return "\u25cb", theme.get("text", 0) | curses.A_DIM  # ○, dim outline
    color, attr = _pending_blink_style(theme)
    return "\u25cf", color | attr  # ●, blinking


def _header_status_dim(theme, segments):
    """Overrides every segment's own color to one flat, dim text
    color — keeps each segment's TEXT (including which dot glyph,
    ●/○) exactly as computed, only recolors it. Applied whenever the
    header row itself isn't the current selection (level-1 navigation
    — Rafi's own call: the whole legend should read as quiet/inert
    background info until you've actually navigated onto this row,
    same "dim until relevant" instinct winrestore.py's own LOAD/SAVE/
    DEL/NAME and media.py's own transport glyphs already apply, just
    keyed off row selection here rather than an expanded/collapsed
    state).
    """
    dim = theme.get("text", 0) | curses.A_DIM
    return [(text, dim) for text, _color in segments]


def _flash_group(theme, segments, flashing):
    """Overrides one bracket group's own segments to flat accent
    (bold) while `flashing` — same "keep the text, override the
    color" shape as _header_status_dim above, just applied per-group
    instead of to the whole row. See flash_header_action()'s own
    docstring for why this exists (a real, minimum-duration keypress
    confirmation, not a repurposed StatusWorker.is_pending() flicker).
    """
    if not flashing:
        return segments
    flash_color = theme.get("accent", 0) | curses.A_BOLD
    return [(text, flash_color) for text, _color in segments]


def _wifi_header_status_segments(theme, powered, scanning, is_controllable, power_flashing=False, scan_flashing=False):
    """(text, color) segments for the WiFi header row's own compact
    "[P]WR ● [S]CAN ○" status legend — real Powered/Scanning state,
    plus a built-in key legend: the accent-colored letter in each word
    IS the actual keybind for that action (wifi_power_toggle resolves
    to "p", scan to "s" — see defaults/config.toml's own comments), so
    this one row does the job _header_enter_hint_footer's separate
    preview-only strip used to do alone, but lives in the module's own
    box regardless of whether preview exists in the current layout at
    all — the first real instance of CLAUDE/NOTES/design-decisions.md
    #module-self-sufficiency-vs-preview's own still-mostly-unbuilt
    mechanism #2 (a module branching what it draws in its OWN box).
    Drawn as a sequence of separately-colored segments (curses can't
    color part of one addstr() call) — draw()'s own caller walks this
    list left to right, advancing x by each segment's own display_width.

    is_controllable=False flattens the whole thing to one dim color
    via _header_status_dim — see that function's own docstring. True
    only once you've actually entered level-2 browsing for THIS
    section (see draw()'s own comment) — not merely having the
    collapsed header row selected/hovered at level 1, where P/S/A
    can't actually be pressed yet.

    power_flashing/scan_flashing each briefly flash JUST that one
    bracket group accent — built as its own small segment list first
    (_flash_group applied before the groups are ever concatenated),
    so pressing P never flashes SCAN too. Built PER GROUP, not as one
    combined "flash everything" flag, deliberately mirroring
    _header_status_dim's own "override color, keep text" shape one
    level more granular.
    """
    text_color = theme.get("text", 0)
    accent = theme.get("accent", 0) | curses.A_BOLD
    pwr_group = _flash_group(theme, [
        ("[", text_color),
        ("P", accent),
        ("WR ", text_color),
        _status_dot(theme, powered),
        ("]", text_color),
    ], power_flashing)
    scan_group = _flash_group(theme, [
        ("[", text_color),
        ("S", accent),
        ("CAN ", text_color),
        _scanning_dot(theme, scanning),
        ("]", text_color),
    ], scan_flashing)
    segments = [("  ", text_color), *pwr_group, (" ", text_color), *scan_group]
    return segments if is_controllable else _header_status_dim(theme, segments)


def _bt_header_status_segments(
    theme, powered, scanning, pairable, is_controllable,
    power_flashing=False, scan_flashing=False, pairable_flashing=False,
):
    """Same reasoning as _wifi_header_status_segments above, plus a
    third "P[A]IRABLE" segment/flash for bt_pairable_toggle's own key.
    The accent letter sits at "PAIRABLE"'s own SECOND character
    (matching where the "a" keybind actually falls, not the word's
    first letter the way PWR/SCAN's own accent letters do) — Rafi's
    own explicit call, not a mistake: "obarvi... A v PAIRABLE na
    accent".
    """
    text_color = theme.get("text", 0)
    accent = theme.get("accent", 0) | curses.A_BOLD
    pwr_group = _flash_group(theme, [
        ("[", text_color),
        ("P", accent),
        ("WR ", text_color),
        _status_dot(theme, powered),
        ("]", text_color),
    ], power_flashing)
    scan_group = _flash_group(theme, [
        ("[", text_color),
        ("S", accent),
        ("CAN ", text_color),
        _scanning_dot(theme, scanning),
        ("]", text_color),
    ], scan_flashing)
    pairable_group = _flash_group(theme, [
        ("[", text_color),
        ("P", text_color),
        ("A", accent),
        ("IRABLE ", text_color),
        _status_dot(theme, pairable),
        ("]", text_color),
    ], pairable_flashing)
    segments = [("  ", text_color), *pwr_group, (" ", text_color), *scan_group, (" ", text_color), *pairable_group]
    return segments if is_controllable else _header_status_dim(theme, segments)


def _draw_segments(stdscr, row, x, segments, max_w):
    """Draws a sequence of (text, color) segments left to right,
    starting at (row, x), advancing x by each segment's own
    display_width — curses can't color part of a single addstr() call,
    so any inline multi-color text in this module (the header row's
    own "[P]WR ● [S]CAN ○" legend) goes through this instead of one
    big string. Stops once max_w is exhausted rather than overflowing
    past it — each segment is wc_truncate'd to whatever room is left,
    so a too-narrow box clips cleanly mid-segment instead of just
    stopping abruptly between segments, same "degrade, don't corrupt"
    tolerance every other primitive here has for a too-small box.
    """
    cx = x
    remaining = max_w
    for text, color in segments:
        if remaining <= 0:
            break
        clipped = wc_truncate(text, remaining)
        if not clipped:
            continue
        try:
            stdscr.addstr(row, cx, clipped, color)
        except curses.error:
            pass
        advance = display_width(clipped)
        cx += advance
        remaining -= advance


def _preview_available(cfg) -> bool:
    """Whether the "preview" box exists anywhere in the CURRENT
    layout — the check CLAUDE/NOTES/design-decisions.md
    #module-self-sufficiency-vs-preview's own "mechanism #2" names but
    never actually built until now: "a module can check any(b.name ==
    'preview' for b in ctx.config.layout.boxes) and branch how much it
    draws in its OWN box accordingly." First real consumer is
    _forget_hidden_hint_segments' own border-line fallback below —
    Rafi's own call: that hint only needs to live in-module when
    there's nowhere ELSE (preview's own preview_footer) it could show
    instead.
    """
    return any(b.name == "preview" for b in cfg.layout.boxes)


def _forget_hidden_hint_segments(theme, cfg):
    """(text, color) segments for "[F]orget   [H]idden connect" — the
    Connectivity box's own bottom-border-line fallback for wifi_forget/
    wifi_connect_hidden's own discoverability, shown only when
    _preview_available() is False (see draw()'s own comment for the
    full "why only then" reasoning) and only while actually browsing
    WiFi (same "don't hint at something not currently actionable"
    instinct the header's own PWR/SCAN/PAIRABLE legend already applies
    via is_controllable).

    The bracket wraps ONLY the mnemonic letter itself ("[F]orget", not
    "[Forget]") — a different convention from the header's own
    "[PWR ...]" (which brackets the whole group) deliberately matching
    Rafi's own literal ask instead: a classic "underlined hotkey
    letter in a word" menu convention. Hardcodes "F"/"H" rather than
    reading them back out of cfg.keybinds — same known tradeoff the
    header's own P/S/A legend already accepts (see wifi_power_toggle's
    own comment in defaults/config.toml): correct for the packaged
    defaults ("f"/"h"), and would read wrong if a user ever rebinds
    wifi_forget/wifi_connect_hidden away from them, exactly like
    rebinding wifi_power_toggle away from "p" already would for [P]WR.
    """
    urgent = theme.get("urgent", 0)
    bold_urgent = urgent | curses.A_BOLD
    return [
        ("[", urgent), ("F", bold_urgent), ("]orget", urgent),
        ("   ", urgent),
        ("[", urgent), ("H", bold_urgent), ("]idden connect", urgent),
    ]


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme = ctx.theme or {}

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)
    draw_box_outline(stdscr, y, x, h, w, outer_color, title="Connectivity")

    # In the preview there is room for it, see frame_update.py. This box
    # then shows what it always does.
    question = current_question(ctx)
    if question is not None and ctx.question_box != "preview":
        draw_question(stdscr, box, question, theme)
        return

    # Fallback discoverability for wifi_forget/wifi_connect_hidden and
    # bt_trust_toggle, cut right into the box's own bottom border — only
    # when preview isn't in the layout at all (its own preview_footer
    # already covers this otherwise, see _browsing_hint_footer) and only
    # while actually browsing the section that has these keys. See
    # _forget_hidden_hint_segments' own docstring for the full design;
    # _preview_available() is CLAUDE/NOTES/design-decisions.md
    # #module-self-sufficiency-vs-preview's own "mechanism #2", its
    # first real consumer.
    if not _preview_available(ctx.config) and is_browsing():
        if browsing_section() == "wifi":
            hint_segments = _forget_hidden_hint_segments(theme, ctx.config)
        else:
            device = selected_browsing_item("bluetooth", ctx.bluetooth_devices or [], ctx.selected_id)
            hint_segments = (
                [(_trust_hint(ctx.config, device.trusted), theme.get("urgent", 0))]
                if device is not None and device.paired else []
            )
        hint_w = sum(display_width(text) for text, _color in hint_segments)
        hint_x = x + max((w - hint_w) // 2, 1)
        _draw_segments(stdscr, y + h - 1, hint_x, hint_segments, max(w - 2, 0))

    inner_w = max(w - 4, 0)

    for i, (kind, payload) in enumerate(_build_rows(ctx, h)):
        row = y + 1 + i
        if row >= y + h - 1:
            break

        if kind in ("wifi_header", "bt_header"):
            header_text = payload
            is_wifi = kind == "wifi_header"
            if not is_wifi:
                header_text = header_text.replace("Bluetooth", "BT")
            item_id = "connectivity:wifi:header" if is_wifi else "connectivity:bt:header"
            is_selected = item_id == ctx.selected_id
            # Selection shows on the header TEXT's own color (same
            # convention every other row in this module already uses)
            # — Enter here enters browsing (see this module's own
            # "level-2 browsing" section docstring). Real Powered/
            # Scanning/(Bluetooth's own Pairable) state is drawn as a
            # compact "[P]WR ● [S]CAN ○[...]" legend right after the
            # label — see _wifi_header_status_segments' own docstring
            # for the full "why" (both a live status readout AND a
            # built-in key legend in one, right in this module's own
            # box regardless of whether preview exists in the layout
            # at all). Replaces the old separate right-aligned
            # "Scanning…"/"Discovering…" blink text entirely — the
            # SCAN segment's own dot now blinks instead (_scanning_dot).
            header_color = theme.get("selected", 0) if is_selected else theme.get("accent", 0)
            # The legend only lights up once you've actually ENTERED
            # level-2 browsing for THIS section — merely having the
            # collapsed header row selected/hovered at level 1 keeps it
            # dim. Rafi's own call: P/S/A only do anything once
            # main.py's handle_connectivity_browsing is actually
            # dispatching keys (a real mode_stack claim), so dim-until-
            # then honestly signals "not controllable yet", not just
            # "not currently looked at".
            section = "wifi" if is_wifi else "bluetooth"
            is_controllable = is_browsing() and browsing_section() == section
            scanning_domain = "wifi_scanning" if is_wifi else "bluetooth_discovering"
            scanning = ctx.status is not None and bool(ctx.status.get(scanning_domain))
            # Real is_scanning() OR the guaranteed reassurance window —
            # see is_scan_blink_guaranteed()'s own docstring for why.
            scanning = scanning or is_scan_blink_guaranteed(section)
            if is_wifi:
                adapter = ctx.status.get("wifi_adapter") if ctx.status is not None else None
                status_segments = _wifi_header_status_segments(
                    theme, adapter.powered if adapter else None, scanning, is_controllable,
                    power_flashing=_is_header_action_flashing(section, "power"),
                    scan_flashing=_is_header_action_flashing(section, "scan"),
                )
            else:
                adapter = ctx.status.get("bluetooth_adapter") if ctx.status is not None else None
                status_segments = _bt_header_status_segments(
                    theme, adapter.powered if adapter else None, scanning,
                    adapter.pairable if adapter else None, is_controllable,
                    power_flashing=_is_header_action_flashing(section, "power"),
                    scan_flashing=_is_header_action_flashing(section, "scan"),
                    pairable_flashing=_is_header_action_flashing(section, "pairable"),
                )
            # Right-aligned to the box's own right edge (same "block's
            # own last character sits one cell in from the border"
            # convention render_utils.action_positions() uses),
            # not left-anchored right after the label — Rafi's own ask:
            # a consistent right edge regardless of how long "WiFi
            # [19]"/"BT [3]" happens to be. The label's own available
            # width shrinks to make room rather than risking overlap;
            # status_segments' own leading "  " (see _wifi_header_
            # status_segments' own construction) already supplies the
            # visual gap between the two, no separate margin needed here.
            status_w = sum(display_width(text) for text, _color in status_segments)
            # Clamped to the content area: hints wider than the whole
            # box get cut at its right border instead of starting left
            # of it, inside the neighbor box.
            status_x = max(x + w - 1 - status_w, x + 2)
            clipped_label = wc_truncate(header_text, max(status_x - (x + 2), 0))
            try:
                stdscr.addstr(row, x + 2, clipped_label, header_color | curses.A_BOLD)
            except curses.error:
                pass
            _draw_segments(stdscr, row, status_x, status_segments, max(x + w - 1 - status_x, 0))

        elif kind == "error":
            # No-silent-failure (VISION.md, R3): distinct from "empty"
            # both visually (urgent, same role power_menu's confirm=true
            # actions and winrestore.py's DEL use) and in meaning — the
            # backend couldn't be reached at all, not "genuinely
            # nothing there".
            try:
                stdscr.addstr(row, x + 2, wc_truncate(f"⚠ {payload}", max(inner_w, 0)), theme.get("urgent", 0))
            except curses.error:
                pass

        elif kind == "empty_slot":
            # An unfilled slot within a fixed-visible_slots section
            # (see windowed_list.section_rows) — same dim styling
            # media.py's own "empty_slot" handling uses.
            try:
                stdscr.addstr(row, x + 2, wc_truncate(payload, max(inner_w, 0)), theme.get("text", 0) | curses.A_DIM)
            except curses.error:
                pass

        elif kind == "wifi_item":
            network = payload
            is_selected = f"connectivity:wifi:{network.ssid}" == ctx.selected_id
            # Level 1 (not browsing this section): these rows aren't
            # Tab-reachable — Enter the header first (see this module's
            # own "level-2 browsing" section). Drawn visibly dimmer so
            # that's obvious at a glance, not just discoverable by
            # trying to Tab onto one and nothing happening.
            browsable = _browsing_section == "wifi"
            # In a tiny box the name is worth more than the signal.
            bars = _signal_bars(network.signal) if inner_w >= 3 + SIGNAL_SEGMENTS + 4 else ""
            # "[new] " prefix, not a " (new)" suffix — see
            # CLAUDE/NOTES/design-decisions.md#connectivity-module-design.
            display_name = ("[new] " if not network.known else "") + network.ssid
            name_width = max(inner_w - 3 - len(bars), 0)
            # network.ssid is real, uncontrolled external data — people
            # genuinely do put emoji in WiFi network names. A plain
            # str.ljust() pads by CHARACTER count, not display width, so
            # a wide/VS16 SSID would under-pad and throw off the signal
            # bars' position below (drawn past name_part's own real
            # rendered width, not its len()) — truncate width-aware,
            # then pad the remainder manually instead.
            truncated_name = wc_truncate(display_name, name_width)
            name = truncated_name + " " * max(name_width - display_width(truncated_name), 0)

            pending = ctx.status is not None and ctx.status.is_pending("wifi", network.ssid)
            if pending:
                text_color, attr = _pending_blink_style(theme)
                dot, dot_color = ("\u25cf" if network.connected else "\u25cb"), (text_color | attr)
            else:
                dot, dot_color = _connection_dot(theme, network.connected)
                if network.connected:
                    text_color = theme.get("selected", 0) if is_selected else theme.get("text", 0)
                    attr = curses.A_BOLD
                else:
                    text_color = theme.get("text", 0)
                    attr = curses.A_BOLD if is_selected else curses.A_DIM
                if not browsable:
                    # Drop any BOLD and force DIM so the whole row
                    # reads as inert rather than a normal selectable
                    # item; connected/disconnected state (the ●/○ dot)
                    # stays legible at a glance either way — only its
                    # own color dims, not its shape.
                    attr = (attr & ~curses.A_BOLD) | curses.A_DIM
                    dot_color |= curses.A_DIM

            # The signal bars get their OWN color, independent of the
            # name's selection/dim styling above — see
            # CLAUDE/NOTES/design-decisions.md#connectivity-module-design.
            name_part = f" {name} "
            bars_color = theme.get("accent", 0) if network.connected else theme.get("text", 0)
            if not browsable:
                bars_color |= curses.A_DIM
            try:
                stdscr.addstr(row, x + 2, dot, dot_color)
                stdscr.addstr(row, x + 3, name_part, text_color | attr)
                stdscr.addstr(row, x + 3 + display_width(name_part), bars, bars_color)
            except curses.error:
                pass

        elif kind == "bt_item":
            device = payload
            is_selected = f"connectivity:bt:{device.id}" == ctx.selected_id
            # See wifi_item's own comment above — same reasoning.
            browsable = _browsing_section == "bluetooth"
            battery = f" {device.battery}%" if device.battery is not None else ""
            # "[new] " prefix — same reasoning as wifi_item's own
            # display_name above.
            display_name = ("[new] " if not device.paired else "") + device.name

            pending = ctx.status is not None and ctx.status.is_pending("bluetooth", device.id)
            if pending:
                text_color, attr = _pending_blink_style(theme)
                dot, dot_color = ("\u25cf" if device.connected else "\u25cb"), (text_color | attr)
            else:
                dot, dot_color = _connection_dot(theme, device.connected)
                if device.connected:
                    text_color = theme.get("selected", 0) if is_selected else theme.get("text", 0)
                    attr = curses.A_BOLD
                else:
                    text_color = theme.get("text", 0)
                    attr = curses.A_BOLD if is_selected else curses.A_DIM
                if not browsable:
                    attr = (attr & ~curses.A_BOLD) | curses.A_DIM
                    dot_color |= curses.A_DIM

            # device.name is real, uncontrolled external data too (a
            # real Bluetooth device's advertised name) — same risk as
            # network.ssid above.
            rest = wc_truncate(f" {display_name}{battery}", max(inner_w - 1, 0))
            try:
                stdscr.addstr(row, x + 2, dot, dot_color)
                stdscr.addstr(row, x + 3, rest, text_color | attr)
            except curses.error:
                pass


# ---------- hover-preview info (preview.py's NavItem.preview_text mechanism) ----------
# Same mechanism sysmon.py's diagnostics breakdown uses (see its own
# _diagnostics_preview_text) — a selected NavItem's preview_text
# replaces preview.py's normal window-preview content while that item
# is selected. The row itself only has room for what's needed to scan
# the list at a glance (signal bars, connected dot, [new] marker); this
# is everything else the backends fetch for free (see model.py's own
# field-by-field comments for which of these cost an extra D-Bus round
# trip and which don't).

_WIFI_SECURITY_LABELS = {
    "open": "Open (no security)",
    "psk": "WPA/WPA2-Personal",
    "8021x": "Enterprise (802.1x)",
    # "wep"/"sae"/"owe" — concepts iwd's own Network.Type has no
    # equivalent of, only reachable via the NetworkManager backend's
    # own classify_security() (see networkmanager.py's own docstring).
    "wep": "WEP",
    "sae": "WPA3-Personal (SAE)",
    "owe": "Enhanced Open (OWE)",
}


def _security_label(security):
    if security is None:
        return "unknown"
    # Falls back to the raw backend string for any Type/security value
    # not in the small known set above, rather than guessing at a
    # label that might be wrong — same "degrade honestly, don't
    # overclaim" instinct as everywhere else in this codebase.
    return _WIFI_SECURITY_LABELS.get(security, security)


def _format_timestamp(iso_string):
    """iwd's KnownNetwork.LastConnectedTime, an ISO8601 UTC string, to
    a plain local-time "YYYY-MM-DD HH:MM" — the raw "2026-08-10T05:35:00Z"
    form is technically correct but not something you read at a glance
    in a hover preview. Falls back to the raw string on anything that
    doesn't parse instead of raising — a display nicety must never be
    able to crash the render loop over a format iwd's own docs didn't
    quite prepare for.
    """
    try:
        return datetime.fromisoformat(iso_string.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso_string


def _format_relative_ago(iso_string):
    """iso_string (UTC) -> "Ns ago"/"Nm ago"/"Nh ago"/"Nd ago" — unlike
    _format_timestamp's absolute date+time (right for "Last connected",
    which can be days or months old), AdapterInfo.last_scan is almost
    always seconds-to-minutes old, so "how long ago" is the actually
    useful reading, not a calendar date. Recomputed fresh every render
    (draw() reruns every frame regardless of redraw cadence — see
    frame_update.py's own comment) so it live-updates with no polling
    of its own needed. Negative deltas (clock skew, or reading a
    timestamp from the same instant it was produced) clamp to 0 rather
    than printing "-1s ago". Same raw-string fallback on anything that
    doesn't parse as _format_timestamp already has — a display nicety
    must never crash the render loop.
    """
    try:
        then = datetime.fromisoformat(iso_string.replace("Z", "+00:00"))
        seconds = max(0, int((datetime.now(timezone.utc) - then).total_seconds()))
    except ValueError:
        return iso_string
    if seconds < 60:
        return f"{seconds}s ago"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h ago"
    days = hours // 24
    return f"{days}d ago"


def _yes_no(value):
    return "yes" if value else "no"


def _action_progress_line(status, domain_name, key, connected, theme):
    """One extra preview line reflecting a live connect/disconnect
    attempt for THIS specific item — "Connecting…"/"Disconnecting…"
    while in flight, or the real failure message once it's done, via
    get_action_error_for() rather than get_action_error() (see
    status_worker.py's own docstring for why: many networks/devices
    share one "wifi"/"bluetooth" domain, so a plain per-domain error
    would let an old network's stale error bleed onto whatever's
    selected now). None when there's nothing currently worth reporting.
    """
    if status is None:
        return None
    if status.is_pending(domain_name, key):
        return ("Disconnecting…" if connected else "Connecting…", theme.get("selected", 0))
    action_error = status.get_action_error_for(domain_name, key)
    if action_error:
        return (f"⚠ {action_error}", theme.get("urgent", 0))
    return None


def _power_progress_line(status, adapter_info, theme, domain_name="wifi"):
    """Same role as _action_progress_line above, for a radio power
    toggle specifically — "Powering on…"/"Powering off…" while in
    flight, or the real failure message once it's done. Uses its own
    fixed pending_key ("power", set explicitly by main.py's
    handle_connectivity_browsing — see its own request_action() calls)
    rather than the request's own target bool, so this only ever has
    to check ONE key regardless of which direction was requested,
    instead of checking both is_pending(domain_name, True) and
    is_pending(domain_name, False). Direction is inferred from
    adapter_info's own last-known `powered` (the toggle always
    requests the opposite of what it saw) — genuinely just a best
    guess while the real answer is still in flight, same as every
    other "Connecting…"/"Disconnecting…" progress line already is.
    `domain_name` defaults to "wifi" (this function's original, only
    consumer); generalized 2026-08-16 to also serve "bluetooth" once
    its own adapter power toggle landed — both domains' StatusWorker
    actions use the identical "power" pending_key, so the same function
    body works unchanged for either, just scoped by which domain it's
    told to check.
    """
    if status is None:
        return None
    if status.is_pending(domain_name, "power"):
        text_color, attr = _pending_blink_style(theme)
        target_on = adapter_info is None or not adapter_info.powered
        return ("Powering on…" if target_on else "Powering off…", text_color | attr)
    action_error = status.get_action_error_for(domain_name, "power")
    if action_error:
        return (f"⚠ {action_error}", theme.get("urgent", 0))
    return None


def _header_enter_hint_footer(theme, cfg, section_label):
    """The red "how do I get in" footer for a header's own preview —
    the level-1 counterpart to _browsing_hint_footer's level-2 "what
    can I do in here" one. A separate boxed-off preview_footer (see
    NavItem.preview_footer's own docstring), not just another line of
    preview_text, so it visually stands apart from the plain network/
    device list above it — a raw discoverability nudge, not a status
    readout. Enter here isn't obvious from the row itself anymore since
    it stopped triggering a scan directly (see this module's own
    "level-2 browsing" section) — this is what replaces that lost
    affordance.
    """
    return [(f"[{key_label(cfg.keybinds['confirm'])}] Browse {section_label}", theme.get("urgent", 0))]


def _adapter_info_table(adapter, scanning):
    """What is known about the wifi adapter, as (label, value), None
    without one. model, vendor and supported_modes are None with
    NetworkManager. scanning comes from its own domain, polled more
    often than the adapter."""
    if adapter is None:
        return None
    columns = []
    if adapter.name:
        columns.append(("Name", adapter.name))
    if adapter.mode:
        columns.append(("Mode", adapter.mode))
    if adapter.powered is not None:
        columns.append(("Powered", _yes_no(adapter.powered)))
    if adapter.state:
        columns.append(("State", adapter.state))
    columns.append(("Scanning", _yes_no(scanning)))
    if adapter.last_scan:
        columns.append(("Last scan", _format_relative_ago(adapter.last_scan)))
    if adapter.address:
        columns.append(("Address", adapter.address))
    if adapter.model:
        columns.append(("Model", adapter.model))
    if adapter.vendor:
        columns.append(("Vendor", adapter.vendor))
    if adapter.supported_modes:
        columns.append(("Modes", ", ".join(adapter.supported_modes)))
    return columns


def _connection_rows(diagnostics) -> list:
    """What was negotiated for the current connection, as (label, value).
    Only what the backend knows. "Live security" can differ from the
    network's own "Security", see ConnectionDiagnostics."""
    rows = []
    if diagnostics.frequency is not None:
        channel = f", channel {diagnostics.channel}" if diagnostics.channel is not None else ""
        rows.append(("Frequency", f"{diagnostics.frequency / 1000:.2f} GHz{channel}"))
    elif diagnostics.channel is not None:
        rows.append(("Channel", str(diagnostics.channel)))
    if diagnostics.rssi is not None:
        rows.append(("RSSI", f"{diagnostics.rssi} dBm"))
    if diagnostics.security is not None:
        rows.append(("Live security", _security_label(diagnostics.security)))
    if diagnostics.cipher is not None:
        rows.append(("Cipher", diagnostics.cipher))
    rates = [f"{arrow} {rate:.1f}" for arrow, rate in (("↑", diagnostics.tx_bitrate), ("↓", diagnostics.rx_bitrate)) if rate is not None]
    if rates:
        rows.append(("Rate", f"{'  '.join(rates)} Mb/s"))
    if diagnostics.ip_address is not None:
        rows.append(("IP address", diagnostics.ip_address))
    return rows


def _bt_adapter_info_table(adapter, discovering):
    """Same as _adapter_info_table(), for Bluetooth. Discoverable isn't
    here because there is no key for it, see BluetoothAdapterInfo."""
    if adapter is None:
        return None
    columns = []
    if adapter.name:
        columns.append(("Name", adapter.name))
    if adapter.powered is not None:
        columns.append(("Powered", _yes_no(adapter.powered)))
    if adapter.pairable is not None:
        columns.append(("Pairable", _yes_no(adapter.pairable)))
    columns.append(("Discovering", _yes_no(discovering)))
    if adapter.address:
        columns.append(("Address", adapter.address))
    return columns


@dataclass
class SectionPreview:
    """A section in the preview: all its items on the left, details on
    the right. The header, every row and the placeholder of an empty
    section show the same one, so entering a section moves nothing."""
    title: str
    items: list  # of (dot and name, status, color)
    selected: int | None  # which item has the bar, None while the section isn't entered
    message: tuple | None  # (text, color) in place of the items when there are none
    notes: list  # of (text, color): what is under way or has failed
    groups: list  # of (heading, [(label, value, color)]), the most important first


# The preview is split once both parts get at least this much.
MIN_LIST_WIDTH = 30
MAX_LIST_WIDTH = 48
MIN_DETAIL_WIDTH = 36
# Always the same, so that the values stay in place from one item to the next.
LABEL_WIDTH = 14


def _shorten(text, width) -> str:
    if width < 1:
        return ""
    return text if display_width(text) <= width else wc_truncate(text, width - 1) + "…"


def _draw_items(stdscr, box, preview, theme) -> None:
    """The list, scrolled so that the selected item is in it."""
    x, y, w, h = box
    dim = theme.get("text", 0) | curses.A_DIM
    draw_width_safe(stdscr, y, x, _shorten(preview.title, w), theme.get("accent", 0))
    if not preview.items:
        text, color = preview.message
        for i, line in enumerate(wrap_text(text, max(w, 1))[:max(h - 2, 0)]):
            draw_width_safe(stdscr, y + 2 + i, x, wc_truncate(line, w), color)
        return
    count, rows = len(preview.items), h - 2
    if count > rows > 1:
        rows -= 1  # for "↓ N more"
    if rows < 1:
        return
    step = 2 if 2 * count - 1 <= rows else 1
    first = min(max((preview.selected or 0) - rows // 2, 0), max(count - rows, 0))
    status_w = min(max(display_width(status) for _name, status, _color in preview.items), w // 2)
    for i, (name, status, color) in enumerate(preview.items[first:first + rows]):
        row = y + 2 + i * step
        name_w = max(w - status_w - 1, 0) if status_w else w
        text = wc_ljust(_shorten(name, name_w), name_w)
        if status_w:
            status = _shorten(status, status_w)
            text += " " * (status_w - display_width(status) + 1) + status
        if first + i == preview.selected:
            color = theme.get("selected", 0) | curses.A_REVERSE | curses.A_BOLD
            text = f" {text} "
            draw_width_safe(stdscr, row, x - 1, text, color)
        else:
            draw_width_safe(stdscr, row, x, text, color)
    if first > 0:
        draw_width_safe(stdscr, y + 1, x, f"↑ {first} more", dim)
    if count - first - rows > 0 and rows + 2 < h:
        draw_width_safe(stdscr, y + h - 1, x, f"↓ {count - first - rows} more", dim)


def _detail_lines(preview, width, theme) -> list:
    """The details as rows of [(text, color)]. The notes come right
    below the first heading, where a small box still has room for them."""
    dim, accent = theme.get("text", 0) | curses.A_DIM, theme.get("accent", 0)
    label_w = LABEL_WIDTH
    notes = [[(line, color)] for text, color in preview.notes for line in wrap_text(text, max(width, 1))]
    lines = []
    for i, (heading, rows) in enumerate(preview.groups):
        if i:
            lines.append([])
        lines.append([(_shorten(heading, width), accent)])
        if i == 0:
            lines += notes or [[]]  # an empty row, so that a note moves nothing
        for label, value, color in rows:
            lines.append([(wc_ljust(label, label_w) + "  ", dim), (_shorten(value, max(width - label_w - 2, 0)), color)])
    return lines or notes


def draw_preview(stdscr, box, preview: SectionPreview | Question, theme) -> int:
    """List left, details right. In a box too narrow for both, the list
    comes first and the start of the details below it."""
    x, y, w, h = box
    if isinstance(preview, Question):
        draw_question(stdscr, box, preview, theme)
        return h
    inner_x, inner_y, inner_w, inner_h = x + 3, y + 1, w - 6, h - 1
    if inner_w < 8 or inner_h < 3:
        return h
    list_w = min(max(inner_w * 2 // 5, MIN_LIST_WIDTH), MAX_LIST_WIDTH)
    detail_x = inner_x + list_w + 5
    detail_w = inner_x + inner_w - detail_x
    if detail_w >= MIN_DETAIL_WIDTH:
        _draw_items(stdscr, (inner_x, inner_y, list_w, inner_h), preview, theme)
        for row in range(inner_y, inner_y + inner_h):
            draw_width_safe(stdscr, row, inner_x + list_w + 2, "│", theme.get("border", 0) | curses.A_DIM)
        detail_y, detail_h = inner_y, inner_h
    else:
        detail_x, detail_w = inner_x, inner_w
        detail_h = min(inner_h // 3, 6) if inner_h >= 9 else min(len(preview.notes), inner_h - 3)
        detail_y = inner_y + inner_h - detail_h
        _draw_items(stdscr, (inner_x, inner_y, inner_w, inner_h - detail_h - (1 if detail_h > 1 else 0)), preview, theme)
    lines = _detail_lines(preview, detail_w, theme)
    if detail_h == 1 and preview.notes:
        lines = lines[1:]
    for i, line in enumerate(lines[:detail_h]):
        col = detail_x
        for text, color in line:
            draw_width_safe(stdscr, detail_y + i, col, wc_truncate(text, detail_x + detail_w - col), color)
            col += display_width(text)
    return h


def _device_group(columns, theme) -> list:
    """[] without an adapter, otherwise one group named after it."""
    if not columns:
        return []
    text = theme.get("text", 0)
    values = dict(columns)
    name = values.pop("Name", None)
    return [(f"Device {name}" if name else "Device", [(label, value, text) for label, value in values.items()])]


def _wifi_section_preview(ctx, theme, networks, selected=None) -> SectionPreview:
    """networks: connected first, None if they couldn't be read.
    selected: the network the bar is on. Without one, the details are
    those of the connected network."""
    status = ctx.status
    adapter, scanning, diagnostics = (
        (status.get("wifi_adapter"), bool(status.get("wifi_scanning")), status.get("wifi_diagnostics"))
        if status is not None else (None, False, None)
    )
    text, accent = theme.get("text", 0), theme.get("accent", 0)
    items = [
        (
            f"{'●' if network.connected else '○'} {'' if network.known else '[new] '}{network.ssid}",
            f"{network.signal}%" if network.signal is not None else "",
            accent if network.connected else text,
        )
        for network in networks or []
    ]
    shown = selected or next((network for network in networks or [] if network.connected), None)
    notes, groups = [], []
    if shown is not None:
        groups.append((shown.ssid, _wifi_property_rows(shown, theme)))
        notes.append(_action_progress_line(status, "wifi", shown.ssid, shown.connected, theme))
        if shown.connected and diagnostics is not None:
            rows = _connection_rows(diagnostics)
            if rows:
                groups.append(("Connection", [(label, value, text) for label, value in rows]))
    elif networks:
        groups.append(("Not connected", []))
    notes.append(_power_progress_line(status, adapter, theme))
    return SectionPreview(
        title=_header_with_count("Available networks", networks),
        items=items,
        selected=networks.index(selected) if selected is not None else None,
        message=_no_items_message(networks, ctx.wifi_error, "networks", theme),
        notes=[note for note in notes if note is not None],
        groups=groups + _device_group(_adapter_info_table(adapter, scanning), theme),
    )


def _bt_section_preview(ctx, theme, devices, selected=None) -> SectionPreview:
    """Same as _wifi_section_preview(), for Bluetooth."""
    status = ctx.status
    adapter, discovering = (
        (status.get("bluetooth_adapter"), bool(status.get("bluetooth_discovering")))
        if status is not None else (None, False)
    )
    text, accent = theme.get("text", 0), theme.get("accent", 0)
    items = [
        (f"{'●' if device.connected else '○'} {device.name}", _bt_status_word(device, discovering), accent if device.connected else text)
        for device in devices or []
    ]
    shown = selected or next((device for device in devices or [] if device.connected), None)
    notes, groups = [], []
    if shown is not None:
        groups.append((shown.name, _bt_property_rows(shown, theme)))
        notes.append(_action_progress_line(status, "bluetooth", shown.id, shown.connected, theme))
    elif devices:
        groups.append(("Not connected", []))
    notes.append(_power_progress_line(status, adapter, theme, "bluetooth"))
    return SectionPreview(
        title=_header_with_count("Devices", devices),
        items=items,
        selected=devices.index(selected) if selected is not None else None,
        message=_no_items_message(devices, ctx.bluetooth_error, "devices", theme),
        notes=[note for note in notes if note is not None],
        groups=groups + _device_group(_bt_adapter_info_table(adapter, discovering), theme),
    )


def _no_items_message(items, error, noun, theme):
    """None (couldn't be read) is not the same as [] (nothing there)."""
    if items:
        return None
    if items is None and error:
        return (f"⚠ {error}", theme.get("urgent", 0))
    return (f"No {noun} in range", theme.get("text", 0) | curses.A_DIM)


def _bt_status_word(device, discovering) -> str:
    """In or out of range is only known while discovering: rssi is None
    the rest of the time."""
    if not device.paired:
        return "[new]"
    if device.connected:
        return "[known; connected]"
    if discovering:
        return "[known; detected]" if device.rssi is not None else "[known; undetected]"
    return ""


def _browsing_hint_footer(theme, cfg, section, connected, known=True, has_item=True, powered=True, trusted=None):
    """The red "available keys" footer for a network/device's own
    preview — a separate boxed-off preview_footer (see NavItem.
    preview_footer's own docstring), not just another line of
    preview_text. Individual rows are only ever selectable while
    browsing (see this module's own "level-2 browsing" section), so
    this is always relevant whenever it's reached, no is_browsing()
    check needed.

    [Enter] Connect/Disconnect is always shown, both sections, worded
    from `connected` — it's what toggle_wifi()/toggle_bluetooth()
    actually do on Enter, and the hint should say so unconditionally
    rather than only for the wifi-only extra keys below it.

    wifi_forget/wifi_connect_hidden only ever DO anything while
    section == "wifi" (see main.py's handle_connectivity_browsing —
    bluetooth has no forget/hidden-network equivalent), so they're
    only listed there. Power (wifi_power_toggle/bt_power_toggle) and,
    for bluetooth, Pairable (bt_pairable_toggle) DO have real
    per-section equivalents — see the powered=False branch above for
    Power specifically, and the bluetooth branch below for Pairable.
    [D] Forget specifically is further narrowed to `known` networks
    only — forgetting an unknown network
    (never actually saved, nothing to delete) isn't a real action, so
    offering the key there would be misleading, not just redundant.

    has_item=False (the synthetic placeholder nav_items() emits when
    the browsed section has zero real items — see
    _empty_browsing_nav_item()'s own docstring) drops [Enter] Connect/
    Disconnect and [D] Forget entirely, since neither has a selected
    network/device to act on.

    powered=False narrows the WHOLE hint down to just Power/[Esc] Back
    (plus Connect on a bluetooth device row — see the branch itself)
    — found live, Rafi's own report (originally wifi-only, widened
    2026-08-16 once Bluetooth got its own adapter power toggle): with
    the radio off, Scan/Hidden/Forget (wifi) or Scan (bluetooth) all
    genuinely can't do anything (nothing to scan, no radio to connect a
    hidden network on), so offering them was actively confusing, not
    just unhelpful clutter. wifi_power_toggle and bt_power_toggle
    resolve to the SAME physical key (config.toml default "p", not two
    separate ones) — see defaults/config.toml's own comment: the
    header row's own "[P]WR" legend needs one shared letter to read
    correctly for both sections.

    trusted: None for anything but a paired bluetooth device. [T] Trust
    is only offered for those, and also with the radio off, where it
    works just as well.
    """
    urgent = theme.get("urgent", 0)
    trust_hint = f"   {_trust_hint(cfg, trusted)}" if trusted is not None else ""
    if not powered:
        power_key = cfg.keybinds["wifi_power_toggle"] if section == "wifi" else cfg.keybinds["bt_power_toggle"]
        # Bluetooth keeps Connect: remembered devices stay listed with
        # the radio off, and BluezBackend.connect() powers the adapter
        # on by itself first. Wifi has no equivalent (no station, no
        # networks listed while off).
        connect_hint = (
            f"[{key_label(cfg.keybinds['confirm'])}] Connect{trust_hint}   "
            if section != "wifi" and has_item else ""
        )
        return [(f"{connect_hint}[{key_label(power_key)}] Power   [Esc] Back", urgent)]
    connect_hint = f"[{key_label(cfg.keybinds['confirm'])}] {'Disconnect' if connected else 'Connect'}   " if has_item else ""
    if section != "wifi":
        # Power belongs here too (not just the powered=False
        # branch above) — found live, Rafi's own report: the "radio is
        # on" hint had no way to turn it back OFF.
        return [
            (f"{connect_hint}[{key_label(cfg.keybinds['scan'])}] Scan{trust_hint}   "
             f"[{key_label(cfg.keybinds['bt_pairable_toggle'])}] Pairable   [{key_label(cfg.keybinds['bt_power_toggle'])}] Power   [Esc] Back", urgent),
        ]
    forget_hint = f"   [{key_label(cfg.keybinds['wifi_forget'])}] Forget" if (has_item and known) else ""
    return [
        (f"{connect_hint}[{key_label(cfg.keybinds['scan'])}] Scan{forget_hint}   "
         f"[{key_label(cfg.keybinds['wifi_connect_hidden'])}] Hidden   [{key_label(cfg.keybinds['wifi_power_toggle'])}] Power   [Esc] Back", urgent),
    ]


def _wifi_property_rows(network, theme):
    """(label, value, color) for what is known about a network."""
    text = theme.get("text", 0)
    rows = [
        ("Signal", f"{network.signal}%" if network.signal is not None else "unknown", text),
        ("Security", _security_label(network.security), text),
        ("Known", _yes_no(network.known), text),
    ]
    if network.known:
        rows.append(("Auto-connect", _yes_no(network.auto_connect), text))
        rows.append(("Hidden", _yes_no(network.hidden), text))
        if network.last_connected:
            rows.append(("Last connected", _format_timestamp(network.last_connected), text))
    rows.append(("Connected", _yes_no(network.connected), theme.get("accent", 0) if network.connected else text))
    return rows


def _bt_property_rows(device, theme):
    """(label, value, color) for what is known about a device."""
    text = theme.get("text", 0)
    rows = [("Connected", _yes_no(device.connected), theme.get("accent", 0) if device.connected else text)]
    if device.battery is not None:
        rows.append(("Battery", f"{device.battery}%", text))
    rows += [
        ("Paired", _yes_no(device.paired), text),
        ("Trusted", _yes_no(device.trusted), text),
        ("Blocked", _yes_no(device.blocked), theme.get("urgent", 0) if device.blocked else text),
    ]
    if device.rssi is not None:
        rows.append(("RSSI", f"{device.rssi} dBm", text))
    if device.icon:
        rows.append(("Type", device.icon, text))
    rows.append(("Address", f"{device.id} ({device.address_type})" if device.address_type else device.id, text))
    return rows


def _empty_browsing_nav_item(section, row, box, theme, cfg, preview, powered) -> NavItem:
    """The synthetic placeholder nav_items() returns when browsing
    (mode_stack "connectivity_browsing") a section that currently has
    zero real items — WiFi radio just turned off, Bluetooth discovery
    hasn't found anything yet, etc.

    Found live (2026-08-15): without SOME NavItem for loop_state.
    selected_id to point at, frame_update.py's own stale-selection
    recovery (which has no idea this module is mid-claimed-browse)
    silently reassigned selection to an unrelated module (sidebar) the
    instant the list emptied — while mode_stack kept trapping every
    key for handle_connectivity_browsing regardless, since that check
    is keyed purely off mode_stack, not off what's currently selected.
    The result looked exactly like tuicc had frozen in a loop (Escape
    "worked" once, back to the header, but re-entering the still-empty
    section hit the identical reassignment again) even though the
    process itself never hung — confirmed live, tuicc kept running the
    whole time. This placeholder closes that gap: browsing always has
    a real, stable NavItem to select, so the stale-selection recovery
    never has a reason to fire.

    powered=False narrows the keys in the footer, see
    _browsing_hint_footer().
    """
    x, y, w, h = box
    id_prefix = "wifi" if section == "wifi" else "bt"
    return NavItem(
        id=f"connectivity:{id_prefix}:empty",
        rect=(x + 1, row, w - 2, 1),
        target_kind=f"{id_prefix}_empty",
        preview_footer=_browsing_hint_footer(
            theme, cfg, section, connected=False, known=False, has_item=False, powered=powered,
        ),
        preview_data=preview,
    )


def _wifi_row_nav_item(network, box, row, theme, ctx, networks) -> NavItem:
    x, y, w, h = box
    return NavItem(
        id=f"connectivity:wifi:{network.ssid}",
        rect=(x + 1, row, w - 2, 1),
        focus_target=network.ssid,
        target_kind="wifi_network",
        preview_footer=_browsing_hint_footer(theme, ctx.config, "wifi", network.connected, network.known),
        preview_data=_wifi_section_preview(ctx, theme, networks, network),
    )


def _bt_row_nav_item(device, box, row, theme, ctx, devices, powered) -> NavItem:
    x, y, w, h = box
    return NavItem(
        id=f"connectivity:bt:{device.id}",
        rect=(x + 1, row, w - 2, 1),
        focus_target=device.id,
        target_kind="bluetooth_device",
        preview_footer=_browsing_hint_footer(
            theme, ctx.config, "bluetooth", device.connected, powered=powered,
            trusted=device.trusted if device.paired else None,
        ),
        preview_data=_bt_section_preview(ctx, theme, devices, device),
    )


def _is_powered(adapter) -> bool:
    """Not known counts as on: no key is hidden for a guess."""
    return adapter is None or adapter.powered is not False


def nav_items(box, ctx, module_name) -> list[NavItem]:
    """Level 1 (not browsing): just the two headers — WiFi/Bluetooth
    are cross-module-Tab-reachable, individual networks/devices are
    not. Level 2 (browsing one section): just THAT section's own real
    (drawn, windowed) rows, exactly as ctx.config.connectivity_
    visible_slots itself lays them out (see _build_rows), plus — for a
    section that's actually scrolled (more real items than fit) — one
    extra "peek" NavItem just before and/or after the window, reusing
    the boundary row's own y (same shape as media.py's own nav_items()
    — see _section_nav_indices' own docstring for why a peek item is
    never something a user can see selected-but-undrawn). See this
    module's own "level-2 browsing" section docstring for why this is
    a real mode_stack claim (main.py's handle_connectivity_browsing)
    rather than the orthogonal two-level-expand mechanism winrestore.py/
    media.py/sysmon.py use — draw() keeps rendering BOTH sections in
    full regardless of browsing state, only what's reachable here
    changes.
    """
    x, y, w, h = box
    theme = ctx.theme or {}
    cfg = ctx.config
    wifi_networks = connected_first(ctx.wifi_networks) or []
    bluetooth_devices = connected_first(ctx.bluetooth_devices) or []
    adapter_info = ctx.status.get("wifi_adapter") if ctx.status is not None else None
    bt_powered = _is_powered(ctx.status.get("bluetooth_adapter") if ctx.status is not None else None)

    wifi_header_item = None
    bt_header_item = None
    wifi_items: list[NavItem] = []
    wifi_rows: list[int] = []  # one entry per REAL "wifi_item" row drawn, in order
    bt_items: list[NavItem] = []
    bt_rows: list[int] = []
    # First "empty_slot" row's own y, per section — the fallback
    # position for _empty_browsing_nav_item() below when browsing a
    # section with zero real items. `in_wifi_section` tracks which
    # section the loop is currently walking (wifi_header..bt_header
    # exclusive), since "empty_slot" rows themselves carry no section
    # marker of their own (see windowed_list.section_rows()).
    wifi_empty_row = None
    bt_empty_row = None
    in_wifi_section = True

    for i, (kind, payload) in enumerate(_build_rows(ctx, h)):
        row = y + 1 + i
        if row >= y + h - 1:
            break

        if kind == "wifi_header":
            in_wifi_section = True
            wifi_header_item = NavItem(
                id="connectivity:wifi:header", rect=(x + 1, row, w - 2, 1), target_kind="wifi_browse",
                # Straight from ctx: None there means it couldn't be read.
                preview_footer=_header_enter_hint_footer(theme, cfg, "networks"),
                preview_data=_wifi_section_preview(ctx, theme, connected_first(ctx.wifi_networks)),
            )
        elif kind == "bt_header":
            in_wifi_section = False
            bt_header_item = NavItem(
                id="connectivity:bt:header", rect=(x + 1, row, w - 2, 1), target_kind="bluetooth_browse",
                preview_footer=_header_enter_hint_footer(theme, cfg, "devices"),
                preview_data=_bt_section_preview(ctx, theme, connected_first(ctx.bluetooth_devices)),
            )
        elif kind == "wifi_item":
            wifi_items.append(_wifi_row_nav_item(payload, box, row, theme, ctx, wifi_networks))
            wifi_rows.append(row)
        elif kind == "bt_item":
            bt_items.append(_bt_row_nav_item(payload, box, row, theme, ctx, bluetooth_devices, bt_powered))
            bt_rows.append(row)
        elif kind == "empty_slot":
            if in_wifi_section and wifi_empty_row is None:
                wifi_empty_row = row
            elif not in_wifi_section and bt_empty_row is None:
                bt_empty_row = row

    visible_slots = ctx.config.connectivity_visible_slots

    selected_wifi_index = _selected_wifi_index(wifi_networks, ctx.selected_id)
    before_i, after_i = _section_nav_indices(len(wifi_networks), selected_wifi_index, visible_slots=visible_slots)
    if before_i is not None and wifi_rows:
        wifi_items = [_wifi_row_nav_item(wifi_networks[before_i], box, wifi_rows[0], theme, ctx, wifi_networks)] + wifi_items
    if after_i is not None and wifi_rows:
        wifi_items = wifi_items + [_wifi_row_nav_item(wifi_networks[after_i], box, wifi_rows[-1], theme, ctx, wifi_networks)]

    selected_bt_index = _selected_bt_index(bluetooth_devices, ctx.selected_id)
    before_i, after_i = _section_nav_indices(len(bluetooth_devices), selected_bt_index, visible_slots=visible_slots)
    if before_i is not None and bt_rows:
        bt_items = [_bt_row_nav_item(bluetooth_devices[before_i], box, bt_rows[0], theme, ctx, bluetooth_devices, bt_powered)] + bt_items
    if after_i is not None and bt_rows:
        bt_items = bt_items + [_bt_row_nav_item(bluetooth_devices[after_i], box, bt_rows[-1], theme, ctx, bluetooth_devices, bt_powered)]

    if _browsing_section == "wifi":
        if wifi_items:
            return wifi_items
        if wifi_empty_row is not None:
            return [_empty_browsing_nav_item(
                "wifi", wifi_empty_row, box, theme, cfg,
                _wifi_section_preview(ctx, theme, connected_first(ctx.wifi_networks)), _is_powered(adapter_info),
            )]
        return []
    if _browsing_section == "bluetooth":
        if bt_items:
            return bt_items
        if bt_empty_row is not None:
            return [_empty_browsing_nav_item(
                "bluetooth", bt_empty_row, box, theme, cfg,
                _bt_section_preview(ctx, theme, connected_first(ctx.bluetooth_devices)), bt_powered,
            )]
        return []

    items = []
    if wifi_header_item is not None:
        items.append(wifi_header_item)
    if bt_header_item is not None:
        items.append(bt_header_item)
    return items


def handle_wifi_header(ctx, item, cfg):
    """Enter on the WiFi header enters level-2 browsing (see this
    module's own "level-2 browsing" section) — main.py notices
    is_browsing() right after this returns and pushes the
    "connectivity_browsing" mode_stack tier on its own behalf, same
    idiom as winrestore.py's start_naming()/is_naming(). Jumps straight
    to the first real network (via ActionContext.reselect_item_id +
    main.py's existing do_apply_reselect()) rather than leaving
    selection sitting on the now-unreachable header id.

    ALWAYS sets reselect_item_id, even when the section is empty — an
    earlier version left it unset there on the theory the header id
    "was still valid." Found live it wasn't: the instant browsing
    starts, nav_items() stops returning the header entirely (browsing
    only ever returns THAT section's own items — see this module's own
    "level-2 browsing" section), so a stale header id triggered
    frame_update.py's stale-selection recovery to reassign selection
    to an unrelated module, while mode_stack kept every key trapped
    here regardless — see _empty_browsing_nav_item()'s own docstring
    for the full incident this fixes.
    """
    start_browsing("wifi")
    ctx.reselect_item_id = browsing_selection("wifi", connected_first(ctx.status.get("wifi")) or [], None)
    return False, None


def handle_bt_header(ctx, item, cfg):
    """Same reasoning as handle_wifi_header above, for Bluetooth."""
    start_browsing("bluetooth")
    ctx.reselect_item_id = browsing_selection("bluetooth", connected_first(ctx.status.get("bluetooth")) or [], None)
    return False, None


HANDLERS = {
    "wifi_browse": handle_wifi_header,
    "bluetooth_browse": handle_bt_header,
}
