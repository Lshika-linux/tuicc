"""Makes window titles shorter, for the sidebar and the preview.

A terminal with htop then shows "htop" and not only "kitty". This is a
separate file, because no module imports a different one.
"""

import re


_TITLE_SPLIT_RE = re.compile(r"\s+[-—–|]\s+")


def condense_title(app, title, cfg):
    """The part of the title that tells more than the name of the app, or "".

    A terminal shows its full title, a browser the name of the site, and all
    other apps the first part. [title_condense] in the config tells which
    apps are terminals and browsers.
    """
    app_l = (app or "").lower()
    title = (title or "").strip()
    if not title:
        return ""

    if app_l in cfg.terminal_apps:
        # "~" is the title of a shell in the home directory. It tells
        # nothing.
        if title == "~":
            return ""
        return title

    parts = [p.strip() for p in _TITLE_SPLIT_RE.split(title) if p.strip()]
    if not parts:
        return title

    if app_l in cfg.browser_apps:
        segs = [p for p in parts if p.lower() not in cfg.browser_title_names] or parts
        return segs[-1]

    first = parts[0]
    if first.lower() == app_l:
        return ""
    return first
