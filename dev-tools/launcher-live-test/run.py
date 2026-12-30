#!/usr/bin/env python3
"""Checks that the launcher puts apps where it is told to. See README.md."""

import argparse
import collections
import concurrent.futures
import re
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

import cases
from isolated_wm import IsolatedWM, missing_programs
from session import Problem, Session

REPO = Path(__file__).resolve().parents[2]


def run_case(name: str, wm_kind: str, code: Path, directory: Path, autotiling: bool) -> tuple[str, list[str], str]:
    """(name, what was wrong, what the workspaces looked like then)"""
    case = cases.CASES[name]
    wm = IsolatedWM(wm_kind, directory, case.screens, autotiling, case.fullscreen)
    try:
        session = Session(wm.start(), code)
        try:
            wrong = case.run(session)
        except Problem as problem:
            wrong = [f"the test got stuck: {problem}"]
        return name, wrong, cases.describe(session) if wrong else ""
    except Exception as error:
        return name, [f"the test broke: {type(error).__name__}: {error}"], ""
    finally:
        wm.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", metavar="REGEX", help="only the cases whose name matches")
    parser.add_argument("--wm", choices=["sway", "i3"], default="sway")
    parser.add_argument("--code", type=Path, default=REPO, metavar="DIR", help="another checkout of tuicc to test")
    parser.add_argument("--no-autotiling", action="store_true", help="don't run autotiling-rs even if it is installed")
    parser.add_argument("-j", "--jobs", type=int, default=5, help="how many window managers at a time (default 5)")
    parser.add_argument("--list", action="store_true", help="list the cases and exit")
    parser.add_argument("--keep", action="store_true", help="keep the directories of failed cases (logs, tuicc's config)")
    parser.add_argument("--random", type=int, default=8, metavar="N", help="how many random saved layouts to load (default 8)")
    args = parser.parse_args()

    cases.add_random_layouts(args.random)
    names = [name for name in cases.CASES if not args.only or re.search(args.only, name)]
    if args.list or not names:
        print("\n".join(names) or f"nothing matches {args.only!r}")
        return 0 if names else 2
    if missing := missing_programs(args.wm):
        print(f"not installed: {', '.join(missing)}")
        return 2

    signal.signal(signal.SIGTERM, signal.default_int_handler)  # like Ctrl+C: leave nothing running
    directory = Path(tempfile.mkdtemp(prefix="tuicc-live-"))
    # A socket's path has at most 107 characters, up to 38 of them within a case.
    if len(str(directory)) > 69:
        directory.rmdir()
        print(f"the path to {directory.parent} is too long, set TMPDIR to a shorter one")
        return 2
    started = time.monotonic()
    results = collections.Counter()
    pool = concurrent.futures.ThreadPoolExecutor(args.jobs)
    try:
        # Numbers for names: they are part of the sockets' paths.
        running = {
            pool.submit(run_case, name, args.wm, args.code.resolve(), directory / str(number), not args.no_autotiling): directory / str(number)
            for number, name in enumerate(names)
        }
        for future in concurrent.futures.as_completed(running):
            name, wrong, workspaces = future.result()
            results[not wrong] += 1
            if wrong:
                print(f"\rFAILED {name}\n       " + "\n       ".join([*wrong, workspaces]), flush=True)
                if args.keep:
                    print(f"       {running[future]}")
            elif sys.stdout.isatty():
                print(f"\r{sum(results.values())} of {len(names)} ", end="", flush=True)
    except KeyboardInterrupt:
        print("\rstopping, the cases that are running have to finish")
    finally:
        pool.shutdown(cancel_futures=True)
    print(f"\r{results[True]} of {len(names)} ok, {time.monotonic() - started:.0f} s")
    if not (args.keep and results[False]):
        shutil.rmtree(directory, ignore_errors=True)
    return 0 if results[True] == len(names) else 1


if __name__ == "__main__":
    sys.exit(main())
