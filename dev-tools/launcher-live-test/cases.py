"""What is tested. A case gets a window manager without a single window,
does what a user would do and returns what was wrong with the result, []
if nothing was. The names in CASES are what --only filters by.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

import apps
import saved_layouts
from isolated_wm import ROUTED_WORKSPACE, SECOND_SCREEN_WORKSPACE, SELF_APP_ID, WORKSPACES
from session import (
    MODES, Problem, Session, arrangement, check_tuicc, check_window, groups_on, is_floating, is_visible_tuicc, name_of, picture,
)

HOME = 1  # tuicc's own workspace


@dataclass(frozen=True)
class Case:
    run: Callable[[Session], list[str]]
    screens: int = 1
    fullscreen: bool = True


CASES: dict[str, Case] = {}


# ---------- before a launch

def build(session: Session, workspace: int, layout: str) -> None:
    """Fills a workspace, as described in LAYOUTS."""
    session.go_to(workspace)

    def group(window, kind):
        session.wm_command(f"[con_id={window}] split vertical")
        session.wm_command(f"[con_id={window}] layout {kind}")

    def to_the_right_edge(window):
        for _ in range(6):
            if session.tree().find_by_id(window).parent.type == "workspace":
                return
            session.wm_command(f"[con_id={window}] move right")

    if layout in ("one", "two", "four"):
        for number in range({"one": 1, "two": 2, "four": 4}[layout]):
            session.open_window(f"w{number}")
    elif layout in ("stack", "tabs"):
        first = session.open_window("w0")
        session.wm_command(f"[con_id={first}] layout {'stacking' if layout == 'stack' else 'tabbed'}")
        session.open_window("w1")
    elif layout == "mixed":
        _, in_stack, in_tabs = (session.open_window(f"w{number}") for number in range(3))
        for window, kind in ((in_stack, "stacking"), (in_tabs, "tabbed")):
            to_the_right_edge(window)
            group(window, kind)
        for window in (in_tabs, in_stack):
            session.wm_command(f"[con_id={window}] focus")
            session.open_window("w3")
    elif layout == "deep":
        session.open_window("w0")
        upper, lower = session.open_window("w1"), None
        session.wm_command(f"[con_id={upper}] split vertical")
        lower = session.open_window("w2")
        group(lower, "stacking")
        session.open_window("w3")
    time.sleep(0.2)


LAYOUTS = {
    "empty": "nothing",
    "one": "one window",
    "two": "two windows",
    "four": "four windows, however the WM (or autotiling) arranges them",
    "stack": "a stack of two",
    "tabs": "two tabs",
    "mixed": "a window, a stack of two and two tabs, with the last focus in the stack",
    "deep": "a window, and next to it another one above a stack of two",
}


def prepare(session: Session, layouts: dict[int, str]) -> tuple[set[int], dict]:
    """Builds the layouts and starts tuicc. Returns the windows that are
    there now and how they are arranged on each workspace."""
    apps.install(session)
    session.wm_command(f"exec {apps.running_copy(session)}")
    for workspace, layout in layouts.items():
        build(session, workspace, layout)
    session.go_to(HOME)
    session.write_config(session.wm.fullscreen)
    session.start_tuicc()
    tree = session.tree()
    known = {w.id for w in session.windows(tree)}
    return known, {w.num: arrangement(w, set()) for w in tree.workspaces() if arrangement(w, set()) is not None}


def step_out(session: Session, workspace: int, opened: set[int], how: str | None = None) -> list[str]:
    """Leaves tuicc for workspace: one of the windows just opened there
    has to have the focus, at once and without tuicc's help."""
    how = how or ("toggle-key" if workspace == HOME else "wm-key")
    if how == "toggle-key":
        session.toggle_tuicc()
    elif how == "wm-key":
        session.go_to(workspace)
    elif how == "escape":
        session.press("escape", pause=0)
    elif how == "sidebar":
        for number in range(HOME + 1, workspace + 1):
            session.press("down", pause=0)
            session.wait_for(lambda: session.previews(number), 5, f"workspace {number} to be selected")
        session.press("enter", pause=0)

    def outside():
        focused = session.tree().find_focused()
        there = focused.workspace() is not None and focused.workspace().num == workspace
        return focused if there and name_of(focused) != SELF_APP_ID else None

    focused = session.wait_for(outside, 5, f"the focus to be outside of tuicc on workspace {workspace}")
    time.sleep(0.4)
    later = session.tree().find_focused()
    return [f"after the {how} the focus is on {name_of(con)}, not on what was just opened"
            for con in {focused.id: focused, later.id: later}.values() if con.id not in opened]


