"""Running a command-line tool for what it prints, the way every
parsed tool here needs it: a failure is an exception that carries the
tool's own words, and its output never depends on the user's language.
"""

import os
import subprocess


def command_output(*command, timeout=5) -> str:
    """The tool's stdout. Raises RuntimeError with the last line it
    wrote to stderr when it reports a failure, FileNotFoundError when
    it isn't installed.

    C.UTF-8 rather than C: both keep "Sink #1" and "0.50" from turning
    into "Cíl č. 1" and "0,50", but plain C would also replace every
    accented letter in a device's name with a question mark.
    """
    env = {**os.environ, "LC_ALL": "C.UTF-8", "LANGUAGE": ""}
    result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout, env=env)
    if result.returncode != 0:
        said = result.stderr.strip().splitlines()
        raise RuntimeError(said[-1] if said else f"{command[0]} failed (exit code {result.returncode})")
    return result.stdout
