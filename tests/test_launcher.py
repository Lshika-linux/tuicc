"""Tests for what a search finds (_loose_letters/filter_apps, pure
functions over strings/lists, no .desktop file scanning involved)
and LauncherState (the typing-mode session layer main.py's loop
drives) — no curses, no I/O.
"""

import os
import shlex

import pytest

import tuicc.modules.launcher as launcher
from tuicc.modules.launcher import (
    _loose_letters,
    filter_apps,
    LauncherState,
    handle_typing_key,
    enter_typing_mode,
    exit_typing_mode,
    resolve_selected,
    routed_target,
    chosen_target,
    placement_mode_options,
    default_placement_mode,
    placement_mode_display,
    cycle_placement_mode,
    _placement_hint_position,
    _row_label,
)
from tuicc.wm_config_parser import WmConfigInfo


class _FakeConfig:
    """Just enough of Config to exercise handle_typing_key's key lookups."""
    keybinds = {"left": 1001, "right": 1002, "up": 1003, "down": 1004}


_cfg = _FakeConfig()


# ---------- _loose_letters ----------

@pytest.mark.parametrize("query, text, letters", [
    ("firefox", "firefox", [0, 1, 2, 3, 4, 5, 6]),
    ("ffx", "Firefox", [0, 4, 6]),
    ("FFX", "firefox", [0, 4, 6]),
    ("xyz", "firefox", None),
    ("xf", "firefox", None),  # both are in it, but not in that order
    ("", "firefox", []),
])
def test_the_letters_of_a_search_scattered_over_a_name(query, text, letters):
    assert _loose_letters(query, text) == letters


# ---------- filter_apps ----------

def test_filter_apps_empty_query_returns_all_unfiltered():
    apps = [("Firefox", "firefox", "firefox"), ("kitty", "kitty", "kitty")]

    result = filter_apps("", apps)

    assert result == apps


def test_filter_apps_filters_non_matches():
    apps = [
        ("Firefox", "firefox", "firefox"),
        ("kitty", "kitty", "kitty"),
        ("LibreWolf", "librewolf", "librewolf"),
    ]

    result = filter_apps("fire", apps)

    assert [name for name, _cmd, _app_id in result] == ["Firefox"]


def test_filter_apps_ranks_better_matches_first():
    apps = [("LibreWolf", "librewolf", "librewolf"), ("Wofi", "wofi", "wofi")]

    # A word starts with it in both, but in Wofi it's the first one.
    result = filter_apps("wo", apps)

    assert [name for name, _cmd, _app_id in result] == ["Wofi", "LibreWolf"]


def test_filter_apps_no_matches_returns_empty_list():
    apps = [("Firefox", "firefox", "firefox"), ("kitty", "kitty", "kitty")]

    result = filter_apps("zzz", apps)

    assert result == []


def test_filter_apps_preserves_command_and_app_id_alongside_name():
    apps = [("Firefox", "firefox --private-window", "firefox")]

    result = filter_apps("fire", apps)

    assert result == [("Firefox", "firefox --private-window", "firefox")]


def _apps(*names):
    return [(name, name.lower(), name.lower()) for name in names]


def _found(query, apps, **kwargs):
    return [name for name, _cmd, _app_id in filter_apps(query, apps, **kwargs)]


def test_the_name_typed_in_full_comes_first_then_words_then_the_middle():
    apps = _apps("Codium", "Cool Desk", "Supercoder", "Visual Studio Code", "Code")

    # "Cool Desk" has c, o, d, e right at the front, but nobody who types
    # "code" means that one.
    assert _found("code", apps) == ["Code", "Visual Studio Code", "Supercoder"]


@pytest.mark.parametrize("query, found", [
    ("a", ["Anki", "GNOME Archive Manager"]),  # and not everything with an a in it
    ("vi", ["Vim", "Document Viewer"]),
    ("ma", ["Document Mapper", "GNOME Archive Manager"]),
    ("man", ["GNOME Archive Manager", "Roman Numerals"]),  # three letters inside of a word are no accident
    ("wo", ["LibreWolf"]),
    ("st", ["RStudio"]),
    ("dio", ["RStudio"]),
])
def test_what_a_name_is_found_by(query, found):
    apps = _apps("Anki", "Document Mapper", "Document Viewer", "GNOME Archive Manager", "LibreWolf", "Roman Numerals", "RStudio", "Vim")

    assert _found(query, apps) == found


