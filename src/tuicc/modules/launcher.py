"""Launcher module: finds .desktop apps while the user types and opens the
selected one on the workspace that the sidebar shows (ctx.focus_id).

The preview shows all apps that were found, see draw_preview(). If the
layout has no preview, the launcher box shows them in one row.

LauncherState contains the state while the user types. The functions here
change it, and main.py decides when to call them. active_module stays in
main.py.
"""

import curses
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from itertools import groupby
from typing import NamedTuple

from tuicc.navigation import NavItem
from tuicc.render_utils import draw_box_outline, draw_width_safe, display_width, printable, wc_truncate
from tuicc.keybinds import key_label
from tuicc.wm_config_parser import bare_workspace_id


# The directory of the user comes first, because the first file with a name
# is used. Thus the user can replace a file of the system.
DESKTOP_DIRS = [
    os.path.expanduser("~/.local/share/applications"),
    os.path.expanduser("~/.local/share/flatpak/exports/share/applications"),
    os.path.expanduser("~/.nix-profile/share/applications"),
    os.path.expanduser("~/.local/state/nix/profile/share/applications"),
    "/etc/profiles/per-user/" + os.environ.get("USER", "") + "/share/applications",
    "/nix/var/nix/profiles/default/share/applications",
    "/run/current-system/sw/share/applications",
    "/var/lib/flatpak/exports/share/applications",
    "/usr/local/share/applications",
    "/usr/share/applications",
]

_apps_cache = None
# More words for the search: the program, GenericName= and Keywords=. The
# key is the app tuple from _apps_cache.
_apps_terms = {}
# app -> AppDetails, for the same reason.
_apps_details = {}
# desktop_dirs_stamp() as of the last scan: _get_apps() rescans when it
# changes, so apps installed while tuicc keeps running show up without
# a restart. None = nothing scanned yet (or the cache was set by hand).
_apps_stamp = None


class AppDetails(NamedTuple):
    """What else a .desktop file says about starting its app."""
    desktop_id: str  # the name of the file
    in_terminal: bool = False     # Terminal=true: no window of its own, see terminal.py
    directory: str | None = None  # Path=: where it wants to be started
    description: str = ""         # GenericName=, else Comment=


def desktop_dirs_stamp():
    """A value that changes when DESKTOP_DIRS change.

    It contains the resolved path, the inode and the mtime. The mtime alone
    is not sufficient: on NixOS it never changes, only the path does.
    """
    stamp = []
    for d in DESKTOP_DIRS:
        try:
            st = os.stat(d)
        except OSError:
            continue
        stamp.append((os.path.realpath(d), st.st_ino, st.st_mtime_ns))
    return tuple(stamp)


_VALUE_ESCAPES = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}


def _unescape(value):
    """Undoes the escaping any value in a .desktop file may have."""
    return re.sub(r"\\([sntr\\])", lambda m: _VALUE_ESCAPES[m[1]], value)


def _clean_exec(exec_line):
    """An Exec= line without its field codes (%U and the like: tuicc has
    no file or URL to pass), None if it can't be a command at all.
    """
    # Exec= has quoting rules of its own on top of the escaping. They are
    # shlex's, except that it leaves these two alone in double quotes.
    line = re.sub(r"\\(.)", lambda m: m[1] if m[1] in "$`" else m[0], _unescape(exec_line))
    try:
        argv = shlex.split(line)
    except ValueError:  # an unclosed quote
        return None
    argv = [re.sub(r"%(.)", lambda m: "%" if m[1] == "%" else "", arg) for arg in argv if not re.fullmatch(r"%[^%]", arg)]
    return shlex.join(argv) if argv else None


def _exec_program(exec_cmd):
    """The name of the program in an Exec= line, without `env VAR=value`. Users
    also type this name: "nautilus", when Name= is "Files".
    """
    for token in exec_cmd.split():
        if token == "env" or "=" in token:
            continue
        return os.path.basename(token)
    return ""


