"""Operates tuicc the way a user does, keys in and screen out, and reads
what came of it from the window manager's tree.

tuicc runs in kitty because kitty can be typed into and read from the
outside (`kitty @`), without that depending on which window has the
focus.
"""

import re
import subprocess
import sys
import time
from pathlib import Path

import i3ipc

from isolated_wm import SELF_APP_ID, WORKSPACES, IsolatedWM

# The placement modes and how the launcher's row calls them.
MODES = {"tiled": "Tiled", "stacked": "Stacked", "tabbed": "Tabbed", "floating": "Floating"}
GROUP_LAYOUTS = ("stacked", "tabbed")
# Center half of the workspace, where the first floating launch goes.
FLOATING_SPOT = (0.25, 0.25, 0.5, 0.5)

PYTHON = sys.executable
XWINDOW = Path(__file__).resolve().parent / "xwindow.py"


class Problem(Exception):
    """The test itself couldn't go on, e.g. tuicc never started."""


def is_window(con) -> bool:
    return not con.nodes and con.type in ("con", "floating_con") and bool(con.pid or con.window)


def name_of(con) -> str:
    return con.app_id or con.window_class or "?"


def is_floating(con) -> bool:
    # i3 puts a floating window inside a floating_con, sway makes it one.
    return con.type == "floating_con" or con.parent.type == "floating_con"


def is_visible_tuicc(con) -> bool:
    return con is not None and con.workspace() is not None and con.workspace().name != "__i3_scratch"


