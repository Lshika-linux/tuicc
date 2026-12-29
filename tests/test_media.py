"""Tests for the MPRIS media backend's pure logic (filter_mpris_names,
parse_metadata) — mpris.py talks to players directly over D-Bus (no CLI
text to parse), so what's tested here is the pure data-shaping logic,
separate from the D-Bus I/O itself, same split test_connectivity.py
uses for iwd.py. Fixtures are real data captured live
(Firefox playing a YouTube tab, org.mpris.MediaPlayer2.firefox — note
mpris:length and mpris:artUrl are genuinely absent, not trimmed for
brevity).
"""

import pytest
from jeepney import DBusErrorResponse, HeaderFields, new_error, new_method_return

import tuicc.media.mpris as mpris_module
from tuicc.media.mpris import MprisBackend, filter_mpris_names, parse_metadata


# ---------- filter_mpris_names ----------

def test_filter_mpris_names_keeps_only_mpris_prefixed():
    names = [
        "org.freedesktop.DBus",
        "org.mpris.MediaPlayer2.firefox.instance_1_416",
        ":1.42",
        "org.mpris.MediaPlayer2.mpv",
    ]
    assert filter_mpris_names(names) == [
        "org.mpris.MediaPlayer2.firefox.instance_1_416",
        "org.mpris.MediaPlayer2.mpv",
    ]


def test_filter_mpris_names_empty_list_returns_empty():
    assert filter_mpris_names([]) == []


def test_filter_mpris_names_no_players_running():
    assert filter_mpris_names(["org.freedesktop.DBus", ":1.1"]) == []


# ---------- parse_metadata ----------
# Real, captured-live fixture: Firefox's own MPRIS Metadata for a
# YouTube tab. mpris:length and mpris:artUrl are absent entirely — not
# every player fills in every field the spec allows.
FIREFOX_METADATA = {
    "mpris:trackid": ("o", "/org/mpris/MediaPlayer2/firefox"),
    "xesam:album": ("s", ""),
    "xesam:artist": ("as", ["낮달"]),
    "xesam:title": ("s", "Lo-Fi for Foxes (Only)"),
    "xesam:url": ("s", "https://www.youtube.com/watch?v=khnr4-ehwKA"),
}


def test_parse_metadata_real_firefox_fixture():
    result = parse_metadata(FIREFOX_METADATA)
    assert result == {
        "title": "Lo-Fi for Foxes (Only)", "artist": "낮달", "album": "",
        "url": "https://www.youtube.com/watch?v=khnr4-ehwKA",
    }


def test_parse_metadata_joins_multiple_artists():
    metadata = {"xesam:artist": ("as", ["Artist One", "Artist Two"])}
    assert parse_metadata(metadata)["artist"] == "Artist One, Artist Two"


def test_parse_metadata_missing_fields_default_to_empty():
    # A player that fills in nothing at all — must not KeyError.
    assert parse_metadata({}) == {"title": "", "artist": "", "album": "", "url": ""}


def test_parse_metadata_empty_artist_list_is_empty_string_not_comma():
    metadata = {"xesam:artist": ("as", [])}
    assert parse_metadata(metadata)["artist"] == ""


# ---------- no-silent-failure: real exceptions must propagate ----------

def test_get_players_propagates_dbus_connection_failure(monkeypatch):
    def _raise(**kwargs):
        raise ConnectionError("SESSION bus unreachable")

    monkeypatch.setattr(mpris_module, "open_dbus_connection", _raise)

    with pytest.raises(ConnectionError):
        MprisBackend().get_players()


# ---------- several players, one of them broken ----------

class _FakeSessionBus:
    """Answers ListNames, GetAll and the transport calls; a player's
    entry is either its properties or the exception reading it raises."""

    def __init__(self, players, refuse=None):
        self.players = players
        self.refuse = refuse

    def send_and_get_reply(self, msg, *, timeout=None):
        fields = msg.header.fields
        member = fields[HeaderFields.member]
        if member == "ListNames":
            return _reply(msg, "as", (["org.freedesktop.DBus", ":1.5", *self.players],))
        if member != "GetAll":
            return new_error(msg, "org.mpris.Error", "s", (self.refuse,)) if self.refuse is not None else _reply(msg)
        props = self.players[fields[HeaderFields.destination]]
        if isinstance(props, TimeoutError):
            raise props
        if isinstance(props, str):
            return new_error(msg, "org.freedesktop.DBus.Error.UnknownObject", "s", (props,))
        return _reply(msg, "a{sv}", (props,))

    def close(self):
        pass


def _reply(msg, signature=None, body=()):
    msg.header.serial = 1
    return new_method_return(msg, signature, body)


def _on_the_bus(monkeypatch, players, refuse=None):
    monkeypatch.setattr(mpris_module, "open_dbus_connection", lambda **kwargs: _FakeSessionBus(players, refuse))


FIREFOX = {"Identity": ("s", "Firefox"), "PlaybackStatus": ("s", "Playing")}


@pytest.mark.parametrize("broken", [TimeoutError(), "No such object"])
def test_one_broken_player_does_not_hide_the_others(monkeypatch, broken):
    _on_the_bus(monkeypatch, {"org.mpris.MediaPlayer2.a_broken": broken, "org.mpris.MediaPlayer2.firefox": FIREFOX})

    assert [p.identity for p in MprisBackend().get_players()] == ["Firefox"]


@pytest.mark.parametrize("broken", [TimeoutError(), "No such object"])
def test_only_broken_players_is_an_error_not_an_empty_list(monkeypatch, broken):
    _on_the_bus(monkeypatch, {"org.mpris.MediaPlayer2.a_broken": broken})

    with pytest.raises((TimeoutError, DBusErrorResponse)):
        MprisBackend().get_players()


def test_a_player_that_refuses_is_an_error_in_its_own_words(monkeypatch):
    _on_the_bus(monkeypatch, {}, refuse="Nothing to play")

    for action in (MprisBackend().play_pause, MprisBackend().next, MprisBackend().previous):
        with pytest.raises(RuntimeError, match="^Nothing to play$"):
            action("org.mpris.MediaPlayer2.firefox")