def _scan_desktop_entries():
    """Read all .desktop files and return (apps, terms, details).

    terms contains the additional search words of each app, details contains
    what _apps_details needs.
    """
    apps = []
    terms = {}
    details = {}
    seen = set()
    for d in DESKTOP_DIRS:
        if not os.path.isdir(d):
            continue
        try:
            entries = os.listdir(d)
        except OSError:
            continue
        for fname in entries:
            if not fname.endswith(".desktop") or fname in seen:
                continue
            seen.add(fname)
            name = None
            exec_cmd = None
            hidden = False
            in_terminal = False
            directory = None
            wm_class = None
            generic_name = None
            comment = None
            keywords = []
            try:
                with open(os.path.join(d, fname), errors="ignore") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("[") and line != "[Desktop Entry]":
                            break  # its [Desktop Action ...] groups follow
                        if line.startswith("Name=") and name is None:
                            name = line[5:]
                        elif line.startswith("Exec=") and exec_cmd is None:
                            exec_cmd = line[5:]
                        elif line in ("NoDisplay=true", "Hidden=true"):
                            hidden = True
                        elif line.startswith("TryExec="):
                            # Says which program must be installed for
                            # the entry to make sense.
                            hidden = hidden or shutil.which(line[len("TryExec="):]) is None
                        elif line == "Terminal=true":
                            in_terminal = True
                        elif line.startswith("Path="):
                            directory = _unescape(line[len("Path="):]) or None
                        elif line.startswith("StartupWMClass=") and wm_class is None:
                            wm_class = line[len("StartupWMClass="):]
                        elif line.startswith("GenericName=") and generic_name is None:
                            generic_name = line[len("GenericName="):]
                        elif line.startswith("Comment=") and comment is None:
                            comment = line[len("Comment="):]
                        elif line.startswith("Keywords=") and not keywords:
                            keywords = [k for k in line[len("Keywords="):].split(";") if k]
            except OSError:
                continue
            clean = _clean_exec(exec_cmd) if exec_cmd and not hidden else None
            if name and clean:
                desktop_id = fname[:-len(".desktop")]
                app = (name, clean, wm_class or desktop_id)
                apps.append(app)
                extra = [_exec_program(clean)] + ([generic_name] if generic_name else []) + keywords
                terms[app] = tuple(t for t in extra if t)
                details[app] = AppDetails(desktop_id, in_terminal, directory, _unescape(generic_name or comment or ""))
    apps.sort(key=lambda a: a[0].lower())
    return apps, terms, details


def scan_desktop_apps():
    """Find all apps: a sorted list of (name, exec_command, app_id_hint).

    Apps with NoDisplay= or Hidden=, or with a TryExec= program that is not
    installed, are left out. app_id_hint is StartupWMClass=, or else the
    name of the file. pending_moves.py uses it to find the window of the app
    if the process does not show it.
    """
    return _scan_desktop_entries()[0]


def _get_apps():
    global _apps_cache, _apps_terms, _apps_details, _apps_stamp
    stamp = desktop_dirs_stamp()
    if _apps_cache is None or (_apps_stamp is not None and stamp != _apps_stamp):
        _apps_cache, _apps_terms, _apps_details = _scan_desktop_entries()
        _apps_stamp = stamp
    return _apps_cache


def _get_terms():
    return _apps_terms


def app_details(app) -> AppDetails:
    """What its .desktop file says about app, a selected_app() tuple."""
    return _apps_details.get(app) or AppDetails(desktop_id=app[2])


def window_names(app) -> set[str]:
    """The possible app_ids of the windows of an app.

    StartupWMClass= is for X11. On Wayland, the app_id is usually the name
    of the .desktop file. The two can be different ("VSCodium", "codium").
    """
    return {app[2], app_details(app).desktop_id}


def app_of_window(app_id: str):
    """Find the app that owns windows with this app_id, or None.

    An app that runs in a terminal is not found, because the window belongs
    to the terminal.

    A saved layout can contain an old app_id. Obsidian changed from
    md.Obsidian to md.obsidian.Obsidian. Thus the last part of the name is
    sufficient if only one app has it.
    """
    apps = [app for app in _get_apps() if not app_details(app).in_terminal]
    wanted = app_id.lower()
    by_name = [app for app in apps if app[2].lower() == wanted]
    by_name += [app for app in apps if wanted in {name.lower() for name in window_names(app)}]
    if by_name:
        return by_name[0]
    last = wanted.rsplit(".", 1)[-1]
    alike = [app for app in apps if last in {name.lower().rsplit(".", 1)[-1] for name in window_names(app)}]
    return alike[0] if len(alike) == 1 else None


def get_apps():
    """The list of apps for other modules, from the same cache as the search.
    sysmon.py uses it to show the name of an app.
    """
    return _get_apps()