@pytest.mark.parametrize("query, found", [
    ("vsc", ["Visual Studio Code"]),
    ("um", ["Document Viewer"]),
    ("x", ["Firefox"]),
    ("fx", ["Firefox"]),
    ("xf", []),
])
def test_a_looser_match_is_shown_if_there_is_no_better_one(query, found):
    assert _found(query, _apps("Document Viewer", "Firefox", "Visual Studio Code")) == found


def test_scattered_letters_count_for_more_when_they_are_together_and_in_front():
    assert _found("vc", _apps("Advanced Config", "Visual Code", "Vi Code")) == ["Vi Code", "Advanced Config", "Visual Code"]


def test_every_app_is_found_by_the_start_of_each_word_in_its_name():
    names = ["Anki", "C++ Reference (old)", "LibreOffice Writer", "mpv Media Player", "NixOS Manual", "Přehrávač hudby", "RStudio", "XMLReader", "微信", "⚙️ Tune"]
    words = {"Anki": ["Anki"], "C++ Reference (old)": ["C++ Reference (old)", "Reference (old)", "old)"], "LibreOffice Writer": ["LibreOffice Writer", "Office Writer", "Writer"],
             "mpv Media Player": ["mpv Media Player", "Media Player", "Player"], "NixOS Manual": ["NixOS Manual", "Manual"], "Přehrávač hudby": ["Přehrávač hudby", "hudby"],
             "RStudio": ["RStudio", "Studio"], "XMLReader": ["XMLReader", "Reader"], "微信": ["微信"], "⚙️ Tune": ["Tune"]}
    for name in names:
        for word in words[name]:
            for length in range(1, len(word) + 1):
                assert name in _found(word[:length].lower(), _apps(*names)), word[:length]


def test_a_name_without_any_letters_is_in_the_list_of_all_apps():
    assert _found("", _apps("…", "Files")) == ["…", "Files"]


def test_a_match_further_in_front_wins_if_nothing_else_does():
    assert _found("v", _apps("Document Viewer", "Image Viewer", "Vim")) == ["Vim", "Image Viewer", "Document Viewer"]


@pytest.mark.parametrize("query", ["c++", "(old", "[", "\\"])
def test_special_characters_in_a_search_are_just_characters(query):
    assert _found(query, _apps("C++ Reference (old) [\\]", "Cc")) == ["C++ Reference (old) [\\]"]


def test_an_app_that_is_started_more_often_comes_first():
    apps = _apps("Files", "Firefox", "Foot")

    assert _found("f", apps) == ["Files", "Firefox", "Foot"]
    assert _found("f", apps, launches={"firefox": 2, "foot": 9}) == ["Foot", "Firefox", "Files"]


def test_how_often_only_decides_between_equally_good_matches():
    apps = _apps("Decoder", "Visual Studio Code", "Code", "Code Browser")
    launches = {"decoder": 100, "code browser": 10, "visual studio code": 20}

    assert _found("cod", apps, launches=launches) == ["Visual Studio Code", "Code Browser", "Code", "Decoder"]
    # Or there'd be no typing the way to it.
    assert _found("code", apps, launches=launches)[0] == "Code"


def test_how_often_also_decides_between_matches_on_extra_terms():
    apps = firefox, librewolf, browserpass = _apps("Firefox", "LibreWolf", "Browserpass")
    terms = {firefox: ("Web Browser",), librewolf: ("browser",)}

    assert _found("browser", apps, terms=terms, launches={"firefox": 5}) == ["Browserpass", "Firefox", "LibreWolf"]


def test_without_a_search_the_most_used_apps_are_on_top_and_the_rest_in_alphabetical_order():
    apps = _apps("Anki", "Discord", "kitty", "Steam")

    assert _found("", apps, launches={"steam": 3, "kitty": 8}) == ["kitty", "Steam", "Anki", "Discord"]


def test_launches_are_counted_by_the_desktop_file_not_by_the_window_s_name(monkeypatch):
    code, codium = ("VS Code", "code", "Code"), ("VS Codium", "codium", "Code")
    monkeypatch.setattr(launcher, "_apps_details", {code: launcher.AppDetails("code"), codium: launcher.AppDetails("codium")})

    assert _found("vs", [code, codium], launches={"codium": 1}) == ["VS Codium", "VS Code"]


