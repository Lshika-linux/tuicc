"""A window manager just for testing: sway without a screen, or i3 in a
virtual X server.

It never touches the session you are working in. Every instance has a
home directory, a runtime directory and a D-Bus of its own and runs in
its own network and mount namespace, so tuicc and the apps in it

- don't see your files, config or running apps,
- can't reach the network, or the real iwd/BlueZ to register agents with,
- can't take an X display number the real session uses,
- don't write into the system log, and leave no core dump when they crash.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

# On every process started here, however far it detaches itself: how
# stop() finds what to kill, and nothing else.
MARKER = "TUICC_LIVE_TEST"

SELF_APP_ID = "tuicc_scratch"
WORKSPACES = {
    number: f"{number}:{roman}"
    for number, roman in enumerate(["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"], start=1)
}

NEEDS = {
    "sway": ["sway", "foot", "footclient"],
    "i3": ["i3", "Xvfb"],
    "both": ["kitty", "unshare", "setpriv", "prlimit", "dbus-run-session", "ip"],
}

# Belongs to the session this is started from.
SESSION_VARIABLES = (
    "SWAYSOCK", "I3SOCK", "WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
    "XDG_SEAT", "XDG_VTNR", "XDG_SESSION_ID", "XDG_CURRENT_DESKTOP", "SSH_AUTH_SOCK", "SSH_ASKPASS",
    "TERMINAL", "TUICC_LAUNCH",
)

# tuicc reads the workspace names from the bindsym lines.
CONFIG = """
for_window [{name}="{self_app_id}"] floating enable
{size_rules}
for_window [{name}="zzwmfloats"] floating enable
for_window [{name}="zzrouted"] move container to workspace number {routed}
for_window [{name}="zzparked"] move scratchpad
font pango:monospace 10
default_border pixel 2
focus_on_window_activation smart
{workspace_binds}
{outputs}
"""

# What install.sh sets up for a fullscreen tuicc.
FULLSCREEN_RULES = """
for_window [{name}="{self_app_id}"] move position 0 0
for_window [{name}="{self_app_id}"] resize set 100 ppt 100 ppt
for_window [{name}="{self_app_id}"] fullscreen enable
"""
WINDOW_RULES = """
for_window [{name}="{self_app_id}"] resize set 1600 px 900 px
for_window [{name}="{self_app_id}"] move position center
"""

# Knows no services to start. The usual one starts desktop portals as
# soon as a terminal asks for the color scheme.
BUS_CONFIG = """<busconfig>
  <type>session</type>
  <listen>unix:dir={runtime}</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""

SCREENS = ((1920, 1080), (1280, 1024))  # side by side
SECOND_SCREEN_WORKSPACE = 5
ROUTED_WORKSPACE = 7  # where the WM's config sends the app "zzrouted"


def missing_programs(kind: str) -> list[str]:
    return [program for program in NEEDS["both"] + NEEDS[kind] if shutil.which(program) is None]