def _loose_letters(query, target) -> list[int] | None:
    """Subsequence fuzzy match: every character in query must appear in
    target, in order, not necessarily contiguous. Returns where they are,
    None if no match.
    """
    query = query.lower()
    target_l = target.lower()
    ti = 0
    positions = []
    for qc in query:
        found = target_l.find(qc, ti)
        if found == -1:
            return None
        positions.append(found)
        ti = found + 1
    return positions


# Where a word starts. LibreWolf is two of them.
_WORD_START = r"(?:\b|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z]))"

WORD, INSIDE = range(2)  # how a search fits a text, see _match()
NAME, TERM = range(2)  # and what text: the app's name or one of its extra terms

# The ways in which a search finds an app: (group, position). Only apps from
# the best group are shown. One or two letters are in almost all names, so
# for them the start of a word is the most important.
_WAYS = {(NAME, WORD): (0, 0), (NAME, INSIDE): (0, 1), (TERM, WORD): (0, 2), (TERM, INSIDE): (1, 0)}
_WAYS_OF_ONE_OR_TWO_LETTERS = {(NAME, WORD): (0, 0), (TERM, WORD): (1, 0), (NAME, INSIDE): (2, 0), (TERM, INSIDE): (3, 0)}
# If there's nothing else: the letters are in the name in that order, "vsc"
# in Visual Studio Code. Not in a term, "cal" is in "command-line".
_LOOSELY = (4, 0)


def _match(query, text) -> tuple[int, int] | None:
    """(WORD if a word in text starts with query, INSIDE if it's further on
    in one, where that is), None if it's nowhere."""
    position = text.lower().find(query.lower())
    if position < 0:
        return None
    word = re.search(f"{_WORD_START}(?i:{re.escape(query)})", text)
    return (WORD, word.start()) if word else (INSIDE, position)


class Reason(NamedTuple):
    """What a search finds an app by."""
    way: tuple[int, int]  # lower is better, see _WAYS
    position: int  # how far back in the name
    text: str  # the name or the term


def _reason(query, app, terms) -> Reason | None:
    ways = _WAYS if len(query) > 2 else _WAYS_OF_ONE_OR_TWO_LETTERS
    reasons = []
    for what, text in ((NAME, app[0]), *((TERM, term) for term in terms)):
        match = _match(query, text)
        if match is not None:
            reasons.append(Reason(ways[what, match[0]], match[1] if what == NAME else 0, text))
    if reasons:
        return min(reasons, key=lambda reason: reason.way)
    letters = _loose_letters(query, app[0])
    # How far back in the name plus how far apart, that's where the last one is.
    return None if letters is None else Reason(_LOOSELY, letters[-1], app[0])


def filter_apps(query, apps, terms=None, launches=None):
    """Find the apps for a query, with the best ones first.

    `launches` is the number of starts for each AppDetails.desktop_id.

    The sequence depends on:
    - How the app was found, see _WAYS. A full name is the best.
    - How often it was started.
    - The position of the query in the name.
    - The alphabet.
    """
    terms = terms or {}
    launches = launches or {}

    def by_use(app):
        return -launches.get(app_details(app).desktop_id, 0)

    if not query:
        return sorted(apps, key=by_use)
    found = [(reason, app) for app in apps if (reason := _reason(query, app, terms.get(app, ())))]
    shown = min((reason.way[0] for reason, _app in found), default=None)
    ranked = [
        ((app[0].lower() != query.lower(), reason.way, by_use(app), reason.position), app)
        for reason, app in found if reason.way[0] == shown
    ]
    return [app for _rank, app in sorted(ranked, key=lambda entry: entry[0])]