def test_enter_starts_the_app_that_is_shown_first(monkeypatch):
    monkeypatch.setattr(launcher, "_apps_cache", _apps("Files", "Firefox"))

    assert launcher.selected_app(LauncherState(typing_mode=True, search_query="fi", launches={"firefox": 1}))[0] == "Firefox"


# ---------- scan_desktop_apps: app_id extraction ----------

def _write_desktop_file(d, filename, *, name, exec_cmd, wm_class=None, no_display=False):
    lines = [f"Name={name}", f"Exec={exec_cmd}"]
    if wm_class is not None:
        lines.append(f"StartupWMClass={wm_class}")
    if no_display:
        lines.append("NoDisplay=true")
    (d / filename).write_text("\n".join(lines) + "\n")


def test_scan_desktop_apps_uses_startup_wm_class_when_present(tmp_path, monkeypatch):
    _write_desktop_file(tmp_path, "firefox.desktop", name="Firefox", exec_cmd="firefox %u", wm_class="firefox")
    monkeypatch.setattr(launcher, "DESKTOP_DIRS", [str(tmp_path)])
    launcher._apps_cache = None

    apps = launcher.scan_desktop_apps()

    assert apps == [("Firefox", "firefox", "firefox")]


def test_scan_desktop_apps_falls_back_to_filename_without_wm_class(tmp_path, monkeypatch):
    _write_desktop_file(tmp_path, "obsidian.desktop", name="Obsidian", exec_cmd="obsidian %u")
    monkeypatch.setattr(launcher, "DESKTOP_DIRS", [str(tmp_path)])
    launcher._apps_cache = None

    apps = launcher.scan_desktop_apps()

    assert apps == [("Obsidian", "obsidian", "obsidian")]


# ---------- extra search terms (Exec= program, GenericName=, Keywords=) ----------

def test_filter_apps_matches_extra_terms_when_name_does_not():
    files = ("Files", "nautilus --new-window", "org.gnome.Nautilus")
    apps = [files, ("Firefox", "firefox", "firefox")]
    terms = {files: ("nautilus", "File Manager", "folder", "explore")}

    assert filter_apps("naut", apps, terms) == [files]


def test_filter_apps_ranks_term_matches_below_name_matches():
    files = ("Files", "nautilus", "org.gnome.Nautilus")
    folderize = ("Folderize", "folderize", "folderize")
    apps = [files, folderize]
    terms = {files: ("folder",)}

    # "Files" only matches "fold" through its Keywords= term, so the app
    # actually named Folderize comes first even though its match is looser.
    assert filter_apps("fold", apps, terms) == [folderize, files]


@pytest.mark.parametrize("query, found", [
    ("fi", ["Firefox"]),  # not Dolphin, a "File Manager", as long as there's a name with it
    ("fil", ["Dolphin"]),
    ("te", ["Dolphin", "Vim"]),  # "terminal", "Text Editor", not the "te" in Kate
    ("kat", ["Kate"]),
    ("brow", ["Firefox"]),  # b, r, o and w are in LibreOffice Writer, too
    ("nager", ["Dolphin"]),
    ("fmg", []),  # File ManaGer: anything is in there somewhere
])
def test_what_an_app_is_found_by_besides_its_name(query, found):
    apps = dolphin, firefox, _kate, _writer, vim = _apps("Dolphin", "Firefox", "Kate", "LibreOffice Writer", "Vim")
    terms = {dolphin: ("dolphin", "File Manager", "terminal"), firefox: ("firefox", "Web Browser"), vim: ("vim", "Text Editor")}

    assert _found(query, apps, terms=terms) == found


def test_a_name_counts_for_more_than_what_else_an_app_is_found_by():
    apps = dolphin, krusader, _manual, _roman = _apps("Dolphin", "Krusader", "NixOS Manual", "Roman Numerals")
    terms = {dolphin: ("File Manager",), krusader: ("Norton Commander",)}

    # Without Krusader: next to these, a "man" somewhere in "Commander" is
    # no reason to show it.
    assert _found("man", apps, terms=terms) == ["NixOS Manual", "Roman Numerals", "Dolphin"]


