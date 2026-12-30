"""The color themes of tuicc and the function that selects the next one.

F4 on the colors page selects the next theme, and F5 saves the current
colors as a new one. There are two types:
- BUILTIN_THEME_PRESETS, in this file.
- The themes of the user, in ~/.config/tuicc/theme_presets/<N>.toml.
  config.py reads and writes them, so this file does not use the disk.

tuicc does not store which theme is active. next_preset() compares the
current colors with all themes. If the user changes one color, no theme
matches, and F4 starts from the first one.
"""

from tuicc.theme import THEME_ROLES

# The values have the same format as [theme] in config.toml. F4 uses the
# themes in this sequence.
#
# "background" is the official background color of the theme, with each RGB
# channel multiplied by 0.55. The background must not attract attention.
# This makes the color darker, but the hue and the saturation stay the same.
# Lower saturation is not a solution, because all themes then look gray.
# "Legacy" is already black, so it is not changed.
BUILTIN_THEME_PRESETS = {
    "Default": {
        "background": "inherit",
        "border": "#808080",
        "border_selected": "white",
        "text": "white",
        "accent": "cyan",
        "selected": "blue",
        "warning": "yellow",
        "urgent": "red",
    },
    "Dracula": {
        "background": "#16171e",
        "border": "#6272a4",
        "border_selected": "#bd93f9",
        "text": "#f8f8f2",
        "accent": "#8be9fd",
        "selected": "#50fa7b",
        "warning": "#f1fa8c",
        "urgent": "#ff5555",
    },
    "Nord": {
        "background": "#191d23",
        "border": "#4c566a",
        "border_selected": "#88c0d0",
        "text": "#e5e9f0",
        "accent": "#81a1c1",
        "selected": "#a3be8c",
        "warning": "#ebcb8b",
        "urgent": "#bf616a",
    },
    "Solarized Dark": {
        "background": "#00181e",
        "border": "#586e75",
        "border_selected": "#268bd2",
        "text": "#93a1a1",
        "accent": "#2aa198",
        "selected": "#859900",
        "warning": "#b58900",
        "urgent": "#dc322f",
    },
    "Gruvbox": {
        "background": "#161616",
        "border": "#504945",
        "border_selected": "#fe8019",
        "text": "#ebdbb2",
        "accent": "#83a598",
        "selected": "#b8bb26",
        "warning": "#fabd2f",
        "urgent": "#fb4934",
    },
    "One Dark": {
        "background": "#16181d",
        "border": "#5c6370",
        "border_selected": "#61afef",
        "text": "#abb2bf",
        "accent": "#56b6c2",
        "selected": "#98c379",
        "warning": "#e5c07b",
        "urgent": "#e06c75",
    },
    "Rose Pine": {
        "background": "#0e0d14",
        "border": "#6e6a86",
        "border_selected": "#c4a7e7",
        "text": "#e0def4",
        "accent": "#9ccfd8",
        "selected": "#ebbcba",
        "warning": "#f6c177",
        "urgent": "#eb6f92",
    },
    "Catppuccin Mocha": {
        "background": "#101019",
        "border": "#585b70",
        "border_selected": "#cba6f7",
        "text": "#cdd6f4",
        "accent": "#89dceb",
        "selected": "#a6e3a1",
        "warning": "#f9e2af",
        "urgent": "#f38ba8",
    },
    "Tokyo Night": {
        "background": "#0e0f15",
        "border": "#414868",
        "border_selected": "#7aa2f7",
        "text": "#c0caf5",
        "accent": "#7dcfff",
        "selected": "#9ece6a",
        "warning": "#e0af68",
        "urgent": "#f7768e",
    },
    # Only four colors: black for the background, white for text, yellow for
    # accents and warnings, red for the active box and for urgent text.
    "LEGACY": {
        "background": "#000000",
        "border": "#ffffff",
        "border_selected": "#ff0000",
        "text": "#ffffff",
        "accent": "#ffff00",
        "selected": "#ffff00",
        "warning": "#ffff00",
        "urgent": "#ff0000",
    },
}


def preset_cycle_list(user_presets: dict) -> list:
    """All themes in the sequence of F4, as (label, values): first the themes
    of tuicc, then those of the user by number.

    user_presets is {number: values} from config.py.
    """
    items = [(name, values) for name, values in BUILTIN_THEME_PRESETS.items()]
    for number in sorted(user_presets):
        items.append((f"Preset {number}", user_presets[number]))
    return items


def next_preset(current_values: dict, cycle_list: list):
    """The (label, values) of the theme after the current one, or None if the
    list is empty.

    Only the roles in THEME_ROLES are compared. If no theme matches, the
    result is the first one.
    """
    if not cycle_list:
        return None
    index = -1
    for i, (_name, values) in enumerate(cycle_list):
        if all(current_values.get(role) == values.get(role) for role in THEME_ROLES):
            index = i
            break
    next_index = (index + 1) % len(cycle_list)
    return cycle_list[next_index]
