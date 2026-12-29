"""Gives the tests a home folder of their own.

Where tuicc writes to (config, presets, logs, counted launches) is worked
out when it's imported, and that comes after this file. Otherwise a test
that forgets to redirect one of those paths, or that runs against broken
code, changes the real files of whoever runs it.
"""

import atexit
import os
import shutil
import tempfile

_home = tempfile.mkdtemp(prefix="tuicc-tests-home-")
atexit.register(shutil.rmtree, _home, ignore_errors=True)
os.environ["HOME"] = _home
