"""Battery status from /sys/class/power_supply/BAT*, for the bars module.

If there is no BAT* directory, there is no battery, which is not an error.
If a battery exists but cannot be read, the error is raised.

watch() reports changes immediately. It uses pyudev. If pyudev does not
work, app_setup.py uses polls. See
CLAUDE/NOTES/design-decisions.md#battery-push-pyudev.
"""

import os
import time
from dataclasses import dataclass

try:
    import pyudev
except ImportError:
    pyudev = None


def _probe_pyudev_available() -> bool:
    """True if pyudev works.

    A successful import is not sufficient. pyudev loads libudev.so only when
    a Context is made, and on NixOS it does not find the library. See
    CLAUDE/NOTES/known-limitations.md#pyudev-libudev-nixos.
    """
    if pyudev is None:
        return False
    try:
        pyudev.Context()
        return True
    except Exception:
        return False


PYUDEV_AVAILABLE = _probe_pyudev_available()

POWER_SUPPLY_PATH = "/sys/class/power_supply"


@dataclass
class BatteryPack:
    name: str  # "BAT0", "BAT1", ...
    percent: int  # 0-100, always present
    status: str  # the text of the kernel, for example "Charging" or "Full"
    energy_now: int | None  # µWh, None if the battery does not report it
    energy_full: int | None


def _read_int(path: str) -> int | None:
    """Read a number from a file, or None if the file does not exist. Other
    errors are raised.
    """
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return int(f.read().strip())


def _read_str(path: str, default: str) -> str:
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return f.read().strip()


def get_packs(base_path: str = POWER_SUPPLY_PATH) -> list[BatteryPack]:
    """All batteries, sorted by name. The list is empty if there are none.
    Tests can give a different base_path.
    """
    if not os.path.isdir(base_path):
        return []
    names = sorted(n for n in os.listdir(base_path) if n.startswith("BAT"))
    packs = []
    for name in names:
        base = os.path.join(base_path, name)
        capacity = _read_int(os.path.join(base, "capacity"))
        if capacity is None:
            continue  # no capacity, so not a battery
        packs.append(BatteryPack(
            name=name,
            percent=capacity,
            status=_read_str(os.path.join(base, "status"), "Unknown"),
            energy_now=_read_int(os.path.join(base, "energy_now")),
            energy_full=_read_int(os.path.join(base, "energy_full")),
        ))
    return packs


def get_ac_online(base_path: str = POWER_SUPPLY_PATH) -> bool | None:
    """True if a charger is connected, None if the computer does not report
    chargers.

    This is separate from the status of the battery, and all devices that
    are not batteries count. See
    CLAUDE/NOTES/design-decisions.md#battery-ac-online-separate.
    """
    if not os.path.isdir(base_path):
        return None
    online_values = []
    for name in sorted(os.listdir(base_path)):
        base = os.path.join(base_path, name)
        if _read_str(os.path.join(base, "type"), "") == "Battery":
            continue
        online = _read_int(os.path.join(base, "online"))
        if online is not None:
            online_values.append(online)
    if not online_values:
        return None
    return any(value == 1 for value in online_values)


def aggregate(packs: list[BatteryPack], ac_online: bool | None = None) -> dict | None:
    """Make one {"percent", "status", "ac_online"} from all batteries, or None
    if there are none. See
    CLAUDE/NOTES/design-decisions.md#battery-energy-weighted-percent.
    """
    if not packs:
        return None

    if all(p.energy_now is not None and p.energy_full is not None and p.energy_full > 0
           for p in packs):
        total_now = sum(p.energy_now for p in packs)
        total_full = sum(p.energy_full for p in packs)
        percent = round(100 * total_now / total_full)
    else:
        percent = round(sum(p.percent for p in packs) / len(packs))
    percent = max(0, min(100, percent))

    statuses = {p.status for p in packs}
    if "Charging" in statuses:
        status = "Charging"
    elif "Discharging" in statuses:
        status = "Discharging"
    else:
        status = packs[0].status

    return {"percent": percent, "status": status, "ac_online": ac_online}


def read_status(base_path: str = POWER_SUPPLY_PATH) -> dict | None:
    """Read all batteries and the charger. The StatusWorker and the PushWorker
    both use this.
    """
    return aggregate(get_packs(base_path), get_ac_online(base_path))


def watch(stop_event, poll_timeout: float = 1.0, fallback_seconds: float = 2.0):
    """Yield when the power supply changes, and also each fallback_seconds.

    A charger causes many events at the same time, but this yields only one
    time for all of them. The caller then reads the values. If pyudev is not
    installed, raise an ImportError.
    """
    if not PYUDEV_AVAILABLE:
        raise ImportError("pyudev is not installed — battery.watch() requires it")

    context = pyudev.Context()
    monitor = pyudev.Monitor.from_netlink(context)
    monitor.filter_by(subsystem="power_supply")
    monitor.start()

    poll_timeout = min(poll_timeout, fallback_seconds)
    last_yield = time.monotonic()
    while not stop_event.is_set():
        device = monitor.poll(timeout=poll_timeout)
        if stop_event.is_set():
            break
        now = time.monotonic()
        if device is not None:
            # Read all other events of this change without a wait.
            while monitor.poll(timeout=0) is not None:
                pass
            last_yield = now
            yield
        elif now - last_yield >= fallback_seconds:
            last_yield = now
            yield
