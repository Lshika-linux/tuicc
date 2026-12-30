"""The brightness of the screen, with the program brightnessctl.

There is only one backend, so there is no registry. brightnessctl selects
the device. It selects the screen and not a keyboard LED.
"""

from tuicc.command_output import command_output


def parse_get_output(text: str) -> int | None:
    """The percentage from the output of `brightnessctl -m`, or None if the
    output is not correct.

    An example is "intel_backlight,backlight,1515,100%,1515".
    """
    stripped = text.strip()
    if not stripped:
        return None
    line = stripped.splitlines()[0]
    parts = line.split(",")
    if len(parts) < 4:
        return None
    percent_field = parts[3]
    if not percent_field.endswith("%"):
        return None
    try:
        return int(percent_field.rstrip("%"))
    except ValueError:
        return None


def get_percent() -> int:
    """The brightness in percent. If the output is not correct, raise a
    RuntimeError. Errors are not caught here, the StatusWorker shows them.
    """
    output = command_output("brightnessctl", "-m")
    percent = parse_get_output(output)
    if percent is None:
        raise RuntimeError(f"brightnessctl -m produced unexpected output: {output!r}")
    return percent


def set_percent(percent: int) -> None:
    """Set the brightness. A value outside 0-100 is changed to the nearest
    correct one.
    """
    percent = max(0, min(100, percent))
    command_output("brightnessctl", "set", f"{percent}%")
