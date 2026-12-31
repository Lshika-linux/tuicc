"""Config loader: combines the packaged default with the config.toml of the
user.

    src/tuicc/defaults/config.toml (packaged)  ──┐
                                                 ├─> merged Config
    ~/.config/tuicc/config.toml (user) ──────────┘
                                                 │
    src/tuicc/presets/<N>.toml (packaged) ───────┤
    ~/.config/tuicc/presets/<N>.toml (user) ─────┘ (referenced by layout.preset)

If the user has no config file, tuicc makes a copy of the packaged default.
Thus there is always a file that the user can read and change.

Presets work the same way, with one file for each number. The layout is not
in config.toml, because tuicc writes layouts, and tomli_w removes all
comments from a file.

This module also changes [theme] into colors (theme.py) and
[navigation.keys] into key codes (keybinds.py).
"""
import contextlib
import re
import shlex
import shutil
import tomllib
import tomli_w
from dataclasses import dataclass
from pathlib import Path

from tuicc.layout import Layout, ModuleBox, boxes_to_toml_data
from tuicc.theme import resolve_color
from tuicc.keybinds import resolve_key
from tuicc.windowed_list import VISIBLE_SLOTS as DEFAULT_VISIBLE_SLOTS

PACKAGE_DIR = Path(__file__).parent
DEFAULT_CONFIG_PATH = PACKAGE_DIR / "defaults" / "config.toml"
PACKAGED_PRESETS_DIR = PACKAGE_DIR / "presets"
USER_CONFIG_PATH = Path.home() / ".config" / "tuicc" / "config.toml"
USER_PRESETS_DIR = Path.home() / ".config" / "tuicc" / "presets"

# Theme presets that the user saved: one [theme] table in each numbered
# file. They have a separate directory, because the numbers have no relation
# to the layout presets. The built-in themes are in theme_presets.py, not in
# files.
USER_THEME_PRESETS_DIR = Path.home() / ".config" / "tuicc" / "theme_presets"

# This must be the same as SLOT_COUNT in modules/winrestore.py. It cannot be
# imported, because modules import config.
WINRESTORE_SLOT_COUNT = 3


@dataclass
class Config:
    layout: Layout
    preset_number: int
    tab_order: str
    provider_name: str
    total_workspaces: int
    workspace_mode: str
    workspace_names: list | None
    show_workspace_number: bool
    self_app_id: str | None
    return_to_origin: bool
    fullscreen_only: bool
    theme: dict
    keybinds: dict
    quick_actions: list
    rwb_time_format: str
    rwb_date_format: str
    weather_lat: float | None
    weather_lon: float | None
    weather_name: str | None
    # A short label for the small box, for example "PRG". The user writes
    # it, because tuicc has no list of cities. "weather_code" is a different
    # thing: the WMO condition code in weather.py.
    weather_city_code: str | None
    weather_geoclue: bool
    weather_ip_approx: bool
    terminal_apps: set
    browser_apps: set
    browser_title_names: set
    vim_mode: bool
    wifi_backend_name: str
    bluetooth_backend_name: str
    audio_backend_name: str
    power_menu_actions: list
    global_shortcuts: dict
    winrestore_names: dict
    control_toggles: list
    sysmon_blocks: list
    sysmon_visible_slots: int
    media_visible_slots: int
    connectivity_visible_slots: int
    launcher_terminal_command: str
    launcher_most_used_first: bool
    delete_logs_after_days: int

def ensure_user_config_exists() -> None:
    if not USER_CONFIG_PATH.exists():
        USER_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Not copy(): it keeps the permissions, and a package can be read-only.
        shutil.copyfile(DEFAULT_CONFIG_PATH, USER_CONFIG_PATH)


def ensure_preset_exists(preset_number: int) -> Path:
    """Return the path of the user's file for this preset.

    If the file does not exist, make a copy of the packaged one. An existing
    file is never changed.
    """
    user_path = USER_PRESETS_DIR / f"{preset_number}.toml"
    if user_path.exists():
        return user_path

    packaged_path = PACKAGED_PRESETS_DIR / f"{preset_number}.toml"
    if not packaged_path.exists():
        raise FileNotFoundError(
            f"Preset {preset_number} doesn't exist — no "
            f"'{user_path}' and no built-in template at '{packaged_path}'."
        )

    USER_PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(packaged_path, user_path)
    return user_path


