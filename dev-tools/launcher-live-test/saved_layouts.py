"""The cases for the Sessions box: saves layouts, loads them and compares
what is open then with what was saved."""

import os
import random
import time
import tomllib

import tomli_w

import apps
from isolated_wm import WORKSPACES
from session import Problem, Session, check_tuicc, is_floating, is_window, name_of

HOME = 1


# ---------- describing a layout

def win(app_id: str, share: float | None = None, **more) -> dict:
    return {"type": "window", "app_id": app_id, **({"share": share} if share else {}), **more}


def split(layout: str, *children: dict, share: float | None = None) -> dict:
    return {"type": "split", "layout": layout, "children": list(children), **({"share": share} if share else {})}


def floating(app_id: str, x: float, y: float, w: float, h: float) -> dict:
    return {"app_id": app_id, "x": x, "y": y, "w": w, "h": h}


ONE_OF_EACH = [
    {"target_region": "1", "tiled": split("stacked", win("zzsimple"), win("zzslowish"))},
    {"target_region": "2", "tiled": split("tabbed", win("zzsimple"), win("zzcopy")),
     "floating": [floating("zzsimple", 0.1, 0.2, 0.3, 0.4)]},
    {"target_region": "4", "tiled": split("splith", win("zzsimple", 0.3), win("zzsimple", 0.7))},
]
NESTED = [
    {"target_region": "3", "tiled": split(
        "splith",
        win("zzsimple", 0.25),
        split("splitv", win("zzslowish", 0.6), split("tabbed", win("zzsimple"), win("zzcopy"), share=0.4), share=0.5),
        split("stacked", win("zzcopy"), split("splitv", win("zzsimple", 0.7), win("zzslowish", 0.3)), share=0.25),
    )},
]
LAYOUTS = {"one-of-each": ONE_OF_EACH, "nested": NESTED}

# How often a kind of app comes up in a random layout.
KINDS = {"zzsimple": 5, "zzslowish": 4, "zzcopy": 4, "zzterminal": 3, "zzeleven": 2, "zzsplash": 1, "zzslow": 1, "zzonce": 1,
         "zzfails": 1, "not.installed": 0.5}
FAILING = {"zzfails", "not.installed"}


def random_layout(seed: int) -> list[dict]:
    """Up to ten windows on up to five workspaces, nested up to three
    deep. The same one for the same seed."""
    rnd = random.Random(seed)
    kinds = dict(KINDS)
    windows_left = rnd.randint(3, 10)

    def window() -> dict:
        nonlocal windows_left
        windows_left -= 1
        app_id = rnd.choices(list(kinds), kinds.values())[0]
        if app_id == "zzonce":
            del kinds["zzonce"]  # it only ever has one
        return win(app_id)

    def tree(depth: int, around: str | None) -> dict:
        if depth == 0 or windows_left < 2 or rnd.random() < 0.35:
            return window()
        layout = rnd.choice([name for name in ("splith", "splitv", "stacked", "tabbed") if name != around])
        children = [tree(depth - 1, layout) for _ in range(rnd.choice((2, 2, 3)))]
        if layout.startswith("split"):
            parts = [rnd.uniform(1, 2.5) for _ in children]
            for child, part in zip(children, parts):
                child["share"] = round(part / sum(parts), 3)
        return split(layout, *children)

    layout = []
    for number in sorted(rnd.sample(range(1, 8), rnd.randint(1, 5))):
        if windows_left <= 0:
            break
        entry = {"target_region": str(number)}
        if rnd.random() < 0.85:
            entry["tiled"] = tree(rnd.randint(1, 3), None)
        if "tiled" not in entry or rnd.random() < 0.3:
            size = [round(rnd.uniform(0.25, 0.6), 2) for _ in "wh"]
            entry["floating"] = [floating(window()["app_id"], *(round(rnd.uniform(0, 1 - side), 2) for side in size), *size)]
        layout.append(entry)
    return layout


def saved_apps(entry: dict) -> list[str]:
    def names(tree: dict) -> list[str]:
        return [tree["app_id"]] if tree["type"] == "window" else [name for child in tree["children"] for name in names(child)]
    return [*(names(entry["tiled"]) if "tiled" in entry else []), *(w["app_id"] for w in entry.get("floating", []))]


