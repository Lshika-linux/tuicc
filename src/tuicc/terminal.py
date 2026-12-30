"""Finds the terminal to run a Terminal=true app in (htop, vim): such a
.desktop entry only names the program, whoever starts it has to supply
the terminal around it. And the folder an open terminal is in.
"""

import os
import shlex
import shutil

from tuicc.procmon import PROC_PATH, read_stat_fields

# These run between tuicc and the real terminal, but are not terminals.
_MULTIPLEXERS = {"tmux", "screen", "zellij"}


def terminal_argv(configured: str) -> list[str] | None:
    """The start of the command for an app that needs a terminal, or None if no
    terminal is found.

    The first of these is used: [launcher] terminal_command, $TERMINAL, the
    terminal of tuicc. If it is one word, "-e" is added, which almost all
    terminals accept. For others, the user writes the full command
    ("gnome-terminal --").
    """
    for command in (configured, os.environ.get("TERMINAL", "")):
        argv = shlex.split(command)
        if argv:
            return argv if len(argv) > 1 else [*argv, "-e"]
    own = own_terminal(os.getpid())
    return [own, "-e"] if own is not None else None


def own_terminal(pid: int, proc_path: str = PROC_PATH) -> str | None:
    """The terminal that contains a process: its first ancestor that is not on
    the same tty.

    The result is a name from $PATH and not the path of the running file. On
    NixOS, a script starts that file, and the script is necessary.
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
    """The folder of the shell in a terminal, or None if pid is not a terminal
    or the folder does not exist.

    A process is a terminal if one of its children has its own session on a
    tty. If there is more than one (tabs), the first one is used.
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