# ---------- where the window goes

def place(layout: str, workspace: int, mode: str, session: Session) -> list[str]:
    known, before = prepare(session, {workspace: layout})
    group = None if mode in MODES else groups_on(session.workspace(workspace))[mode]
    session.launch("zzsimple", workspace, mode)
    new, _ = session.watch(known, bool, 9)
    if not new:
        return ["no window came"]
    opened = {new[0].id}
    return (check_tuicc(session) + step_out(session, workspace, opened)
            + check_window(session, new[0].id, workspace, mode, launched=opened, group=group, before=before))


for layout in LAYOUTS:
    for workspace in (3, HOME):
        for mode in [*MODES, *{"stack": ["S1"], "tabs": ["T1"], "mixed": ["S1", "T1"]}.get(layout, [])]:
            CASES[f"place/{layout}/{'own' if workspace == HOME else 'other'}/{mode}"] = Case(partial(place, layout, workspace, mode))
for layout in ("empty", "one", "stack"):
    for mode in MODES:
        CASES[f"place/{layout}/second-screen/{mode}"] = Case(partial(place, layout, SECOND_SCREEN_WORKSPACE, mode), screens=2)


def mode_first(mode: str, workspaces: tuple[int, ...], session: Session) -> list[str]:
    """The mode is picked before the workspace and holds. Only a group is
    left behind with its own workspace: elsewhere it's what tuicc offers
    there by itself, here the first stack."""
    known, before = prepare(session, {HOME: "mixed", 3: "stack"})
    session.search("zzsimple")
    session.pick_mode(mode)
    for workspace in workspaces:
        session.pick_workspace(workspace)
    session.press("enter", pause=0)
    if mode not in MODES and workspace != HOME:
        mode = "S1"
    group = None if mode in MODES else groups_on(session.workspace(workspace))[mode]
    new, _ = session.watch(known, bool, 9)
    if not new:
        return ["no window came"]
    opened = {new[0].id}
    return (check_tuicc(session) + step_out(session, workspace, opened)
            + check_window(session, new[0].id, workspace, mode, launched=opened, group=group, before=before))


for mode in (*MODES, "T1"):
    CASES[f"place/mode-first/{mode}"] = Case(partial(mode_first, mode, (3,)))
CASES["place/mode-first/T1-and-back"] = Case(partial(mode_first, "T1", (3, HOME)))


# ---------- whatever way the app opens it

def open_app(kind: str, mode: str, session: Session) -> list[str]:
    app = apps.APPS[kind]
    known, before = prepare(session, {3: "one"})
    session.launch(app.search, 3, mode)

    def there(new):
        named = [w for w in new if name_of(w) == app.window]
        return len(named) == app.windows and all(w.workspace() is not None and w.workspace().num == 3 for w in named)

    new, _ = session.watch(known, there, app.seconds, settle=1.2)
    named = [w for w in new if name_of(w) == app.window]
    if len(named) != app.windows:
        return [f"{len(named)} window(s) called {app.window}, not {app.windows}; there is {[name_of(w) for w in new]}"]
    if app.wm_floats and mode == "tiled":
        mode = "floating"
    spot = app.spot_on_i3 if session.wm.kind == "i3" and app.spot_on_i3 else app.spot
    launched = {w.id for w in new}
    return check_tuicc(session) + step_out(session, 3, launched) + [
        problem for w in named
        for problem in check_window(session, w.id, 3, mode, launched=launched, spot=spot, before=before)
    ]


