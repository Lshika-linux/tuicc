"""The contract for the audio backends: outputs, volume and mute."""

from abc import ABC, abstractmethod

from tuicc.audio.model import AudioSink


class AudioBackend(ABC):
    @abstractmethod
    def get_sinks(self) -> list[AudioSink]:
        raise NotImplementedError

    @abstractmethod
    def set_default_sink(self, sink_id: str) -> None:
        """Send the sound to this output. The media module uses it."""
        raise NotImplementedError

    @abstractmethod
    def set_volume(self, sink_id: str, percent: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def set_mute(self, sink_id: str, muted: bool) -> None:
        raise NotImplementedError