class IsolatedWM:
    def __init__(self, kind: str, directory: Path, screens: int = 1, autotiling: bool = True, fullscreen: bool = True):
        self.kind = kind
        self.directory = directory
        self.screens = screens
        self.autotiling = autotiling and shutil.which("autotiling-rs") is not None
        self.fullscreen = fullscreen
        self.home = directory / "home"
        self.runtime = directory / "run"
        self.log = directory / "wm.log"
        self.socket = None
        self._marker = f"{os.getpid()}-{directory.name}"

    # ---------- setup

    def _environment(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in SESSION_VARIABLES and not k.startswith("KITTY_")}
        env.update({
            MARKER: self._marker,
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "XDG_DATA_HOME": str(self.home / ".local/share"),
            "XDG_STATE_HOME": str(self.home / ".local/state"),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={self.runtime}/no-system-bus",
            # Without this pactl starts a server of its own every time.
            "PULSE_SERVER": f"unix:{self.runtime}/no-pulseaudio",
            "WLR_BACKENDS": "headless",
            "WLR_LIBINPUT_NO_DEVICES": "1",
            "WLR_HEADLESS_OUTPUTS": str(self.screens),
            "LP_NUM_THREADS": "1",  # kitty draws in software in Xvfb, by default on every core
        })
        gpu = next(iter(sorted(Path("/dev/dri").glob("renderD*"))), None)
        if gpu is not None:
            env["WLR_RENDER_DRM_DEVICE"] = str(gpu)
        return env

    def _config(self) -> str:
        names = {"name": "app_id" if self.kind == "sway" else "class", "self_app_id": SELF_APP_ID}
        positions = [(0, 0), (SCREENS[0][0], 0)][:self.screens]
        if self.kind == "sway":
            outputs = [f"output HEADLESS-{i} resolution {w}x{h} position {x} {y}"
                       for i, ((w, h), (x, y)) in enumerate(zip(SCREENS, positions), start=1)]
            second = "HEADLESS-2"
        else:
            outputs = ["fake-outputs " + ",".join(f"{w}x{h}+{x}+{y}" for (w, h), (x, y) in zip(SCREENS, positions)),
                       f"ipc-socket {self.runtime}/i3.sock"]
            second = "fake-1"
        if self.screens == 2:
            outputs.append(f"workspace {WORKSPACES[SECOND_SCREEN_WORKSPACE]} output {second}")
        if self.autotiling:
            outputs.append("exec autotiling-rs")
        return CONFIG.format(
            size_rules=(FULLSCREEN_RULES if self.fullscreen else WINDOW_RULES).format(**names),
            workspace_binds="\n".join(f"bindsym Mod4+{n % 10} workspace number {name}" for n, name in WORKSPACES.items()),
            routed=WORKSPACES[ROUTED_WORKSPACE], outputs="\n".join(outputs), **names,
        )

    def start(self) -> "IsolatedWM":
        for sub in (".config", ".cache", ".local/share/applications", ".local/state"):
            (self.home / sub).mkdir(parents=True)
        self.runtime.mkdir()
        self.runtime.chmod(0o700)
        config, bus_config = self.directory / "config", self.directory / "bus.conf"
        config.write_text(self._config())
        bus_config.write_text(BUS_CONFIG.format(runtime=self.runtime))

        run = f'exec dbus-run-session --config-file="{bus_config}" -- {self.kind} -c "{config}"'
        if self.kind == "i3":
            width = sum(w for w, _ in SCREENS[:self.screens])
            # /tmp/.X<number>-lock is shared with everybody, so the number
            # has to be one nobody else has: the shell's pid, more or less.
            run = (f"n=$(( $$ % 50000 + 100 )); Xvfb :$n -screen 0 {width}x{SCREENS[0][1]}x24 -nolisten tcp & "
                   f"while [ ! -S /tmp/.X11-unix/X$n ]; do sleep 0.05; done; export DISPLAY=:$n; {run}")
        # The rights inside the namespace are for the mounts and must be
        # gone when the apps start: bubblewrap refuses to run with them.
        # A core limit of 1 is the kernel's special value for "don't even
        # hand it to systemd-coredump".
        starter = subprocess.Popen(
            ["prlimit", "--core=1", "unshare", "--user", "--map-current-user", "--keep-caps", "--net", "--mount", "sh", "-c",
             "ip link set lo up; mount -t tmpfs -o mode=1777 tmpfs /tmp/.X11-unix; "
             "[ ! -d /run/systemd/journal ] || mount -t tmpfs tmpfs /run/systemd/journal; "
             'exec setpriv --ambient-caps=-all --inh-caps=-all sh -c "$1"', "sh", run],
            env=self._environment(), cwd=self.home, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=self.log.open("wb"), stderr=subprocess.STDOUT,
        )
        pattern = "sway-ipc.*.sock" if self.kind == "sway" else "i3.sock"
        for _ in range(100):
            self.socket = next(iter(self.runtime.glob(pattern)), None)
            if self.socket is not None:
                time.sleep(0.4)
                return self
            if starter.poll() is not None:
                break
            time.sleep(0.1)
        self.stop()
        raise RuntimeError(f"{self.kind} did not start:\n{self.log.read_text(errors='replace')[-2000:]}")

    # ---------- teardown

    def _processes(self) -> list[int]:
        """Everything started in here that is still running."""
        marker = f"{MARKER}={self._marker}".encode()
        found = []
        for entry in Path("/proc").iterdir():
            try:
                if entry.name.isdigit() and marker in (entry / "environ").read_bytes().split(b"\0"):
                    found.append(int(entry.name))
            except OSError:  # gone, or somebody else's
                pass
        return found

    def stop(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in self._processes():
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
            for _ in range(20):
                if not self._processes():
                    return
                time.sleep(0.05)


if __name__ == "__main__":
    sys.exit("This is a part of run.py.")
