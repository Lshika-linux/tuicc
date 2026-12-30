"""Module "RWB" (real world box): the time, the date and the weather.

The box shows only one line of weather. The preview shows the details while
the box is selected.
"""

import curses
from datetime import datetime

from tuicc.navigation import NavItem
from tuicc.render_utils import draw_box_outline, centered_x, display_width, draw_width_safe, wc_truncate


def _icon_gap(icon: str) -> str:
    """The space between the icon and the temperature.

    The weather icons are 2 columns wide and already look as if a space
    comes after them. The "?" for an unknown code is 1 column wide and needs
    a space.
    """
    return "" if display_width(icon) >= 2 else " "


def _weather_configured(cfg) -> bool:
    """True if the config has a location for the weather: lat/lon, geoclue or
    ip_approx.
    """
    return cfg.weather_geoclue or cfg.weather_ip_approx or cfg.weather_lat is not None


def required_fh(cfg) -> int:
    """The number of rows: time, date, weather, and 2 for the border. If there
    is no weather in the config, the third row tells the user how to get it.
    """
    return 3 + 2


def _weather_line(ctx):
    """Return (text, color_pair) for the weather line, for example "PRG
    ☀️18°C", or (None, 0) if [weather] is not in the config.

    weather_city_code from the config comes first. If the last poll failed,
    the line shows ⚠.

    The domain "weather" exists only if [weather] is in the config, and
    status.get() raises a KeyError for an unknown domain. Thus this function
    examines domain_names() first.
    """
    theme = ctx.theme or {}
    if ctx.status is None or "weather" not in ctx.status.domain_names():
        return None, 0
    weather = ctx.status.get("weather")
    error = ctx.status.get_error("weather")
    if weather is not None:
        code = f"{ctx.config.weather_city_code} " if ctx.config.weather_city_code else ""
        # See _icon_gap().
        gap = _icon_gap(weather.icon)
        return f"{code}{weather.icon}{gap}{weather.temperature_c:.0f}°C", theme.get("text", 0)
    if error is not None:
        return "⚠ unavailable", theme.get("urgent", 0) | curses.A_BOLD
    return None, 0  # not configured, or not polled yet


def _build_weather_preview(ctx) -> list[tuple[str, int]] | None:
    """The weather details for the preview, or None if there is no weather in
    the config.

    Each line has one color: the location and conditions first, then the
    days.
    """
    theme = ctx.theme or {}
    if ctx.status is None or "weather" not in ctx.status.domain_names():
        return None
    weather = ctx.status.get("weather")
    error = ctx.status.get_error("weather")
    if weather is None and error is None:
        return None
    if weather is None:
        return [
            ("⚠ Weather unavailable", theme.get("urgent", 0) | curses.A_BOLD),
            (error, theme.get("urgent", 0)),
        ]
    # See _icon_gap().
    outlook = "   ".join(
        f"{day.date} {day.icon}{_icon_gap(day.icon)}{day.low_c:.0f}-{day.high_c:.0f}°C" for day in weather.days
    )
    return [
        (f"{weather.location_name}   {weather.icon}{_icon_gap(weather.icon)}{weather.temperature_c:.0f}°C   {weather.description}", theme.get("accent", 0)),
        (f"feels {weather.apparent_temperature_c:.0f}°C   wind {weather.wind_speed_kmh:.0f} km/h   humidity {weather.humidity_pct}%", theme.get("text", 0)),
        ("", 0),
        (outlook, theme.get("text", 0)),
    ]


def draw(stdscr, box, ctx, module_name):
    x, y, w, h = box
    theme = ctx.theme or {}

    is_active = module_name == ctx.active_module
    outer_color = theme.get("border_selected", 0) if is_active else theme.get("border", 0)
    draw_box_outline(stdscr, y, x, h, w, outer_color)

    now = datetime.now()
    time_str = now.strftime(ctx.config.rwb_time_format)
    date_str = now.strftime(ctx.config.rwb_date_format)

    inner_w = w - 2
    # Truncated to the box: an overlong line would otherwise run past
    # the right border, and at the terminal's right edge curses wraps
    # the rest onto the next row at column 0.
    time_str = wc_truncate(time_str, max(inner_w, 0))
    date_str = wc_truncate(date_str, max(inner_w, 0))
    time_x = x + 1 + centered_x(0, inner_w, time_str)
    date_x = x + 1 + centered_x(0, inner_w, date_str)

    try:
        stdscr.addstr(y + 1, time_x, time_str, theme.get("accent", 0))
        if h >= 4:
            stdscr.addstr(y + 2, date_x, date_str, theme.get("text", 0))
    except curses.error:
        pass
    if h < 5:
        return

    weather_line, weather_color = _weather_line(ctx)
    if weather_line is not None:
        weather_line = wc_truncate(weather_line, max(inner_w, 0))
        weather_x = x + 1 + centered_x(0, inner_w, weather_line)
        # Icons are 2 columns wide, and a usual addstr() draws them
        # incorrectly.
        draw_width_safe(stdscr, y + 3, weather_x, weather_line, weather_color)
    elif not _weather_configured(ctx.config):
        # No weather in the config: show how to get it. The text is dim,
        # because it is not a value.
        hint = wc_truncate("cfg: weather", max(inner_w, 0))
        hint_x = x + 1 + centered_x(0, inner_w, hint)
        try:
            stdscr.addstr(y + 3, hint_x, hint, theme.get("text", 0) | curses.A_DIM)
        except curses.error:
            pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    preview_text = _build_weather_preview(ctx)
    if preview_text is None:
        return []  # no weather in the config, so there is nothing to select
    x, y, w, h = box
    error = ctx.status.get_error("weather") if ctx.status is not None else None
    return [NavItem(
        id=f"{module_name}:weather",
        rect=(x, y, w, h),
        # This target_kind has no handler, so Enter does nothing.
        target_kind="rwb_weather",
        preview_text=preview_text,
        preview_urgent=error is not None,
    )]
