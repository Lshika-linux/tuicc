"""The contract for media players. There is only one backend (MPRIS), because
all Linux players use it. Thus there is no registry.
"""

from abc import ABC, abstractmethod

from tuicc.media.model import Player


class MediaBackend(ABC):
    @abstractmethod
    def get_players(self) -> list[Player]:
        raise NotImplementedError

    @abstractmethod
    def play_pause(self, bus_name: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def next(self, bus_name: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def previous(self, bus_name: str) -> None:
        raise NotImplementedError
