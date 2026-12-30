"""Launcher module: find .desktop apps by typing from anywhere, launch
the selected one on the workspace the sidebar marks for it
(ctx.focus_id). Meanwhile the preview lists all of those found, see
draw_preview(), or the launcher's own box a row of them if the layout
has no preview.

LauncherState and the functions below it are the typing-mode session
layer — what main.py's loop used to hold as five loose local variables
(typing_mode/search_query/search_selected_index/saved_selected_id/
saved_active_module) plus inline key-handling. Same "pure function over
an explicit value" style as resize_mode.py/help_mode.py: a dataclass is
just the state, every function here takes one and mutates it, main.py
still owns *when* to call them (and still owns active_module itself —
see enter_typing_mode's docstring for why that one field stays outside
this dataclass).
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


# The user's own first: the first file of a given name wins, and people
# override a system entry by putting a changed copy in their own dir.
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
# Extra search terms per app (Exec= program, GenericName=, Keywords=),
# keyed by the same (name, exec_command, app_id_hint) tuple _apps_cache
# holds. Kept beside the list rather than inside it so every consumer
# of get_apps()'s 3-tuple shape stays untouched.
_apps_terms = {}
# app -> AppDetails, for the same reason.
_apps_details = {}
# desktop_dirs_stamp() as of the last scan: _get_apps() rescans when it
# changes, so apps installed while tuicc keeps running show up without
# a restart. None = nothing scanned yet (or the cache was set by hand).
_apps_stamp = None


class AppDetails(NamedTuple):
    """What else a .desktop file says about starting its app."""
    desktop_id: str               # the file's own name
    in_terminal: bool = False     # Terminal=true: no window of its own, see terminal.py
    directory: str | None = None  # Path=: where it wants to be started
    description: str = ""         # GenericName=, else Comment=


def desktop_dirs_stamp():
    """Cheap change detector for DESKTOP_DIRS: one stat per directory.
    Resolved path + inode + mtime, not mtime alone: on NixOS these dirs
    are symlinks into /nix/store, where every mtime is the epoch, so a
    new generation only shows up as a different resolved path.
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
    """Basename of the program an Exec= line actually runs, skipping an
    `env VAR=value ...` prefix — "nautilus" for "nautilus --new-window",
    which is what people type even though Name= says "Files".
    """
    for token in exec_cmd.split():
        if token == "env" or "=" in token:
            continue
        return os.path.basename(token)
    return ""


def _scan_desktop_entries():
    """scan_desktop_apps()'s list plus what doesn't fit in it, as (apps,
    terms, details) — terms maps an app tuple to its Exec= program,
    GenericName= and Keywords= entries, details to what _apps_details
    holds.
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
    """Scan DESKTOP_DIRS for .desktop files, return a sorted list of
    (name, exec_command, app_id_hint) tuples. Skipped are entries that
    say so themselves (NoDisplay=, Hidden=, a TryExec= program that isn't
    installed) and ones without a usable Name=/Exec=. app_id_hint is
    StartupWMClass= when set, else the file's
    basename — used by pending_moves.py's app_id tier as a fallback
    match signal for apps whose spawned pid never matches any window's
    (a single-instance app asking an already-running instance to open
    a window, then exiting itself).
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
    """What app's windows may be called. StartupWMClass= is meant for
    X11. A Wayland app_id is supposed to be the .desktop file's own name,
    and the two needn't be alike (VSCodium: "VSCodium", "codium")."""
    return {app[2], app_details(app).desktop_id}


