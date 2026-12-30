"""Connectivity module: WiFi networks and Bluetooth devices, in two sections of
one box.

At level 1, Tab reaches only the two headers. Enter on a header starts level
2 ("browsing"): the section gets all keys until Esc. See the "level-2
browsing" comment below. A connect or disconnect runs on the StatusWorker
thread, so it does not block the render loop.

The module also keeps the state of two questions: the WiFi password and the
Bluetooth pairing. The iwd or BlueZ daemon asks them at any time, not only
after a key. Thus main.py looks at the agent's mailbox in each frame. See
agent_mailbox.py.

draw() and nav_items() must agree on the row of each item. Both use
_build_rows() for this.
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
    # Round up into 5 steps of 20 %. A weak signal still shows 1 segment,
    # and only 0 shows none.
    level = min(SIGNAL_SEGMENTS, max(0, (signal + 19) // 20))
    return "▮" * level + "▯" * (SIGNAL_SEGMENTS - level)


def _selected_wifi_index(networks, selected_id):
    """The index of the selected network, or None. The scroll window uses it to
    keep the selected row visible.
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
    """The number of rows that this box needs: 2 * visible_slots + 5.

    This is two headers, the slots of two sections, a spacer and the border.
    The number of networks has no effect, because empty slots are also
    drawn. render.apply_auto_fh() uses this for boxes with fh_auto.
    """
    return 2 * cfg.connectivity_visible_slots + 5


def connected_first(devices):
    """Put the connected networks or devices at the start of the list.

    Some backends do not sort the list. Functions that move through the list
    (Up/Down) must use the same sequence. If they do not, the selection
    moves to an incorrect position on the screen.

    If the poll has an error, the list is None and the result is None.
    """
    if devices is None:
        return None
    return sorted(devices, key=lambda d: not d.connected)


def _build_rows(ctx, box_h):
    """Return one row for each line in the box, in sequence.

    draw() and nav_items() both use these rows, so their row numbers always
    agree. Each section has a fixed number of slots and scrolls, see
    CLAUDE/NOTES/design-decisions.md#connectivity-module-design. box_h is
    not used here. It is a parameter because media.py's _build_rows has it.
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


# ---------- WiFi password (RequestPassphrase from iwd_agent.py) ----------
# main.py starts this when the agent's mailbox has a request, see the module
# docstring.

# str | None: set while the user types, while tuicc waits, and while an error
# shows.
_entering_passphrase_ssid = None
_passphrase_input = ""
# True from the moment tuicc sends the password until the result of the
# connection is known. The question must stay open for all of this time, see
# CLAUDE/NOTES/design-decisions.md#connectivity-module-design.
_passphrase_waiting = False
_passphrase_error = None  # str | None: the error of the last attempt
_passphrase_visible = False  # show-hide toggle (Tab, see toggle_passphrase_visibility())
_passphrase_asked_again = False  # the daemon wasn't content with the last answer


def is_entering_passphrase() -> bool:
    return _entering_passphrase_ssid is not None


def entering_passphrase_ssid() -> str | None:
    """The network that the password is for, or None. main.py uses it to find
    the result of the connection in the StatusWorker.
    """
    return _entering_passphrase_ssid


def start_passphrase_entry(ssid: str) -> None:
    """Open the password question with an empty field.

    This runs for the first request and also when iwd asks again after an
    incorrect password.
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
    """Close the question and give no answer.

    This runs when the user presses Esc, and when the daemon cancels the
    request.
    """
    global _entering_passphrase_ssid, _passphrase_input, _passphrase_waiting, _passphrase_error, _passphrase_visible
    _entering_passphrase_ssid = None
    _passphrase_input = ""
    _passphrase_waiting = False
    _passphrase_error = None
    _passphrase_visible = False


