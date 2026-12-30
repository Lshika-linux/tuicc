"""How often each app was started from the launcher, by the name of its
.desktop file. The launcher puts the ones used most first, see
modules/launcher.py's filter_apps().
"""

import tomllib
from pathlib import Path

import tomli_w

from tuicc.config import write_atomically

LAUNCHES_PATH = Path.home() / ".config" / "tuicc" / "launches.toml"

HEADER = """\
# How often you started each app from tuicc's launcher. The more often, the
# higher it is in the results. Delete a line, or the whole file, to start over.
# To turn this off, set most_used_first = false under [launcher] in config.toml.

"""


def load() -> dict[str, int]:
    """{app: how often}. Raises ValueError if the file has a mistake in it."""
    try:
        counts = tomllib.loads(LAUNCHES_PATH.read_text(encoding="utf-8"))
        for app, count in counts.items():
            # Not isinstance(): true counts as an int.
            if type(count) is not int or count < 0:
                raise ValueError(f"{app} = {count!r} is not a number of launches")
    except FileNotFoundError:
        return {}
    except ValueError as e:
        raise ValueError(f"{LAUNCHES_PATH.name}: {e}") from e
    return counts


def add(app: str) -> dict[str, int]:
    """Count one more start of an app and return the new counts.

    The file is read again before that, because a different tuicc or the
    user can change it. If the file contains a mistake, it is not changed,
    see load().
    """
    counts = load()
    counts[app] = counts.get(app, 0) + 1
    by_count = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    LAUNCHES_PATH.parent.mkdir(parents=True, exist_ok=True)
    write_atomically(LAUNCHES_PATH, HEADER + tomli_w.dumps(by_count))
    return counts