def ensure_all_packaged_presets_exist() -> None:
    """Copy all packaged presets that the user does not have yet.

    Then the F4 key and the preset directory show all of them from the
    start. Existing files are never changed.
    """
    if not PACKAGED_PRESETS_DIR.exists():
        return
    for path in PACKAGED_PRESETS_DIR.glob("*.toml"):
        try:
            preset_number = int(path.stem)
        except ValueError:
            continue
        ensure_preset_exists(preset_number)


@contextlib.contextmanager
def _named_in_errors(path: Path):
    """Whatever is wrong with a settings file, the error says which one
    it is. The parser only knows the line, a missing key not even that."""
    try:
        yield
    except (KeyError, TypeError, ValueError) as e:
        if not hasattr(e, "__notes__"):  # said by an inner one, about its own file
            e.add_note(f"in {path}")
        raise


def load_toml(path: Path) -> dict:
    with _named_in_errors(path), open(path, "rb") as f:
        return tomllib.load(f)


def build_layout_from_preset(preset_number: int) -> Layout:
    preset_path = ensure_preset_exists(preset_number)
    with _named_in_errors(preset_path):
        return _build_layout(load_toml(preset_path), preset_number)


def _build_layout(data: dict, preset_number: int) -> Layout:
    boxes = []
    for box_data in data["box"]:
        w = box_data.get("w")
        fw = box_data.get("fw")
        h = box_data.get("h")
        fh = box_data.get("fh")
        # A box needs one of w/fw and one of h/fh, see layout.py.
        if (w is None) == (fw is None):
            raise ValueError(
                f"box {box_data['name']!r} in preset {preset_number} needs "
                f"exactly one of w (ratio) or fw (fixed columns), not "
                f"{'both' if w is not None else 'neither'}"
            )
        if (h is None) == (fh is None):
            raise ValueError(
                f"box {box_data['name']!r} in preset {preset_number} needs "
                f"exactly one of h (ratio) or fh (fixed rows), not "
                f"{'both' if h is not None else 'neither'}"
            )
        fh_auto = box_data.get("fh_auto", False)
        # fh_auto calculates fh, so it needs an fh and not a ratio (h).
        if fh_auto and fh is None:
            raise ValueError(
                f"box {box_data['name']!r} in preset {preset_number} sets "
                f"fh_auto but has no fh — fh_auto only makes sense on a "
                f"box that's already using fh (fixed rows)"
            )
        box = ModuleBox(
            name=box_data["name"],
            x=box_data["x"],
            y=box_data["y"],
            w=w,
            fw=fw,
            h=h,
            fh=fh,
            fh_auto=fh_auto,
            made_with_fh=fh if fh_auto else None,
        )
        boxes.append(box)

    cols, rows = _preset_size(data, preset_number)
    return Layout(boxes=boxes, cols=cols, rows=rows)


def _preset_size(data: dict, preset_number: int) -> tuple[int | None, int | None]:
    """The terminal size that the preset was made for, or (None, None)."""
    meta = data.get("preset", {})
    cols, rows = meta.get("cols"), meta.get("rows")
    if cols is None and rows is None:
        return None, None
    if not all(type(value) is int and value > 0 for value in (cols, rows)):
        raise ValueError(
            f"preset {preset_number}: cols and rows in [preset] must both be whole numbers "
            f"above 0, not {cols!r} and {rows!r}"
        )
    return cols, rows


def write_atomically(path: Path, text: str) -> None:
    """Replace the content of a file in one step.

    A crash or a full disk then cannot leave half a file. If the path is a
    symlink (a config in a dotfiles repository), the link stays and its
    target is replaced.
    """
    path = path.resolve()
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    if path.exists():
        shutil.copymode(path, tmp_path)
    tmp_path.replace(path)