def without_failing(layout: list[dict]) -> list[dict]:
    """What is left of a layout if the apps that fail are missing: a
    neighbour takes up their place."""
    def pruned(tree: dict) -> dict | None:
        if tree["type"] == "window":
            return None if tree["app_id"] in FAILING else tree
        children = [child for child in map(pruned, tree["children"]) if child is not None]
        if not children:
            return None
        if len(children) == 1:
            only = {key: value for key, value in children[0].items() if key != "share"}
            return {**only, "share": tree["share"]} if "share" in tree else only
        total = sum(child.get("share", 1) for child in children)
        return {**tree, "children": [
            {**child, "share": child["share"] / total} if "share" in child else child for child in children]}

    left = []
    for entry in layout:
        tree = pruned(entry["tiled"]) if "tiled" in entry else None
        floats = [w for w in entry.get("floating", []) if w["app_id"] not in FAILING]
        if tree is not None or floats:
            left.append({"target_region": entry["target_region"], **({"tiled": tree} if tree else {}), **({"floating": floats} if floats else {})})
    return left


# ---------- reading what is there

def tiled_as(con):
    """(layout, [(share, child), ...]) or the name of a window."""
    if is_window(con):
        return name_of(con)
    children = [(node.ipc_data["percent"] or 0, tiled_as(node)) for node in con.nodes]
    children = [(share, child) for share, child in children if child is not None]
    if not children:
        return None
    return children[0][1] if len(children) == 1 else (con.layout, children)


def saved_as(tree: dict):
    if tree["type"] == "window":
        return tree["app_id"]
    return tree["layout"], [(child.get("share"), saved_as(child)) for child in tree["children"]]


def difference(saved, there, sizes: bool) -> str | None:
    if isinstance(saved, str) or isinstance(there, str) or there is None:
        return None if saved == there else f"{there} instead of {saved}"
    if saved[0] != there[0] or len(saved[1]) != len(there[1]):
        return f"{there} instead of {saved}"
    for (wanted, a), (share, b) in zip(saved[1], there[1]):
        if sizes and wanted is not None and saved[0].startswith("split") and abs(wanted - share) > 0.03:
            return f"{b} takes up {share:.2f} of a {saved[0]}, not {wanted}"
        if (wrong := difference(a, b, sizes)) is not None:
            return wrong
    return None


def floating_on(workspace) -> list[tuple]:
    found = []
    for con in workspace.floating_nodes:
        window = con if is_window(con) else con.leaves()[0]
        if name_of(window) != "tuicc_scratch":
            rect = [(con.rect.x - workspace.rect.x) / workspace.rect.width, (con.rect.y - workspace.rect.y) / workspace.rect.height,
                    con.rect.width / workspace.rect.width, con.rect.height / workspace.rect.height]
            found.append((name_of(window), rect))
    return sorted(found)


def compare(session: Session, layout: list[dict]) -> list[str]:
    wrong = []
    if session.wm.fullscreen and any(entry["target_region"] == str(HOME) for entry in layout):
        # Nothing is measured under tuicc.
        session.go_to(HOME)
        session.toggle_tuicc()
        time.sleep(1)
        session.toggle_tuicc()
        time.sleep(0.5)
    if session.wm.kind == "i3":
        # It only measures what it shows.
        for entry in layout:
            if int(entry["target_region"]) != HOME:
                session.go_to(int(entry["target_region"]))
                time.sleep(1.2)
    tree = session.tree()
    for entry in layout:
        number = int(entry["target_region"])
        workspace = session.workspace(number, tree)
        if workspace is None:
            wrong.append(f"{WORKSPACES[number]} is empty")
            continue
        if workspace.name != WORKSPACES[number]:
            wrong.append(f"the workspace is called {workspace.name}")
        if "tiled" in entry and (problem := difference(saved_as(entry["tiled"]), tiled_as(workspace), True)):
            wrong.append(f"{workspace.name}: {problem}")
        wanted = sorted((w["app_id"], [w[side] for side in "xywh"]) for w in entry.get("floating", []))
        got = floating_on(workspace)
        if [name for name, _ in wanted] != [name for name, _ in got] or any(
                abs(a - b) > 0.03 for (_, one), (_, other) in zip(wanted, got) for a, b in zip(one, other)):
            wrong.append(f"{workspace.name}: floating {got} instead of {wanted}")
    wanted = {int(entry["target_region"]) for entry in layout}
    for workspace in tree.workspaces():
        if workspace.num not in wanted and any(is_window(c) and name_of(c) != "tuicc_scratch" for c in workspace.descendants()):
            wrong.append(f"something opened on {workspace.name}")
    return wrong