class Session:
    def __init__(self, wm: IsolatedWM, code: Path):
        self.wm = wm
        self.code = code
        self.conn = i3ipc.Connection(socket_path=str(wm.socket))
        self.criterion = "app_id" if wm.kind == "sway" else "class"
        self._kitty_socket = None

    # ---------- the window manager

    def wm_command(self, command: str) -> None:
        for reply in self.conn.command(command):
            if not reply.success:
                raise Problem(f"{self.wm.kind} refused {command!r}: {reply.error}")

    def tree(self):
        return self.conn.get_tree()

    def windows(self, tree=None) -> list:
        """Every window but tuicc's own."""
        return [c for c in (tree or self.tree()).descendants() if is_window(c) and name_of(c) != SELF_APP_ID]

    def tuicc_windows(self, tree=None) -> list:
        return [c for c in (tree or self.tree()).descendants() if is_window(c) and name_of(c) == SELF_APP_ID]

    def tuicc_window(self, tree=None):
        return next(iter(self.tuicc_windows(tree)), None)

    def workspace(self, number: int, tree=None):
        return next((w for w in (tree or self.tree()).workspaces() if w.num == number), None)

    def go_to(self, workspace: int) -> None:
        self.wm_command(f"workspace number {WORKSPACES[workspace]}")

    def window_command(self, name: str, seconds: int | None = None) -> str:
        """A shell command that opens a plain window called name."""
        if self.wm.kind == "sway":
            return f"foot --log-level=none --app-id {name} sleep {seconds or 'infinity'}"
        return f"{PYTHON} {XWINDOW} {name}" + (f" --seconds {seconds}" if seconds else "")

    def open_window(self, name: str) -> int:
        """Opens a window past tuicc, on the workspace being looked at."""
        known = {w.id for w in self.windows()}
        self.wm_command(f"exec {self.window_command(name)}")
        new = self.wait_for(lambda: [w for w in self.windows() if w.id not in known], 10, f"window {name}")
        time.sleep(0.15)
        return new[0].id

    @staticmethod
    def wait_for(question, seconds: float, what: str):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            answer = question()
            if answer:
                return answer
            time.sleep(0.03)
        raise Problem(f"waited {seconds} s for {what}")

    # ---------- tuicc

    def write_config(self, fullscreen: bool = True) -> None:
        """The packaged config, with what install.sh would fill in."""
        text = (self.code / "src/tuicc/defaults/config.toml").read_text()
        for key, value in (("provider", f'"{self.wm.kind}"'), ("self_app_id", f'"{SELF_APP_ID}"'),
                           ("fullscreen_only", str(fullscreen).lower())):
            text, count = re.subn(rf"(?m)^{key} = .*$", f"{key} = {value}", text)
            if count != 1:
                raise Problem(f"the packaged config has {count} lines with {key}")
        path = self.wm.home / ".config/tuicc/config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def start_tuicc(self) -> None:
        self._kitty_socket = self.wm.runtime / f"kitty-{time.monotonic_ns()}"
        script = self.wm.home / "start-tuicc"
        script.write_text(
            # Nobody is watching: four pictures a second are plenty.
            f"#!/bin/sh\nexec kitty --class={SELF_APP_ID} -o allow_remote_control=yes -o confirm_os_window_close=0 "
            f"-o repaint_delay=250 -o sync_to_monitor=no "
            f"--listen-on=unix:{self._kitty_socket} -e {PYTHON} {self.code / 'main.py'}\n"
        )
        script.chmod(0o755)
        self.wm_command(f"exec {script}")
        self.wait_for(lambda: self._kitty_socket.exists() and "Launcher" in self.screen(), 20, "tuicc's first screen")
        time.sleep(0.4)

    def quit_tuicc(self) -> None:
        self.wm_command(f'[{self.criterion}="{SELF_APP_ID}"] kill')
        self.wait_for(lambda: self.tuicc_window() is None, 5, "tuicc to be gone")

    def _kitty(self, *command: str) -> str:
        done = subprocess.run(["kitty", "@", "--to", f"unix:{self._kitty_socket}", *command],
                              capture_output=True, text=True, timeout=10)
        return done.stdout

    def screen(self) -> str:
        return self._kitty("get-text")

    def whole_screen(self) -> str:
        """The screen once it holds still. In the middle of a frame the
        lower part is still the one before."""
        before, now = None, self.screen()
        while now != before:
            before, now = now, self.screen()
        return now

    def press(self, *keys: str, pause: float = 0.1) -> None:
        for key in keys:
            self._kitty("send-key", key)
            time.sleep(pause)

    def type(self, text: str, pause: float = 0.2) -> None:
        self._kitty("send-text", text)
        time.sleep(pause)

    def toggle_tuicc(self) -> None:
        """What the toggle key does, see contrib/*/tuicc_toggle.py."""
        criteria = f'[{self.criterion}="{SELF_APP_ID}"]'
        if is_visible_tuicc(self.tuicc_window()):
            self.wm_command(f"{criteria} move scratchpad")
        else:
            self.wm_command(f"{criteria} scratchpad show" + (", fullscreen enable" if self.wm.fullscreen else ""))

    def previews(self, workspace: int) -> bool:
        """Whether the preview may be showing workspace. It names only
        one without windows ("WS II")."""
        named = re.search(r"WS ([IVX]+)\b", self.screen())
        if self.workspace(workspace) is None:
            return named is not None and named.group(1) == WORKSPACES[workspace].split(":")[1]
        return named is None

    # ---------- the launcher

    def shown_target(self) -> int | None:
        """The workspace marked "launching here" in the sidebar."""
        match = re.search(r"([IVX]+)\s*-\s*launching here", self.screen())
        romans = {name.split(":")[1]: number for number, name in WORKSPACES.items()}
        return romans.get(match.group(1)) if match else None

    def shown_modes(self) -> tuple[str | None, list[str]]:
        """(the selected placement mode, all that are offered)."""
        match = re.search(r"\[Tab\] (.*?)│", self.screen())
        row = match.group(1) if match else ""
        selected = re.search(r"\[● ([^\]]+)\]", row)
        return (selected.group(1) if selected else None), re.findall(r"\[[●○] ([^\]]+)\]", row)

    def shown_search(self, screen: str | None = None) -> str | None:
        match = re.search(r"│\s*> (\S*)", screen or self.screen())
        return match.group(1) if match else None

    def shown_apps(self) -> dict[tuple[int, int], str]:
        """The apps listed in the preview, by (column, row) on the
        screen. Sorted by that, the best one comes first. Only names, as
        long as there are several columns or only the test's own apps:
        those have no descriptions."""
        screen = self.whole_screen()
        lines = screen.splitlines()
        # Nothing between the marks in its upper corners: with a workspace in it, that's named there.
        corners = ((row, re.search(r"┌─+ {3,}(?:↑ \d+ more)? {9,}─+┐", line)) for row, line in enumerate(lines))
        top, between = next(((row, found) for row, found in corners if found), (0, None))
        if between is None or self.shown_search(screen) is None:
            return {}
        left, right = between.start() + 1, between.end() - 1
        bottom = next(row for row in range(top + 1, len(lines)) if lines[row][left - 1:left] == "└")
        return {(left + name.start(), row): name.group() for row in range(top + 1, bottom)
                for name in re.finditer(r"\S+(?: \S+)*", lines[row][left:right])}

    def selected_app(self) -> str | None:
        """The one Enter starts, as the launcher's own box says."""
        match = re.search(r"\[←↑↓→\] (.+?)   ", self.screen())
        return match.group(1) if match else None

    def workspace_in_preview(self) -> str | None:
        """The one the preview shows during a search, None if it lists apps."""
        match = re.search(r" PgUp (\S+) PgDn ", self.screen())
        return match.group(1) if match else None

    def launch(self, search: str, workspace: int, mode: str) -> None:
        """Types a search, picks workspace and mode, presses Enter. Waits
        for the screen to follow before every next step."""
        if search:
            self.search(search)
        self.pick_workspace(workspace)
        self.pick_mode(mode)
        self.press("enter", pause=0)

    def search(self, text: str) -> None:
        self.type(text, pause=0)
        self.wait_for(lambda: self.shown_search() == text, 5, f"the search {text!r}")

    def pick_workspace(self, workspace: int) -> None:
        target = self.wait_for(self.shown_target, 5, "the launch target")
        self.press(*["page_down" if workspace > target else "page_up"] * abs(workspace - target), pause=0)
        self.wait_for(lambda: self.shown_target() == workspace, 5, f"workspace {workspace} as the launch target")

    def pick_mode(self, mode: str) -> None:
        """One of MODES, or the label of a group that's there, like "S1"."""
        wanted = MODES.get(mode, f"into {mode}")
        selected, offered = self.wait_for(lambda: self.shown_modes()[1] and self.shown_modes(), 5, "the placement modes")
        if wanted not in offered:
            raise Problem(f"mode {wanted!r} isn't offered: {offered}")
        self.press(*["tab"] * ((offered.index(wanted) - offered.index(selected)) % len(offered)), pause=0)
        self.wait_for(lambda: self.shown_modes()[0] == wanted, 5, f"mode {wanted!r} to be selected")

    def select_slot(self, number: int) -> None:
        """Goes to a row of the Sessions box and opens it, which puts the
        cursor on LOAD."""
        def selected(slot):
            # The selected one is the one in another color.
            colors = {n: re.findall(r"((?:\x1b\[[\d;:]*m)+)Slot " + str(n), screen()) for n in (1, 2, 3)}
            return all(colors.values()) and all(colors[slot] != colors[n] for n in colors if n != slot)

        def screen():
            return self._kitty("get-text", "--ansi")

        # Slowly: what is on the screen may be a moment behind the keys.
        for _ in range(30):
            if any(selected(n) for n in (1, 2, 3)):
                break
            self.press("right", pause=0.4)
        for _ in range(6):
            if selected(number):
                self.press("enter", pause=0.4)
                return
            self.press("down", pause=0.4)
        raise Problem(f"slot {number} can't be selected")

    def watch(self, known: set[int], done, seconds: float, settle: float = 1.0) -> tuple[list, float]:
        """Follows the windows that aren't in known until done(them) holds
        and for `settle` more seconds. Returns them and for how long
        tuicc was without the focus meanwhile."""
        start = last = time.monotonic()
        since = None
        unfocused = 0.0
        while True:
            tree = self.tree()
            now = time.monotonic()
            new = [w for w in self.windows(tree) if w.id not in known]
            tuicc = self.tuicc_window(tree)
            if tuicc is None or not tuicc.focused:
                unfocused += now - last
            last = now
            if since is None and done(new):
                since = now
            if now - start > seconds or (since is not None and now - since > settle):
                return new, unfocused
            time.sleep(0.015)