def next_free_preset_number() -> int:
    """The lowest preset number that is not used.

    The packaged presets also count, because tuicc can copy them to the
    user's directory later.
    """
    existing = []
    for preset_dir in (USER_PRESETS_DIR, PACKAGED_PRESETS_DIR):
        if preset_dir.exists():
            for path in preset_dir.glob("*.toml"):
                try:
                    existing.append(int(path.stem))
                except ValueError:
                    continue
    return max(existing, default=0) + 1


def save_new_preset(layout: Layout) -> int:
    """Save the layout as a new preset and return its number.

    Existing presets are not changed. config.toml is also not changed, see
    set_active_preset().
    """
    preset_number = next_free_preset_number()
    save_layout_to_preset(layout, preset_number)
    return preset_number


def next_free_theme_preset_number() -> int:
    """The lowest theme preset number that is not used. There are no packaged
    theme files.
    """
    existing = []
    if USER_THEME_PRESETS_DIR.exists():
        for path in USER_THEME_PRESETS_DIR.glob("*.toml"):
            try:
                existing.append(int(path.stem))
            except ValueError:
                continue
    return max(existing, default=0) + 1


def save_new_theme_preset(theme_values: dict) -> int:
    """Save the theme as a new file and return its number.

    theme_values is the result of get_raw_theme_values().
    """
    preset_number = next_free_theme_preset_number()
    USER_THEME_PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    write_atomically(USER_THEME_PRESETS_DIR / f"{preset_number}.toml", tomli_w.dumps({"theme": theme_values}))
    return preset_number


def load_theme_preset(preset_number: int) -> dict:
    """preset_number's saved [theme] table, straight from disk."""
    path = USER_THEME_PRESETS_DIR / f"{preset_number}.toml"
    return load_toml(path).get("theme", {})


def available_theme_preset_numbers() -> list[int]:
    """The numbers of all saved theme presets, sorted."""
    numbers = []
    if USER_THEME_PRESETS_DIR.exists():
        for path in USER_THEME_PRESETS_DIR.glob("*.toml"):
            try:
                numbers.append(int(path.stem))
            except ValueError:
                continue
    return sorted(numbers)


def set_theme_colors(values: dict) -> None:
    """Write all roles of a theme preset into config.toml.

    Each role is one separate write that keeps the comments of the file.
    Themes change rarely, so 8 writes are not a problem.
    """
    for role, value in values.items():
        set_theme_color(role, value)


def save_layout_to_preset(layout: Layout, preset_number: int) -> None:
    """Replace the layout in an existing preset. F3 in resize mode uses this.

    tomli_w removes the comments from the file. The [preset] table stays,
    only cols and rows in it change.
    """
    USER_PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    path = USER_PRESETS_DIR / f"{preset_number}.toml"
    others = load_toml(path) if path.exists() else {}
    if layout.cols is not None:
        others["preset"] = {**others.get("preset", {}), "cols": layout.cols, "rows": layout.rows}
    write_atomically(path, tomli_w.dumps({**others, **boxes_to_toml_data(layout.boxes)}))


def pick_preset_for_size(cols: int, rows: int) -> int | None:
    """The best preset for a terminal of this size, or None.

    Only presets with a [preset] table (min_cols/min_rows) are compared. If
    there are none, [layout] preset from the config applies. Two computers
    with the same resolution can have a different number of cells, because
    their fonts are different, see
    CLAUDE/NOTES/design-decisions.md#preset-auto-select-by-size.

    The best preset is the largest one that fits. If two have the same size,
    the lower number is used.

    This function only reads. load_config() copies the packaged presets
    before.
    """
    best_number = None
    best_score = -1
    for number in available_preset_numbers():
        user_path = USER_PRESETS_DIR / f"{number}.toml"
        packaged_path = PACKAGED_PRESETS_DIR / f"{number}.toml"
        path = user_path if user_path.exists() else packaged_path
        if not path.exists():
            continue
        try:
            preset_meta = load_toml(path).get("preset")
        except (OSError, ValueError):
            continue  # one broken preset can't keep tuicc from starting with another
        if not preset_meta:
            continue
        min_cols = preset_meta.get("min_cols")
        min_rows = preset_meta.get("min_rows")
        if min_cols is None or min_rows is None:
            continue
        if cols < min_cols or rows < min_rows:
            continue
        score = min_cols * min_rows
        if score > best_score:
            best_score = score
            best_number = number
    return best_number


