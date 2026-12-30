"""Weather from Open-Meteo: the current conditions and a short forecast.

The location comes from one source that the user selected in the config:
coordinates, geoclue or ip_approx. tuicc never finds the location without
permission. An incorrect location would also look the same as a correct one.
config.py makes sure that there is a maximum of one source. See
CLAUDE/NOTES/design-decisions.md#weather-location-sources.

The HTTP call uses urllib, so no other package is necessary.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from jeepney import DBusAddress, MessageType, new_method_call
from jeepney.io.blocking import open_dbus_connection

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
# ip-api.com is free and needs no key. The comment in defaults/config.toml
# also names it, so that the user knows who gets the request.
IP_API_URL = "http://ip-api.com/json/"

GEOCLUE_BUS = "org.freedesktop.GeoClue2"
# The weather doesn't change fast, and this is a free API worth being
# polite to.
REFRESH_SECONDS = 900
# After a failure, doubled with every further one up to REFRESH_SECONDS.
RETRY_SECONDS = 30
# How often a WeatherSource looks at the clock.
CHECK_SECONDS = 5

# The maximum time to wait for a location from GeoClue2. A location from
# WiFi can take some seconds.
GEOCLUE_WAIT_SECONDS = 8.0

# WMO weather codes, as Open-Meteo uses them, in 7 groups. An unknown code
# gives ("?", "Unknown").
#
# These emoji are 2 columns wide and need special code to draw, see
# CLAUDE/NOTES/design-decisions.md#rwb-wide-character-corruption. Before you
# add one, measure it with wcwidth(). ⛅ is wide without a variation selector
# (U+FE0F), the others need it.
#
# If a font does not have an emoji, use ▥ for fog and ☂️ for rain.
_CLEAR = "☀️"
_PARTLY_CLOUDY = "⛅"
_OVERCAST = "☁️"
_FOG = "🌫️"
_RAIN = "🌧️"
_SNOW = "❄️"
_THUNDERSTORM = "⛈️"

_WMO_ICONS = {
    0: (_CLEAR, "Clear"),
    1: (_CLEAR, "Mainly clear"),
    2: (_PARTLY_CLOUDY, "Partly cloudy"),
    3: (_OVERCAST, "Overcast"),
    45: (_FOG, "Fog"),
    48: (_FOG, "Depositing rime fog"),
    51: (_RAIN, "Light drizzle"),
    53: (_RAIN, "Moderate drizzle"),
    55: (_RAIN, "Dense drizzle"),
    56: (_RAIN, "Freezing drizzle"),
    57: (_RAIN, "Freezing drizzle"),
    61: (_RAIN, "Slight rain"),
    63: (_RAIN, "Moderate rain"),
    65: (_RAIN, "Heavy rain"),
    66: (_RAIN, "Freezing rain"),
    67: (_RAIN, "Freezing rain"),
    71: (_SNOW, "Slight snow"),
    73: (_SNOW, "Moderate snow"),
    75: (_SNOW, "Heavy snow"),
    77: (_SNOW, "Snow grains"),
    80: (_RAIN, "Slight rain showers"),
    81: (_RAIN, "Moderate rain showers"),
    82: (_RAIN, "Violent rain showers"),
    85: (_SNOW, "Slight snow showers"),
    86: (_SNOW, "Heavy snow showers"),
    95: (_THUNDERSTORM, "Thunderstorm"),
    96: (_THUNDERSTORM, "Thunderstorm with hail"),
    99: (_THUNDERSTORM, "Thunderstorm with hail"),
}


def wmo_code_to_icon(code: int) -> tuple[str, str]:
    return _WMO_ICONS.get(code, ("?", "Unknown"))


@dataclass
class DayForecast:
    date: str  # "DD.MM"
    icon: str
    high_c: float
    low_c: float


@dataclass
class WeatherNow:
    location_name: str
    temperature_c: float
    apparent_temperature_c: float
    humidity_pct: int
    wind_speed_kmh: float
    icon: str
    description: str
    # Today, then the other days that fetch_forecast() asked for.
    days: list[DayForecast]


def _format_day(iso_date: str) -> str:
    # "2026-08-15" -> "15.08"
    year, month, day = iso_date.split("-")
    return f"{day}.{month}"


def parse_forecast(data: dict, location_name: str) -> WeatherNow:
    """Change the JSON from Open-Meteo into a WeatherNow.

    If the API reports an error, raise a ValueError with its reason.
    """
    if data.get("error"):
        raise ValueError(data.get("reason", "Open-Meteo returned an error"))
    current = data["current"]
    daily = data["daily"]
    icon, desc = wmo_code_to_icon(current["weather_code"])
    days = []
    for i in range(len(daily["time"])):
        day_icon, _ = wmo_code_to_icon(daily["weather_code"][i])
        days.append(DayForecast(
            date=_format_day(daily["time"][i]),
            icon=day_icon,
            high_c=daily["temperature_2m_max"][i],
            low_c=daily["temperature_2m_min"][i],
        ))
    return WeatherNow(
        location_name=location_name,
        temperature_c=current["temperature_2m"],
        apparent_temperature_c=current["apparent_temperature"],
        humidity_pct=current["relative_humidity_2m"],
        wind_speed_kmh=current["wind_speed_10m"],
        icon=icon,
        description=desc,
        days=days,
    )


def _get_json(url: str, timeout: float) -> dict:
    """Get JSON from a URL. Raise an OSError if this fails, or a ValueError if
    the answer is not JSON.
    """
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as e:
        # The reason itself, not "<urlopen error [Errno -3] ...>" around it.
        raise ConnectionError(getattr(e.reason, "strerror", None) or str(e.reason)) from e


def fetch_forecast(lat: float, lon: float) -> dict:
    params = urllib.parse.urlencode({
        "latitude": lat,
        "longitude": lon,
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m,wind_direction_10m",
        "daily": "temperature_2m_max,temperature_2m_min,weather_code",
        "timezone": "auto",
        "forecast_days": 3,
    })
    return _get_json(f"{OPEN_METEO_URL}?{params}", timeout=10)


def resolve_from_ip() -> tuple[float, float, str | None]:
    """Get the approximate location from ip-api.com. If the service reports an
    error, raise it.
    """
    data = _get_json(IP_API_URL, timeout=5)
    if data.get("status") != "success":
        raise ValueError(data.get("message", "ip-api.com lookup failed"))
    return data["lat"], data["lon"], data.get("city")


def _dbus_call(connection, bus_name, path, interface, member, signature="", body=()):
    """A D-Bus call, the same as in connectivity/util.py. It is a copy, so that
    this file does not import from connectivity.
    """
    addr = DBusAddress(path, bus_name=bus_name, interface=interface)
    msg = new_method_call(addr, member, signature, body)
    reply = connection.send_and_get_reply(msg, timeout=5)
    if reply.header.message_type == MessageType.error:
        raise RuntimeError(str(reply.body[0]) if reply.body else "GeoClue2 refused")
    return reply.body


def resolve_from_geoclue() -> tuple[float, float, str | None]:
    """Get the location from GeoClue2 on the system bus.

    The steps are: get a client, set its DesktopId (some systems need it for
    the permission), start it, wait for the location, read it, stop the
    client. D-Bus errors are not caught here.

    This is not tested with a real GeoClue2, see
    CLAUDE/NOTES/known-limitations.md#weather-geoclue-unverified.
    """
    client_iface = "org.freedesktop.GeoClue2.Client"
    connection = open_dbus_connection(bus="SYSTEM")
    try:
        (client_path,) = _dbus_call(
            connection, GEOCLUE_BUS, "/org/freedesktop/GeoClue2/Manager",
            "org.freedesktop.GeoClue2.Manager", "GetClient",
        )
        _dbus_call(
            connection, GEOCLUE_BUS, client_path,
            "org.freedesktop.DBus.Properties", "Set", "ssv",
            (client_iface, "DesktopId", ("s", "tuicc")),
        )
        _dbus_call(connection, GEOCLUE_BUS, client_path, client_iface, "Start")
        location_path = None
        deadline = time.monotonic() + GEOCLUE_WAIT_SECONDS
        while time.monotonic() < deadline:
            (props,) = _dbus_call(
                connection, GEOCLUE_BUS, client_path,
                "org.freedesktop.DBus.Properties", "GetAll", "s", (client_iface,),
            )
            location = props.get("Location", (None, "/"))[1]
            if location != "/":
                location_path = location
                break
            time.sleep(0.2)
        if location_path is None:
            raise RuntimeError(f"GeoClue2 did not resolve a location within {GEOCLUE_WAIT_SECONDS}s")
        (loc_props,) = _dbus_call(
            connection, GEOCLUE_BUS, location_path,
            "org.freedesktop.DBus.Properties", "GetAll", "s",
            ("org.freedesktop.GeoClue2.Location",),
        )
        lat = loc_props["Latitude"][1]
        lon = loc_props["Longitude"][1]
        _dbus_call(connection, GEOCLUE_BUS, client_path, client_iface, "Stop")
        return lat, lon, None
    finally:
        connection.close()


_location_cache: tuple[float, float, str | None] | None = None


def resolve_location(cfg) -> tuple[float, float, str | None]:
    """Find the location and store it until tuicc stops.

    The source is asked only one time, not at each weather update. The user
    must not be located again and again in the background.
    """
    global _location_cache
    if _location_cache is not None:
        return _location_cache
    if cfg.weather_lat is not None and cfg.weather_lon is not None:
        _location_cache = (cfg.weather_lat, cfg.weather_lon, cfg.weather_name)
    elif cfg.weather_geoclue:
        lat, lon, name = resolve_from_geoclue()
        _location_cache = (lat, lon, cfg.weather_name or name)
    else:
        lat, lon, name = resolve_from_ip()
        _location_cache = (lat, lon, cfg.weather_name or name)
    return _location_cache


def get_conditions(cfg) -> WeatherNow:
    """Location resolves once (cached above); the forecast itself
    re-fetches every call.
    """
    lat, lon, name = resolve_location(cfg)
    data = fetch_forecast(lat, lon)
    return parse_forecast(data, name or f"{lat:.2f}, {lon:.2f}")


class WeatherSource:
    """The two halves of the "weather" PushDomain. Asking goes over the
    network and can take many seconds, so it has a thread of its own and
    doesn't hold up the domains StatusWorker polls one after another.
    """

    def __init__(self, cfg):
        self._cfg = cfg
        self._failures = 0

    def refresh(self) -> WeatherNow:
        try:
            conditions = get_conditions(self._cfg)
        except Exception:
            self._failures += 1
            raise
        self._failures = 0
        return conditions

    def watch(self, stop_event):
        """Yield when it is time for an update.

        After an error, this is soon, because tuicc often starts before the
        network. The clock also counts the time in which the computer
        sleeps. time.monotonic() does not, and the weather would be old
        after a night.
        """
        while True:
            wait = REFRESH_SECONDS
            if self._failures:
                wait = min(RETRY_SECONDS * 2 ** (self._failures - 1), REFRESH_SECONDS)
            due = time.clock_gettime(time.CLOCK_BOOTTIME) + wait
            while time.clock_gettime(time.CLOCK_BOOTTIME) < due:
                if stop_event.wait(CHECK_SECONDS):
                    return
            yield