def test_where_in_its_terms_an_app_is_found_makes_no_difference():
    # It isn't to be seen, so the order would look like no order at all.
    apps = kate, micro, _vim = _apps("Kate", "Micro", "Vim")
    terms = {app: ("Editor",) for app in apps} | {kate: ("Advanced Text Editor",), micro: ("Text Editor",)}

    assert _found("editor", apps, terms=terms) == ["Kate", "Micro", "Vim"]


def test_filter_apps_without_terms_matches_name_only():
    files = ("Files", "nautilus", "org.gnome.Nautilus")

    assert filter_apps("naut", [files]) == []


def test_scan_collects_exec_program_generic_name_and_keywords(tmp_path, monkeypatch):
    (tmp_path / "org.gnome.Nautilus.desktop").write_text(
        "Name=Files\n"
        "GenericName=File Manager\n"
        "Keywords=folder;manager;explore;\n"
        "Exec=env GTK_DEBUG=0 nautilus --new-window %U\n"
    )
    monkeypatch.setattr(launcher, "DESKTOP_DIRS", [str(tmp_path)])

    apps, terms, _details = launcher._scan_desktop_entries()

    app = ("Files", "env GTK_DEBUG=0 nautilus --new-window", "org.gnome.Nautilus")
    assert apps == [app]
    assert terms[app] == ("nautilus", "File Manager", "folder", "manager", "explore")


# ---------- which .desktop entries are offered, and how they're started ----------

def _scan(monkeypatch, *dirs):
    monkeypatch.setattr(launcher, "DESKTOP_DIRS", [str(d) for d in dirs])
    return launcher._scan_desktop_entries()


def _entry(tmp_path, *lines, filename="app.desktop"):
    (tmp_path / filename).write_text("\n".join(["[Desktop Entry]", "Name=App", *lines]) + "\n")


@pytest.mark.parametrize("line", ["NoDisplay=true", "Hidden=true", "TryExec=not-installed-anywhere"])
def test_scan_skips_entries_that_are_not_to_be_shown(tmp_path, monkeypatch, line):
    _entry(tmp_path, "Exec=app", line)

    assert _scan(monkeypatch, tmp_path)[0] == []


def test_scan_keeps_an_entry_whose_tryexec_program_is_installed(tmp_path, monkeypatch):
    _entry(tmp_path, "Exec=app", "TryExec=sh")

    assert _scan(monkeypatch, tmp_path)[0] == [("App", "app", "app")]


@pytest.mark.parametrize("exec_line, command", [
    ("app %U", "app"),
    ("app --file=%f --new", "app --file= --new"),
    ("app --ratio 50%%", "app --ratio 50%"),
    # The quotes would be left open if only the word with the code went.
    ('sh -c "app --open %u"', "sh -c 'app --open '"),
])
def test_scan_takes_the_field_codes_out(tmp_path, monkeypatch, exec_line, command):
    _entry(tmp_path, f"Exec={exec_line}")

    assert _scan(monkeypatch, tmp_path)[0] == [("App", command, "app")]


@pytest.mark.parametrize("exec_line, argv", [
    # The way Wine writes it: four for one backslash, two before a space.
    (r"wine C:\\\\Start\\ Menu\\\\App.lnk", ["wine", r"C:\Start Menu\App.lnk"]),
    # The gist of emacsclient.desktop.
    (r'''sh -c "if [ -n \\"\\$*\\" ]; then app; fi" sh %F''', ["sh", "-c", 'if [ -n "$*" ]; then app; fi', "sh"]),
    (r"sh -c 'echo \d'", ["sh", "-c", r"echo \d"]),
])
def test_scan_undoes_the_escaping(tmp_path, monkeypatch, exec_line, argv):
    _entry(tmp_path, f"Exec={exec_line}")

    assert shlex.split(_scan(monkeypatch, tmp_path)[0][0][1]) == argv


@pytest.mark.parametrize("exec_line", ['app "half', "%U", ""])
def test_scan_skips_what_cannot_be_run(tmp_path, monkeypatch, exec_line):
    # spawn_detached() would raise on it, right in the main loop.
    _entry(tmp_path, f"Exec={exec_line}")

    assert _scan(monkeypatch, tmp_path)[0] == []


