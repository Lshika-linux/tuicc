"""Finds the terminal to run a Terminal=true app in (htop, vim): such a
.desktop entry only names the program, whoever starts it has to supply
the terminal around it. And the folder an open terminal is in.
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


def shell_directory(pid: int, proc_path: str = PROC_PATH) -> str | None:
    """The folder the shell in terminal pid is in, None if pid isn't a
    terminal or that folder is gone. A terminal is what has a child
    leading a session on a tty of its own. With tabs or splits there are
    several, then the first one it opened counts.
    """
    shells = []
    for name in os.listdir(proc_path):
        fields = read_stat_fields(int(name), proc_path) if name.isdigit() else None
        if fields is not None and int(fields[1]) == pid and fields[3] == name and fields[4] != "0":
            shells.append((int(fields[19]), name))
    if not shells:
        return None
    try:
        directory = os.readlink(f"{proc_path}/{min(shells)[1]}/cwd")
    except OSError:
        return None
    return directory if os.path.isdir(directory) else None
