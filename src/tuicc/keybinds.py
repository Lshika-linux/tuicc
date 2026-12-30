"""Changes the names of keys in the config into curses key codes.

- Special keys have a name: "Up", "Tab", "Enter", "F2".
- One character is the key itself. "A" and "a" are different keys.
- "Ctrl+<letter>" works. Ctrl with other keys does not, because terminals do
  not report it in the same way.
- "Shift+Tab" is the only combination with Shift, for the same reason.

This file needs no curses screen, so that tests can use it.
"""

import curses


SPECIAL_KEYS = {
    "Left": curses.KEY_LEFT,
    "Right": curses.KEY_RIGHT,
    "Up": curses.KEY_UP,
    "Down": curses.KEY_DOWN,
    "Tab": ord("\t"),
    "Shift+Tab": curses.KEY_BTAB,
    "Enter": 10,
    "Escape": 27,
    "Space": ord(" "),
    "Delete": curses.KEY_DC,
    "PgUp": curses.KEY_PPAGE,
    "PgDn": curses.KEY_NPAGE,
    # F keys are for modes such as resize. They do not conflict with Ctrl+
    # (global shortcuts) or with letters (launcher).
    **{f"F{n}": curses.KEY_F0 + n for n in range(1, 13)},
}


_KEY_NAMES_BY_CODE = {code: name for name, code in SPECIAL_KEYS.items()}


def key_label(code: int) -> str:
    """A short name for a key code, for messages such as "Y/N".

    A key code does not always show which key it is, for example with Ctrl+.
    The result is then "?".
    """
    if code in _KEY_NAMES_BY_CODE:
        return _KEY_NAMES_BY_CODE[code]
    if 32 <= code <= 126:
        return chr(code).upper()
    return "?"


def resolve_key(name: str) -> int:
    if name in SPECIAL_KEYS:
        return SPECIAL_KEYS[name]

    if name.startswith("Ctrl+"):
        letter = name[len("Ctrl+"):]
        if len(letter) == 1 and letter.isalpha():
            return ord(letter.upper()) - 64
        raise ValueError(
            f"Unknown key name: {name!r}. Ctrl+ combos are only supported "
            f"for a single letter, e.g. \"Ctrl+L\"."
        )

    if len(name) == 1:
        return ord(name)

    raise ValueError(
        f"Unknown key name: {name!r}. Expected one of "
        f"{list(SPECIAL_KEYS.keys())}, a single character, or \"Ctrl+<letter>\"."
    )