for kind in ("simple", "other-name", "slow", "in-terminal", "fast-parent", "detached", "no-trace", "no-trace-parent-stays",
             "running-copy", "running-copy-other-name", "updater", "updater-stays", "splash", "with-dialog", "no-trace-two-windows",
             "x11", "wants-focus", "floated-by-wm", "fixed-size", "large-minimum"):
    for mode in ("tiled", "stacked", "floating"):
        CASES[f"app/{kind}/{mode}"] = Case(partial(open_app, kind, mode))


def check_next_target(session: Session, workspace: int) -> list[str]:
    """Where the next app would go, one that no rule is about."""
    session.search("zzsimple")
    target = session.wait_for(session.shown_target, 5, "the launch target")
    return [] if target == workspace else [f"the next launch would go to workspace {target}, not {workspace}"]


def open_routed(workspace: int, session: Session) -> list[str]:
    """An app the WM's own config sends to a workspace: tuicc aims there
    by itself, and another one picked by hand wins over the rule. Only
    the picked one is still the target afterwards."""
    known, before = prepare(session, {3: "one", ROUTED_WORKSPACE: "one"})
    session.type(apps.APPS["routed"].search)
    session.wait_for(session.shown_target, 5, "the launch target")
    if session.shown_target() != ROUTED_WORKSPACE:
        return [f"tuicc aims at workspace {session.shown_target()}, not {ROUTED_WORKSPACE}"]
    session.launch("", workspace, "stacked")
    new, _ = session.watch(known, lambda new: new and new[0].workspace().num == workspace, 6, settle=1.5)
    if not new:
        return ["no window came"]
    wrong = check_window(session, new[0].id, workspace, "stacked", launched={new[0].id}, before=before) + check_tuicc(session)
    return wrong + check_next_target(session, HOME if workspace == ROUTED_WORKSPACE else workspace)


def cancel_routed(session: Session) -> list[str]:
    """The same app, looked up and then not launched."""
    prepare(session, {ROUTED_WORKSPACE: "one"})
    session.type(apps.APPS["routed"].search)
    session.wait_for(lambda: session.shown_target() == ROUTED_WORKSPACE, 5, "the rule's workspace as the launch target")
    session.press("escape")
    session.wait_for(lambda: session.shown_target() is None, 5, "the search to close")
    return check_next_target(session, HOME)


def pick_early(kind: str, session: Session) -> list[str]:
    """The workspace is picked while the name is half typed and another
    app is the first result. It's the target for whatever is typed after
    that, an app with a rule of its own included."""
    app = apps.APPS[kind]
    known, before = prepare(session, {3: "one", ROUTED_WORKSPACE: "one"})
    session.type(app.search[:2], pause=0)
    session.wait_for(lambda: session.shown_search() == app.search[:2], 5, "half of the search")
    session.press("page_down", "page_down", pause=0)
    session.wait_for(lambda: session.shown_target() == 3, 5, "workspace 3 as the launch target")
    session.type(app.search[2:], pause=0)
    session.wait_for(lambda: session.shown_search() == app.search, 5, "the whole search")
    session.press("enter")
    new, _ = session.watch(known, lambda new: new and new[0].workspace().num == 3, app.seconds, settle=1.5)
    if [name_of(w) for w in new] != [app.window]:
        return [f"there is {[name_of(w) for w in new]}, not {app.window}"]
    wrong = check_window(session, new[0].id, 3, "tiled", launched={new[0].id}, before=before) + check_tuicc(session)
    return wrong + check_next_target(session, 3)