@dataclass
class LauncherState:
    """The state while the user types.

    saved_selected_id and saved_active_module contain the selection from
    before. exit_typing_mode() does not clear them, because main.py restores
    the selection from them.
    """
    typing_mode: bool = False
    search_query: str = ""
    search_selected_index: int = 0
    saved_selected_id: str | None = None
    saved_active_module: str | None = None
    # Where the launch goes, see chosen_target(). Both are only good for
    # this one search.
    #
    # The workspace picked with PgUp/PgDn, whatever is typed after it:
    # whoever reaches for those keys means that workspace.
    manual_target: str | None = None
    # The workspace from a rule in the config of the WM. It is separate from
    # focus_id, which is the choice of the user. If the rule changed
    # focus_id, all apps after this one would also open there.
    rule_target: str | None = None
    # The placement mode: "tiled", "stack_new", "tab_new", "floating", or
    # the label of a group ("S1", "T1"). Tab and Shift+Tab change it. It is
    # set by chosen_mode() when typing starts and when the target changes.
    # See CLAUDE/NOTES/design-decisions.md#launcher-placement-mode.
    placement_mode: str = "tiled"
    # The mode picked with Tab/Shift+Tab in this search, and the target it
    # was picked for, see chosen_mode().
    manual_mode: str | None = None
    manual_mode_target: str | None = None
    # What the preview shows: the apps found, or the workspace the launch
    # goes to while that is being picked. Tab, which picks how the window
    # is placed, leaves it as it is.
    shows_workspace: bool = False
    # How many apps a column of the list holds, as drawn. 0 if there is no
    # preview to draw it in.
    list_rows: int = 0
    # How often each app was started, see filter_apps() and
    # launch_counts.py. Empty with most_used_first = false.
    launches: dict = field(default_factory=dict)


def _results(state: LauncherState) -> list:
    """The apps the search finds, best first."""
    return filter_apps(state.search_query, _get_apps(), _get_terms(), state.launches)


def selected_app(state: LauncherState):
    """The selected app as (name, exec_command, app_id_hint), or None. main.py
    starts it.
    """
    results = _results(state)
    if not results:
        return None
    return results[min(state.search_selected_index, len(results) - 1)]


def resolve_selected(state: LauncherState):
    """selected_app() without the name."""
    app = selected_app(state)
    return app[1:] if app is not None else None


def routed_target(state: LauncherState, wm_config) -> str | None:
    """The workspace a for_window/assign rule (wm_config_parser.py)
    would route the CURRENTLY selected search result's app to, or None
    if nothing's selected or no rule matches its app_id_hint. Pure
    lookup: whether the launch goes there is up to chosen_target().
    """
    if not wm_config or not wm_config.routing_rules:
        return None
    selected = resolve_selected(state)
    if selected is None:
        return None
    _cmd, app_id_hint = selected
    if app_id_hint is None:
        return None
    return wm_config.routing_rules.get(app_id_hint)


def chosen_target(state: LauncherState, focus_id) -> str | None:
    """Where a launch goes now: the workspace picked with PgUp/PgDn, else
    where a rule sends the selected app, else focus_id, the workspace
    selected before the search. None stands for the one with the focus."""
    for target in (state.manual_target, state.rule_target):
        if target is not None:
            return target
    return focus_id


# Every placement mode that isn't the label of an existing group.
FIXED_PLACEMENT_MODES = ("tiled", "stack_new", "tab_new", "floating")


def placement_mode_options(groups: list[dict]) -> list[str]:
    """All placement modes for a workspace, in sequence.

    `groups` are the stacks and tab groups that are on it. Example: tiled,
    stacked, tabbed, into S1, into S2, into T1, floating.
    """
    return ["tiled", "stack_new", "tab_new"] + [g["label"] for g in groups] + ["floating"]


def default_placement_mode(groups: list[dict]) -> str:
    """The mode at the start: the first group of the workspace, or "tiled" if
    there is none.
    """
    return groups[0]["label"] if groups else "tiled"


def chosen_mode(state: LauncherState, target, groups: list[dict]) -> str:
    """How a launch to target places the window: as picked with Tab, else
    the default for target, whose groups these are. A picked group counts
    only on its own workspace: "S1" on another one is another stack."""
    if state.manual_mode in FIXED_PLACEMENT_MODES:
        return state.manual_mode
    if state.manual_mode is not None and state.manual_mode_target == target:
        return state.manual_mode
    return default_placement_mode(groups)


def placement_mode_display(mode: str) -> str:
    """What a mode is called in the sidebar's "launching here [...]"
    label. That one has some 30 columns for everything, so a new group is
    just "stacked": one that is there already reads "into S1".
    """
    if mode == "stack_new":
        return "stacked"
    if mode == "tab_new":
        return "tabbed"
    if mode in ("tiled", "floating"):
        return mode
    return f"into {mode}"


def _row_label(mode: str) -> str:
    """The same name in the launcher's row of all the modes there are,
    where the fixed ones are capitalized."""
    name = placement_mode_display(mode)
    return name.capitalize() if mode in FIXED_PLACEMENT_MODES else name


