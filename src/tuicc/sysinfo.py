"""Values of the full system for the system monitor: CPU, memory, disk, load,
swap and CPU throttling.

The kernel gives only total counts for CPU time, swap and throttling. Thus
SysInfoSampler compares each poll with the one before. For values of each
window, see procmon.py.
"""

import os
import shutil
import time
from dataclasses import dataclass

PROC_PATH = "/proc"
CPU_THROTTLE_PATH = "/sys/devices/system/cpu"
DISK_PATH = "/"


def parse_cpu_line(line: str) -> tuple[int, int] | None:
    """(total, idle) from the "cpu" line of /proc/stat.

    Only the first 8 fields are used, because the guest fields are already
    included in user and nice. If an old kernel has fewer fields, the others
    are 0.
    """
    parts = line.split()
    if not parts or parts[0] != "cpu":
        return None
    values = [int(x) for x in parts[1:]]
    while len(values) < 8:
        values.append(0)
    idle = values[3] + values[4]  # idle + iowait
    total = sum(values[:8])
    return total, idle


def read_cpu_times(proc_path: str = PROC_PATH) -> tuple[int, int] | None:
    try:
        with open(f"{proc_path}/stat") as f:
            first_line = f.readline()
    except OSError:
        return None
    return parse_cpu_line(first_line)


def parse_meminfo(text: str) -> dict[str, int]:
    """{"MemTotal": 16345678, ...} in kB."""
    result = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        pieces = rest.strip().split()
        if not pieces:
            continue
        try:
            result[key] = int(pieces[0])
        except ValueError:
            continue
    return result


def get_ram_info(proc_path: str = PROC_PATH) -> dict | None:
    """{"total_kb", "available_kb", "used_kb", "percent"}, or None if this
    cannot be read. See CLAUDE/NOTES/design-decisions.md#sysmon-stats-grid.
    """
    try:
        with open(f"{proc_path}/meminfo") as f:
            text = f.read()
    except OSError:
        return None
    mem = parse_meminfo(text)
    total = mem.get("MemTotal")
    if not total:
        return None
    available = mem.get("MemAvailable")
    if available is None:
        # Linux before 3.14 has no MemAvailable. Use an approximate value.
        available = mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0)
    available = max(0, min(available, total))
    used = total - available
    percent = max(0.0, min(100.0, 100.0 * used / total))
    return {"total_kb": total, "available_kb": available, "used_kb": used, "percent": percent}


def get_ram_percent(proc_path: str = PROC_PATH) -> float | None:
    """The used memory in percent, or None if it cannot be read."""
    info = get_ram_info(proc_path)
    return info["percent"] if info is not None else None


def get_load_average(proc_path: str = PROC_PATH) -> tuple[float, float, float] | None:
    """The load average from /proc/loadavg. Tests can give a different
    proc_path, which is not possible with os.getloadavg().
    """
    try:
        with open(f"{proc_path}/loadavg") as f:
            text = f.read()
    except OSError:
        return None
    parts = text.split()
    if len(parts) < 3:
        return None
    try:
        return float(parts[0]), float(parts[1]), float(parts[2])
    except ValueError:
        return None


def get_disk_usage(path: str = DISK_PATH) -> dict | None:
    """{"total", "used", "free", "percent"} in bytes for the filesystem at
    `path`, or None if the path cannot be read.
    """
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    percent = (100.0 * usage.used / usage.total) if usage.total else None
    return {"total": usage.total, "used": usage.used, "free": usage.free, "percent": percent}


def parse_vmstat(text: str) -> dict[str, int]:
    result = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        key, value = parts
        try:
            result[key] = int(value)
        except ValueError:
            continue
    return result


def read_swap_pages(proc_path: str = PROC_PATH) -> tuple[int, int] | None:
    """(pages in, pages out): the total swap counts since the start of the
    computer, or None if the kernel does not give them.
    """
    try:
        with open(f"{proc_path}/vmstat") as f:
            text = f.read()
    except OSError:
        return None
    stats = parse_vmstat(text)
    if "pswpin" not in stats or "pswpout" not in stats:
        return None
    return stats["pswpin"], stats["pswpout"]


def read_throttle_count(sys_path: str = CPU_THROTTLE_PATH) -> int | None:
    """The total number of throttle events of all cores, or None if the CPU
    does not report them. Only Intel CPUs do.
    """
    if not os.path.isdir(sys_path):
        return None
    total = None
    for entry in sorted(os.listdir(sys_path)):
        if not (entry.startswith("cpu") and entry[3:].isdigit()):
            continue
        count_path = os.path.join(sys_path, entry, "thermal_throttle", "core_throttle_count")
        try:
            with open(count_path) as f:
                value = int(f.read().strip())
        except (OSError, ValueError):
            continue
        total = (total or 0) + value
    return total


@dataclass
class SysInfoSampler:
    """Calculates the values that need two polls (CPU percentage, swap rates,
    throttling). Use one instance for all polls.
    """
    _prev_cpu: tuple[int, int] | None = None
    _prev_swap: tuple[int, int] | None = None
    _prev_throttle: int | None = None
    _prev_time: float | None = None

    def poll(self, proc_path: str = PROC_PATH, sys_path: str = CPU_THROTTLE_PATH,
              disk_path: str = DISK_PATH) -> dict:
        now = time.monotonic()
        elapsed = (now - self._prev_time) if self._prev_time is not None else None

        cpu_times = read_cpu_times(proc_path)
        cpu_percent = None
        if cpu_times is not None and self._prev_cpu is not None and elapsed and elapsed > 0:
            total, idle = cpu_times
            prev_total, prev_idle = self._prev_cpu
            delta_total = total - prev_total
            delta_idle = idle - prev_idle
            if delta_total > 0:
                cpu_percent = max(0.0, min(100.0, 100.0 * (1 - delta_idle / delta_total)))

        swap_pages = read_swap_pages(proc_path)
        swap_in_kb_s = swap_out_kb_s = None
        if swap_pages is not None and self._prev_swap is not None and elapsed and elapsed > 0:
            page_kb = os.sysconf("SC_PAGE_SIZE") / 1024
            pswpin, pswpout = swap_pages
            prev_in, prev_out = self._prev_swap
            swap_in_kb_s = max(0.0, (pswpin - prev_in) * page_kb / elapsed)
            swap_out_kb_s = max(0.0, (pswpout - prev_out) * page_kb / elapsed)

        throttle_count = read_throttle_count(sys_path)
        throttled_recently = None
        if throttle_count is not None and self._prev_throttle is not None:
            throttled_recently = throttle_count > self._prev_throttle

        ram_info = get_ram_info(proc_path)
        result = {
            "cpu_percent": cpu_percent,
            "ram_percent": ram_info["percent"] if ram_info is not None else None,
            "ram": ram_info,
            "disk": get_disk_usage(disk_path),
            "load_average": get_load_average(proc_path),
            "throttled_recently": throttled_recently,
            "swap_in_kb_s": swap_in_kb_s,
            "swap_out_kb_s": swap_out_kb_s,
        }

        self._prev_cpu = cpu_times
        self._prev_swap = swap_pages
        self._prev_throttle = throttle_count
        self._prev_time = now
        return result