def open_parked(session: Session) -> list[str]:
    """An app the WM's own config sends to the scratchpad. It stays the
    WM's, also when it's brought up."""
    known, _ = prepare(session, {3: "one"})
    session.launch(apps.APPS["parked"].search, 3, "tiled")
    session.watch(known, bool, 5, settle=1)
    session.wm_command(f'[{session.criterion}="zzparked"] scratchpad show')
    [window], _ = session.watch(known, lambda new: False, 1.5)
    if window.workspace().num != HOME or not is_floating(window):
        return ["tuicc took it out of the scratchpad"]
    return []


def like_the_parked_one(session: Session) -> list[str]:
    """An app of which there is already a window in the scratchpad,
    brought up while the new one starts."""
    prepare(session, {3: "one"})
    first = session.open_window("zzdelayed")
    session.wm_command(f"[con_id={first}] move scratchpad")
    session.wm_command(f'[{session.criterion}="{SELF_APP_ID}"] focus')
    known = {w.id for w in session.windows()}
    session.launch("zzdelayed", 3, "stacked")
    session.wm_command(f"[con_id={first}] scratchpad show")
    new, _ = session.watch(known, bool, 6)
    if not new:
        return ["no window came"]
    wrong = check_window(session, new[0].id, 3, "stacked", launched={new[0].id})
    first = session.tree().find_by_id(first)
    if first.workspace().num != HOME or not is_floating(first):
        wrong.append("the other window was taken out of the scratchpad")
    return wrong


CASES["app/routed/by-the-rule"] = Case(partial(open_routed, ROUTED_WORKSPACE))
CASES["app/routed/overridden"] = Case(partial(open_routed, 3))
CASES["app/routed/cancelled"] = Case(cancel_routed)
CASES["app/routed/picked-early"] = Case(partial(pick_early, "routed"))
CASES["app/simple/picked-early"] = Case(partial(pick_early, "simple"))
CASES["app/parked/by-the-rule"] = Case(open_parked)
CASES["app/parked/another-one"] = Case(like_the_parked_one)


# ---------- several at once

def queue(steps: list[tuple[str, int, str]], session: Session) -> list[str]:
    """Launches without waiting for one to finish before the next."""
    known, _ = prepare(session, {workspace: "one" for _, workspace, _ in steps})
    for kind, workspace, mode in steps:
        session.launch(apps.APPS[kind].search, workspace, mode)
    new, _ = session.watch(known, lambda found: len(found) >= len(steps), 9, settle=2)
    wrong = check_tuicc(session)
    left = {w.id: w for w in session.windows() if w.id not in known}
    launched = set(left)
    for kind, workspace, mode in steps:
        app = apps.APPS[kind]
        window = next((w for w in left.values() if name_of(w) == app.window and w.workspace().num == workspace), None)
        if window is None:
            wrong.append(f"{kind} isn't on workspace {workspace}")
            continue
        del left[window.id]
        wrong += [f"{kind}: {problem}" for problem in check_window(session, window.id, workspace, mode, launched=launched, spot=app.spot)]
        if mode in ("stacked", "tabbed") and len(session.tree().find_by_id(window.id).parent.nodes) != 1:
            wrong.append(f"{kind}: another launch got into its group")
    return wrong


CASES |= {
    "queue/different-apps": Case(partial(queue, [("simple", 3, "tiled"), ("other-name", 4, "stacked"), ("floated-by-wm", 5, "floating")])),
    "queue/same-app": Case(partial(queue, [("simple", 3, "tiled"), ("simple", 4, "tabbed"), ("simple", 5, "floating")])),
    "queue/running-copy": Case(partial(queue, [("running-copy", 3, "tiled"), ("running-copy", 4, "stacked"), ("running-copy", 5, "tiled")])),
    "queue/one-workspace": Case(partial(queue, [
        ("simple", 3, "stacked"), ("other-name", 3, "tabbed"), ("floated-by-wm", 3, "floating"), ("running-copy", 3, "tiled")])),
}


