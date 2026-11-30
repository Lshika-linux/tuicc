"""RWB ("real world box") — time, date, and (when [weather] is
configured) a compact weather readout, with a detailed weather summary
in the preview panel when the box is selected. Renamed from clock.py:
the module stopped being "just the clock" once weather.py landed.

The box itself stays compact on purpose (one extra line, not a
multi-line dump) — the detail lives in the preview panel instead,
reusing tuicc's own sidebar+preview identity rather than growing the
box itself. Nothing here auto-resizes the box to fit more — that's the
user's own call via F2, same "user owns layout footprint" principle
CLAUDE/NOTES/design-decisions.md's layout-scaling notes already cover.
"""

import curses
from datetime import datetime

from tuicc.navigation import NavItem
from tuicc.render_utils import draw_box_outline, centered_x, display_width, draw_width_safe, wc_truncate


def _icon_gap(icon: str) -> str:
    """A single space when icon renders single-width, "" otherwise.

    The "no space between icon and temperature" decision below (both
    _weather_line and _build_weather_preview) assumed every icon is a
    wide/double-column emoji glyph, whose own extra terminal column
    already reads as a visual gap — true for every icon in
    weather.py's _WMO_ICONS except ▥ (FOG), documented there as
    deliberately single-width (no classic dingbat covers fog well).
    Found live: a fog day in the daily outlook rendered as "▥11-23°C",
    visibly cramped next to the wide icons' "🌧️ 13-18°C" on the same
    line. Adding the space back only when the icon doesn't already have
    the extra column fixes that one case without touching the
    deliberate no-space behavior for every wide icon.
    """
    return "" if display_width(icon) >= 2 else " "


def _weather_configured(cfg) -> bool:
    """Whether [weather] is set up at all, derived from cfg alone (no
    live RenderContext/status snapshot needed) — any of the three
    location sources (lat/lon, geoclue, ip_approx) being set means it
    is. Shared by required_fh() and draw()'s own row-3 hint below, so
    both agree on the exact same condition.
    """
    return cfg.weather_geoclue or cfg.weather_ip_approx or cfg.weather_lat is not None


def required_fh(cfg) -> int:
    """Time + date + a third row, always — that third row shows real
    weather when [weather] is configured, or a short "you can opt into
    this" hint when it isn't (see draw()'s own row-3 handling), so
    unlike most required_fh() functions this one is a plain constant
    now: the row exists either way, only its CONTENT depends on
    config. Plus 2 for the border. Used by render.py's apply_auto_fh()
    for boxes with fh_auto set.
    """
    return 3 + 2


def _weather_line(ctx):
    """Returns (text, color_pair) for the box's own compact weather
    line — icon + temperature, plus ctx.config.weather_city_code
    inline in front of it when the user's set one (e.g. "PRG ☀️18°C")
    — a plain personal-preference display badge, never auto-derived
    (see Config.weather_city_code's own docstring for why), empty by
    default. Or (None, 0) when weather isn't configured at all
    (ctx.status is None, or the "weather" domain was never registered
    — see app_setup.py's conditional registration). Distinguishes "not
    configured" (draw nothing) from "configured but erroring" (draw a
    visible ⚠) — never a guessed value in either case, same discipline
    as bars.py's own BarSpec.urgent handling.

    The domain_names() check below is load-bearing, not defensive
    hygiene: ctx.status.get()/get_error() raise a bare KeyError for a
    domain that was never registered (StatusWorker's own direct dict
    indexing) — "weather" only IS registered when [weather] is
    configured, so calling .get("weather") unconditionally crashed
    draw() on every frame for anyone running the packaged default
    as-is. Found live, confirmed via a fresh-clone repro matching the
    README's own "Try it" instructions exactly.
    """
    theme = ctx.theme or {}
    if ctx.status is None or "weather" not in ctx.status.domain_names():
        return None, 0
    weather = ctx.status.get("weather")
    error = ctx.status.get_error("weather")
    if weather is not None:
        code = f"{ctx.config.weather_city_code} " if ctx.config.weather_city_code else ""
        # No space between icon and temperature for wide icons: the
        # icon's own double-column emoji presentation already reads as
        # visually wider than a plain character, so a following space
        # made the gap look oversized next to it — confirmed live from
        # a screenshot of the real box (☀️ 27°C had a noticeably bigger
        # gap than the code-to-icon or date-to-city-code gaps). A
        # single-width icon (▥ FOG) doesn't get that free column, so
        # _icon_gap() puts a real space back just for it — see its own
        # docstring.
        gap = _icon_gap(weather.icon)
        return f"{code}{weather.icon}{gap}{weather.temperature_c:.0f}°C", theme.get("text", 0)
    if error is not None:
        return "⚠ unavailable", theme.get("urgent", 0) | curses.A_BOLD
    return None, 0  # not configured, or not polled yet


def _build_weather_preview(ctx) -> list[tuple[str, int]] | None:
    """The detailed view shown in preview.py while this box is
    selected — same (text, color_pair)-per-line shape every other
    module's preview_text already uses. None when weather isn't
    configured (mirrors _weather_line above), so nav_items() knows to
    stay non-interactive in that case, same as clock.py always was.
    One color per whole line (preview_text's own shape has no per-
    segment styling) — location+conditions on their own line, the
    day-by-day outlook strip on another, not interleaved.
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
    # No space between icon and temperature for wide icons — same fix,
    # and same _icon_gap() exception for single-width ▥ FOG, as
    # _weather_line's own compact box line above.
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
        stdscr.addstr(y + 2, date_x, date_str, theme.get("text", 0))
    except curses.error:
        pass

    weather_line, weather_color = _weather_line(ctx)
    if weather_line is not None:
        weather_x = x + 1 + centered_x(0, inner_w, weather_line)
        # draw_width_safe, not a plain addstr — weather_line can start
        # with a wide/emoji icon glyph, see its own docstring for why
        # a single addstr() call spanning one isn't safe even with
        # correct width math.
        draw_width_safe(stdscr, y + 3, weather_x, weather_line, weather_color)
    elif not _weather_configured(ctx.config):
        # Row 3 is reserved either way (see required_fh()) — when
        # there's no real weather to show, use it to point at the
        # opt-in instead of leaving it silently blank, so the box
        # itself hints that this exists rather than only README/
        # config.toml's own comments. Deliberately dim, not the
        # accent/text colors real content uses — a hint, not a value.
        hint = wc_truncate("cfg: weather", max(inner_w, 0))
        hint_x = x + 1 + centered_x(0, inner_w, hint)
        try:
            stdscr.addstr(y + 3, hint_x, hint, theme.get("text", 0) | curses.A_DIM)
        except curses.error:
            pass


def nav_items(box, ctx, module_name) -> list[NavItem]:
    preview_text = _build_weather_preview(ctx)
    if preview_text is None:
        return []  # weather not configured — box stays non-interactive, as before
    x, y, w, h = box
    error = ctx.status.get_error("weather") if ctx.status is not None else None
    return [NavItem(
        id=f"{module_name}:weather",
        rect=(x, y, w, h),
        # Dedicated, unregistered target_kind — same precedent as
        # sysmon.py's own "sysmon_diagnostics" row: no ACTION_HANDLERS
        # entry means Enter is a safe no-op, exactly right for a
        # read-only Context box with no action (VISION.md's
        # four-category test).
        target_kind="rwb_weather",
        preview_text=preview_text,
        preview_urgent=error is not None,
    )]