def _draw_placement_row(stdscr, row, x, w, mode, options, tab_key_label, theme, prefix=None):
    """Draw the placement modes in one row: "[Tab] [● Tiled] [○ Stacked] ...".

    The active mode has a full dot and the accent color, the others are dim.
    Modes that do not fit in the box are left out. If there is a rule for
    the app, `prefix` tells this at the start of the row.
    """
    right_edge = x + w - 1
    cx = x + 2
    dim = theme.get("text", 0) | curses.A_DIM
    lit = theme.get("accent", 0) | curses.A_BOLD

    def put(text, color):
        nonlocal cx
        if cx >= right_edge:
            return False
        try:
            stdscr.addstr(row, cx, wc_truncate(text, max(right_edge - cx, 0)), color)
        except curses.error:
            pass
        cx += display_width(text)
        return cx < right_edge

    if prefix and not put(f"{prefix}    ", dim):
        return
    if not put(f"[{tab_key_label}] ", dim):
        return
    for option in options:
        is_active = option == mode
        color = lit if is_active else dim
        dot = "●" if is_active else "○"
        if not put(f"[{dot} {_row_label(option)}] ", color):
            return


def cycle_placement_mode(current: str, options: list[str], step: int) -> str:
    """Moves current by step (+1/-1) through options, wrapping both
    directions. Falls back to options[0] if current isn't in the list
    at all: a group ("S1") that was closed while typing.
    """
    if not options:
        return current
    try:
        index = options.index(current)
    except ValueError:
        return options[0]
    return options[(index + step) % len(options)]


def _placement_hint_position(box_x: int, box_w: int, query_width: int, mode_width: int) -> int | None:
    """The column for the placement mode in the row of the search, or None.

    It is at the right edge. If it would cover the search text, it is not
    shown.
    """
    right_edge = box_x + box_w - 2
    mode_x = right_edge - mode_width
    query_end = box_x + 2 + query_width
    if mode_x <= query_end + 1:
        return None
    return mode_x


def enter_typing_mode(state: LauncherState, selected_id, active_module, initial_query="") -> None:
    """Start typing and store the current selection. main.py sets
    active_module.
    """
    state.saved_selected_id = selected_id
    state.saved_active_module = active_module
    state.typing_mode = True
    _search_for(state, initial_query)
    _forget_choices(state)


def exit_typing_mode(state: LauncherState) -> None:
    """Stop typing and clear the search. saved_* do not change, see
    LauncherState.
    """
    state.typing_mode = False
    state.search_query = ""
    state.search_selected_index = 0
    _forget_choices(state)


def _forget_choices(state: LauncherState) -> None:
    """Where and how to launch is chosen anew in every search."""
    state.manual_target = state.rule_target = None
    state.manual_mode = state.manual_mode_target = None
    state.placement_mode = "tiled"


def _search_for(state: LauncherState, query: str) -> None:
    """No app starts with a space, so Space on its own leaves the search
    empty, and an empty search finds them all."""
    state.search_query = query.lstrip()
    state.search_selected_index = 0
    state.shows_workspace = False


def _arrow_target(index: int, found: int, rows: int, key, keybinds) -> int | None:
    """The index of the app that an arrow key goes to, or None if the key is
    not an arrow.

    The list has columns of `rows` apps. Up/Down move in sequence,
    Left/Right move to the same row in the next column. After the last one
    comes the first.
    """
    if key in (keybinds["up"], keybinds["down"]):
        same_line = range(found)
    elif key in (keybinds["left"], keybinds["right"]):
        same_line = range(index % rows, found, rows)
    else:
        return None
    step = 1 if key in (keybinds["down"], keybinds["right"]) else -1
    return same_line[(same_line.index(index) + step) % len(same_line)] if found else 0


def handle_typing_key(state: LauncherState, key, cfg) -> bool:
    """Process one key. Return False when typing stops.

    Enter does not come here, because only main.py can start an app.
    """
    if key == 27:  # Escape
        exit_typing_mode(state)
        return False

    if key in (curses.KEY_BACKSPACE, 127, 8):
        if state.search_query:
            _search_for(state, state.search_query[:-1])
        else:
            exit_typing_mode(state)
            return False
        return True

    found = len(_results(state))
    index = min(state.search_selected_index, max(found - 1, 0))
    arrow_target = _arrow_target(index, found, max(state.list_rows, 1), key, cfg.keybinds)
    if arrow_target is not None:
        state.search_selected_index = arrow_target
        state.shows_workspace = False
        return True

    if 32 <= key <= 126:
        _search_for(state, state.search_query + chr(key))

    return True


