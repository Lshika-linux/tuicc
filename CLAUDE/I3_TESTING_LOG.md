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

*(No entries yet — this file was created alongside CLAUDE/GUIDE.md's
verification checklist. The first i3-hardware session to run through
it should add the first entry above this line.)*