def test_scan_does_not_read_on_into_the_entry_s_actions(tmp_path, monkeypatch):
    _entry(tmp_path, "Exec=app", "", "[Desktop Action new-window]", "Name=New Window", "Exec=app --new", "Terminal=true", "Hidden=true")

    apps, _terms, details = _scan(monkeypatch, tmp_path)

    assert apps == [("App", "app", "app")]
    assert details == {apps[0]: launcher.AppDetails("app", in_terminal=False)}


def test_first_directory_wins_and_can_hide_an_entry(tmp_path, monkeypatch):
    own, system = tmp_path / "own", tmp_path / "system"
    own.mkdir()
    system.mkdir()
    _entry(system, "Exec=app")
    _entry(system, "Exec=other", filename="other.desktop")
    _entry(own, "Exec=app --with-my-options")
    _entry(own, "Hidden=true", filename="other.desktop")

    assert _scan(monkeypatch, own, system)[0] == [("App", "app --with-my-options", "app")]


def test_user_s_own_directory_comes_first():
    assert launcher.DESKTOP_DIRS[0] == os.path.expanduser("~/.local/share/applications")


@pytest.fixture
def two_apps(tmp_path, monkeypatch):
    _entry(tmp_path, "Exec=htop", "Terminal=true", filename="htop.desktop")
    _entry(tmp_path, "Exec=code", "Terminal=false", "StartupWMClass=VSCodium", r"Path=/srv/my\scode", filename="codium.desktop")
    monkeypatch.setattr(launcher, "DESKTOP_DIRS", [str(tmp_path)])
    monkeypatch.setattr(launcher, "_apps_cache", None)
    monkeypatch.setattr(launcher, "_apps_stamp", None)
    return {app[1]: app for app in launcher.get_apps()}


def test_app_details(two_apps):
    assert launcher.app_details(two_apps["htop"]) == ("htop", True, None, "")
    assert launcher.app_details(two_apps["code"]) == ("codium", False, "/srv/my code", "")


@pytest.mark.parametrize("lines, description", [
    ("GenericName=Web Browser\nComment=Browse the web\nComment[cs]=Prohlížeč", "Web Browser"),
    ("Comment=Browse\\sthe web", "Browse the web"),
    ("GenericName=\nComment=Browse the web", "Browse the web"),
    ("", ""),
])
def test_description_says_what_the_app_is(tmp_path, monkeypatch, lines, description):
    (tmp_path / "browser.desktop").write_text(f"[Desktop Entry]\nName=Browser\nExec=browser\n{lines}\n[Desktop Action new]\nComment=no\n")
    monkeypatch.setattr(launcher, "DESKTOP_DIRS", [str(tmp_path)])

    (app,), _terms, details = launcher._scan_desktop_entries()

    assert details[app].description == description


def test_window_names(two_apps):
    assert launcher.window_names(two_apps["code"]) == {"VSCodium", "codium"}
    assert launcher.window_names(two_apps["htop"]) == {"htop"}


# ---------- _get_apps: rescan when DESKTOP_DIRS change ----------

def test_get_apps_picks_up_apps_installed_after_first_scan(tmp_path, monkeypatch):
    _write_desktop_file(tmp_path, "firefox.desktop", name="Firefox", exec_cmd="firefox")
    monkeypatch.setattr(launcher, "DESKTOP_DIRS", [str(tmp_path)])
    monkeypatch.setattr(launcher, "_apps_cache", None)
    monkeypatch.setattr(launcher, "_apps_stamp", None)
    assert [a[0] for a in launcher._get_apps()] == ["Firefox"]

    _write_desktop_file(tmp_path, "nautilus.desktop", name="Files", exec_cmd="nautilus")
    # mtime granularity can be coarse; make sure the dir visibly changed
    os.utime(tmp_path, ns=(1, os.stat(tmp_path).st_mtime_ns + 10**9))

    assert [a[0] for a in launcher._get_apps()] == ["Files", "Firefox"]


def test_get_apps_does_not_rescan_when_dirs_unchanged(tmp_path, monkeypatch):
    _write_desktop_file(tmp_path, "firefox.desktop", name="Firefox", exec_cmd="firefox")
    monkeypatch.setattr(launcher, "DESKTOP_DIRS", [str(tmp_path)])
    monkeypatch.setattr(launcher, "_apps_cache", None)
    monkeypatch.setattr(launcher, "_apps_stamp", None)
    calls = []
    real_scan = launcher._scan_desktop_entries
    monkeypatch.setattr(launcher, "_scan_desktop_entries", lambda: calls.append(1) or real_scan())

    launcher._get_apps()
    launcher._get_apps()

    assert len(calls) == 1