def available_preset_numbers() -> list[int]:
    """All preset numbers, packaged and user, sorted. F4 uses this list."""
    numbers = set()
    for preset_dir in (USER_PRESETS_DIR, PACKAGED_PRESETS_DIR):
        if preset_dir.exists():
            for path in preset_dir.glob("*.toml"):
                try:
                    numbers.add(int(path.stem))
                except ValueError:
                    continue
    return sorted(numbers)


# "[theme]", also with spaces in it or a comment behind it.
_SECTION_HEADER = re.compile(r"\[\s*([^\[\]]+?)\s*\]\s*(#.*)?")


def _patch_config_line(section: str, key: str, replacement_line: str) -> None:
    """Change one `key = ...` line in a [section] of config.toml.

    All other lines stay the same, also the comments. (tomli_w removes
    comments.) If the key or the section does not exist, it is added. If
    tuicc could not start with the result, the file is not changed and a
    ValueError is raised.
    """
    lines = USER_CONFIG_PATH.read_text(encoding="utf-8").splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    in_section = False
    section_found = False
    section_end = len(lines)
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("["):
            if in_section:
                section_end = i
            header = _SECTION_HEADER.fullmatch(stripped)
            in_section = header is not None and header[1] == section
            if in_section:
                section_found = True
            continue
        if in_section and re.match(rf"^{re.escape(key)}\s*=", stripped):
            lines[i] = replacement_line
            break
    else:
        if section_found:
            lines.insert(section_end, replacement_line)
        else:
            lines.append(f"\n[{section}]\n")
            lines.append(replacement_line)

    text = "".join(lines)
    tomllib.loads(text)
    write_atomically(USER_CONFIG_PATH, text)


def set_active_preset(preset_number: int) -> None:
    """Switches config.toml's [layout] preset over to preset_number."""
    _patch_config_line("layout", "preset", f"preset = {preset_number}\n")


def set_theme_color(role: str, value: str) -> None:
    """Write one [theme] role into config.toml.

    The value is a color name, a hex color or "inherit". The [R, G, B]
    format is possible only in the file.
    """
    # tomli_w.dumps() escapes the text. The user can type any character, and
    # a `"` would make the file incorrect.
    _patch_config_line("theme", role, tomli_w.dumps({role: value}))


def set_winrestore_name(slot: int, value: str) -> None:
    """Write the name of a saved layout into config.toml.

    An empty name gives the default "Slot <N>" again.
    """
    # Escape the text, see set_theme_color().
    key = f"name_{slot}"
    _patch_config_line("winrestore", key, tomli_w.dumps({key: value}))


_last_raw_config = {}


def _raw_config() -> dict:
    """The content of config.toml, or {} if there is no file.

    The help page reads this in each frame, and the user can change the file
    at the same time. While the file is not correct TOML, this returns the
    last correct content.
    """
    global _last_raw_config
    try:
        _last_raw_config = load_toml(USER_CONFIG_PATH)
    except tomllib.TOMLDecodeError:
        pass
    except OSError:
        _last_raw_config = {}
    return _last_raw_config


def get_raw_theme_values() -> dict:
    """The [theme] values as they are written in config.toml.

    The color editor shows them. Config.theme cannot be used, because it
    contains curses color numbers. If a role is not in the file, it is not
    in the result.
    """
    return _raw_config().get("theme", {})


def get_raw_navigation_keys() -> dict:
    """The [navigation.keys] values as they are written in config.toml.

    The help page shows them. Config.keybinds contains key codes, and a code
    cannot always be changed back into a name such as "Ctrl+L".
    """
    return _raw_config().get("navigation", {}).get("keys", {})


def get_raw_power_menu_actions() -> list[dict]:
    """The [[power_menu.action]] entries as they are written in config.toml,
    see get_raw_navigation_keys().
    """
    return _raw_config().get("power_menu", {}).get("action", [])


def _build_winrestore_names(user_data: dict) -> dict:
    """The names of the saved layouts: {1: name, 2: name, 3: name}.

    If a name is empty or not in the config, it is "Slot <N>".
    """
    winrestore_data = user_data.get("winrestore", {})
    return {
        n: winrestore_data.get(f"name_{n}") or f"Slot {n}"
        for n in range(1, WINRESTORE_SLOT_COUNT + 1)
    }


