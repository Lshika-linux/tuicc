# i3 Testing Log

This file closes a specific loop: the primary development work on
tuicc happens against a sway sandbox with no real i3 hardware access,
so every i3-specific behavior (some genuinely different from sway —
`no_focus`/`resize set` semantics, X11 `_NET_WM_PID` timing, real-app
quirks like fork/exec pid mismatches) can only be *verified*, not
*tested*, by that session. This file is how a Claude Code session
running directly on real i3 hardware reports back — dated entries,
committed and pushed, so a `git pull` on any other machine picks them
up and can act on them.

**If you are that i3-hardware session:** work through
`CLAUDE/GUIDE.md`'s "Expected behavior — verification checklist" section
item by item. For each item, actually do the thing described (spawn
apps, save/load sessions, trigger confirm dialogs, watch a live
`get_tree` poll) — don't just read the code and reason about whether
it *should* work. Where you find and fix a real bug, fix it following
this repo's existing conventions (`CONTRIBUTING.md`, and match the
density/style of comments already in the file you're touching) and
run the full test suite before committing. Where you find something
you can't fix confidently in one session (unclear root cause, needs a
design decision, touches multiple files) — leave it unfixed, note it
clearly here, and don't guess at a fix that isn't well-understood.

**Specifically flagged for verification right now (2026-08-30, GitHub issue #9):** `Provider.wm_config()` (`wm_config_parser.py`) — parses the WM's own config text (via `Connection.get_config()`) for real workspace names and `for_window`/`assign` routing rules, replacing the old blind "1".."total_workspaces" sidebar slot guess. Implemented identically on `I3Provider` as `SwayProvider` (same `i3ipc.get_config()` call, not WM-specific), and i3's own `assign` grammar (the `workspace` keyword being optional — `assign [criteria] 2`, `→ 2`, `→ work`, `→ number 2`, and excluding `output ...`) was checked against i3's real user guide and covered with unit tests — but none of this has run against an actual i3 process. Concretely worth checking on real i3 hardware:
- Does `i3ipc.Connection.get_config()` actually work against real i3 the way it does against swayfx (confirmed live there), including comment/`include` handling matching what this file's own docstring assumes?
- Sidebar shows your real workspace names/numbers (not just "1".."10") — especially if your i3 config uses non-default numbering or named workspaces.
- If you have (or can add) a real `assign` rule using the bare/arrow form (no explicit "workspace" keyword) — does tuicc's launcher correctly auto-route to it and show the "Routing rule detected" hint?
- Up/Down while typing in the launcher still correctly cycles your real workspace list (`shift_workspace_id()`), not the old numeric range.

Append a new entry below using this template — newest entry at the
top, don't rewrite or delete older ones (this is a log, not a living
doc; stale entries are still useful history, not clutter):

```markdown
## YYYY-MM-DD — <short description of what this session focused on>

**Machine/setup:** i3 version, distro, provider config relevant details
(fullscreen_only value, self_app_id, terminal used, etc.)

**Checklist items covered:** which subsections of CLAUDE/GUIDE.md's
verification checklist you actually exercised this session — be
specific, "session restore" isn't as useful as "session restore with
5 windows: firefox, X, Y, Z, W".

**Findings:**
- Item — PASS/FAIL/PARTIAL — concrete detail (what you did, what
  happened, timestamps/log excerpts if it's a timing-sensitive bug,
  reproducibility — did you try it 3x like CLAUDE/GUIDE.md asks?).

**Fixed this session (commit refs):** — anything you diagnosed AND
fixed AND tested, with the commit hash(es).

**Still open / needs the other session's input:** — anything you
found but couldn't confidently resolve alone; be concrete about what
you tried and what's still unclear, so the next session (i3 or sway)
doesn't have to re-derive your reasoning from scratch.
```

---

## 2026-12-29 — the launcher on headless i3: every placement mode, every kind of app