# ---------- judging a tree

def picture(con) -> str:
    """splith[a stacked[b c]] ~d, * marks the focus, ~ a floating window."""
    if is_window(con):
        return name_of(con) + ("*" if con.focused else "")
    floating = "".join(f" ~{picture(c.nodes[0] if c.nodes else c)}" for c in con.floating_nodes)
    return f"{con.layout}[{' '.join(picture(c) for c in con.nodes)}]{floating}"


def arrangement(con, without: set[int]):
    """How the tiled windows inside con are nested, as if the ones in
    without weren't there. Containers with a single child that aren't a
    stack or tabs don't count, they look like nothing on the screen."""
    if is_window(con):
        return None if con.id in without or name_of(con) == SELF_APP_ID else con.id
    inside = [a for a in (arrangement(c, without) for c in con.nodes) if a is not None]
    if not inside:
        return None
    if len(inside) == 1 and con.layout not in GROUP_LAYOUTS:
        return inside[0]
    return con.layout, tuple(inside)


def groups_around(con) -> list:
    """The stacks and tabs con is in, innermost first."""
    found = []
    node = con.parent
    while node is not None and node.type in ("con", "workspace"):
        if node.layout in GROUP_LAYOUTS:
            found.append(node)
        node = node.parent
    return found


def groups_on(workspace) -> dict[str, int]:
    """{"S1": con id, "T1": ...}, numbered like the launcher does."""
    found = {}
    for letter, layout in (("S", "stacked"), ("T", "tabbed")):
        for number, con in enumerate((c for c in workspace.nodes if c.layout == layout), start=1):
            found[f"{letter}{number}"] = con.id
    return found