def _build_weather_config(user_data: dict) -> dict:
    """[weather] -> {"lat", "lon", "name", "code", "geoclue", "ip_approx"}.

    The section is optional. If it is there, it must have exactly one source
    for the location, or a ValueError is raised. tuicc does not select a
    source by itself, see
    CLAUDE/NOTES/design-decisions.md#weather-location-sources.

    The sources are:
    - lat and lon
    - location_file: a separate TOML file with lat and lon. The user can
      then publish config.toml without the location.
    - geoclue
    - ip_approx

    `code` is only a label, so it is not examined.
    """
    weather_data = user_data.get("weather")
    if weather_data is None:
        return {"lat": None, "lon": None, "name": None, "code": None, "geoclue": False, "ip_approx": False}
    lat = weather_data.get("lat")
    lon = weather_data.get("lon")
    name = weather_data.get("name")
    code = weather_data.get("code")
    geoclue = weather_data.get("geoclue", False)
    ip_approx = weather_data.get("ip_approx", False)
    location_file = weather_data.get("location_file")

    if (lat is None) != (lon is None):
        raise ValueError("[weather] lat and lon must both be set together")

    sources_set = sum([lat is not None, location_file is not None, geoclue, ip_approx])
    if sources_set > 1:
        raise ValueError(
            "[weather] more than one location source is set — use exactly one of "
            "lat+lon, location_file, geoclue = true, or ip_approx = true"
        )
    if sources_set == 0:
        raise ValueError(
            "[weather] is configured but no location source is set — "
            "set lat and lon, or location_file, or geoclue = true, or ip_approx = true"
        )

    if location_file is not None:
        file_path = Path(location_file).expanduser()
        if not file_path.is_file():
            raise ValueError(f"[weather] location_file={location_file!r} does not exist")
        file_data = load_toml(file_path)
        lat = file_data.get("lat")
        lon = file_data.get("lon")
        if lat is None or lon is None:
            raise ValueError(f"[weather] location_file={location_file!r} must set both lat and lon")

    return {"lat": lat, "lon": lon, "name": name, "code": code, "geoclue": geoclue, "ip_approx": ip_approx}


def _build_control_toggles(user_data: dict) -> list:
    """[[control.toggle]] -> a list of {"label", "shell_true", "states"}.

    A toggle has 2 or more states, so on/off and a cycle work the same way.
    Each state except the last needs a status_command. They run in sequence,
    and the first that succeeds is the current state. If none succeeds, it
    is the last state.

    A state without a necessary value raises a ValueError. The section is
    optional.
    """
    toggles = []
    for toggle_data in user_data.get("control", {}).get("toggle", []):
        label = toggle_data["label"]
        state_list = toggle_data["state"]
        if len(state_list) < 2:
            raise ValueError(
                f"control.toggle {label!r} has {len(state_list)} state(s) — "
                f"needs at least 2 (an on/off toggle is the 2-state case)"
            )
        states = []
        for i, state_data in enumerate(state_list):
            is_last = i == len(state_list) - 1
            status_command = state_data.get("status_command")
            if status_command is None and not is_last:
                raise ValueError(
                    f"control.toggle {label!r} state {state_data.get('name')!r} "
                    f"is missing status_command — only the LAST state may omit it "
                    f"(implied by elimination if no earlier state matches)"
                )
            states.append({
                "name": state_data["name"],
                "status_command": status_command,
                "command": state_data["command"],
                "color": resolve_color(state_data["color"]) if "color" in state_data else None,
            })
        toggles.append({
            "label": label,
            "shell_true": toggle_data.get("shell_true", False),
            "states": states,
        })
    return toggles


# The metrics that modules/sysmon.py can draw. An unknown metric in
# [[sysmon.block]] raises a ValueError, so that a typing error is not
# hidden.
SYSMON_METRICS = {"cpu", "ram", "disk", "load", "cputemp", "hot", "swap"}