def test_get_apps_keeps_a_hand_set_cache(monkeypatch):
    # Tests (and anything else) that set _apps_cache directly never scanned,
    # so there is no stamp to compare against: the list must be left alone.
    monkeypatch.setattr(launcher, "_apps_cache", [("kitty", "kitty", "kitty")])
    monkeypatch.setattr(launcher, "_apps_stamp", None)

    assert launcher._get_apps() == [("kitty", "kitty", "kitty")]


# ---------- handle_typing_key ----------
# The arrows are in test_launcher_list.py.

def test_handle_typing_key_escape_clears_and_exits_typing_mode():
    state = LauncherState(typing_mode=True, search_query="firefo", search_selected_index=2)

    handle_typing_key(state, 27, _cfg)

    assert (state.search_query, state.search_selected_index, state.typing_mode) == ("", 0, False)


def test_handle_typing_key_backspace_removes_last_char():
    state = LauncherState(typing_mode=True, search_query="firefox", search_selected_index=3)

    handle_typing_key(state, 127, _cfg)

    assert (state.search_query, state.search_selected_index, state.typing_mode) == ("firefo", 0, True)


def test_handle_typing_key_backspace_on_empty_query_exits_typing_mode():
    state = LauncherState(typing_mode=True, search_query="", search_selected_index=0)

    handle_typing_key(state, 127, _cfg)

    assert (state.search_query, state.search_selected_index, state.typing_mode) == ("", 0, False)


def test_handle_typing_key_printable_char_appends_and_resets_index():
    state = LauncherState(typing_mode=True, search_query="fire", search_selected_index=3)

    handle_typing_key(state, ord("x"), _cfg)

    assert (state.search_query, state.search_selected_index, state.typing_mode) == ("firex", 0, True)


@pytest.mark.parametrize("typed, search", [(" ", ""), ("  f", "f"), ("fire x", "fire x")])
def test_a_space_counts_only_inside_of_a_search(typed, search):
    # On its own it finds every app, not the ones with a space in the name.
    state = LauncherState()

    enter_typing_mode(state, "sidebar:1", "sidebar", typed[0])
    for char in typed[1:]:
        handle_typing_key(state, ord(char), _cfg)

    assert state.search_query == search


def test_handle_typing_key_unhandled_key_leaves_state_unchanged():
    state = LauncherState(typing_mode=True, search_query="fire", search_selected_index=1)

    handle_typing_key(state, 999999, _cfg)

    assert (state.search_query, state.search_selected_index, state.typing_mode) == ("fire", 1, True)


# ---------- handle_typing_key: return value (still_claiming) ----------
# VISION.md's R2 input_claim shape — main.py's dispatch reads this
# return value directly to decide whether to release the claim,
# instead of re-checking state.typing_mode afterward.

def test_handle_typing_key_returns_false_on_escape():
    state = LauncherState(typing_mode=True, search_query="firefo")

    assert handle_typing_key(state, 27, _cfg) is False


def test_handle_typing_key_returns_false_on_backspace_at_empty_query():
    state = LauncherState(typing_mode=True, search_query="")

    assert handle_typing_key(state, 127, _cfg) is False


def test_handle_typing_key_returns_true_on_backspace_with_remaining_text():
    state = LauncherState(typing_mode=True, search_query="firefox")

    assert handle_typing_key(state, 127, _cfg) is True


def test_handle_typing_key_returns_true_on_printable_char():
    state = LauncherState(typing_mode=True, search_query="fire")

    assert handle_typing_key(state, ord("x"), _cfg) is True


def test_handle_typing_key_returns_true_on_unhandled_key():
    state = LauncherState(typing_mode=True, search_query="fire")

    assert handle_typing_key(state, 999999, _cfg) is True


# ---------- enter_typing_mode / exit_typing_mode ----------

def test_enter_typing_mode_saves_previous_selection():
    state = LauncherState()

    enter_typing_mode(state, "sidebar:1", "sidebar")

    assert (state.saved_selected_id, state.saved_active_module) == ("sidebar:1", "sidebar")
    assert (state.typing_mode, state.search_query, state.search_selected_index) == (True, "", 0)


