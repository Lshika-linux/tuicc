"""The apps the tests launch: one .desktop entry for each way a real app
goes about opening its window. CLAUDE/NOTES/design-decisions.md
#matching-windows-to-launches says which real apps do what.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from session import FLOATING_SPOT, PYTHON, XWINDOW, Session

REPO_MOCK = Path(__file__).resolve().parent.parent / "IFTNTSMWTISA.py"

SILENT = ">/dev/null 2>&1 </dev/null"


@dataclass(frozen=True)
class App:
    """search finds it in the launcher. script is what its Exec= runs,
    with {window:NAME} for a command that opens a window called NAME and
    {window:NAME:SECONDS} for one that closes again. window is the name
    of the one that has to end up in place, within `seconds`."""
    search: str
    script: str
    window: str
    seconds: float = 6
    desktop: str = ""               # further lines of the .desktop file
    windows: int = 1                # how many of that name there will be
    spot: tuple | None = FLOATING_SPOT  # where it goes when launched floating, None: wherever it likes
    spot_on_i3: tuple | None = None  # if that's somewhere else than on sway
    wm_floats: bool = False         # the WM floats it by itself, so "tiled" leaves it floating


SECOND_SPOT = (0.29, 0.29, 0.5, 0.5)  # while another window of the same launch is open

APPS = {
    "simple": App("zzsimple", "exec {window:zzsimple}", "zzsimple"),
    "other-name": App("zzother", "exec {window:something.else}", "something.else"),
    "slow": App("zzslow", "sleep 11; exec {window:zzslow}", "zzslow", 20),
    "in-terminal": App("zzterm", "test -t 1 || { echo 'not a terminal' >&2; exit 1; }; exec sleep infinity", "kitty",
                       desktop="Terminal=true\n"),

    # The window comes from another process than the launched one.
    "fast-parent": App("zzforks", "setsid {window:forked.real} & exit 0", "forked.real", 11),
    "detached": App("zzdetached", f"setsid {{window:detached.real}} {SILENT} & exit 0", "detached.real", 11),
    "no-trace": App("zznotrace", f"env -u TUICC_LAUNCH setsid {{window:zznotrace}} {SILENT} & exit 0", "zznotrace", 11,
                    desktop="StartupWMClass=ZZ No Trace\n"),
    "no-trace-parent-stays": App(
        "zzlinger", f"env -u TUICC_LAUNCH setsid {{window:zzlinger}} {SILENT} & exec sleep infinity", "zzlinger", 14),
    "running-copy": App("zzcopy", "{ask:zzcopy}", "zzcopy", 9),
    "running-copy-other-name": App("zzanother", "{ask:totally.different}", "totally.different", 11),

    # More than one window.
    "updater": App("zzupdater", "{window:zz.updater:2}; setsid {window:zz.app} & sleep 1", "zz.app", 12),
    "updater-stays": App("iftntsmwtisa", f"exec {PYTHON} {REPO_MOCK}", "iftntsmwtisa_real_app", 14, spot=SECOND_SPOT),
    "splash": App("zzsplash", "{window:zz.splash:1}; sleep 1; exec {window:zzsplash}", "zzsplash", 9),
    "with-dialog": App("zzdialog", "{x11:zzdialog.question} --dialog & sleep 2; exec {window:zzdialog}", "zzdialog", 8,
                       spot=SECOND_SPOT),
    "no-trace-two-windows": App(
        "zzpair", f"for i in 1 2; do env -u TUICC_LAUNCH setsid {{window:zzpair}} {SILENT} & done; exit 0", "zzpair", 11,
        windows=2, spot=None),

    # Windows with a will of their own, or the WM's.
    "routed": App("zzrouted", "exec {window:zzrouted}", "zzrouted"),
    "parked": App("zzparked", "exec {window:zzparked}", "zzparked"),
    "x11": App("zzeleven", "exec {x11:zzeleven}", "zzeleven", 8),
    "wants-focus": App("zzfocus", "exec {x11:zzfocus} --activate-after 0.5", "zzfocus", 8),
    "floated-by-wm": App("zzwmfloats", "exec {window:zzwmfloats}", "zzwmfloats", spot=None, wm_floats=True),
    "fixed-size": App("zzfixed", "exec {x11:zzfixed} --fixed 500x300", "zzfixed", 8, spot=(0.37, 0.36, 0.26, 0.28), wm_floats=True),
    # Only i3 minds the smallest size a window says it can take.
    "large-minimum": App("zzlarge", "exec {x11:zzlarge} --minimum 1200x800", "zzlarge", 8, spot_on_i3=(0.19, 0.13, 0.62, 0.74)),

    "slowish": App("zzslowish", "sleep 1.5; exec {window:zzslowish}", "zzslowish"),

    # For what happens around a launch, not for the placement itself.
    "delayed": App("zzdelayed", "sleep 2.5; exec {window:zzdelayed}", "zzdelayed", 8),
    "once": App("zzonce", "test -e ~/once && exit 0; touch ~/once; exec {window:zzonce}", "zzonce"),
    "once-with-error": App("zzgrumpy", "test -e ~/grumpy && exit 1; touch ~/grumpy; exec {window:zzgrumpy}", "zzgrumpy"),
    # For saved layouts.
    "terminal": App("zzterminal", "exec {shell:zzterminal}", "zzterminal"),
    "brings-back-two": App("zzbrowser", "test -e ~/browser && exec {window:zzbrowser}; touch ~/browser; "
                           "{window:zzbrowser} & sleep 0.5; exec {window:zzbrowser}", "zzbrowser", windows=2),
    "opens-what-it-is-given": App("zzopens", 'exec {window:"$1"}', ""),
    "fails": App("zzfails", "echo boom >&2; exit 3", ""),
}


def _expand(script: str, session: Session) -> str:
    """Fills in the {window:...}, {x11:...}, {shell:...} and {ask:...} of a script."""
    def command(match):
        kind, name, seconds = match.groups()
        if kind == "window":
            return session.window_command(name, int(seconds) if seconds else None)
        if kind == "x11":
            return f"{PYTHON} {XWINDOW} {name}"
        if kind == "shell":
            return f"foot --log-level=none --app-id {name} sh" if session.wm.kind == "sway" else f"kitty -o confirm_os_window_close=0 --class {name} sh"
        return running_copy(session, ask_for=name)

    return re.sub(r"\{(window|x11|shell|ask):([^:}]+)(?::(\d+))?\}", command, script)


def running_copy(session: Session, ask_for: str | None = None) -> str:
    """The app that is already running: the command that starts it, or
    the one that asks it for a window called ask_for."""
    if session.wm.kind == "sway":
        if ask_for is None:
            return "foot --server --log-level=none"
        return f"footclient --no-wait --app-id {ask_for} sleep infinity"
    server = session.wm.runtime / "running-copy"
    if ask_for is None:
        return f"{PYTHON} {XWINDOW} --serve {server}"
    return f"{PYTHON} {XWINDOW} --ask {server} {ask_for}"


def install(session: Session) -> None:
    scripts = session.wm.home / "apps"
    scripts.mkdir(exist_ok=True)
    for app in APPS.values():
        script = scripts / app.search
        script.write_text(f"#!/bin/sh\n{_expand(app.script, session)}\n")
        script.chmod(0o755)
        (session.wm.home / ".local/share/applications" / f"{app.search}.desktop").write_text(
            f"[Desktop Entry]\nType=Application\nName={app.search.upper()}\nExec={script}\n{app.desktop}"
        )