# The default grid, used if the config has no [[sysmon.block]]. "load" and
# "swap" have no limits, see modules/sysmon.py.
DEFAULT_SYSMON_BLOCKS = [
    {"metric": "cpu", "enabled": True, "column": 1, "row": 1, "warning": 70, "urgent": 90, "label": None},
    {"metric": "cputemp", "enabled": True, "column": 1, "row": 2, "warning": 75, "urgent": 90, "label": None},
    {"metric": "hot", "enabled": True, "column": 1, "row": 3, "warning": 75, "urgent": 90, "label": None},
    {"metric": "ram", "enabled": True, "column": 2, "row": 1, "warning": 75, "urgent": 90, "label": None},
    {"metric": "disk", "enabled": True, "column": 2, "row": 2, "warning": 80, "urgent": 95, "label": None},
    {"metric": "load", "enabled": True, "column": 3, "row": 1, "warning": None, "urgent": None, "label": None},
    {"metric": "swap", "enabled": True, "column": 3, "row": 2, "warning": None, "urgent": None, "label": None},
]


def _build_sysmon_blocks(user_data: dict) -> list:
    """[[sysmon.block]] -> a list of {"metric", "enabled", "column", "row",
    "warning", "urgent", "label"}.

    If there are no entries, the result is DEFAULT_SYSMON_BLOCKS. "row"
    gives only the sequence in the column, so there can be numbers that are
    not used. If warning and urgent are None, the metric has no color
    limits. See CLAUDE/NOTES/design-decisions.md#sysmon-stats-grid.
    """
    raw_blocks = user_data.get("sysmon", {}).get("block")
    if not raw_blocks:
        return [dict(b) for b in DEFAULT_SYSMON_BLOCKS]

    blocks = []
    claimed_positions = {}  # (column, row) -> metric that already claimed it, for the collision check below
    for entry in raw_blocks:
        metric = entry.get("metric")
        if metric not in SYSMON_METRICS:
            raise ValueError(
                f"[[sysmon.block]] has metric={metric!r} — must be one of {sorted(SYSMON_METRICS)}"
            )
        enabled = entry.get("enabled", True)
        column = entry.get("column", 1)
        row = entry.get("row", 1)
        if enabled:
            position = (column, row)
            if position in claimed_positions:
                raise ValueError(
                    f"[[sysmon.block]] metric={metric!r} collides with "
                    f"metric={claimed_positions[position]!r} at column={column}, row={row} — "
                    f"each enabled block needs its own (column, row)"
                )
            claimed_positions[position] = metric
        blocks.append({
            "metric": metric,
            "enabled": enabled,
            "column": column,
            "row": row,
            "warning": entry.get("warning"),
            "urgent": entry.get("urgent"),
            "label": entry.get("label"),
        })
    return blocks


def load_config(preset_override: int | None = None) -> Config:
    """Read and examine the configuration.

    preset_override replaces [layout] preset for this run only. It comes
    from pick_preset_for_size() and depends on the current screen, so it is
    not written to the file.
    """
    ensure_user_config_exists()
    ensure_all_packaged_presets_exist()
    with _named_in_errors(USER_CONFIG_PATH):
        return _build_config(load_toml(USER_CONFIG_PATH), preset_override)