def app_of_window(app_id: str):
    """The app whose windows are called app_id, None if there is none.
    One that runs in a terminal isn't: that window is the terminal's.

    A saved layout may be older than the app. Obsidian's windows have
    been md.Obsidian and md.obsidian.Obsidian, so the last word will do
    if only one app has it."""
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
    """Public accessor for the same cached (name, exec_command,
    app_id_hint) list _get_apps() already maintains for this module's
    own fuzzy search — sysmon.py's own _friendly_app_name() reuses this
    (a real window's app_id -> its .desktop entry's own display name)
    rather than re-scanning DESKTOP_DIRS itself or keeping a second,
    separate cache. Every other cross-module call in this codebase goes
    through a public function (sessions_mode.is_expanded(), etc.), not
    another module's own underscore-prefixed internals — this exists so
    that convention holds here too.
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

# The ways a search finds an app, as (group, place in it). What the best
# group finds is shown, the other groups are for when it finds nothing.
# One or two letters are inside of nearly every name, so for them it's
# mostly the starts of words that count.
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
    """The apps query finds, best ones first. launches says how often each
    was started, by AppDetails.desktop_id.

    How they are found comes first (by a name typed in full, else see
    _WAYS), or a much used app would be in the way of every other one.
    Among equal ones the app that's started more often wins, then the one
    with the search further in front in its name. Where nothing makes a
    difference, they stay as they are in apps: in alphabetical order.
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
    """typing_mode/search_query/search_selected_index are the live
    editing fields, reset on every entry/exit. saved_selected_id/
    saved_active_module sit at their None default whenever typing_mode
    is False — enter_typing_mode populates them, exit_typing_mode never
    touches them, so the caller (main.py) can read them right after to
    restore selected_id/active_module, same as it does after a
    successful confirm.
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
    # Where a rule in the WM's config sends the selected app (GitHub issue
    # #9). Kept apart from focus_id, which is what the user chose and what
    # stays: written there, one app's rule would send every app launched
    # later to the same workspace.
    rule_target: str | None = None
    # The launcher's own placement-mode picker (CLAUDE/NOTES/
    # design-decisions.md#launcher-placement-mode) — "tiled" (default,
    # today's exact behavior), "stack_new"/"tab_new" (group with
    # whatever's already on the target workspace), an existing group's
    # own label ("S1"/"T1"/... — Provider.list_container_groups()'s own
    # shape), or "floating". Cycled by Tab/Shift+Tab in main.py's
    # handle_launcher() (inert during typing otherwise), and set to
    # chosen_mode()'s answer when typing starts and every time the target
    # changes.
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
    """The (name, exec_command, app_id_hint) of the currently selected
    search result, or None if there are no results. Spawning it and
    getting it onto the right workspace is main.py's job — it needs to
    snapshot window ids before launching, which is loop-level state this
    module deliberately doesn't have. app_id_hint (see scan_desktop_apps)
    is what pending_moves.py recognizes the app's window by when its
    process doesn't say where it comes from.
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
    """The full, ordered placement-mode cycle for a target region whose
    current existing groups are `groups` (Provider.list_container_groups()'s
    own shape) — tiled, then "start a new stack/tab here", then one
    entry per EXISTING group by its own label (S1/S2/T1/...), then
    floating. Rafi's own example ordering, verbatim: "tiled, stacked,
    tabbed, into S1, into S2, into T1, into T2, floating".
    """
    return ["tiled", "stack_new", "tab_new"] + [g["label"] for g in groups] + ["floating"]