def test_enter_typing_mode_seeds_query_with_typed_character():
    state = LauncherState()

    enter_typing_mode(state, "sidebar:1", "sidebar", "f")

    assert (state.typing_mode, state.search_query, state.search_selected_index) == (True, "f", 0)


def test_exit_typing_mode_resets_editable_fields_but_not_saved_selection():
    # saved_selected_id/saved_active_module are read by the caller right
    # after exit_typing_mode returns, to restore selected_id/active_module
    # — they must survive this call untouched.
    state = LauncherState(
        typing_mode=True, search_query="fire", search_selected_index=2,
        saved_selected_id="sidebar:1", saved_active_module="sidebar",
        manual_target="5", rule_target="7",
    )

    exit_typing_mode(state)

    assert (state.typing_mode, state.search_query, state.search_selected_index) == (False, "", 0)
    assert (state.saved_selected_id, state.saved_active_module) == ("sidebar:1", "sidebar")
    assert state.manual_target is state.rule_target is None


def test_enter_typing_mode_starts_without_the_targets_of_the_last_search():
    state = LauncherState(manual_target="5", rule_target="7")

    enter_typing_mode(state, "sidebar:1", "sidebar")

    assert state.manual_target is state.rule_target is None


@pytest.mark.parametrize("picked, rule, focus_id, target", [
    ("5", "7", "3", "5"),
    (None, "7", "3", "7"),
    (None, None, "3", "3"),
    (None, None, None, None),
])
def test_chosen_target_is_the_picked_one_then_the_rule_s_then_the_selected(picked, rule, focus_id, target):
    assert chosen_target(LauncherState(manual_target=picked, rule_target=rule), focus_id) == target


# ---------- resolve_selected ----------

def test_resolve_selected_returns_command_and_app_id_for_selection(monkeypatch):
    monkeypatch.setattr(launcher, "_apps_cache", [
        ("Firefox", "firefox", "firefox"),
        ("kitty", "kitty", "kitty"),
    ])
    state = LauncherState(search_query="", search_selected_index=1)

    result = resolve_selected(state)

    assert result == ("kitty", "kitty")


def test_resolve_selected_no_matches_returns_none(monkeypatch):
    monkeypatch.setattr(launcher, "_apps_cache", [("Firefox", "firefox", "firefox")])
    state = LauncherState(search_query="zzz", search_selected_index=0)

    result = resolve_selected(state)

    assert result is None


# ---------- routed_target ----------
# GitHub issue #9's routing-rule follow-on — see wm_config_parser.py.

def test_routed_target_returns_workspace_for_matching_rule(monkeypatch):
    monkeypatch.setattr(launcher, "_apps_cache", [("Discord", "discord", "discord")])
    state = LauncherState(search_query="disc", search_selected_index=0)
    wm_config = WmConfigInfo(routing_rules={"discord": "chat"})

    assert routed_target(state, wm_config) == "chat"


def test_routed_target_none_when_no_rule_matches(monkeypatch):
    monkeypatch.setattr(launcher, "_apps_cache", [("Firefox", "firefox", "firefox")])
    state = LauncherState(search_query="fire", search_selected_index=0)
    wm_config = WmConfigInfo(routing_rules={"discord": "chat"})

    assert routed_target(state, wm_config) is None


def test_routed_target_none_when_wm_config_is_none(monkeypatch):
    monkeypatch.setattr(launcher, "_apps_cache", [("Discord", "discord", "discord")])
    state = LauncherState(search_query="disc", search_selected_index=0)

    assert routed_target(state, None) is None


def test_routed_target_none_when_no_search_results(monkeypatch):
    monkeypatch.setattr(launcher, "_apps_cache", [("Firefox", "firefox", "firefox")])
    state = LauncherState(search_query="zzz", search_selected_index=0)
    wm_config = WmConfigInfo(routing_rules={"discord": "chat"})

    assert routed_target(state, wm_config) is None


# ---------- placement-mode picker (CLAUDE/NOTES/design-decisions.md#launcher-placement-mode) ----------

def test_placement_mode_options_no_existing_groups():
    assert placement_mode_options([]) == ["tiled", "stack_new", "tab_new", "floating"]