# ---------- what the user does meanwhile

def leave(where: str, session: Session) -> list[str]:
    """Hides tuicc or goes to another workspace while the app starts."""
    known, _ = prepare(session, {3: "one", 4: "one"})
    session.launch("zzdelayed", 3, "stacked")
    time.sleep(0.4)
    there = {"hide": HOME, "to-target": 3, "elsewhere": 4}[where]
    if where == "hide":
        session.toggle_tuicc()
    else:
        session.go_to(there)
    new, _ = session.watch(known, bool, 8, settle=1.5)
    if not new:
        return ["no window came"]
    wrong = check_window(session, new[0].id, 3, "stacked", launched={new[0].id})
    if where == "hide" and is_visible_tuicc(session.tuicc_window()):
        wrong.append("tuicc came back up by itself")
    here = next(w for w in session.conn.get_workspaces() if w.focused)
    if here.num != there:
        wrong.append(f"the user was taken from workspace {there} to {here.num}")
    if where == "to-target" and session.tree().find_focused().id != new[0].id:
        wrong.append("the window opened in front of the user without the focus")
    return wrong


def hide_over_unknown_window(session: Session) -> list[str]:
    """Hides tuicc while the app's window is there, but tuicc can't tell
    yet that it is the one."""
    known, _ = prepare(session, {3: "one"})
    session.launch("zzlinger", HOME, "tiled")
    session.watch(known, bool, 5, settle=0.3)
    session.toggle_tuicc()
    session.watch(known, lambda new: False, 7)
    return ["tuicc came back up by itself"] if is_visible_tuicc(session.tuicc_window()) else []


def summon_again(session: Session) -> list[str]:
    known, _ = prepare(session, {3: "one"})
    session.launch("zzdelayed", 3, "tiled")
    time.sleep(0.3)
    session.toggle_tuicc()
    time.sleep(0.5)
    session.toggle_tuicc()
    new, _ = session.watch(known, bool, 8)
    if not new:
        return ["no window came"]
    return check_window(session, new[0].id, 3, "tiled", launched={new[0].id}) + check_tuicc(session)


def type_on(first: str, workspace: int, session: Session) -> list[str]:
    """Types the next search while the first app's window opens."""
    known, _ = prepare(session, {3: "one"})
    session.launch(apps.APPS[first].search, workspace, "tiled")
    search = "zzsimple"
    for letter in search:
        session.type(letter, pause=0.35 if first == "delayed" else 0.12)
    time.sleep(0.6)
    wrong = [] if session.shown_search() == search else [f"the search is {session.shown_search()!r}, not {search!r}"]
    session.press("enter")
    new, unfocused = session.watch(known, lambda found: len(found) >= 2, 6)
    if "zzsimple" not in [name_of(w) for w in new]:
        wrong.append("the second app didn't start")
    if unfocused > 0.3:
        wrong.append(f"tuicc was without the focus for {unfocused:.1f} s")
    return wrong + check_tuicc(session)


def keep_focus(kind: str, session: Session) -> list[str]:
    """A window that opens right under tuicc must not get what is typed."""
    known, _ = prepare(session, {HOME: "one"})
    app = apps.APPS[kind]
    session.launch(app.search, HOME, "tiled")
    new, unfocused = session.watch(known, bool, app.seconds, settle=2)
    if not new:
        return ["no window came"]
    return check_tuicc(session) + ([f"tuicc was without the focus for {unfocused:.1f} s"] if unfocused > 0.3 else [])