def handle_passphrase_key(key: int) -> bool:
    """Process one key. Return False when the question closes.

    Enter does not come here, because the answer needs the agent and only
    main.py has it.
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
    """Show or hide the password while the user types.

    The default key is Tab. A letter would become part of the password. A
    Ctrl combination can also be a global shortcut (Ctrl+R is Reboot), and
    global shortcuts run first.
    """
    global _passphrase_visible
    _passphrase_visible = not _passphrase_visible


def is_passphrase_visible() -> bool:
    return _passphrase_visible


def apply_passphrase() -> str | None:
    """The typed password, or None if there is no question.

    An empty password is an answer, not a cancel: iwd refuses it and the
    connection fails. The question stays open, because main.py must still
    wait for the result. main.py calls mark_passphrase_submitted() after it
    sends the answer.
    """
    if _entering_passphrase_ssid is None:
        return None
    return _passphrase_input


def mark_passphrase_submitted() -> None:
    """Change from "typing" to "waiting for the result"."""
    global _passphrase_waiting
    _passphrase_waiting = True


def is_passphrase_waiting() -> bool:
    return _passphrase_waiting


def set_passphrase_error(message: str) -> None:
    """Stop the wait and show why the connection failed."""
    global _passphrase_waiting, _passphrase_error
    _passphrase_waiting = False
    _passphrase_error = message


def passphrase_error() -> str | None:
    return _passphrase_error


# ---------- Bluetooth pairing (questions from bluez_agent.py) ----------
# This works like the WiFi password, but the answer is yes or no. The
# question stays open until Pair() and Connect() are complete.

_pairing_request = None  # bluez_agent.PairingRequest | None. Set until the question closes.
_pairing_waiting = False
_pairing_error = None  # str | None


def is_confirming_pairing() -> bool:
    return _pairing_request is not None


def current_pairing_request():
    """The open pairing request, or None. main.py uses its device_id to find
    the result in the StatusWorker.
    """
    return _pairing_request


def start_pairing_confirm(request) -> None:
    global _pairing_request, _pairing_waiting, _pairing_error
    _pairing_request = request
    _pairing_waiting = False
    _pairing_error = None


def cancel_pairing_confirm() -> None:
    """Close the pairing question. It does not send an answer."""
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


# ---------- level-2 browsing: one section gets all keys ----------
# Enter on a header starts this. main.py then adds "connectivity_browsing"
# to the mode_stack, and handle_connectivity_browsing processes all keys.
# Thus single letters (scan, forget, power) are safe here: they cannot start
# a search or a global shortcut.
#
# Two keys open something more. "Forget" asks yes or no and stays in this
# mode. "Hidden network" needs typed text, so it has its own mode,
# "connectivity_hidden_ssid".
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


# ---------- header flash: shows that tuicc received the key ----------
# When the user presses P, S or A, the related part of the header flashes
# for a minimum time. The pending state of the StatusWorker is often too
# short to see.
_flash_until = {}  # {(section, action): monotonic deadline}
_FLASH_DURATION_SECONDS = 0.4  # long enough to survive the idle 300ms redraw cadence with room to spare


def flash_header_action(section: str, action: str) -> None:
    """Start the flash. The action is "power", "scan" or "pairable", the same
    words as the pending_key of the StatusWorker.
    """
    _flash_until[(section, action)] = time.monotonic() + _FLASH_DURATION_SECONDS


def _is_header_action_flashing(section: str, action: str) -> bool:
    deadline = _flash_until.get((section, action))
    return deadline is not None and time.monotonic() < deadline


# ---------- scan: a minimum of 3 blinks ----------
# iwd and NetworkManager can complete a scan before the next poll. The real
# scan state then never shows, and the key seems to do nothing. Thus each
# scan blinks a minimum of 3 times, even if the scan is already complete.
_scan_guarantee_until = {}  # {section: monotonic deadline}
# 3 blinks at the rate of _pending_blink_style() (0.5 s each).
# frame_update.py draws faster during this time.
SCAN_GUARANTEE_SECONDS = 1.5


def guarantee_scan_blink(section: str) -> None:
    _scan_guarantee_until[section] = time.monotonic() + SCAN_GUARANTEE_SECONDS


def is_scan_blink_guaranteed(section: str) -> bool:
    deadline = _scan_guarantee_until.get(section)
    return deadline is not None and time.monotonic() < deadline


def _item_id(section: str, item) -> str:
    # "bt", not "bluetooth": _bt_row_nav_item() uses the same id.
    return f"connectivity:wifi:{item.ssid}" if section == "wifi" else f"connectivity:bt:{item.id}"


def selected_browsing_item(section: str, items: list, selected_id: str | None):
    """The network or device that is selected, None for anything that
    isn't one of items: an empty section's placeholder, a network that
    has just gone out of range."""
    return next((item for item in items if _item_id(section, item) == selected_id), None)


def header_id(section: str) -> str:
    return f"connectivity:{'wifi' if section == 'wifi' else 'bt'}:header"


def browsing_selection(section: str, items: list, selected_id: str | None) -> str:
    """The id of the selected item while browsing.

    This is selected_id if it is in the list. If not, it is the first item,
    or the placeholder of an empty section. Without this, frame_update.py
    selects an item in a different module while this module still gets all
    keys.
    """
    if selected_browsing_item(section, items, selected_id) is not None:
        return selected_id
    if items:
        return _item_id(section, items[0])
    return f"connectivity:{'wifi' if section == 'wifi' else 'bt'}:empty"


def next_browsing_selection(section: str, items: list, current_selected_id: str | None, direction: int) -> str:
    """The id of the next or previous item. After the last item comes the first
    one.

    If current_selected_id is not in the list, the result is the first item.
    """
    current = selected_browsing_item(section, items, current_selected_id)
    if current is None:
        return _item_id(section, items[0])
    return _item_id(section, items[(items.index(current) + direction) % len(items)])


def toggle_wifi(status, ssid: str) -> None:
    """Connect to the network, or disconnect if it is connected.

    main.py calls this directly, because a network row is selected only
    while browsing.
    """
    networks = status.get("wifi") or []
    network = next((n for n in networks if n.ssid == ssid), None)
    if network is not None and network.connected:
        status.request_action("wifi", "disconnect", ssid)
    else:
        status.request_action("wifi", "connect", ssid)


def toggle_bluetooth(status, device_id: str) -> None:
    """Connect to the device, or disconnect if it is connected."""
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


# ---------- forget: a yes/no question inside browsing ----------
# main.py's handle_connectivity_browsing looks at is_confirming_forget()
# before it processes other keys.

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


# ---------- hidden network: the user types its name ----------
# This has its own mode ("connectivity_hidden_ssid"), because all keys must
# go to the text field.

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
    """Process one key. Enter does not come here, the caller processes it."""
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
    """The typed network name, or None if the field is not open.

    If the name is empty, main.py closes the field and does not connect.
    """
    if not _entering_hidden_ssid:
        return None
    return _hidden_ssid_input


def _pending_blink_style(theme):
    """Blink between selected and dim, two times each second.

    The main loop draws fast enough for this only while the StatusWorker has
    a pending action.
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
    """The dot that shows if an item is connected. Its color is separate from
    the color of the selection.
    """
    if connected:
        return "\u25cf", theme.get("accent", 0)  # ●, filled
    return "\u25cb", theme.get("text", 0) | curses.A_DIM  # ○, dim outline