def _build_config(user_data: dict, preset_override: int | None) -> Config:
    preset_number = preset_override if preset_override is not None else user_data["layout"]["preset"]
    layout = build_layout_from_preset(preset_number)

    tab_order_mode = user_data["navigation"]["tab_order"]
    provider_name = user_data["wm"]["provider"]
    total_workspaces = user_data["wm"]["total_workspaces"]
    # The default is "autodetect": the workspace names come from the config
    # of the WM, see wm_config_parser.py. "manual" is for names that are not
    # written there, for example if a script makes them. In both modes,
    # workspaces that exist are also shown, see sidebar.slot_ids().
    workspace_mode = user_data["wm"].get("workspace_mode", "autodetect")
    workspace_names = user_data["wm"].get("workspace_names")
    if workspace_mode not in ("autodetect", "manual"):
        raise ValueError(
            f'[wm] workspace_mode must be "autodetect" or "manual", got {workspace_mode!r}'
        )
    if workspace_mode == "manual" and not workspace_names:
        raise ValueError(
            '[wm] workspace_mode = "manual" but workspace_names is empty or not set — '
            "list the workspace names/numbers to show, e.g. "
            'workspace_names = ["1", "2", "chat"]'
        )
    # False: "8:VIII" is shown as "VIII". The position in the sidebar
    # already shows the number. True: the full name is shown.
    show_workspace_number = user_data["wm"].get("show_workspace_number", False)
    self_app_id = user_data["wm"].get("self_app_id") or None
    return_to_origin = user_data["wm"].get("return_to_origin", False)
    fullscreen_only = user_data["wm"].get("fullscreen_only", False)

    theme = {}
    for role, value in user_data["theme"].items():
        theme[role] = resolve_color(value)

    keybinds = {}
    for action, key_name in user_data["navigation"]["keys"].items():
        keybinds[action] = resolve_key(key_name)
    # The user's config.toml can be older than a key. tuicc copies the
    # default file only one time and does not add new keys to it. Thus each
    # key that came later needs a default here.
    keybinds.setdefault("new_preset", resolve_key("F5"))
    # For browsing in connectivity.py.
    keybinds.setdefault("scan", resolve_key("s"))
    # For WiFi in connectivity.py.
    keybinds.setdefault("wifi_forget", resolve_key("f"))
    keybinds.setdefault("wifi_connect_hidden", resolve_key("h"))
    keybinds.setdefault("wifi_power_toggle", resolve_key("p"))
    # For Bluetooth in connectivity.py. The power key is the same as for
    # WiFi, because both headers show "[P]WR".
    keybinds.setdefault("bt_power_toggle", resolve_key("p"))
    keybinds.setdefault("bt_pairable_toggle", resolve_key("a"))
    keybinds.setdefault("bt_trust_toggle", resolve_key("t"))
    # Shows or hides the password while the user types. It cannot be a
    # letter, because a letter becomes part of the password. It also cannot
    # be a Ctrl combination, because global shortcuts run first (Ctrl+R is
    # Reboot).
    keybinds.setdefault("wifi_passphrase_visibility_toggle", resolve_key("Tab"))
    # Changes the theme from anywhere. cycle_preset is a different key,
    # because it changes the layout.
    keybinds.setdefault("cycle_theme_preset", resolve_key("F7"))
    # These move the target workspace of the launcher. Up/Down move between
    # the apps.
    keybinds.setdefault("launcher_previous_workspace", resolve_key("PgUp"))
    keybinds.setdefault("launcher_next_workspace", resolve_key("PgDn"))

    quick_actions = []
    for action_data in user_data["quick_actions"]["action"]:
        quick_actions.append({
            "label": action_data["label"],
            "icon": action_data.get("icon", ""),
            "command": action_data["command"],
            "confirm": action_data.get("confirm", False),
            "shell_true": action_data.get("shell_true", False),
            # If True, tuicc hides after the action, or after the user
            # confirms it.
            "exit_after": action_data.get("exit_after", True),
        })

    power_menu_actions = []
    for action_data in user_data["power_menu"]["action"]:
        power_menu_actions.append({
            "label": action_data["label"],
            "shortcut": action_data.get("shortcut"),
            "icon": action_data.get("icon", ""),
            "command": action_data["command"],
            "confirm": action_data.get("confirm", False),
            "confirm_text": action_data.get("confirm_text"),
            "shell_true": action_data.get("shell_true", False),
        })

    # Global shortcuts work in all modules. They are collected here, because
    # the check for duplicate keys needs all keys of all modules.
    global_shortcuts = {}
    used_by = {code: name for name, code in keybinds.items()}  # key_code -> name of what already claimed it
    for i, action in enumerate(power_menu_actions):
        if action["shortcut"] is None:
            continue
        key_code = resolve_key(action["shortcut"])
        item_id = f"power_menu:{i}"
        if key_code in used_by:
            raise KeyError(
                f"shortcut {action['shortcut']!r} for power_menu action "
                f"'{action['label']}' collides with '{used_by[key_code]}' — "
                f"each key can only be bound once"
            )
        used_by[key_code] = item_id
        global_shortcuts[key_code] = {"target_kind": "power_action", "item_id": item_id}

    winrestore_names = _build_winrestore_names(user_data)

    rwb_time_format = user_data["rwb"]["time_format"]
    rwb_date_format = user_data["rwb"]["date_format"]
    weather_config = _build_weather_config(user_data)
    terminal_apps = set(user_data["title_condense"]["terminal_apps"])
    browser_apps = set(user_data["title_condense"]["browser_apps"])
    browser_title_names = set(user_data["title_condense"]["browser_title_names"])
    vim_mode = user_data["navigation"]["vim_mode"]
    wifi_backend_name = user_data["network"]["wifi_backend"]
    bluetooth_backend_name = user_data["network"]["bluetooth_backend"]
    # [audio] is optional. PipeWire with wpctl is the default, because most
    # sway and i3 desktops use it.
    audio_backend_name = user_data.get("audio", {}).get("audio_backend", "wpctl")
    control_toggles = _build_control_toggles(user_data)
    sysmon_blocks = _build_sysmon_blocks(user_data)
    # The number of rows that a list shows before it scrolls. Each box has
    # its own value.
    sysmon_visible_slots = user_data.get("sysmon", {}).get("visible_slots", DEFAULT_VISIBLE_SLOTS)
    media_visible_slots = user_data.get("media", {}).get("visible_slots", DEFAULT_VISIBLE_SLOTS)
    # WiFi and Bluetooth share one value, because they are in the same box.
    connectivity_visible_slots = user_data.get("connectivity", {}).get("visible_slots", DEFAULT_VISIBLE_SLOTS)

    launcher_terminal_command = user_data.get("launcher", {}).get("terminal_command", "")
    try:
        shlex.split(launcher_terminal_command)
    except ValueError as e:
        raise ValueError(f"[launcher] terminal_command {launcher_terminal_command!r} is not valid shell syntax: {e}") from e

    launcher_most_used_first = user_data.get("launcher", {}).get("most_used_first", True)
    if not isinstance(launcher_most_used_first, bool):
        raise ValueError(f"[launcher] most_used_first must be true or false, got {launcher_most_used_first!r}")

    delete_logs_after_days = user_data.get("logs", {}).get("delete_after_days", 30)
    # Not isinstance(): true counts as an int, and would mean one day.
    if type(delete_logs_after_days) is not int or delete_logs_after_days < 0:
        raise ValueError(
            f"[logs] delete_after_days must be a whole number of days, or 0 for never, got {delete_logs_after_days!r}"
        )

    return Config(
        layout=layout,
        preset_number=preset_number,
        tab_order=tab_order_mode,
        provider_name=provider_name,
        total_workspaces=total_workspaces,
        workspace_mode=workspace_mode,
        workspace_names=workspace_names,
        show_workspace_number=show_workspace_number,
        self_app_id=self_app_id,
        return_to_origin=return_to_origin,
        fullscreen_only=fullscreen_only,
        theme=theme,
        keybinds=keybinds,
        quick_actions=quick_actions,
        rwb_time_format=rwb_time_format,
        rwb_date_format=rwb_date_format,
        weather_lat=weather_config["lat"],
        weather_lon=weather_config["lon"],
        weather_name=weather_config["name"],
        weather_city_code=weather_config["code"],
        weather_geoclue=weather_config["geoclue"],
        weather_ip_approx=weather_config["ip_approx"],
        terminal_apps=terminal_apps,
        browser_apps=browser_apps,
        browser_title_names=browser_title_names,
        vim_mode=vim_mode,
        wifi_backend_name=wifi_backend_name,
        bluetooth_backend_name=bluetooth_backend_name,
        audio_backend_name=audio_backend_name,
        power_menu_actions=power_menu_actions,
        global_shortcuts=global_shortcuts,
        winrestore_names=winrestore_names,
        control_toggles=control_toggles,
        sysmon_blocks=sysmon_blocks,
        sysmon_visible_slots=sysmon_visible_slots,
        media_visible_slots=media_visible_slots,
        connectivity_visible_slots=connectivity_visible_slots,
        launcher_terminal_command=launcher_terminal_command,
        launcher_most_used_first=launcher_most_used_first,
        delete_logs_after_days=delete_logs_after_days,
    )