# ---------- using the box

def slot_file(session: Session, number: int):
    return session.wm.home / f".config/tuicc/winrestore/{number}.toml"


def write(session: Session, number: int, layout: list[dict]) -> None:
    path = slot_file(session, number)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps({"region": layout}))


def start(session: Session) -> None:
    apps.install(session)
    session.wm_command(f"exec {apps.running_copy(session)}")
    session.go_to(HOME)
    session.write_config(session.wm.fullscreen)
    session.start_tuicc()


def load(session: Session, number: int, confirm: bool = False, seconds: float = 40) -> str:
    """Loads a slot, returns what tuicc says at the end."""
    session.select_slot(number)
    session.press("enter")
    if confirm:
        session.wait_for(lambda: "Load? Closes" in session.screen(), 5, "the question")
        session.press("y")
    def said():
        return next((line.strip() for line in session.screen().splitlines() if "Layout loaded" in line), None)
    message = session.wait_for(said, seconds, "the layout to be loaded")
    time.sleep(1)
    return message


def save(session: Session, number: int) -> list[dict]:
    session.select_slot(number)
    session.press("tab", "enter", pause=0.3)
    session.wait_for(lambda: "Saved " in session.screen(), 5, "the layout to be saved")
    return tomllib.loads(slot_file(session, number).read_text())["region"]


def clean(message: str) -> list[str]:
    return [] if message.endswith("Layout loaded") or "loaded, but" not in message else [f"tuicc said {message!r}"]


# ---------- the cases

def load_layout(name: str, session: Session) -> list[str]:
    start(session)
    write(session, 1, LAYOUTS[name])
    return clean(load(session, 1)) + check_tuicc(session) + compare(session, LAYOUTS[name])


def save_and_load(name: str, session: Session) -> list[str]:
    """What is saved from a loaded layout is that layout, and it can
    replace the one that is open."""
    layout = LAYOUTS[name]
    start(session)
    write(session, 1, layout)
    load(session, 1)
    if session.wm.kind == "i3":
        compare(session, layout)  # shows every workspace
        session.go_to(HOME)
        time.sleep(0.5)
    saved = save(session, 2)
    wrong = []
    for before, now in zip(layout, saved, strict=True):
        if "tiled" in before and (problem := difference(saved_as(before["tiled"]), saved_as(now["tiled"]), True)):
            wrong.append(f"saved {problem}")
    old = {w.id for w in session.windows()}
    session.go_to(HOME)
    wrong += clean(load(session, 2, confirm=True)) + check_tuicc(session) + compare(session, layout)
    if session.wm.kind == "sway" and old & {w.id for w in session.windows()}:
        wrong.append("an old window is still there")
    return wrong


def terminal_folders(session: Session) -> list[str]:
    """Each of several terminals comes back in its own folder."""
    start(session)
    folders = [str(session.wm.home / name) for name in ("one", "two", "three")]
    for folder in folders:
        os.makedirs(folder)
    layout = [{"target_region": "2", "tiled": split(
        "splith", *(win("zzterminal", round(1 / 3, 3), directory=folder) for folder in folders))}]
    write(session, 1, layout)
    wrong = clean(load(session, 1)) + compare(session, layout)
    session.go_to(HOME)
    saved = [w.get("directory") for w in save(session, 2)[0]["tiled"]["children"]]
    return wrong + ([] if saved == folders else [f"the terminals are in {saved}"])