**Machine/setup:** NOT real i3 hardware. i3 4.25.1 in Xvfb on a NixOS sway machine, a fresh instance for every case (`dev-tools/launcher-live-test/run.py --wm i3`): a 1920x1080 output, a second 1280x1024 one where a case needs it, workspaces `1:I` to `10:X`, autotiling-rs running, tuicc in kitty with class `tuicc_scratch` and the packaged config (`fullscreen_only = true`; some cases with a plain 1600x900 window). The launched apps are mocks that open their windows the way real apps were seen to: from another process, after an updater, through a running copy, two at once, late, with a size of their own.

**Checklist items covered:** all of "Launching", 180 cases: `tiled`, `stacked`, `tabbed`, `into S1`/`T1` and `floating` onto workspaces that already look some way (84), 22 kinds of apps (64), hiding tuicc, changing workspaces or typing on while an app starts (25), several launches in a row (4), what tuicc says when no window comes (3).

**Findings:**
- The whole run — PASS — 180 of 180, 276 s. The same cases on sway: 180 of 180, with and without autotiling-rs. `main` at 13f9f5c on sway: 59 of 180.
- Moves under a fullscreen tuicc — FAIL, fixed — i3 moves no tiled window onto or on a workspace whose focused window is fullscreen, and answers `"success": true` all the same. Launches onto tuicc's own workspace stayed wherever i3 had opened them. See `CLAUDE/NOTES/wm-quirks.md#i3-no-moves-under-fullscreen`.
- `floating` onto a workspace that isn't on screen — FAIL, fixed — i3 keeps the window's old `rect` there, only its floating container has the new one. It looked as if the placement hadn't worked, and tuicc undid it.
- `no_focus` over IPC — FAIL, removed — i3 rejects it (`"success": false`), so it never had any effect. tuicc takes the focus back instead, within a frame.
- An app that asks for the focus (`_NET_ACTIVE_WINDOW`) — FAIL, fixed — i3 grants it even under a fullscreen window and drops that one out of fullscreen. tuicc goes back to fullscreen.
- Container ids — FAIL, fixed — i3 uses the id of a closed window again for a new one, often the very next. tuicc took such a window for one it had seen before and left it where it was.
- `wm_config()` — PASS — i3's own `get_config()`; each case picks its target by the names read from the `bindsym` lines.

**Fixed this session:** all of the above, branch `fix/launcher-placement`.

**Still open / needs the other session's input:**
- Real hardware and real apps on i3 (Firefox with two windows, an Electron app, OnlyOffice). 18 real ones were launched on headless sway only.
- The preview of a *tiled* window moved to a workspace that isn't on screen is wrong until that workspace is shown, because i3 doesn't update its `rect` before.

---

## 2026-11-30 — headless i3 (Xvfb), not real hardware: provider, launcher, multi-output

**Machine/setup:** NOT real i3 hardware. i3 4.25.1 running on Xvfb `:99` (1920x1080x24) on a NixOS sway machine, with its own IPC socket; full tuicc (`main` at 0282bce, plus the local branches named below) in `xterm -tn xterm-256color -class tuicc_scratch`, `provider = "i3"`, `self_app_id = "tuicc_scratch"`, `fullscreen_only = true`, i3 `for_window [class="tuicc_scratch"] fullscreen enable`. Isolated HOME and an unreachable system D-Bus (so WiFi/BT show their error rows, by design). Input driven with xdotool, screen checked with screenshots. Launched apps were xterm-backed `.desktop` entries (`tuicctestappN`), not real apps. Covers mechanics; real-app quirks (Firefox remoting, Electron, OnlyOffice) are NOT covered.

