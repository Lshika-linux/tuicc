"""Temperatures from `sensors -j` (lm-sensors), for the system monitor.

lm-sensors is optional. If it is not installed, SensorsSource remembers this
and does not try again.

The exit code is not examined. If one sensor cannot be read, `sensors`
reports an error but still gives the values of all other sensors. Some
drivers give a text ("N/A") in place of a number, and such values are left
out.
"""

import json
import re
import subprocess

_TEMP_INPUT_RE = re.compile(r"^temp\d+_input$")

# (start of the chip name, start of the sensor names). The first match is
# used. These sensors measure the full CPU: "Package id N" for Intel, "Tctl"
# or "Tdie" for AMD. "Core N" is only one core.
_CPU_PACKAGE_CANDIDATES = (
    ("coretemp", ("Package id",)),
    ("k10temp", ("Tctl", "Tdie")),
)

# Names for the user. A chip that is not here is shown with the first part
# of its name, see describe_sensor().
_CHIP_FRIENDLY_NAMES = {
    "coretemp": "CPU",
    "k10temp": "CPU",
    "nvme": "NVMe",
    "acpitz": "ACPI",
    "iwlwifi": "WiFi",
    "thinkpad": "Chipset",
    "pch_skylake": "Chipset",
    "pch": "Chipset",
}


def parse_sensors_json(text: str) -> dict:
    """Read the output of `sensors -j`. Empty output gives {}. Output that is
    not JSON raises an error.
    """
    if not text.strip():
        return {}
    return json.loads(text)


def find_hottest_sensor(data: dict) -> tuple[float, str, str] | None:
    """(value, chip, sensor) for the highest temperature, or None if there is
    none.

    Only keys such as temp1_input are temperatures. fan1_input is a speed,
    and 2698 rpm must not become 2698 °C.
    """
    best = None
    for chip_name, features in data.items():
        if not isinstance(features, dict):
            continue
        for feature_label, subfeatures in features.items():
            if not isinstance(subfeatures, dict):
                continue
            for key, value in subfeatures.items():
                if not _TEMP_INPUT_RE.match(key) or not isinstance(value, (int, float)):
                    continue
                if best is None or value > best[0]:
                    best = (float(value), chip_name, feature_label)
    return best


def find_cpu_package_temp(data: dict) -> tuple[float, str, str] | None:
    """(value, chip, sensor) for the temperature of the CPU, or None.

    If there is no sensor from _CPU_PACKAGE_CANDIDATES, use "acpitz". It is
    less exact, but near the CPU.
    """
    for chip_prefix, label_prefixes in _CPU_PACKAGE_CANDIDATES:
        for chip_name, features in data.items():
            if not chip_name.startswith(chip_prefix) or not isinstance(features, dict):
                continue
            for feature_label, subfeatures in features.items():
                if not any(feature_label.startswith(p) for p in label_prefixes):
                    continue
                if not isinstance(subfeatures, dict):
                    continue
                for key, value in subfeatures.items():
                    if _TEMP_INPUT_RE.match(key) and isinstance(value, (int, float)):
                        return float(value), chip_name, feature_label

    for chip_name, features in data.items():
        if not chip_name.startswith("acpitz") or not isinstance(features, dict):
            continue
        for feature_label, subfeatures in features.items():
            if not isinstance(subfeatures, dict):
                continue
            for key, value in subfeatures.items():
                if _TEMP_INPUT_RE.match(key) and isinstance(value, (int, float)):
                    return float(value), chip_name, feature_label
    return None


def describe_sensor(chip_name: str, feature_label: str) -> str:
    """A name for the user, for example "NVMe (Composite)". A chip without an
    entry in _CHIP_FRIENDLY_NAMES has the first part of its own name.
    """
    prefix = chip_name.split("-")[0].lower()
    chip_part = chip_name.split("-")[0]
    for key, friendly in _CHIP_FRIENDLY_NAMES.items():
        if prefix.startswith(key):
            chip_part = friendly
            break
    return f"{chip_part} ({feature_label})"


class SensorsSource:
    """Runs `sensors -j` and remembers if it is not installed. Tests can give a
    different `runner`.
    """

    def __init__(self, runner=subprocess.run):
        self._runner = runner
        self._binary_missing = False

    def poll(self) -> dict | None:
        """Return {"cpu_temp": (value, chip, sensor) | None, "hottest": the
        same}, or None if `sensors` is not installed.

        If a value is None, `sensors` ran but did not give it.
        """
        if self._binary_missing:
            return None
        try:
            result = self._runner(
                ["sensors", "-j"], capture_output=True, text=True, timeout=5,
            )
        except FileNotFoundError:
            self._binary_missing = True
            return None
        data = parse_sensors_json(result.stdout)
        return {
            "cpu_temp": find_cpu_package_temp(data),
            "hottest": find_hottest_sensor(data),
        }