def summoned_elsewhere(after_launch: bool, session: Session) -> list[str]:
    """Selects a workspace, hides tuicc, summons it on another one: the
    next launch belongs there, not where the selection was."""
    known, _ = prepare(session, {3: "one", 4: "one"})
    if after_launch:
        session.launch("zzsimple", HOME, "tiled")
        session.watch(known, bool, 5, settle=0.5)
    session.press("down")
    # On a busy computer the key may otherwise arrive only after the summon.
    session.wait_for(lambda: re.search(r"WS II\b", session.screen()), 5, "workspace 2 to be selected")
    session.toggle_tuicc()
    session.go_to(4)
    session.toggle_tuicc()
    time.sleep(0.5)
    session.type("zzsimple")
    target = session.wait_for(session.shown_target, 5, "the launch target")
    return [] if target == 4 else [f"tuicc aims at workspace {target}, not 4"]


def open_and_step_out(how: str, workspace: int, session: Session) -> list[str]:
    known, _ = prepare(session, {workspace: "mixed"})
    session.launch("zzsimple", workspace, "tiled")
    new, _ = session.watch(known, bool, 6)
    if not new:
        return ["no window came"]
    return check_tuicc(session) + step_out(session, workspace, {new[0].id}, how)


def open_here_and_there(session: Session) -> list[str]:
    """Two apps here and then one on another workspace: the second one is
    what the user goes on with here, the third one there."""
    known, _ = prepare(session, {HOME: "two", 3: "two"})
    opened = {}
    for search, workspace in (("zzsimple", HOME), ("zzcopy", HOME), ("zzforks", 3)):
        session.launch(search, workspace, "tiled")
        new, _ = session.watch(known, bool, 11)
        if not new:
            return [f"no window came for {search}"]
        opened[workspace] = new[0].id
        known.add(new[0].id)
    return check_tuicc(session) + step_out(session, HOME, {opened[HOME]}) + step_out(session, 3, {opened[3]}, "wm-key")


def open_elsewhere_and_stay(session: Session) -> list[str]:
    """What opens on another workspace changes nothing here: the user
    comes back to the window they came from."""
    known, _ = prepare(session, {HOME: "deep", 3: "one"})
    came_from = next(w.id for w in session.windows() if name_of(w) == "w3")
    session.launch("zzsimple", 3, "tiled")
    new, _ = session.watch(known, bool, 6)
    if not new:
        return ["no window came"]
    wrong = check_tuicc(session) + step_out(session, HOME, {came_from}, "escape")
    session.toggle_tuicc()
    time.sleep(0.5)
    return wrong + step_out(session, HOME, {came_from}, "toggle-key")


def use_another_window(session: Session) -> list[str]:
    """Once the user has gone on with another window, that's the one they
    come back to."""
    known, _ = prepare(session, {HOME: "two"})
    session.launch("zzsimple", HOME, "tiled")
    new, _ = session.watch(known, bool, 6)
    if not new:
        return ["no window came"]
    wrong = step_out(session, HOME, {new[0].id})
    other = next(iter(known))
    session.wm_command(f"[con_id={other}] focus")
    session.toggle_tuicc()
    time.sleep(0.5)
    return wrong + step_out(session, HOME, {other})


def two_tuiccs(first_is_hidden: bool, session: Session) -> list[str]:
    """Each knows its own window, so Escape hides the one it is pressed
    in. Two of them run after pressing the toggle key twice, for example."""
    prepare(session, {})
    first = session.tuicc_window()
    if first_is_hidden:
        session.press("escape")
        session.wait_for(lambda: not is_visible_tuicc(session.tuicc_window()), 5, "the first tuicc to hide")
    session.start_tuicc()
    session.press("escape")
    time.sleep(0.5)
    wrong = []
    for tuicc in session.tuicc_windows():
        name, hidden = ("the first", first_is_hidden) if tuicc.id == first.id else ("the second", True)
        if len(tuicc.marks) != 1:
            wrong.append(f"{name} has {len(tuicc.marks)} marks")
        if is_visible_tuicc(tuicc) == hidden:
            wrong.append(f"{name} is {'still there' if hidden else 'hidden'} after Escape in the second")
    return wrong