def _build_window(results, sel, avail_w):
    """The indexes of the results that fit in avail_w.

    The first result is at the start. If the selected one does not fit then,
    the row starts with it.
    """
    def item_width(name):
        # Measure the name the same way as draw(). If not, the two do not
        # agree on what fits.
        return 4 + display_width(wc_truncate(name, 14)) + 2

    def build(start):
        cx, shown = 0, []
        for i in range(start, len(results)):
            iw = item_width(results[i][0])
            if cx + iw > avail_w and shown:
                break
            shown.append(i)
            cx += iw
        return shown

    shown = build(0)
    if sel not in shown:
        shown = build(sel)
    return shown


class FoundApps(NamedTuple):
    """What draw_preview() draws."""
    apps: list
    selected: int
    query: str = ""


def preview_item(state: LauncherState) -> NavItem | None:
    """What the preview shows during a search in place of whatever was
    selected before: the apps found. None if that is the workspace the
    launch goes to."""
    if state.shows_workspace:
        return None
    found = _results(state)
    selected = min(state.search_selected_index, max(len(found) - 1, 0))
    return NavItem(id="launcher:apps", rect=(0, 0, 0, 0), preview_data=FoundApps(found, selected, state.search_query))


MAX_NAME_WIDTH = 24  # a longer name doesn't get wider columns for all the others
MIN_DESCRIPTION_WIDTH = 10
SIDE_MARGIN = 2  # columns, on the screen that's about as much as one row
DENSE_ROWS = 12  # as many can be taken in without an empty row between them


def _names_width() -> int:
    """The longest name of all the apps there are, not only of those a
    search finds. So what is next to the names stays where it is while
    the user types."""
    return max((display_width(app[0]) for app in _get_apps()), default=1)


