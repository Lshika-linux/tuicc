"""Finds the terminal to run a Terminal=true app in (htop, vim): such a
.desktop entry only names the program, whoever starts it has to supply
the terminal around it.
"""

import os
import shlex
import shutil

from tuicc.procmon import PROC_PATH, read_stat_fields

# Sit between tuicc and the real terminal without being one.
_MULTIPLEXERS = {"tmux", "screen", "zellij"}


def terminal_argv(configured: str) -> list[str] | None:
    """What goes in front of a terminal app's own command: [launcher]
    terminal_command if set, else $TERMINAL, else the terminal tuicc
    itself is running in. None if none of them is there.

    A single word gets "-e" added, which nearly every terminal takes. One
    that needs something else is written out in full ("gnome-terminal --").
    """
    for command in (configured, os.environ.get("TERMINAL", "")):
        argv = shlex.split(command)
        if argv:
            return argv if len(argv) > 1 else [*argv, "-e"]
    own = own_terminal(os.getpid())
    return [own, "-e"] if own is not None else None


def own_terminal(pid: int, proc_path: str = PROC_PATH) -> str | None:
    """The terminal pid runs in: its first ancestor that isn't attached
    to the same tty, since that one holds the tty's other end. By name
    and through $PATH, because the running binary may be one a package
    wraps in a script (NixOS).
    """
    fields = read_stat_fields(pid, proc_path)
    tty = fields[4] if fields is not None else "0"
    if tty == "0":
        return None  # not in a terminal at all
    while fields is not None and fields[4] == tty:
        pid = int(fields[1])  # parent
        fields = read_stat_fields(pid, proc_path)
    try:
        with open(f"{proc_path}/{pid}/cmdline", errors="replace") as f:
            name = os.path.basename(f.read().split("\0")[0])
    except OSError:
        return None
    return name if name not in _MULTIPLEXERS and shutil.which(name) else None