for fullscreen in (True, False):
    look = "fullscreen" if fullscreen else "window"
    for name, run in {
        "hide": partial(leave, "hide"),
        "go-to-target": partial(leave, "to-target"),
        "go-elsewhere": partial(leave, "elsewhere"),
        "hide-over-unknown-window": hide_over_unknown_window,
        "summon-again": summon_again,
        "summoned-elsewhere": partial(summoned_elsewhere, False),
        "summoned-elsewhere-after-a-launch": partial(summoned_elsewhere, True),
        "type-on": partial(type_on, "running-copy", 3),
        "type-on-same-workspace": partial(type_on, "delayed", HOME),
        "keep-focus": partial(keep_focus, "simple"),
        "keep-focus-running-copy": partial(keep_focus, "running-copy"),
        "keep-focus-unknown-window": partial(keep_focus, "no-trace-parent-stays"),
        "step-out/toggle-key": partial(open_and_step_out, "toggle-key", HOME),
        "step-out/escape": partial(open_and_step_out, "escape", HOME),
        "step-out/sidebar": partial(open_and_step_out, "sidebar", HOME),
        "step-out/wm-key-elsewhere": partial(open_and_step_out, "wm-key", 3),
        "step-out/sidebar-elsewhere": partial(open_and_step_out, "sidebar", 3),
        "step-out/here-and-there": open_here_and_there,
        "step-out/opened-elsewhere": open_elsewhere_and_stay,
        "step-out/another-window-used-since": use_another_window,
        "two-tuiccs": partial(two_tuiccs, False),
        "two-tuiccs-one-hidden": partial(two_tuiccs, True),
    }.items():
        CASES[f"focus/{name}/{look}"] = Case(run, fullscreen=fullscreen)
# Only fullscreen: otherwise focus_on_window_activation in the WM's
# config decides, and tuicc can't tell it from the user going there.
CASES["focus/keep-focus-pushy-app/fullscreen"] = Case(partial(keep_focus, "wants-focus"))


# ---------- which apps are found, and the list of them

def most_used_first(session: Session) -> list[str]:
    """Among apps that match just as well, the ones launched most often
    come first, right away and in a tuicc started later."""
    prepare(session, {})
    for search in ("zzsimple", "zzother", "zzother"):
        session.launch(search, 3, "tiled")
    for tuicc in ("same", "next"):
        if tuicc == "next":
            session.quit_tuicc()
            session.start_tuicc()
        session.search("zz")
        listed = session.wait_for(session.shown_apps, 5, "the list of apps")
        first = [listed[place] for place in sorted(listed)[:3]]
        if first != ["ZZOTHER", "ZZSIMPLE", "ZZANOTHER"]:
            return [f"the first ones found by the {tuicc} tuicc are {first}"]
    return []


def pick_from_all(session: Session) -> list[str]:
    """Space lists every app there is, and the arrows go where they point."""
    known, before = prepare(session, {3: "one"})
    session.press("space", pause=0)
    listed = session.wait_for(session.shown_apps, 5, "the list of apps")
    columns, rows = (sorted(set(places)) for places in zip(*listed))
    for key, place in (
        (None, (columns[0], rows[0])), ("right", (columns[1], rows[0])), ("down", (columns[1], rows[1])),
        ("left", (columns[0], rows[1])), ("up", (columns[0], rows[0])),
    ):
        if key:
            session.press(key, pause=0)
        # A long name is cut in the list.
        expected = listed[place].rstrip("…")
        try:
            session.wait_for(lambda: (session.selected_app() or "").startswith(expected), 3, "")
        except Problem:
            return [f"{key or 'space'} led to {session.selected_app()}, not {expected}"]
    # From the first one up is the last one, and these are the last ones.
    for _ in apps.APPS:
        selected = session.selected_app()
        if selected == "ZZSIMPLE":
            break
        session.press("up", pause=0)
        session.wait_for(lambda: session.selected_app() != selected, 3, f"the app after {selected}")
    session.launch("", 3, "stacked")
    new, _ = session.watch(known, bool, 6)
    if [name_of(w) for w in new] != ["zzsimple"]:
        return [f"there is {[name_of(w) for w in new]}, not zzsimple"]
    return check_tuicc(session) + check_window(session, new[0].id, 3, "stacked", launched={new[0].id}, before=before)


