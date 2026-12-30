"""pactl backend, for systems without wpctl. It works with PulseAudio and with
PipeWire.

`pactl list sinks` gives the outputs. `pactl get-default-sink` gives the
name of the default one.
"""

import re

from tuicc.audio.base import AudioBackend
from tuicc.audio.model import AudioSink
from tuicc.command_output import command_output

_NAME_RE = re.compile(r"^\tName:\s*(.+)$", re.MULTILINE)
_DESCRIPTION_RE = re.compile(r"^\tDescription:\s*(.+)$", re.MULTILINE)
_MUTE_RE = re.compile(r"^\tMute:\s*(\w+)$", re.MULTILINE)
_VOLUME_RE = re.compile(r"Volume:.*?(\d+)%")


def parse_list_sinks(text: str, default_sink_name: str | None) -> list[AudioSink]:
    """Make a list of AudioSink from the output of `pactl list sinks`.

    The short form of the command has no volume, so the full form is
    necessary. default_sink_name is the output of `pactl get-default-sink`.
    If it is None, no output is marked as the default.
    """
    sinks = []
    # The result is [text before the first header, id, body, id, body, ...].
    parts = re.split(r"^Sink #(\d+)\n", text, flags=re.MULTILINE)[1:]
    for i in range(0, len(parts), 2):
        sink_id, body = parts[i], parts[i + 1]
        name_match = _NAME_RE.search(body)
        description_match = _DESCRIPTION_RE.search(body)
        mute_match = _MUTE_RE.search(body)
        volume_match = _VOLUME_RE.search(body)
        if name_match is None:
            continue
        name = name_match.group(1).strip()
        sinks.append(AudioSink(
            id=sink_id,
            name=description_match.group(1).strip() if description_match else name,
            volume=int(volume_match.group(1)) if volume_match else 0,
            muted=mute_match.group(1) == "yes" if mute_match else False,
            is_default=(default_sink_name is not None and name == default_sink_name),
        ))
    return sinks


class PactlBackend(AudioBackend):
    def get_sinks(self) -> list[AudioSink]:
        """All outputs. Errors are not caught here, the StatusWorker shows
        them.
        """
        sinks = command_output("pactl", "list", "sinks")
        try:
            default_name = command_output("pactl", "get-default-sink").strip() or None
        except RuntimeError:
            default_name = None  # older pactl has no such command; the list itself is fine
        return parse_list_sinks(sinks, default_name)

    def set_default_sink(self, sink_id: str) -> None:
        command_output("pactl", "set-default-sink", sink_id)

    def set_volume(self, sink_id: str, percent: int) -> None:
        command_output("pactl", "set-sink-volume", sink_id, f"{percent}%")

    def set_mute(self, sink_id: str, muted: bool) -> None:
        command_output("pactl", "set-sink-mute", sink_id, "1" if muted else "0")
