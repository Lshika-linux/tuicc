"""Finds the names of workspaces in the config of sway or i3.

The WM reports only the workspaces that exist now. The others are only in
the config, in bindsym, for_window and assign lines. get_config() gives this
text, with all `include` files in it. No other IPC call gives this
information.

Two things are not found:
- Lines inside a block ({ ... }), for example in a mode. A number key in a
  mode can have a different purpose.
- Keys that a script sets while the WM runs. They are not in the config.

Thus the result is only a default. The caller must add the workspaces that
exist. See CLAUDE/NOTES/design-decisions.md#workspace-config-parsing.
"""

import re
from dataclasses import dataclass, field


@dataclass
class WmConfigInfo:
    # The workspaces from bindsym lines, in the sequence of the config, with
    # no duplicates.
    workspace_names: list[str] = field(default_factory=list)
    # app_id or class -> workspace, from for_window and assign rules. If
    # there are two rules, the last one applies, the same as in sway.
    routing_rules: dict[str, str] = field(default_factory=dict)


_SET_RE = re.compile(r'^\s*set\s+(\$\S+)\s+(.+?)\s*$')
_BINDSYM_KEY_RE = re.compile(r'^(?:bindsym|bindcode)\s+((?:--\S+\s+)*)(\S+)')
_WORKSPACE_TARGET_RE = re.compile(
    r'\bworkspace\s+(?:number\s+)?(?:--no-auto-back-and-forth\s+)?'
    r'("(?:[^"\\]|\\.)*"|\$\S+|\S+)'
)
_CRITERIA_RE = re.compile(r'\[([^\]]*)\]')
_CRITERIA_VALUE_RE = re.compile(r'(?:app_id|class)\s*=\s*"([^"]*)"')
# The `assign` rule of i3. The word "workspace" is optional: `assign
# [criteria] 2` and `assign [criteria] → work` are correct. `assign
# [criteria] output ...` is for a monitor and must not match.
_ASSIGN_BARE_TARGET_RE = re.compile(
    r'\]\s*(?:→|->)?\s*(?:number\s+)?("(?:[^"\\]|\\.)*"|\$\S+|\S+)\s*$'
)


def _unquote(token: str) -> str:
    if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
        return token[1:-1]
    return token


def _substitute(token: str, variables: dict[str, str]) -> str:
    return variables.get(token, token) if token.startswith("$") else token


def _strip_comment(line: str) -> str:
    # Only full lines can be comments. A "#" inside a line can be a color.
    return "" if line.lstrip().startswith("#") else line


def parse_wm_config(config_text: str) -> WmConfigInfo:
    """Read the text of a config and return a WmConfigInfo."""
    variables: dict[str, str] = {}
    # Key -> workspace. If a key is in the config two times, the last line
    # applies, the same as in sway. This occurs on NixOS, where the defaults
    # and the user can both set a key. The entry is removed and added again,
    # so that its position is also that of the last line.
    bindsym_targets: dict[str, str] = {}
    # criteria value (app_id/class) -> workspace target, same
    # last-wins-and-reorders treatment, mirroring routing_rules below
    # (a later for_window/assign for the same app fully replaces the
    # earlier one, in both value and position).
    for_window_targets: dict[str, str] = {}
    routing_rules: dict[str, str] = {}
    depth = 0

    for raw_line in config_text.splitlines():
        line = _strip_comment(raw_line)
        stripped = line.strip()
        if not stripped:
            depth += line.count("{") - line.count("}")
            continue

        set_match = _SET_RE.match(line)
        if set_match:
            variables[set_match.group(1)] = _unquote(set_match.group(2))
            depth += line.count("{") - line.count("}")
            continue

        if depth == 0 and (stripped.startswith("bindsym") or stripped.startswith("bindcode")):
            key_match = _BINDSYM_KEY_RE.match(stripped)
            target_match = _WORKSPACE_TARGET_RE.search(line)
            if key_match and target_match:
                target = _unquote(_substitute(_unquote(target_match.group(1)), variables))
                if target:
                    key_combo = key_match.group(2)
                    bindsym_targets.pop(key_combo, None)
                    bindsym_targets[key_combo] = target

        elif depth == 0 and (stripped.startswith("for_window") or stripped.startswith("assign")):
            criteria_match = _CRITERIA_RE.search(line)
            target_match = _WORKSPACE_TARGET_RE.search(line)
            raw_target = target_match.group(1) if target_match else None
            if raw_target is None and stripped.startswith("assign") and criteria_match:
                # In `assign`, the word "workspace" is optional. `assign
                # [criteria] output <name>` has two words at the end, so
                # this pattern does not match it.
                bare_match = _ASSIGN_BARE_TARGET_RE.search(line)
                if bare_match:
                    raw_target = bare_match.group(1)
            if raw_target and criteria_match:
                target = _unquote(_substitute(_unquote(raw_target), variables))
                value_match = _CRITERIA_VALUE_RE.search(criteria_match.group(1))
                # The key is the app_id or class. If the rule has neither
                # (only a title), the key is the text of the criteria.
                dedupe_key = value_match.group(1) if value_match else criteria_match.group(1)
                if target and value_match:
                    routing_rules[value_match.group(1)] = target
                if target:
                    for_window_targets.pop(dedupe_key, None)
                    for_window_targets[dedupe_key] = target

        depth += line.count("{") - line.count("}")

    workspace_names: list[str] = []
    seen_names: set[str] = set()
    for target in list(bindsym_targets.values()) + list(for_window_targets.values()):
        if target not in seen_names:
            seen_names.add(target)
            workspace_names.append(target)

    return WmConfigInfo(workspace_names=workspace_names, routing_rules=routing_rules)


def _leading_number(name: str) -> str | None:
    """The digits at the start of a name ("8" from "8:VIII"), or None."""
    m = re.match(r"^(\d+)", name)
    return m.group(1) if m else None


def resolve_workspace_target(bare_id: str, candidate_names: list[str] | None) -> str:
    """Change the number of a workspace into its full name ("8" -> "8:VIII").

    candidate_names contains the names from the config. If none starts with
    this number, bare_id does not change.

    This is necessary, because `workspace number 8` makes a new workspace
    with the name "8" if none exists. The keys of the user then open
    "8:VIII", which would be a different name.
    """
    if not candidate_names:
        return bare_id
    for name in candidate_names:
        if _leading_number(name) == bare_id:
            return name
    return bare_id


def bare_workspace_id(region_id: str) -> str:
    """The number of a workspace, from "8:VIII" or from "8".

    focus_id can be a full name, but some Provider functions compare only
    the number. If they get the full name, they find nothing. If region_id
    does not start with a number, it does not change.
    """
    return _leading_number(region_id) or region_id


def workspace_display_label(ws_id: str) -> str:
    """The name of a workspace on the screen: "8:VIII" -> "VIII".

    The position in the sidebar already shows the number. Other names do not
    change. [wm] show_workspace_number turns this off. Use the result only
    as a label, never in a WM command.
    """
    m = re.match(r"^\d+:(.+)$", ws_id)
    return m.group(1) if m else ws_id


def get_wm_config(conn) -> WmConfigInfo | None:
    """Get the WmConfigInfo from a sway or i3 connection, or None if there is
    an error. tuicc then uses only the workspaces that exist.
    """
    try:
        reply = conn.get_config()
        return parse_wm_config(reply.config)
    except Exception:
        return None