def folder_gone(session: Session) -> list[str]:
    start(session)
    layout = [{"target_region": "2", "tiled": win("zzterminal", directory="/nowhere")}]
    write(session, 1, layout)
    message = load(session, 1)
    return ([] if "/nowhere is gone" in message else [f"tuicc said {message!r}"]) + compare(session, layout)


def open_something(session: Session) -> list[str]:
    start(session)
    layout = [{"target_region": "2", "tiled": split("tabbed", win("zzopens", open="zz.one"), win("zzopens", open="zz.two"))}]
    write(session, 1, layout)
    expected = [{"target_region": "2", "tiled": split("tabbed", win("zz.one"), win("zz.two"))}]
    return clean(load(session, 1)) + compare(session, expected)


def app_brings_back_windows(session: Session) -> list[str]:
    """A browser that opens the two windows of its last session by
    itself: these are the two, not two more."""
    start(session)
    layout = [{"target_region": "2", "tiled": win("zzbrowser")}, {"target_region": "3", "tiled": win("zzbrowser")}]
    write(session, 1, layout)
    return clean(load(session, 1)) + compare(session, layout)


def already_open(session: Session) -> list[str]:
    """An app that has only one window, and it's open elsewhere."""
    start(session)
    (session.wm.home / "once").touch()
    session.go_to(5)
    session.open_window("zzonce")
    session.go_to(HOME)
    layout = [{"target_region": "2", "tiled": split("splith", win("zzsimple", 0.5), win("zzonce", 0.5))}]
    write(session, 1, layout)
    return clean(load(session, 1)) + check_tuicc(session) + compare(session, layout)


def after_a_splash(session: Session) -> list[str]:
    start(session)
    layout = [{"target_region": "2", "tiled": split("stacked", win("zzsimple"), win("zzsplash"))}]
    write(session, 1, layout)
    load(session, 1)
    time.sleep(4)
    return check_tuicc(session) + compare(session, layout)


def one_missing(session: Session) -> list[str]:
    """One app fails, another isn't installed: the rest is arranged, and
    tuicc says so."""
    start(session)
    layout = [{"target_region": "2", "tiled": split(
        "splith", win("zzfails", 0.2), win("zzsimple", 0.4), split("tabbed", win("not.installed"), win("zzcopy"), share=0.4))}]
    write(session, 1, layout)
    message = load(session, 1)
    there = [{"target_region": "2", "tiled": split("splith", win("zzsimple", 0.5), win("zzcopy", 0.5))}]
    return ([] if "loaded, but" in message and "(and 1 more)" in message else [f"tuicc said {message!r}"]) + compare(session, there)


def hidden_meanwhile(session: Session) -> list[str]:
    """Hiding tuicc doesn't stop it, and it stays hidden."""
    start(session)
    write(session, 1, ONE_OF_EACH)
    session.select_slot(1)
    session.press("enter")
    session.toggle_tuicc()
    time.sleep(12)
    wrong = [] if not any(w.workspace() and w.workspace().num == HOME and w.focused for w in session.tuicc_windows()) else ["tuicc came back"]
    return wrong + compare(session, ONE_OF_EACH)


def random_and_back(seed: int, session: Session) -> list[str]:
    """Loads a random layout, saves what has become of it and loads that
    again in place of it."""
    start(session)
    layout = random_layout(seed)
    expected = without_failing(layout)
    write(session, 1, layout)
    message = load(session, 1, seconds=90)
    time.sleep(2)  # the app behind a splash screen
    wrong = check_tuicc(session) + compare(session, expected)
    failing = any(name in FAILING for entry in layout for name in saved_apps(entry))
    if ("loaded, but" in message) != failing:
        wrong.append(f"tuicc said {message!r}")
    if wrong or not expected:
        return wrong
    session.go_to(HOME)
    time.sleep(3.5)  # the message goes away
    saved = save(session, 2)
    (session.wm.home / "once").unlink(missing_ok=True)
    session.go_to(HOME)
    message = load(session, 2, confirm=True, seconds=90)
    time.sleep(2)
    return [f"the second time: {problem}" for problem in [
        *clean(message), *check_tuicc(session), *compare(session, expected),
        *([] if len(saved) == len(expected) else [f"{len(saved)} workspaces were saved, not {len(expected)}"]),
    ]]
