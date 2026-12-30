"""wpctl backend, the default audio backend. wpctl belongs to WirePlumber.

It reads the text of `wpctl status`, because PipeWire has no D-Bus
interface.
"""

import re

from tuicc.audio.base import AudioBackend
from tuicc.audio.model import AudioSink
from tuicc.command_output import command_output

# One output. The characters before it (│, ├─, spaces) are not examined. The
# "*" is only on the default output:
#   *   64. Built-in Audio Analog Stereo        [vol: 0.50 MUTED]
_SINK_ROW_RE = re.compile(r"(\*)?\s*(\d+)\.\s+(.+?)\s+\[vol:\s*([\d.]+)(\s+MUTED)?\]")


def parse_status_sinks(text: str) -> list[AudioSink]:
    """Make a list of AudioSink from the section "Sinks:" of `wpctl status`. It
    ends at the next header, because the rows of other sections look the
    same.
    """
    sinks = []
    in_sinks = False
    for line in text.splitlines():
        if "Sinks:" in line:
            in_sinks = True
            continue
        if not in_sinks:
            continue
        if any(marker in line for marker in ("Sources:", "Filters:", "Streams:", "Devices:")):
            break
        match = _SINK_ROW_RE.search(line)
        if match is None:
            continue
        star, sink_id, name, volume, muted = match.groups()
        sinks.append(AudioSink(
            id=sink_id,
            name=name.strip(),
            volume=round(float(volume) * 100),
            muted=muted is not None,
            is_default=star is not None,
        ))
    return sinks


class WpctlBackend(AudioBackend):
    def get_sinks(self) -> list[AudioSink]:
        """All outputs. Errors are not caught here, the StatusWorker shows
        them.
        """
        return parse_status_sinks(command_output("wpctl", "status"))

    def set_default_sink(self, sink_id: str) -> None:
        command_output("wpctl", "set-default", sink_id)

    def set_volume(self, sink_id: str, percent: int) -> None:
        command_output("wpctl", "set-volume", sink_id, f"{percent}%")

    def set_mute(self, sink_id: str, muted: bool) -> None:
        command_output("wpctl", "set-mute", sink_id, "1" if muted else "0")
