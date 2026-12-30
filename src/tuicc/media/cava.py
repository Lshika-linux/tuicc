"""CavaReader: reads the bars of the visualizer from the program `cava`.

cava is not a domain, because it writes one line for each frame and does not
stop. main.py has one CavaReader. It starts the reader when music plays and
stops it when nothing plays.

cava cannot change the number of bars while it runs. Thus `bars` is fixed,
and modules/media.py cuts or fills the row.
"""

import subprocess
import threading
import time
from pathlib import Path

CONFIG_PATH = Path.home() / ".config" / "tuicc" / "cava.conf"

# The highest bar value (ascii_max_range of cava). The number of rows on the
# screen is not known here, so modules/media.py scales this value. 64 is
# sufficient for 8 rows with 8 steps each.
ASCII_MAX_RANGE = 64

# How long a cava that ended on its own is left alone. start() is called
# on every frame, so it would be started thirty times a second otherwise.
RETRY_SECONDS = 30.0

# The method is PipeWire, the same as in audio/wpctl.py. The sound is mono,
# because the rows show a more exact height and not two channels.
_CONFIG_TEMPLATE = """\
[general]
bars = {bars}
framerate = 30

[input]
method = pipewire
source = auto

[output]
method = raw
raw_target = /dev/stdout
data_format = ascii
ascii_max_range = {levels}
channels = mono
mono_option = average
"""


def parse_cava_line(line: str) -> list[int]:
    """Change one line of cava ("12;40;7;") into a list of bar heights."""
    return [int(v) for v in line.strip().split(";") if v]


class CavaReader:
    def __init__(self, bars: int = 24):
        self.bars = bars
        self._process = None
        self._thread = None
        self._lock = threading.Lock()
        self._frame = None  # list[int] | None: the last bar heights, 0..ASCII_MAX_RANGE
        self._error = None  # str | None: see get_error()
        # True after start() did not find cava. start() runs in each frame
        # while music plays, and it must not try again each time.
        self._binary_missing = False
        self._not_before = 0.0  # time.monotonic() of the next try, see RETRY_SECONDS

    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self):
        """Start cava. Do nothing if it already runs, if it is not installed,
        or shortly after an attempt that failed. Thus main.py can call this
        in each frame.
        """
        if self.is_running() or self._binary_missing or time.monotonic() < self._not_before:
            return
        self._not_before = time.monotonic() + RETRY_SECONDS
        with self._lock:
            self._frame = None
        try:
            self._write_config()
            self._process = subprocess.Popen(
                ["cava", "-p", str(CONFIG_PATH)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
        except FileNotFoundError:
            # cava is not installed. This is not an error, because the
            # visualizer is optional. The media module shows no movement.
            self._binary_missing = True
            self._process = None
            return
        except OSError as e:
            with self._lock:
                self._error = f"cava: {e.strerror}"
            return
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    def stop(self):
        """Stop cava. Do nothing if it does not run.

        terminate() lets cava close its connection to PipeWire. If it does
        not stop in time, kill() stops it.
        """
        self._not_before = 0.0
        # Before it ends, or _read_loop() takes that for a failure.
        process, self._process = self._process, None
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            self._thread = None
        with self._lock:
            self._frame = None
            self._error = None

    def get_frame(self):
        """The latest parsed line of bar heights, or None if cava isn't
        running or hasn't produced a line yet (right after start()).
        """
        with self._lock:
            return self._frame

    def get_error(self):
        """The reason if cava stopped or failed while it was running, or None.
        modules/media.py shows it. A missing program is not an error, see
        start().
        """
        with self._lock:
            return self._error

    def _write_config(self):
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(_CONFIG_TEMPLATE.format(bars=self.bars, levels=ASCII_MAX_RANGE))

    def _read_loop(self):
        """Read the lines of cava. This runs in its own thread until cava
        stops.

        All errors are caught and stored here. If not, the thread would end
        and get_error() would not know the reason.
        """
        process = self._process
        try:
            for line in process.stdout:
                if not line.strip():
                    continue
                heights = parse_cava_line(line)
                with self._lock:
                    self._frame = heights
                    self._error = None  # of the try before
        except Exception as e:
            with self._lock:
                self._error = str(e) or type(e).__name__
            return
        # The output ended. If stop() did this, self._process is already
        # None. If not, cava stopped without a request, which is an error.
        if self._process is process:
            stderr_output = process.stderr.read() if process.stderr else ""
            with self._lock:
                self._error = stderr_output.strip() or "cava exited unexpectedly"
