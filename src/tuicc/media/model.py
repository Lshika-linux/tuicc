"""Player: one media player and what it plays."""

from dataclasses import dataclass


@dataclass
class Player:
    bus_name: str  # unique, "org.mpris.MediaPlayer2.firefox.instance_1_416"
    identity: str  # the name for the user, "Mozilla firefox"
    desktop_entry: str  # "firefox", or "" if the player does not give it
    playback_status: str  # "Playing", "Paused" or "Stopped"
    title: str
    artist: str  # more than one artist: joined with ", "
    album: str
    url: str  # modules/media.py shows the name of the site from it
    can_go_next: bool
    can_go_previous: bool
    can_pause: bool
    can_play: bool
