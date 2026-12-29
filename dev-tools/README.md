# dev-tools

Not part of the shipped app: scripts that check tuicc against a real
sway or i3, for what unit tests can't reach.

## launcher-live-test

Launches apps through the real tuicc and checks where their windows end
up: every placement mode, every way of opening a window that real apps
have been seen to use, on sway and on i3. It runs in window managers of
its own and never touches your session.

```bash
python dev-tools/launcher-live-test/run.py
```

Run it after changing anything about launching, matching or placing
windows (`pending_moves.py`, `launch_trace.py`, `window_placement.py`,
the launcher, a provider). See its
[README](launcher-live-test/README.md).

## IFTNTSMWTISA.py

A mock of an app that opens an "updater" window first and then starts
the real app as another process with another `app_id`, like Discord
does. The live test uses it (`app/updater-stays`). To try it by hand in
your own session, so you can watch:

```bash
cp dev-tools/iftntsmwtisa.desktop.example ~/.local/share/applications/iftntsmwtisa.desktop
# then edit the Exec= line in that copy to the absolute path of
# dev-tools/IFTNTSMWTISA.py on this machine
```

In tuicc, select a workspace other than the one tuicc is on, type
`IFTNTSMWTISA` and confirm. The updater's window should land there right
away, the real app's a few seconds later. Remove the `.desktop` file
when done, and close what is left with `pkill -f iftntsmwtisa`.
