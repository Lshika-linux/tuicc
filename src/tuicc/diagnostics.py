"""Failed systemd units, out-of-memory kills and errors from the journal, for
the last line of the system monitor.

The commands are:
- `systemctl --failed --output=json`: the failed units.
- `journalctl -p err -o json --since <window>`: the errors.

If a command does not exist (no systemd), its result is None, which is not
an error. Only the last hour is read, because the full journal can be very
large. Equal errors are counted as one, because a driver can write the same
line many times.
"""

import json
import subprocess


def parse_failed_units_json(text: str) -> list[str]:
    """The names of the failed units. Empty output gives []. Output that is not
    JSON raises an error.
    """
    if not text.strip():
        return []
    data = json.loads(text)
    return [entry["unit"] for entry in data if "unit" in entry]


def parse_journal_lines(text: str) -> list[dict]:
    """Make one {"message", "identifier", "priority", "timestamp"} from each
    line of `journalctl -o json`.

    A line that is not correct is left out, because the journal can change
    while it is read. The identifier is the first of SYSLOG_IDENTIFIER,
    _COMM and _SYSTEMD_UNIT that exists, or "unknown".
    """
    entries = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = raw.get("MESSAGE", "")
        if not isinstance(message, str):
            message = ""  # journalctl gives a list if the message is not UTF-8
        identifier = raw.get("SYSLOG_IDENTIFIER") or raw.get("_COMM") or raw.get("_SYSTEMD_UNIT") or "unknown"
        priority = int(raw["PRIORITY"]) if "PRIORITY" in raw else None
        timestamp = (int(raw["__REALTIME_TIMESTAMP"]) / 1_000_000) if "__REALTIME_TIMESTAMP" in raw else None
        entries.append({
            "message": message, "identifier": identifier,
            "priority": priority, "timestamp": timestamp,
        })
    return entries


def is_oom_message(message: str) -> bool:
    """True if the kernel ended a process because there was no free memory.
    These events are shown separately, because they are more urgent than
    other errors.
    """
    lowered = message.lower()
    return "out of memory" in lowered or "oom-killer" in lowered or "oom_kill" in lowered


def dedupe_general_errors(entries: list[dict]) -> list[dict]:
    """Join equal errors (identifier and message) into one entry with a count
    and the times of the first and the last one. The sequence does not
    change.
    """
    seen_order = []
    grouped = {}
    for entry in entries:
        key = (entry["identifier"], entry["message"])
        if key not in grouped:
            grouped[key] = {
                "identifier": entry["identifier"], "message": entry["message"],
                "count": 0, "first_seen": entry["timestamp"], "last_seen": entry["timestamp"],
            }
            seen_order.append(key)
        group = grouped[key]
        group["count"] += 1
        ts = entry["timestamp"]
        if ts is not None:
            if group["first_seen"] is None or ts < group["first_seen"]:
                group["first_seen"] = ts
            if group["last_seen"] is None or ts > group["last_seen"]:
                group["last_seen"] = ts
    return [grouped[key] for key in seen_order]


def get_failed_units(runner=subprocess.run) -> list[str] | None:
    """The names of the failed units, or None if systemctl does not exist.
    Other errors are raised.
    """
    try:
        result = runner(
            ["systemctl", "--failed", "--output=json"],
            capture_output=True, text=True, timeout=5,
        )
    except FileNotFoundError:
        return None
    return parse_failed_units_json(result.stdout)


def get_journal_errors(runner=subprocess.run, since: str = "-1h",
                        priority: str = "err") -> list[dict] | None:
    """The errors in the journal since `since` ("-1h"), or None if journalctl
    does not exist.
    """
    try:
        result = runner(
            ["journalctl", "-p", priority, "-o", "json", "--no-pager", "--since", since],
            capture_output=True, text=True, timeout=10,
        )
    except FileNotFoundError:
        return None
    return parse_journal_lines(result.stdout)


def poll_diagnostics(unit_runner=subprocess.run, journal_runner=subprocess.run,
                      since: str = "-1h") -> dict:
    """Return {"failed_units", "oom_events", "general_errors", "summary"}.

    A list is None if its command does not exist. The summary is "All clear"
    only if all lists were read and are empty. If a list was not read, it is
    "Diagnostics unavailable".
    """
    failed_units = get_failed_units(unit_runner)
    all_entries = get_journal_errors(journal_runner, since=since)

    oom_events = None
    general_errors = None
    if all_entries is not None:
        oom_events = dedupe_general_errors([e for e in all_entries if is_oom_message(e["message"])])
        general_errors = dedupe_general_errors([e for e in all_entries if not is_oom_message(e["message"])])

    issue_count = 0
    any_unknown = False
    for category in (failed_units, oom_events, general_errors):
        if category is None:
            any_unknown = True
        else:
            issue_count += len(category)

    if issue_count > 0:
        summary = f"{issue_count} issue{'s' if issue_count != 1 else ''}"
    elif any_unknown:
        summary = "Diagnostics unavailable"
    else:
        summary = "All clear"

    return {
        "failed_units": failed_units,
        "oom_events": oom_events,
        "general_errors": general_errors,
        "summary": summary,
    }