def _list_shape(w, h, count):
    """(columns, apps per column, margin at the sides) of a list of that
    many apps in a preview of this size."""
    room = max(h - 2, 1)
    # Around a name there is a column on both sides for the bar that marks
    # the selected one, and one more between two of those.
    narrowest = min(_names_width(), MAX_NAME_WIDTH) + 3
    for margin, per_column in (  # the first of these they all fit into
        (SIDE_MARGIN, max((room - 1) // 2, min(room - 2, DENSE_ROWS))),  # an empty row around each, or a few without
        (SIDE_MARGIN, room - 2),  # an empty row only around them all
        (0, room),
    ):
        fitting = (w - 2 - 2 * margin) // narrowest
        if min(fitting, per_column) > 0 and count <= fitting * per_column:
            break
    columns = max(min(-(-count // per_column), fitting), 1)
    return columns, max(min(-(-count // columns), per_column), 1), margin


def list_rows(state: LauncherState, preview_box) -> int:
    """LauncherState.list_rows for the box the preview has, None if it
    isn't in the layout."""
    if preview_box is None or min(preview_box[2:]) < 3:  # only a border, if that
        return 0
    return _list_shape(*preview_box[2:], len(_results(state)))[1]


def _shorten(text, width):
    return text if display_width(text) <= width else wc_truncate(text, width - 1).rstrip() + "…"


def _found_by(query, app) -> str:
    """The name or the term that makes the search find app."""
    reason = _reason(query, app, _get_terms().get(app, ()))
    return reason.text if reason is not None else app[0]  # None: uninstalled a moment ago


def _found_letters(query, text):
    """Which letters of text are the search."""
    match = _match(query, text)
    return range(match[1], match[1] + len(query)) if match is not None else ()


def _beside_the_name(query, app, width) -> list:
    """What app is, as [(text, which letters of it are the search)]. If
    neither that nor its name tells why it's found, the term that does
    comes after it, as long as there is room for both."""
    description, found_by = app_details(app).description, _found_by(query, app)
    shown, room = _shorten(description, width), width - display_width(found_by) - 3
    if found_by == app[0]:
        texts = [(shown, ())]
    elif _found_letters(query, shown) or room < min(display_width(description), MIN_DESCRIPTION_WIDTH):
        texts = [(shown, _found_letters(query, shown))]
    else:
        texts = [(_shorten(description, room), ()), (found_by, _found_letters(query, found_by))]
    return [(text, letters) for text, letters in texts if text]


def draw_preview(stdscr, box, found: FoundApps, theme) -> int:
    """Draw all apps that the search found, with the letters of the search in
    accent color.

    If all of them fit in one column, each has a description. If there are
    few, there is more space between them. If there are too many, this shows
    the page with the selected one.
    """
    x, y, w, h = box
    if min(w, h) < 3:
        return h
    columns, rows, margin = _list_shape(w, h, len(found.apps))
    column_w = (w - 2 - 2 * margin) // columns
    name_w = max(min(_names_width(), column_w - 3), 1)
    description_w = 0
    if len(found.apps) <= rows:
        name_w = min(name_w, max(MAX_NAME_WIDTH, column_w // 3))
        description_w = column_w - name_w - 5
    tallest = max(min(len(found.apps), rows), 1)
    # Empty rows between two apps, and above and below them all: the first that fit.
    between, above = next(
        (between, above) for between, above in ((2, 1), (1, 1), (0, 1), (0, 0))
        if tallest + (tallest - 1) * between + 2 * above <= h - 2
    )
    text_color, accent = theme.get("text", 0), theme.get("accent", 0)
    dim, bar = text_color | curses.A_DIM, theme.get("selected", 0) | curses.A_REVERSE | curses.A_BOLD

    def put(row, col, text, color, lit=(), lit_color=0):
        """lit: which letters get lit_color. Returns the column after text."""
        for is_lit, piece in groupby(enumerate(text), lambda letter: letter[0] in lit):
            piece = "".join(letter for _i, letter in piece)
            draw_width_safe(stdscr, row, col, wc_truncate(piece, x + w - 1 - col), lit_color if is_lit else color)
            col += display_width(piece)
        return col

    page = rows * columns
    first = found.selected // page * page
    for i, app in enumerate(found.apps[first:first + page]):
        column, row = divmod(i, rows)
        row, col = y + 1 + above + row * (1 + between), x + 2 + margin + column * column_w
        name_color, lit_color, description_color = text_color, accent | curses.A_BOLD, dim
        if first + i == found.selected:
            name_color, lit_color, description_color = bar, bar | curses.A_UNDERLINE, text_color
            put(row, col - 1, " " * (name_w + 2), bar)
        name, letters = app[0], ()
        if _found_by(found.query, app) == name:
            letters = _found_letters(found.query, name) or _loose_letters(found.query, name) or ()
        put(row, col, _shorten(name, name_w), name_color, letters, lit_color)
        if description_w >= MIN_DESCRIPTION_WIDTH:
            col += name_w + 3
            for text, letters in _beside_the_name(found.query, app, description_w):
                col = put(row, col, text, description_color, letters, accent) + 3

    before, after = first, len(found.apps) - first - page
    if before > 0:
        put(y, x + 6, f"↑ {before} more", dim)
    if after > 0:
        put(y + h - 1, x + 6, f"↓ {after} more", dim)
    return h


def _closed_hint(cfg, width) -> str:
    """How to open the launcher, as far as there is room to say it."""
    if cfg.vim_mode:
        return f"press {key_label(cfg.keybinds['insert'])} to launch apps…"
    hint = "start typing to launch apps, Space shows them all"
    if len(hint) > width or ord(" ") in cfg.keybinds.values():
        return "start typing to launch apps…"
    return hint


def _app_keys(keybinds) -> str:
    """The arrow keys, or whatever they are bound to."""
    arrows = {"Left": "←", "Up": "↑", "Down": "↓", "Right": "→"}
    labels = [key_label(keybinds[action]) for action in ("left", "up", "down", "right")]
    return "".join(arrows.get(label, label) for label in labels)


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme = ctx.theme or {}

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)
    draw_box_outline(stdscr, y, x, h, w, outer_color, title="Launcher")

    if not ctx.typing_mode:
        hint = _closed_hint(ctx.config, w - 2)
        hint_x = x + 1 + max((w - 2 - len(hint)) // 2, 0)
        hint_y = y + h // 2
        try:
            stdscr.addstr(hint_y, hint_x, wc_truncate(hint, max(w - 2, 0)), theme.get("text", 0) | curses.A_DIM)
        except curses.error:
            pass
        return

    query_row = y + 1
    avail_w = max(w - 4, 0)

    query_text = f"> {ctx.search_query}"
    try:
        # The user can type wide characters.
        stdscr.addstr(query_row, x + 2, wc_truncate(query_text, avail_w), theme.get("accent", 0) | curses.A_BOLD)
    except curses.error:
        pass

    results = filter_apps(ctx.search_query, _get_apps(), _get_terms(), ctx.launches)
    sel = min(ctx.search_selected_index, len(results) - 1) if results else None
    sel_app_id = results[sel][2] if sel is not None else None

    # This tells why the app opens there. If ctx.focus_id is not the
    # workspace of the rule, the user selected it with PgUp/PgDn, and the
    # rule does not apply.
    rule = ctx.wm_config.routing_rules.get(sel_app_id) if ctx.wm_config else None
    routing_hint = None
    if rule is not None and ctx.focus_id is not None and bare_workspace_id(rule) == bare_workspace_id(ctx.focus_id):
        routing_hint = f'Routing rule — ws "{ctx.focus_id}"'

    dim = theme.get("text", 0) | curses.A_DIM
    # At the right end of the search row, if there is space: the target, and
    # the keys that change it.
    hints = []
    if ctx.launcher_target_name is not None:
        keys = ctx.config.keybinds
        previous, following = key_label(keys["launcher_previous_workspace"]), key_label(keys["launcher_next_workspace"])
        hints = [(ctx.launcher_target_name, theme.get("accent", 0) | curses.A_BOLD), (f"[{previous}/{following}]", dim)]

    # The placement mode has its own row if the box is high enough. The text
    # about the rule is at the start of the same row. In a low box, both are
    # in the row of the search. See
    # CLAUDE/NOTES/design-decisions.md#launcher-placement-mode.
    if h > 4:
        items_row = y + 3
        options = ctx.launcher_placement_options or [ctx.launcher_placement_mode]
        _draw_placement_row(
            stdscr, y + 2, x, w, ctx.launcher_placement_mode, options,
            key_label(ctx.config.keybinds["tab"]), theme, prefix=routing_hint,
        )
    else:
        items_row = y + 2 if h > 3 else y + 1
        hints.append((f"[{placement_mode_display(ctx.launcher_placement_mode)}]", dim))
        if routing_hint is not None:
            hints.append((routing_hint, dim))

    query_w, room = display_width(wc_truncate(query_text, avail_w)), w
    for text, color in hints:
        text_x = _placement_hint_position(x, room, query_w, display_width(text))
        if text_x is None:
            continue
        try:
            stdscr.addstr(query_row, text_x, printable(text), color)
        except curses.error:
            pass
        room = text_x - x + 1

    if not results:
        try:
            stdscr.addstr(items_row, x + 2, "(no match)", theme.get("urgent", 0))
        except curses.error:
            pass
        return

    if ctx.launcher_list_rows:
        # The preview lists them all. Here is what Enter starts, and what
        # that is if the list has no room to say it, see draw_preview().
        if items_row == query_row:
            return
        name, cmd, _app_id = results[sel]
        description = app_details(results[sel]).description if len(results) > ctx.launcher_list_rows else ""
        cx = x + 2
        for text, color in (
            (f"[{_app_keys(ctx.config.keybinds)}] ", dim), (name, theme.get("selected", 0) | curses.A_BOLD),
            (f"   {description}" if description else "", theme.get("text", 0)), (f"   $ {cmd}", dim),
        ):
            text = wc_truncate(text, x + w - 2 - cx)
            draw_width_safe(stdscr, items_row, cx, text, color)
            cx += display_width(text)
        return

    shown = _build_window(results, sel, avail_w)

    cx = x + 2
    for i in shown:
        name, _cmd, _app_id = results[i]
        # A name can contain wide characters, so it is cut by columns, not
        # by characters.
        label = wc_truncate(name, 14)
        letter = (label.strip()[:1] or "?").upper()
        is_sel = (i == sel)
        badge_color = theme.get("selected", 0) if is_sel else theme.get("accent", 0)
        text_color = theme.get("selected", 0) if is_sel else theme.get("text", 0)
        draw_width_safe(stdscr, items_row, cx, f"[{letter}]", badge_color | curses.A_BOLD)
        draw_width_safe(stdscr, items_row, cx + 4, label, text_color)
        cx += 4 + display_width(label) + 2

    if shown and shown[-1] < len(results) - 1:
        remaining = f"+{len(results) - 1 - shown[-1]}"
        # Without the last digits it would be a wrong number, so it is not cut.
        if cx + len(remaining) < x + w:
            draw_width_safe(stdscr, items_row, cx, remaining, dim)


def nav_items(box, ctx, module_name) -> list[NavItem]:
    return []
