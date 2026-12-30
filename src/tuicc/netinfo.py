"""The IPv4 address of a network interface.

It comes from the system (`ip` from iproute2), because iwd does not know it.
Both WiFi backends use this file.
"""

import subprocess


def get_ipv4_address(iface: str) -> str | None:
    """The address, or None if it is not known: no interface, no `ip` program,
    or no address yet.
    """
    try:
        proc = subprocess.run(
            ["ip", "-4", "-brief", "addr", "show", iface],
            capture_output=True, text=True, timeout=2,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return _parse_ip_brief_output(proc.stdout)


def _parse_ip_brief_output(output: str) -> str | None:
    """The first address in the output of `ip -4 -brief addr show`, or None.

    An example is "wlan0  UP  192.0.2.7/24". If there is no third column,
    the interface has no address yet.
    """
    line = output.strip()
    if not line:
        return None
    parts = line.split()
    if len(parts) < 3:
        return None
    return parts[2].split("/")[0]
