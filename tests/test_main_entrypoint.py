"""Regression test for main.py's sys.path setup.

main.py adds its own src/ to sys.path so `import tuicc...` works without
installing the package. This has to be resolved relative to main.py's
own location (via __file__), not the caller's current working directory
— otherwise launching tuicc from anywhere other than the repo root (e.g.
a WM keybind spawning a terminal with a different default cwd) fails
with "No module named 'tuicc'".

This can only be tested by actually running main.py as a subprocess from
an unrelated cwd — __file__ only means anything when the file is really
executed, not when its contents are imported or exec'd from elsewhere.
"""

import os
import pty
import re
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
MAIN_PY = REPO_ROOT / "main.py"


def test_imports_succeed_when_launched_from_an_unrelated_directory(tmp_path):
    # tmp_path is guaranteed to not be the repo root — the actual scenario
    # that broke: a WM keybind spawning tuicc from $HOME (or wherever),
    # not from inside the tuicc checkout.
    # A home of its own, because failing leaves a crash log there.
    result = subprocess.run(
        [sys.executable, str(MAIN_PY)],
        cwd=tmp_path,
        env={**os.environ, "HOME": str(tmp_path)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )

    # main.py is expected to fail here regardless — this sandbox has no
    # real WM connection or TTY for curses to attach to. What matters is
    # *why* it fails: it must get past every `import tuicc...` first.
    # A ModuleNotFoundError for tuicc specifically would mean the src/
    # path resolution broke and regressed to being cwd-dependent again.
    assert "ModuleNotFoundError: No module named 'tuicc'" not in result.stderr


def _read_until(terminal, text, seconds=10):
    os.set_blocking(terminal, False)
    seen = ""
    deadline = time.monotonic() + seconds
    while text not in seen and time.monotonic() < deadline:
        try:
            seen += os.read(terminal, 65536).decode(errors="replace")
        except BlockingIOError:
            time.sleep(0.02)
        except OSError:  # the other side is gone
            break
    return seen


def test_a_typo_in_the_config_is_shown_until_it_has_been_read(tmp_path):
    # The terminal window of a tuicc started by a key closes together
    # with it, so ending right away would mean ending without a word.
    config = tmp_path / ".config/tuicc/config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[layout]\npreset = 1\n[wm]\nprovider = sway\n')
    terminal, tuiccs_side = pty.openpty()
    tuicc = subprocess.Popen(
        [sys.executable, str(MAIN_PY)], cwd=tmp_path,
        env={**os.environ, "HOME": str(tmp_path), "TERM": "xterm-256color"},
        stdin=tuiccs_side, stdout=tuiccs_side, stderr=tuiccs_side, start_new_session=True,
    )
    os.close(tuiccs_side)
    try:
        shown = _read_until(terminal, "Press Enter to close")

        assert "Press Enter to close" in shown
        assert "line 4" in shown
        assert str(config) in shown
        crash_log = Path(re.search(r"Details: (\S+)", shown)[1])
        assert "line 4" in crash_log.read_text()
        assert tuicc.poll() is None  # still there

        os.write(terminal, b"\n")
        assert tuicc.wait(10) == 1
    finally:
        tuicc.kill()
        tuicc.wait()
        os.close(terminal)