def default_placement_mode(groups: list[dict]) -> str:
    """The natural starting choice for a target region: its own FIRST
    existing group if it has one (you just made a stack — you probably
    want to keep adding to it), else plain "tiled" (today's exact
    behavior, unchanged when nothing's grouped yet).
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
    """Draws "[Tab] [● Tiled] [○ Stacked] [○ into S1] [○ Tabbed]
    [○ Floating]" on row — one entry per item in options
    (placement_mode_options()'s own live-computed order, including any
    real existing group for the current target region, not just the 4
    fixed modes) — one addstr call per differently-colored piece
    (curses can't mix colors within a single addstr string): the
    active entry's own bracket group lit in accent/bold with a filled
    ● dot, every other stays dim with a hollow ○, same ●/○ "is this
    the current state" convention modules/connectivity.py's own header
    legend already established. Stops drawing once a piece would cross
    the box's own inner right edge, same "truncate the row, don't
    overflow into whatever's next door" discipline the rest of this
    codebase applies — never raises past that; a curses.error on any
    individual write (a genuinely too-narrow terminal) is swallowed
    the same way every other draw call in this module already does.

    prefix (default None): the routing-rule hint, drawn first — asked
    for live, once it became clear a real box has plenty of spare
    WIDTH on this exact row even when it's genuinely short on HEIGHT
    ("druhý řádek je uplně prázdný" — the row this already draws on
    sat mostly empty) — sharing the row horizontally needs no extra
    row at all, unlike the earlier (rejected) attempt to literally
    replace this row's own content with the rule's.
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
    """Where draw() should put the placement-mode hint text (e.g.
    "[stacked]") on the launcher's own query row, right-aligned
    against the box's own inner right edge — or None if there isn't
    room without it overlapping the search query text itself. The
    query always wins that fight (a search in progress is the more
    important thing on that row) — this returns None rather than some
    truncated, half-legible mode label crammed in wherever it fits.
    """
    right_edge = box_x + box_w - 2
    mode_x = right_edge - mode_width
    query_end = box_x + 2 + query_width
    if mode_x <= query_end + 1:
        return None
    return mode_x


def enter_typing_mode(state: LauncherState, selected_id, active_module, initial_query="") -> None:
    """Saves the pre-typing selection so handle_typing_key's Escape/
    Backspace-to-empty exit (or a successful confirm) can restore it
    later. Deliberately does NOT set active_module itself — main.py
    still does `active_module = "launcher"` right next to this call,
    same asymmetry resize_mode.enter_box_editing has for active_module
    (this dataclass owns everything about the typing session except
    the one field that's genuinely main.py's own loop variable).
    """
    state.saved_selected_id = selected_id
    state.saved_active_module = active_module
    state.typing_mode = True
    _search_for(state, initial_query)
    _forget_choices(state)


def exit_typing_mode(state: LauncherState) -> None:
    """Leaves typing mode, resetting the editable fields. saved_* are
    left untouched — the caller reads them right after this call to
    restore selected_id/active_module, then moves on.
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
    """Which of the found apps an arrow leads to from index, None if key
    isn't an arrow. The list fills one column of rows apps after the
    other. Up/Down follow it, Left/Right go to the same row of the column
    next to it, and at the ends all of them go round."""
    if key in (keybinds["up"], keybinds["down"]):
        same_line = range(found)
    elif key in (keybinds["left"], keybinds["right"]):
        same_line = range(index % rows, found, rows)
    else:
        return None
    step = 1 if key in (keybinds["down"], keybinds["right"]) else -1
    return same_line[(same_line.index(index) + step) % len(same_line)] if found else 0


def handle_typing_key(state: LauncherState, key, cfg) -> bool:
    """Mutates state for the launcher's typing-mode editing keys
    (Escape, Backspace, arrows, printable characters). Does NOT
    handle the confirm key — resolving and launching a command needs
    main.py's loop state this module deliberately doesn't have, same
    reasoning as resolve_selected(). Returns still_claiming (True
    unless this call just exited typing mode) — CLAUDE/VISION.md's R2
    input_claim shape; main.py's dispatch reads this directly rather
    than re-checking state.typing_mode afterward.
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
    """Which result indices fit in avail_w, starting from 0 — unless
    the selected index doesn't fit in that window, in which case the
    window is recomputed to start right on it (snap scrolling, no
    offset to track between frames).
    """
    def item_width(name):
        # Matches draw()'s own label/cx computation below exactly — a
        # wide/CJK app name has to be measured the same way in both
        # places, or this window-fit decision and what actually gets
        # drawn could disagree.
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
    """Every app the search finds, with the letters lit that it's found
    by. If they fit into one column, it says next to them what each of
    them is. The fewer there are, the more space between them. If they
    don't all fit, this is the page with the selected one."""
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
        # search_query is real, user-typed text — unlike most other
        # payloads in this codebase, it can genuinely contain wide/CJK
        # characters (a non-Latin-script app search), so this one isn't
        # just defensive hygiene the way the static-label sites are.
        stdscr.addstr(query_row, x + 2, wc_truncate(query_text, avail_w), theme.get("accent", 0) | curses.A_BOLD)
    except curses.error:
        pass

    results = filter_apps(ctx.search_query, _get_apps(), _get_terms(), ctx.launches)
    sel = min(ctx.search_selected_index, len(results) - 1) if results else None
    sel_app_id = results[sel][2] if sel is not None else None

    # GitHub issue #9's routing-rule follow-on: says why the launch goes
    # there. ctx.focus_id, by the time draw() runs this frame, already
    # reflects whatever main.py's handle_launcher() just decided. If that
    # is another workspace than the rule's, the user picked it with
    # PgUp/PgDn and the rule has no say in it.
    rule = ctx.wm_config.routing_rules.get(sel_app_id) if ctx.wm_config else None
    routing_hint = None
    if rule is not None and ctx.focus_id is not None and bare_workspace_id(rule) == bare_workspace_id(ctx.focus_id):
        routing_hint = f'Routing rule — ws "{ctx.focus_id}"'

    dim = theme.get("text", 0) | curses.A_DIM
    # At the right end of the search's own row, from right to left, each
    # if the search leaves room for it: where the launch goes, and which
    # keys change that.
    hints = []
    if ctx.launcher_target_name is not None:
        keys = ctx.config.keybinds
        previous, following = key_label(keys["launcher_previous_workspace"]), key_label(keys["launcher_next_workspace"])
        hints = [(ctx.launcher_target_name, theme.get("accent", 0) | curses.A_BOLD), (f"[{previous}/{following}]", dim)]

    # Placement-mode row (CLAUDE/NOTES/design-decisions.md
    # #launcher-placement-mode) — its own dedicated row, right under
    # the query, whenever the box is tall enough to spare one. The
    # routing-rule hint shares this SAME row, prefixed on the left: it
    # has plenty of spare WIDTH even on a box that's short on HEIGHT. In
    # a box too low for the row, both go next to the hints above.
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
        # .desktop app names can genuinely contain wide/CJK characters
        # or emoji — a 14-CODEPOINT slice could measure well past 14
        # real columns, throwing off every following item's position on
        # this row (see cx's own advance below).
        label = wc_truncate(name, 14)
        letter = (label.strip()[:1] or "?").upper()
        is_sel = (i == sel)
        badge_color = theme.get("selected", 0) if is_sel else theme.get("accent", 0)
        text_color = theme.get("selected", 0) if is_sel else theme.get("text", 0)
        draw_width_safe(stdscr, items_row, cx, f"[{letter}]", badge_color | curses.A_BOLD)
        draw_width_safe(stdscr, items_row, cx + 4, label, text_color)
        cx += 4 + display_width(label) + 2

    if shown and shown[-1] < len(results) - 1:
        remaining = len(results) - 1 - shown[-1]
        try:
            stdscr.addstr(items_row, cx, f"+{remaining}", theme.get("text", 0) | curses.A_DIM)
        except curses.error:
            pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    return []