def _status_dot(theme, value):
    """The dot for an on/off state of the adapter. None (not known yet) looks
    the same as off.
    """
    if value:
        return "\u25cf", theme.get("accent", 0) | curses.A_BOLD  # ●, filled
    return "\u25cb", theme.get("text", 0) | curses.A_DIM  # ○, dim outline


def _scanning_dot(theme, scanning):
    """The dot for a scan. It blinks while the scan is in progress."""
    if not scanning:
        return "\u25cb", theme.get("text", 0) | curses.A_DIM  # ○, dim outline
    color, attr = _pending_blink_style(theme)
    return "\u25cf", color | attr  # ●, blinking


def _header_status_dim(theme, segments):
    """Make all segments dim, but keep their text.

    The header uses this while its keys do not work.
    """
    dim = theme.get("text", 0) | curses.A_DIM
    return [(text, dim) for text, _color in segments]


def _flash_group(theme, segments, flashing):
    """Show one group of segments in accent color while `flashing`, see
    flash_header_action().
    """
    if not flashing:
        return segments
    flash_color = theme.get("accent", 0) | curses.A_BOLD
    return [(text, flash_color) for text, _color in segments]


def _wifi_header_status_segments(theme, powered, scanning, is_controllable, power_flashing=False, scan_flashing=False):
    """The (text, color) segments of the WiFi header: "[P]WR ● [S]CAN ○".

    They show the state of the adapter and also the keys: the accent letter
    is the key. The header shows this in all layouts, also in one without
    the preview.

    is_controllable is True only while the user browses this section. If it
    is False, all segments are dim, because the keys do not work.

    Each group is a separate list, so that a flash of one group does not
    change the others.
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
    """The segments of the Bluetooth header, with a third group for
    bt_pairable_toggle.

    The key is "a", so the accent letter is the second letter of PAIRABLE.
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
    """Draw (text, color) segments from left to right, from (row, x).

    One addstr() can have only one color. The last segment is cut at max_w.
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
    """True if the layout has a preview box.

    Without a preview, the module must show its key hints in its own box,
    see CLAUDE/NOTES/design-decisions.md#module-self-sufficiency-vs-preview.
    """
    return any(b.name == "preview" for b in cfg.layout.boxes)


def _forget_hidden_hint_segments(theme, cfg):
    """The segments "[F]orget   [H]idden connect" for the bottom border.

    They show only while the user browses WiFi and the layout has no
    preview. F and H are the default keys. If the user changes wifi_forget
    or wifi_connect_hidden in the config, this text does not change.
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

    # Without a preview, the bottom border shows the keys of the section
    # that the user browses. With a preview, _browsing_hint_footer() shows
    # them there.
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
            # The color of the label shows the selection. The state of the
            # adapter and its keys come after the label, see
            # _wifi_header_status_segments().
            header_color = theme.get("selected", 0) if is_selected else theme.get("accent", 0)
            # The keys work only while the user browses this section. Until
            # then the state is dim, even if the header is selected.
            section = "wifi" if is_wifi else "bluetooth"
            is_controllable = is_browsing() and browsing_section() == section
            scanning_domain = "wifi_scanning" if is_wifi else "bluetooth_discovering"
            scanning = ctx.status is not None and bool(ctx.status.get(scanning_domain))
            # A real scan, or the minimum of 3 blinks.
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
            # Put the state at the right edge of the box. The label gets the
            # space that remains.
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
            # An error is not the same as an empty list: here the backend
            # gave no answer. It shows in the urgent color.
            try:
                stdscr.addstr(row, x + 2, wc_truncate(f"⚠ {payload}", max(inner_w, 0)), theme.get("urgent", 0))
            except curses.error:
                pass

        elif kind == "empty_slot":
            # An empty slot, see windowed_list.section_rows().
            try:
                stdscr.addstr(row, x + 2, wc_truncate(payload, max(inner_w, 0)), theme.get("text", 0) | curses.A_DIM)
            except curses.error:
                pass

        elif kind == "wifi_item":
            network = payload
            is_selected = f"connectivity:wifi:{network.ssid}" == ctx.selected_id
            # At level 1 these rows cannot be selected, so they are dim.
            browsable = _browsing_section == "wifi"
            # In a tiny box the name is worth more than the signal.
            bars = _signal_bars(network.signal) if inner_w >= 3 + SIGNAL_SEGMENTS + 4 else ""
            # "[new] " is before the name, see
            # CLAUDE/NOTES/design-decisions.md#connectivity-module-design.
            display_name = ("[new] " if not network.known else "") + network.ssid
            name_width = max(inner_w - 3 - len(bars), 0)
            # A network name can contain emoji. str.ljust() counts
            # characters, not columns, and the signal bars would move. Thus
            # the name is cut and padded by its display width.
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
                    # Not selectable: remove BOLD and add DIM. The dot still
                    # shows if the item is connected.
                    attr = (attr & ~curses.A_BOLD) | curses.A_DIM
                    dot_color |= curses.A_DIM

            # The signal bars have their own color, see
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
            # Dim at level 1, the same as wifi_item.
            browsable = _browsing_section == "bluetooth"
            battery = f" {device.battery}%" if device.battery is not None else ""
            # "[new] " is before the name, the same as for wifi_item.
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

            # A device name can contain emoji, the same as a network name.
            rest = wc_truncate(f" {display_name}{battery}", max(inner_w - 1, 0))
            try:
                stdscr.addstr(row, x + 2, dot, dot_color)
                stdscr.addstr(row, x + 3, rest, text_color | attr)
            except curses.error:
                pass


