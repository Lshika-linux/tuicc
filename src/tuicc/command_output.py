"""Runs a program and returns its output.

If the program fails, the error contains its own message. The output does
not depend on the language of the user.
"""

import os
import subprocess


def command_output(*command, timeout=5) -> str:
    """The output of a program (stdout).

    If the program reports an error, raise a RuntimeError with the last line
    of its stderr. If it is not installed, raise a FileNotFoundError.

    LC_ALL is C.UTF-8, so that the output is "Sink #1" and "0.50" in all
    languages. Plain "C" would replace letters such as "č" in device names
    with "?".
    """
    env = {**os.environ, "LC_ALL": "C.UTF-8", "LANGUAGE": ""}
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout, env=env)
    except FileNotFoundError:
        raise FileNotFoundError(f"{command[0]} is not installed") from None
    if result.returncode != 0:
        said = result.stderr.strip().splitlines()
        raise RuntimeError(said[-1] if said else f"{command[0]} failed (exit code {result.returncode})")
    return result.stdout
