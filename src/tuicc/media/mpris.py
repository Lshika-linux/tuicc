"""MPRIS backend: reads and controls the media players through D-Bus.

Each player (Firefox, mpv, Spotify) has its own name on the session bus:
org.mpris.MediaPlayer2.<app>. get_players() asks for all names and makes one
Player for each.

Players do not give all fields, so each field has a default.
"""

from jeepney import DBusAddress, DBusErrorResponse, MessageType, new_method_call

from tuicc.connectivity.util import open_dbus_connection
from tuicc.media.base import MediaBackend
from tuicc.media.model import Player

BUS_NAME_DBUS = "org.freedesktop.DBus"
MPRIS_PREFIX = "org.mpris.MediaPlayer2."
OBJECT_PATH = "/org/mpris/MediaPlayer2"
IFACE_ROOT = "org.mpris.MediaPlayer2"
IFACE_PLAYER = "org.mpris.MediaPlayer2.Player"

# Players answer from their main thread, so a busy browser can be slow.
# Reading is repeated every second and must not hold the others up.
READ_TIMEOUT_SECONDS = 1
ACTION_TIMEOUT_SECONDS = 5


def filter_mpris_names(names: list[str]) -> list[str]:
    """The names of the media players from a list of all bus names."""
    return [name for name in names if name.startswith(MPRIS_PREFIX)]


def parse_metadata(metadata: dict) -> dict:
    """The title, artist, album and URL from the Metadata of a player: {key:
    (signature, value)}. All of them are optional.
    """
    title = metadata.get("xesam:title", (None, ""))[1]
    artist_list = metadata.get("xesam:artist", (None, []))[1]
    artist = ", ".join(artist_list) if artist_list else ""
    album = metadata.get("xesam:album", (None, ""))[1]
    url = metadata.get("xesam:url", (None, ""))[1]
    return {"title": title, "artist": artist, "album": album, "url": url}


def _get_all(connection, bus_name, interface):
    addr = DBusAddress(OBJECT_PATH, bus_name=bus_name, interface="org.freedesktop.DBus.Properties")
    msg = new_method_call(addr, "GetAll", "s", (interface,))
    return _reply_body(connection.send_and_get_reply(msg, timeout=READ_TIMEOUT_SECONDS))[0]


def _reply_body(reply):
    if reply.header.message_type == MessageType.error:
        raise DBusErrorResponse(reply)
    return reply.body


def _call_player_method(connection, bus_name, member):
    addr = DBusAddress(OBJECT_PATH, bus_name=bus_name, interface=IFACE_PLAYER)
    msg = new_method_call(addr, member)
    reply = connection.send_and_get_reply(msg, timeout=ACTION_TIMEOUT_SECONDS)
    if reply.header.message_type == MessageType.error:
        words = reply.body[0] if reply.body and isinstance(reply.body[0], str) else ""
        raise RuntimeError(words or "the player refused")


def _build_player(connection, bus_name: str) -> Player:
    identity_props = _get_all(connection, bus_name, IFACE_ROOT)
    player_props = _get_all(connection, bus_name, IFACE_PLAYER)
    metadata = parse_metadata(player_props.get("Metadata", (None, {}))[1])
    return Player(
        bus_name=bus_name,
        identity=identity_props.get("Identity", (None, bus_name))[1],
        desktop_entry=identity_props.get("DesktopEntry", (None, ""))[1],
        playback_status=player_props.get("PlaybackStatus", (None, "Stopped"))[1],
        title=metadata["title"],
        artist=metadata["artist"],
        album=metadata["album"],
        url=metadata["url"],
        can_go_next=player_props.get("CanGoNext", (None, False))[1],
        can_go_previous=player_props.get("CanGoPrevious", (None, False))[1],
        can_pause=player_props.get("CanPause", (None, False))[1],
        can_play=player_props.get("CanPlay", (None, False))[1],
    )


class MprisBackend(MediaBackend):
    def get_players(self) -> list[Player]:
        """All players. Errors are not caught here, the StatusWorker shows
        them. If only some players cannot be read, they are left out.
        """
        connection = open_dbus_connection(bus="SESSION")
        try:
            dbus_addr = DBusAddress("/org/freedesktop/DBus", bus_name=BUS_NAME_DBUS, interface=BUS_NAME_DBUS)
            msg = new_method_call(dbus_addr, "ListNames")
            names = _reply_body(connection.send_and_get_reply(msg, timeout=5))[0]
            # The sequence from D-Bus can change. A sorted list keeps the
            # rows in place.
            players, failure = [], None
            for name in sorted(filter_mpris_names(names)):
                try:
                    players.append(_build_player(connection, name))
                except (DBusErrorResponse, TimeoutError) as e:
                    failure = e
            if failure is not None and not players:
                raise failure
            return players
        finally:
            connection.close()

    def play_pause(self, bus_name: str) -> None:
        connection = open_dbus_connection(bus="SESSION")
        try:
            _call_player_method(connection, bus_name, "PlayPause")
        finally:
            connection.close()

    def next(self, bus_name: str) -> None:
        connection = open_dbus_connection(bus="SESSION")
        try:
            _call_player_method(connection, bus_name, "Next")
        finally:
            connection.close()

    def previous(self, bus_name: str) -> None:
        connection = open_dbus_connection(bus="SESSION")
        try:
            _call_player_method(connection, bus_name, "Previous")
        finally:
            connection.close()