def test_placement_mode_options_lists_existing_groups_between_new_and_floating():
    groups = [{"label": "S1", "container_id": "10"}, {"label": "T1", "container_id": "20"}]

    assert placement_mode_options(groups) == ["tiled", "stack_new", "tab_new", "S1", "T1", "floating"]


def test_default_placement_mode_is_tiled_with_no_groups():
    assert default_placement_mode([]) == "tiled"


def test_default_placement_mode_is_first_existing_group():
    groups = [{"label": "S1", "container_id": "10"}, {"label": "T1", "container_id": "20"}]

    assert default_placement_mode(groups) == "S1"


def test_placement_mode_display_new_stack_and_tab():
    assert placement_mode_display("stack_new") == "stacked"
    assert placement_mode_display("tab_new") == "tabbed"


def test_placement_mode_display_tiled_and_floating_verbatim():
    assert placement_mode_display("tiled") == "tiled"
    assert placement_mode_display("floating") == "floating"


def test_placement_mode_display_existing_group_label():
    assert placement_mode_display("S1") == "into S1"
    assert placement_mode_display("T2") == "into T2"


def test_cycle_placement_mode_forward():
    options = ["tiled", "stack_new", "tab_new", "floating"]

    assert cycle_placement_mode("tiled", options, 1) == "stack_new"


def test_cycle_placement_mode_wraps_forward_past_the_end():
    options = ["tiled", "stack_new", "tab_new", "floating"]

    assert cycle_placement_mode("floating", options, 1) == "tiled"


def test_cycle_placement_mode_wraps_backward_past_the_start():
    options = ["tiled", "stack_new", "tab_new", "floating"]

    assert cycle_placement_mode("tiled", options, -1) == "floating"


def test_cycle_placement_mode_falls_back_to_first_option_when_current_is_stale():
    # The windows of S1 were closed while typing.
    options = ["tiled", "stack_new", "tab_new", "floating"]

    assert cycle_placement_mode("S1", options, 1) == "tiled"


def test_exit_typing_mode_resets_placement_mode():
    state = LauncherState(placement_mode="S1")

    exit_typing_mode(state)

    assert state.placement_mode == "tiled"


# ---------- _placement_hint_position ----------

def test_placement_hint_position_right_aligns_against_the_box_when_there_is_room():
    # box_x=0, box_w=40 -> inner right edge at 38 (box_x + box_w - 2);
    # a short query leaves plenty of room for an 8-wide mode label.
    pos = _placement_hint_position(box_x=0, box_w=40, query_width=9, mode_width=8)

    assert pos == 30  # 38 - 8


def test_placement_hint_position_none_when_it_would_collide_with_a_long_query():
    pos = _placement_hint_position(box_x=0, box_w=40, query_width=30, mode_width=8)

    assert pos is None


def test_placement_hint_position_respects_a_non_zero_box_origin():
    pos = _placement_hint_position(box_x=10, box_w=40, query_width=9, mode_width=8)

    assert pos == 40  # (10 + 40 - 2) - 8


# ---------- _row_label ----------

def test_row_label_fixed_modes():
    assert _row_label("tiled") == "Tiled"
    assert _row_label("stack_new") == "Stacked"
    assert _row_label("tab_new") == "Tabbed"
    assert _row_label("floating") == "Floating"


def test_row_label_existing_group_reuses_placement_mode_display():
    assert _row_label("S1") == "into S1"
    assert _row_label("T2") == "into T2"


@pytest.mark.parametrize("window, app", [
    ("codium", "code"), ("vscodium", "code"),
    ("htop", None),  # runs in a terminal, whose window it is
    ("com.Codium", "code"),  # the same app under an older name
    ("gimp", None),
])
def test_app_of_a_window(two_apps, window, app):
    assert launcher.app_of_window(window) == two_apps.get(app)


def test_window_that_could_be_of_two_apps_is_of_neither(tmp_path, monkeypatch):
    for name in ("org.one.Files", "org.two.Files"):
        _entry(tmp_path, f"Exec={name}", filename=f"{name}.desktop")
    monkeypatch.setattr(launcher, "DESKTOP_DIRS", [str(tmp_path)])
    monkeypatch.setattr(launcher, "_apps_cache", None)
    monkeypatch.setattr(launcher, "_apps_stamp", None)

    assert launcher.app_of_window("files") is None
    assert launcher.app_of_window("org.two.files")[1] == "org.two.Files"
