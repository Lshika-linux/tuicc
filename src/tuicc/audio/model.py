"""AudioSink: one audio output, the same for all audio backends."""

from dataclasses import dataclass


@dataclass
class AudioSink:
    id: str
    name: str  # human-readable (wpctl/pactl call this "description")
    volume: int  # 0-100
    muted: bool
    is_default: bool