def list_and_workspace(session: Session) -> list[str]:
    """The preview shows the apps found, and the workspace they open on
    while that is being picked. Tab changes neither."""
    prepare(session, {3: "one"})
    for key, workspace in (
        ("z", None), ("tab", None), ("page_down", "II"), ("page_down", "III"), ("tab", "III"), ("down", None), ("shift+tab", None),
        ("page_up", "II"), ("s", None), ("page_down", "III"), ("backspace", None), ("page_up", "II"), ("right", None),
    ):
        mode = session.shown_modes()[0]
        session.press(key, pause=0)
        if "tab" in key:  # Otherwise what is seen may be from before the key.
            session.wait_for(lambda: session.shown_modes()[0] != mode, 3, f"{key} to pick another mode")
        try:
            session.wait_for(lambda: session.workspace_in_preview() == workspace and bool(session.shown_apps()) == (workspace is None), 3, "")
        except Problem:
            return [f"after {key} the preview shows {session.workspace_in_preview() or 'no workspace'} and {len(session.shown_apps())} apps"]
    return []


CASES |= {
    "search/most-used-first": Case(most_used_first),
    "search/pick-from-all": Case(pick_from_all),
    "search/list-and-workspace": Case(list_and_workspace),
}


# ---------- what it says

def message(kinds: list[str], expected: str, session: Session) -> list[str]:
    known, _ = prepare(session, {})
    for kind in kinds:
        session.launch(apps.APPS[kind].search, 3, "tiled")
        time.sleep(1.5)
    try:
        session.wait_for(lambda: re.search(expected, session.screen()), 8, "")
    except Exception:
        return [f"no message like {expected!r}"]
    return check_tuicc(session)


CASES |= {
    "message/already-open": Case(partial(message, ["once", "once"], r"ZZONCE is already open on III")),
    "message/already-open-with-error": Case(partial(message, ["once-with-error", "once-with-error"], r"ZZGRUMPY is already open on III")),
    "message/fails": Case(partial(message, ["fails"], r"ZZFAILS exited \(code 3\) — see \S+\.log")),
}


CASES.update({
    **{f"restore/load/{name}": Case(partial(saved_layouts.load_layout, name)) for name in saved_layouts.LAYOUTS},
    **{f"restore/save-and-load/{name}": Case(partial(saved_layouts.save_and_load, name)) for name in saved_layouts.LAYOUTS},
    "restore/plain-window": Case(partial(saved_layouts.load_layout, "one-of-each"), fullscreen=False),
    "restore/terminal-folders": Case(saved_layouts.terminal_folders),
    "restore/folder-gone": Case(saved_layouts.folder_gone),
    "restore/open": Case(saved_layouts.open_something),
    "restore/app-brings-back-windows": Case(saved_layouts.app_brings_back_windows),
    "restore/already-open": Case(saved_layouts.already_open),
    "restore/after-a-splash": Case(saved_layouts.after_a_splash),
    "restore/one-missing": Case(saved_layouts.one_missing),
    "restore/hidden-meanwhile": Case(saved_layouts.hidden_meanwhile),
})


def add_random_layouts(count: int) -> None:
    CASES.update({f"restore/random/{seed}": Case(partial(saved_layouts.random_and_back, seed)) for seed in range(1, count + 1)})


def describe(session: Session) -> str:
    """All workspaces in one line, for the report."""
    return "  ".join(f"{w.name} {picture(w)}" for w in session.tree().workspaces())