def check_window(session: Session, window_id: int, workspace: int, mode: str, *, launched: set[int],
                 group: int | None = None, spot=FLOATING_SPOT, before: dict | None = None) -> list[str]:
    """What is wrong with the way a launched window was placed. launched
    are all the windows that came from launches, before what
    arrangement() said about the others: those must be where they were.
    spot=None: floating wherever it likes."""
    tree = session.tree()
    con = tree.find_by_id(window_id)
    if con is None:
        return ["the window is gone"]
    wrong = []
    here = con.workspace()
    if here is None or here.name != WORKSPACES[workspace]:
        wrong.append(f"it is on {here.name if here else None}, not {WORKSPACES[workspace]}")
    around = groups_around(con)

    if mode == "floating":
        if not is_floating(con):
            wrong.append("it isn't floating")
        elif spot is not None and here is not None:
            outer = con.parent if con.parent.type == "floating_con" else con
            got = ((outer.rect.x - here.rect.x) / here.rect.width, (outer.rect.y - here.rect.y) / here.rect.height,
                   outer.rect.width / here.rect.width, outer.rect.height / here.rect.height)
            if any(abs(a - b) > 0.03 for a, b in zip(got, spot)):
                wrong.append(f"it floats at {tuple(round(v, 2) for v in got)}, not {tuple(round(v, 2) for v in spot)}")
    elif is_floating(con):
        wrong.append("it is floating")
    elif mode == "tiled":
        if around:
            wrong.append(f"it ended up in a {around[0].layout} group")
    elif mode in GROUP_LAYOUTS:
        if con.parent.layout != mode:
            wrong.append(f"it isn't {mode}, its parent is {con.parent.layout}")
        elif strangers := [c for c in con.parent.leaves() if c.id not in launched]:
            wrong.append(f"its new group took in {len(strangers)} other window(s)")
        if len(around) > 1:
            wrong.append("its new group is inside another one")
    elif con.parent.id != group:
        wrong.append(f"it isn't in {mode}")

    for number, arranged in (before or {}).items():
        now = session.workspace(number, tree)
        now = arrangement(now, launched) if now else None
        if now != arranged:
            wrong.append(f"the windows on {WORKSPACES[number]} were rearranged: {arranged} -> {now}")
    return wrong


def check_tuicc(session: Session) -> list[str]:
    """tuicc has to be in front and have the focus."""
    tree = session.tree()
    tuicc = session.tuicc_window(tree)
    if tuicc is None:
        return ["tuicc is gone"]
    wrong = []
    if not tuicc.focused:
        focused = tree.find_focused()
        wrong.append(f"the focus isn't on tuicc but on {name_of(focused) if is_window(focused) else focused.name}")
    if session.wm.fullscreen and tuicc.fullscreen_mode != 1:
        wrong.append("tuicc isn't fullscreen")
    return wrong
