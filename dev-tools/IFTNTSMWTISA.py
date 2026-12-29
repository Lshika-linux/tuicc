#!/usr/bin/env python3
"""IFTNTSMWTISA — "I Feel The Need To Spawm More Windows Than I Should App".

A mock of what Discord does: an "updater" opens its own window, then
starts the real app in the background as a different process instead of
turning into it. The second window has another pid and an app_id that
matches neither the updater nor the .desktop file, so only what its
process inherited from the launch gives it away (launch_trace.py). See
README.md next to this file for how to run it.

  Stage 1 (this process) turns into kitty (os.execvp), so the pid tuicc
  launched is that window's own: an app like any other.

  Stage 2 (the real app) is started by stage 1's shell through `setsid`
  and is several generations away from the launched pid by the time its
  window opens (kitty1 -> bash1 -> python2 -> kitty2). `setsid` and not
  just `&` and `disown`: a background job stays in kitty1's session and
  goes down with it.

Needs kitty, or another terminal that can be given an app_id for a
single window: swap the "kitty" strings below. There is no fallback and
no error handling, it's a test fixture.
"""

import os
import sys

UPDATE_CHECK_SECONDS = 3
STAGE1_APP_ID = "iftntsmwtisa_updater"
STAGE2_APP_ID = "iftntsmwtisa_real_app"


def main():
    stage = sys.argv[1] if len(sys.argv) > 1 else "1"
    script_path = os.path.abspath(__file__)

    if stage == "2":
        # THE REAL APP. Its own window, its own pid (several
        # generations removed from stage 1's), its own app_id that
        # matches neither stage 1's window NOR the launcher's own
        # .desktop-derived hint. Stays open — check which workspace
        # it landed on.
        os.execvp("kitty", [
            "kitty", "--app-id", STAGE2_APP_ID,
            "bash", "-c",
            f"echo 'STAGE 2 -- the real app'; "
            f"echo 'app_id={STAGE2_APP_ID}  pid='$$; "
            f"echo; "
            f"echo 'If this window landed on the SAME workspace stage 1 did,'; "
            f"echo 'the fork/exec fix worked. If it stuck on tuicc'\\''s own'; "
            f"echo 'workspace instead, it did not.'; "
            f"exec sleep infinity",
        ])
        return  # unreached — exec replaced this process

    # THE UPDATER. Runs AS kitty directly (exec, not spawn) so this
    # window's real pid is exactly whatever pid tuicc captured when it
    # launched this script — matches by plain exact pid, the
    # already-working case.
    os.execvp("kitty", [
        "kitty", "--app-id", STAGE1_APP_ID,
        "bash", "-c",
        f"echo 'STAGE 1 -- the updater'; "
        f"echo 'app_id={STAGE1_APP_ID}  pid='$$; "
        f"echo; "
        f"echo 'Checking for updates... ({UPDATE_CHECK_SECONDS}s)'; "
        f"sleep {UPDATE_CHECK_SECONDS}; "
        f"echo 'Update check done -- backgrounding the REAL app now'; "
        f"echo '(not exec -- a genuinely different, forked process).'; "
        f"setsid {sys.executable} {script_path} 2 >/dev/null 2>&1 </dev/null & "
        f"sleep 1; "
        f"echo 'Updater exiting.'",
    ])


if __name__ == "__main__":
    main()