# ---------- preview text ----------
# When an item is selected, the preview shows its preview_text in place of
# the windows. The row has space only for the most important data. The other
# data are here.

_WIFI_SECURITY_LABELS = {
    "open": "Open (no security)",
    "psk": "WPA/WPA2-Personal",
    "8021x": "Enterprise (802.1x)",
    # Only the NetworkManager backend reports "wep", "sae" and "owe".
    "wep": "WEP",
    "sae": "WPA3-Personal (SAE)",
    "owe": "Enhanced Open (OWE)",
}


def _security_label(security):
    if security is None:
        return "unknown"
    # For an unknown value, show the text from the backend. A guess could be
    # incorrect.
    return _WIFI_SECURITY_LABELS.get(security, security)


def _format_timestamp(iso_string):
    """Change an ISO 8601 UTC time into a local "YYYY-MM-DD HH:MM".

    If the text is not a correct time, return it without a change. An
    incorrect time must not stop the render loop.
    """
    try:
        return datetime.fromisoformat(iso_string.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso_string


def _format_relative_ago(iso_string):
    """Change an ISO 8601 UTC time into "Ns ago", "Nm ago", "Nh ago" or "Nd
    ago".

    This is for the last scan, which is usually only seconds or minutes old.
    A time in the future gives 0 s. Incorrect text comes back without a
    change.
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
    """The progress of a connect or disconnect for this item: "Connecting…",
    the error, or None.

    It uses get_action_error_for(), not get_action_error(). All networks
    share one domain, so the error of one network would also show for the
    others.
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
    """The progress of a power change: "Powering on…", the error, or None.

    main.py uses the pending_key "power" for both directions, so one check
    is sufficient. The direction comes from the last known state, because a
    power change always asks for the opposite. domain_name is "wifi" or
    "bluetooth".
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
    """The footer of a header's preview. It tells the user that Enter opens the
    section.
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
    """What was negotiated for the current connection, as (label, value). It
    contains only what the backend knows. "Live security" can be different
    from the network's "Security", see ConnectionDiagnostics.
    """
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
    """The footer of an item's preview: the keys that work now.

    - [Enter] is always shown for an item. Its text depends on `connected`.
    - Forget and Hidden are only for WiFi. Forget is only for a known
      network, because there is nothing to delete for a new one.
    - Pairable is only for Bluetooth. Trust is only for a paired device, and
      also works when the power is off. trusted is None for all other items.

    If has_item is False (the section is empty), Enter and Forget are not
    shown.

    If powered is False, only Power and Back are shown, because a scan or a
    connection is not possible. A Bluetooth device also keeps Enter. Both
    sections use the same key for Power.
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
        # Power is also shown when the radio is on. If not, the user does
        # not know how to turn it off.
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
    """The item that nav_items() returns while the user browses an empty
    section.

    There must always be an item to select. Without one, frame_update.py
    selects an item in a different module, but this module still gets all
    keys. To the user, tuicc then seems to be frozen.

    If powered is False, the footer shows fewer keys, see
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
    """Level 1: only the two headers. Level 2: only the visible rows of the
    section that the user browses.

    If the section scrolls, there is one more item before and after the
    visible rows. When the selection moves to it, the list scrolls. See
    _section_nav_indices().

    draw() always draws both sections.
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
    wifi_rows: list[int] = []  # one entry for each wifi_item row, in sequence
    bt_items: list[NavItem] = []
    bt_rows: list[int] = []
    # The position of the first empty slot of each section, for
    # _empty_browsing_nav_item(). An empty_slot row does not know its
    # section, so in_wifi_section keeps it.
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
    """Enter on the WiFi header starts browsing and selects the first network.

    main.py sees is_browsing() and adds the mode to the mode_stack.
    reselect_item_id is always set, also for an empty section, because
    nav_items() no longer returns the header. See
    _empty_browsing_nav_item().
    """
    start_browsing("wifi")
    ctx.reselect_item_id = browsing_selection("wifi", connected_first(ctx.status.get("wifi")) or [], None)
    return False, None


def handle_bt_header(ctx, item, cfg):
    """Enter on the Bluetooth header, the same as handle_wifi_header()."""
    start_browsing("bluetooth")
    ctx.reselect_item_id = browsing_selection("bluetooth", connected_first(ctx.status.get("bluetooth")) or [], None)
    return False, None


HANDLERS = {
    "wifi_browse": handle_wifi_header,
    "bluetooth_browse": handle_bt_header,
}