**Checklist items covered:** Launch & lifecycle (cold start fullscreen + focused); Window placement — launcher spawns (target workspace, Down to shift target, 3 back-to-back spawns to different workspaces, pid tier via X11 `_NET_WM_PID`); launcher placement-mode picker (stack_new / tab_new / into S1 / tiled / floating, through the real `process()` + `advance_placements()` path); routing rules + workspace names from `wm_config()` (#9); two outputs via i3 `fake-outputs`.

**Findings:**
- Cold start — PASS — tuicc window `fullscreen_mode: 1`, focused, marked `_tuicc_self_<pid>` by class.
- **8-color terminal — FAIL — crash at startup.** Plain `xterm` (`TERM=xterm`, 8 colors): `ValueError: Color number is greater than COLORS-1 (7)` from `curses.init_pair()` in `theme_setup.reassign_theme_pairs()`. A crash log is written, but the user just sees tuicc vanish. i3 users commonly run xterm/urxvt. Not fixed: needs a decision (clamp colors to what the terminal has, or a clear "needs a 256-color terminal / TERM=xterm-256color" message).
- Launcher spawn — PASS — lands on the targeted workspace; tuicc reclaims focus and stays fullscreen afterwards. 3 rapid spawns to 3 targets: all landed correctly, no crash. The "tuicc dies while spawning" report from 2026-08-24 was NOT reproduced (that run involved restore, now disabled, and real apps).
- Launch target after a shifted launch — QUESTION — after a spawn sent to ws 2 with Down, the next plain launch (no Down) also went to ws 2, and further Down presses count from there. Possibly intended ("launching here" stays where you last launched), possibly not.
- `wm_config()` on real i3 (#9) — PASS — `workspace_names=['1', '2', '3:mail']` from `set $ws3 "3:mail"` + `bindsym ... workspace number $ws3`; `assign [class=X] $ws3` and `assign [class=Y] → number 2` both parsed, `assign ... output HDMI-1` correctly ignored. In the UI: the launcher shows `Routing rule – ws "3:mail"`, the sidebar shows `mail - launching here`, the app lands on `3:mail`.
- Up/Down cycles the real workspace list (#9) — PASS — with names `1`, `2`, `3:mail` configured, Down twice from ws 1 targets `3:mail` and the app lands there.
- Routing hint after a manual override — MINOR — `tuicctestapp2` has a routing rule to ws 2; after pressing Down the target is `3:mail`, but the launcher still labels it `Routing rule – ws "3:mail"`, as if the rule chose it.
- Placement picker on `main` — FAIL, same as sway — `stack_new` swallows the loose windows already on the workspace; `tab_new` then converts that whole stack to tabbed; a plain tiled launch joins whatever group was last focused there. Floating lands floating on the right workspace (PASS). Fixed on branch `fix/stack-new-isolation` (below), verified on i3 with identical results to sway.
- Self-mark on `main` — FAIL, same as sway — a second instance's startup sweep strips the first instance's mark (the X11 window pid is the terminal, the mark pid is tuicc's python, a child); without `self_app_id` dismiss moves the user's own terminal to `__i3_scratch`. Fixed on branch `fix/self-mark`, verified on i3.
- Two outputs (`fake-outputs`), focus and new windows on the other output while tuicc stays visible — PASS (no crash, sidebar/System pick up the new windows). The 2026-08-24 "not prepared for a focus change on another output" report has no concrete symptom to compare against; nothing wrong observed here.
- Narrow output (960 px) rendering — FAIL, not i3-specific — two modules draw outside their own box: rwb's `cfg: weather` line wraps past the terminal's right edge onto the next row at column 0, and Connectivity's BT header hints (`[PWR ○] [SCAN ○]`) are drawn left of the Connectivity box. See the branch note below.
- Event-driven tree refresh (branch `perf/event-driven-tree`) on i3 — PASS — GET_TREE ~50/s -> ~1/s, event-to-refresh 7-39 ms (new window, scratchpad hide/show, kill).

**Fixed this session (commit refs, local branches, not merged or pushed):** `fix/self-mark` (c21fad7), `fix/stack-new-isolation` (3f36095), `perf/event-driven-tree` (05e6027). Each verified on headless sway and headless i3.

**Still open / needs the other session's input:** the 8-color crash (decision above); the launch-target question above; a real-hardware i3 run with real apps (Firefox with two windows, an Electron app, OnlyOffice) for the 2026-08-24 crash and wrong-workspace reports, with stderr captured.

---

*(No entries yet — this file was created alongside CLAUDE/GUIDE.md's
verification checklist. The first i3-hardware session to run through
it should add the first entry above this line.)*
