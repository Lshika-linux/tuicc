# launcher-live-test

Launches apps through the real tuicc in a real sway or i3 and checks
that each window ends up where it was sent: on the right workspace, as
a tile of its own, in a stack or tabs of its own, in an existing group,
or floating in the right spot, with the other windows left alone, the
focus back on tuicc, and the app next in line for it. Also saves window
layouts and loads them again. 233 cases on sway, about five minutes on 8
cores.

```bash
python dev-tools/launcher-live-test/run.py                    # everything, on sway
python dev-tools/launcher-live-test/run.py --only place/stack # by name, a regular expression
python dev-tools/launcher-live-test/run.py --list             # the names
python dev-tools/launcher-live-test/run.py --wm i3            # the same on i3
python dev-tools/launcher-live-test/run.py --only random --random 50 # more random layouts
python dev-tools/launcher-live-test/run.py --code ../other-checkout
```

It can run while you work. Every case gets a window manager of its own
without a screen (i3 in a virtual X server), with its own home
directory, D-Bus and network, see `isolated_wm.py`. Your session, your
config and your open apps are out of reach, and tuicc runs with the
packaged config.

**Needed:** tuicc's own Python environment, kitty, `unshare`,
`setpriv` and `prlimit` (util-linux), `ip`, `dbus-run-session`. For
sway: sway with Xwayland, foot. For i3: i3, Xvfb (on NixOS
`nix-shell -p xvfb xkbcomp`). autotiling-rs runs along if it is
installed.

## What a failure looks like

```
FAILED place/stack/other/tiled
       it ended up in a stacked group
       1:I splith[] ~tuicc_scratch*  3:III stacked[w0 w1 zzsimple]
```

What was wrong, one line each, then every workspace: `*` has the focus,
`~` floats. `--keep` leaves the case's directory behind, with the window
manager's log and tuicc's own logs in `home/.config/tuicc/logs`.

The machine has to keep up: with too many at a time (`-j`), apps start
so slowly that cases fail which are fine on their own. Run a failed one
again with `--only` before believing it.

## The cases

| Group | What it covers |
|---|---|
| `place/LAYOUT/WHERE/MODE` | every placement mode on workspaces that already look some way, tuicc's own workspace and a second screen included |
| `place/mode-first/MODE` | the mode picked before the workspace |
| `app/KIND/MODE` | the ways real apps go about opening a window: from another process, after an updater, through a copy that is already running, two at once, with a size of their own, sent somewhere by the WM's rules |
| `queue/…` | several launches in a row without waiting |
| `focus/…` | what the user does meanwhile: hides tuicc, goes to another workspace, types the next search; who has the focus after any way out of tuicc; with a fullscreen tuicc and with a plain window |
| `search/…` | which apps are found first, and the list of them in the preview |
| `restore/…` | saved layouts: nesting, sizes, folders, the same app several times, windows to be closed first, apps that don't come |
| `restore/random/N` | layouts made up from a number, loaded, saved and loaded again; N always gives the same one |
| `message/…` | what tuicc says when no window is coming |

An app that misbehaves in real life is worth a new kind: describe in
`apps.py` how it opens its window, add the name to the `app/` loop in
`cases.py`. `CLAUDE/NOTES/design-decisions.md#matching-windows-to-launches`
lists which real app does what.

## Files

- `run.py`: picks the cases, runs them, reports
- `cases.py`: the cases
- `saved_layouts.py`: the cases about saved layouts
- `apps.py`: the mock apps, `xwindow.py`: the window of some of them
- `session.py`: operates tuicc, reads and judges the window tree
- `isolated_wm.py`: the window manager to do it in
