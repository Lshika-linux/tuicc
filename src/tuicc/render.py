"""The list of modules, and the functions that draw all of them.

IMPORTANT: This file must not contain code for a specific module. To add a
module, add one line to MODULES and one to NAV_PROVIDERS. Do not change
draw_all() or collect_nav_items().

The other lists are optional:
- PREVIEW_RENDERERS: the function that draws NavItem.preview_data in the
  preview. See
  CLAUDE/NOTES/design-decisions.md#module-self-sufficiency-vs-preview.
- AUTO_FH_PROVIDERS: the function that calculates the height of an fh_auto
  box from the config, see layout.py.
- SEARCH_MODULES: the modules that keep their colors while the user types an
  app name. All others become dim.
- QUESTION_PROVIDERS: a function that returns a NavItem with a question for
  the user, or None. During a question, only the box that shows it keeps its
  colors.
"""

import dataclasses

from tuicc.modules import (
    sidebar,
    sidebar_compact,
    preview,
    quick_actions,
    rwb,
    launcher,
    connectivity,
    power_menu,
    winrestore,
    control,
    media,
    bars,
    sysmon,
)
from tuicc.actions import BASE_HANDLERS
from tuicc.render_utils import (
    centered_x, display_width, draw_box_outline, draw_width_safe, turned_down, wc_truncate,
)


MODULES = {
    "sidebar": sidebar.draw,
    "sidebar_compact": sidebar_compact.draw,
    "preview": preview.draw,
    "quick_actions": quick_actions.draw,
    "rwb": rwb.draw,
    "launcher": launcher.draw,
    "connectivity": connectivity.draw,
    "power_menu": power_menu.draw,
    "winrestore": winrestore.draw,
    "control": control.draw,
    "media": media.draw,
    "bars": bars.draw,
    "sysmon": sysmon.draw,
}

NAV_PROVIDERS = {
    "sidebar": sidebar.nav_items,
    "sidebar_compact": sidebar_compact.nav_items,
    "preview": preview.nav_items,
    "quick_actions": quick_actions.nav_items,
    "rwb": rwb.nav_items,
    "launcher": launcher.nav_items,
    "connectivity": connectivity.nav_items,
    "power_menu": power_menu.nav_items,
    "winrestore": winrestore.nav_items,
    "control": control.nav_items,
    "media": media.nav_items,
    "bars": bars.nav_items,
    "sysmon": sysmon.nav_items,
}

PREVIEW_RENDERERS = {
    "connectivity": connectivity.draw_preview,
    "launcher": launcher.draw_preview,
}

AUTO_FH_PROVIDERS = {
    "control": control.required_fh,
    "connectivity": connectivity.required_fh,
    "media": media.required_fh,
    "winrestore": winrestore.required_fh,
    "rwb": rwb.required_fh,
}

QUESTION_PROVIDERS = {
    "connectivity": connectivity.question_item,
}

SEARCH_MODULES = {"launcher", "preview", "sidebar", "sidebar_compact"}

ACTION_HANDLERS = dict(BASE_HANDLERS)
ACTION_HANDLERS[quick_actions.TARGET_KIND] = quick_actions.handle
ACTION_HANDLERS[power_menu.TARGET_KIND] = power_menu.handle
ACTION_HANDLERS[control.TARGET_KIND] = control.handle
ACTION_HANDLERS.update(connectivity.HANDLERS)
ACTION_HANDLERS.update(winrestore.HANDLERS)
ACTION_HANDLERS.update(media.HANDLERS)
ACTION_HANDLERS.update(sysmon.HANDLERS)


# A smaller box has no room for anything but its frame.
MIN_WIDTH, MIN_HEIGHT = 5, 3


def draw_unknown(stdscr, box, ctx, module_name):
    """Draw a box whose name is not in MODULES.

    A layout can have a name with a typing error, or the name of a module
    that is no longer there. The user must see that. The other boxes work.
    """
    x, y, w, h = box
    color = (ctx.theme or {}).get("urgent", 0)
    draw_box_outline(stdscr, y, x, h, w, color)
    lines = [f"⚠ unknown module: {module_name}"]
    if display_width(lines[0]) > w - 2 and h >= 4:
        lines = ["⚠ unknown module:", module_name]
    top = y + (h - len(lines)) // 2
    for row, line in enumerate(lines, start=top):
        text = wc_truncate(line, w - 2)
        draw_width_safe(stdscr, row, centered_x(x + 1, w - 2, text), text, color)


def draw_all(stdscr, layout, boxes, ctx):
    others_ctx, lit = ctx, ()
    if ctx.question_has_keys or ctx.search_has_keys:
        lit = {ctx.question_box} if ctx.question_has_keys else SEARCH_MODULES
        others_ctx = dataclasses.replace(ctx, theme=turned_down(ctx.theme or {}), control_colors={})
    for module_box in layout.boxes:
        x, y, w, h = boxes[module_box.name]
        if w <= 0 or h <= 0:
            # The box has no space left, see layout_engine.compute_boxes().
            continue
        module_ctx = ctx if module_box.name in lit else others_ctx
        if w < MIN_WIDTH or h < MIN_HEIGHT:
            draw_box_outline(stdscr, y, x, h, w, (module_ctx.theme or {}).get("border", 0))
            continue
        draw_fn = MODULES.get(module_box.name, draw_unknown)
        draw_fn(stdscr, boxes[module_box.name], module_ctx, module_box.name)


def asked(ctx):
    """The question that waits for an answer as a NavItem, or None."""
    questions = (provider(ctx) for provider in QUESTION_PROVIDERS.values())
    return next((question for question in questions if question is not None), None)


def apply_auto_fh(layout, cfg):
    """Calculate the height of each fh_auto box, see layout.py.

    This runs after the config is complete: at the start and after a change
    of the layout. It cannot run in config.py, because it needs the complete
    Config. A module without an entry in AUTO_FH_PROVIDERS keeps its height.
    """
    for box in layout.boxes:
        if not box.fh_auto:
            continue
        provider = AUTO_FH_PROVIDERS.get(box.name)
        if provider is not None:
            box.fh = provider(cfg)


def collect_nav_items(layout, boxes, ctx):
    items = []
    for module_box in layout.boxes:
        nav_fn = NAV_PROVIDERS.get(module_box.name)
        if nav_fn is None:
            continue
        x, y, w, h = boxes[module_box.name]
        if w <= 0 or h <= 0:
            # The box is not visible, so its items cannot be selected.
            continue
        items.extend(nav_fn(boxes[module_box.name], ctx, module_box.name))
    return items
