#!/usr/bin/env python3
"""One key for tuicc on sway: start it, show it or hide it.

  - tuicc does not run            -> start it
  - tuicc has the focus           -> hide it (move it to the scratchpad)
  - tuicc runs, without the focus -> show it, or go to it

`scratchpad show` hides a window that is already visible. Thus the script
first finds out which workspace the window is on. The scratchpad is the
workspace "__i3_scratch".

You can use any terminal that can set an app_id or a class. Terminals for
Wayland (kitty, alacritty, foot, wezterm) have an app_id. Terminals for X11
have a class (xterm) or an instance (urxvt). The script finds all of them.
For the rules below, replace app_id with class or instance.

Setup:
  1. Set APP_ID, TUICC_MAIN and LAUNCH_CMD below. `tuicc setup` does
     this for you.
  2. Make this file executable: chmod +x tuicc_toggle.py
  3. Add this to the sway config, in place of the line that starts tuicc:
       for_window [app_id="tuicc_scratch"] floating enable
       bindsym $mod+Tab exec ~/scripts_sway/tuicc_toggle.py

Do not keep a `for_window ... move scratchpad` rule. It hides tuicc
immediately after the start.

If `fullscreen_only` in ~/.config/tuicc/config.toml is true, the script
turns fullscreen on each time it shows tuicc. This is necessary, because
sway turns it off when a different window opens. See
CLAUDE/NOTES/wm-quirks.md#fullscreen-drop-on-map.
"""
import json
import subprocess
import tomllib
from pathlib import Path

APP_ID = "tuicc_scratch"
TUICC_MAIN = "/path/to/tuicc/main.py"
LAUNCH_CMD = ["kitty", "--app-id", APP_ID, "-e", "python", TUICC_MAIN]
CONFIG_PATH = Path.home() / ".config" / "tuicc" / "config.toml"


def _fullscreen_only() -> bool:
    """The value of `fullscreen_only` in config.toml. If there is no file, it
    is False, the same as in config.py.
    """
    try:
        with open(CONFIG_PATH, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return False
    return bool(data.get("wm", {}).get("fullscreen_only", False))


def find_tuicc(node, workspace_name=None):
    if node.get("type") == "workspace":
        workspace_name = node.get("name")
    x11 = node.get("window_properties") or {}
    if APP_ID in (node.get("app_id"), x11.get("class"), x11.get("instance")):
        return node, workspace_name
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        found = find_tuicc(child, workspace_name)
        if found:
            return found
    return None


def _run(node, action: str) -> None:
    subprocess.run(["swaymsg", f'[con_id={node["id"]}] {action}'])


def main():
    tree = json.loads(subprocess.check_output(["swaymsg", "-t", "get_tree"]))
    result = find_tuicc(tree)

    if result is None:
        subprocess.Popen(LAUNCH_CMD, start_new_session=True)
        return

    node, workspace_name = result
    suffix = ", fullscreen enable" if _fullscreen_only() else ""
    if node.get("focused"):
        _run(node, "move scratchpad")
    elif workspace_name == "__i3_scratch":
        _run(node, f"scratchpad show{suffix}")
    else:
        _run(node, f"focus{suffix}")


if __name__ == "__main__":
    main()
