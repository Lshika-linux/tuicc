"""Deletes the logs nobody is going to read any more: every app tuicc
starts leaves one behind (pending_moves.SPAWN_LOG_DIR), and so does every
crash of its own.
"""

import os
import re
from pathlib import Path

# How main.py and pending_moves.py name them; the number is the time.
# Whatever else is in that folder isn't tuicc's to delete.
LOG_NAME = re.compile(r"(launcher|winrestore|crash)_(.+_)?\d{10,}\.log")

DAY_SECONDS = 24 * 60 * 60


def delete(directory: Path, after_days: int, now: float) -> None:
    """after_days counts from the last thing written to a log, so an app
    that has been open for weeks and still prints something keeps its
    own. 0 means never.

    One that can't be deleted doesn't stop the rest: the first error is
    raised once all of them have been tried.
    """
    if after_days == 0:
        return
    try:
        entries = list(os.scandir(directory))
    except FileNotFoundError:  # nothing has been logged yet
        return
    first_error = None
    for entry in entries:
        try:
            if (LOG_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)
                    and now - entry.stat(follow_symlinks=False).st_mtime > after_days * DAY_SECONDS):
                os.unlink(entry.path)
        except FileNotFoundError:  # another tuicc was faster
            pass
        except OSError as e:
            first_error = first_error or e
    if first_error is not None:
        raise first_error
